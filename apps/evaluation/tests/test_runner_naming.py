from evaluation.experiments.catalog import EXPERIMENTS, stress_chaos_manifest
from evaluation.runner import chaos_resource_name


def test_chaos_resource_name_is_rfc1123_lowercase():
    """Experiment ids carry human-readable magnitudes like `100MB`, but
    Kubernetes rejects uppercase object names with a 422 -- which is
    exactly how the first live trial failed."""
    name = chaos_resource_name("memory-exhaustion-100MB", "b723894a")
    assert name == "memory-exhaustion-100mb-b723894a"
    assert name == name.lower()
    assert all(character.isalnum() or character in "-." for character in name)


def test_chaos_resource_name_strips_unusable_characters():
    assert chaos_resource_name("mem_exhaustion (big)", "abc") == "mem-exhaustion-big-abc"


def test_every_catalog_experiment_produces_a_valid_resource_name():
    for experiment_id in EXPERIMENTS:
        name = chaos_resource_name(experiment_id, "deadbeef")
        assert name == name.lower()
        assert name[0].isalnum() and name[-1].isalnum()


def test_stress_chaos_manifest_targets_the_configured_service():
    experiment = EXPERIMENTS["memory-exhaustion-100MB"]
    manifest = stress_chaos_manifest("test-name", experiment.fault)
    assert manifest["kind"] == "StressChaos"
    assert manifest["spec"]["selector"]["labelSelectors"] == {"app": "payment"}
    assert manifest["spec"]["stressors"]["memory"]["size"] == "100MB"
