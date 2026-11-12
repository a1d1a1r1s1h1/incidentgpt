"""No committed manifest carries a credential, and the Alertmanager webhook authenticates (Task 24).

Until the security review the manifests held the console password, the session secret, the API token and the
database password as literal `value:` entries, the Postgres Secret was committed with its password, and Grafana's
admin password was `admin` in the Helm values. Everything that is a credential now comes from a Kubernetes
Secret created by `scripts/k8s/create-secrets.ps1` (values generated per cluster, never committed).

This is a guard, not a one-off check: it scans every manifest in the repo, so a credential added to any of them
later fails here.
"""
from __future__ import annotations

import pathlib
import re
from collections.abc import Iterator
from typing import Any

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[4]
SECRET_NAME = re.compile(r"(PASSWORD|SECRET|TOKEN|DATABASE_URL|API_KEY|CREDENTIAL)", re.IGNORECASE)
WORKLOADS = {"Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob"}
ALERTMANAGER_CONFIG = ROOT / "infra" / "observability" / "webhook-receiver" / "k8s" / "alertmanager-config.yaml"


def _manifest_files() -> list[pathlib.Path]:
    files: list[pathlib.Path] = []
    for pattern in ("apps/*/k8s/*.yaml", "apps/*/*/k8s/*.yaml", "infra/**/*.yaml"):
        files.extend(ROOT.glob(pattern))
    return sorted({f for f in files if ".terraform" not in f.parts})


def _documents(path: pathlib.Path) -> Iterator[dict[str, Any]]:
    try:
        for document in yaml.safe_load_all(path.read_text(encoding="utf-8")):
            if isinstance(document, dict):
                yield document
    except yaml.YAMLError:
        return  # a Helm template or a non-manifest file: nothing to scan here


def _rel(path: pathlib.Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _containers(document: dict[str, Any]) -> list[dict[str, Any]]:
    pod = ((document.get("spec") or {}).get("template") or {}).get("spec") or {}
    return list(pod.get("containers") or []) + list(pod.get("initContainers") or [])


def test_the_scan_actually_finds_manifests():
    # A guard that scans nothing passes for the wrong reason.
    assert len(_manifest_files()) >= 10
    assert any(f.name == "deployment.yaml" and "core" in f.parts for f in _manifest_files())


def test_no_workload_has_a_credential_as_a_literal_env_value():
    leaks = []
    for path in _manifest_files():
        for document in _documents(path):
            if document.get("kind") not in WORKLOADS:
                continue
            for container in _containers(document):
                for env in container.get("env") or []:
                    if SECRET_NAME.search(env.get("name", "")) and "value" in env:
                        leaks.append(f"{_rel(path)}: {container.get('name')} sets {env['name']} as a literal")
    assert leaks == [], "credentials must come from a Secret (scripts/k8s/create-secrets.ps1):\n" + "\n".join(leaks)


def test_no_manifest_commits_a_secret_object():
    committed = [
        f"{_rel(path)}: Secret {((document.get('metadata') or {}).get('name'))}"
        for path in _manifest_files()
        for document in _documents(path)
        if document.get("kind") == "Secret"
    ]
    assert committed == [], "a Secret with values must never be committed; create it per cluster:\n" + "\n".join(committed)


def test_grafana_does_not_set_an_admin_password_in_the_helm_values():
    values = yaml.safe_load((ROOT / "infra" / "observability" / "kube-prometheus-stack-values.yaml").read_text(encoding="utf-8"))
    grafana = values.get("grafana") or {}
    assert "adminPassword" not in grafana, "Grafana's admin password must come from an existing Secret"
    assert (grafana.get("admin") or {}).get("existingSecret"), "grafana.admin.existingSecret must name the Secret"


@pytest.mark.parametrize(
    "manifest",
    [
        ROOT / "apps" / "core" / "incidentgpt" / "k8s" / "deployment.yaml",
        ROOT / "apps" / "watcher" / "k8s" / "deployment.yaml",
    ],
    ids=["core", "watcher"],
)
def test_core_and_the_watcher_read_their_secrets_from_a_secret(manifest):
    secret_names = set()
    for document in _documents(manifest):
        if document.get("kind") != "Deployment":
            continue
        for container in _containers(document):
            for source in container.get("envFrom") or []:
                if (source.get("secretRef") or {}).get("name"):
                    secret_names.add(source["secretRef"]["name"])
            for env in container.get("env") or []:
                ref = ((env.get("valueFrom") or {}).get("secretKeyRef") or {}).get("name")
                if ref:
                    secret_names.add(ref)
    assert secret_names, f"{_rel(manifest)} does not read any Secret"


def test_the_alertmanager_webhook_sends_the_internal_token_from_a_secret():
    document = next(_documents(ALERTMANAGER_CONFIG))
    webhooks = [
        hook
        for receiver in document["spec"]["receivers"]
        for hook in receiver.get("webhookConfigs") or []
        if hook["url"].endswith("/internal/incidents/trigger")
    ]
    assert webhooks, "the route to Core's trigger endpoint is missing"
    for hook in webhooks:
        credentials = ((hook.get("httpConfig") or {}).get("authorization") or {}).get("credentials") or {}
        assert credentials.get("name") and credentials.get("key"), "the webhook must send Core's token from a Secret"
        assert "value" not in credentials
