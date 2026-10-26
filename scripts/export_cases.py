"""Write the incident cases as files, from the database (a generated, read-only export, ADR-011).

    python scripts/export_cases.py [--out knowledge/incidents]

Needs DATABASE_URL (the Postgres forward) or --database-url. The files are for reading, the demo and an optional
snapshot in git; they are regenerated from the database, marked "do not edit", and never read back.
"""
from __future__ import annotations

import argparse
import os
import pathlib
import sys

import psycopg

from incidentgpt.memory import export

DEFAULT_OUT = pathlib.Path("knowledge/incidents")


def main(argv: list[str] | None = None, *, connect=psycopg.connect) -> int:
    parser = argparse.ArgumentParser(prog="export_cases", description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=pathlib.Path, default=DEFAULT_OUT)
    parser.add_argument("--database-url", help="defaults to DATABASE_URL")
    args = parser.parse_args(argv)
    url = args.database_url or os.environ.get("DATABASE_URL")
    if not url:
        print("DATABASE_URL is not set (the Postgres forward), and --database-url was not given.", file=sys.stderr)
        return 2
    with connect(url) as conn:
        count = export.export_all(conn, args.out)
    print(f"wrote {count} file(s) under {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
