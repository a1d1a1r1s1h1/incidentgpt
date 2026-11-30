"""The real probe behind the preflight: kubectl, Prometheus through the API proxy, git, the process list, the disk.

The commands it runs are injected as a fake `run`, so these tests check what is asked and how a failure is reported
(always as a ProbeError with the reason, never a raw subprocess exception), without a cluster."""
from __future__ import annotations

import json
import os
import pathlib
import subprocess

import pytest
from evaluation.campaign.preflight import ProbeError
from evaluation.campaign.probe import SubprocessProbe


class FakeRun:
    """Stands in for subprocess.run: records every command and plays back canned results or exceptions."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls: list[list[str]] = []

    def __call__(self, command, **kwargs):
        self.calls.append(list(command))
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def done(stdout="", stderr="", returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def probe_with(*results, platform="win32", context=None, tmp_path=None):
    run = FakeRun(*results)
    probe = SubprocessProbe(
        repo=pathlib.Path("repo"),
        disk_path=tmp_path or pathlib.Path("."),
        kube_context=context,
        platform=platform,
        run=run,
    )
    return probe, run


# --- kubectl ----------------------------------------------------------------------------------------------------


def test_kubectl_runs_the_arguments_and_returns_what_it_printed():
    probe, run = probe_with(done(stdout="pods\n"))

    assert probe.kubectl(["-n", "demo", "get", "pods"]) == "pods\n"
    assert run.calls == [["kubectl", "-n", "demo", "get", "pods"]]


def test_a_named_context_is_passed_before_the_arguments():
    probe, run = probe_with(done(), context="kind-incidentgpt")

    probe.kubectl(["get", "nodes"])

    assert run.calls == [["kubectl", "--context", "kind-incidentgpt", "get", "nodes"]]


def test_a_failing_kubectl_is_a_probe_error_carrying_its_message():
    probe, _ = probe_with(done(stderr="Unable to connect to the server", returncode=1))

    with pytest.raises(ProbeError, match="Unable to connect"):
        probe.kubectl(["get", "nodes"])


def test_a_missing_kubectl_is_a_probe_error_that_names_it():
    probe, _ = probe_with(FileNotFoundError("kubectl"))

    with pytest.raises(ProbeError, match="kubectl"):
        probe.kubectl(["get", "nodes"])


def test_a_kubectl_that_hangs_is_a_probe_error_not_a_hang():
    probe, _ = probe_with(subprocess.TimeoutExpired("kubectl", 60))

    with pytest.raises(ProbeError, match="timed out"):
        probe.kubectl(["get", "nodes"])


# --- Prometheus, through the API server's service proxy ---------------------------------------------------------


def test_prometheus_is_asked_through_the_service_proxy_with_the_query_encoded():
    body = json.dumps({"status": "success", "data": {"result": [{"metric": {}, "value": [0, "1"]}]}})
    probe, run = probe_with(done(stdout=body))

    rows = probe.prometheus('ALERTS{alertstate="firing"}')

    assert rows == [{"metric": {}, "value": [0, "1"]}]
    (command,) = run.calls
    assert command[:3] == ["kubectl", "get", "--raw"]
    assert command[3] == (
        "/api/v1/namespaces/monitoring/services/kps-kube-prometheus-stack-prometheus:9090/proxy"
        "/api/v1/query?query=ALERTS%7Balertstate%3D%22firing%22%7D"
    )


def test_a_prometheus_error_status_is_a_probe_error_with_prometheus_own_words():
    body = json.dumps({"status": "error", "error": "parse error at char 5"})
    probe, _ = probe_with(done(stdout=body))

    with pytest.raises(ProbeError, match="parse error"):
        probe.prometheus("not a query")


def test_a_prometheus_answer_that_is_not_json_is_a_probe_error():
    probe, _ = probe_with(done(stdout="<html>bad gateway</html>"))

    with pytest.raises(ProbeError, match="JSON"):
        probe.prometheus("up")


# --- git --------------------------------------------------------------------------------------------------------


def test_git_runs_in_the_repository_the_probe_was_given():
    probe, run = probe_with(done(stdout=""))

    probe.git(["status", "--porcelain"])

    assert run.calls == [["git", "-C", "repo", "status", "--porcelain"]]


def test_a_failing_git_command_is_a_probe_error():
    probe, _ = probe_with(done(stderr="fatal: Not a valid commit name abc", returncode=128))

    with pytest.raises(ProbeError, match="Not a valid commit"):
        probe.git(["merge-base", "--is-ancestor", "abc", "HEAD"])


# --- the process list -------------------------------------------------------------------------------------------


def test_on_windows_the_worker_is_found_by_command_line_and_the_asking_shell_is_left_out():
    probe, run = probe_with(done(stdout="1\n"), platform="win32")

    assert probe.process_running("incidentgpt.reasoning.shadow") is True

    (command,) = run.calls
    assert command[0] == "powershell"
    script = command[-1]
    assert "incidentgpt.reasoning.shadow" in script
    assert "$PID" in script  # the shell that is asking would otherwise match its own command line


def test_on_windows_no_match_is_false():
    probe, _ = probe_with(done(stdout="0\n"), platform="win32")

    assert probe.process_running("incidentgpt.reasoning.shadow") is False


def test_a_quote_in_the_pattern_cannot_break_out_of_the_powershell_string():
    probe, run = probe_with(done(stdout="0"), platform="win32")

    probe.process_running("a'b")

    assert "a''b" in run.calls[0][-1]


def test_elsewhere_pgrep_decides_and_exit_one_just_means_no_match():
    found, run = probe_with(done(returncode=0), platform="linux")
    assert found.process_running("worker") is True
    assert run.calls == [["pgrep", "-f", "worker"]]

    absent, _ = probe_with(done(returncode=1), platform="linux")
    assert absent.process_running("worker") is False

    broken, _ = probe_with(done(stderr="pgrep: bad option", returncode=2), platform="linux")
    with pytest.raises(ProbeError, match="bad option"):
        broken.process_running("worker")


# --- HTTP and SQL -----------------------------------------------------------------------------------------------


class FakeResponse:
    def __init__(self, status_code):
        self.status_code = status_code


def test_http_status_is_the_status_code_of_a_get():
    seen = []

    def get(url, timeout):
        seen.append((url, timeout))
        return FakeResponse(200)

    probe = SubprocessProbe(repo=pathlib.Path("."), disk_path=pathlib.Path("."), http_get=get)

    assert probe.http_status("http://localhost:18000/health") == 200
    assert seen[0][0] == "http://localhost:18000/health" and seen[0][1] > 0


def test_a_connection_failure_is_a_probe_error_not_an_httpx_error():
    import httpx

    def get(url, timeout):
        raise httpx.ConnectError("refused")

    probe = SubprocessProbe(repo=pathlib.Path("."), disk_path=pathlib.Path("."), http_get=get)

    with pytest.raises(ProbeError, match="refused"):
        probe.http_status("http://localhost:18000/health")


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows
        self.executed = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, query):
        self.executed.append(query)

    def fetchall(self):
        return self.rows


class FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self):
        return self._cursor


def test_sql_runs_the_query_and_returns_the_rows():
    cursor = FakeCursor([(1,)])
    seen = []

    def connect(url, **kwargs):
        seen.append(url)
        return FakeConnection(cursor)

    probe = SubprocessProbe(repo=pathlib.Path("."), disk_path=pathlib.Path("."), connect=connect)

    assert probe.sql("postgresql://u:p@h/d", "SELECT 1") == [(1,)]
    assert cursor.executed == ["SELECT 1"] and seen == ["postgresql://u:p@h/d"]


def test_a_database_error_is_a_probe_error_that_never_carries_the_password():
    url = "postgresql://user:hunter2@localhost:55432/incidentgpt"

    def connect(given, **kwargs):
        raise RuntimeError(f"could not connect using {given}")

    probe = SubprocessProbe(repo=pathlib.Path("."), disk_path=pathlib.Path("."), connect=connect)

    with pytest.raises(ProbeError) as raised:
        probe.sql(url, "SELECT 1")

    assert "hunter2" not in str(raised.value)
    assert "could not connect" in str(raised.value)


# --- the disk and the environment -------------------------------------------------------------------------------


def test_disk_free_is_the_free_space_of_the_folder_given(tmp_path):
    probe, _ = probe_with(tmp_path=tmp_path)

    assert probe.disk_free() > 0


def test_a_missing_disk_folder_is_a_probe_error(tmp_path):
    probe, _ = probe_with(tmp_path=tmp_path / "gone")

    with pytest.raises(ProbeError, match="gone"):
        probe.disk_free()


def test_the_environment_is_the_processes_own_unless_one_is_given(monkeypatch):
    monkeypatch.setenv("INCIDENTGPT_DIAGNOSIS_MODE", "ai")

    assert SubprocessProbe(repo=pathlib.Path("."), disk_path=pathlib.Path(".")).env["INCIDENTGPT_DIAGNOSIS_MODE"] == "ai"
    given = SubprocessProbe(repo=pathlib.Path("."), disk_path=pathlib.Path("."), env={"X": "1"})
    assert dict(given.env) == {"X": "1"}
    assert "PATH" in os.environ  # the default really is a copy of a populated environment
