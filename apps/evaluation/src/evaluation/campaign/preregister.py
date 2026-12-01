"""Pre-registration: fixing the held-out ledger's header before the first counted trial.

Everything the campaign is judged against is written down once, before any counted trial: the frozen values read from
the running system, the code it ran on, and the order of the 72 trials (a seeded shuffle, the seed chosen by a rule
fixed in advance, `plan.choose_seed`). This module builds that header and writes it into the ledger.

It refuses what would make the record worthless: a header that is already filled (a pre-registration is never
overwritten), a working tree with uncommitted changes (the design commit would not be the code that ran), a running
system that is not the frozen one, and any value it could not read. It writes nothing unless asked (`write=True`), and
it never commits, tags or pushes: those steps are returned as text for the owner, because the tag is the act of
pre-registering.
"""
from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import re
from collections.abc import Mapping
from typing import Any

from evaluation.campaign import plan
from evaluation.campaign.preflight import Probe, ProbeError
from evaluation.campaign.running import LIVE_VERIFIED_KEYS, running_values

# The rule that picks the shuffle seed, fixed in advance: the first seed from SEED_START whose order never runs one
# failure class more than MAX_CLASS_RUN times in a row.
SEED_START = 20261130
MAX_CLASS_RUN = 4
# What the plan froze. A system that reports anything else is not the one the campaign was designed for.
FROZEN = {
    "abstain_threshold": 0.35,
    "correlation_version": "1.2",
    "prompt_version": "1.1",
    "embedder": "hashing-v1",
}
# Values that describe the AI worker's own settings, which cannot be read from outside it: the plan's, written down.
DEFAULT_MODEL = "google/gemini-3.8-flash"
DEFAULT_RETRIEVAL_STORE = "postgres"
DEFAULT_KNOWLEDGE_VERSIONS = (
    "2026.09.1 (cpu_throttling, failed_deployment, memory_exhaustion, network_latency); "
    "2026.09.2 (dependency_outage)"
)
DEFAULT_MEMORY_EPOCH_START = "2026-11-02"


class PreregistrationError(RuntimeError):
    """The ledger cannot be pre-registered as it stands, and says why. Nothing was written."""


@dataclasses.dataclass(frozen=True)
class Preregistration:
    header: dict[str, Any]
    written: bool
    next_steps: tuple[str, ...]


def build_header(
    *,
    design_commit: str,
    running: Mapping[str, Any],
    model: str,
    retrieval_store: str,
    knowledge_versions: str,
    memory_epoch_start: str,
    seed_start: int = SEED_START,
    max_run: int = MAX_CLASS_RUN,
) -> dict[str, Any]:
    missing = [key for key in LIVE_VERIFIED_KEYS if key not in running]
    if missing:
        raise PreregistrationError("the running system did not report: " + ", ".join(missing))
    wrong = [
        f"{key}: expected {expected!r}, the system reports {running[key]!r}"
        for key, expected in FROZEN.items()
        if running[key] != expected
    ]
    if wrong:
        raise PreregistrationError("the running system is not the frozen one: " + "; ".join(wrong))
    seed = plan.choose_seed(seed_start, max_run)
    sequence = plan.build_sequence(seed)
    return {
        "design_commit": design_commit,
        "abstain_threshold": running["abstain_threshold"],
        "correlation_version": running["correlation_version"],
        "prompt_version": running["prompt_version"],
        "knowledge_versions": knowledge_versions,
        "embedder": running["embedder"],
        "retrieval_store": retrieval_store,
        "model": model,
        "core_image_id": running["core_image_id"],
        "watcher_image_id": running["watcher_image_id"],
        "memory_epoch_start": memory_epoch_start,
        "sequence_seed": seed,
        "sequence": [slot.cell for slot in sequence],
        "sequence_digest": plan.sequence_digest(sequence),
    }


def _json_block(header: Mapping[str, Any]) -> str:
    """The same layout the blank block had: one key per line, and the 72-cell order on a single line."""
    lines = [f"  {json.dumps(key)}: {json.dumps(value)}" for key, value in header.items()]
    return "{\n" + ",\n".join(lines) + "\n}"


