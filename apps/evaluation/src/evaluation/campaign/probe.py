"""The real `Probe`: the commands a preflight runs against the cluster, the repository and this machine.

Prometheus is reached through the Kubernetes API server's service proxy (`kubectl get --raw`), the same way the
Prometheus image's missing `wget` was worked around in the demo runbook, so nothing needs a port-forward to be alive.
Every way a command can fail (not installed, hung, non-zero exit, unreadable answer) comes back as a `ProbeError`
with the reason, so the checks above it can report instead of crash.
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import httpx
import psycopg

from evaluation.campaign.preflight import ProbeError

PROMETHEUS_PROXY = "/api/v1/namespaces/monitoring/services/kps-kube-prometheus-stack-prometheus:9090/proxy"
COMMAND_TIMEOUT_SECONDS = 60.0
HTTP_TIMEOUT_SECONDS = 10.0


class SubprocessProbe:
    def __init__(
        self,
        repo: pathlib.Path,
        disk_path: pathlib.Path,
        *,
        kube_context: str | None = None,
        env: Mapping[str, str] | None = None,
        platform: str = sys.platform,
        run: Callable[..., Any] = subprocess.run,
        timeout: float = COMMAND_TIMEOUT_SECONDS,
        http_get: Callable[..., Any] = httpx.get,
        connect: Callable[..., Any] = psycopg.connect,
    ) -> None:
        self._repo = repo
        self._disk_path = disk_path
        self._kube_context = kube_context
        self._platform = platform
        self._run = run
        self._timeout = timeout
        self._http_get = http_get
        self._connect = connect
        # What the harness itself will run with: it reads its own environment, not Core's.
        self.env: Mapping[str, str] = dict(os.environ if env is None else env)

    def _execute(self, command: Sequence[str]) -> Any:
        try:
            return self._run(
                list(command),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._timeout,
                check=False,
            )
        except FileNotFoundError as error:
            raise ProbeError(f"{command[0]} is not installed or not on PATH") from error
        except subprocess.TimeoutExpired as error:
            raise ProbeError(f"{' '.join(command[:3])} timed out after {self._timeout:.0f}s") from error

    def _output(self, command: Sequence[str]) -> str:
        result = self._execute(command)
        if result.returncode != 0:
            message = (result.stderr or result.stdout or "").strip() or f"exit code {result.returncode}"
            raise ProbeError(f"{' '.join(command[:3])}: {message}")
        return str(result.stdout)

    def kubectl(self, args: Sequence[str]) -> str:
        context = ["--context", self._kube_context] if self._kube_context else []
        return self._output(["kubectl", *context, *args])

    def prometheus(self, query: str) -> list[dict[str, Any]]:
        path = f"{PROMETHEUS_PROXY}/api/v1/query?query={urllib.parse.quote(query, safe='')}"
        text = self.kubectl(["get", "--raw", path])
        try:
            body = json.loads(text)
        except json.JSONDecodeError as error:
            raise ProbeError(f"Prometheus did not return JSON ({error})") from error
        if not isinstance(body, dict) or body.get("status") != "success":
            reason = body.get("error", "an unexpected answer") if isinstance(body, dict) else "an unexpected answer"
            raise ProbeError(f"Prometheus: {reason}")
        result = body.get("data", {}).get("result", [])
        return list(result)

    def git(self, args: Sequence[str]) -> str:
        return self._output(["git", "-C", str(self._repo), *args])

    def process_running(self, pattern: str) -> bool:
        if self._platform == "win32":
            # `$PID` leaves out the PowerShell that is asking, whose own command line contains the pattern.
            escaped = pattern.replace("'", "''")
            script = (
                "@(Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and "
                f"$_.CommandLine -like '*{escaped}*' }}).Count"
            )
            answer = self._output(["powershell", "-NoProfile", "-NonInteractive", "-Command", script])
            try:
                return int(answer.strip() or 0) > 0
            except ValueError as error:
                raise ProbeError(f"the process list gave {answer.strip()!r}, not a count") from error
        result = self._execute(["pgrep", "-f", pattern])
        if result.returncode == 0:
            return True
        if result.returncode == 1:  # pgrep's way of saying nothing matched
            return False
        raise ProbeError(f"pgrep: {(result.stderr or '').strip() or f'exit code {result.returncode}'}")

    def http_status(self, url: str) -> int:
        try:
            return int(self._http_get(url, timeout=HTTP_TIMEOUT_SECONDS).status_code)
        except httpx.HTTPError as error:
            raise ProbeError(f"{url}: {error}") from error

    def sql(self, database_url: str, query: str) -> list[tuple[Any, ...]]:
        """A read-only query. The URL carries the password, so it is scrubbed from anything that is reported."""
        try:
            with (
                self._connect(database_url, connect_timeout=int(HTTP_TIMEOUT_SECONDS)) as connection,
                connection.cursor() as cursor,
            ):
                cursor.execute(query)
                return [tuple(row) for row in cursor.fetchall()]
        except Exception as error:  # the driver has its own hierarchy, and may quote the connection string
            password = urllib.parse.urlsplit(database_url).password
            message = str(error).replace(database_url, "<database url>")
            if password:
                message = message.replace(password, "***")
            raise ProbeError(f"the database did not answer: {message}") from None

    def disk_free(self) -> int:
        try:
            return shutil.disk_usage(self._disk_path).free
        except OSError as error:
            raise ProbeError(f"cannot read the disk at {self._disk_path}: {error}") from error
