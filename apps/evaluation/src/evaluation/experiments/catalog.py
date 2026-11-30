"""Experiment catalog: the faults trials can inject, plus the
negative control.

Fault magnitude is varied per experiment rather than fixed, so trials
test a range of conditions instead of one memorized recipe -- the same
reason later phases hold out specific magnitudes and target services
rather than splitting trials randomly.
"""
from __future__ import annotations

import math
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

# Applied by the runner itself rather than through Chaos Mesh. `bad_image` patches the Deployment: a broken
# rollout is a change to desired state, not an injected runtime fault, and routing it through Chaos Mesh would
# produce evidence no real bad deploy leaves behind. `load_surge` starts a traffic generator: a fault that
# comes from demand, not from something wrong inside the pod, which is what lets a remediation that adds
# capacity actually remove it (see `_cpu_throttling_by_load`).
SCRIPTED_INJECTORS = frozenset({"bad_image", "load_surge"})

# What the traffic generator runs. A new client, and so a new connection, for every request, as the demo's own
# `loadgen` does on purpose: a keep-alive connection stays on the pod it was opened to, so a replica added by a
# fix would never receive any of the traffic and scaling out could not help. It stops by itself after SECONDS.
# Calibrated on 2026-11-03 against a copy of `payment` with the same image and 250m limit: it reaches the rates
# it is asked for (20 to 88 requests per second); more than about 90 from one process is bounded by Python's GIL.
LOAD_SURGE_SCRIPT = r"""
import os, time, threading, datetime, httpx
url = os.environ["URL"]
rate = float(os.environ["RATE"])
threads = int(os.environ["THREADS"])
seconds = float(os.environ["SECONDS"])
ctx = httpx.create_ssl_context()
per = threads / rate
deadline = time.monotonic() + seconds
counts = {"ok": 0, "fail": 0}
lock = threading.Lock()

def worker():
    nxt = time.monotonic()
    while time.monotonic() < deadline:
        try:
            httpx.post(url, timeout=10.0, verify=ctx)
            key = "ok"
        except Exception:
            key = "fail"
        with lock:
            counts[key] += 1
        nxt += per
        wait = nxt - time.monotonic()
        if wait > 0:
            time.sleep(wait)

def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%H:%M:%S")

print(f"load surge start={now()} target={rate:g}rps threads={threads} url={url}", flush=True)
pool = [threading.Thread(target=worker) for _ in range(threads)]
for thread in pool:
    thread.start()
for thread in pool:
    thread.join()
total = counts["ok"] + counts["fail"]
print(f"load surge end={now()} ok={counts['ok']} fail={counts['fail']} achieved={total / seconds:.1f}rps", flush=True)
"""

# The load has to outlive the whole trial, not only detection: the incident opens after ~100 s, the AI answers
# in ~30 s, a person approves, and verification then waits at least 180 s before it can run. If the load
# stopped before the check, throttling would "recover" because demand ended, not because the fix worked.
LOAD_SURGE_DURATION = "900s"
# Where each service takes a request that costs it CPU. Only the services a load fault is defined for.
LOAD_SURGE_PATHS = {"payment": "/charge"}


def load_surge_job_manifest(name: str, fault: FaultDefinition, image: str) -> dict[str, Any]:
    """The Job that sends `rps` requests per second to `fault.service` for the fault's duration.

    `image` is the one the demo's own load generator runs (it has httpx), read from the cluster by the runner.
    The Job stops itself (`activeDeadlineSeconds`) so a trial that dies before its cleanup cannot leave the
    service throttled for every trial after it; the runner deletes it at the end of the trial as well.
    """
    rps = float(fault.parameters["rps"])
    seconds = int(str(fault.parameters.get("duration", LOAD_SURGE_DURATION)).rstrip("s"))
    port = int(fault.parameters.get("port", 8000))
    path = fault.parameters.get("path", LOAD_SURGE_PATHS[fault.service])
    labels = {"app": "load-surge", "incidentgpt/fault": name}
    environment = {
        "URL": f"http://{fault.service}:{port}{path}",
        "RATE": f"{rps:g}",
        "THREADS": str(max(8, math.ceil(rps / 3))),
        "SECONDS": str(seconds),
    }
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name, "namespace": fault.namespace, "labels": labels},
        "spec": {
            "backoffLimit": 0,
            "activeDeadlineSeconds": seconds + 60,
            "ttlSecondsAfterFinished": 900,
            "template": {
                "metadata": {"labels": labels},
                "spec": {
                    "restartPolicy": "Never",
                    "containers": [
                        {
                            "name": "load",
                            "image": image,
                            "imagePullPolicy": "IfNotPresent",
                            "command": ["python", "-u", "-c", LOAD_SURGE_SCRIPT],
                            "env": [{"name": key, "value": value} for key, value in environment.items()],
                            # Its own limit is generous on purpose: a generator that is itself throttled would
                            # send less than it was asked to and make the fault weaker than its label says.
                            "resources": {
                                "requests": {"cpu": "100m", "memory": "64Mi"},
                                "limits": {"cpu": "2000m", "memory": "256Mi"},
                            },
                        }
                    ],
                },
            },
        },
    }


