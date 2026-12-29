"""Metadata checks for the R470 patch series. Nothing is downloaded."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SERIES = ROOT / "patches/nvidia-r470/SERIES"
SUMS = ROOT / "patches/nvidia-r470/PATCH-SHA256SUMS"
MATRIX = ROOT / "config/r470-kernel-matrix.json"


def _upstream_entries() -> list[str]:
    lines = SERIES.read_text(encoding="utf-8").splitlines()
    return [line.removeprefix("upstream/") for line in lines if line.startswith("upstream/")]


def test_every_upstream_patch_has_one_checksum_in_series_order() -> None:
    rows = [line.split("  ", 1) for line in SUMS.read_text(encoding="utf-8").splitlines()]
    assert [name for _, name in rows] == _upstream_entries()
    assert all(re.fullmatch(r"[0-9a-f]{64}", digest) for digest, _ in rows)


def test_build_record_supports_what_the_matrix_claims() -> None:
    matrix = json.loads(MATRIX.read_text(encoding="utf-8"))
    record = json.loads((ROOT / matrix["build_evidence"]).read_text(encoding="utf-8"))
    builds = {build["kernel_release"]: build for build in record["builds"]}

    assert record["evidence"] == "compile-only"
    for kernel in matrix["kernels"]:
        assert kernel["validation_state"] == "build-tested"
        assert kernel["hardware_validation_required"] is True
        assert kernel["build_tested_release"].startswith(kernel["line"] + ".")
        build = builds[kernel["build_tested_release"]]
        assert build["result"] == "pass"
        assert build["driver"] == matrix["driver"]
        assert build["patch_upstream_commit"] == matrix["patch_upstream_commit"]
        assert len(build["modules"]) == 5
        assert all(module["built"] for module in build["modules"])
