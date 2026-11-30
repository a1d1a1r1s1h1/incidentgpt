"""The command line a chunk is run from: status, preflight, chunk, checkpoint.

Exit codes are the contract an operator (or a script) reads: 0 = ran as planned and everything was secured,
1 = started but stopped early or could not secure something, 2 = refused to start. The commands are tested through
`main` with the same fakes the chunk loop uses; only `build_services` is swapped, so the argument handling, the header
and sequence checks, and the printed report are the real ones."""
from __future__ import annotations

import json
import pathlib

from evaluation.campaign import cli, plan
from evaluation.campaign.preflight import Check
from evaluation.experiments import catalog
from test_campaign_chunk import HEADER, LEDGER, World

REPO_LEDGER = pathlib.Path(__file__).resolve().parents[3] / "docs" / "experiments" / "heldout-ledger.md"


def cli_slot(cell, position=1):
    return plan.Slot(position, cell, catalog.HELDOUT_CELLS[cell].experiment_id)


def _filled_ledger(sequence):
    header = {
        "design_commit": "abc1234",
        "abstain_threshold": 0.35,
        "correlation_version": "1.2",
        "prompt_version": "1.1",
        "knowledge_versions": "2026.09.1/2026.09.2",
        "embedder": "hashing-v1",
        "retrieval_store": "postgres",
        "model": "google/gemini-3.8-flash",
        "core_image_id": "core@sha256:1",
        "watcher_image_id": "watcher@sha256:2",
        "memory_epoch_start": "2026-11-02",
        "sequence_seed": 7,
        "sequence": [slot.cell for slot in sequence],
        "sequence_digest": plan.sequence_digest(sequence),
    }
    return LEDGER.replace("## Chunks", "## Header\n\n```json\n" + json.dumps(header) + "\n```\n\n## Chunks")


def _args(world, *extra):
    return [
        "--ledger", str(world.ledger),
        "--trials-dir", str(world.trials),
        "--snapshots-dir", str(world.snapshots),
        "--backup-dir", str(world.backups),
        *extra,
    ]


def _main(world, argv, build=None):
    return cli.main(argv, build_services=build or (lambda context: world.services()))


# --- status (reads files only) ----------------------------------------------------------------------------------


def test_status_before_pre_registration_says_the_header_is_blank_and_shows_the_plan(tmp_path, capsys):
    trials = tmp_path / "trials"
    trials.mkdir()

    code = cli.main(["status", "--ledger", str(REPO_LEDGER), "--trials-dir", str(trials)])

    out = capsys.readouterr().out
    assert code == 0
    assert "BLANK" in out and "pre-registration" in out
    assert "72" in out
    for cell in catalog.HELDOUT_CELLS:
        assert cell in out


def test_status_after_pre_registration_shows_progress_and_the_next_slots(tmp_path, capsys):
    world = World(tmp_path)
    sequence = plan.build_sequence(seed=7)
    world.ledger.write_text(_filled_ledger(sequence), encoding="utf-8")
    (world.trials / "TRIAL-5001.json").write_text(
        json.dumps(
            {"trial_id": "TRIAL-5001", "experiment": {"experiment_id": sequence[0].experiment_id}, "excluded": False}
        ),
        encoding="utf-8",
    )

    code = cli.main(["status", "--ledger", str(world.ledger), "--trials-dir", str(world.trials)])

    out = capsys.readouterr().out
    assert code == 0
    assert "1/72" in out
    assert f"#{sequence[1].position} {sequence[1].cell}" in out  # the next slot to run
    assert "TRIAL-5001" in out and "checkpoint" in out  # it is not in the ledger yet


# --- chunk: refusing to start -----------------------------------------------------------------------------------


def test_a_counted_chunk_refuses_to_start_while_the_header_is_blank(tmp_path, capsys):
    world = World(tmp_path)
    world.ledger.write_text(REPO_LEDGER.read_text(encoding="utf-8"), encoding="utf-8")

    def must_not_be_called(context):
        raise AssertionError("nothing may be built for a chunk that cannot start")

    code = _main(world, ["chunk", "--label", "1", *_args(world)], build=must_not_be_called)

    assert code == 2
    assert "pre-registration" in capsys.readouterr().err
    assert world.harness.calls == []


def test_a_pilot_needs_cells_and_unknown_cells_are_refused_by_name(tmp_path, capsys):
    world = World(tmp_path)

    assert _main(world, ["chunk", "--label", "P1", "--pilot", *_args(world)]) == 2
    assert "--cells" in capsys.readouterr().err

    assert _main(world, ["chunk", "--label", "P1", "--pilot", "--cells", "M1,Z9", *_args(world)]) == 2
    assert "Z9" in capsys.readouterr().err
    assert world.harness.calls == []


def test_a_taken_label_is_refused_with_exit_two_before_any_trial(tmp_path, capsys):
    world = World(tmp_path)

    code = _main(world, ["chunk", "--label", "0", "--pilot", "--cells", "M1", *_args(world)])

    assert code == 2
    assert "already has a row" in capsys.readouterr().err
    assert world.harness.calls == []


# --- chunk: running ---------------------------------------------------------------------------------------------


def test_a_pilot_runs_the_named_cells_in_order_and_reports_the_row_and_commit(tmp_path, capsys):
    world = World(tmp_path)

    code = _main(world, ["chunk", "--label", "P1", "--pilot", "--cells", "M1,L1", *_args(world)])

    out = capsys.readouterr().out
    assert code == 0
    assert [call[0] for call in world.harness.calls] == [
        catalog.HELDOUT_CELLS["M1"].experiment_id,
        catalog.HELDOUT_CELLS["L1"].experiment_id,
    ]
    assert "TRIAL-7001: M1, PASS" in out and "abc1234" in out
    assert world.ledger_text().splitlines()[-1].startswith("| P1 |")


