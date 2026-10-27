"""Write a case for every concluding attempt that does not have one yet (ADR-011). Safe to run any time.

    python scripts/backfill_cases.py

Needs DATABASE_URL (the Postgres forward) or --database-url. New cases are written as incidents conclude;
Core also reconciles on a loop. This is for the history from before the incident memory existed, and for a
check: it prints how many cases it wrote and how many concluding events still have none (expected: 0). It is
idempotent, so running it twice writes nothing the second time.
"""
from __future__ import annotations

import argparse
import os
import sys

import psycopg

from incidentgpt.memory import repository, service


def main(argv: list[str] | None = None, *, connect=psycopg.connect) -> int:
    parser = argparse.ArgumentParser(prog="backfill_cases", description=__doc__.split("\n\n")[0])
    parser.add_argument("--database-url", help="defaults to DATABASE_URL")
    args = parser.parse_args(argv)
    url = args.database_url or os.environ.get("DATABASE_URL")
    if not url:
        print("DATABASE_URL is not set (the Postgres forward), and --database-url was not given.", file=sys.stderr)
        return 2
    written = 0
    with connect(url) as conn:
        while True:
            batch = service.reconcile(conn)
            conn.commit()
            written += batch
            if batch == 0:
                break
        # Including events that failed recently and are waiting out their retry delay: the honest count.
        remaining = len(repository.missing_concluding_events(conn, limit=1000, include_backed_off=True))
    print(f"wrote {written} case(s); {remaining} concluding event(s) still have none")
    return 0 if remaining == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
