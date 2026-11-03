"""Fault injection: manifest dispatch, and the scripted rollout.

The Chaos Mesh injectors expire on their own. The scripted one does
not -- a Deployment left on a broken image stays broken -- so its
restore path is the thing here most worth a test.
"""
from types import SimpleNamespace

import pytest

from evaluation.experiments import catalog
from evaluation.runner import LiveHarness


# --- manifest dispatch ----------------------------------------------


def test_each_injector_produces_its_own_kind_and_crd_plural():
    """The runner creates and deletes whatever kind was built. Assuming
    StressChaos would leave NetworkChaos resources running after the
    trial that created them."""
    expected = {
        "network-latency-500ms": ("networkchaos", "NetworkChaos"),
        "dependency-outage-inventory": ("networkchaos", "NetworkChaos"),
        "unknown-fault-dns": ("networkchaos", "NetworkChaos"),
        "memory-exhaustion-100MB": ("stresschaos", "StressChaos"),
    }
    for experiment_id, (plural, kind) in expected.items():
        got_plural, manifest = catalog.chaos_manifest(
            "x", catalog.EXPERIMENTS[experiment_id].fault
        )
        assert (got_plural, manifest["kind"]) == (plural, kind), experiment_id


def test_network_delay_uses_the_only_direction_legal_without_a_target():
    """Chaos Mesh's admission webhook rejects `from` and `both` when
    targets is empty -- it refused the manifest outright."""
    _, manifest = catalog.chaos_manifest("x", catalog.EXPERIMENTS["network-latency-500ms"].fault)
    assert manifest["spec"]["direction"] == "to"
    assert "target" not in manifest["spec"]
    assert manifest["spec"]["delay"]["latency"] == "500ms"


def test_partition_cuts_the_caller_off_from_the_callee():
    _, manifest = catalog.chaos_manifest(
        "x", catalog.EXPERIMENTS["dependency-outage-inventory"].fault
    )
    assert manifest["spec"]["selector"]["labelSelectors"] == {"app": "checkout"}
    assert manifest["spec"]["target"]["selector"]["labelSelectors"] == {"app": "inventory"}


def test_dns_partition_targets_cluster_dns_not_a_demo_service():
    _, manifest = catalog.chaos_manifest("x", catalog.EXPERIMENTS["unknown-fault-dns"].fault)
    target = manifest["spec"]["target"]["selector"]
    assert target["namespaces"] == ["kube-system"]
    assert target["labelSelectors"] == {"k8s-app": "kube-dns"}


def test_a_cpu_experiment_stresses_cpu_inside_the_target_and_nothing_else():
    """A CPU stressor shares the container's own cgroup, so it eats the container's CPU limit and the
    container is throttled. It must not also ask for memory, which would add an OOM to a CPU fault."""
    plural, manifest = catalog.chaos_manifest(
        "x", catalog.EXPERIMENTS["cpu-throttling-payment-100pct"].fault
    )
    assert (plural, manifest["kind"]) == ("stresschaos", "StressChaos")
    assert manifest["spec"]["stressors"] == {"cpu": {"workers": 1, "load": 100}}
    assert manifest["spec"]["selector"]["labelSelectors"] == {"app": "payment"}
    assert manifest["spec"]["duration"] == "300s"


def test_the_cpu_experiments_differ_in_load_and_in_target_service():
    loads = {
        experiment_id: catalog.chaos_manifest("x", catalog.EXPERIMENTS[experiment_id].fault)[1]
        for experiment_id in (
            "cpu-throttling-payment-100pct",
            "cpu-throttling-payment-60pct",
            "cpu-throttling-inventory-100pct",
        )
    }
    assert loads["cpu-throttling-payment-60pct"]["spec"]["stressors"]["cpu"]["load"] == 60
    assert loads["cpu-throttling-inventory-100pct"]["spec"]["selector"]["labelSelectors"] == {
        "app": "inventory"
    }


def test_the_memory_experiments_still_build_exactly_what_they_did():
    """Adding the CPU stressor must not change a single memory manifest: every recorded memory trial
    was injected with this shape."""
    _, manifest = catalog.chaos_manifest("x", catalog.EXPERIMENTS["memory-exhaustion-100MB"].fault)
    assert manifest["spec"]["stressors"] == {"memory": {"workers": 1, "size": "100MB"}}
    assert manifest["spec"]["duration"] == "60s"


