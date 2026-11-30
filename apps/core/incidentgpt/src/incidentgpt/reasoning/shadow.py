"""Shadow reasoning worker (ADR-007): retrieval + the LLM, beside the pipeline, never inside it.

    INCIDENTGPT_REASONING=shadow DATABASE_URL=... python -m incidentgpt.reasoning.shadow

Off unless INCIDENTGPT_REASONING=shadow (anything else, a typo included, is off). For each
incident whose enrichment has converged and which has no result yet, it runs the `full`
configuration -- evidence summary + ranked hypotheses + retrieved runbook chunks, to the LLM --
once, and appends one `reasoning_shadow` event. It never writes `diagnosis`, `correlation_result`,
`status`, the remediation plan or the outcome: the pipeline's own diagnosis is untouched and Core
stays `rules_only`. A failure appends `reasoning_shadow_failed`; after two, that incident is left
alone.

INCIDENTGPT_REASONING=ai (ADR-010) is the same worker making the diagnosis: it also writes
`incidents.diagnosis` (first write wins) and makes the stored plan follow it. A grounded answer is the
diagnosis, an abstention stays an abstention, and an answer that fails the grounding check, or a second
failed attempt, writes a labelled fallback to the rules. It refuses to start unless
INCIDENTGPT_DIAGNOSIS_MODE=ai is set for it too, the setting Core reads.

    --once      process what is eligible now, then exit
    --dry-run   reason and print the result as JSON, write nothing
"""
from __future__ import annotations

import argparse
import dataclasses
import datetime
import json
import logging
import os
import pathlib
import sys
import time
from collections.abc import Callable, Mapping
from typing import Any

import httpx
import psycopg

from incidentgpt import diagnosis
from incidentgpt.memory import cases as case_text
from incidentgpt.memory import recall
from incidentgpt.rag import retrieval as rag_retrieval
from incidentgpt.rag.corpus import load_corpus
from incidentgpt.rag.embeddings import HashingEmbedder
from incidentgpt.rag.pg_index import PgKnowledgeIndex
from incidentgpt.rag.retrieval import KnowledgeIndex, RankedIndex
from incidentgpt.reasoning import provider as providers
from incidentgpt.reasoning import prompt, records, repository
from incidentgpt.reasoning.engine import ReasoningEngine

logger = logging.getLogger(__name__)

MODE_ENV = "INCIDENTGPT_REASONING"
CONFIGURATION = "full"
PROVIDERS = ("ollama", "claude", "lovable")
# Where the runbooks are searched (T18, ADR-003): the files on disk, held in memory (the default), or the
# `knowledge_chunks` table, ranked by pgvector (load it first with `python -m incidentgpt.rag.ingest`).
STORE_ENV = "INCIDENTGPT_KNOWLEDGE_STORE"
KNOWLEDGE_STORES = ("memory", "postgres")
# How long the polling worker waits after the provider refuses (no credits, wrong token, rate limit).
REFUSED_BACKOFF_SECONDS = 300


@dataclasses.dataclass(frozen=True)
class Settings:
    mode: str = "off"
    provider: str = "ollama"
    model: str | None = None
    ollama_url: str = providers.DEFAULT_OLLAMA_URL
    # The Lovable app's /api/reason proxy (ADR-009); only read when provider is "lovable".
    lovable_url: str = providers.DEFAULT_LOVABLE_URL
    # Run from the repository root; the runbook corpus is knowledge/runbooks/<category>/runbook.md.
    knowledge_dir: pathlib.Path = pathlib.Path("knowledge/runbooks")
    knowledge_store: str = "memory"
    poll_seconds: int = 15
    lookback_minutes: int = 120
    batch: int = 3
    # How long one model call may take. The worker is in the background, so nothing waits on it, and
    # a laptop that shares its GPU with other programs can take several minutes (the provider's own
    # default of 300 s timed out in practice).
    llm_timeout_seconds: int = 900

    @property
    def enabled(self) -> bool:
        return self.mode in ("shadow", "ai")

    @property
    def writes_diagnosis(self) -> bool:
        """ai mode (ADR-010): the result is the incident's diagnosis, not only an event beside it."""
        return self.mode == "ai"

    @property
    def model_name(self) -> str:
        if self.model:
            return self.model
        defaults = {
            "ollama": providers.DEFAULT_OLLAMA_MODEL,
            "lovable": providers.DEFAULT_LOVABLE_MODEL,
        }
        return defaults.get(self.provider, providers.DEFAULT_MODEL)


