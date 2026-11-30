"""The preflight a chunk must pass before it injects anything.

Each check is a lesson from chunk 0 or from the validity document: a leftover chaos object, a node with no
chaos-daemon, an alert already firing, Tempo down (which empties the evidence of every class), a harness running in a
different diagnosis mode from Core, a dirty tree. A failed check stops the chunk with a reason; it never raises.
"""
from __future__ import annotations

import datetime
import json

import pytest
from evaluation.campaign import preflight
from evaluation.campaign.preflight import ProbeError

CHAOS_KINDS = ("stresschaos", "networkchaos", "podchaos", "dnschaos")


class FakeProbe:
    """Answers canned kubectl, Prometheus, process, git and disk questions, so nothing here touches a cluster."""

    def __init__(self, *, kubectl=None, prom=None, processes=(), env=None, disk=10**12, git=None, http=None, sql=None):
        self._kubectl = dict(kubectl or {})
        self._prom = dict(prom or {})
        self._processes = set(processes)
        self.env = dict(env or {})
        self._disk = disk
        self._git = dict(git or {})
        self._http = dict(http or {})
        self._sql = dict(sql or {})

    def http_status(self, url):
        if url not in self._http:
            raise ProbeError(f"no answer for {url}")
        answer = self._http[url]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def sql(self, database_url, query):
        if query not in self._sql:
            raise ProbeError(f"no answer for {query}")
        answer = self._sql[query]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def kubectl(self, args):
        key = " ".join(args)
        if key not in self._kubectl:
            raise ProbeError(f"no answer for kubectl {key}")
        answer = self._kubectl[key]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def prometheus(self, query):
        answer = self._prom.get(query, [])
        if isinstance(answer, Exception):
            raise answer
        return answer

    def process_running(self, pattern):
        return pattern in self._processes

    def disk_free(self):
        return self._disk

    def git(self, args):
        key = " ".join(args)
        if key not in self._git:
            raise ProbeError(f"no answer for git {key}")
        answer = self._git[key]
        if isinstance(answer, Exception):
            raise answer
        return answer


def _chaos_answers(**names):
    answers = {f"-n demo get {kind} -o json": json.dumps({"items": [{"metadata": {"name": n}} for n in names.get(kind, [])]}) for kind in CHAOS_KINDS}
    answers["-n demo get jobs -l app=load-surge -o json"] = json.dumps({"items": []})
    return answers


# --- no chaos left behind ---------------------------------------------------------------------------------------


def test_a_clean_namespace_passes():
    check = preflight.no_chaos_objects(FakeProbe(kubectl=_chaos_answers()))

    assert check.ok


def test_a_leftover_chaos_object_fails_and_is_named():
    check = preflight.no_chaos_objects(FakeProbe(kubectl=_chaos_answers(stresschaos=["old-stress"])))

    assert not check.ok
    assert "old-stress" in check.detail


# --- chaos-daemon on every node ---------------------------------------------------------------------------------


def _daemon_answers(ready, desired, nodes):
    return {
        "-n chaos-mesh get daemonset chaos-daemon -o json": json.dumps(
            {"status": {"numberReady": ready, "desiredNumberScheduled": desired}}
        ),
        "get nodes -o json": json.dumps({"items": [{}] * nodes}),
    }


def test_the_daemon_must_be_ready_on_every_node():
    assert preflight.chaos_daemon_on_every_node(FakeProbe(kubectl=_daemon_answers(3, 3, 3))).ok
    short = preflight.chaos_daemon_on_every_node(FakeProbe(kubectl=_daemon_answers(2, 2, 3)))
    assert not short.ok
    assert "2" in short.detail and "3" in short.detail


# --- alerts -----------------------------------------------------------------------------------------------------

ALERTS = 'ALERTS{alertstate="firing",namespace="demo"}'