def test_cpu_experiments_are_known_class_and_labelled_cpu_throttling():
    for experiment_id in (
        "cpu-throttling-payment-100pct",
        "cpu-throttling-payment-60pct",
        "cpu-throttling-inventory-100pct",
    ):
        fault = catalog.EXPERIMENTS[experiment_id].fault
        assert fault.category == "cpu_throttling"
        assert fault.taxonomy_status == "known"
        assert fault.acceptable_labels == ("cpu_throttling",)


def test_the_scripted_injector_is_not_routed_through_chaos_mesh():
    fault = catalog.EXPERIMENTS["failed-deployment-payment"].fault
    assert fault.injector in catalog.SCRIPTED_INJECTORS
    with pytest.raises(KeyError):
        catalog.chaos_manifest("x", fault)


# --- observed service -----------------------------------------------


def test_latency_and_dependency_faults_are_observed_at_the_caller():
    """Delaying payment is observed by checkout -- payment itself looks
    perfectly healthy, so looking for the incident on the injection
    target finds nothing at all."""
    for experiment_id in (
        "network-latency-500ms",
        "dependency-outage-inventory",
        "dependency-outage-payment",
    ):
        assert catalog.EXPERIMENTS[experiment_id].fault.observed_service == "checkout"


def test_a_fault_a_pod_suffers_directly_is_observed_where_it_is_injected():
    for experiment_id in (
        "memory-exhaustion-100MB",
        "failed-deployment-payment",
        "cpu-throttling-payment-100pct",
        "cpu-throttling-inventory-100pct",
    ):
        fault = catalog.EXPERIMENTS[experiment_id].fault
        assert fault.observed_service == fault.service


def test_metric_alerted_faults_outlive_the_window_that_measures_them():
    """The latency and error-rate rules average over two minutes and
    then hold for 30s, so a shorter fault expires before its own alert
    can fire -- which the harness records as zero incidents opened."""
    for experiment_id in (
        "network-latency-500ms",
        "dependency-outage-inventory",
        # DemoContainerCpuThrottled opens the incident (a minute's rate, then 30 s), so the fault must outlast it.
        "cpu-throttling-payment-100pct",
        "cpu-throttling-payment-60pct",
        "cpu-throttling-inventory-100pct",
    ):
        experiment = catalog.EXPERIMENTS[experiment_id]
        seconds = int(experiment.fault.parameters["duration"].rstrip("s"))
        assert seconds >= 180
        assert experiment.detection_timeout_seconds >= seconds


# --- scripted rollout -----------------------------------------------


class _FakeAppsV1:
    def __init__(self, image="incidentgpt-demo/payment:local"):
        self.image = image
        self.patches = []

    def read_namespaced_deployment(self, name, namespace):
        container = SimpleNamespace(name="payment", image=self.image)
        return SimpleNamespace(
            spec=SimpleNamespace(
                template=SimpleNamespace(spec=SimpleNamespace(containers=[container]))
            )
        )

    def patch_namespaced_deployment(self, name, namespace, body):
        self.patches.append(body["spec"]["template"]["spec"]["containers"][0]["image"])


def _harness(apps_v1):
    harness = LiveHarness.__new__(LiveHarness)
    harness.apps_v1 = apps_v1
    harness._active_chaos_plural = None
    harness._restore_deployment = None
    harness._load_job = None
    return harness


def test_a_bad_rollout_is_restored_to_the_image_it_replaced():
    """Chaos Mesh resources expire; a Deployment does not. An
    unrestored bad image would break every trial after this one rather
    than failing this one."""
    apps_v1 = _FakeAppsV1()
    harness = _harness(apps_v1)
    experiment = catalog.EXPERIMENTS["failed-deployment-payment"]

    injected = harness.inject("ignored", experiment)
    assert injected["from_image"] == "incidentgpt-demo/payment:local"
    assert injected["to_image"] == experiment.fault.parameters["image"]

    harness.cleanup("ignored", "demo")
    assert apps_v1.patches == [
        experiment.fault.parameters["image"],
        "incidentgpt-demo/payment:local",
    ]


def test_restore_runs_once_and_is_not_repeated_on_a_later_cleanup():
    apps_v1 = _FakeAppsV1()
    harness = _harness(apps_v1)
    harness.inject("ignored", catalog.EXPERIMENTS["failed-deployment-payment"])

    harness.cleanup("ignored", "demo")
    harness.cleanup("ignored", "demo")
    assert len(apps_v1.patches) == 2