def _positive_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError as error:
        raise ValueError(f"{name} must be a whole number, got {raw!r}") from error
    if value < 1:
        raise ValueError(f"{name} must be at least 1, got {value}")
    return value


def settings_from_env(env: Mapping[str, str] | None = None) -> Settings:
    """Settings from the environment. Off unless INCIDENTGPT_REASONING is `shadow` or `ai`."""
    env = os.environ if env is None else env
    mode = env.get(MODE_ENV, "off").strip().lower()
    if mode not in ("shadow", "ai"):
        mode = "off"
    provider = env.get("INCIDENTGPT_LLM_PROVIDER", "ollama").strip().lower()
    if provider not in PROVIDERS:
        raise ValueError(f"INCIDENTGPT_LLM_PROVIDER must be one of {PROVIDERS}, got {provider!r}")
    defaults = Settings()
    store = (env.get(STORE_ENV) or defaults.knowledge_store).strip().lower()
    if store not in KNOWLEDGE_STORES:
        # Not "off" like a mistyped mode: a typo here would quietly serve a different corpus than intended.
        raise ValueError(f"{STORE_ENV} must be one of {KNOWLEDGE_STORES}, got {store!r}")
    return Settings(
        mode=mode,
        provider=provider,
        model=(env.get("INCIDENTGPT_LLM_MODEL") or "").strip() or None,
        ollama_url=(env.get("INCIDENTGPT_OLLAMA_URL") or defaults.ollama_url).strip(),
        lovable_url=(env.get("INCIDENTGPT_LOVABLE_URL") or defaults.lovable_url).strip(),
        knowledge_dir=pathlib.Path(env.get("INCIDENTGPT_KNOWLEDGE_DIR") or defaults.knowledge_dir),
        knowledge_store=store,
        poll_seconds=_positive_int(env, "INCIDENTGPT_REASONING_POLL_SECONDS", defaults.poll_seconds),
        lookback_minutes=_positive_int(
            env, "INCIDENTGPT_REASONING_LOOKBACK_MINUTES", defaults.lookback_minutes
        ),
        batch=_positive_int(env, "INCIDENTGPT_REASONING_BATCH", defaults.batch),
        llm_timeout_seconds=_positive_int(
            env, "INCIDENTGPT_LLM_TIMEOUT_SECONDS", defaults.llm_timeout_seconds
        ),
    )


def build_provider(settings: Settings) -> providers.LLMProvider:
    if settings.provider == "ollama":
        return providers.OllamaProvider(
            model=settings.model_name,
            base_url=settings.ollama_url,
            timeout_seconds=float(settings.llm_timeout_seconds),
        )
    if settings.provider == "lovable":
        return providers.OpenAICompatibleProvider(
            model=settings.model_name,
            base_url=settings.lovable_url,
            timeout_seconds=float(settings.llm_timeout_seconds),
        )
    return providers.ClaudeProvider(model=settings.model_name)


def build_index(
    settings: Settings, connect: Callable[[], psycopg.Connection] | None = None
) -> tuple[RankedIndex | None, int]:
    """The runbook index and how many chunks it holds. No corpus means no retrieval, not a failure:
    the engine then reasons without runbooks and says so in its provenance.

    With INCIDENTGPT_KNOWLEDGE_STORE=postgres the index searches `knowledge_chunks` through `connect` (a way to
    open a connection). If that table holds nothing for this embedder, the worker warns and uses the files, so a
    forgotten ingest costs the database's ranking, not the runbooks."""
    if settings.knowledge_store == "postgres":
        if connect is None:
            raise ValueError(f"{STORE_ENV}=postgres needs a database connection to open")
        pg_index = PgKnowledgeIndex(connect, HashingEmbedder())
        stored = pg_index.count()
        if stored:
            return pg_index, stored
        logger.warning(
            "knowledge_chunks is empty: searching the runbook files instead "
            "(load the table with python -m incidentgpt.rag.ingest)"
        )
    if not settings.knowledge_dir.is_dir():
        logger.warning("knowledge directory %s not found: reasoning without retrieval", settings.knowledge_dir)
        return None, 0
    chunks = load_corpus(settings.knowledge_dir)
    if not chunks:
        logger.warning("no runbooks under %s: reasoning without retrieval", settings.knowledge_dir)
        return None, 0
    return KnowledgeIndex(chunks, HashingEmbedder()), len(chunks)


