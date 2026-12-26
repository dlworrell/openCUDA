"""Command line for the PTX lowering laboratory."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from .lowering import Options, lower_text


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m opencuda.ptx",
        description="Lower a small PTX subset to sm_37, or report why it is refused.",
    )
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, help="write accepted PTX here")
    parser.add_argument(
        "--specialize-addresses",
        action="store_true",
        help="rewrite generic accesses whose state space is proven",
    )
    parser.add_argument(
        "--assume-in-bounds",
        action="store_true",
        help="assume pointer arithmetic never leaves the object's state space",
    )
    arguments = parser.parse_args(argv)
    try:
        text = arguments.source.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    options = Options(arguments.specialize_addresses, arguments.assume_in_bounds)
    result = lower_text(text, options)
    print(json.dumps(result.report, indent=2))
    if result.ptx is None:
        return 1
    if arguments.output is not None:
        arguments.output.write_text(result.ptx, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
