"""Getting the evidence snapshots out of Core's pod before anything can happen to the volume they live on.

The originals sit on the `incidentgpt-snapshots` volume, which disappears if the kind cluster is recreated, and the
replay reads them from `datasets/snapshots` (git-ignored). A snapshot is only worth keeping if its hash equals the one
its trial record holds. So a copy lands in a staging folder, is hashed there, and is moved into place only when it
matches: a half-copied or damaged folder is never visible to the replay as a good snapshot, and one that is already in
place is never overwritten.
"""
from __future__ import annotations

import dataclasses
import json
import pathlib
import shutil
import subprocess
from collections.abc import Callable, Sequence
from typing import Any, Protocol

from evaluation.campaign.checkpoint import CheckpointError, TrialSummary
from evaluation.campaign.preflight import Probe, ProbeError
from incidentgpt.context.snapshot import compute_directory_hash

CORE_NAMESPACE = "incidentgpt"
CORE_POD_PREFIX = "incidentgpt-core-"
POD_SNAPSHOT_ROOT = "/data/snapshots"
COPY_TIMEOUT_SECONDS = 600.0
STAGING_PREFIX = ".incoming-"
# What tar says, on stderr, when `kubectl cp` could not copy something even though it exits 0.
TAR_FAILURE_MARKERS = ("Cannot stat", "Exiting with failure status")


class Copier(Protocol):
    def copy(self, pod: str, snapshot_id: str, destination: pathlib.Path) -> None:
        """Copies the snapshot folder out of the pod to `destination`, which must not exist yet."""


@dataclasses.dataclass(frozen=True)
class CopyResult:
    trial_id: str
    snapshot_id: str | None
    status: str  # copied | present | no snapshot | failed
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.status != "failed"


def find_core_pod(probe: Probe) -> str:
    """The one running, not-terminating Core pod. Two would mean the snapshot could be on either volume mount."""
    try:
        listing = json.loads(probe.kubectl(["-n", CORE_NAMESPACE, "get", "pods", "-o", "json"]))
    except (ProbeError, json.JSONDecodeError) as error:
        raise CheckpointError(f"could not list the pods in {CORE_NAMESPACE}: {error}") from error
    running = [
        item["metadata"]["name"]
        for item in listing.get("items", [])
        if item["metadata"]["name"].startswith(CORE_POD_PREFIX)
        and item.get("status", {}).get("phase") == "Running"
        and not item["metadata"].get("deletionTimestamp")
    ]
    if not running:
        raise CheckpointError(f"no running Core pod in the {CORE_NAMESPACE} namespace")
    if len(running) > 1:
        raise CheckpointError(f"more than one running Core pod ({', '.join(running)}): the snapshot could be on either")
    return str(running[0])


def copy_and_verify(
    snapshot_id: str,
    expected_hash: str,
    snapshots_dir: pathlib.Path,
    copier: Copier,
    pod: str,
    hasher: Callable[[pathlib.Path], str] = compute_directory_hash,
) -> CopyResult:
    final = snapshots_dir / snapshot_id
    staging = snapshots_dir / f"{STAGING_PREFIX}{snapshot_id}"
    if final.exists():
        if hasher(final) == expected_hash:
            return CopyResult("", snapshot_id, "present")
        raise CheckpointError(
            f"snapshot {snapshot_id} is already here and its hash differs from the trial record's; it was left alone"
        )
    if staging.exists():  # our own scratch folder, left by a copy that failed part-way
        shutil.rmtree(staging)
    try:
        copier.copy(pod, snapshot_id, staging)
        if not staging.is_dir():
            raise CheckpointError(f"the copy of {snapshot_id} reported success but copied nothing: is it in the pod?")
        try:
            actual = hasher(staging)
        except OSError as error:
            raise CheckpointError(f"could not read the copy of {snapshot_id} to check it: {error}") from error
        if actual != expected_hash:
            raise CheckpointError(
                f"the copy of {snapshot_id} does not match the trial record's hash "
                f"(record {expected_hash[:12]}, copy {actual[:12]}); it was discarded"
            )
        staging.replace(final)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return CopyResult("", snapshot_id, "copied")


def copy_snapshots(
    summaries: Sequence[TrialSummary], snapshots_dir: pathlib.Path, copier: Copier, pod: str
) -> list[CopyResult]:
    """Copies every snapshot the chunk's trials froze. One failure does not stop the rest: the caller decides what a
    failed copy means, and the others are secured meanwhile."""
    snapshots_dir.mkdir(parents=True, exist_ok=True)
    results: list[CopyResult] = []
    for summary in summaries:
        if not summary.snapshot_id:
            results.append(CopyResult(summary.trial_id, None, "no snapshot"))
        elif not summary.snapshot_hash:
            results.append(
                CopyResult(
                    summary.trial_id,
                    summary.snapshot_id,
                    "failed",
                    "the trial record has no snapshot hash to check a copy against",
                )
            )
        else:
            try:
                copied = copy_and_verify(summary.snapshot_id, summary.snapshot_hash, snapshots_dir, copier, pod)
                results.append(dataclasses.replace(copied, trial_id=summary.trial_id))
            except CheckpointError as error:
                results.append(CopyResult(summary.trial_id, summary.snapshot_id, "failed", str(error)))
    return results


class KubectlCopier:
    """`kubectl cp` from Core's pod. The destination is passed relative, with the command run in its parent folder:
    a Windows drive letter in the destination reads as a pod name to `kubectl cp`."""

    def __init__(
        self,
        *,
        run: Callable[..., Any] = subprocess.run,
        kube_context: str | None = None,
        namespace: str = CORE_NAMESPACE,
        timeout: float = COPY_TIMEOUT_SECONDS,
    ) -> None:
        self._run = run
        self._kube_context = kube_context
        self._namespace = namespace
        self._timeout = timeout

    def copy(self, pod: str, snapshot_id: str, destination: pathlib.Path) -> None:
        context = ["--context", self._kube_context] if self._kube_context else []
        command = [
            "kubectl",
            *context,
            "cp",
            f"{self._namespace}/{pod}:{POD_SNAPSHOT_ROOT}/{snapshot_id}",
            destination.name,
        ]
        try:
            result = self._run(
                command,
                cwd=str(destination.parent),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._timeout,
                check=False,
            )
        except FileNotFoundError as error:
            raise CheckpointError("kubectl is not installed or not on PATH") from error
        except subprocess.TimeoutExpired as error:
            raise CheckpointError(f"kubectl cp of {snapshot_id} timed out after {self._timeout:.0f}s") from error
        if result.returncode != 0:
            message = (result.stderr or result.stdout or "").strip() or f"exit code {result.returncode}"
            raise CheckpointError(f"kubectl cp of {snapshot_id} failed: {message}")
        # Seen against the live pod: a path that is not there makes `kubectl cp` exit 0 with tar's error printed on
        # stdout (not stderr), so both streams are read.
        said = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part and part.strip())
        if any(marker in said for marker in TAR_FAILURE_MARKERS):
            raise CheckpointError(f"kubectl cp of {snapshot_id} exited 0 but tar failed: {said}")
