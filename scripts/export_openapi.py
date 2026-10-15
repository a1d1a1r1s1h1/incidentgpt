"""Write (or check) the committed API contract, docs/api/openapi.json.

    python scripts/export_openapi.py          # regenerate the file
    python scripts/export_openapi.py --check  # exit 1 if it is stale (CI)

The frontend derives its types from this file, so it is committed and a
test (test_openapi_contract.py) fails whenever the code and the file
disagree.
"""
from __future__ import annotations

import json
import pathlib
import sys

from incidentgpt.api.v1 import openapi

TARGET = pathlib.Path(__file__).resolve().parents[1] / "docs" / "api" / "openapi.json"


def render() -> str:
    return json.dumps(openapi.build_schema(), indent=2, sort_keys=True) + "\n"


def main(argv: list[str]) -> int:
    rendered = render()
    if "--check" in argv:
        current = TARGET.read_text(encoding="utf-8") if TARGET.exists() else ""
        if json.loads(current or "null") != json.loads(rendered):
            print(f"{TARGET} is stale; run: python scripts/export_openapi.py")
            return 1
        print(f"{TARGET} is up to date")
        return 0
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_text(rendered, encoding="utf-8", newline="\n")
    print(f"wrote {TARGET}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
