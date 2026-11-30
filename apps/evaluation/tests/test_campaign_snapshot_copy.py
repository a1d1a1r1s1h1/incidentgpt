"""Getting the evidence snapshots out of Core's pod before anything can happen to the volume they live on.

A snapshot is only worth keeping if its hash equals the one the trial record holds, and a half-copied folder must
never look like a good one to the replay: so a copy lands in a staging folder, is hashed, and is moved into place only
when it matches. An existing snapshot is never overwritten."""
from __future__ import annotations

import json
import pathlib
import subprocess

import pytest
from evaluation.campaign import snapshot_copy
from evaluation.campaign.checkpoint import CheckpointError, TrialSummary
from incidentgpt.context.snapshot import compute_directory_hash

FILES = {"metrics.json": "{}", "logs.jsonl": "line\n", "traces.json": "[]"}


def _expected_hash(tmp_path) -> str:
    reference = tmp_path / "reference"
    reference.mkdir()
    for name, content in FILES.items():
        (reference / name).write_text(content, encoding="utf-8")
    return compute_directory_hash(reference)


class FakeCopier:
    """Does what `kubectl cp` does: creates the destination folder and fills it."""

    def __init__(self, files=None):
        self.files = FILES if files is None else files
        self.calls: list[tuple[str, str, str]] = []

    def copy(self, pod, snapshot_id, destination):
        self.calls.append((pod, snapshot_id, destination.name))
        destination.mkdir()
        for name, content in self.files.items():
            (destination / name).write_text(content, encoding="utf-8")


def _summary(snapshot_id="EVT-1-v1", snapshot_hash="h", trial_id="TRIAL-5001"):
    return TrialSummary(
        trial_id=trial_id,
        experiment_id="e",
        cell="M1",
        excluded=False,
        excluded_reason=None,
        outcome="PASS",
        predicted=None,
        snapshot_id=snapshot_id,
        snapshot_hash=snapshot_hash,
    )


class FakeProbe:
    def __init__(self, pods):
        self.pods = pods

    def kubectl(self, args):
        assert list(args) == ["-n", "incidentgpt", "get", "pods", "-o", "json"]
        return json.dumps({"items": self.pods})


def _pod(name, phase="Running", deleting=False):
    metadata = {"name": name}
    if deleting:
        metadata["deletionTimestamp"] = "2026-12-01T00:00:00Z"
    return {"metadata": metadata, "status": {"phase": phase}}


# --- which pod --------------------------------------------------------------------------------------------------


def test_the_core_pod_is_the_one_running_core_pod():
    pods = [_pod("postgres-1"), _pod("incidentgpt-core-abc"), _pod("watcher-1")]

    assert snapshot_copy.find_core_pod(FakeProbe(pods)) == "incidentgpt-core-abc"


def test_a_core_pod_that_is_terminating_or_not_running_is_not_the_one():
    pods = [_pod("incidentgpt-core-old", deleting=True), _pod("incidentgpt-core-new"), _pod("incidentgpt-core-x", "Pending")]

    assert snapshot_copy.find_core_pod(FakeProbe(pods)) == "incidentgpt-core-new"


def test_no_core_pod_is_an_error():
    with pytest.raises(CheckpointError, match="no running Core pod"):
        snapshot_copy.find_core_pod(FakeProbe([_pod("postgres-1")]))


def test_two_core_pods_is_an_error_because_the_snapshot_could_be_on_either():
    with pytest.raises(CheckpointError, match="more than one"):
        snapshot_copy.find_core_pod(FakeProbe([_pod("incidentgpt-core-a"), _pod("incidentgpt-core-b")]))


# --- copying one snapshot ---------------------------------------------------------------------------------------


def test_a_copy_is_staged_hashed_and_only_then_moved_into_place(tmp_path):
    snapshots = tmp_path / "snapshots"
    snapshots.mkdir()
    expected = _expected_hash(tmp_path)
    copier = FakeCopier()

    result = snapshot_copy.copy_and_verify("EVT-1-v1", expected, snapshots, copier, "core-pod")

    assert result.status == "copied"
    assert compute_directory_hash(snapshots / "EVT-1-v1") == expected
    assert copier.calls == [("core-pod", "EVT-1-v1", ".incoming-EVT-1-v1")]
    assert not (snapshots / ".incoming-EVT-1-v1").exists()


def test_a_copy_whose_hash_differs_from_the_record_is_not_kept(tmp_path):
    snapshots = tmp_path / "snapshots"
    snapshots.mkdir()

    with pytest.raises(CheckpointError, match="does not match"):
        snapshot_copy.copy_and_verify("EVT-1-v1", "0" * 64, snapshots, FakeCopier(), "core-pod")

    assert not (snapshots / "EVT-1-v1").exists()
    assert not (snapshots / ".incoming-EVT-1-v1").exists()


