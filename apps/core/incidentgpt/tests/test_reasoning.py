from incidentgpt.reasoning import guardrails, prompt
from incidentgpt.reasoning.engine import ReasoningEngine
from incidentgpt.reasoning.provider import FakeProvider, ProviderResponse, ToolCall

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
    "abstain_threshold": 0.35,
    "hypotheses": [
        {
            "category": "memory_exhaustion",
            "hypothesis_score": 0.77,
            "signals": [{"name": "oom_killed"}],
        },
        {"category": "cpu_throttling", "hypothesis_score": 0.0, "signals": []},
    ],
}


def _submit(**overrides):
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


# --- prompt ---------------------------------------------------------


def test_prompt_includes_evidence_hypotheses_and_citable_refs():
    message = prompt.build_user_message(SCOPE, SUMMARY, CORRELATION)
    assert "oom_killed_count: 5" in message
    assert "memory_exhaustion: hypothesis_score=0.77" in message
    assert "k8s_resource_event:1" in message
    assert "checkout" in message  # upstream caller from the dependency graph


def test_prompt_states_the_score_is_not_a_verdict_and_abstaining_is_valid():
    """Anti-anchoring wording is load-bearing: the model is handed a
    ranked list and must be free to disagree with it."""
    assert "not a calibrated probability" in prompt.SYSTEM_PROMPT
    assert "Abstaining on thin evidence is correct behaviour" in prompt.SYSTEM_PROMPT
    assert "Do not propose remediation" in prompt.SYSTEM_PROMPT


def test_collect_evidence_refs_dedupes():
    summary = {
        "a": {"value": 1, "evidence_refs": ["x", "y"]},
        "b": {"value": 2, "evidence_refs": ["y", "z"]},
    }
    assert prompt.collect_evidence_refs(summary) == ["x", "y", "z"]


# --- guardrails -----------------------------------------------------


def test_fabricated_citation_is_detected():
    diagnosis = {"supporting_evidence": ["k8s_resource_event:1", "prometheus:invented"]}
    assert guardrails.find_hallucinated_citations(diagnosis, ["k8s_resource_event:1"]) == [
        "prometheus:invented"
    ]


def test_diagnosis_without_citations_is_unsupported_but_abstention_is_not():
    assert guardrails.requires_supporting_evidence(
        {"decision": "confirm_candidate", "supporting_evidence": []}
    )
    # Declining because there is nothing to cite is the honest case.
    assert not guardrails.requires_supporting_evidence(
        {"decision": "abstain", "supporting_evidence": []}
    )


def test_validate_reports_problems_without_raising():
    verdict = guardrails.validate(
        {"decision": "confirm_candidate", "supporting_evidence": ["nope"]}, ["real:1"]
    )
    assert verdict["grounded"] is False
    assert verdict["hallucinated_refs"] == ["nope"]


def test_a_diagnosis_missing_a_required_field_is_flagged():
    """Anthropic's strict tool use guarantees every required field is
    present; a self-hosted model's tool call carries no such
    guarantee -- one omitted needs_more_data and alternative_hypothesis
    entirely rather than sending null. A caller reading either with
    .get() would silently treat the omission as None/False rather than
    as the incomplete answer it is."""
    diagnosis = _submit().tool_calls[0].arguments.copy()
    del diagnosis["needs_more_data"]
    del diagnosis["alternative_hypothesis"]
    verdict = guardrails.validate(diagnosis, ["k8s_resource_event:1"])
    assert verdict["grounded"] is False
    assert set(verdict["missing_fields"]) == {"needs_more_data", "alternative_hypothesis"}


def test_a_complete_diagnosis_reports_no_missing_fields():
    diagnosis = _submit().tool_calls[0].arguments
    verdict = guardrails.validate(diagnosis, ["k8s_resource_event:1"])
    assert verdict["missing_fields"] == []


# --- engine ---------------------------------------------------------


def test_grounded_diagnosis_is_returned_with_provenance():
    engine = ReasoningEngine(FakeProvider([_submit()]))
    result = engine.reason(SCOPE, SUMMARY, CORRELATION)

    assert result["decision"] == "confirm_candidate"
    assert result["selected_hypothesis"] == "memory_exhaustion"
    assert result["grounding"]["grounded"] is True
    assert result["provider"]["name"] == "fake"
    assert result["prompt_version"] == "1.0"


def test_model_may_disagree_with_the_correlation_engine():
    """select_alternate must survive the pipeline intact -- the LLM
    overriding the ranking is a designed outcome, not an error."""
    engine = ReasoningEngine(
        FakeProvider(
            [
                _submit(
                    decision="select_alternate",
                    selected_hypothesis="cpu_throttling",
                    supporting_evidence=["prometheus:memory_ratio"],
                )
            ]
        )
    )
    result = engine.reason(SCOPE, SUMMARY, CORRELATION)
    assert result["decision"] == "select_alternate"
    assert result["selected_hypothesis"] == "cpu_throttling"
    assert result["grounding"]["grounded"] is True