def build_engine(
    settings: Settings, connect: Callable[[], psycopg.Connection] | None = None
) -> tuple[ReasoningEngine, int]:
    index, chunk_count = build_index(settings, connect)
    return ReasoningEngine(build_provider(settings), knowledge_index=index), chunk_count


def check_ollama(settings: Settings, client: httpx.Client | None = None) -> str | None:
    """None if the Ollama server answers and has the model; otherwise what to do about it."""
    owns = client is None
    client = client or httpx.Client(timeout=5.0)
    try:
        response = client.get(f"{settings.ollama_url.rstrip('/')}/api/tags")
        response.raise_for_status()
        names = {entry.get("name") for entry in response.json().get("models", [])}
    except (httpx.HTTPError, ValueError) as error:
        return (
            f"Ollama did not answer at {settings.ollama_url} ({type(error).__name__}). "
            "Start it (the Ollama app, or `ollama serve`)."
        )
    finally:
        if owns:
            client.close()
    wanted = settings.model_name
    if wanted not in names and f"{wanted}:latest" not in names:
        return f"Ollama has no model {wanted!r}. Pull it first: ollama pull {wanted}"
    return None


def reason_about(
    engine: ReasoningEngine,
    incident: Mapping[str, Any],
    *,
    now: datetime.datetime | None = None,
    mode: str = "shadow",
    case_context: prompt.CaseContext | None = None,
) -> dict[str, Any]:
    """Run the engine on one eligible incident and return the event payload. Writes nothing.

    `case_context` is what the incident memory offered the model (ADR-011); the caller reads it, because
    it needs the database and this function does not."""
    started = time.monotonic()
    result = engine.reason(
        incident["scope"],
        incident["evidence_summary"],
        incident["correlation_result"],
        case_context=case_context,
    )
    correlation = incident["correlation_result"] or {}
    return {
        "mode": mode,
        "configuration": CONFIGURATION,
        "generated_at": (now or datetime.datetime.now(datetime.UTC)).isoformat(),
        "duration_seconds": round(time.monotonic() - started, 1),
        "based_on": {
            "enrichment_ticks": incident.get("enrichment_ticks"),
            "correlation_version": correlation.get("correlation_version"),
            "correlation_decision": correlation.get("decision"),
            "correlation_top_category": correlation.get("top_category"),
        },
        "result": result,
    }


_CASE_EMBEDDER = HashingEmbedder()


def recall_case_context(
    conn: psycopg.Connection, incident: Mapping[str, Any], *, since: datetime.datetime | None = None
) -> prompt.CaseContext:
    """What the incident memory offers the model for this incident (ADR-011): the pattern's record and a few
    similar past cases, bounded by the moment the incident was detected (the as-of rule).

    `since` starts the memory at a date: only cases that concluded at or after it are offered. Production never
    sets it; the evaluation does, so its memory is the training slice and not every case ever written.

    The rules' leading categories narrow the search, as they do the runbook retrieval. **It never raises**: if
    the past cannot be read, the context says so (`unavailable`, and the prompt says it too) and the diagnosis
    goes ahead without it, instead of failing or passing for an empty history. The reads run in their own
    transaction, which has ended when this returns, so no model call ever holds it open.
    """
    as_of = incident["detected_at"]
    stamp = as_of.isoformat()
    scope = incident.get("scope") or {}
    namespace, workload = scope.get("namespace"), scope.get("deployment")
    correlation = incident.get("correlation_result")
    categories = rag_retrieval.leading_categories(correlation)
    if not namespace or not workload or not categories:
        return prompt.CaseContext(prompt.format_case_context(None, []), (), None, stamp, 0)
    try:
        with conn.transaction():
            pattern = recall.seen_before_as_of(
                conn, namespace=namespace, workload=workload, category=categories[0], as_of=as_of, since=since
            )
            found = recall.similar_cases(
                conn,
                namespace=namespace,
                workload=workload,
                categories=categories,
                as_of=as_of,
                since=since,
                query_vector=_CASE_EMBEDDER.embed(
                    rag_retrieval.build_query(incident.get("evidence_summary"), correlation)
                ),
            )
    except Exception as error:
        reason = case_text.sanitize_text(f"{type(error).__name__}: {error}")
        logger.exception("reading the past for incident %s failed", incident.get("incident_id"))
        return prompt.CaseContext(
            prompt.format_case_context(None, [], unavailable=reason), (), reason, stamp, 0
        )
    return prompt.CaseContext(
        section=prompt.format_case_context(pattern, found),
        case_ids=tuple(item.case.case_id for item in found),
        unavailable=None,
        as_of=stamp,
        available=pattern.attempts if pattern is not None else 0,
    )


