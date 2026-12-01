"""Pre-registration: fixing the held-out ledger's header before the first counted trial.

Everything the campaign is judged against is written down once, before any counted trial: the frozen values read from
the running system, the code it ran on, and the order of the 72 trials (a seeded shuffle, the seed chosen by a rule
fixed in advance). So the command refuses what would make that record worthless: a header that is already filled
(never overwritten), a dirty tree (the design commit would not be the code), a system that is not the frozen one, and a
value it could not read. It writes nothing unless asked, and it never commits or tags: that act is the owner's.
"""
from __future__ import annotations

import json
import pathlib

import pytest
from evaluation.campaign import cli, plan, preregister
from evaluation.campaign.preflight import ProbeError

REPO_LEDGER = pathlib.Path(__file__).resolve().parents[3] / "docs" / "experiments" / "heldout-ledger.md"
COMMIT = "1506542529723cac1cf14f27f822a90f2ee66a73"
RUNNING = {
    "abstain_threshold": 0.35,
    "correlation_version": "1.2",
    "prompt_version": "1.1",
    "embedder": "hashing-v1",
    "core_image_id": "docker.io/library/core@sha256:1111",
    "watcher_image_id": "docker.io/library/watcher@sha256:2222",
}
OPTIONS = {
    "model": "google/gemini-3.8-flash",
    "retrieval_store": "postgres",
    "knowledge_versions": "2026.09.1 (four classes); 2026.09.2 (dependency outage)",
    "memory_epoch_start": "2026-11-02",
}


class FakeProbe:
    """A probe whose git answers and pod list are canned."""

    def __init__(self, *, dirty=False, running=None, commit=COMMIT):
        self.dirty, self.commit = dirty, commit
        self.running = RUNNING if running is None else running
        self.env = {}

    def git(self, args):
        if list(args) == ["status", "--porcelain"]:
            return " M something.py\n" if self.dirty else ""
        if list(args) == ["rev-parse", "HEAD"]:
            return self.commit + "\n"
        raise ProbeError(f"unexpected git {args}")

    def kubectl(self, args):
        assert list(args) == ["-n", "incidentgpt", "get", "pods", "-o", "json"]
        pods = []
        for prefix, key in (("incidentgpt-core-abc", "core_image_id"), ("watcher-xyz", "watcher_image_id")):
            if key in self.running:
                pods.append(
                    {
                        "metadata": {"name": prefix},
                        "status": {"phase": "Running", "containerStatuses": [{"imageID": self.running[key]}]},
                    }
                )
        return json.dumps({"items": pods})


def _build(**changes):
    values = {**OPTIONS, "design_commit": COMMIT, "running": dict(RUNNING)}
    values.update(changes)
    return preregister.build_header(**values)


# --- building the header ----------------------------------------------------------------------------------------


def test_the_header_has_every_key_filled_and_its_sequence_checks_out_against_its_digest():
    header = _build()

    assert set(header) == set(plan.HEADER_KEYS)
    assert plan.header_is_filled(header)
    assert plan.sequence_from_header(header)  # rebuilt and checked against the digest: does not raise
    assert header["design_commit"] == COMMIT
    assert header["core_image_id"] == RUNNING["core_image_id"]
    assert header["model"] == OPTIONS["model"]


def test_the_seed_is_the_one_the_rule_fixed_in_advance_picks_and_the_order_is_72_slots():
    header = _build()

    assert header["sequence_seed"] == plan.choose_seed(20261130, 4)
    assert len(header["sequence"]) == 72
    assert plan.longest_class_run(plan.sequence_from_header(header)) <= 4


def test_the_same_inputs_always_give_the_same_header():
    assert _build() == _build()


def test_a_value_the_running_system_could_not_report_is_refused_by_name():
    without_watcher = {key: value for key, value in RUNNING.items() if key != "watcher_image_id"}

    with pytest.raises(preregister.PreregistrationError, match="watcher_image_id"):
        _build(running=without_watcher)


@pytest.mark.parametrize(
    ("key", "value"),
    [("abstain_threshold", 0.4), ("correlation_version", "1.3"), ("prompt_version", "1.2"), ("embedder", "other-v2")],
)
def test_a_system_that_is_not_the_frozen_one_is_refused(key, value):
    with pytest.raises(preregister.PreregistrationError, match=key):
        _build(running={**RUNNING, key: value})


# --- writing it into the ledger ---------------------------------------------------------------------------------


def _rendered():
    header = _build()
    return header, preregister.render(REPO_LEDGER.read_text(encoding="utf-8"), header, backup_dir="Z:/backups")


def test_the_machine_readable_block_reads_back_as_the_header():
    header, text = _rendered()

    assert plan.read_header(text) == header


def test_the_blank_rows_of_the_human_table_are_filled_and_the_written_ones_are_left_alone():
    header, text = _rendered()

    assert f"`{header['core_image_id']}`" in text
    assert str(header["sequence_seed"]) in text
    assert "Z:/backups" in text
    assert "| Reasoning prompt version | 1.1 |" in text  # a plan-time row, written already, is not rewritten
    assert "| Design tag and commit | |" not in text


def test_nothing_outside_the_header_section_changes():
    header, text = _rendered()
    original = REPO_LEDGER.read_text(encoding="utf-8")

    assert text.split("## Chunks", 1)[1] == original.split("## Chunks", 1)[1]
    assert text.split("## Header", 1)[0] == original.split("## Header", 1)[0]