def test_a_failed_restore_is_reported_loudly_and_does_not_raise(caplog):
    """The trial has already finished by the time cleanup runs, so
    raising here would lose its result -- but staying silent would let
    every later trial run against a broken deployment."""

    class _BrokenRestore(_FakeAppsV1):
        def patch_namespaced_deployment(self, name, namespace, body):
            super().patch_namespaced_deployment(name, namespace, body)
            if len(self.patches) > 1:
                raise RuntimeError("api down")

    apps_v1 = _BrokenRestore()
    harness = _harness(apps_v1)
    harness.inject("ignored", catalog.EXPERIMENTS["failed-deployment-payment"])

    harness.cleanup("ignored", "demo")
    assert "COULD NOT RESTORE" in caplog.text


# --- injection verification -----------------------------------------


class _FakeCustom:
    def __init__(self, conditions_sequence):
        self.conditions_sequence = list(conditions_sequence)
        self.created = []

    def create_namespaced_custom_object(self, **kwargs):
        self.created.append(kwargs)

    def get_namespaced_custom_object(self, **kwargs):
        conditions = self.conditions_sequence[0]
        if len(self.conditions_sequence) > 1:
            self.conditions_sequence.pop(0)
        return {"status": {"conditions": conditions}}


def _chaos_harness(custom, monkeypatch):
    from evaluation import runner

    monkeypatch.setattr(runner.time, "sleep", lambda _s: None)
    harness = LiveHarness.__new__(LiveHarness)
    harness.custom = custom
    harness._active_chaos_plural = None
    harness._restore_deployment = None
    harness._load_job = None
    return harness


def test_injection_is_confirmed_before_the_trial_proceeds(monkeypatch):
    custom = _FakeCustom([[{"type": "Selected", "status": "True"}],
                          [{"type": "AllInjected", "status": "True"}]])
    harness = _chaos_harness(custom, monkeypatch)

    manifest = harness.inject("x", catalog.EXPERIMENTS["network-latency-500ms"])
    assert manifest["injection_status"]["injected"] is True


def test_a_selector_matching_nothing_is_not_waited_out(monkeypatch):
    """Selected=False cannot become true by waiting, and a trial that
    burns its timeout there still measures a cluster where nothing
    happened."""
    custom = _FakeCustom([[{"type": "Selected", "status": "False"}]])
    harness = _chaos_harness(custom, monkeypatch)

    status = harness.inject("x", catalog.EXPERIMENTS["unknown-fault-dns"])["injection_status"]
    assert status["injected"] is False
    assert status["conditions"]["Selected"] == "False"


def test_a_resource_that_never_injects_is_reported_as_not_injected(monkeypatch):
    """The API server accepting the object says nothing about whether
    the fault reached a pod. Without this, 'not detected' and 'never
    injected' produce identical records -- and only one of them is the
    system under test's fault."""
    custom = _FakeCustom([[{"type": "Selected", "status": "True"}]])
    harness = _chaos_harness(custom, monkeypatch)

    status = harness.wait_for_chaos_injected("networkchaos", "demo", "x", timeout_seconds=0.01)
    assert status["injected"] is False


# --- suite resilience -----------------------------------------------


def test_one_failing_trial_does_not_abort_the_queue(tmp_path, monkeypatch):
    """A suite runs for hours. A transient error -- a port-forward
    dropping while Core restarts -- aborted eleven queued trials after
    the first, losing an evening of cluster time to something that had
    already recovered."""
    from evaluation.runner import HarnessConfig

    harness = LiveHarness.__new__(LiveHarness)
    harness.config = HarnessConfig(
        database_url="postgresql://unused", core_url="http://unused", trials_dir=tmp_path
    )

    attempted = []

    def _run_trial(experiment, trial_id):
        attempted.append(experiment.experiment_id)
        if len(attempted) == 1:
            raise ConnectionError("port-forward dropped")
        return {"trial_id": trial_id}

    monkeypatch.setattr(harness, "run_trial", _run_trial)

    chosen = [
        catalog.EXPERIMENTS["memory-exhaustion-80MB"],
        catalog.EXPERIMENTS["memory-exhaustion-100MB"],
        catalog.EXPERIMENTS["memory-exhaustion-150MB"],
    ]
    records = harness.run_suite(chosen, start_index=1)

    assert len(attempted) == 3, "the queue must continue past a failure"
    assert len(records) == 3


