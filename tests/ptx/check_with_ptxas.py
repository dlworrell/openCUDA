#!/usr/bin/env python3
"""Assemble the laboratory's output for sm_37 with a real CUDA 11.x ptxas.

This needs the toolkit but no GPU. A pass proves that the output is valid PTX
for Kepler. It does not prove that the program computes the right answer.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from opencuda.ptx.lowering import Options, lower_text  # noqa: E402

FIXTURE = ROOT / "python/tests/fixtures/ptx/nvcc-11.4-spaces.ptx.txt"
HEADER = """
.version 7.4
.target {target}
.address_size 64
.global .align 4 .b32 table[256];
.visible .entry kernel(.param .u64 pointer) {{
    .reg .pred %p<4>;
    .reg .b32 %r<16>;
    .reg .b64 %rd<8>;
    .shared .align 4 .b32 scratch[4];
    .local .align 4 .b32 stack[4];
    ld.param.u64 %rd1, [pointer];
    cvta.to.global.u64 %rd2, %rd1;
    ld.global.u32 %r1, [%rd2];
    ld.global.u32 %r2, [%rd2+4];
    ld.global.u32 %r3, [%rd2+8];
"""


def cases() -> dict[str, str]:
    truth_tables = "".join(
        f"lop3.b32 %r4, %r1, %r2, %r3, {table}; st.global.u32 [%rd2+{4 * table}], %r4;\n"
        for table in range(256)
    )
    bodies = {
        "every lop3 truth table": truth_tables,
        "converged shuffle and barrier": (
            "mov.u32 %r5, %tid.x; shfl.sync.up.b32 %r4|%p1, %r5, 1, 0, 0xffffffff;"
            " bar.sync 0; st.global.u32 [%rd2], %r4;"
        ),
        "proven address spaces": (
            "cvta.shared.u64 %rd3, scratch; st.u32 [%rd3+4], %r1;"
            " cvta.local.u64 %rd4, stack; st.u32 [%rd4+4], %r1; ld.u32 %r4, [%rd4+4];"
            " cvta.global.u64 %rd5, table; st.u32 [%rd5], %r4;"
        ),
        "address space tested at run time": (
            "isspacep.shared %p1, %rd1; @%p1 ld.u32 %r4, [%rd1]; @%p1 st.global.u32 [%rd2], %r4;"
        ),
    }
    header = HEADER.format(target="sm_70")
    sources = {name: f"{header}{body} ret; }}" for name, body in bodies.items()}
    sources["compiler output with a mixed pointer"] = FIXTURE.read_text(encoding="utf-8")
    return sources


def assemble(ptxas: Path, text: str, directory: Path) -> str:
    source = directory / "case.ptx"
    source.write_text(text, encoding="utf-8")
    command = [str(ptxas), "-arch=sm_37", str(source), "-o", str(directory / "case.cubin")]
    completed = subprocess.run(command, capture_output=True, text=True, check=False)
    return "" if completed.returncode == 0 else completed.stdout + completed.stderr


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ptxas", type=Path)
    arguments = parser.parse_args()
    options = Options(specialize_addresses=True, assume_in_bounds=True)
    results = {}
    with tempfile.TemporaryDirectory() as name:
        directory = Path(name)
        for case, source in cases().items():
            lowered = lower_text(source, options)
            if lowered.ptx is None:
                results[case] = f"refused: {json.dumps(lowered.report)}"
            else:
                results[case] = assemble(arguments.ptxas, lowered.ptx, directory) or "assembled"
        original = HEADER.format(target="sm_37") + "lop3.b32 %r4, %r1, %r2, %r3, 0x96; ret; }"
        refused = assemble(arguments.ptxas, original, directory)
        results["unlowered lop3 is rejected by ptxas"] = "yes" if refused else "no"
    print(json.dumps(results, indent=2))
    expected = {"assembled", "yes"}
    return 0 if set(results.values()) <= expected else 1


if __name__ == "__main__":
    raise SystemExit(main())