def chaos_manifest(name: str, fault: FaultDefinition) -> tuple[str, dict[str, Any]]:
    """Returns (CRD plural, manifest) for a Chaos Mesh fault."""
    manifest = CHAOS_INJECTORS[fault.injector](name, fault)
    return CHAOS_PLURALS[manifest["kind"]], manifest


def _memory_exhaustion(size: str, service: str = "payment", limit: str = "64Mi") -> ExperimentDefinition:
    # The development experiments are all on `payment` and keep their ids; another service is in the id.
    prefix = "memory-exhaustion" if service == "payment" else f"memory-exhaustion-{service}"
    return ExperimentDefinition(
        experiment_id=f"{prefix}-{size}",
        description=f"StressChaos memory stressor of {size} against {service} ({limit} limit)",
        fault=FaultDefinition(
            category="memory_exhaustion",
            namespace="demo",
            service=service,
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

def _network_latency(latency: str, service: str = "payment") -> ExperimentDefinition:
    prefix = "network-latency" if service == "payment" else f"network-latency-{service}"
    return ExperimentDefinition(
        experiment_id=f"{prefix}-{latency}",
        description=f"NetworkChaos delay of {latency} on {service}, observed by checkout",
        fault=FaultDefinition(
            category="network_latency",
            namespace="demo",
            service=service,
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

    This fault is for DETECTION AND DIAGNOSIS ONLY. The stressor lives inside one pod, and the only action the
    catalogue offers for cpu_throttling is `scale_replicas`, which leaves that pod where it is: the throttling
    ends when the stressor's duration does, whatever anyone approves. Trial 5 (2026-11-03) showed it; a fix
    cannot be verified against it. `_cpu_throttling_by_load` is the fault a remediation can really remove.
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


def _cpu_throttling_by_load(service: str, rps: int) -> ExperimentDefinition:
    """Traffic sent straight to `service` at `rps` requests per second, past what its 250m CPU limit serves.

    The cause is demand, as in a real surge, so adding capacity removes it: the traffic is split across the
    replicas, each carries less, and they stop being throttled while the load keeps running. Measured on
    2026-11-03 against a copy of `payment` (same image and limits): one pod at 88 requests per second was
    pinned at its limit and 58-100% throttled; after `scale_replicas` to 2 each pod used about 0.14 of a core
    and was about 33% throttled, under the 0.5 bound verification uses, with the load still running.

    The traffic goes to the service directly, not through `checkout`: a request costs `checkout` about three
    times what it costs `payment`, so loading it through `checkout` would throttle `checkout` first.
    """
    return ExperimentDefinition(
        experiment_id=f"cpu-throttling-load-{service}-{rps}rps",
        description=(
            f"{rps} requests per second sent straight to {service}, a new connection each, "
            "past what its 250m CPU limit serves"
        ),
        fault=FaultDefinition(
            category="cpu_throttling",
            namespace="demo",
            service=service,
            parameters={"rps": rps, "duration": LOAD_SURGE_DURATION},
            injector="load_surge",
            taxonomy_status="known",
            acceptable_labels=("cpu_throttling",),
        ),
        detection_timeout_seconds=DETECTION_TIMEOUT,
    )


# 80 requests per second: one payment pod throttles clearly (about 0.85 of periods, between the 60 rps
# measurement of 0.6 and the 88 rps one of 1.0), and two pods split it to well under the 0.5 bound. Whether it
# is a development or a held-out condition is decided at the threshold freeze, like the others.
CPU_THROTTLING_LOAD_PAYMENT_80 = _cpu_throttling_by_load("payment", 80)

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


def _failed_deployment(service: str, image: str, variant: str | None = None) -> ExperimentDefinition:
    return ExperimentDefinition(
        experiment_id=f"failed-deployment-{service}" + (f"-{variant}" if variant else ""),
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


# --- The held-out cells of the final evaluation (docs/experiments/heldout-campaign.md) -------------------------------
#
# New conditions only: no recipe below was run in development (tests/test_catalog_heldout.py proves it against the
# trial files). Each is a parameter change on an injector that already exists. They stay proposals until the pilots
# confirm that the fault happens and can be observed; a pilot validates the apparatus and never changes the system.
#
# The unknown fault keeps its target on `checkout`: it is the one service that resolves other services by name, so a
# DNS partition on `payment` or `inventory` would produce no visible fault at all. Its new conditions are durations.


def _dependency_outage_for(callee: str, duration: str) -> ExperimentDefinition:
    return ExperimentDefinition(
        experiment_id=f"dependency-outage-{callee}-{duration}",
        description=f"checkout partitioned from {callee} for {duration}; {callee} itself stays healthy",
        fault=FaultDefinition(
            category="dependency_outage",
            namespace="demo",
            service=callee,
            parameters={"caller": "checkout", "callee": callee, "duration": duration},
            injector="network_partition",
            observed_on="checkout",
            taxonomy_status="known",
            acceptable_labels=("dependency_outage",),
        ),
        detection_timeout_seconds=DETECTION_TIMEOUT,
    )


def _unknown_fault_dns(duration: str) -> ExperimentDefinition:
    return ExperimentDefinition(
        experiment_id=f"unknown-fault-dns-{duration}",
        description=f"demo namespace partitioned from kube-dns for {duration}; a class the rules cannot express",
        fault=FaultDefinition(
            category="dns_failure",
            namespace="demo",
            service="checkout",
            parameters={"duration": duration},
            injector="dns_partition",
            taxonomy_status="unknown_to_rules",
            acceptable_labels=("dns_failure", "dns_resolution_failure"),
        ),
        detection_timeout_seconds=DETECTION_TIMEOUT,
    )


# `checkout` has never been the target of a control (`negative-control` is on payment, the second on inventory).
NEGATIVE_CONTROL_CHECKOUT = ExperimentDefinition(
    experiment_id="negative-control-checkout",
    description="No fault injected; investigation opened on checkout, which no development control used",
    fault=FaultDefinition(
        category=None,
        namespace="demo",
        service="checkout",
        parameters={},
        taxonomy_status="known",
        acceptable_labels=(),
    ),
    convergence_seconds=45,
)

HELDOUT_CELLS: dict[str, ExperimentDefinition] = {
    "M1": _memory_exhaustion("150MB", "inventory", "128Mi"),
    "M2": _memory_exhaustion("200MB", "checkout", "128Mi"),
    "L1": _network_latency("750ms"),
    "L2": _network_latency("750ms", "inventory"),
    "C1": CPU_THROTTLING_PAYMENT_60,
    "C2": CPU_THROTTLING_INVENTORY_100,
    "D1": _dependency_outage_for("payment", "180s"),
    "D2": _dependency_outage_for("inventory", "180s"),
    "F1": _failed_deployment("checkout", "incidentgpt/demo-service:v0-heldout-missing"),
    "F2": _failed_deployment(
        "payment", "registry.invalid/incidentgpt-demo/payment:v1", variant="unresolvable-registry"
    ),
    "U1": _unknown_fault_dns("240s"),
    "U2": _unknown_fault_dns("180s"),
    "N1": NEGATIVE_CONTROL_CHECKOUT,
}

# Trials per cell: five known classes x 10, the unknown fault x 8, negative controls x 14 = 72.
HELDOUT_SLOTS: dict[str, int] = {
    "M1": 5, "M2": 5, "L1": 5, "L2": 5, "C1": 5, "C2": 5, "D1": 5, "D2": 5, "F1": 5, "F2": 5,
    "U1": 4, "U2": 4,
    "N1": 14,
}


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
        CPU_THROTTLING_LOAD_PAYMENT_80,
        DEPENDENCY_OUTAGE_INVENTORY,
        DEPENDENCY_OUTAGE_PAYMENT,
        FAILED_DEPLOYMENT_PAYMENT,
        FAILED_DEPLOYMENT_INVENTORY,
        UNKNOWN_FAULT_DNS,
        NEGATIVE_CONTROL,
        NEGATIVE_CONTROL_INVENTORY,
        *HELDOUT_CELLS.values(),
    )
}
