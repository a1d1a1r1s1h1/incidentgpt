"""Shadow reasoning (ADR-007): off by default, and never able to change what the pipeline decided.

No model, database or network is used: the engine runs against a scripted fake model, and the
database is a recording stand-in. What is checked is the contract that matters -- the switch, the
event it records, how it fails, and that it never writes the incident row.
"""
from __future__ import annotations

import contextlib
import datetime
import json
import pathlib
import uuid
from typing import Any

import httpx
import pytest
from incidentgpt.reasoning import repository, shadow
from incidentgpt.reasoning.engine import ReasoningEngine
from incidentgpt.reasoning.provider import FakeProvider, ProviderRefused, ProviderResponse, ToolCall

REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
CORPUS = REPO_ROOT / "knowledge" / "runbooks"
INCIDENT_ID = uuid.UUID("11111111-2222-4333-8444-555555555555")
NOW = datetime.datetime(2026, 10, 21, 21, 0, tzinfo=datetime.UTC)

SCOPE = {
    "namespace": "demo",
    "pod": "payment-abc",
    "deployment": "payment",
    "services": ["payment"],
    "upstream_services": ["checkout"],
    "downstream_services": [],
}
SUMMARY = {
    "oom_killed_count": {"value": 5, "evidence_refs": ["k8s_resource_event:1"]},
    "memory_peak_ratio": {"value": 0.98, "evidence_refs": ["prometheus:memory_ratio"]},
}
CORRELATION = {
    "decision": "candidate",
    "top_category": "memory_exhaustion",
    "top_score": 0.77,
    "abstain_threshold": 0.35,
    "correlation_version": "1.2",
    "hypotheses": [
        {
            "category": "memory_exhaustion",
            "hypothesis_score": 0.77,
            "signals": [{"name": "oom_killed"}],
        },
        {"category": "cpu_throttling", "hypothesis_score": 0.0, "signals": []},
    ],
}
INCIDENT = {
    "incident_id": INCIDENT_ID,
    "scope": SCOPE,
    "evidence_summary": SUMMARY,
    "correlation_result": CORRELATION,
    "enrichment_ticks": 4,
    "detected_at": datetime.datetime(2026, 10, 21, 20, 0, tzinfo=datetime.UTC),
}


def _submit(**overrides: Any) -> ProviderResponse:
    arguments = {
        "decision": "confirm_candidate",
        "selected_hypothesis": "memory_exhaustion",
        "alternative_hypothesis": "cpu_throttling",
        "supporting_evidence": ["k8s_resource_event:1"],
        "contradictory_evidence": [],
        "reasoning_confidence": 0.9,
        "needs_more_data": False,
        "rationale": "Five OOM kills on the payment container.",
    }
    arguments.update(overrides)
    return ProviderResponse(
        tool_calls=[ToolCall(id="t1", name="submit_diagnosis", arguments=arguments)]
    )


def _engine(*turns: ProviderResponse) -> ReasoningEngine:
    index, _ = shadow.build_index(shadow.Settings(mode="shadow", knowledge_dir=CORPUS))
    return ReasoningEngine(FakeProvider(list(turns)), knowledge_index=index)


class _Down(FakeProvider):
    """A model server that is not there."""

    def __init__(self, error: Exception) -> None:
        super().__init__([])
        self._error = error

    def complete(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]):
        raise self._error


class RecordingConnection:
    """Stands in for a psycopg connection: records every statement, returns canned rows."""

    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.statements: list[tuple[str, Any]] = []
        self.rows = rows or []
        self.commits = 0
        self.rollbacks = 0

    def execute(self, sql: str, params: Any = ()) -> RecordingConnection:
        self.statements.append((" ".join(sql.split()), params))
        return self

    def cursor(self, row_factory: Any = None) -> RecordingConnection:
        return self

    def __enter__(self) -> RecordingConnection:
        return self

    def __exit__(self, *exc: Any) -> bool:
        return False

    def fetchall(self) -> list[dict[str, Any]]:
        return self.rows

    def fetchone(self) -> dict[str, Any] | None:
        return self.rows[0] if self.rows else None

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def events(self) -> list[tuple[str, dict[str, Any]]]:
        """(event_type, payload) of every row appended to incident_events."""
        out = []
        for sql, params in self.statements:
            if sql.startswith("INSERT INTO incident_events"):
                _incident, event_type, _actor_type, _actor_id, payload = params
                out.append((event_type, json.loads(payload)))
        return out

    def incident_writes(self) -> list[str]:
        return [
            sql
            for sql, _ in self.statements
            if sql.upper().startswith(("UPDATE INCIDENTS", "INSERT INTO INCIDENTS"))
        ]


