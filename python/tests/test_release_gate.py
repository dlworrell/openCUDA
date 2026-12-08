"""Refusal paths of the release workflow's verify job (scripts/ci/release_gate.py)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from scripts.ci import release_gate as gate

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "ci" / "release_gate.py"
RUN = "4242"
OWN = f"https://github.com/dlworrell/openCUDA/actions/runs/{RUN}/job/1"
OTHER = "https://github.com/dlworrell/openCUDA/actions/runs/1717/job/9"


def run(name: str, status: str = "completed", conclusion: str | None = "success",
        url: str = OTHER) -> dict[str, object]:
    return {"name": name, "status": status, "conclusion": conclusion, "details_url": url}


def cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                          check=False)


def test_only_main_is_released() -> None:
    assert gate.ref_problem("refs/heads/main") is None
    for ref in ("refs/heads/dev-daily", "refs/heads/fitment", "refs/tags/v1.0.0", ""):
        assert gate.ref_problem(ref) is not None, ref


@pytest.mark.parametrize("version", ["0.1.0", "10.20.30", "0.1.0-rc.1", "1.0.0-beta.2.x"])
def test_plain_versions_pass(version: str) -> None:
    assert gate.version_problem(version) is None


@pytest.mark.parametrize("version", ["v0.1.0", "0.1", "0.1.0.0", "0.1.0-", "0.1.0+build",
                                     "0.1.0-rc 1", "0.1.0\n", "", "1.0.0-rc.1;rm"])
def test_other_versions_are_refused(version: str) -> None:
    assert gate.version_problem(version) is not None


def test_tag_lookup_proceeds_only_when_ls_remote_says_absent() -> None:
    assert gate.tag_problem(2, "1.0.0") is None
    assert "already exists" in (gate.tag_problem(0, "1.0.0") or "")
    for status in (1, 128, 255):
        assert "ls-remote failed" in (gate.tag_problem(status, "1.0.0") or ""), status


def test_all_green_passes() -> None:
    assert gate.check_problems([run("build"), run("lint", conclusion="skipped"),
                                run("docs", conclusion="neutral")], [], RUN) == []


@pytest.mark.parametrize("bad", [run("slow", status="in_progress", conclusion=None),
                                 run("queued", status="queued", conclusion=None),
                                 run("build", conclusion="failure"),
                                 run("build", conclusion="cancelled"),
                                 run("build", conclusion="timed_out"),
                                 run("build", conclusion="action_required")])
def test_a_pending_or_failing_check_run_refuses(bad: dict[str, object]) -> None:
    problems = gate.check_problems([run("ok"), bad], [], RUN)
    assert len(problems) == 1 and str(bad["name"]) in problems[0]


def test_this_runs_own_jobs_are_excluded_by_run_id_whatever_they_are_called() -> None:
    own = [run("Verify main", status="in_progress", conclusion=None, url=OWN),
           run("A renamed publish job", status="queued", conclusion=None, url=OWN)]
    assert gate.check_problems([run("build"), *own], [], RUN) == []
    # The same names in a run that is not a Release run are not excluded.
    other = run("Verify main", status="in_progress", conclusion=None)
    assert gate.check_problems([run("build"), other], [], RUN) != []


EARLIER = "3131"
EARLIER_URL = f"https://github.com/dlworrell/openCUDA/actions/runs/{EARLIER}/job/7"


def test_earlier_release_runs_on_the_commit_do_not_refuse() -> None:
    # A refused Verify main and a rejected Publish from an earlier Release run.
    earlier = [run("Verify main", conclusion="failure", url=EARLIER_URL),
               run("Publish (parks for owner approval)", conclusion="failure", url=EARLIER_URL)]
    assert gate.check_problems([run("build"), *earlier], [], RUN, [EARLIER]) == []
    # Without the earlier run's id they would count, which was the defect.
    assert gate.check_problems([run("build"), *earlier], [], RUN) != []


def test_a_failed_unrelated_workflow_still_refuses() -> None:
    unrelated = run("build", conclusion="failure")
    problems = gate.check_problems([unrelated], [], RUN, [EARLIER])
    assert problems == ["build: completed failure"]


def test_run_ids_must_be_digits() -> None:
    with pytest.raises(ValueError):
        gate.check_problems([run("build")], [], RUN, ["12; rm -rf /"])
    with pytest.raises(ValueError):
        gate.check_problems([run("build")], [], "abc")


def test_cli_reads_earlier_release_runs(tmp_path: Path) -> None:
    runs = tmp_path / "runs.jsonl"
    runs.write_text("\n".join(json.dumps(r) for r in [
        run("build"), run("Verify main", conclusion="failure", url=EARLIER_URL)]) + "\n")
    statuses = tmp_path / "statuses.jsonl"
    statuses.write_text("")
    release_runs = tmp_path / "release-runs.txt"
    release_runs.write_text(f"{EARLIER}\n{RUN}\n")
    refused = cli("checks", "--check-runs", str(runs), "--statuses", str(statuses),
                  "--run-id", RUN)
    assert refused.returncode == 1
    passed = cli("checks", "--check-runs", str(runs), "--statuses", str(statuses),
                 "--run-id", RUN, "--release-runs", str(release_runs))
    assert passed.returncode == 0, passed.stdout + passed.stderr


def test_commit_statuses_must_succeed() -> None:
    passing = [{"context": "ci/ext", "state": "success"}]
    assert gate.check_problems([run("build")], passing, RUN) == []
    for state in ("pending", "failure", "error"):
        problems = gate.check_problems([run("build")], [{"context": "ci/ext", "state": state}], RUN)
        assert problems == [f"ci/ext: status {state}"]


def test_nothing_to_go_on_refuses() -> None:
    assert gate.check_problems([], [], RUN)
    assert gate.check_problems([run("Verify main", status="in_progress", conclusion=None, url=OWN)],
                               [], RUN)


def test_run_id_must_be_digits() -> None:
    with pytest.raises(ValueError):
        gate.check_problems([run("build")], [], "")


def test_cli_exit_codes(tmp_path: Path) -> None:
    assert cli("ref", "refs/heads/main").returncode == 0
    refused = cli("ref", "refs/heads/dev-daily")
    assert refused.returncode == 1 and refused.stdout.startswith("::error::")
    assert cli("version", "0.1.0").returncode == 0
    assert cli("version", "v0.1.0").returncode == 1
    assert cli("tag-lookup", "2", "0.1.0").returncode == 0
    assert cli("tag-lookup", "0", "0.1.0").returncode == 1
    assert cli("tag-lookup", "128", "0.1.0").returncode == 1

    runs, statuses = tmp_path / "runs.jsonl", tmp_path / "statuses.jsonl"
    runs.write_text("\n".join(json.dumps(r) for r in
                              [run("build"), run("Verify main", "in_progress", None, OWN)]) + "\n")
    statuses.write_text("")
    args = ["checks", "--check-runs", str(runs), "--statuses", str(statuses), "--run-id", RUN]
    ok = cli(*args)
    assert ok.returncode == 0, ok.stdout
    assert "All 1 check runs and statuses" in ok.stdout
    statuses.write_text(json.dumps({"context": "ci/ext", "state": "pending"}) + "\n")
    held = cli(*args)
    assert held.returncode == 1 and "ci/ext: status pending" in held.stdout
    runs.write_text("not json\n")
    broken = cli(*args)
    assert broken.returncode == 1 and "Cannot evaluate" in broken.stdout
    assert cli("checks", "--check-runs", str(runs), "--statuses", str(statuses),
               "--run-id", "x").returncode == 1
    assert cli("bogus").returncode == 2


def test_release_workflow_calls_the_gate_for_every_decision() -> None:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text())
    scripts = "\n".join(step.get("run", "") for step in workflow["jobs"]["verify"]["steps"])
    for command in ("release_gate.py ref", "release_gate.py version", "release_gate.py tag-lookup",
                    "release_gate.py checks"):
        assert command in scripts, command
    # The job-name coupling the gate replaces must not come back.
    assert '.name != "Verify main"' not in scripts