def test_no_alert_firing_in_demo_passes_and_a_firing_one_fails_by_name():
    assert preflight.no_alert_firing(FakeProbe(prom={ALERTS: []})).ok
    firing = [{"metric": {"alertname": "DemoHighRequestLatency", "job": "checkout"}, "value": [0, "1"]}]

    check = preflight.no_alert_firing(FakeProbe(prom={ALERTS: firing}))

    assert not check.ok
    assert "DemoHighRequestLatency" in check.detail
    assert "checkout" in check.detail  # which service decides which cells it blocks


# --- Tempo and scope computation (validity section 9) -----------------------------------------------------------

TEMPO_READY = "get --raw /api/v1/namespaces/monitoring/services/tempo:3200/proxy/ready"
TEMPO_SEARCH = "get --raw /api/v1/namespaces/monitoring/services/tempo:3200/proxy/api/search?limit=1"


def test_tempo_must_be_ready_and_answer_a_search():
    ok = FakeProbe(kubectl={TEMPO_READY: "ready\n", TEMPO_SEARCH: '{"traces":[],"metrics":{}}'})
    assert preflight.tempo_answers(ok).ok

    not_ready = FakeProbe(kubectl={TEMPO_READY: "Ingester not ready: waiting", TEMPO_SEARCH: '{"traces":[]}'})
    assert not preflight.tempo_answers(not_ready).ok


def test_an_unreachable_tempo_fails_the_check_and_does_not_raise():
    down = FakeProbe(kubectl={TEMPO_READY: ProbeError("connection refused")})

    check = preflight.tempo_answers(down)

    assert not check.ok
    assert "connection refused" in check.detail


CORE_LOG = "-n incidentgpt logs deploy/incidentgpt-core --since=10m"


def test_a_scope_computation_failure_in_cores_log_fails_the_check():
    assert preflight.no_scope_failures(FakeProbe(kubectl={CORE_LOG: "INFO: all fine\n"})).ok
    broken = "ERROR:incidentgpt.api.app:scope computation failed for incident 1\n"

    assert not preflight.no_scope_failures(FakeProbe(kubectl={CORE_LOG: broken})).ok


# --- the two port-forwards the harness needs --------------------------------------------------------------------
#
# The harness waits up to half an hour for old telemetry to age out before it first touches Core or Postgres, so a
# port-forward that has dropped would cost half an hour per excluded trial if it were only found there.

CORE_HEALTH = "http://localhost:18000/health"


def test_core_must_answer_its_health_endpoint():
    assert preflight.core_reachable(FakeProbe(http={CORE_HEALTH: 200}), "http://localhost:18000").ok

    unwell = preflight.core_reachable(FakeProbe(http={CORE_HEALTH: 503}), "http://localhost:18000")
    assert not unwell.ok and "503" in unwell.detail

    down = preflight.core_reachable(FakeProbe(http={CORE_HEALTH: ProbeError("connection refused")}), "http://localhost:18000")
    assert not down.ok and "connection refused" in down.detail


def test_postgres_must_answer_a_query_and_its_url_with_the_password_is_never_reported():
    url = "postgresql://user:hunter2@localhost:55432/incidentgpt"

    assert preflight.database_answers(FakeProbe(sql={"SELECT 1": [(1,)]}), url).ok

    down = preflight.database_answers(FakeProbe(sql={"SELECT 1": ProbeError("connection refused")}), url)
    assert not down.ok and "connection refused" in down.detail
    assert "hunter2" not in down.name + down.detail


def test_postgres_answering_something_other_than_one_is_not_healthy():
    assert not preflight.database_answers(FakeProbe(sql={"SELECT 1": []}), "postgresql://u:p@h/d").ok


# --- metrics ----------------------------------------------------------------------------------------------------


def test_prometheus_must_return_samples_for_the_target():
    query = 'count_over_time(container_memory_working_set_bytes{namespace="demo",pod=~"payment-.*",container="payment"}[5m])'
    assert preflight.target_has_samples(FakeProbe(prom={query: [{"value": [0, "42"]}]}), "payment").ok
    assert not preflight.target_has_samples(FakeProbe(prom={query: []}), "payment").ok