def test_a_snapshot_already_here_with_the_right_hash_is_not_copied_again(tmp_path):
    snapshots = tmp_path / "snapshots"
    present = snapshots / "EVT-1-v1"
    present.mkdir(parents=True)
    for name, content in FILES.items():
        (present / name).write_text(content, encoding="utf-8")
    copier = FakeCopier()

    result = snapshot_copy.copy_and_verify("EVT-1-v1", _expected_hash(tmp_path), snapshots, copier, "core-pod")

    assert result.status == "present"
    assert copier.calls == []


def test_a_snapshot_already_here_with_the_wrong_hash_is_an_error_and_is_left_alone(tmp_path):
    snapshots = tmp_path / "snapshots"
    present = snapshots / "EVT-1-v1"
    present.mkdir(parents=True)
    (present / "metrics.json").write_text("different", encoding="utf-8")

    with pytest.raises(CheckpointError, match="already here"):
        snapshot_copy.copy_and_verify("EVT-1-v1", _expected_hash(tmp_path), snapshots, FakeCopier(), "core-pod")

    assert (present / "metrics.json").read_text(encoding="utf-8") == "different"


def test_a_staging_folder_left_by_an_earlier_failure_is_cleared_first(tmp_path):
    snapshots = tmp_path / "snapshots"
    stale = snapshots / ".incoming-EVT-1-v1"
    stale.mkdir(parents=True)
    (stale / "half.json").write_text("partial", encoding="utf-8")

    result = snapshot_copy.copy_and_verify("EVT-1-v1", _expected_hash(tmp_path), snapshots, FakeCopier(), "core-pod")

    assert result.status == "copied"
    assert not (snapshots / "EVT-1-v1" / "half.json").exists()


# --- copying a chunk's worth ------------------------------------------------------------------------------------


def test_every_trial_with_a_snapshot_is_copied_and_one_failure_does_not_stop_the_rest(tmp_path):
    snapshots = tmp_path / "snapshots"
    snapshots.mkdir()
    good_hash = _expected_hash(tmp_path)
    summaries = [
        _summary("EVT-1-v1", good_hash, "TRIAL-5001"),
        _summary("EVT-2-v1", "0" * 64, "TRIAL-5002"),  # wrong hash: fails
        _summary(None, None, "TRIAL-5003"),  # never froze a snapshot
        _summary("EVT-4-v1", good_hash, "TRIAL-5004"),
    ]

    results = snapshot_copy.copy_snapshots(summaries, snapshots, FakeCopier(), "core-pod")

    assert [(item.trial_id, item.status) for item in results] == [
        ("TRIAL-5001", "copied"),
        ("TRIAL-5002", "failed"),
        ("TRIAL-5003", "no snapshot"),
        ("TRIAL-5004", "copied"),
    ]
    assert "does not match" in results[1].detail
    assert [item.ok for item in results] == [True, False, True, True]


# --- the real copier --------------------------------------------------------------------------------------------


def _done(returncode=0, stderr="", stdout=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


class FakeRun:
    def __init__(self, result):
        self.result = result
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, command, **kwargs):
        self.calls.append((list(command), kwargs))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def test_kubectl_cp_gets_a_relative_destination_and_runs_in_its_parent_folder(tmp_path):
    run = FakeRun(_done())
    copier = snapshot_copy.KubectlCopier(run=run)

    copier.copy("core-pod", "EVT-1-v1", tmp_path / "snapshots" / ".incoming-EVT-1-v1")

    (command, kwargs), = run.calls
    # A Windows drive letter in the destination reads as a pod name to kubectl cp, so only a relative path is safe.
    assert command == ["kubectl", "cp", "incidentgpt/core-pod:/data/snapshots/EVT-1-v1", ".incoming-EVT-1-v1"]
    assert pathlib.Path(kwargs["cwd"]) == tmp_path / "snapshots"


def test_a_named_context_goes_before_cp():
    run = FakeRun(_done())

    snapshot_copy.KubectlCopier(run=run, kube_context="kind-incidentgpt").copy(
        "core-pod", "EVT-1-v1", pathlib.Path("snapshots") / ".incoming-EVT-1-v1"
    )

    assert run.calls[0][0][:3] == ["kubectl", "--context", "kind-incidentgpt"]