def test_a_pilot_numbers_its_trials_apart_from_the_held_out_ones(tmp_path):
    world = World(tmp_path)

    _main(world, ["chunk", "--label", "P1", "--pilot", "--cells", "M1", *_args(world)])

    assert world.harness.calls[0][1] == cli.PILOT_FIRST_TRIAL
    assert cli.PILOT_FIRST_TRIAL != plan.HELDOUT_FIRST_TRIAL


def test_a_counted_chunk_runs_the_next_slots_of_the_pre_registered_sequence(tmp_path):
    world = World(tmp_path)
    sequence = plan.build_sequence(seed=7)
    world.ledger.write_text(_filled_ledger(sequence), encoding="utf-8")

    code = _main(world, ["chunk", "--label", "1", "--trials", "2", *_args(world)])

    assert code == 0
    assert world.harness.calls[0][1] == plan.HELDOUT_FIRST_TRIAL
    assert [call[0] for call in world.harness.calls] == [sequence[0].experiment_id, sequence[1].experiment_id]


def test_a_chunk_that_stops_early_exits_one_and_says_why(tmp_path, capsys):
    world = World(tmp_path, change={1: {"excluded": True, "excluded_reason": "the host slept"}})

    code = _main(world, ["chunk", "--label", "P1", "--pilot", "--cells", "M1,L1", *_args(world)])

    assert code == 1
    assert "the host slept" in capsys.readouterr().out


def test_a_failed_preflight_exits_two_and_lists_the_failing_checks(tmp_path, capsys):
    world = World(tmp_path)
    world.chunk_checks = [("Tempo answers", lambda probe: Check("Tempo answers", False, "Tempo says 'not ready'"))]

    code = _main(world, ["chunk", "--label", "P1", "--pilot", "--cells", "M1", *_args(world)])

    out = capsys.readouterr().out
    assert code == 2
    assert "FAIL" in out and "Tempo answers" in out and "not ready" in out
    assert world.harness.calls == []


# --- preflight --------------------------------------------------------------------------------------------------


def test_the_preflight_command_prints_every_check_and_exits_one_when_any_fails(tmp_path, capsys):
    world = World(tmp_path)
    world.chunk_checks = [
        ("quiet", lambda probe: Check("quiet", True, "none")),
        ("Tempo answers", lambda probe: Check("Tempo answers", False, "Tempo says 'not ready'")),
    ]

    code = _main(world, ["preflight", "--pilot", "--cells", "M1", *_args(world)])

    out = capsys.readouterr().out
    assert code == 1
    assert "PASS" in out and "FAIL" in out
    assert world.harness.calls == []


def test_the_preflight_command_exits_zero_when_everything_passes(tmp_path):
    world = World(tmp_path)

    assert _main(world, ["preflight", "--pilot", "--cells", "M1", *_args(world)]) == 0


# --- checkpoint (recovery) --------------------------------------------------------------------------------------


def test_the_checkpoint_command_secures_trials_the_ledger_does_not_mention(tmp_path, capsys):
    world = World(tmp_path)
    world.run(slots=[cli_slot("M1")], max_trials=1, label="P1", counted=False, header={})
    world.ledger.write_text(LEDGER, encoding="utf-8")  # the process died before its checkpoint: no row
    world.probe.git_calls.clear()

    code = _main(world, ["checkpoint", "--label", "P2", "--pilot", *_args(world)])

    assert code == 0
    assert world.ledger_text().splitlines()[-1].startswith("| P2 |")
    assert "TRIAL-5001" in capsys.readouterr().out
    assert len(world.probe.commits()) == 1


def test_the_checkpoint_command_with_nothing_waiting_says_so_and_changes_nothing(tmp_path, capsys):
    world = World(tmp_path)

    code = _main(world, ["checkpoint", "--label", "P2", "--pilot", *_args(world)])

    assert code == 0
    assert "nothing" in capsys.readouterr().out
    assert world.ledger_text() == LEDGER
    assert world.probe.commits() == []


# --- the standard checks ----------------------------------------------------------------------------------------


def test_the_standard_checks_cover_every_lesson_and_a_pilot_leaves_out_nothing_but_the_ledger_values(tmp_path):
    world = World(tmp_path)
    context = cli.Context(
        config=world.config(counted=False, label="P1"),
        header={},
        slots=[cli_slot("M1")],
        core_url="http://localhost:18000",
        database_url="postgresql://u:p@h/d",
    )

    names = [name for name, _ in cli.standard_chunk_checks(context)]

    for expected in (
        "no trials waiting for a checkpoint",
        "previous trial's telemetry has aged out",
        "code is the pre-registered code",
        "frozen values match the ledger",
        "disk has room",
        "Core answers",
        "Postgres answers",
        "Tempo answers",
        "no scope failures in Core's log",
        "no chaos objects left",
        "chaos-daemon on every node",
        "no alert firing",
        "kube-state-metrics reporting",
        "target has metric samples",
        "AI worker running",
        "harness mode matches Core",
    ):
        assert expected in names
    assert len(names) == len(set(names))


def test_the_between_trial_checks_leave_out_the_alert_check_because_the_last_trials_own_alert_is_still_resolving(tmp_path):
    world = World(tmp_path)
    context = cli.Context(
        config=world.config(), header=HEADER, slots=[cli_slot("M1")], core_url="u", database_url="d"
    )

    names = [name for name, _ in cli.standard_trial_checks(context, cli_slot("L1"))]

    assert "no alert firing" not in names
    assert "Tempo answers" in names and "no chaos objects left" in names