# --- the switch ------------------------------------------------------------


def test_it_is_off_unless_explicitly_set_to_shadow():
    assert shadow.settings_from_env({}).enabled is False
    for on in ("shadow", "Shadow", " shadow "):
        assert shadow.settings_from_env({"INCIDENTGPT_REASONING": on}).enabled is True
    # A typo, "on" or "true" is not a way to turn it on.
    for off in ("", "on", "true", "1", "shadows", "full", "enabled"):
        assert shadow.settings_from_env({"INCIDENTGPT_REASONING": off}).enabled is False, off


def test_defaults_are_local_ollama_and_a_two_hour_lookback():
    settings = shadow.settings_from_env({"INCIDENTGPT_REASONING": "shadow"})
    assert (settings.provider, settings.model_name) == ("ollama", "qwen2.5:7b-instruct")
    assert settings.ollama_url == "http://localhost:11434"
    assert (settings.lookback_minutes, settings.batch, settings.poll_seconds) == (120, 3, 15)


def test_the_provider_and_model_are_settings():
    claude = shadow.settings_from_env({"INCIDENTGPT_LLM_PROVIDER": "claude"})
    assert (claude.provider, claude.model_name) == ("claude", "claude-opus-5")
    custom = shadow.settings_from_env({"INCIDENTGPT_LLM_MODEL": "qwen2.5:14b-instruct"})
    assert custom.model_name == "qwen2.5:14b-instruct"
    assert shadow.build_provider(claude).name == "anthropic"
    assert shadow.build_provider(custom).name == "ollama"
    assert shadow.build_provider(custom).model == "qwen2.5:14b-instruct"


def test_the_model_timeout_is_a_setting_and_reaches_the_provider():
    # The provider's own default (300 s) timed out on a laptop whose GPU was shared with a game.
    assert shadow.settings_from_env({}).llm_timeout_seconds == 900
    settings = shadow.settings_from_env({"INCIDENTGPT_LLM_TIMEOUT_SECONDS": "1500"})
    assert settings.llm_timeout_seconds == 1500
    assert shadow.build_provider(settings)._timeout_seconds == 1500.0
    with pytest.raises(ValueError, match="at least 1"):
        shadow.settings_from_env({"INCIDENTGPT_LLM_TIMEOUT_SECONDS": "0"})


def test_a_bad_setting_is_an_error_not_a_silent_default():
    with pytest.raises(ValueError, match="INCIDENTGPT_LLM_PROVIDER"):
        shadow.settings_from_env({"INCIDENTGPT_LLM_PROVIDER": "gpt"})
    with pytest.raises(ValueError, match="whole number"):
        shadow.settings_from_env({"INCIDENTGPT_REASONING_BATCH": "many"})
    with pytest.raises(ValueError, match="at least 1"):
        shadow.settings_from_env({"INCIDENTGPT_REASONING_LOOKBACK_MINUTES": "0"})


