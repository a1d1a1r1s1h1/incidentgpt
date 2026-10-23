"""`evaluation replay --provider lovable` builds a reasoning engine over the Lovable gateway
adapter (ADR-009) and pins the model it was asked for. The replay itself is stubbed: no model is
called, no key is needed, and no trial is touched."""
from __future__ import annotations

from evaluation import cli


def _run(monkeypatch, tmp_path, *extra):
    seen = {}

    def fake_replay_all(trials_dir, snapshots_dir, configuration, *, reasoning_engine=None, output_dir=None):
        seen["engine"] = reasoning_engine
        seen["output_dir"] = output_dir
        return []

    monkeypatch.setattr(cli.replay_runner, "replay_all", fake_replay_all)
    code = cli.main(
        ["--trials-dir", str(tmp_path), "replay", "llm_only", "--replay-dir", str(tmp_path / "out"), *extra]
    )
    return code, seen


def test_the_lovable_provider_is_accepted_with_the_default_flash_model(monkeypatch, tmp_path):
    code, seen = _run(monkeypatch, tmp_path, "--provider", "lovable")
    assert code == 0
    provider = seen["engine"].provider
    assert (provider.name, provider.model) == ("lovable-gateway", "google/gemini-3.8-flash")


def test_another_flash_model_can_be_pinned(monkeypatch, tmp_path):
    _, seen = _run(
        monkeypatch, tmp_path, "--provider", "lovable", "--lovable-model", "google/gemini-3.1-flash-lite"
    )
    assert seen["engine"].provider.model == "google/gemini-3.1-flash-lite"


def test_a_missing_token_does_not_stop_the_engine_being_built(monkeypatch, tmp_path):
    """The token is read when the first call is made, so building the engine needs no secret and a
    `--help` or a dry configuration never touches one."""
    monkeypatch.delenv("INCIDENTGPT_REASONING_PROXY_TOKEN", raising=False)
    code, seen = _run(monkeypatch, tmp_path, "--provider", "lovable")
    assert code == 0 and seen["engine"] is not None
