"""Live experiment mode.

One trial is: check the target is healthy, record ground truth, inject
(or, for a negative control, deliberately open an investigation into a
healthy pod), wait for the pipeline to detect and correlate, freeze an
evidence snapshot, score against ground truth, and write a trial
record.

Ground truth is written down *before* the fault is injected and the
prediction is read only afterwards, so there is no path by which
scoring can be influenced by the result.
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import pathlib
import re
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx
import psycopg
from kubernetes import client as k8s_client
from kubernetes import config as k8s_config
from incidentgpt import diagnosis
from psycopg.rows import dict_row

from evaluation import trace_store
from evaluation.experiments.catalog import SCRIPTED_INJECTORS, chaos_manifest, load_surge_job_manifest
from evaluation.schemas import ExperimentDefinition, to_jsonable
from evaluation.scoring import trial as trial_scoring

logger = logging.getLogger(__name__)

CHAOS_GROUP = "chaos-mesh.org"
CHAOS_VERSION = "v1alpha1"

# Must match the Context Builder's lookback: a negative control run
# while a previous trial's OOM rows are still inside that window would
# "correctly" diagnose them, scoring a false positive that is really
# contamination.
LOOKBACK_MINUTES = 10

# How far past its own budget a trial may run before its wall clock is
# treated as evidence that the host or cluster stopped, rather than
# that the system under test was slow. Generous, because the point is
# to catch a suspend measured in tens of minutes, not ordinary jitter.
STALL_MARGIN_SECONDS = 300

_INVALID_NAME_CHARS = re.compile(r"[^a-z0-9.-]+")


INTERNAL_TOKEN_ENV = "INCIDENTGPT_INTERNAL_TOKEN"

CORE_NAMESPACE = "incidentgpt"
CORE_POD_PREFIX = "incidentgpt-core-"
# Extra seconds of Core's log read before a trial's start, so a clock difference between this host and the cluster
# can never hide a failure at the edge of the window (lines before the start are filtered out by timestamp anyway).
LOG_WINDOW_MARGIN_SECONDS = 120


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def internal_headers(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """The bearer token Core's /internal/* routes require (Task 24), from the environment. Empty without one:
    Core then refuses the call, which is the right outcome, not a default to invent."""
    token = (os.environ if env is None else env).get(INTERNAL_TOKEN_ENV)
    return {"Authorization": f"Bearer {token}"} if token else {}


def evidence_is_empty(evidence_summary: Mapping[str, Any] | None) -> bool:
    """True when the correlation engine was given nothing to judge: no feature has a value.

    Found in chunk 0 of the held-out campaign (docs/experiments/evaluation-validity.md, section 9): with Tempo
    down, scope computation failed for every incident, so the summary came back with every feature None, 0 or
    False and the trial was scored ABSTAINED. An abstention is the system's judgement; this is the apparatus not
    delivering evidence. `log_excerpts` does not count: the rules never score on it (it is for the AI to read), so
    a summary with only excerpts is still empty to the correlation. A quiet, healthy pod is not empty: its ordinary
    non-zero metrics are values.
    """
    for name, feature in (evidence_summary or {}).items():
        if name == "log_excerpts":
            continue
        value = (feature or {}).get("value")
        if value not in (None, False, 0):
            return False
    return True


def trial_budget_seconds(experiment: ExperimentDefinition) -> int:
    """The longest a trial can legitimately take once the fault is in.

    Everything after injection is bounded: the detection timeout, then
    a fixed convergence sleep. Exceeding this by the stall margin means
    wall-clock time passed in which the cluster was not running.
    """
    return (
        experiment.detection_timeout_seconds
        + experiment.convergence_seconds
        + STALL_MARGIN_SECONDS
    )


def chaos_resource_name(experiment_id: str, suffix: str) -> str:
    """Kubernetes object names must be RFC 1123 lowercase, but
    experiment ids carry human-readable magnitudes like `100MB`, so the
    id cannot be used verbatim."""
    slug = _INVALID_NAME_CHARS.sub("-", experiment_id.lower()).strip("-.")
    return f"{slug}-{suffix}"


def case_library_record(eff: diagnosis.EffectiveDiagnosis) -> dict[str, Any]:
    """Whether the incident memory was in front of the model for this trial, and what it was shown (ADR-011),
    in the same shape as a replay record's, so a result with memory and one without cannot be mistaken for
    each other. The rules never read the memory, so a rules diagnosis (including a fallback to the rules
    after the AI failed) says it was not in play."""
    cases = eff.cases or {}
    return {
        "memory": eff.source == "ai",
        "offered": list(cases.get("offered") or []),
        "unavailable": cases.get("unavailable"),
        "as_of": cases.get("as_of"),
        "available": int(cases.get("available") or 0),
    }


def pipeline_record(
    eff: diagnosis.EffectiveDiagnosis, *, mode: str, correlation_result: dict[str, Any] | None
) -> dict[str, Any]:
    """The `pipeline` section of a trial record: which configuration actually made the diagnosis.

    `rules_only` unless the AI decided (ADR-010): a fallback to the rules after the AI failed is still the
    rules' diagnosis, and says why. A trial must never claim `rules_only` when the AI decided, nor `full`
    when it did not.
    """
    provider, _, model = (eff.model or "").partition(":")
    correlation = correlation_result or {}
    return {
        "configuration": "full" if eff.source == "ai" else "rules_only",
        "diagnosis_mode": mode,
        "diagnosis_source": eff.source,
        "diagnosis_label": eff.label,
        "fallback_reason": eff.fallback_reason,
        "provider": provider or None,
        "model": model or None,
        "correlation_version": correlation.get("correlation_version"),
        "abstain_threshold": correlation.get("abstain_threshold"),
        "case_library": case_library_record(eff),
    }


@dataclass
class HarnessConfig:
    database_url: str
    core_url: str
    trials_dir: pathlib.Path
    poll_interval_seconds: int = 5
    # How long a trial waits for the effective diagnosis in ai mode (the AI may still be reasoning) before it
    # records the incident as still pending and excludes the trial. Core settles an unanswered incident to the
    # rules 120 s after convergence, so this is the AI's deadline plus time for the worker and the settle.
    diagnosis_wait_seconds: int = 300


class LiveHarness:
    def __init__(self, config: HarnessConfig) -> None:
        self.config = config
        try:
            k8s_config.load_incluster_config()
        except k8s_config.ConfigException:
            k8s_config.load_kube_config()
        self.core_v1 = k8s_client.CoreV1Api()
        self.apps_v1 = k8s_client.AppsV1Api()
        self.batch_v1 = k8s_client.BatchV1Api()
        self.custom = k8s_client.CustomObjectsApi()
        self._last_fault_injected_at: datetime.datetime | None = None
        self._active_chaos_plural: str | None = None
        self._restore_deployment: dict[str, Any] | None = None
        self._load_job: dict[str, str] | None = None
        self.config.trials_dir.mkdir(parents=True, exist_ok=True)

    # --- cluster helpers --------------------------------------------

    def _pods_for_service(self, namespace: str, service: str) -> list[Any]:
        return self.core_v1.list_namespaced_pod(namespace, label_selector=f"app={service}").items

    def watch_trace_store(self, since: datetime.datetime) -> trace_store.TraceStoreWatch:
        """Whether Core logged a trace store failure since `since`.

        Read from Core's own log: its context builder swallows a failed Tempo search and carries on without the
        trace-derived features, so nothing in the incident or the evidence summary says it happened. A log that
        cannot be read is not reported as clean: completeness cannot then be confirmed, and the trial says so."""
        try:
            pods = self.core_v1.list_namespaced_pod(CORE_NAMESPACE).items
            running = [
                pod.metadata.name
                for pod in pods
                if pod.metadata.name.startswith(CORE_POD_PREFIX)
                and pod.status.phase == "Running"
                and not pod.metadata.deletion_timestamp
            ]
            if len(running) != 1:
                return trace_store.TraceStoreWatch(unreadable=f"expected one running Core pod, found {len(running)}")
            seconds = int((_utcnow() - since).total_seconds()) + LOG_WINDOW_MARGIN_SECONDS
            log = self.core_v1.read_namespaced_pod_log(
                running[0], CORE_NAMESPACE, since_seconds=max(seconds, 1), timestamps=True
            )
        except Exception as error:
            logger.exception("could not read Core's log to confirm the trace store stayed up")
            return trace_store.TraceStoreWatch(unreadable=f"{type(error).__name__}: {error}")
        return trace_store.TraceStoreWatch(failures=trace_store.failures_since(str(log), since))

    def baseline_health_check(self, namespace: str, service: str) -> dict[str, Any]:
        """A trial that starts on an already-broken pod proves nothing,
        so the pre-state is recorded and expected to be healthy."""
        pods = self._pods_for_service(namespace, service)
        if not pods:
            raise RuntimeError(f"no pods found for {namespace}/{service}")

        statuses = []
        for pod in pods:
            for container in pod.status.container_statuses or []:
                statuses.append(
                    {
                        "pod": pod.metadata.name,
                        "ready": bool(container.ready),
                        "restart_count": container.restart_count,
                    }
                )
        return {"healthy": all(status["ready"] for status in statuses), "pods": statuses}

    def inject(self, name: str, experiment: ExperimentDefinition) -> dict[str, Any]:
        fault = experiment.fault
        if fault.injector in SCRIPTED_INJECTORS:
            if fault.injector == "load_surge":
                return self._inject_load_surge(name, fault)
            return self._inject_bad_image(fault)

        plural, manifest = chaos_manifest(name, fault)
        self.custom.create_namespaced_custom_object(
            group=CHAOS_GROUP,
            version=CHAOS_VERSION,
            namespace=fault.namespace,
            plural=plural,
            body=manifest,
        )
        self._active_chaos_plural = plural
        manifest["injection_status"] = self.wait_for_chaos_injected(
            plural, fault.namespace, name
        )
        return manifest

    def wait_for_chaos_injected(
        self, plural: str, namespace: str, name: str, timeout_seconds: int = 60
    ) -> dict[str, Any]:
        """Confirm Chaos Mesh actually applied the fault.

        Creating the custom object only means the API server accepted
        it. Selecting zero pods, or failing to inject into the ones it
        did select, both leave a resource that exists and does nothing
        -- and the trial then measures a cluster where nothing
        happened. Without this check, "the fault was not detected" and
        "the fault was never injected" produce identical trial records,
        and the first reading is the one that blames the system under
        test.
        """
        deadline = time.monotonic() + timeout_seconds
        conditions: dict[str, str] = {}
        while time.monotonic() < deadline:
            try:
                resource = self.custom.get_namespaced_custom_object(
                    group=CHAOS_GROUP,
                    version=CHAOS_VERSION,
                    namespace=namespace,
                    plural=plural,
                    name=name,
                )
            except Exception:
                logger.exception("could not read chaos resource %s/%s", namespace, name)
                break
            conditions = {
                condition["type"]: condition["status"]
                for condition in (resource.get("status") or {}).get("conditions", [])
            }
            if conditions.get("AllInjected") == "True":
                return {"injected": True, "conditions": conditions}
            if conditions.get("Selected") == "False":
                # Nothing matched the selector; waiting cannot fix that.
                break
            time.sleep(2)

        logger.error(
            "chaos %s/%s never reported AllInjected: %s -- this trial measures nothing",
            namespace,
            name,
            conditions,
        )
        return {"injected": False, "conditions": conditions}

    def _inject_bad_image(self, fault: Any) -> dict[str, Any]:
        """Rolls the Deployment onto an image tag that does not exist.

        The current image is captured first so cleanup can put it back.
        Unlike a Chaos Mesh resource, a bad rollout does not expire on
        its own, and a trial that left one behind would poison every
        trial after it rather than only failing itself.
        """
        deployment = self.apps_v1.read_namespaced_deployment(
            name=fault.service, namespace=fault.namespace
        )
        container = deployment.spec.template.spec.containers[0]
        self._restore_deployment = {
            "namespace": fault.namespace,
            "name": fault.service,
            "container": container.name,
            "image": container.image,
        }
        self.apps_v1.patch_namespaced_deployment(
            name=fault.service,
            namespace=fault.namespace,
            body={
                "spec": {
                    "template": {
                        "spec": {
                            "containers": [
                                {"name": container.name, "image": fault.parameters["image"]}
                            ]
                        }
                    }
                }
            },
        )
        return {
            "kind": "DeploymentPatch",
            "target": f"{fault.namespace}/{fault.service}",
            "from_image": container.image,
            "to_image": fault.parameters["image"],
        }

    def _inject_load_surge(self, name: str, fault: Any) -> dict[str, Any]:
        """Starts a traffic generator against the service, in the image the demo's own load generator runs.

        Demand is the cause, so nothing in the service is changed and there is nothing to restore: cleanup
        deletes the Job. The Job also stops itself at the end of the fault's duration, so a trial that dies
        before its cleanup cannot leave the service throttled for every trial after it.
        """
        loadgen = self.apps_v1.read_namespaced_deployment(name="loadgen", namespace=fault.namespace)
        image = loadgen.spec.template.spec.containers[0].image
        manifest = load_surge_job_manifest(name, fault, image)
        self.batch_v1.create_namespaced_job(namespace=fault.namespace, body=manifest)
        self._load_job = {"namespace": fault.namespace, "name": name}
        manifest["injection_status"] = self.wait_for_load_started(fault.namespace, name)
        return manifest

    def wait_for_load_started(self, namespace: str, name: str, timeout_seconds: float = 90) -> dict[str, Any]:
        """Confirm the generator's pod is running. A Job the API server accepted says nothing about traffic: an
        image that cannot start leaves a Job that exists and sends nothing, and the trial would then measure a
        service nobody loaded -- 'not detected' and 'never injected' looking the same."""
        deadline = time.monotonic() + timeout_seconds
        phase = "Pending"
        while time.monotonic() < deadline:
            pods = self.core_v1.list_namespaced_pod(namespace, label_selector=f"job-name={name}").items
            phases = [pod.status.phase for pod in pods]
            if "Running" in phases:
                return {"injected": True, "conditions": {"PodRunning": "True"}}
            if phases:
                phase = phases[0]
            if phase in ("Failed", "Succeeded"):
                break  # it ended before it ever ran; waiting cannot change that
            time.sleep(2)

        logger.error("load surge %s/%s never ran (last phase %s) -- this trial measures nothing", namespace, name, phase)
        return {"injected": False, "conditions": {"PodRunning": "False", "Phase": phase}}

    def cleanup(self, name: str, namespace: str) -> None:
        if self._load_job is not None:
            job = self._load_job
            self._load_job = None
            try:
                self.batch_v1.delete_namespaced_job(
                    name=job["name"], namespace=job["namespace"], propagation_policy="Background"
                )
            except Exception:
                # Loud, because a generator left running keeps the service throttled and every later trial
                # then measures a service that is already under load.
                logger.exception(
                    "COULD NOT STOP the load surge %s/%s -- it keeps the service loaded and later trials are compromised",
                    job["namespace"],
                    job["name"],
                )
            return

        if self._restore_deployment is not None:
            restore = self._restore_deployment
            self._restore_deployment = None
            try:
                self.apps_v1.patch_namespaced_deployment(
                    name=restore["name"],
                    namespace=restore["namespace"],
                    body={
                        "spec": {
                            "template": {
                                "spec": {
                                    "containers": [
                                        {
                                            "name": restore["container"],
                                            "image": restore["image"],
                                        }
                                    ]
                                }
                            }
                        }
                    },
                )
            except Exception:
                # Loud, because an unrestored bad image quietly breaks
                # every later trial instead of failing this one.
                logger.exception(
                    "COULD NOT RESTORE %s/%s to %s -- later trials are compromised",
                    restore["namespace"],
                    restore["name"],
                    restore["image"],
                )
            return

        plural = self._active_chaos_plural
        self._active_chaos_plural = None
        if plural is None:
            return
        try:
            self.custom.delete_namespaced_custom_object(
                group=CHAOS_GROUP,
                version=CHAOS_VERSION,
                namespace=namespace,
                plural=plural,
                name=name,
            )
        except Exception:
            logger.warning("could not delete %s %s/%s", plural, namespace, name)

    def open_investigation(self, namespace: str, service: str) -> str:
        """Negative control path: ask Core to investigate a pod that has
        nothing wrong with it."""
        pods = self._pods_for_service(namespace, service)
        pod_name = pods[0].metadata.name
        payload = {
            "source": "watcher",
            "namespace": namespace,
            "workload": pod_name,
            "failure_family": "negative_control",
            "reason": "NegativeControl",
            "detected_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "raw": {"negative_control": True},
        }
        response = httpx.post(
            f"{self.config.core_url}/internal/incidents/trigger",
            json=payload,
            headers=internal_headers(),
            timeout=120.0,
        )
        response.raise_for_status()
        return pod_name

    # --- incident polling -------------------------------------------

    def count_recent_fault_evidence(self, namespace: str, service: str) -> int:
        """How many fault rows for this service still sit inside the
        Context Builder's lookback window."""
        with psycopg.connect(
            self.config.database_url, row_factory=dict_row, connect_timeout=10
        ) as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    -- Pod rows only. Kubernetes re-emits Event objects when
                    -- they are updated, so a long-resolved BackOff Event can
                    -- reappear with a fresh timestamp and make the window look
                    -- dirty when nothing new broke. Pod-state rows are also
                    -- what actually feeds oom_killed_count and restart_delta,
                    -- so they are what contamination would come through.
                    SELECT count(*) AS recent
                    FROM k8s_resource_events
                    WHERE namespace = %s
                      AND resource_name LIKE %s
                      AND resource_kind = 'Pod'
                      AND reason IN ('OOMKilled', 'CrashLoopBackOff', 'Error')
                      AND "timestamp" >= clock_timestamp() - make_interval(mins => %s)
                    """,
                    (namespace, f"{service}-%", LOOKBACK_MINUTES),
                )
                row = cursor.fetchone()
                if row is None:
                    raise RuntimeError("the count query returned no row")
                return row["recent"]

    def count_recent_incidents(self, namespace: str, service: str) -> int:
        """Incidents already opened on this service inside the lookback.

        Catches the contamination k8s rows cannot see. Latency and error
        faults leave pods Ready with no restarts, so counting Pod rows
        reports a clean window while the telemetry is still full of the
        previous disturbance. An incident is the system's own record
        that something was recently wrong here, whatever its shape.
        """
        with psycopg.connect(
            self.config.database_url, row_factory=dict_row, connect_timeout=10
        ) as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT count(*) AS recent
                    FROM incidents
                    WHERE (fingerprint LIKE %s OR fingerprint LIKE %s)
                      AND detected_at >= clock_timestamp() - make_interval(mins => %s)
                    """,
                    (
                        f"{namespace}:{service}-%",
                        f"{namespace}:{service}:%",
                        LOOKBACK_MINUTES,
                    ),
                )
                row = cursor.fetchone()
                if row is None:
                    raise RuntimeError("the count query returned no row")
                return row["recent"]

    def last_trial_ended_at(self) -> datetime.datetime | None:
        """When the most recent trial finished, from the trial records.

        Read from disk rather than instance state so it survives across
        CLI invocations -- trials are usually run one command at a time.
        """
        latest: datetime.datetime | None = None
        for path in self.config.trials_dir.glob("TRIAL-*.json"):
            try:
                completed = json.loads(path.read_text(encoding="utf-8")).get("completed_at")
            except Exception:
                logger.warning("could not read trial record %s", path)
                continue
            if not completed:
                continue
            ended = datetime.datetime.fromisoformat(completed)
            if latest is None or ended > latest:
                latest = ended
        return latest

    def wait_for_previous_telemetry_to_age_out(self, timeout_seconds: int = 1800) -> dict[str, Any]:
        """Block until no previous trial's fault is inside the lookback.

        Waiting for the previous *incident* to age out is not the same
        thing, and the difference is not academic. An incident's
        detected_at is when the alert fired; the fault kept running for
        minutes afterwards. Two consecutive latency trials passed the
        incident check and still measured p99 baselines of 2465ms and
        1404ms -- the tail of the previous injection -- against a ~1020ms
        incident p99, so both produced a *negative* latency delta while
        500ms of delay was actively being injected.

        The previous trial's completed_at is a safe upper bound for when
        its fault ended, since cleanup runs before the record is
        written.
        """
        ended = self.last_trial_ended_at()
        if ended is None:
            return {"waited_seconds": 0, "previous_trial_ended_at": None}

        clear_at = ended + datetime.timedelta(minutes=LOOKBACK_MINUTES)
        started_waiting = time.monotonic()
        while True:
            remaining = (clear_at - datetime.datetime.now(datetime.timezone.utc)).total_seconds()
            if remaining <= 0 or time.monotonic() - started_waiting >= timeout_seconds:
                break
            logger.info(
                "waiting %.0fs for the previous trial's telemetry to leave the %s-minute lookback",
                remaining,
                LOOKBACK_MINUTES,
            )
            time.sleep(min(30.0, remaining))

        return {
            "waited_seconds": round(time.monotonic() - started_waiting),
            "previous_trial_ended_at": ended.isoformat(),
        }

    def wait_for_quiet_window(
        self, namespace: str, service: str, timeout_seconds: int = 900
    ) -> dict[str, Any]:
        """Block until the target's evidence window is actually clean.

        Every trial needs this, not only the negative controls. A
        control measures false positives only if there is no real fault
        evidence left to find -- but a *fault* trial depends on a clean
        window just as much, because each of its headline features is a
        delta against the pre-incident baseline. Run one while the
        previous disturbance is still inside the lookback and the
        baseline becomes the disturbance: a trial injecting 500ms of
        delay measured a 2711ms p99 baseline against a 1033ms incident
        and produced a *negative* latency delta, so the fault being
        injected registered as an improvement.

        Waiting a fixed wall-clock gap is not enough -- that assumes
        when the last disturbance ended, and an assumption that is
        wrong turns a contaminated trial into a reported result.
        Checking directly is the part that cannot be wrong about it.
        """
        deadline = time.monotonic() + timeout_seconds

        def _measure() -> tuple[int, int]:
            return (
                self.count_recent_fault_evidence(namespace, service),
                self.count_recent_incidents(namespace, service),
            )

        rows, incidents = _measure()
        while (rows or incidents) and time.monotonic() < deadline:
            logger.info(
                "waiting for a quiet window on %s: %s fault row(s), %s incident(s) "
                "still within %s minutes",
                service,
                rows,
                incidents,
                LOOKBACK_MINUTES,
            )
            time.sleep(30)
            rows, incidents = _measure()
        return {
            "clean": not rows and not incidents,
            "recent_fault_rows": rows,
            "recent_incidents": incidents,
        }

    def _incidents_since(
        self, started_at: datetime.datetime, namespace: str, service: str
    ) -> list[dict[str, Any]]:
        with psycopg.connect(
            self.config.database_url, row_factory=dict_row, connect_timeout=10
        ) as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT incident_id, fingerprint, detected_at, enrichment_ticks,
                           correlation_result, evidence_summary, status, scope, diagnosis
                    FROM incidents
                    WHERE detected_at >= %s
                      AND (fingerprint LIKE %s OR fingerprint LIKE %s)
                    ORDER BY detected_at
                    """,
                    # Two shapes, because the fingerprint's workload
                    # segment is whatever the trigger named. Pod-status
                    # triggers name a pod (`demo:checkout-7d8f:...`);
                    # service-level alerts aggregate the pod label away
                    # and name the service (`demo:checkout:...`).
                    # Matching only the pod shape reported zero incidents
                    # for every latency and dependency trial while the
                    # pipeline was in fact opening them -- a harness bug
                    # that looked exactly like a detection failure.
                    (started_at, f"{namespace}:{service}-%", f"{namespace}:{service}:%"),
                )
                return cursor.fetchall()

    def wait_for_correlation(
        self, started_at: datetime.datetime, experiment: ExperimentDefinition
    ) -> list[dict[str, Any]]:
        deadline = time.monotonic() + experiment.detection_timeout_seconds
        namespace = experiment.fault.namespace
        service = experiment.fault.observed_service

        while time.monotonic() < deadline:
            incidents = self._incidents_since(started_at, namespace, service)
            if any(incident.get("correlation_result") for incident in incidents):
                return incidents
            time.sleep(self.config.poll_interval_seconds)
        return self._incidents_since(started_at, namespace, service)

    def _incident_row(self, incident_id: Any) -> dict[str, Any] | None:
        """One incident as the effective diagnosis reads it, fresh from the database."""
        with psycopg.connect(
            self.config.database_url, row_factory=dict_row, connect_timeout=10
        ) as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT incident_id, fingerprint, detected_at, enrichment_ticks,
                           correlation_result, evidence_summary, status, scope, diagnosis
                    FROM incidents
                    WHERE incident_id = %s
                    """,
                    (incident_id,),
                )
                return cursor.fetchone()

    def wait_for_effective_diagnosis(self, incident: dict[str, Any]) -> diagnosis.EffectiveDiagnosis:
        """The diagnosis the prediction incident actually has (ADR-010).

        In rules mode it is already there: the rules' conclusion. In ai mode the AI may still be
        reasoning, so wait, bounded, re-reading the incident until something other than "pending"
        (the AI's decision, a labelled fallback, or an abstention) or until the wait ends, in which
        case the pending result is returned and the caller excludes the trial.
        """
        current = incident
        deadline = time.monotonic() + self.config.diagnosis_wait_seconds
        while True:
            eff = diagnosis.from_incident(current)
            if (
                eff.state != "pending"
                or diagnosis.diagnosis_mode() != "ai"
                or time.monotonic() >= deadline
            ):
                return eff
            time.sleep(self.config.poll_interval_seconds)
            current = self._incident_row(current["incident_id"]) or current

    @staticmethod
    def select_prediction(incidents: list[dict[str, Any]]) -> dict[str, Any] | None:
        """One injected fault can open several incidents, because the
        fingerprint separates failure families (an OOM shows up as both
        memory_exhaustion and pod_crash_loop). The trial's prediction is
        the highest-scoring correlation across them, ties broken by
        which incident opened first; every incident id is recorded so
        the fan-out stays visible rather than hidden by this choice.
        """
        correlated = [incident for incident in incidents if incident.get("correlation_result")]
        if not correlated:
            return None
        return sorted(
            correlated,
            key=lambda incident: (
                -(incident["correlation_result"].get("top_score") or 0.0),
                incident["detected_at"],
            ),
        )[0]

    def freeze_snapshot(self, incident_id: Any) -> dict[str, Any]:
        response = httpx.post(
            f"{self.config.core_url}/internal/incidents/{incident_id}/snapshot",
            headers=internal_headers(),
            timeout=180.0,
        )
        response.raise_for_status()
        return response.json()

    # --- trial ------------------------------------------------------

    def run_trial(self, experiment: ExperimentDefinition, trial_id: str) -> dict[str, Any]:
        fault = experiment.fault
        is_negative_control = fault.category is None

        # Every trial, not just the controls: a fault trial's features
        # are deltas against the pre-incident baseline, so a dirty
        # window corrupts the measurement just as thoroughly as it
        # corrupts a control.
        aged_out = self.wait_for_previous_telemetry_to_age_out()
        evidence_window = self.wait_for_quiet_window(fault.namespace, fault.observed_service)
        evidence_window.update(aged_out)

        baseline = self.baseline_health_check(fault.namespace, fault.observed_service)
        started_at = datetime.datetime.now(datetime.timezone.utc)
        chaos_name = chaos_resource_name(experiment.experiment_id, uuid.uuid4().hex[:8])

        injected: dict[str, Any] | None = None
        investigated_pod: str | None = None
        try:
            if is_negative_control:
                investigated_pod = self.open_investigation(fault.namespace, fault.service)
            else:
                injected = self.inject(chaos_name, experiment)
                self._last_fault_injected_at = started_at

            self.wait_for_correlation(started_at, experiment)
            # Let the later enrichment ticks re-rank before reading the
            # prediction: at tick 1 the evidence is deliberately thin.
            time.sleep(experiment.convergence_seconds)
            incidents = self._incidents_since(
                started_at, fault.namespace, fault.observed_service
            )
        finally:
            if not is_negative_control:
                self.cleanup(chaos_name, fault.namespace)

        prediction_incident = self.select_prediction(incidents)
        correlation_result = (
            prediction_incident.get("correlation_result") if prediction_incident else None
        )
        # The diagnosis the incident actually has: the rules' in rules mode, the AI's (or its labelled
        # fallback) in ai mode. That, not the rules' conclusion, is what gets scored and recorded.
        mode = diagnosis.diagnosis_mode()
        eff = (
            self.wait_for_effective_diagnosis(prediction_incident)
            if prediction_incident is not None
            else diagnosis.effective_diagnosis(mode=mode, ai=None, correlation=None, converged=False)
        )

        snapshot: dict[str, Any] = {}
        if prediction_incident is not None:
            try:
                snapshot = self.freeze_snapshot(prediction_incident["incident_id"])
            except Exception:
                logger.exception("snapshot freeze failed")

        # Both ways a trial can measure nothing. Collected as a list so
        # a trial that hits both says so, rather than reporting whichever
        # check happened to be tested first.
        exclusion_reasons: list[str] = []
        if not evidence_window["clean"]:
            exclusion_reasons.append(
                "ran with a contaminated lookback window "
                f"({evidence_window['recent_fault_rows']} fault row(s), "
                f"{evidence_window['recent_incidents']} incident(s) inside "
                f"{LOOKBACK_MINUTES} minutes)"
            )
        # A Chaos Mesh fault that never reported AllInjected did not
        # happen, whatever the resource says. Scripted injectors have no
        # such status and are taken at their word.
        if not (injected or {}).get("injection_status", {}).get("injected", True):
            exclusion_reasons.append(
                "the injected fault never reported AllInjected, so this trial "
                "measured a cluster where nothing happened"
            )

        # An incident whose evidence is empty never gave the correlation engine anything to judge: an upstream
        # source (Tempo, Prometheus) was down. That is the apparatus failing, so it is excluded with the reason and
        # never scored as an abstention, which would credit or blame the system for a judgement it did not make.
        if prediction_incident is not None and evidence_is_empty(prediction_incident.get("evidence_summary")):
            exclusion_reasons.append(
                "the incident's evidence summary was empty (no feature had a value), so the correlation engine "
                "was never given the fault to judge: an apparatus failure upstream of it (scope computation, "
                "Tempo or Prometheus), not an abstention"
            )

        # The other way the evidence can be incomplete: Tempo failed mid-trial. Core logs it and drops the trace
        # features, so some metric features still have values and the guard above cannot see it (pilot P2,
        # TRIAL-7007; validity section 10). Read from Core's log over the trial's own window.
        trace_reason = trace_store.exclusion_reason(self.watch_trace_store(started_at))
        if trace_reason:
            exclusion_reasons.append(trace_reason)

        if mode == "ai" and prediction_incident is not None and eff.state == "pending":
            exclusion_reasons.append(
                f"the diagnosis was still pending after {self.config.diagnosis_wait_seconds} s: the AI had "
                "not answered and Core had not settled the incident to the rules"
            )

        # A suspended host is indistinguishable from a broken pipeline
        # in the trial record, and it fails in the direction that blames
        # the system under test. A laptop sleeping through an entire
        # injection produced exactly that: Prometheus stopped scraping
        # for 27 minutes from seconds after the fault landed, no alert
        # could evaluate while the cluster was frozen, and the trial
        # recorded zero incidents detected for a fault that was never
        # observable. The alert fired 0.6s after the trial gave up.
        #
        # Wall clock is what catches it. The trial's own sleeps and
        # timeouts bound how long it can legitimately take; running far
        # past that means time passed without the cluster running in it.
        wall_clock_seconds = (
            datetime.datetime.now(datetime.timezone.utc) - started_at
        ).total_seconds()
        budget_seconds = trial_budget_seconds(experiment)
        stalled = wall_clock_seconds > budget_seconds
        if stalled:
            exclusion_reasons.append(
                f"took {wall_clock_seconds:.0f}s against a {budget_seconds:.0f}s budget -- "
                "the host or cluster stopped during the trial, so the fault was not "
                "observable for part or all of its duration"
            )

        scored = trial_scoring.score_trial(
            fault.category,
            fault.acceptable_labels,
            diagnosis.prediction_of(eff) if prediction_incident is not None else None,
            len(incidents),
        )

        record = {
            "trial_id": trial_id,
            "started_at": started_at,
            "completed_at": datetime.datetime.now(datetime.timezone.utc),
            "experiment": {
                "experiment_id": experiment.experiment_id,
                "description": experiment.description,
            },
            "ground_truth": {
                "category": fault.category,
                "taxonomy_status": fault.taxonomy_status,
                "acceptable_labels": list(fault.acceptable_labels),
            },
            "fault": {
                "injected": injected is not None,
                "namespace": fault.namespace,
                "service": fault.service,
                "parameters": fault.parameters,
                "chaos_resource": chaos_name if injected else None,
                "investigated_pod": investigated_pod,
            },
            "baseline": baseline,
            "evidence_window": evidence_window,
            "timing": {
                "wall_clock_seconds": round(wall_clock_seconds),
                "expected_budget_seconds": budget_seconds,
                "stalled": stalled,
            },
            "excluded": bool(exclusion_reasons),
            "excluded_reason": "; ".join(exclusion_reasons) or None,
            "pipeline": pipeline_record(eff, mode=mode, correlation_result=correlation_result),
            "incidents_opened": len(incidents),
            "incident_ids": [str(incident["incident_id"]) for incident in incidents],
            "prediction_incident_id": (
                str(prediction_incident["incident_id"]) if prediction_incident else None
            ),
            "evidence_snapshot_id": snapshot.get("evidence_snapshot_id"),
            "snapshot_hash": snapshot.get("snapshot_hash"),
            "correlation_result": correlation_result,
            "evidence_summary": (
                prediction_incident.get("evidence_summary") if prediction_incident else None
            ),
            "scoring": scored,
        }

        self._write_record(record)
        return record

    def _write_record(self, record: dict[str, Any]) -> pathlib.Path:
        path = self.config.trials_dir / f"{record['trial_id']}.json"
        path.write_text(json.dumps(to_jsonable(record), indent=2), encoding="utf-8")
        return path

    def run_suite(
        self, experiments: list[ExperimentDefinition], start_index: int = 1
    ) -> list[dict[str, Any]]:
        """Negative controls run first: the Context Builder's 10-minute
        lookback means a control run after a fault would still see that
        fault's evidence."""
        ordered = sorted(experiments, key=lambda item: item.fault.category is not None)
        records = []
        for offset, experiment in enumerate(ordered):
            trial_id = f"TRIAL-{start_index + offset:04d}"
            logger.info("running %s (%s)", trial_id, experiment.experiment_id)
            try:
                records.append(self.run_trial(experiment, trial_id))
            except Exception as error:
                # One trial failing must not take the queue with it. A
                # suite runs for hours, and a transient error -- a
                # port-forward dropping while Core restarts, say --
                # aborted eleven queued trials after the first: an
                # evening of cluster time lost to something that had
                # already recovered by the time anyone looked.
                #
                # The failure is recorded rather than swallowed. An
                # excluded trial naming its error is evidence about the
                # run; a silently absent trial id is not.
                logger.exception("%s failed; continuing with the rest", trial_id)
                records.append(self._record_harness_failure(experiment, trial_id, error))
        return records

    def _record_harness_failure(
        self, experiment: ExperimentDefinition, trial_id: str, error: Exception
    ) -> dict[str, Any]:
        fault = experiment.fault
        now = datetime.datetime.now(datetime.timezone.utc)
        record = {
            "trial_id": trial_id,
            "started_at": now,
            "completed_at": now,
            "experiment": {
                "experiment_id": experiment.experiment_id,
                "description": experiment.description,
            },
            "ground_truth": {
                "category": fault.category,
                "taxonomy_status": fault.taxonomy_status,
                "acceptable_labels": list(fault.acceptable_labels),
            },
            "fault": {"namespace": fault.namespace, "service": fault.service},
            "excluded": True,
            "excluded_reason": f"harness error: {type(error).__name__}: {error}",
            "pipeline": {"configuration": "rules_only"},
            "incidents_opened": 0,
            "incident_ids": [],
            "correlation_result": None,
            "evidence_summary": None,
            "scoring": {
                "outcome": trial_scoring.NO_DETECTION,
                "rca_correct": False,
                "abstained": False,
                "false_positive": False,
                "predicted_category": None,
            },
        }
        self._write_record(record)
        return record