def test_fabricated_citation_is_sent_back_once_and_can_be_corrected():
    provider = FakeProvider(
        [
            _submit(supporting_evidence=["prometheus:does_not_exist"]),
            _submit(supporting_evidence=["k8s_resource_event:1"]),
        ]
    )
    result = ReasoningEngine(provider).reason(SCOPE, SUMMARY, CORRELATION)

    assert result["grounding"]["grounded"] is True
    assert len(provider.calls) == 2
    # The retry must carry the reason, or it is just a re-roll.
    correction = provider.calls[1]["messages"][-1]["content"][0]["content"]
    assert "do not exist" in correction
    assert "k8s_resource_event:1" in correction


def test_repeated_fabrication_is_recorded_as_ungrounded_not_hidden():
    provider = FakeProvider(
        [
            _submit(supporting_evidence=["fake:1"]),
            _submit(supporting_evidence=["fake:2"]),
        ]
    )
    result = ReasoningEngine(provider).reason(SCOPE, SUMMARY, CORRELATION)

    assert result["grounding"]["grounded"] is False
    assert result["grounding"]["hallucinated_refs"] == ["fake:2"]
    # The answer is still returned, so the failure can be measured.
    assert result["decision"] == "confirm_candidate"


def test_evidence_drill_down_is_resolved_and_counted():
    provider = FakeProvider(
        [
            ProviderResponse(
                tool_calls=[
                    ToolCall(
                        id="e1",
                        name="get_evidence",
                        arguments={"evidence_ref": "k8s_resource_event:1"},
                    )
                ]
            ),
            _submit(),
        ]
    )
    engine = ReasoningEngine(provider, evidence_resolver=lambda ref: f"raw payload for {ref}")
    result = engine.reason(SCOPE, SUMMARY, CORRELATION)

    assert result["evidence_calls"] == 1
    tool_result = provider.calls[1]["messages"][-1]["content"][0]
    assert tool_result["content"] == "raw payload for k8s_resource_event:1"


def test_evidence_request_outside_the_incident_is_refused():
    """The model cannot reach another incident's evidence -- not a
    permissions check bolted on afterwards; the ref simply is not
    resolvable."""
    provider = FakeProvider(
        [
            ProviderResponse(
                tool_calls=[
                    ToolCall(
                        id="e1",
                        name="get_evidence",
                        arguments={"evidence_ref": "k8s_resource_event:999"},
                    )
                ]
            ),
            _submit(),
        ]
    )
    engine = ReasoningEngine(provider, evidence_resolver=lambda ref: "SHOULD NOT BE REACHED")
    engine.reason(SCOPE, SUMMARY, CORRELATION)

    body = provider.calls[1]["messages"][-1]["content"][0]["content"]
    assert "not one of this incident's evidence reference ids" in body


def test_evidence_budget_is_capped():
    lookup = ProviderResponse(
        tool_calls=[
            ToolCall(
                id="e", name="get_evidence", arguments={"evidence_ref": "k8s_resource_event:1"}
            )
        ]
    )
    provider = FakeProvider([lookup, lookup, _submit()])
    engine = ReasoningEngine(
        provider, evidence_resolver=lambda ref: "payload", max_evidence_calls=1
    )
    result = engine.reason(SCOPE, SUMMARY, CORRELATION)

    assert result["evidence_calls"] == 1
    exhausted = provider.calls[2]["messages"][-1]["content"][0]["content"]
    assert "budget is exhausted" in exhausted


def test_a_turn_that_never_submits_falls_back_to_abstention():
    provider = FakeProvider(
        [ProviderResponse(text="I think it is memory."), ProviderResponse(text="Still thinking.")]
    )
    result = ReasoningEngine(provider).reason(SCOPE, SUMMARY, CORRELATION)

    assert result["decision"] == "abstain"
    assert result["grounding"]["grounded"] is False
    assert result["needs_more_data"] is True


# --- retrieval wiring (Phase 10) ------------------------------------


def test_retrieved_knowledge_reaches_the_prompt_with_provenance():
    import pathlib

    from incidentgpt.rag import corpus, retrieval
    from incidentgpt.rag.embeddings import HashingEmbedder

    runbooks = pathlib.Path(__file__).resolve().parents[4] / "knowledge" / "runbooks"
    index = retrieval.KnowledgeIndex(corpus.load_corpus(runbooks), HashingEmbedder())

    provider = FakeProvider([_submit()])
    result = ReasoningEngine(provider, knowledge_index=index).reason(
        SCOPE, SUMMARY, CORRELATION
    )

    sent = provider.calls[0]["messages"][0]["content"]
    assert "Retrieved operational knowledge" in sent
    assert "runbook:memory_exhaustion:" in sent
    # Provenance has to travel with the answer, or a diagnosis cannot be
    # attributed to the corpus revision that informed it.
    assert result["retrieval"]["enabled"] is True
    assert result["retrieval"]["knowledge_versions"] == ["2026.09.1"]
    assert result["retrieval"]["chunk_ids"]


def test_runbooks_are_framed_as_reference_not_as_evidence():
    """A retrieved runbook must never be citable as an observation, or
    the grounding guarantee leaks."""
    assert "not as ground truth" in prompt.SYSTEM_PROMPT
    assert "never let it override what the evidence shows" in prompt.SYSTEM_PROMPT


def test_reasoning_still_works_without_a_knowledge_index():
    result = ReasoningEngine(FakeProvider([_submit()])).reason(SCOPE, SUMMARY, CORRELATION)
    assert result["decision"] == "confirm_candidate"
    assert result["retrieval"] == {"enabled": False}
