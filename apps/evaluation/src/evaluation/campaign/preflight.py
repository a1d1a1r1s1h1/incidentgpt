"""The checks a chunk passes before it injects anything.

Each one is a lesson already paid for: a chaos object left from the last trial, a node with no chaos-daemon, an alert
that was already firing, Tempo down (which empties the evidence of every failure class, validity section 9), a harness
running in a different diagnosis mode from Core (chunk 0's rehearsals recorded `rules_only` for this reason), a dirty
tree. A check never raises: a failure, and a question it could not get answered, both come back as a failed `Check`
with the reason, so a chunk stops with something readable.

Everything here asks the world through a `Probe`, so it is tested without a cluster (`probe.SubprocessProbe` is the
real one).
"""
from __future__ import annotations

import dataclasses
import datetime
import functools
import json
import math
import pathlib
from collections.abc import Callable, Mapping, Sequence
from typing import Any, ParamSpec, Protocol

from evaluation.campaign.plan import frozen_mismatches

DEMO_NAMESPACE = "demo"
CHAOS_KINDS = ("stresschaos", "networkchaos", "podchaos", "dnschaos")
TEMPO_PROXY = "/api/v1/namespaces/monitoring/services/tempo:3200/proxy"
CORE_LOG_WINDOW = "--since=10m"
SCOPE_FAILURE_TEXT = "scope computation failed"
WORKER_COMMAND = "incidentgpt.reasoning.shadow"
MODE_VARIABLE = "INCIDENTGPT_DIAGNOSIS_MODE"
# Snapshots, trial files and the zip backup all land on this disk.
MIN_FREE_BYTES = 2 * 10**9


class ProbeError(RuntimeError):
    """A question about the cluster, the host or the repository could not be answered."""


class Probe(Protocol):
    """What a preflight may ask. Answers are text or parsed JSON, never a live handle."""

    env: Mapping[str, str]

    def kubectl(self, args: Sequence[str]) -> str: ...

    def prometheus(self, query: str) -> list[dict[str, Any]]: ...

    def process_running(self, pattern: str) -> bool: ...

    def disk_free(self) -> int: ...

    def git(self, args: Sequence[str]) -> str: ...

    def http_status(self, url: str) -> int: ...

    def sql(self, database_url: str, query: str) -> list[tuple[Any, ...]]: ...


@dataclasses.dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str = ""


P = ParamSpec("P")


def _guarded(name: str) -> Callable[[Callable[P, Check]], Callable[P, Check]]:
    """A question that cannot be answered fails the check, with the reason, instead of raising."""

    def decorate(check: Callable[P, Check]) -> Callable[P, Check]:
        @functools.wraps(check)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> Check:
            try:
                return check(*args, **kwargs)
            except ProbeError as error:
                return Check(name, False, f"could not find out: {error}")

        return wrapper

    return decorate


