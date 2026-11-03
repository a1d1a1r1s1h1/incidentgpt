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


def _stressors(fault: FaultDefinition) -> dict[str, Any]:
    """The Chaos Mesh `stressors` block. Memory unless the fault says `stressor: cpu`.

    A CPU stressor runs inside the target container's own cgroup, so it competes with the
    application for the container's CPU limit (250m on the demo services) and the container is
    throttled -- which is the failure this class is about.
    """
    workers = int(fault.parameters.get("workers", 1))
    if fault.parameters.get("stressor", "memory") == "cpu":
        return {"cpu": {"workers": workers, "load": int(fault.parameters.get("load", 100))}}
    return {"memory": {"workers": workers, "size": fault.parameters["size"]}}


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
            "stressors": _stressors(fault),
            "duration": fault.parameters.get("duration", "60s"),
        },
    }


# Long enough for the metric-based alerts to fire.
#
# The latency and error-rate rules average over a 2-minute window and
# then hold `for: 30s`, so nothing can fire until roughly 150 seconds
# in. A 120-second fault expired before its own alert could trigger,
# and the trial recorded zero incidents opened -- a detection gap that
# looked exactly like the pipeline failing to notice. The fault has to
# outlive the window that measures it.
FAULT_DURATION = "300s"
DETECTION_TIMEOUT = 300


def _selector(fault: FaultDefinition, service: str | None = None) -> dict[str, Any]:
    return {
        "namespaces": [fault.namespace],
        "labelSelectors": {"app": service or fault.service},
    }


def network_delay_manifest(name: str, fault: FaultDefinition) -> dict[str, Any]:
    """Delays traffic at the dependency, not at the caller.

    The caller has to stay healthy for this to be a latency fault at
    all: if `checkout` itself were slowed, the extra time would show up
    as the caller's own work and the trace would look like local
    slowness rather than a wait on a dependency.

    `direction: to` is the only legal value with no `target` -- Chaos
    Mesh's admission webhook rejects `from` and `both` outright, since
    netem can only shape traffic on an interface it owns. It is also
    the direction that matters here: delaying what payment sends back
    is precisely what checkout experiences as a slow dependency.
    """
    return {
        "apiVersion": "chaos-mesh.org/v1alpha1",
        "kind": "NetworkChaos",
        "metadata": {"name": name, "namespace": fault.namespace},
        "spec": {
            "action": "delay",
            "mode": "all",
            "selector": _selector(fault),
            "direction": "to",
            "delay": {
                "latency": fault.parameters["latency"],
                "correlation": "0",
                "jitter": fault.parameters.get("jitter", "0ms"),
            },
            "duration": fault.parameters.get("duration", "90s"),
        },
    }


def network_partition_manifest(name: str, fault: FaultDefinition) -> dict[str, Any]:
    """Cuts the caller off from one dependency.

    A partition, not a pod kill: `pod-failure` swaps in a pause image,
    which needs a registry pull that a disconnected kind cluster cannot
    be relied on to serve. A partition needs nothing pulled, and it
    produces the more interesting evidence besides -- the dependency
    stops answering without ever reporting that it is unwell.
    """
    return {
        "apiVersion": "chaos-mesh.org/v1alpha1",
        "kind": "NetworkChaos",
        "metadata": {"name": name, "namespace": fault.namespace},
        "spec": {
            "action": "partition",
            "mode": "all",
            "selector": _selector(fault, fault.parameters["caller"]),
            "direction": "to",
            "target": {"mode": "all", "selector": _selector(fault, fault.parameters["callee"])},
            "duration": fault.parameters.get("duration", "90s"),
        },
    }


def dns_partition_manifest(name: str, fault: FaultDefinition) -> dict[str, Any]:
    """Cuts the demo namespace off from cluster DNS.

    This is the unknown-fault injector. Chaos Mesh's DNSChaos would be
    the direct expression of it but needs the chaos-dns-server
    component installed; partitioning kube-dns produces the same
    observable failure -- names stop resolving -- with nothing extra to
    deploy.
    """
    return {
        "apiVersion": "chaos-mesh.org/v1alpha1",
        "kind": "NetworkChaos",
        "metadata": {"name": name, "namespace": fault.namespace},
        "spec": {
            "action": "partition",
            "mode": "all",
            "selector": _selector(fault),
            "direction": "to",
            "target": {
                "mode": "all",
                "selector": {
                    "namespaces": ["kube-system"],
                    "labelSelectors": {"k8s-app": "kube-dns"},
                },
            },
            "duration": fault.parameters.get("duration", "90s"),
        },
    }