def test_a_failed_trial_is_recorded_with_its_error_not_silently_missing(tmp_path, monkeypatch):
    """A silently absent trial id tells a later reader nothing; an
    excluded trial naming its error is evidence about the run."""
    import json

    from evaluation.runner import HarnessConfig

    harness = LiveHarness.__new__(LiveHarness)
    harness.config = HarnessConfig(
        database_url="postgresql://unused", core_url="http://unused", trials_dir=tmp_path
    )
    monkeypatch.setattr(
        harness, "run_trial", lambda e, t: (_ for _ in ()).throw(ConnectionError("boom"))
    )

    harness.run_suite([catalog.EXPERIMENTS["memory-exhaustion-80MB"]], start_index=7)

    written = json.loads((tmp_path / "TRIAL-0007.json").read_text(encoding="utf-8"))
    assert written["excluded"] is True
    assert "ConnectionError" in written["excluded_reason"]
    assert "boom" in written["excluded_reason"]
    assert written["ground_truth"]["category"] == "memory_exhaustion"
    assert written["scoring"]["outcome"] == "NO_DETECTION"


# --- load surge ------------------------------------------------------
#
# A CPU stressor inside one pod cannot be removed by adding a replica, so a fix for it cannot be verified (trial 5,
# 2026-11-03). A load surge is demand: the traffic is shared out between replicas, so scaling out really removes it.

LOAD_ID = "cpu-throttling-load-payment-80rps"


def test_the_load_experiment_is_a_known_cpu_throttling_fault_applied_by_the_runner():
    fault = catalog.EXPERIMENTS[LOAD_ID].fault

    assert (fault.category, fault.service, fault.injector) == ("cpu_throttling", "payment", "load_surge")
    assert fault.injector in catalog.SCRIPTED_INJECTORS
    assert fault.taxonomy_status == "known"
    assert fault.acceptable_labels == ("cpu_throttling",)
    assert fault.observed_service == "payment"
    with pytest.raises(KeyError):
        catalog.chaos_manifest("x", fault)  # not a Chaos Mesh fault


def test_the_load_outlives_detection_the_approval_and_the_verification_window():
    experiment = catalog.EXPERIMENTS[LOAD_ID]
    seconds = int(experiment.fault.parameters["duration"].rstrip("s"))

    # If the load ended before the check, throttling would "recover" because demand stopped, not because of the fix:
    # detection, then the AI, then a person, then verification's 180 s minimum.
    assert seconds >= experiment.detection_timeout_seconds + 180 + 120


def _job(image="incidentgpt-demo/checkout:local"):
    return catalog.load_surge_job_manifest("load-x", catalog.EXPERIMENTS[LOAD_ID].fault, image)


def test_the_job_sends_the_requested_rate_to_the_service_in_the_demo_namespace():
    job = _job()
    container = job["spec"]["template"]["spec"]["containers"][0]
    env = {item["name"]: item["value"] for item in container["env"]}

    assert (job["kind"], job["metadata"]["namespace"], job["metadata"]["name"]) == ("Job", "demo", "load-x")
    assert container["image"] == "incidentgpt-demo/checkout:local"
    assert env == {"URL": "http://payment:8000/charge", "RATE": "80", "THREADS": "27", "SECONDS": "900"}


def test_the_job_stops_itself_and_is_never_retried():
    spec = _job()["spec"]

    assert spec["backoffLimit"] == 0
    assert spec["activeDeadlineSeconds"] == 960  # the load's 900 s and a minute
    assert spec["ttlSecondsAfterFinished"] > 0
    assert spec["template"]["spec"]["restartPolicy"] == "Never"


def test_the_generator_is_not_mistaken_for_a_workload_and_is_not_itself_throttled():
    template = _job()["spec"]["template"]
    container = template["spec"]["containers"][0]

    # Core scopes an incident by the `app` label; a generator labelled payment would be read as part of the service.
    assert template["metadata"]["labels"]["app"] == "load-surge"
    # A throttled generator would send less than it was asked to, and the fault would be weaker than its label.
    assert container["resources"]["limits"]["cpu"] == "2000m"


def test_the_load_script_compiles():
    compile(catalog.LOAD_SURGE_SCRIPT, "<load-surge>", "exec")