def test_a_failing_kubectl_cp_is_a_checkpoint_error_with_its_message(tmp_path):
    copier = snapshot_copy.KubectlCopier(run=FakeRun(_done(returncode=1, stderr="tar: removing leading '/'; error")))

    with pytest.raises(CheckpointError, match="error"):
        copier.copy("core-pod", "EVT-1-v1", tmp_path / ".incoming-EVT-1-v1")


def test_a_kubectl_that_hangs_or_is_missing_is_a_checkpoint_error(tmp_path):
    hung = snapshot_copy.KubectlCopier(run=FakeRun(subprocess.TimeoutExpired("kubectl", 600)))
    with pytest.raises(CheckpointError, match="timed out"):
        hung.copy("core-pod", "EVT-1-v1", tmp_path / ".incoming-EVT-1-v1")

    missing = snapshot_copy.KubectlCopier(run=FakeRun(FileNotFoundError("kubectl")))
    with pytest.raises(CheckpointError, match="not installed"):
        missing.copy("core-pod", "EVT-1-v1", tmp_path / ".incoming-EVT-1-v1")


# --- a copy that "succeeds" and copies nothing (found against the live pod) -------------------------------------
#
# `kubectl cp` of a path that is not in the pod exits 0, prints tar's "Cannot stat" and creates nothing. A fake that
# always creates its destination cannot show that, so these fakes do what the real one does.

NOT_IN_POD = (
    "tar: Removing leading `/' from member names\n"
    "tar: /data/snapshots/EVT-1-v1: Cannot stat: No such file or directory\n"
    "tar: Exiting with failure status due to previous errors\n"
)


class SelectiveCopier(FakeCopier):
    """Copies every snapshot except the ones named, which it silently does not create."""

    def __init__(self, missing):
        super().__init__()
        self.missing = set(missing)

    def copy(self, pod, snapshot_id, destination):
        if snapshot_id in self.missing:
            self.calls.append((pod, snapshot_id, destination.name))
            return
        super().copy(pod, snapshot_id, destination)


def test_a_copier_that_reports_success_but_creates_nothing_is_a_checkpoint_error(tmp_path):
    snapshots = tmp_path / "snapshots"
    snapshots.mkdir()

    with pytest.raises(CheckpointError, match="copied nothing"):
        snapshot_copy.copy_and_verify("EVT-1-v1", "h", snapshots, SelectiveCopier({"EVT-1-v1"}), "core-pod")

    assert not (snapshots / "EVT-1-v1").exists()


def test_a_snapshot_that_is_not_in_the_pod_fails_its_own_trial_and_the_others_are_still_copied(tmp_path):
    snapshots = tmp_path / "snapshots"
    snapshots.mkdir()
    good_hash = _expected_hash(tmp_path)
    summaries = [_summary("EVT-1-v1", good_hash, "TRIAL-5001"), _summary("EVT-2-v1", good_hash, "TRIAL-5002")]

    results = snapshot_copy.copy_snapshots(summaries, snapshots, SelectiveCopier({"EVT-1-v1"}), "core-pod")

    assert [(item.trial_id, item.status) for item in results] == [("TRIAL-5001", "failed"), ("TRIAL-5002", "copied")]
    assert "copied nothing" in results[0].detail


def test_a_copy_that_cannot_be_read_back_is_a_checkpoint_error_not_an_os_error(tmp_path):
    snapshots = tmp_path / "snapshots"
    snapshots.mkdir()

    def unreadable(directory):
        raise PermissionError(13, "Access is denied", str(directory))

    with pytest.raises(CheckpointError, match="could not read"):
        snapshot_copy.copy_and_verify("EVT-1-v1", "h", snapshots, FakeCopier(), "core-pod", hasher=unreadable)

    assert not (snapshots / ".incoming-EVT-1-v1").exists()


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_kubectl_cp_exiting_zero_with_a_tar_failure_is_still_a_failure(tmp_path, stream):
    # Against the live pod kubectl printed tar's messages on stdout, not stderr; either must be caught.
    copier = snapshot_copy.KubectlCopier(run=FakeRun(_done(returncode=0, **{stream: NOT_IN_POD})))

    with pytest.raises(CheckpointError, match="Cannot stat"):
        copier.copy("core-pod", "EVT-1-v1", tmp_path / ".incoming-EVT-1-v1")


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_the_leading_slash_warning_tar_prints_on_every_copy_is_not_a_failure(tmp_path, stream):
    warning = "tar: Removing leading `/' from member names\n"
    copier = snapshot_copy.KubectlCopier(run=FakeRun(_done(returncode=0, **{stream: warning})))

    copier.copy("core-pod", "EVT-1-v1", tmp_path / ".incoming-EVT-1-v1")  # does not raise