def test_the_blank_line_after_the_table_is_kept_so_the_next_paragraph_is_not_read_as_a_table_row():
    # In GitHub-flavoured markdown a line directly under a table is another row of it. The header section is the one
    # place the text is rewritten, so the blank line that ends the table has to survive being filled.
    _, text = _rendered()
    lines = text.split("## Header", 1)[1].split("## Chunks", 1)[0].split("\n")

    last_row = max(index for index, line in enumerate(lines) if line.startswith("|"))

    assert lines[last_row].startswith("| Snapshot backup folder |")
    assert lines[last_row + 1] == ""
    assert lines[last_row + 2].startswith("The same header in a form")


def test_a_ledger_with_no_header_block_is_refused():
    with pytest.raises(preregister.PreregistrationError, match="header"):
        preregister.render("# Ledger\n\nnothing\n", _build(), backup_dir="x")


# --- the command ------------------------------------------------------------------------------------------------


def _ledger(tmp_path, text=None):
    path = tmp_path / "ledger.md"
    path.write_text(REPO_LEDGER.read_text(encoding="utf-8") if text is None else text, encoding="utf-8")
    return path


def _run(tmp_path, probe=None, write=False, **changes):
    ledger = _ledger(tmp_path) if "ledger" not in changes else changes.pop("ledger")
    return ledger, preregister.preregister(
        probe or FakeProbe(), ledger, backup_dir="Z:/backups", write=write, **{**OPTIONS, **changes}
    )


def test_a_dry_run_reports_the_header_and_writes_nothing(tmp_path):
    ledger, result = _run(tmp_path)

    assert not result.written
    assert plan.header_is_filled(result.header)
    assert ledger.read_text(encoding="utf-8") == REPO_LEDGER.read_text(encoding="utf-8")


def test_write_fills_the_ledger(tmp_path):
    ledger, result = _run(tmp_path, write=True)

    assert result.written
    assert plan.read_header(ledger.read_text(encoding="utf-8")) == result.header


def test_the_ledgers_line_endings_are_kept(tmp_path):
    ledger = _ledger(tmp_path, REPO_LEDGER.read_text(encoding="utf-8").replace("\n", "\r\n"))

    _run(tmp_path, write=True, ledger=ledger)

    data = ledger.read_bytes()
    assert b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"")


def test_a_header_that_is_already_filled_is_never_overwritten(tmp_path):
    ledger, _ = _run(tmp_path, write=True)
    filled = ledger.read_text(encoding="utf-8")

    with pytest.raises(preregister.PreregistrationError, match="already"):
        _run(tmp_path, write=True, ledger=ledger)

    assert ledger.read_text(encoding="utf-8") == filled


def test_a_dirty_tree_is_refused_because_the_design_commit_would_not_be_the_code(tmp_path):
    with pytest.raises(preregister.PreregistrationError, match="uncommitted"):
        _run(tmp_path, probe=FakeProbe(dirty=True), write=True)


def test_a_cluster_that_cannot_be_read_is_refused_with_the_reason(tmp_path):
    class Broken(FakeProbe):
        def kubectl(self, args):
            raise ProbeError("connection refused")

    with pytest.raises(preregister.PreregistrationError, match="connection refused"):
        _run(tmp_path, probe=Broken(), write=True)


def test_the_next_steps_are_printed_for_the_owner_and_never_run(tmp_path):
    _, result = _run(tmp_path, write=True)

    steps = "\n".join(result.next_steps)
    assert "git commit" in steps and "git tag -a heldout-design" in steps and "git push" in steps


# --- on the command line ----------------------------------------------------------------------------------------


def test_the_cli_dry_run_shows_the_header_and_says_how_to_write_it(tmp_path, capsys):
    ledger = _ledger(tmp_path)

    code = cli.main(["preregister", "--ledger", str(ledger), "--backup-dir", "Z:/backups"], make_probe=lambda: FakeProbe())

    out = capsys.readouterr().out
    assert code == 0
    assert "dry run" in out and "--write" in out and COMMIT[:12] in out
    assert ledger.read_text(encoding="utf-8") == REPO_LEDGER.read_text(encoding="utf-8")


def test_the_cli_write_fills_the_ledger_and_prints_the_tag_step(tmp_path, capsys):
    ledger = _ledger(tmp_path)

    code = cli.main(["preregister", "--write", "--ledger", str(ledger), "--backup-dir", "Z:/backups"], make_probe=lambda: FakeProbe())

    assert code == 0
    assert plan.header_is_filled(plan.read_header(ledger.read_text(encoding="utf-8")))
    assert "git tag -a heldout-design" in capsys.readouterr().out


def test_the_kube_context_is_passed_to_the_real_probe_so_the_right_cluster_is_read(monkeypatch, tmp_path, capsys):
    # Docker Desktop's own Kubernetes can become the default context; the images must come from the campaign's cluster.
    seen = {}

    class Recorder(FakeProbe):
        def __init__(self, **kwargs):
            super().__init__()
            seen.update(kwargs)

    monkeypatch.setattr(cli, "SubprocessProbe", Recorder)

    code = cli.main(["preregister", "--ledger", str(_ledger(tmp_path)), "--kube-context", "kind-incidentgpt"])

    assert code == 0
    assert seen["kube_context"] == "kind-incidentgpt"


def test_the_cli_refuses_with_exit_two_and_the_reason(tmp_path, capsys):
    ledger = _ledger(tmp_path)

    code = cli.main(["preregister", "--write", "--ledger", str(ledger)], make_probe=lambda: FakeProbe(dirty=True))

    assert code == 2
    assert "uncommitted" in capsys.readouterr().err
    assert ledger.read_text(encoding="utf-8") == REPO_LEDGER.read_text(encoding="utf-8")