def _rules_category(incident: Mapping[str, Any]) -> str | None:
    return (incident.get("correlation_result") or {}).get("top_category")


def _diagnosis_for(
    payload: Mapping[str, Any], incident: Mapping[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The record to store for one answer, and the plan its category calls for."""
    record = records.diagnosis_record(payload, rules_category=_rules_category(incident))
    return record, records.plan_for(record, incident.get("scope"), incident.get("evidence_summary"))


def process_once(
    engine: ReasoningEngine,
    conn: psycopg.Connection,
    settings: Settings,
    *,
    dry_run: bool = False,
    emit: Callable[[str], None] = print,
) -> int:
    """Reason about every eligible incident once. Returns how many were attempted."""
    incidents = repository.list_eligible(
        conn,
        lookback_minutes=settings.lookback_minutes,
        limit=settings.batch,
        writes_diagnosis=settings.writes_diagnosis,
    )
    # The read above opened a transaction. End it before any model runs: a call can take minutes, and
    # Postgres's now() (an event's occurred_at) is the START of the transaction, so a result would be
    # stamped with the time of the poll instead of the time it was recorded, and the connection would
    # sit idle in transaction for the whole call.
    conn.commit()
    for incident in incidents:
        incident_id = incident["incident_id"]
        try:
            case_context = recall_case_context(conn, incident)
            payload = reason_about(engine, incident, mode=settings.mode, case_context=case_context)
            if dry_run:
                shown: dict[str, Any] = {"incident_id": str(incident_id), **payload}
                if settings.writes_diagnosis:
                    shown["would_write_diagnosis"] = _diagnosis_for(payload, incident)[0]
                emit(json.dumps(shown, indent=2, default=str))
                continue
            repository.record_shadow(conn, incident_id, payload)
            if settings.writes_diagnosis:
                record, plan = _diagnosis_for(payload, incident)
                repository.record_ai_diagnosis(conn, incident_id, record, plan)
            conn.commit()
        except providers.ProviderRefused:
            # A wrong token, no credits or a rate limit: the next incident will be refused the same way,
            # and a failure event for each would use up every incident's two attempts. Record nothing and
            # let the caller decide when to try again.
            conn.rollback()
            raise
        except Exception as error:  # a model server that is down must not stop the worker
            logger.exception("shadow reasoning failed for incident %s", incident_id)
            if dry_run:
                emit(f"{incident_id}: failed: {type(error).__name__}: {str(error)[:300]}")
                continue
            conn.rollback()
            repository.record_failure(
                conn,
                incident_id,
                {
                    "error": f"{type(error).__name__}: {str(error)[:300]}",
                    "provider": engine.provider.name,
                    "model": engine.provider.model,
                    "failed_at": datetime.datetime.now(datetime.UTC).isoformat(),
                },
            )
            if settings.writes_diagnosis and (incident.get("failures") or 0) + 1 >= repository.MAX_FAILURES:
                # The last attempt: the worker will not try this incident again, so settle it to the rules
                # now, labelled, rather than leave it "being reasoned about" until Core's deadline.
                record = records.fallback_record(
                    "ai_failed",
                    rules_category=_rules_category(incident),
                    now=datetime.datetime.now(datetime.UTC),
                )
                plan = records.plan_for(record, incident.get("scope"), incident.get("evidence_summary"))
                repository.record_ai_diagnosis(conn, incident_id, record, plan)
            conn.commit()
    return len(incidents)


def run_loop(
    engine: ReasoningEngine,
    connection_factory: Callable[[], psycopg.Connection],
    settings: Settings,
) -> None:
    """Poll for eligible incidents for ever. There is no path out of the loop except stopping it."""
    conn: psycopg.Connection | None = None
    while True:
        try:
            if conn is None or conn.closed:
                conn = connection_factory()
            process_once(engine, conn, settings)
            conn.commit()
        except providers.ProviderRefused as refusal:
            # Nothing was recorded; wait much longer than a poll before asking the provider again.
            logger.error("the model provider refused (%s); pausing %d s", refusal, REFUSED_BACKOFF_SECONDS)
            time.sleep(REFUSED_BACKOFF_SECONDS)
            continue
        except Exception:
            logger.exception("shadow reasoning poll failed, will reconnect")
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
                conn = None
        time.sleep(settings.poll_seconds)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m incidentgpt.reasoning.shadow", description="Shadow reasoning worker (ADR-007)."
    )
    parser.add_argument("--once", action="store_true", help="process what is eligible now, then exit")
    parser.add_argument("--dry-run", action="store_true", help="reason and print, write nothing")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    try:
        settings = settings_from_env()
    except ValueError as error:
        print(f"Configuration error: {error}", file=sys.stderr)
        return 2
    if not settings.enabled:
        print(
            f"Shadow reasoning is OFF ({MODE_ENV} is not 'shadow' or 'ai'). Nothing was done. "
            "See docs/adr/007-shadow-reasoning-as-a-separate-worker.md."
        )
        return 0
    if settings.writes_diagnosis and diagnosis.diagnosis_mode() != "ai":
        print(
            f"AI diagnosis mode needs {diagnosis.MODE_ENV}=ai in this process too, and in Core: the two "
            "settings must agree, or this worker would write diagnoses that Core ignores. Nothing was done. "
            "See docs/adr/010-ai-makes-the-diagnosis.md.",
            file=sys.stderr,
        )
        return 2

    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        print("DATABASE_URL is not set.", file=sys.stderr)
        return 2
    if settings.provider == "ollama":
        problem = check_ollama(settings)
        if problem:
            print(problem, file=sys.stderr)
            return 3
    if settings.provider == "lovable" and not os.environ.get(providers.LOVABLE_TOKEN_ENV, "").strip():
        print(
            f"{providers.LOVABLE_TOKEN_ENV} is not set: it is the shared secret of the Lovable app's "
            "/api/reason route (docs/adr/009-gemini-through-the-lovable-gateway.md).",
            file=sys.stderr,
        )
        return 3

    engine, chunk_count = build_engine(settings, lambda: psycopg.connect(database_url))
    print(
        f"{'AI diagnosis' if settings.writes_diagnosis else 'Shadow reasoning'} ON: "
        f"{settings.provider}/{settings.model_name}, "
        f"{chunk_count} runbook chunks (knowledge store: {settings.knowledge_store}), "
        f"lookback {settings.lookback_minutes} min"
        + (" (dry run: nothing is written)" if args.dry_run else "")
    )
    if not settings.writes_diagnosis:
        # Easy to start by accident (a launcher that drops `-Mode ai` did exactly that): in this mode the answers
        # are only recorded beside the pipeline, so Core never receives a diagnosis and, in `ai` mode, falls back
        # to the rules after its timeout. Say so every time, in words nobody can miss.
        print(
            "SHADOW MODE: what this worker records is NOT the diagnosis. Core will fall back to the rules. "
            f"Set {MODE_ENV}=ai (scripts\\hosted\\shadow-worker.ps1 -Mode ai) for the AI to decide."
        )
    if args.once or args.dry_run:
        try:
            with psycopg.connect(database_url) as conn:
                attempted = process_once(engine, conn, settings, dry_run=args.dry_run)
        except providers.ProviderRefused as refusal:
            print(
                f"Stopped: the model provider refused the request ({refusal}); no incident was marked "
                "failed, so fix that and run again.",
                file=sys.stderr,
            )
            return 4
        print(f"{attempted} incident(s) attempted.")
        return 0
    run_loop(engine, lambda: psycopg.connect(database_url), settings)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