def _table_rows(
    header: Mapping[str, Any], backup_dir: str | os.PathLike[str], seed_start: int, max_run: int
) -> dict[str, str]:
    return {
        "Design tag and commit": f"`heldout-design` (the commit that adds this header), on code `{header['design_commit'][:12]}`",
        "Core image ID": f"`{header['core_image_id']}`",
        "Watcher image ID": f"`{header['watcher_image_id']}`",
        "Memory epoch start": str(header["memory_epoch_start"]),
        "Shuffle seed": (
            f"{header['sequence_seed']} (the first seed from {seed_start} whose order never runs one class more than "
            f"{max_run} times in a row)"
        ),
        "Sequence (72 slots)": f"{' '.join(header['sequence'])} (sha256 `{header['sequence_digest'][:16]}...`)",
        "Snapshot backup folder": f"`{backup_dir}`",
    }


def render(
    text: str,
    header: Mapping[str, Any],
    *,
    backup_dir: str | os.PathLike[str],
    seed_start: int = SEED_START,
    max_run: int = MAX_CLASS_RUN,
) -> str:
    """The ledger text with the header section filled in: the machine-readable block replaced, and the blank rows of
    the human table filled. Rows already written at plan time, and everything outside the header section, are left as
    they are."""
    section_match = re.search(r"(^##\s+Header[^\n]*\n)(.*?)(?=^##\s|\Z)", text, re.S | re.M)
    if section_match is None:
        raise PreregistrationError("the ledger has no '## Header' section, so there is no header to fill in")
    section = section_match.group(2)
    block = re.search(r"```json\s*\{.*?\}\s*```", section, re.S)
    if block is None:
        raise PreregistrationError("the ledger's header section has no machine-readable ```json block")
    section = section[: block.start()] + "```json\n" + _json_block(header) + "\n```" + section[block.end() :]
    for label, value in _table_rows(header, backup_dir, seed_start, max_run).items():
        section = re.sub(
            # [ \t], not \s: \s also matches a newline, so a trailing \s* ate the blank line that ends the table.
            rf"^\|[ \t]*{re.escape(label)}[ \t]*\|[ \t]*\|[ \t]*$",
            lambda _match, label=label, value=value: f"| {label} | {value} |",
            section,
            flags=re.M,
        )
    return text[: section_match.start(2)] + section + text[section_match.end(2) :]


def preregister(
    probe: Probe,
    ledger: pathlib.Path,
    *,
    backup_dir: str | os.PathLike[str],
    write: bool,
    model: str = DEFAULT_MODEL,
    retrieval_store: str = DEFAULT_RETRIEVAL_STORE,
    knowledge_versions: str = DEFAULT_KNOWLEDGE_VERSIONS,
    memory_epoch_start: str = DEFAULT_MEMORY_EPOCH_START,
    seed_start: int = SEED_START,
    max_run: int = MAX_CLASS_RUN,
) -> Preregistration:
    raw = ledger.read_bytes().decode("utf-8")
    newline = "\r\n" if "\r\n" in raw else "\n"
    text = raw.replace("\r\n", "\n")
    try:
        current = plan.read_header(text)
    except plan.HeaderError as error:
        raise PreregistrationError(str(error)) from error
    if plan.header_is_filled(current):
        raise PreregistrationError("the ledger header is already filled in: a pre-registration is never overwritten")
    try:
        if probe.git(["status", "--porcelain"]).strip():
            raise PreregistrationError(
                "the working tree has uncommitted changes, so the design commit would not be the code that ran: "
                "commit or discard them first"
            )
        design_commit = probe.git(["rev-parse", "HEAD"]).strip()
        running = running_values(probe)
    except ProbeError as error:
        raise PreregistrationError(f"could not read the system: {error}") from error
    header = build_header(
        design_commit=design_commit,
        running=running,
        model=model,
        retrieval_store=retrieval_store,
        knowledge_versions=knowledge_versions,
        memory_epoch_start=memory_epoch_start,
        seed_start=seed_start,
        max_run=max_run,
    )
    rendered = render(text, header, backup_dir=backup_dir, seed_start=seed_start, max_run=max_run)
    if write:
        ledger.write_bytes(rendered.replace("\n", newline).encode("utf-8"))
    return Preregistration(
        header=header,
        written=write,
        next_steps=(
            f"Update the Status line at the top of {ledger.name} (it still says not started).",
            f"git add {ledger}",
            'git commit -m "docs(heldout): pre-register the held-out campaign"',
            f'git tag -a heldout-design -m "Held-out campaign pre-registered: design commit {design_commit[:12]}, '
            f'seed {header["sequence_seed"]}"',
            "git push origin <this branch> heldout-design",
        ),
    )