# Chaos Mesh CRD plural per kind, so the runner creates and deletes the
# resource it actually built rather than assuming StressChaos.
CHAOS_PLURALS = {
    "StressChaos": "stresschaos",
    "NetworkChaos": "networkchaos",
    "PodChaos": "podchaos",
}

CHAOS_INJECTORS = {
    "stress_chaos": stress_chaos_manifest,
    "network_delay": network_delay_manifest,
    "network_partition": network_partition_manifest,
    "dns_partition": dns_partition_manifest,
}

# Applied by patching the Deployment rather than through Chaos Mesh: a
# broken rollout is a change to desired state, not an injected runtime
# fault, and routing it through Chaos Mesh would produce evidence no
# real bad deploy leaves behind.
SCRIPTED_INJECTORS = frozenset({"bad_image"})


def chaos_manifest(name: str, fault: FaultDefinition) -> tuple[str, dict[str, Any]]:
    """Returns (CRD plural, manifest) for a Chaos Mesh fault."""
    manifest = CHAOS_INJECTORS[fault.injector](name, fault)
    return CHAOS_PLURALS[manifest["kind"]], manifest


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

def _network_latency(latency: str) -> ExperimentDefinition:
    return ExperimentDefinition(
        experiment_id=f"network-latency-{latency}",
        description=f"NetworkChaos delay of {latency} on payment, observed by checkout",
        fault=FaultDefinition(
            category="network_latency",
            namespace="demo",
            service="payment",
            parameters={"latency": latency, "duration": FAULT_DURATION},
            injector="network_delay",
            observed_on="checkout",
            taxonomy_status="known",
            acceptable_labels=("network_latency",),
        ),
        detection_timeout_seconds=DETECTION_TIMEOUT,
    )


# 750ms is deliberately absent here: it is the held-out magnitude for
# the final evaluation, so headline numbers are not reported on a
# condition the system was developed against.
NETWORK_LATENCY_300MS = _network_latency("300ms")
NETWORK_LATENCY_500MS = _network_latency("500ms")

def _cpu_throttling(service: str, load: int) -> ExperimentDefinition:
    """A CPU stressor inside `service`'s container, throttled against its 250m limit.

    The incident opens through `DemoContainerCpuThrottled` (`failure_family: cpu_throttling`, throttled
    periods above 0.5 for 30 s; infra/observability/webhook-receiver/k8s). It had to be added: the
    first live trial (2026-11-03) held payment at 99% throttled periods and the p95-latency alert
    (`DemoHighRequestLatency`) never fired, because a throttled demo service still answers in under
    250 ms, so no incident opened. The correlation rules then tell CPU throttling from network
    latency by the throttled-periods ratio (`cpu_throttled_pct`), as before.
    """
    return ExperimentDefinition(
        experiment_id=f"cpu-throttling-{service}-{load}pct",
        description=(
            f"StressChaos CPU stressor (1 worker, {load}% load) inside {service}, "
            "throttled against its 250m CPU limit"
        ),
        fault=FaultDefinition(
            category="cpu_throttling",
            namespace="demo",
            service=service,
            parameters={
                "stressor": "cpu",
                "workers": 1,
                "load": load,
                "duration": FAULT_DURATION,
            },
            injector="stress_chaos",
            taxonomy_status="known",
            acceptable_labels=("cpu_throttling",),
        ),
        detection_timeout_seconds=DETECTION_TIMEOUT,
    )


# Which of these are development conditions and which are held out for the final evaluation is decided
# at the threshold freeze, after pilot trials show what each one produces (as 750ms was for latency).
CPU_THROTTLING_PAYMENT_100 = _cpu_throttling("payment", 100)
CPU_THROTTLING_PAYMENT_60 = _cpu_throttling("payment", 60)
CPU_THROTTLING_INVENTORY_100 = _cpu_throttling("inventory", 100)