def test_kube_state_metrics_must_be_reporting_pods():
    query = 'kube_pod_info{namespace="demo"}'
    assert preflight.kube_state_metrics_up(FakeProbe(prom={query: [{"value": [0, "1"]}]})).ok
    assert not preflight.kube_state_metrics_up(FakeProbe(prom={query: []})).ok


# --- the worker and the harness's own mode ----------------------------------------------------------------------

CORE_DEPLOY = "-n incidentgpt get deploy incidentgpt-core -o json"


def _core_with_mode(mode):
    env = [{"name": "INCIDENTGPT_DIAGNOSIS_MODE", "value": mode}] if mode else []
    return json.dumps({"spec": {"template": {"spec": {"containers": [{"env": env}]}}}})


def test_the_worker_must_be_running_when_the_chunk_needs_it():
    assert preflight.worker_running(FakeProbe(processes={"incidentgpt.reasoning.shadow"}), required=True).ok
    assert not preflight.worker_running(FakeProbe(), required=True).ok
    assert preflight.worker_running(FakeProbe(), required=False).ok


def test_the_harness_must_run_in_the_same_diagnosis_mode_as_core():
    # The harness reads its own environment, not Core's: chunk 0's rehearsals recorded rules_only for this reason.
    both_ai = FakeProbe(kubectl={CORE_DEPLOY: _core_with_mode("ai")}, env={"INCIDENTGPT_DIAGNOSIS_MODE": "ai"})
    assert preflight.harness_mode_matches_core(both_ai, expected="ai").ok

    unset = FakeProbe(kubectl={CORE_DEPLOY: _core_with_mode("ai")}, env={})
    assert not preflight.harness_mode_matches_core(unset, expected="ai").ok

    core_rules = FakeProbe(kubectl={CORE_DEPLOY: _core_with_mode("rules")}, env={"INCIDENTGPT_DIAGNOSIS_MODE": "ai"})
    assert not preflight.harness_mode_matches_core(core_rules, expected="ai").ok


# --- host and code ----------------------------------------------------------------------------------------------


def test_the_disk_needs_room_for_snapshots():
    assert preflight.disk_has_room(FakeProbe(disk=10**11)).ok
    assert not preflight.disk_has_room(FakeProbe(disk=10**8)).ok


def test_the_tree_must_be_clean_and_contain_the_design_commit():
    clean = FakeProbe(git={"status --porcelain": "", "merge-base --is-ancestor abc123 HEAD": ""})
    assert preflight.code_matches_design(clean, design_commit="abc123").ok

    dirty = FakeProbe(git={"status --porcelain": " M runner.py\n", "merge-base --is-ancestor abc123 HEAD": ""})
    assert not preflight.code_matches_design(dirty, design_commit="abc123").ok

    unrelated = FakeProbe(git={"status --porcelain": "", "merge-base --is-ancestor abc123 HEAD": ProbeError("not an ancestor")})
    assert not preflight.code_matches_design(unrelated, design_commit="abc123").ok


def test_before_pre_registration_there_is_no_design_commit_to_check_but_the_tree_must_still_be_clean():
    clean = FakeProbe(git={"status --porcelain": ""})
    assert preflight.code_matches_design(clean, design_commit=None).ok
    assert not preflight.code_matches_design(FakeProbe(git={"status --porcelain": "?? x"}), design_commit=None).ok


# --- the frozen values ------------------------------------------------------------------------------------------


def test_a_counted_chunk_needs_a_filled_header_that_matches_the_system():
    header = {"abstain_threshold": 0.35}
    running = {"abstain_threshold": 0.35}
    ok = preflight.frozen_values_match(header, running, counted=True, keys=("abstain_threshold",), filled=True)
    assert ok.ok

    changed = preflight.frozen_values_match(header, {"abstain_threshold": 0.4}, counted=True, keys=("abstain_threshold",), filled=True)
    assert not changed.ok
    assert "abstain_threshold" in changed.detail

    unfilled = preflight.frozen_values_match({}, running, counted=True, keys=("abstain_threshold",), filled=False)
    assert not unfilled.ok
    assert "pre-regist" in unfilled.detail