def test_main_does_nothing_when_off(monkeypatch, capsys):
    monkeypatch.delenv("INCIDENTGPT_REASONING", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert shadow.main([]) == 0
    assert "OFF" in capsys.readouterr().out


def _start_main(monkeypatch, mode: str) -> None:
    """Everything `main --once` needs, faked: a database URL, the Lovable token, an engine, and an empty queue."""
    monkeypatch.setenv("INCIDENTGPT_REASONING", mode)
    if mode == "ai":
        monkeypatch.setenv("INCIDENTGPT_DIAGNOSIS_MODE", "ai")
    monkeypatch.setenv("INCIDENTGPT_LLM_PROVIDER", "lovable")
    monkeypatch.setenv(shadow.providers.LOVABLE_TOKEN_ENV, "token")
    monkeypatch.setenv("DATABASE_URL", "postgresql://example/none")
    monkeypatch.setattr(shadow, "build_engine", lambda settings, connect=None: (object(), 25))
    monkeypatch.setattr(shadow, "process_once", lambda *args, **kwargs: 0)
    monkeypatch.setattr(shadow.psycopg, "connect", lambda url: contextlib.nullcontext(object()))


def test_a_worker_in_shadow_mode_says_its_answers_are_not_the_diagnosis(monkeypatch, capsys):
    """The 2 Nov training run used a launcher that dropped `-Mode ai`: the worker ran in shadow mode, its
    grounded answer was never the diagnosis, and Core fell back to the rules after its timeout. Nothing said so."""
    _start_main(monkeypatch, "shadow")
    assert shadow.main(["--once"]) == 0
    out = capsys.readouterr().out
    assert "SHADOW MODE" in out
    assert "NOT the diagnosis" in out


def test_a_worker_in_ai_mode_does_not_warn(monkeypatch, capsys):
    _start_main(monkeypatch, "ai")
    assert shadow.main(["--once"]) == 0
    out = capsys.readouterr().out
    assert "AI diagnosis ON" in out
    assert "SHADOW MODE" not in out


def test_main_needs_a_database_and_a_reachable_model_before_it_starts(monkeypatch, capsys):
    monkeypatch.setenv("INCIDENTGPT_REASONING", "shadow")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert shadow.main([]) == 2
    monkeypatch.setenv("DATABASE_URL", "postgresql://example/none")
    monkeypatch.setattr(shadow, "check_ollama", lambda settings, client=None: "Ollama did not answer")
    assert shadow.main(["--once"]) == 3
    assert "Ollama did not answer" in capsys.readouterr().err
    monkeypatch.setenv("INCIDENTGPT_LLM_PROVIDER", "nope")
    assert shadow.main([]) == 2


# --- the Ollama preflight --------------------------------------------------


def _ollama(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_the_preflight_passes_when_the_model_is_there_and_says_what_to_do_when_it_is_not():
    settings = shadow.Settings(mode="shadow")
    present = _ollama(
        lambda request: httpx.Response(200, json={"models": [{"name": "qwen2.5:7b-instruct"}]})
    )
    assert shadow.check_ollama(settings, present) is None
    missing = _ollama(lambda request: httpx.Response(200, json={"models": [{"name": "llama3:8b"}]}))
    assert "ollama pull qwen2.5:7b-instruct" in (shadow.check_ollama(settings, missing) or "")


def test_the_preflight_says_so_when_ollama_is_not_running():
    def refuse(request):
        raise httpx.ConnectError("refused")

    problem = shadow.check_ollama(shadow.Settings(mode="shadow"), _ollama(refuse)) or ""
    assert "did not answer" in problem and "11434" in problem


# --- the knowledge index ---------------------------------------------------


def test_the_real_runbook_corpus_loads_into_an_index():
    index, chunks = shadow.build_index(shadow.Settings(mode="shadow", knowledge_dir=CORPUS))
    assert index is not None and chunks >= 5  # at least one chunk per failure category


def test_a_missing_corpus_means_no_retrieval_not_a_crash(tmp_path):
    settings = shadow.Settings(mode="shadow", knowledge_dir=tmp_path / "nope")
    assert shadow.build_index(settings) == (None, 0)


# --- one incident ----------------------------------------------------------


def test_reasoning_about_an_incident_returns_a_labelled_payload_with_provenance():
    payload = shadow.reason_about(_engine(_submit()), INCIDENT, now=NOW)
    assert payload["mode"] == "shadow" and payload["configuration"] == "full"
    assert payload["generated_at"] == NOW.isoformat()
    assert payload["based_on"] == {
        "enrichment_ticks": 4,
        "correlation_version": "1.2",
        "correlation_decision": "candidate",
        "correlation_top_category": "memory_exhaustion",
    }
    result = payload["result"]
    assert result["selected_hypothesis"] == "memory_exhaustion"
    assert result["provider"] == {"name": "fake", "model": "fake-model"}
    assert result["grounding"]["grounded"] is True
    # Retrieval ran against the real runbooks and is recorded, so the result is attributable.
    assert result["retrieval"]["enabled"] is True
    assert result["retrieval"]["chunk_ids"]
    assert result["retrieval"]["knowledge_versions"]


def test_an_ungrounded_answer_is_recorded_as_ungrounded_not_hidden():
    bad = _submit(supporting_evidence=["k8s_resource_event:999"])
    payload = shadow.reason_about(_engine(bad, bad), INCIDENT)
    assert payload["result"]["grounding"]["grounded"] is False
    assert payload["result"]["grounding"]["hallucinated_refs"] == ["k8s_resource_event:999"]


# --- the worker ------------------------------------------------------------


def _run(monkeypatch, engine, *, dry_run=False, incidents=(INCIDENT,)):
    conn = RecordingConnection()
    monkeypatch.setattr(repository, "list_eligible", lambda conn, **kwargs: list(incidents))
    out: list[str] = []
    attempted = shadow.process_once(
        engine, conn, shadow.Settings(mode="shadow"), dry_run=dry_run, emit=out.append
    )
    return conn, attempted, out


def test_a_result_is_recorded_as_one_event_and_nothing_else_is_written(monkeypatch):
    conn, attempted, _ = _run(monkeypatch, _engine(_submit()))
    assert attempted == 1
    ((event_type, payload),) = conn.events()
    assert event_type == "reasoning_shadow"
    assert payload["result"]["selected_hypothesis"] == "memory_exhaustion"
    assert conn.commits == 2  # the read transaction, then the event
    # The whole point: the incident row -- so the diagnosis, the status and the plan -- is untouched.
    assert conn.incident_writes() == []
    assert all(sql.startswith("INSERT INTO incident_events") for sql, _ in conn.statements)


def test_the_event_is_written_by_the_system_under_a_named_actor(monkeypatch):
    conn, _, _ = _run(monkeypatch, _engine(_submit()))
    ((_sql, params),) = conn.statements
    assert params[2:4] == ("system", "reasoning-shadow")


def test_a_failing_model_records_a_failure_and_the_worker_carries_on(monkeypatch):
    engine = ReasoningEngine(_Down(httpx.ConnectError("ollama is down")))
    second = {**INCIDENT, "incident_id": uuid.UUID(int=2)}
    conn, attempted, _ = _run(monkeypatch, engine, incidents=(INCIDENT, second))
    assert attempted == 2
    assert [event_type for event_type, _ in conn.events()] == ["reasoning_shadow_failed"] * 2
    failure = conn.events()[0][1]
    assert "ConnectError" in failure["error"] and failure["provider"] == "fake"
    assert conn.rollbacks == 2 and conn.commits == 3  # the read transaction, then one per failure
    assert conn.incident_writes() == []


class _Counting(FakeProvider):
    """A provider that refuses every request, and counts how many it was asked."""

    def __init__(self, error: Exception) -> None:
        super().__init__([])
        self._error = error
        self.attempts = 0

    def complete(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]):
        self.attempts += 1
        raise self._error


def _refused(status: int = 402) -> ProviderRefused:
    request = httpx.Request("POST", "https://example.test/api/reason")
    response = httpx.Response(status, request=request, json={"error": "out of credits"})
    return ProviderRefused(f"{status} from the reasoning proxy: out of credits", request=request, response=response)


def test_a_refusal_stops_the_worker_and_marks_no_incident_failed(monkeypatch):
    """No credits, a wrong token or a rate limit will refuse the next incident too. Recording a failure
    for each would use up every incident's two attempts in a minute, and a later run could never retry."""
    provider = _Counting(_refused())
    second = {**INCIDENT, "incident_id": uuid.UUID(int=2)}
    conn = RecordingConnection()
    monkeypatch.setattr(repository, "list_eligible", lambda conn, **kwargs: [INCIDENT, second])
    with pytest.raises(ProviderRefused):
        shadow.process_once(ReasoningEngine(provider), conn, shadow.Settings(mode="shadow"), emit=lambda _: None)
    assert provider.attempts == 1  # the second incident was never tried
    assert conn.events() == []  # and nothing, not even a failure, was recorded
    assert conn.incident_writes() == []
    assert conn.rollbacks >= 1


def test_a_dry_run_stops_on_a_refusal_too(monkeypatch):
    provider = _Counting(_refused(429))
    conn = RecordingConnection()
    monkeypatch.setattr(repository, "list_eligible", lambda conn, **kwargs: [INCIDENT, INCIDENT])
    with pytest.raises(ProviderRefused):
        shadow.process_once(
            ReasoningEngine(provider), conn, shadow.Settings(mode="shadow"), dry_run=True, emit=lambda _: None
        )
    assert provider.attempts == 1


def test_once_says_why_it_stopped_and_exits_with_4(monkeypatch, capsys):
    monkeypatch.setenv("INCIDENTGPT_REASONING", "shadow")
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused")
    monkeypatch.setenv("INCIDENTGPT_LLM_PROVIDER", "lovable")
    monkeypatch.setenv("INCIDENTGPT_REASONING_PROXY_TOKEN", "t")
    monkeypatch.setattr(shadow.psycopg, "connect", lambda url: RecordingConnection())
    monkeypatch.setattr(
        shadow, "build_engine", lambda settings, connect=None: (ReasoningEngine(_Counting(_refused())), 25)
    )
    monkeypatch.setattr(repository, "list_eligible", lambda conn, **kwargs: [INCIDENT])
    assert shadow.main(["--once"]) == 4
    err = capsys.readouterr().err
    assert "out of credits" in err and "no incident was marked failed" in err


def test_the_read_transaction_ends_before_the_model_runs(monkeypatch):
    # Postgres's now() is the start of the transaction. Held open across a model call that takes minutes,
    # it would stamp the event with the time of the poll, not of the result (seen on 2026-10-22: a result
    # recorded 27 minutes early).
    conn = RecordingConnection()
    commits_during_the_model_call = []

    class Watching(FakeProvider):
        def complete(self, system, messages, tools):
            commits_during_the_model_call.append(conn.commits)
            return super().complete(system, messages, tools)

    index, _ = shadow.build_index(shadow.Settings(mode="shadow", knowledge_dir=CORPUS))
    engine = ReasoningEngine(Watching([_submit()]), knowledge_index=index)
    monkeypatch.setattr(repository, "list_eligible", lambda conn, **kwargs: [INCIDENT])
    shadow.process_once(engine, conn, shadow.Settings(mode="shadow"), emit=lambda line: None)
    assert commits_during_the_model_call == [1]  # the read transaction was already over
    assert conn.commits == 2  # and the event got a transaction of its own


def test_a_dry_run_prints_the_result_and_writes_nothing(monkeypatch):
    conn, attempted, out = _run(monkeypatch, _engine(_submit()), dry_run=True)
    assert attempted == 1 and conn.statements == []  # nothing is written
    assert conn.commits == 1  # only the read transaction is ended
    printed = json.loads(out[0])
    assert printed["incident_id"] == str(INCIDENT_ID)
    assert printed["result"]["selected_hypothesis"] == "memory_exhaustion"


def test_a_dry_run_reports_a_failure_instead_of_writing_it(monkeypatch):
    engine = ReasoningEngine(_Down(RuntimeError("boom")))
    conn, _, out = _run(monkeypatch, engine, dry_run=True)
    assert conn.statements == [] and "RuntimeError: boom" in out[0]


# --- the queries -----------------------------------------------------------


def test_eligibility_wants_a_converged_unreasoned_recent_incident_and_never_writes():
    conn = RecordingConnection([INCIDENT])
    assert repository.list_eligible(conn, lookback_minutes=90, limit=2) == [INCIDENT]
    ((sql, params),) = conn.statements
    assert sql.startswith("SELECT")
    assert "enrichment_ticks >=" in sql and "correlation_result IS NOT NULL" in sql
    assert "NOT EXISTS" in sql and "ORDER BY i.detected_at DESC" in sql
    # The window and the limits are bound parameters, not interpolated into the SQL.
    assert params == {
        "ticks": 4,
        "minutes": 90,
        "done": "reasoning_shadow",
        "failed": "reasoning_shadow_failed",
        "max_failures": 2,
        "limit": 2,
    }


def test_the_newest_shadow_result_is_the_one_read():
    row = {"event_id": 9, "occurred_at": NOW, "payload": {"mode": "shadow"}}
    conn = RecordingConnection([row])
    assert repository.latest_shadow(conn, INCIDENT_ID) == row
    ((sql, params),) = conn.statements
    assert "ORDER BY event_id DESC LIMIT 1" in sql
    assert params == (str(INCIDENT_ID), "reasoning_shadow")
    assert repository.latest_shadow(RecordingConnection([]), INCIDENT_ID) is None
