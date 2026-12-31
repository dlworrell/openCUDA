"""Run every CUDA Graph test in its own process and write one JSON report.

Research tool for issue #27. See tests/cuda_graph/README.md.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

# A failure here says nothing about graphs, so it is not counted against them.
NOT_ABOUT_GRAPHS = ("setup:", "read:", "reference:", "stream kernel launch")


def call(command: Sequence[str], timeout: float) -> dict[str, Any]:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return {"outcome": "timed-out"}
    if done.returncode != 0:
        return {"outcome": "crashed", "exit": done.returncode}
    try:
        result = json.loads(done.stdout)
    except ValueError:
        return {"outcome": "crashed", "exit": 0}
    if not isinstance(result, dict) or "outcome" not in result:
        return {"outcome": "crashed", "exit": 0}
    if result["outcome"] == "error":
        outside = str(result.get("stage", "")).startswith(NOT_ABOUT_GRAPHS)
        result["outcome"] = "inconclusive" if outside else "rejected"
    return result


def summarize(attempts: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Combine repeated attempts. Only a result that never varies is a result."""
    spellings = Counter(json.dumps(attempt, sort_keys=True) for attempt in attempts)
    outcomes = {attempt["outcome"] for attempt in attempts}
    verdict = outcomes.pop() if len(outcomes) == 1 else "unstable"
    return {
        "verdict": verdict,
        "recommendation": "native" if verdict == "correct" else "needs-review",
        "attempts": [
            {"count": count, **json.loads(text)} for text, count in sorted(spellings.items())
        ],
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("program", type=Path)
    parser.add_argument("--device", type=int, default=0)
    parser.add_argument("--attempts", type=int, default=20, help="processes for each feature")
    parser.add_argument("--repeat", type=int, default=100, help="launches in each process")
    parser.add_argument("--timeout", type=float, default=60, help="seconds for each process")
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args(argv)
    if options.attempts < 1 or options.repeat < 1 or options.timeout <= 0:
        parser.error("attempts, repeat and timeout must be positive")
    program = str(options.program.resolve())

    try:
        device = subprocess.run(
            [program, "device", str(options.device)],
            capture_output=True, text=True, timeout=options.timeout, check=False,
        )  # fmt: skip
        listing = subprocess.run(
            [program, "list"], capture_output=True, text=True, timeout=options.timeout, check=True
        )
        information = json.loads(device.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        print(f"error: could not start the test program: {error}", file=sys.stderr)
        return 2
    if device.returncode != 0:
        print(f"error: no usable device: {information}", file=sys.stderr)
        return 2

    features = {}
    for name in listing.stdout.split():
        command = [program, name, str(options.device), str(options.repeat)]
        features[name] = summarize(
            [call(command, options.timeout) for _ in range(options.attempts)]
        )
        print(f"{name}: {features[name]['verdict']}")
    report = {
        "schema": "opencuda.cuda-graph-report",
        "schema_version": 1,
        "issue": "https://github.com/dlworrell/openCUDA/issues/27",
        "device": information,
        "attempts": options.attempts,
        "repeat": options.repeat,
        "features": features,
    }
    options.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