def _load_json(text: str, what: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise ProbeError(f"{what} did not return JSON ({error})") from error


def _alert_label(metric: Mapping[str, str]) -> str:
    """`AlertName (service)`: the service is the scrape job, and it decides which cells the alert blocks."""
    alertname = metric.get("alertname", "?")
    return f"{alertname} ({metric['job']})" if metric.get("job") else alertname


def _names(listing: Any, kind: str) -> list[str]:
    items = listing.get("items", []) if isinstance(listing, dict) else []
    return [f"{kind}/{item.get('metadata', {}).get('name', '?')}" for item in items]


# --- the cluster is quiet ---------------------------------------------------------------------------------------


@_guarded("no chaos objects left")
def no_chaos_objects(probe: Probe) -> Check:
    """A leftover fault would be injected into the next trial's baseline, or hold a resource the next one needs."""
    name = "no chaos objects left"
    leftovers: list[str] = []
    for kind in CHAOS_KINDS:
        listing = _load_json(probe.kubectl(["-n", DEMO_NAMESPACE, "get", kind, "-o", "json"]), kind)
        leftovers += _names(listing, kind)
    jobs = probe.kubectl(["-n", DEMO_NAMESPACE, "get", "jobs", "-l", "app=load-surge", "-o", "json"])
    leftovers += _names(_load_json(jobs, "load-surge jobs"), "job")
    if leftovers:
        return Check(name, False, "still there: " + ", ".join(leftovers))
    return Check(name, True, f"none in {DEMO_NAMESPACE}")


@_guarded("chaos-daemon on every node")
def chaos_daemon_on_every_node(probe: Probe) -> Check:
    """A fault on a node with no chaos-daemon is accepted and then silently does nothing."""
    name = "chaos-daemon on every node"
    daemon = _load_json(
        probe.kubectl(["-n", "chaos-mesh", "get", "daemonset", "chaos-daemon", "-o", "json"]), "chaos-daemon"
    )
    status = daemon.get("status", {})
    ready = int(status.get("numberReady", 0))
    desired = int(status.get("desiredNumberScheduled", 0))
    nodes = len(_load_json(probe.kubectl(["get", "nodes", "-o", "json"]), "nodes").get("items", []))
    detail = f"{ready} ready of {desired} wanted; the cluster has {nodes} nodes"
    return Check(name, ready == desired and ready >= nodes, detail)


@_guarded("no alert firing")
def no_alert_firing(probe: Probe) -> Check:
    """An alert already firing is an incident the trial did not cause, and it would be scored against the trial."""
    name = "no alert firing"
    firing = probe.prometheus(f'ALERTS{{alertstate="firing",namespace="{DEMO_NAMESPACE}"}}')
    if not firing:
        return Check(name, True, "none")
    alerts = sorted({_alert_label(row.get("metric", {})) for row in firing})
    return Check(name, False, "firing now: " + ", ".join(alerts))


# --- the harness's own connections ------------------------------------------------------------------------------
#
# The harness waits up to half an hour for old telemetry to age out before it first touches Core or Postgres, so a
# port-forward that has dropped would cost half an hour per excluded trial if it were only found there.


@_guarded("Core answers")
def core_reachable(probe: Probe, core_url: str) -> Check:
    name = "Core answers"
    status = probe.http_status(f"{core_url.rstrip('/')}/health")
    return Check(name, status == 200, f"/health returned {status}")


@_guarded("Postgres answers")
def database_answers(probe: Probe, database_url: str) -> Check:
    """The URL carries the password, so it is used and never reported."""
    name = "Postgres answers"
    rows = probe.sql(database_url, "SELECT 1")
    if [tuple(row) for row in rows] == [(1,)]:
        return Check(name, True, "answers a query")
    return Check(name, False, f"SELECT 1 returned {rows!r}")


# --- the evidence sources work (validity section 9) -------------------------------------------------------------


@_guarded("Tempo answers")
def tempo_answers(probe: Probe) -> Check:
    """With Tempo down, scope computation fails for every incident and every class abstains on empty evidence."""
    name = "Tempo answers"
    ready = probe.kubectl(["get", "--raw", f"{TEMPO_PROXY}/ready"]).strip()
    if ready != "ready":
        return Check(name, False, f"Tempo says {ready!r}, not 'ready'")
    search = _load_json(probe.kubectl(["get", "--raw", f"{TEMPO_PROXY}/api/search?limit=1"]), "Tempo search")
    if not isinstance(search, dict) or "traces" not in search:
        return Check(name, False, "Tempo is ready but its search did not return a trace list")
    return Check(name, True, "ready, and search answers")


@_guarded("no scope failures in Core's log")
def no_scope_failures(probe: Probe) -> Check:
    name = "no scope failures in Core's log"
    log = probe.kubectl(["-n", "incidentgpt", "logs", "deploy/incidentgpt-core", CORE_LOG_WINDOW])
    failures = log.count(SCOPE_FAILURE_TEXT)
    if failures:
        return Check(name, False, f"'{SCOPE_FAILURE_TEXT}' appears {failures} time(s) in the last 10 minutes")
    return Check(name, True, "none in the last 10 minutes")


@_guarded("target has metric samples")
def target_has_samples(probe: Probe, service: str) -> Check:
    """The fault's own signal must be scraped, or the trial's evidence has nothing to read."""
    name = "target has metric samples"
    query = (
        f'count_over_time(container_memory_working_set_bytes{{namespace="{DEMO_NAMESPACE}",'
        f'pod=~"{service}-.*",container="{service}"}}[5m])'
    )
    rows = probe.prometheus(query)
    counts = [float(row["value"][1]) for row in rows if "value" in row]
    if any(count > 0 for count in counts):
        return Check(name, True, f"{service}: {max(counts):.0f} samples in 5 minutes")
    return Check(name, False, f"no memory samples for {service} in the last 5 minutes")


@_guarded("kube-state-metrics reporting")
def kube_state_metrics_up(probe: Probe) -> Check:
    name = "kube-state-metrics reporting"
    rows = probe.prometheus(f'kube_pod_info{{namespace="{DEMO_NAMESPACE}"}}')
    if rows:
        return Check(name, True, f"{len(rows)} pods reported")
    return Check(name, False, "kube_pod_info has no pods for the demo namespace")


# --- the reasoning side ----------------------------------------------------------------------------------------


@_guarded("AI worker running")
def worker_running(probe: Probe, required: bool) -> Check:
    name = "AI worker running"
    if not required:
        return Check(name, True, "not needed for this chunk")
    if probe.process_running(WORKER_COMMAND):
        return Check(name, True, "running")
    return Check(name, False, f"no process running {WORKER_COMMAND}")


@_guarded("harness mode matches Core")
def harness_mode_matches_core(probe: Probe, expected: str) -> Check:
    """The harness reads its own environment for the diagnosis mode, not Core's, so both are checked."""
    name = "harness mode matches Core"
    deployment = _load_json(
        probe.kubectl(["-n", "incidentgpt", "get", "deploy", "incidentgpt-core", "-o", "json"]), "Core deployment"
    )
    core_mode = None
    for container in deployment.get("spec", {}).get("template", {}).get("spec", {}).get("containers", []):
        for entry in container.get("env") or []:
            if entry.get("name") == MODE_VARIABLE:
                core_mode = entry.get("value")
    harness_mode = probe.env.get(MODE_VARIABLE)
    detail = f"Core: {core_mode or 'unset'}; harness: {harness_mode or 'unset'}; wanted: {expected}"
    return Check(name, core_mode == expected and harness_mode == expected, detail)


# --- the host and the code --------------------------------------------------------------------------------------


@_guarded("disk has room")
def disk_has_room(probe: Probe) -> Check:
    name = "disk has room"
    free = probe.disk_free()
    return Check(name, free >= MIN_FREE_BYTES, f"{free / 10**9:.1f} GB free, need {MIN_FREE_BYTES / 10**9:.0f}")


@_guarded("code is the pre-registered code")
def code_matches_design(probe: Probe, design_commit: str | None) -> Check:
    """A dirty tree, or code that does not contain the design commit, is not the system that was pre-registered.

    Before pre-registration there is no design commit yet, so only the clean tree is checked."""
    name = "code is the pre-registered code"
    changes = probe.git(["status", "--porcelain"]).strip()
    if changes:
        shown = "; ".join(changes.splitlines()[:5])
        return Check(name, False, f"the working tree has uncommitted changes: {shown}")
    if design_commit is None:
        return Check(name, True, "clean (no design commit yet)")
    try:
        probe.git(["merge-base", "--is-ancestor", design_commit, "HEAD"])
    except ProbeError as error:
        return Check(name, False, f"{design_commit} is not an ancestor of HEAD ({error})")
    return Check(name, True, f"clean, and contains {design_commit}")


def previous_trial_aged_out(
    trial_dirs: Sequence[pathlib.Path], now: datetime.datetime, lookback: datetime.timedelta
) -> Check:
    """The previous trial's fault must have left the lookback before the next trial's baseline is taken.

    The harness works this out from the trial files in the one folder it was given. Pilots, held-out trials and the
    older development trials live in separate folders, so the first trial after switching folders would not know that a
    fault ended a few minutes ago, and its baseline would carry the tail of that fault. This looks in every folder."""
    name = "previous trial's telemetry has aged out"
    latest: tuple[datetime.datetime, str] | None = None
    for directory in trial_dirs:
        for path in sorted(directory.glob("TRIAL-*.json")):
            try:
                completed = json.loads(path.read_text(encoding="utf-8")).get("completed_at")
                ended = datetime.datetime.fromisoformat(completed) if completed else None
            except (OSError, ValueError, AttributeError):
                continue  # unreadable or incomplete: ignored, exactly as the harness ignores it
            if ended is None:
                continue
            if ended.tzinfo is None:
                ended = ended.replace(tzinfo=datetime.timezone.utc)
            if latest is None or ended > latest[0]:
                latest = (ended, path.stem)
    if latest is None:
        return Check(name, True, "no earlier trial on record")
    ended, trial_id = latest
    remaining = ended + lookback - now
    if remaining <= datetime.timedelta(0):
        return Check(name, True, f"{trial_id} ended {int((now - ended).total_seconds() // 60)} minutes ago")
    minutes = math.ceil(remaining.total_seconds() / 60)
    ago = int((now - ended).total_seconds() // 60)
    return Check(name, False, f"{trial_id} ended {ago} minutes ago and its fault is still inside the lookback: wait {minutes} more minutes")


def frozen_values_match(
    header: Mapping[str, Any],
    running: Mapping[str, Any],
    *,
    counted: bool,
    keys: Sequence[str],
    filled: bool,
) -> Check:
    """A counted chunk needs the ledger header filled in and every frozen value to match the running system.

    A pilot only validates the apparatus, so it needs neither."""
    name = "frozen values match the ledger"
    if not counted:
        return Check(name, True, "a pilot: nothing is counted")
    if not filled:
        return Check(name, False, "the ledger header is blank: pre-registration has not happened")
    problems = frozen_mismatches(header, running, keys)
    if problems:
        return Check(name, False, "; ".join(problems))
    return Check(name, True, f"{len(keys)} values match")


# --- running them -----------------------------------------------------------------------------------------------


def run_checks(checks: Sequence[tuple[str, Callable[[Probe], Check]]], probe: Probe) -> list[Check]:
    """Every check runs even after one fails, so the operator sees all the problems at once. A check that blows up
    unexpectedly is a failed check named after it, not a crash."""
    results: list[Check] = []
    for name, check in checks:
        try:
            results.append(check(probe))
        except Exception as error:  # noqa: BLE001 - a broken check must not hide the others
            results.append(Check(name, False, f"the check itself failed: {type(error).__name__}: {error}"))
    return results


def all_ok(results: Sequence[Check]) -> bool:
    return all(result.ok for result in results)
