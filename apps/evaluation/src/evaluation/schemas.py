"""Experiment, fault and trial-record shapes.

A trial record is the unit of evidence behind every reported number,
so it carries its own provenance: which fault was injected, which
frozen evidence snapshot the diagnosis was made from, and which
version of the correlation rules produced it. A result that cannot be
traced back to those three things cannot be defended later.
"""
from __future__ import annotations

import dataclasses
import datetime
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class FaultDefinition:
    """A fault to inject. `category` is the ground truth.

    `category` is None for a negative control: nothing is injected and
    the correct behaviour is to abstain.
    """

    category: str | None
    namespace: str
    service: str
    parameters: dict[str, Any] = field(default_factory=dict)
    # How the fault is applied. Named explicitly rather than inferred
    # from `category`, because the mapping is not one-to-one: the
    # unknown-fault trial uses a network partition but must not be
    # labelled a network fault, and failed_deployment is scripted
    # rather than injected through Chaos Mesh at all.
    injector: str = "stress_chaos"
    # Where the incident is expected to surface, when that is not the
    # service the fault is applied to. Delaying `payment` is observed
    # by `checkout`, which is the one whose requests get slow: the
    # delayed service itself looks perfectly healthy. Defaults to
    # `service`, which is right for faults a pod suffers directly.
    observed_on: str | None = None
    # `known` vs `unknown_to_rules`: an unknown fault is expected to
    # exercise abstention rather than produce a taxonomy label.
    taxonomy_status: str = "known"
    # Diagnoses are normalized against these before scoring, so a
    # correct answer phrased differently is not counted wrong.
    acceptable_labels: tuple[str, ...] = ()

    @property
    def observed_service(self) -> str:
        return self.observed_on or self.service


@dataclass(frozen=True)
class ExperimentDefinition:
    experiment_id: str
    description: str
    fault: FaultDefinition
    # Seconds to wait for the pipeline to open an incident and correlate.
    detection_timeout_seconds: int = 120
    # Extra settle time so later enrichment ticks can re-rank before
    # the trial's prediction is read.
    convergence_seconds: int = 75


def to_jsonable(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {key: to_jsonable(item) for key, item in dataclasses.asdict(value).items()}
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [to_jsonable(item) for item in value]
    return value
