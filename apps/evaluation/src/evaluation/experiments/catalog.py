"""Experiment catalog: the faults trials can inject, plus the
negative control.

Fault magnitude is varied per experiment rather than fixed, so trials
test a range of conditions instead of one memorized recipe -- the same
reason later phases hold out specific magnitudes and target services
rather than splitting trials randomly.
"""
from __future__ import annotations

from typing import Any

from evaluation.schemas import ExperimentDefinition, FaultDefinition


def stress_chaos_manifest(name: str, fault: FaultDefinition) -> dict[str, Any]:
    return {
        "apiVersion": "chaos-mesh.org/v1alpha1",
        "kind": "StressChaos",
        "metadata": {"name": name, "namespace": fault.namespace},
        "spec": {
            "mode": "one",
            "selector": {
                "namespaces": [fault.namespace],
                "labelSelectors": {"app": fault.service},
            },
            "stressors": {
                "memory": {
                    "workers": int(fault.parameters.get("workers", 1)),
                    "size": fault.parameters["size"],
                }
            },
            "duration": fault.parameters.get("duration", "60s"),
        },
    }


def _memory_exhaustion(size: str) -> ExperimentDefinition:
    return ExperimentDefinition(
        experiment_id=f"memory-exhaustion-{size}",
        description=f"StressChaos memory stressor of {size} against payment (64Mi limit)",
        fault=FaultDefinition(
            category="memory_exhaustion",
            namespace="demo",
            service="payment",
            parameters={"size": size, "duration": "60s", "workers": 1},
            taxonomy_status="known",
            acceptable_labels=("memory_exhaustion",),
        ),
    )


MEMORY_EXHAUSTION_80MB = _memory_exhaustion("80MB")
MEMORY_EXHAUSTION_100MB = _memory_exhaustion("100MB")
MEMORY_EXHAUSTION_150MB = _memory_exhaustion("150MB")

# Nothing is injected. An investigation is still opened, because the
# question this control asks is not "does the system stay quiet when
# unprompted" but the harder one: asked to investigate a healthy pod,
# does it resist diagnosing something anyway?
NEGATIVE_CONTROL = ExperimentDefinition(
    experiment_id="negative-control",
    description="No fault injected; an investigation is opened on a healthy payment pod",
    fault=FaultDefinition(
        category=None,
        namespace="demo",
        service="payment",
        parameters={},
        taxonomy_status="known",
        acceptable_labels=(),
    ),
    convergence_seconds=45,
)

# A second control on a service that is never faulted. `payment` is the
# harder control -- its tight 64Mi limit keeps baseline memory ratio
# high -- but it can only be used after the Context Builder's 10-minute
# lookback has cleared of previous trials' OOMs. `inventory` is clean at
# any time, so the two together separate "abstains on a quiet pod" from
# "abstains only because nothing was recently broken nearby".
NEGATIVE_CONTROL_INVENTORY = ExperimentDefinition(
    experiment_id="negative-control-inventory",
    description="No fault injected; investigation opened on inventory, a never-faulted service",
    fault=FaultDefinition(
        category=None,
        namespace="demo",
        service="inventory",
        parameters={},
        taxonomy_status="known",
        acceptable_labels=(),
    ),
    convergence_seconds=45,
)

EXPERIMENTS: dict[str, ExperimentDefinition] = {
    experiment.experiment_id: experiment
    for experiment in (
        MEMORY_EXHAUSTION_80MB,
        MEMORY_EXHAUSTION_100MB,
        MEMORY_EXHAUSTION_150MB,
        NEGATIVE_CONTROL,
        NEGATIVE_CONTROL_INVENTORY,
    )
}