def test_a_pilot_does_not_need_a_filled_header():
    check = preflight.frozen_values_match({}, {}, counted=False, keys=("abstain_threshold",), filled=False)

    assert check.ok


# --- running them all -------------------------------------------------------------------------------------------


def test_an_unexpected_error_in_a_check_is_a_failed_check_not_a_crash():
    def broken(probe):
        raise RuntimeError("boom")

    results = preflight.run_checks([("broken one", broken)], probe=FakeProbe())

    assert len(results) == 1
    assert not results[0].ok
    assert "boom" in results[0].detail


def test_all_ok_is_false_when_any_check_failed():
    ok = preflight.Check("a", True, "")
    bad = preflight.Check("b", False, "why")

    assert preflight.all_ok([ok])
    assert not preflight.all_ok([ok, bad])


@pytest.mark.parametrize("size", [10**9, 3 * 10**9])
def test_disk_threshold_is_two_gigabytes(size):
    assert preflight.disk_has_room(FakeProbe(disk=size)).ok is (size >= 2 * 10**9)


# --- the previous trial's fault must have left the lookback, whichever folder it was recorded in ----------------
#
# The harness works this out from the trial files in the one folder it was given. Pilots, held-out trials and the older
# development trials live in separate folders, so the first trial after switching folders would not know that a fault
# ended a few minutes ago, and its baseline would carry the tail of that fault.

NOW = datetime.datetime(2026, 12, 1, 10, 0, tzinfo=datetime.timezone.utc)
LOOKBACK = datetime.timedelta(minutes=10)


def _trial_ended(directory, name, minutes_ago):
    ended = NOW - datetime.timedelta(minutes=minutes_ago)
    (directory / f"{name}.json").write_text(json.dumps({"trial_id": name, "completed_at": ended.isoformat()}), encoding="utf-8")


def test_with_no_earlier_trial_there_is_nothing_to_wait_for(tmp_path):
    assert preflight.previous_trial_aged_out([tmp_path, tmp_path / "missing"], NOW, LOOKBACK).ok


def test_a_trial_that_ended_inside_the_lookback_blocks_and_says_how_much_longer(tmp_path):
    _trial_ended(tmp_path, "TRIAL-7002", minutes_ago=4)

    check = preflight.previous_trial_aged_out([tmp_path], NOW, LOOKBACK)

    assert not check.ok
    assert "TRIAL-7002" in check.detail and "wait 6 more minutes" in check.detail


def test_a_trial_that_ended_before_the_lookback_does_not_block(tmp_path):
    _trial_ended(tmp_path, "TRIAL-7002", minutes_ago=11)

    assert preflight.previous_trial_aged_out([tmp_path], NOW, LOOKBACK).ok


def test_the_latest_trial_in_any_folder_is_the_one_that_counts(tmp_path):
    held_out, pilots = tmp_path / "heldout", tmp_path / "pilots"
    held_out.mkdir()
    pilots.mkdir()
    _trial_ended(held_out, "TRIAL-5001", minutes_ago=300)
    _trial_ended(pilots, "TRIAL-7004", minutes_ago=2)

    check = preflight.previous_trial_aged_out([held_out, pilots], NOW, LOOKBACK)

    assert not check.ok and "TRIAL-7004" in check.detail


def test_a_record_that_cannot_be_read_is_ignored_as_the_harness_ignores_it(tmp_path):
    (tmp_path / "TRIAL-1.json").write_text("{not json", encoding="utf-8")
    (tmp_path / "TRIAL-2.json").write_text(json.dumps({"trial_id": "TRIAL-2"}), encoding="utf-8")

    assert preflight.previous_trial_aged_out([tmp_path], NOW, LOOKBACK).ok