def test_the_load_script_opens_a_new_connection_for_every_request():
    """A keep-alive connection stays on the pod it was opened to, so a replica added by the fix would get none of
    the traffic and scaling out could not help. The server allows keep-alive, so reuse would show up as repeated
    client ports."""
    import http.server
    import os
    import subprocess
    import sys
    import threading

    ports: list[int] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            ports.append(self.client_address[1])
            body = b'{"charged": true}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    environment = {key: value for key, value in os.environ.items() if "proxy" not in key.lower()}
    environment.update(
        {"URL": f"http://127.0.0.1:{server.server_port}/charge", "RATE": "40", "THREADS": "8", "SECONDS": "1.5"}
    )
    try:
        done = subprocess.run(
            [sys.executable, "-c", catalog.LOAD_SURGE_SCRIPT],
            env=environment,
            capture_output=True,
            text=True,
            timeout=60,
        )
    finally:
        server.shutdown()

    assert done.returncode == 0, done.stderr
    assert "load surge end=" in done.stdout and "fail=0" in done.stdout
    assert len(ports) >= 30  # about 40 a second for a second and a half
    assert len(set(ports)) == len(ports)  # every request arrived on a connection of its own


class _FakeBatchV1:
    def __init__(self, fail_delete=False):
        self.created = []
        self.deleted = []
        self.fail_delete = fail_delete

    def create_namespaced_job(self, namespace, body):
        self.created.append((namespace, body))

    def delete_namespaced_job(self, name, namespace, propagation_policy=None):
        if self.fail_delete:
            raise RuntimeError("api down")
        self.deleted.append((name, namespace, propagation_policy))


class _FakeCoreV1:
    """Answers each listing of the generator's pods with the next phase (None means no pod yet)."""

    def __init__(self, phases):
        self.phases = list(phases)

    def list_namespaced_pod(self, namespace, label_selector=None):
        phase = self.phases.pop(0) if len(self.phases) > 1 else self.phases[0]
        pods = [] if phase is None else [SimpleNamespace(status=SimpleNamespace(phase=phase))]
        return SimpleNamespace(items=pods)


def _load_harness(monkeypatch, phases, fail_delete=False):
    from evaluation import runner

    monkeypatch.setattr(runner.time, "sleep", lambda _s: None)
    harness = _harness(_FakeAppsV1(image="incidentgpt-demo/checkout:local"))
    harness.batch_v1 = _FakeBatchV1(fail_delete)
    harness.core_v1 = _FakeCoreV1(phases)
    return harness


def test_the_surge_is_started_from_the_demos_own_load_generator_image_and_confirmed_running(monkeypatch):
    harness = _load_harness(monkeypatch, [None, "Pending", "Running"])

    injected = harness.inject("load-x", catalog.EXPERIMENTS[LOAD_ID])

    assert injected["injection_status"]["injected"] is True
    namespace, body = harness.batch_v1.created[0]
    assert (namespace, body["metadata"]["name"]) == ("demo", "load-x")
    assert body["spec"]["template"]["spec"]["containers"][0]["image"] == "incidentgpt-demo/checkout:local"


def test_a_generator_that_ended_before_it_ran_is_reported_as_not_injected(monkeypatch):
    harness = _load_harness(monkeypatch, ["Failed"])

    status = harness.inject("load-x", catalog.EXPERIMENTS[LOAD_ID])["injection_status"]

    assert status["injected"] is False
    assert status["conditions"]["Phase"] == "Failed"


def test_a_generator_that_never_starts_is_not_waited_for_forever(monkeypatch):
    harness = _load_harness(monkeypatch, ["Pending"])

    status = harness.wait_for_load_started("demo", "load-x", timeout_seconds=0.01)

    assert status["injected"] is False


def test_cleanup_deletes_the_job_once_and_in_the_background(monkeypatch):
    harness = _load_harness(monkeypatch, ["Running"])
    harness.inject("load-x", catalog.EXPERIMENTS[LOAD_ID])

    harness.cleanup("load-x", "demo")
    harness.cleanup("load-x", "demo")

    assert harness.batch_v1.deleted == [("load-x", "demo", "Background")]  # its pod goes with it, and only once


def test_a_load_that_cannot_be_stopped_is_reported_loudly_and_does_not_raise(monkeypatch, caplog):
    """The trial has finished by the time cleanup runs, so raising would lose its result -- but a generator left
    running keeps the service loaded, and every later trial would measure that instead of its own fault."""
    harness = _load_harness(monkeypatch, ["Running"], fail_delete=True)
    harness.inject("load-x", catalog.EXPERIMENTS[LOAD_ID])

    harness.cleanup("load-x", "demo")

    assert "COULD NOT STOP the load surge" in caplog.text
