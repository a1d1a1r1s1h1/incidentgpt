import pathlib

from incidentgpt.rag import corpus, retrieval
from incidentgpt.rag.embeddings import HashingEmbedder, cosine_similarity

RUNBOOKS = pathlib.Path(__file__).resolve().parents[4] / "knowledge" / "runbooks"


def _index():
    chunks = corpus.load_corpus(RUNBOOKS)
    return retrieval.KnowledgeIndex(chunks, HashingEmbedder()), chunks


# --- corpus ---------------------------------------------------------


def test_corpus_loads_every_category_with_provenance():
    chunks = corpus.load_corpus(RUNBOOKS)
    categories = {chunk.failure_category for chunk in chunks}
    assert categories == {
        "memory_exhaustion",
        "cpu_throttling",
        "failed_deployment",
        "network_latency",
        "dependency_outage",
    }
    assert all(chunk.knowledge_version for chunk in chunks)
    assert all(chunk.source_type == "runbook" for chunk in chunks)


def test_sections_are_split_on_headings_not_fixed_size():
    """A section answers one question; fixed-size chunking would cut
    'known remediations' in half."""
    chunks = corpus.load_runbook(RUNBOOKS / "memory_exhaustion" / "runbook.md")
    headings = {chunk.heading for chunk in chunks}
    assert "Symptoms" in headings
    assert "Known remediations" in headings
    assert all(chunk.text.strip() for chunk in chunks)


def test_frontmatter_is_parsed_and_stripped_from_body():
    fields, body = corpus.parse_frontmatter(
        '---\nfailure_category: memory_exhaustion\nknowledge_version: "2026.09.1"\n---\n# Title\n'
    )
    assert fields["failure_category"] == "memory_exhaustion"
    assert fields["knowledge_version"] == "2026.09.1"
    assert body.startswith("# Title")


# --- embeddings -----------------------------------------------------


def test_embedding_is_deterministic_and_normalized():
    embedder = HashingEmbedder()
    first = embedder.embed("OOMKilled memory limit")
    assert first == embedder.embed("OOMKilled memory limit")
    assert abs(sum(value * value for value in first) - 1.0) < 1e-9


def test_related_text_scores_above_unrelated_text():
    embedder = HashingEmbedder()
    query = embedder.embed("container OOMKilled memory working set at limit")
    related = embedder.embed("Containers terminated with OOMKilled. Memory working set at limit.")
    unrelated = embedder.embed("Pods stuck in ImagePullBackOff after a registry change.")
    assert cosine_similarity(query, related) > cosine_similarity(query, unrelated)


# --- retrieval ------------------------------------------------------


def test_hypothesis_guided_results_come_from_the_named_categories():
    index, _ = _index()
    results = index.retrieve("OOMKilled memory", categories=["memory_exhaustion"])
    guided = [r for r in results if r.path == "hypothesis_guided"]
    assert guided
    assert all(r.chunk.failure_category == "memory_exhaustion" for r in guided)


def test_global_fallback_reaches_outside_the_filtered_categories():
    """The whole point of the second path: if correlation is wrong, a
    filtered-only search guarantees the right runbook is never seen."""
    index, _ = _index()
    results = index.retrieve("OOMKilled memory", categories=["memory_exhaustion"])
    fallback = [r for r in results if r.path == "global_fallback"]
    assert fallback
    assert any(r.chunk.failure_category != "memory_exhaustion" for r in fallback)


def test_wrong_hypothesis_still_surfaces_the_correct_runbook():
    """Correlation says cpu_throttling; the evidence is plainly an OOM.
    Retrieval must not let the wrong filter bury the right knowledge."""
    index, _ = _index()
    results = index.retrieve(
        "oom_killed_count 5 OOMKilled container terminated memory working set at limit",
        categories=["cpu_throttling"],
    )
    categories = {r.chunk.failure_category for r in results}
    assert "memory_exhaustion" in categories


def test_retrieval_without_categories_still_returns_something():
    index, _ = _index()
    assert index.retrieve("latency rose with no cpu or memory pressure")


def test_no_duplicate_chunks_across_the_two_paths():
    index, _ = _index()
    results = index.retrieve("OOMKilled restart", categories=["memory_exhaustion"])
    ids = [r.chunk.chunk_id for r in results]
    assert len(ids) == len(set(ids))


def test_query_is_built_from_evidence_not_from_the_leading_hypothesis():
    """Querying with the top hypothesis's name would bias retrieval
    toward whatever correlation already concluded."""
    query = retrieval.build_query(
        {
            "oom_killed_count": {"value": 5},
            "memory_peak_ratio": {"value": 0.98},
            "recent_deploy_diff": {"value": False},
        },
        {"hypotheses": [{"category": "memory_exhaustion", "signals": [{"name": "oom_killed"}]}]},
    )
    assert "oom_killed_count 5" in query
    assert "memory_peak_ratio 0.98" in query
    # Falsey features carry no signal and would only add noise.
    assert "recent_deploy_diff" not in query


def test_leading_categories_ignores_zero_scoring_hypotheses():
    correlation = {
        "hypotheses": [
            {"category": "memory_exhaustion", "hypothesis_score": 0.77},
            {"category": "cpu_throttling", "hypothesis_score": 0.0},
        ]
    }
    assert retrieval.leading_categories(correlation) == ["memory_exhaustion"]


def test_formatted_output_carries_provenance_for_every_chunk():
    index, _ = _index()
    text = retrieval.format_for_prompt(
        index.retrieve("OOMKilled", categories=["memory_exhaustion"])
    )
    assert "runbook:memory_exhaustion:" in text
    assert "version 2026.09.1" in text
    assert "hypothesis_guided" in text
