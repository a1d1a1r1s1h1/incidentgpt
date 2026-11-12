"""The evaluation CLI carries no database password (Task 24).

`--database-url` used to default to a URL with the committed dev password in it. After the credentials moved
into Kubernetes Secrets that default would be wrong at best and a leaked secret at worst, so the URL now comes
from `--database-url` or $DATABASE_URL, and a live run without one says where to find it.
"""
from __future__ import annotations

import inspect

import pytest
from evaluation import cli


def test_there_is_no_committed_default(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)

    assert cli.build_parser().parse_args(["run", "memory-exhaustion-100MB"]).database_url is None


def test_the_environment_supplies_it(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost:5432/db")

    assert cli.build_parser().parse_args(["run", "memory-exhaustion-100MB"]).database_url == "postgresql://u:p@localhost:5432/db"


def test_the_module_carries_no_password():
    assert "dev-password" not in inspect.getsource(cli)


def test_a_live_run_without_a_database_url_says_where_to_get_one(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)

    def no_cluster(*args, **kwargs):
        raise AssertionError("the harness must not start without a database URL")

    monkeypatch.setattr(cli, "LiveHarness", no_cluster)

    with pytest.raises(SystemExit) as stopped:
        cli.main(["--trials-dir", str(tmp_path), "run", "memory-exhaustion-100MB"])

    message = str(stopped.value)
    assert "DATABASE_URL" in message and "incidentgpt-core-secrets" in message
