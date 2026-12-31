"""The graph test runner, checked with a stand-in for the CUDA program."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "tests/cuda_graph/run_graph_probe.py"
SPEC = importlib.util.spec_from_file_location("run_graph_probe", SCRIPT)
assert SPEC and SPEC.loader
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)

PROGRAM = """#!{python}
import os, signal, sys, time
name = sys.argv[1]
error = '{{"outcome":"error","stage":"%s","code":801,"name":"cudaErrorNotSupported"}}'
if name == "device":
    print('{{"driver":11040,"compute_capability":"3.7"}}'); sys.exit({device_exit})
if name == "list":
    print("good\\nwrong\\nrefused\\nsetup\\nold\\ncrash\\nslow\\nmixed"); sys.exit(0)
if name == "good": print('{{"outcome":"correct"}}')
if name == "wrong": print('{{"outcome":"incorrect"}}')
if name == "refused": print(error % "cudaGraphLaunch")
if name == "setup": print(error % "setup: cudaMalloc")
if name == "old": print('{{"outcome":"unavailable"}}')
if name == "crash": os.kill(os.getpid(), signal.SIGKILL)
if name == "slow": time.sleep(60)
if name == "mixed":
    mark = __file__ + ".mark"
    print('{{"outcome":"%s"}}' % ("incorrect" if os.path.exists(mark) else "correct"))
    open(mark, "w").close()
"""


def _program(directory: Path, device_exit: int = 0) -> str:
    path = directory / "program"
    path.write_text(PROGRAM.format(python=sys.executable, device_exit=device_exit))
    path.chmod(0o755)
    return str(path)


def test_each_outcome_is_kept_apart(tmp_path: Path) -> None:
    output = tmp_path / "report.json"
    arguments = [_program(tmp_path), "--attempts", "2", "--timeout", "5", "--output", str(output)]
    assert runner.main(arguments) == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert {name: item["verdict"] for name, item in report["features"].items()} == {
        "good": "correct",
        "wrong": "incorrect",
        "refused": "rejected",
        "setup": "inconclusive",
        "old": "unavailable",
        "crash": "crashed",
        "slow": "timed-out",
        "mixed": "unstable",
    }
    native = [n for n, i in report["features"].items() if i["recommendation"] == "native"]
    assert native == ["good"]
    assert report["features"]["refused"]["attempts"][0]["stage"] == "cudaGraphLaunch"


def test_no_device_gives_no_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "report.json"
    assert runner.main([_program(tmp_path, device_exit=1), "--output", str(output)]) == 2
    assert not output.exists()
    assert "no usable device" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("stage", "expected"),
    [
        ("reference: cudaStreamSynchronize", "inconclusive"),
        ("stream kernel launch", "inconclusive"),
        ("cudaStreamSynchronize", "rejected"),
        ("captured kernel launch", "rejected"),
    ],
)
def test_only_graph_work_counts_against_graphs(stage: str, expected: str) -> None:
    assert f'"{stage}"' in SCRIPT.with_name("graph_probe.cu").read_text("utf-8")
    answer = json.dumps({"outcome": "error", "stage": stage, "code": 1})
    program = [sys.executable, "-c", f"print({answer!r})"]
    assert runner.call(program, 30)["outcome"] == expected
