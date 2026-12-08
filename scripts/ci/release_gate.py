#!/usr/bin/env python3
"""Decisions of the release workflow's verify job (Catylist ADR-0013 section 5).

.github/workflows/release.yml fetches data and calls this script; every refusal is
decided here so it can be tested (python/tests/test_release_gate.py). A release is
refused unless:

- it was dispatched from main (``ref``);
- the version is plain, such as 0.1.0 or 0.1.0-rc.1 (``version``);
- the tag v<version> does not exist yet, and the lookup itself succeeded
  (``tag-lookup``, given the exit status of ``git ls-remote --exit-code``);
- every check run and commit status on main's head passed (``checks``). The
  jobs of every Release run on that commit are left out, matched by run id, not
  by job name, so renaming a job cannot make the gate count them. Earlier runs
  must not count either: a dispatched run's jobs report check runs on main's
  head, so a run refused by the tag guard, rejected at the ``release``
  environment or still parked would otherwise block every later release of the
  same commit.

Each subcommand exits 0 to proceed and 1 to refuse, printing a GitHub ``::error::``
line. A usage error exits 2.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

MAIN_REF = "refs/heads/main"
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.]+)?")
RUN_ID = re.compile(r"[0-9]+")
RUN_IN_URL = re.compile(r"/actions/runs/([0-9]+)/")
PASSING = frozenset({"success", "neutral", "skipped"})
# git ls-remote --exit-code: 0 when a ref matched, 2 when none did; anything else is a failure.
LS_REMOTE_FOUND = 0
LS_REMOTE_ABSENT = 2


def ref_problem(ref: str) -> str | None:
    if ref != MAIN_REF:
        return f"Releases are cut from main only (dispatched from {ref or 'an empty ref'})."
    return None


def version_problem(version: str) -> str | None:
    if VERSION.fullmatch(version) is None:
        return "Version must look like 0.1.0 or 0.1.0-rc.1."
    return None


def tag_problem(status: int, version: str) -> str | None:
    if status == LS_REMOTE_ABSENT:
        return None
    if status == LS_REMOTE_FOUND:
        return f"Tag v{version} already exists; release tags are immutable."
    return (f"git ls-remote failed (exit {status}); cannot tell whether v{version} exists, "
            "so the release is refused.")


def is_own_run(check_run: dict[str, Any], run_ids: Iterable[str]) -> bool:
    """A check run of a Release run: its details_url is .../actions/runs/<run_id>/job/<id>."""
    match = RUN_IN_URL.search(str(check_run.get("details_url") or ""))
    return match is not None and match.group(1) in set(run_ids)


def release_run_ids(run_id: str, earlier: Iterable[str] = ()) -> set[str]:
    """This run's id and the ids of every other run of the Release workflow on the commit."""
    ids = {run_id, *(str(i).strip() for i in earlier if str(i).strip())}
    for value in ids:
        if RUN_ID.fullmatch(value) is None:
            raise ValueError(f"run id must be digits, got {value!r}")
    return ids


def check_problems(check_runs: Iterable[dict[str, Any]], statuses: Iterable[dict[str, Any]],
                   run_id: str, earlier_runs: Iterable[str] = ()) -> list[str]:
    """Every check run (other than a Release run's own) and commit status that did not pass.

    ``earlier_runs`` are the ids of the Release workflow's other runs on the commit.
    ``statuses`` are the combined-status entries, the latest state per context. A commit
    with neither check runs nor statuses is refused: nothing proves it is releasable.
    """
    own = release_run_ids(run_id, earlier_runs)
    runs = [run for run in check_runs if not is_own_run(run, own)]
    states = list(statuses)
    if not runs and not states:
        return ["No check has run on main's head; nothing proves it is releasable."]
    problems = []
    for run in runs:
        status, conclusion = run.get("status"), run.get("conclusion")
        if status != "completed" or conclusion not in PASSING:
            problems.append(f"{run.get('name', '?')}: {status} {conclusion or ''}".rstrip())
    for state in states:
        if state.get("state") != "success":
            problems.append(f"{state.get('context', '?')}: status {state.get('state')}")
    return problems


def read_json_lines(path: Path) -> list[dict[str, Any]]:
    """One JSON object per line, as ``gh api --paginate --jq '.check_runs[]'`` prints them."""
    items = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        item = json.loads(line)
        if not isinstance(item, dict):
            raise ValueError(f"{path}:{number}: expected a JSON object")
        items.append(item)
    return items


def _refuse(message: str) -> int:
    print(f"::error::{message}")
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("ref").add_argument("ref")
    sub.add_parser("version").add_argument("version")
    tag = sub.add_parser("tag-lookup")
    tag.add_argument("status", type=int, help="exit status of git ls-remote --exit-code")
    tag.add_argument("version")
    checks = sub.add_parser("checks")
    checks.add_argument("--check-runs", type=Path, required=True, help="JSON lines of check runs")
    checks.add_argument("--statuses", type=Path, required=True, help="JSON lines of statuses")
    checks.add_argument("--run-id", required=True, help="github.run_id of this workflow run")
    checks.add_argument("--release-runs", type=Path,
                        help="run ids of this workflow on the commit, one per line")
    checks.add_argument("--sha", default="main's head", help="commit named in messages")
    args = parser.parse_args(argv)

    if args.command == "ref":
        problem = ref_problem(args.ref)
    elif args.command == "version":
        problem = version_problem(args.version)
    elif args.command == "tag-lookup":
        problem = tag_problem(args.status, args.version)
    else:
        try:
            runs = read_json_lines(args.check_runs)
            states = read_json_lines(args.statuses)
            earlier = (args.release_runs.read_text(encoding="utf-8").split()
                       if args.release_runs else [])
            own = release_run_ids(args.run_id, earlier)
            problems = check_problems(runs, states, args.run_id, earlier)
        except (OSError, ValueError) as exc:
            return _refuse(f"Cannot evaluate the checks on {args.sha}: {exc}")
        if problems:
            print(f"::error::Not every check on {args.sha} passed:")
            for line in problems:
                print(line)
            return 1
        counted = sum(not is_own_run(run, own) for run in runs) + len(states)
        print(f"All {counted} check runs and statuses on {args.sha} passed "
              f"(jobs of {len(own)} Release run(s) excluded).")
        return 0
    return _refuse(problem) if problem else 0


if __name__ == "__main__":
    sys.exit(main())
