"""Review an incident case: confirm what the diagnosis really was, mark it reviewed, write a lesson, dispute it.

    python scripts/cases.py confirm CASE_ID CATEGORY [--ground-truth] [--actor NAME]
    python scripts/cases.py review  CASE_ID [--actor NAME]
    python scripts/cases.py lesson  CASE_ID "TEXT" [--actor NAME]
    python scripts/cases.py dispute CASE_ID "REASON" [--actor NAME]

Needs DATABASE_URL (the Postgres forward) or --database-url. The actor defaults to your login name and is
recorded as an incident event with every change. A case's facts are never edited, and a case is never deleted:
a disputed case stays visible, counted and labelled (ADR-011).
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys

import psycopg

from incidentgpt.memory import review


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cases", description=__doc__.split("\n\n")[0])
    common = argparse.ArgumentParser(add_help=False)  # accepted after the subcommand, as the usage shows
    common.add_argument("--database-url", help="defaults to DATABASE_URL")
    common.add_argument("--actor", default=None, help="who is doing this (default: your login name)")
    commands = parser.add_subparsers(dest="command", required=True)
    confirm = commands.add_parser("confirm", parents=[common], help="record what the diagnosis really was")
    confirm.add_argument("case_id")
    confirm.add_argument("category")
    confirm.add_argument("--ground-truth", action="store_true", help="the cause is known because it was injected")
    commands.add_parser("review", parents=[common], help="mark the case reviewed").add_argument("case_id")
    lesson = commands.add_parser(
        "lesson", parents=[common], help="write a lesson (reaches the AI only once reviewed)"
    )
    lesson.add_argument("case_id")
    lesson.add_argument("text")
    dispute = commands.add_parser(
        "dispute", parents=[common], help="say the case is wrong (it stays visible, labelled)"
    )
    dispute.add_argument("case_id")
    dispute.add_argument("reason")
    return parser


def main(argv: list[str] | None = None, *, connect=psycopg.connect) -> int:
    args = build_parser().parse_args(argv)
    url = args.database_url or os.environ.get("DATABASE_URL")
    if not url:
        print("DATABASE_URL is not set (the Postgres forward), and --database-url was not given.", file=sys.stderr)
        return 2
    actor = args.actor or getpass.getuser()
    try:
        with connect(url) as conn:
            if args.command == "confirm":
                kind = "ground_truth" if args.ground_truth else "human"
                review.confirm(conn, args.case_id, args.category, actor=actor, confirmation=kind)
                done = f"confirmed as {args.category} ({kind})"
            elif args.command == "review":
                review.mark_reviewed(conn, args.case_id, actor=actor)
                done = "marked reviewed"
            elif args.command == "lesson":
                review.set_lesson(conn, args.case_id, args.text, actor=actor)
                done = "lesson recorded (shown to the AI once the case is reviewed)"
            else:
                review.dispute(conn, args.case_id, args.reason, actor=actor)
                done = "disputed (still visible and counted, labelled)"
            conn.commit()
    except LookupError as error:
        print(str(error), file=sys.stderr)
        return 1
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    print(f"{args.case_id}: {done}, by {actor}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
