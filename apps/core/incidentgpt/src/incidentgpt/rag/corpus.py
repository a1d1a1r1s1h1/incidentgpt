"""Loads the runbook corpus into retrievable chunks.

Chunked by markdown section rather than by fixed token count: the
runbooks are written with sections that answer different questions
("what distinguishes it", "known remediations"), so a section is the
unit a retrieval actually wants to return. Fixed-size chunking would
cut those in half.

Every chunk carries provenance -- category, source type, and
knowledge_version -- because a diagnosis has to remain attributable to
the corpus revision that informed it.
"""
from __future__ import annotations

import pathlib
import re
from dataclasses import dataclass, field
from typing import Any

_FRONTMATTER = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


@dataclass
class KnowledgeChunk:
    chunk_id: str
    source_type: str
    failure_category: str | None
    knowledge_version: str | None
    heading: str
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)

    def embedding_text(self) -> str:
        # The heading carries real signal ("Known remediations"), so it
        # is embedded with the body rather than stripped.
        return f"{self.heading}\n{self.text}"


def parse_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    match = _FRONTMATTER.match(raw)
    if not match:
        return {}, raw
    fields: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip().strip('"')
    return fields, raw[match.end() :]


def split_sections(body: str) -> list[tuple[str, str]]:
    """Splits on level-2 headings, keeping the heading with its text."""
    sections: list[tuple[str, str]] = []
    heading = ""
    buffer: list[str] = []
    for line in body.splitlines():
        if line.startswith("## "):
            if buffer and any(entry.strip() for entry in buffer):
                sections.append((heading, "\n".join(buffer).strip()))
            heading = line[3:].strip()
            buffer = []
        elif line.startswith("# ") and not heading:
            heading = line[2:].strip()
        else:
            buffer.append(line)
    if buffer and any(entry.strip() for entry in buffer):
        sections.append((heading, "\n".join(buffer).strip()))
    return sections


def load_runbook(path: pathlib.Path) -> list[KnowledgeChunk]:
    fields, body = parse_frontmatter(path.read_text(encoding="utf-8"))
    category = fields.get("failure_category")
    version = fields.get("knowledge_version")
    chunks = []
    for index, (heading, text) in enumerate(split_sections(body)):
        chunks.append(
            KnowledgeChunk(
                chunk_id=f"runbook:{category or path.parent.name}:{index}",
                source_type=fields.get("source_type", "runbook"),
                failure_category=category,
                knowledge_version=version,
                heading=heading,
                text=text,
                metadata={"path": str(path)},
            )
        )
    return chunks


def load_corpus(root: pathlib.Path) -> list[KnowledgeChunk]:
    chunks: list[KnowledgeChunk] = []
    for path in sorted(root.glob("*/runbook.md")):
        chunks.extend(load_runbook(path))
    return chunks
