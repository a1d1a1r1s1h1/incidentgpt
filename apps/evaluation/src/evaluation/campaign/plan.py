"""The pre-registered sequence, what is left to run, and the ledger header the campaign is guarded by.

The order of the 72 trials is a seeded shuffle fixed before the first one runs, with a digest in the ledger so a
change shows. What is left is read from the trial files (a trial that was excluded or never finished simply leaves
its slot open, and the next chunk runs it), so there is no separate state to lose. The ledger header holds the
values the campaign depends on in a machine-readable block, so a chunk can refuse to start when the system no
longer matches them.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import pathlib
import random
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from evaluation.experiments.catalog import HELDOUT_CELLS, HELDOUT_SLOTS

# Held-out trial ids start here, in their own directory, so they cannot be mistaken for development trials.
HELDOUT_FIRST_TRIAL = 5001

HEADER_KEYS = (
    "design_commit",
    "abstain_threshold",
    "correlation_version",
    "prompt_version",
    "knowledge_versions",
    "embedder",
    "retrieval_store",
    "model",
    "core_image_id",
    "watcher_image_id",
    "memory_epoch_start",
    "sequence_seed",
    "sequence",
    "sequence_digest",
)
# The header values a running system can be asked about (the rest describe the design, not the system).
FROZEN_KEYS = (
    "abstain_threshold",
    "correlation_version",
    "prompt_version",
    "knowledge_versions",
    "embedder",
    "retrieval_store",
    "model",
    "core_image_id",
    "watcher_image_id",
)


class HeaderError(ValueError):
    """The ledger's header is missing, unreadable, or does not match what it claims."""


@dataclasses.dataclass(frozen=True)
class Slot:
    position: int
    cell: str
    experiment_id: str


def build_sequence(
    seed: int, slots: Mapping[str, int] | None = None, cells: Mapping[str, Any] | None = None
) -> list[Slot]:
    """A seeded shuffle of every cell's planned trials, so classes and times of day are mixed and no class runs in
    one unbroken block. The same seed always gives the same order."""
    slots = HELDOUT_SLOTS if slots is None else slots
    cells = HELDOUT_CELLS if cells is None else cells
    pool = [cell for cell in sorted(slots) for _ in range(slots[cell])]
    random.Random(seed).shuffle(pool)
    return [Slot(position, cell, cells[cell].experiment_id) for position, cell in enumerate(pool, start=1)]


def longest_class_run(sequence: Sequence[Slot]) -> int:
    """The longest stretch of consecutive slots from one failure class (a cell's class is its first letter)."""
    longest = run = 0
    previous = None
    for slot in sequence:
        run = run + 1 if slot.cell[0] == previous else 1
        previous = slot.cell[0]
        longest = max(longest, run)
    return longest


def choose_seed(start: int, max_run: int = 4) -> int:
    """The first seed from `start` whose order never runs one class more than `max_run` times in a row.

    A rule fixed in advance, so the seed is not picked by looking at an order and liking it: the starting point and
    the limit are written in the ledger, and anyone can repeat the search and arrive at the same seed."""
    seed = start
    while longest_class_run(build_sequence(seed)) > max_run:
        seed += 1
    return seed


def sequence_digest(sequence: Sequence[Slot]) -> str:
    return hashlib.sha256("\n".join(f"{slot.position}:{slot.cell}" for slot in sequence).encode("utf-8")).hexdigest()


def good_counts(trials_dir: pathlib.Path) -> Counter[str]:
    """Good (not excluded) trials recorded so far, per experiment. An unreadable file counts for nothing."""
    counts: Counter[str] = Counter()
    for path in sorted(pathlib.Path(trials_dir).glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            experiment_id = record["experiment"]["experiment_id"]
        except (json.JSONDecodeError, KeyError, TypeError):
            continue
        if not record.get("excluded"):
            counts[experiment_id] += 1
    return counts


def next_slots(sequence: Sequence[Slot], trials_dir: pathlib.Path, count: int) -> list[Slot]:
    """The first `count` slots without a good trial. A slot is done when its experiment has at least as many good
    trials as there are slots of that experiment up to and including it, so a rerun fills the earliest open slot."""
    done = good_counts(trials_dir)
    seen: Counter[str] = Counter()
    pending: list[Slot] = []
    for slot in sequence:
        seen[slot.experiment_id] += 1
        if seen[slot.experiment_id] > done[slot.experiment_id]:
            pending.append(slot)
            if len(pending) == count:
                break
    return pending


def read_header(ledger_text: str) -> dict[str, Any]:
    """The machine-readable header: the first ```json block under the `## Header` heading."""
    section = re.search(r"^##\s+Header[^\n]*\n(.*?)(?=^##\s|\Z)", ledger_text, re.S | re.M)
    block = re.search(r"```json\s*(\{.*?\})\s*```", section.group(1), re.S) if section else None
    if block is None:
        raise HeaderError("the ledger has no machine-readable header block (a ```json block under '## Header')")
    try:
        header = json.loads(block.group(1))
    except json.JSONDecodeError as error:
        raise HeaderError(f"the ledger's header block is not valid JSON: {error}") from error
    if not isinstance(header, dict):
        raise HeaderError("the ledger's header block is not a JSON object")
    return header


def header_is_filled(header: Mapping[str, Any]) -> bool:
    """Pre-registration fills every key; until then the values are null."""
    return all(header.get(key) not in (None, "", []) for key in HEADER_KEYS)


def frozen_mismatches(
    header: Mapping[str, Any], running: Mapping[str, Any], keys: Sequence[str] = FROZEN_KEYS
) -> list[str]:
    """Every frozen value on which the ledger and the running system disagree, in words. A value the system could
    not report is a mismatch: not knowing is not the same as matching."""
    problems = []
    for key in keys:
        if key not in running:
            problems.append(f"{key}: the system could not report it (the ledger says {header.get(key)!r})")
        elif header.get(key) != running[key]:
            problems.append(f"{key}: the ledger says {header.get(key)!r}, the system is running {running[key]!r}")
    return problems


def sequence_from_header(header: Mapping[str, Any]) -> list[Slot]:
    """The pre-registered sequence, rebuilt from the header and checked against its digest."""
    cells = header.get("sequence")
    if not cells:
        raise HeaderError("the ledger header has no sequence")
    try:
        sequence = [Slot(position, cell, HELDOUT_CELLS[cell].experiment_id) for position, cell in enumerate(cells, 1)]
    except KeyError as error:
        raise HeaderError(f"the ledger header names a cell that does not exist: {error}") from error
    if sequence_digest(sequence) != header.get("sequence_digest"):
        raise HeaderError("the sequence in the ledger header does not match its digest: it was changed after it was fixed")
    return sequence