DEPENDENCY_OUTAGE_INVENTORY = ExperimentDefinition(
    experiment_id="dependency-outage-inventory",
    description="checkout partitioned from inventory; inventory itself stays healthy",
    fault=FaultDefinition(
        category="dependency_outage",
        namespace="demo",
        service="inventory",
        parameters={"caller": "checkout", "callee": "inventory", "duration": FAULT_DURATION},
        injector="network_partition",
        observed_on="checkout",
        taxonomy_status="known",
        acceptable_labels=("dependency_outage",),
    ),
    detection_timeout_seconds=DETECTION_TIMEOUT,
)

DEPENDENCY_OUTAGE_PAYMENT = ExperimentDefinition(
    experiment_id="dependency-outage-payment",
    description="checkout partitioned from payment; payment itself stays healthy",
    fault=FaultDefinition(
        category="dependency_outage",
        namespace="demo",
        service="payment",
        parameters={"caller": "checkout", "callee": "payment", "duration": FAULT_DURATION},
        injector="network_partition",
        observed_on="checkout",
        taxonomy_status="known",
        acceptable_labels=("dependency_outage",),
    ),
    detection_timeout_seconds=DETECTION_TIMEOUT,
)


def _failed_deployment(service: str, image: str) -> ExperimentDefinition:
    return ExperimentDefinition(
        experiment_id=f"failed-deployment-{service}",
        description=f"Rolls {service} to {image}, an image tag that does not exist",
        fault=FaultDefinition(
            category="failed_deployment",
            namespace="demo",
            service=service,
            parameters={"image": image},
            injector="bad_image",
            taxonomy_status="known",
            acceptable_labels=("failed_deployment",),
        ),
    )


FAILED_DEPLOYMENT_PAYMENT = _failed_deployment(
    "payment", "incidentgpt/demo-service:does-not-exist"
)
FAILED_DEPLOYMENT_INVENTORY = _failed_deployment(
    "inventory", "incidentgpt/demo-service:v0-nonexistent"
)

# The unknown-fault trial. DNS resolution failure sits outside the v1
# taxonomy on purpose: no rule can express it, so the only route to a
# correct answer is the LLM proposing one -- or an honest abstention.
# `acceptable_labels` carries both phrasings so a right answer is not
# scored wrong for wording, and `taxonomy_status` keeps it out of the
# known-class accuracy figure.
#
# Ranking dependency_outage here would not be absurd -- a name that
# will not resolve does look like an unreachable dependency -- but it
# is still the wrong root cause. Recording that is the point of the
# trial, not a flaw in it.
UNKNOWN_FAULT_DNS = ExperimentDefinition(
    experiment_id="unknown-fault-dns",
    description="demo namespace partitioned from kube-dns; a class the rules cannot express",
    fault=FaultDefinition(
        category="dns_failure",
        namespace="demo",
        service="checkout",
        parameters={"duration": FAULT_DURATION},
        injector="dns_partition",
        taxonomy_status="unknown_to_rules",
        acceptable_labels=("dns_failure", "dns_resolution_failure"),
    ),
    detection_timeout_seconds=DETECTION_TIMEOUT,
)


EXPERIMENTS: dict[str, ExperimentDefinition] = {
    experiment.experiment_id: experiment
    for experiment in (
        MEMORY_EXHAUSTION_80MB,
        MEMORY_EXHAUSTION_100MB,
        MEMORY_EXHAUSTION_150MB,
        NETWORK_LATENCY_300MS,
        NETWORK_LATENCY_500MS,
        CPU_THROTTLING_PAYMENT_100,
        CPU_THROTTLING_PAYMENT_60,
        CPU_THROTTLING_INVENTORY_100,
        DEPENDENCY_OUTAGE_INVENTORY,
        DEPENDENCY_OUTAGE_PAYMENT,
        FAILED_DEPLOYMENT_PAYMENT,
        FAILED_DEPLOYMENT_INVENTORY,
        UNKNOWN_FAULT_DNS,
        NEGATIVE_CONTROL,
        NEGATIVE_CONTROL_INVENTORY,
    )
}
