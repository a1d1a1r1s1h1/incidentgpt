"""The held-out cells of the final evaluation (docs/experiments/heldout-campaign.md).

The Project Manager's standard is **new conditions only**: no held-out trial runs a recipe that was run in
development. These tests pin what each cell is, that none of them was ever run before, and that the 72 slots add up,
so the cells cannot drift into something a development trial already covered, or silently lose a trial.
"""
from __future__ import annotations

import json
import pathlib

import pytest
from evaluation import cli
from evaluation.experiments import catalog

TRIALS = pathlib.Path(__file__).resolve().parents[1] / "trials"
# Development conditions whose trials are not in the trials directory of this branch (the CPU development trials of
# 2026-11-03 were recorded elsewhere), so the directory scan alone could not see them.
DEVELOPMENT_ELSEWHERE = {"cpu-throttling-payment-100pct", "cpu-throttling-load-payment-80rps"}
# The faults whose alert has to fire inside the fault itself: a fault shorter than the alert's window and hold looks
# like a detection failure (the 120 s case in the catalogue).
ALERT_INJECTORS = {"network_delay", "network_partition", "dns_partition"}
MINIMUM_ALERTED_SECONDS = 150


def _development_ids() -> set[str]:
    ids = {
        json.loads(path.read_text(encoding="utf-8"))["experiment"]["experiment_id"]
        for path in TRIALS.glob("*.json")
    }
    assert ids, "no development trials found: the guard would pass for the wrong reason"
    return ids | DEVELOPMENT_ELSEWHERE


def _recipe(experiment) -> tuple:
    fault = experiment.fault
    return (fault.category, fault.service, fault.injector, tuple(sorted((k, str(v)) for k, v in fault.parameters.items())))


def test_there_are_thirteen_cells_and_they_are_all_runnable_experiments():
    assert set(catalog.HELDOUT_CELLS) == {
        "M1", "M2", "L1", "L2", "C1", "C2", "D1", "D2", "F1", "F2", "U1", "U2", "N1",
    }
    for cell, experiment in catalog.HELDOUT_CELLS.items():
        assert catalog.EXPERIMENTS[experiment.experiment_id] is experiment, cell


def test_the_slots_add_up_to_72_trials():
    slots = catalog.HELDOUT_SLOTS
    assert set(slots) == set(catalog.HELDOUT_CELLS)
    assert sum(slots.values()) == 72
    known = sum(slots[cell] for cell in ("M1", "M2", "L1", "L2", "C1", "C2", "D1", "D2", "F1", "F2"))
    assert (known, slots["U1"] + slots["U2"], slots["N1"]) == (50, 8, 14)
    # Each known class gets ten trials, spread over its two cells.
    for first, second in (("M1", "M2"), ("L1", "L2"), ("C1", "C2"), ("D1", "D2"), ("F1", "F2")):
        assert slots[first] + slots[second] == 10


def test_no_held_out_experiment_id_was_ever_run_in_development():
    heldout = {experiment.experiment_id for experiment in catalog.HELDOUT_CELLS.values()}
    assert heldout & _development_ids() == set()


def test_no_held_out_recipe_equals_a_development_recipe():
    development = _development_ids()
    development_recipes = {
        _recipe(experiment) for experiment_id, experiment in catalog.EXPERIMENTS.items() if experiment_id in development
    }
    for cell, experiment in catalog.HELDOUT_CELLS.items():
        assert _recipe(experiment) not in development_recipes, f"{cell} repeats a development recipe"


@pytest.mark.parametrize(
    ("cell", "category", "service", "key", "value"),
    [
        ("M1", "memory_exhaustion", "inventory", "size", "150MB"),
        ("M2", "memory_exhaustion", "checkout", "size", "200MB"),
        ("L1", "network_latency", "payment", "latency", "750ms"),
        ("L2", "network_latency", "inventory", "latency", "750ms"),
        ("C1", "cpu_throttling", "payment", "load", 60),
        ("C2", "cpu_throttling", "inventory", "load", 100),
        ("D1", "dependency_outage", "payment", "duration", "180s"),
        ("D2", "dependency_outage", "inventory", "duration", "180s"),
        ("U1", "dns_failure", "checkout", "duration", "240s"),
        ("U2", "dns_failure", "checkout", "duration", "180s"),
    ],
)
def test_each_cell_is_the_condition_the_plan_names(cell, category, service, key, value):
    fault = catalog.HELDOUT_CELLS[cell].fault
    assert (fault.category, fault.service) == (category, service)
    assert fault.parameters[key] == value


def test_the_memory_cells_exceed_their_own_container_limit():
    # inventory and checkout have 128Mi limits; a stressor below the limit would not exhaust anything.
    for cell, megabytes in (("M1", 150), ("M2", 200)):
        size = catalog.HELDOUT_CELLS[cell].fault.parameters["size"]
        assert int(size.removesuffix("MB")) == megabytes > 128


def test_the_dependency_cells_partition_checkout_from_the_callee():
    for cell, callee in (("D1", "payment"), ("D2", "inventory")):
        fault = catalog.HELDOUT_CELLS[cell].fault
        assert fault.parameters["caller"] == "checkout"
        assert fault.parameters["callee"] == callee


def test_the_failed_deployment_cells_use_new_targets_or_a_new_failure_surface():
    checkout = catalog.HELDOUT_CELLS["F1"].fault
    registry = catalog.HELDOUT_CELLS["F2"].fault
    assert checkout.service == "checkout"
    assert (registry.service, registry.parameters["image"].split("/")[0]) == ("payment", "registry.invalid")
    assert checkout.injector == registry.injector == "bad_image"


def test_the_control_is_on_a_service_no_development_control_used():
    control = catalog.HELDOUT_CELLS["N1"].fault
    assert (control.category, control.service) == (None, "checkout")
    assert control.service not in {
        catalog.NEGATIVE_CONTROL.fault.service,
        catalog.NEGATIVE_CONTROL_INVENTORY.fault.service,
    }


def test_run_all_never_includes_a_held_out_cell():
    # `run all` is a development command: running a held-out cell there would use the condition up before the
    # campaign is pre-registered, and it could not be held out afterwards.
    selected = cli.expand_experiments(["all"])
    heldout = {experiment.experiment_id for experiment in catalog.HELDOUT_CELLS.values()}
    assert selected
    assert not heldout & set(selected)
    # Everything that is not held out is still in it.
    assert set(selected) == set(catalog.EXPERIMENTS) - heldout


def test_a_held_out_cell_can_still_be_named_explicitly():
    # The chunk runner names the cell it is about to run.
    name = catalog.HELDOUT_CELLS["M1"].experiment_id
    assert cli.expand_experiments([name]) == [name]


def test_every_alerted_fault_outlives_the_alert_that_has_to_catch_it():
    for cell, experiment in catalog.HELDOUT_CELLS.items():
        fault = experiment.fault
        if fault.injector in ALERT_INJECTORS:
            seconds = int(str(fault.parameters["duration"]).removesuffix("s"))
            assert seconds >= MINIMUM_ALERTED_SECONDS, f"{cell}: {seconds} s is shorter than its alert needs"
