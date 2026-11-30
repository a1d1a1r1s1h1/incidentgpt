"""What the running system says about the values the campaign froze.

The ledger header is compared with this before every counted chunk, so it must not guess: a value it cannot find is
left out of the answer, and the comparison then fails naming it.

Only the values that can be read from the live system are here (`LIVE_VERIFIED_KEYS`). The others in the header are
checked another way, or not by machine at all:

* `model` is checked on every trial record afterwards (`checkpoint.check_record`), since the record says which model
  answered.
* `knowledge_versions` and `retrieval_store` describe the AI worker's own configuration, which this process cannot
  read; they are written in the ledger at pre-registration and are the owner's to keep unchanged.
"""
from __future__ import annotations

import json
from typing import Any

from evaluation.campaign.preflight import Probe, ProbeError
from incidentgpt.correlation import engine
from incidentgpt.rag.embeddings import HashingEmbedder
from incidentgpt.reasoning.engine import REASONING_PROMPT_VERSION

LIVE_VERIFIED_KEYS = (
    "abstain_threshold",
    "correlation_version",
    "prompt_version",
    "embedder",
    "core_image_id",
    "watcher_image_id",
)
PODS_COMMAND = ["-n", "incidentgpt", "get", "pods", "-o", "json"]
CORE_POD_PREFIX = "incidentgpt-core-"
WATCHER_POD_PREFIX = "watcher-"


def _image_id(pods: list[dict[str, Any]], prefix: str) -> str | None:
    """The image ID the running pods of one component agree on, or None if there is none or they disagree."""
    ids = {
        status["imageID"]
        for item in pods
        if item["metadata"]["name"].startswith(prefix)
        and item.get("status", {}).get("phase") == "Running"
        and not item["metadata"].get("deletionTimestamp")
        for status in item.get("status", {}).get("containerStatuses", [])
        if status.get("imageID")
    }
    return next(iter(ids)) if len(ids) == 1 else None


def running_values(probe: Probe) -> dict[str, Any]:
    try:
        listing = json.loads(probe.kubectl(PODS_COMMAND))
    except json.JSONDecodeError as error:
        raise ProbeError(f"the pod list was not JSON ({error})") from error
    pods = listing.get("items", [])
    values: dict[str, Any] = {
        "abstain_threshold": engine.ABSTAIN_THRESHOLD,
        "correlation_version": engine.CORRELATION_VERSION,
        "prompt_version": REASONING_PROMPT_VERSION,
        "embedder": HashingEmbedder.name,
    }
    for key, prefix in (("core_image_id", CORE_POD_PREFIX), ("watcher_image_id", WATCHER_POD_PREFIX)):
        image_id = _image_id(pods, prefix)
        if image_id is not None:
            values[key] = image_id
    return values
