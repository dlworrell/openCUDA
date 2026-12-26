"""Energy evidence: integration, gates, choices and the report itself."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from energy_fixture import COMPONENTS, SECOND, make_input, make_run

from opencuda.energy import (
    EnergyError,
    canonical_json,
    compare,
    integrate,
    main,
    markdown,
    read_meter_csv,
    verify,
)

FIXTURES = Path(__file__).parent / "fixtures" / "energy"
GAP = 5 * SECOND


def _small(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return make_run(*args, full=False, **kwargs)


def _reasons(run: dict[str, Any], **changes: Any) -> list[str]:
    report = compare(make_input(run, **changes))
    assert report["selected"] is None or report["runs"][0]["eligible"]
    return report["runs"][0]["reasons"]


# Integration


def test_irregular_samples_use_the_trapezoidal_rule() -> None:
    points = [(0, 0.0), (1 * SECOND, 10.0), (4 * SECOND, 40.0), (6 * SECOND, 40.0)]
    assert integrate(points, 0, 6 * SECOND, GAP) == pytest.approx(5 + 75 + 80)


def test_edges_are_interpolated() -> None:
    points = [(0, 0.0), (4 * SECOND, 40.0)]
    assert integrate(points, SECOND, 3 * SECOND, GAP) == pytest.approx(40)


def test_parts_add_up_to_the_whole() -> None:
    points = [(t * SECOND, float(t * t % 17)) for t in range(0, 21, 2)]
    whole = integrate(points, SECOND, 19 * SECOND, GAP)
    first, second = (
        integrate(points, SECOND, 7 * SECOND, GAP),
        integrate(points, 7 * SECOND, 19 * SECOND, GAP),
    )
    assert whole is not None and first is not None and second is not None
    assert first + second == pytest.approx(whole)


@pytest.mark.parametrize(
    "points",
    [
        [],
        [(0, 1.0)],
        [(1 * SECOND, 1.0), (4 * SECOND, 1.0)],
        [(0, 1.0), (3 * SECOND, 1.0)],
        [(0, 1.0), (6 * SECOND, 1.0)],
        [(0, 1.0), (2 * SECOND, None), (4 * SECOND, 1.0)],
        [(0, 1.0), (2 * SECOND, 1.0), (4 * SECOND, None)],
    ],
)
def test_missing_power_gives_no_total(points: list[tuple[int, float | None]]) -> None:
    assert integrate(points, 0, 4 * SECOND, GAP) is None


# The full simulated machine


def test_full_system_fixture() -> None:
    report = compare(make_input(make_run()))
    run = report["runs"][0]
    assert run["eligible"], run["reasons"]
    assert run["authority"] == "summed-subsystem-meters"
    assert run["coverage"] == ["expansion", "host"]
    assert run["energy_joules"] == pytest.approx((450 + 910) * 600)
    assert run["idle_watts"] == pytest.approx(400, rel=0.05)
    assert run["peak_watts"] == 1360
    assert run["air_rise_c"] == pytest.approx(19, abs=0.1)
    assert run["measured_cost"] == pytest.approx(1360 * 600 / 3.6e6 * 0.2)
    assert len(COMPONENTS) == 10
    assert set(run["temperatures"]) >= {f"nvml/k80_{n}_temp" for n in range(6)}


def test_component_readings_are_not_added_to_the_meters() -> None:
    small, full = compare(make_input(_small())), compare(make_input(make_run()))
    assert small["runs"][0]["energy_joules"] == full["runs"][0]["energy_joules"]


# Authority


@pytest.mark.parametrize(
    ("power", "tier"),
    [
        ([("ilo/server_input", "host"), ("nvml/k80_0", "gpu0")], "server-meter-plus-components"),
        ([("pcm/cpu0_package", "cpu0"), ("nvml/k80_0", "gpu0")], "component-estimate"),
        ([("nvml/k80_0", "system")], "component-estimate"),
        ([("pdu/host", "host")], "server-meter-plus-components"),
    ],
)
def test_partial_meters_never_give_a_cost(power: list[tuple[str, str]], tier: str) -> None:
    run = make_run()
    run["power"] = [{"series": series, "domain": domain} for series, domain in power]
    result = compare(make_input(run))["runs"][0]
    assert result["authority"] == tier
    assert result["measured_cost"] is None and result["energy_joules"] > 0
    assert result["reasons"] == ["not-authoritative"]


def test_one_whole_system_meter_is_enough() -> None:
    run = _small()
    run["power"] = [{"series": "pdu/host", "domain": "system"}]
    assert compare(make_input(run))["runs"][0]["authority"] == "whole-system-meter"


@pytest.mark.parametrize(
    "power",
    [
        [("pdu/host", "host"), ("pdu/host", "expansion")],
        [("pdu/host", "host"), ("pdu/expansion", "host")],
        [("pdu/host", "system"), ("pdu/expansion", "expansion")],
        [("pi/inlet", "system")],
        [],
    ],
)
def test_nothing_is_counted_twice(power: list[tuple[str, str]]) -> None:
    run = _small()
    run["power"] = [{"series": series, "domain": domain} for series, domain in power]
    with pytest.raises(EnergyError):
        compare(make_input(run))


# Gates


def _set(run: dict[str, Any], series: str, second: int, value: float | None) -> None:
    for sample in run["samples"]:
        if sample["series"] == series and sample["t_ns"] == second * SECOND:
            sample["value"] = value
            sample["reason"] = "test"
            return
    raise AssertionError(series)


def _drop_baseline(run: dict[str, Any]) -> None:
    del run["phases"][0]


def _swap_samples(run: dict[str, Any]) -> None:
    run["samples"][0], run["samples"][-1] = run["samples"][-1], run["samples"][0]


GATES: list[tuple[Callable[[dict[str, Any]], object], str]] = [
    (lambda r: _set(r, "pdu/host", 500, None), "telemetry-incomplete"),
    (lambda r: _set(r, "nvml/k80_0_temp", 500, None), "telemetry-incomplete"),
    (lambda r: _set(r, "pdu/host", 500, -5.0), "implausible-value"),
    (lambda r: _set(r, "nvml/k80_0_temp", 500, 500.0), "implausible-value"),
    (lambda r: _set(r, "nvml/k80_0_temp", 500, 85.0), "temperature-limit-reached"),
    (lambda r: r["temperature_limits_c"].pop("pi/inlet"), "temperature-limit-missing"),
    (lambda r: r["correctness"].update(passed=False), "incorrect-result"),
    (_drop_baseline, "idle-baseline-missing"),
    (_swap_samples, "clock-rollback"),
    *[
        (lambda r, kind=kind: r["events"].append({"t_ns": 0, "kind": kind}), kind)
        for kind in ("thermal-throttle", "power-throttle", "fan-fault", "ecc-error", "cancelled")
    ],
]


@pytest.mark.parametrize(("change", "reason"), GATES)
def test_gates(change: Callable[[dict[str, Any]], object], reason: str) -> None:
    run = _small()
    change(run)
    report = compare(make_input(run))
    assert reason in report["runs"][0]["reasons"]
    assert report["selected"] is None and report["pareto"] == []
    assert report["candidates"][0]["projected_cost"] is None


def test_a_note_does_not_block_a_run() -> None:
    run = _small()
    run["events"].append({"t_ns": 0, "kind": "note", "detail": "door opened"})
    assert _reasons(run) == []


def test_a_rising_temperature_is_not_steady() -> None:
    assert _reasons(_small(drift=0.5)) == ["steady-state-not-shown"]


def test_a_short_run_cannot_show_a_steady_state() -> None:
    policy = {"steady_window_seconds": 601}
    result = compare(make_input(_small(), policy=policy))["runs"][0]
    assert result["steady_state"] == "unknown"
    assert result["reasons"] == ["steady-state-not-shown"]


def test_runs_on_different_setups_are_not_compared() -> None:
    first, second = _small("a"), _small("b")
    second["environment"]["driver"] = "other"
    report = compare(make_input(first, second))
    assert all(run["reasons"] == ["environment-differs"] for run in report["runs"])


# Choosing


def _three() -> dict[str, Any]:
    return make_input(
        _small("fast", load=1.0, units=900),
        _small("cheap", load=0.3, units=600),
        _small("worse", load=0.9, units=500),
    )


def test_cheapest_fastest_and_frontier() -> None:
    report = compare(_three())
    assert (report["selected"], report["fastest"]) == ("cheap", "fast")
    assert report["pareto"] == ["fast", "cheap"]


def test_lower_power_alone_does_not_win() -> None:
    report = compare(
        make_input(_small("low-power", load=0.1, units=100), _small("busy", load=1.0, units=900))
    )
    watts = {run["candidate"]: run["average_watts"] for run in report["runs"]}
    assert watts["low-power"] < watts["busy"]
    assert report["selected"] == "busy"


def test_a_deadline_removes_the_slow_candidate() -> None:
    document = _three()
    document["workload"]["deadline_seconds"] = 3000
    report = compare(document)
    assert report["selected"] == report["fastest"] == "fast"
    slow = next(item for item in report["candidates"] if item["candidate"] == "cheap")
    assert slow["reasons"] == ["deadline-missed"] and slow["projected_cost"] is not None


def test_repeated_runs_give_bounds_and_one_run_does_not() -> None:
    one = compare(make_input(_small()))["candidates"][0]
    assert one["projected_cost_95"] is None
    many = compare(make_input(*(_small(units=units) for units in (590, 600, 610))))
    low, high = many["candidates"][0]["projected_seconds_95"]
    assert low < many["candidates"][0]["projected_seconds"] < high


def test_one_bad_run_rejects_the_candidate() -> None:
    bad = _small()
    bad["correctness"]["passed"] = False
    assert compare(make_input(_small(), bad))["selected"] is None


# Prices


def _tou(*prices: float) -> dict[str, Any]:
    hours = [f"2026-01-10T{hour:02d}:00:00Z" for hour in range(7, 7 + len(prices) + 1)]
    return {
        "id": "made-up-hours",
        "currency": "USD",
        "projection_starts": "2026-01-10T08:30:00Z",
        "intervals": [
            {"start": start, "end": end, "price_per_kwh": price}
            for start, end, price in zip(hours, hours[1:], prices, strict=False)
        ],
    }


def test_time_of_use_splits_measured_and_projected_energy() -> None:
    report = compare(make_input(_small(), tariff=_tou(0.1, 0.3, 0.5)))
    kilowatts = 1.36
    # Recorded from 07:55 to 08:05. Projected from 08:30 to 09:30.
    assert report["runs"][0]["measured_cost"] == pytest.approx(
        kilowatts * (5 / 60 * 0.1 + 5 / 60 * 0.3)
    )
    assert report["candidates"][0]["projected_cost"] == pytest.approx(
        kilowatts * (0.5 * 0.3 + 0.5 * 0.5)
    )


def test_a_period_without_a_price_is_an_error() -> None:
    with pytest.raises(EnergyError, match="does not cover"):
        compare(make_input(_small(), tariff=_tou(0.1, 0.3)))


def test_pue_scales_energy_and_cost() -> None:
    plain, scaled = compare(make_input(_small())), compare(make_input(_small(), pue=1.5))
    for field in ("projected_cost", "projected_kwh"):
        assert scaled["candidates"][0][field] == pytest.approx(
            1.5 * plain["candidates"][0][field], rel=1e-6
        )
    assert scaled["runs"][0]["energy_joules"] == plain["runs"][0]["energy_joules"]


@pytest.mark.parametrize("missing", ["currency", "projection_starts", "price_per_kwh"])
def test_no_price_is_guessed(missing: str) -> None:
    document = make_input(_small())
    del document["tariff"][missing]
    with pytest.raises(EnergyError, match="tariff"):
        compare(document)


# Safety and privacy


@pytest.mark.parametrize("key", ["core_clock_mhz", "power_limit_w", "fan_duty", "thermal_limit"])
def test_a_profile_cannot_change_hardware_settings(key: str) -> None:
    run = _small()
    run["candidate"]["profile"][key] = 1
    with pytest.raises(EnergyError, match="may not set"):
        compare(make_input(run))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("serial_number", "x"),
        ("meter_account", "x"),
        ("note", "10.0.0.7"),
        ("note", "aa:bb:cc:dd:ee:ff"),
        ("note", "fe80:0:0:0:1:2:3:4"),
        ("note", "GPU-0f0f0f0f-1111-2222-3333-444444444444"),
        ("note", "x" * 257),
    ],
)
def test_identifiers_are_refused(key: str, value: str) -> None:
    run = _small()
    run["environment"][key] = value
    with pytest.raises(EnergyError):
        compare(make_input(run))


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d.update(schema_version=2),
        lambda d: d.update(runs=[]),
        lambda d: d.update(runs=[1]),
        lambda d: d.update(pue=0.5),
        lambda d: d.update(policy={"nonsense": 1}),
        lambda d: d["runs"][0].update(providers=[1]),
        lambda d: d["runs"][0].update(events=[{"t_ns": 0, "kind": "surprise"}]),
        lambda d: d["runs"][0].update(completed_units=0),
        lambda d: d["runs"][0].update(utc_at_zero="2026-01-10T07:50:00"),
        lambda d: d["runs"][0]["samples"][0].pop("value"),
        lambda d: d["runs"][0]["samples"][0].update(value=None),
        lambda d: d["runs"][0]["samples"][0].update(value=float("nan")),
        lambda d: d["runs"][0]["samples"][0].update(value=True),
        lambda d: d["runs"][0]["samples"][0].update(unit="kW"),
        lambda d: d["runs"][0]["samples"][0].update(series="unknown/x"),
        lambda d: d["runs"][0]["phases"].reverse(),
        lambda d: d["runs"][0]["temperature_limits_c"].update({"pi/none": 80}),
    ],
)
def test_malformed_input_is_refused(change: Callable[[dict[str, Any]], object]) -> None:
    document = make_input(_small())
    change(document)
    with pytest.raises(EnergyError):
        compare(document)


# The report


def test_the_report_is_repeatable_and_checks_itself() -> None:
    document = _three()
    before = copy.deepcopy(document)
    report = compare(document)
    assert document == before
    assert canonical_json(report) == canonical_json(compare(document))
    verify(json.loads(canonical_json(report)))
    report["selected"] = "worse"
    with pytest.raises(EnergyError, match="do not follow"):
        verify(report)


def test_markdown_shows_the_same_results() -> None:
    report = compare(_three())
    text = markdown(report)
    assert "- Lowest cost: cheap\n" in text and "- Fastest: fast\n" in text
    assert report["fingerprint"] in text
    for item in report["candidates"]:
        assert f"{item['projected_cost']:,.6f}" in text
    blocked = _small()
    _set(blocked, "pdu/host", 500, None)
    assert "| unavailable | unavailable |" in markdown(compare(make_input(blocked)))


def test_the_published_example_is_current(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(FIXTURES / "input.json")]) == 0
    printed = capsys.readouterr().out
    assert printed == (FIXTURES / "report.json").read_text(encoding="utf-8")
    assert main([str(FIXTURES / "report.json"), "--verify", "--markdown"]) == 0
    assert capsys.readouterr().out.startswith("# Energy comparison\n")


def test_command_line_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "input.json"
    path.write_text(json.dumps(make_input(_small(drift=0.5))), encoding="utf-8")
    assert main([str(path)]) == 1
    path.write_text("[" * 100_000, encoding="utf-8")
    assert main([str(path)]) == 2
    assert main([str(tmp_path / "none")]) == 2
    assert "error:" in capsys.readouterr().err


# Meter files


def test_meter_csv_for_two_domains() -> None:
    samples = read_meter_csv("t_ns,host_w,expansion_w\n0,450,910.5\n1000,,900\n", "pdu")
    assert [(s["t_ns"], s["series"], s["value"]) for s in samples] == [
        (0, "pdu/host", 450.0),
        (0, "pdu/expansion", 910.5),
        (1000, "pdu/host", None),
        (1000, "pdu/expansion", 900.0),
    ]
    assert "reason" in samples[2]


def test_meter_csv_can_replace_the_simulated_meter() -> None:
    run = _small()
    others = [s for s in run["samples"] if not s["series"].startswith("pdu/")]
    log = "t_ns,system_w\n" + "".join(f"{t * SECOND},{1000}\n" for t in range(0, 901, 2))
    run["samples"] = sorted(others + read_meter_csv(log, "pdu"), key=lambda s: s["t_ns"])
    run["power"] = [{"series": "pdu/system", "domain": "system"}]
    result = compare(make_input(run))["runs"][0]
    assert result["authority"] == "whole-system-meter"
    assert result["energy_joules"] == pytest.approx(600_000)


@pytest.mark.parametrize(
    "text",
    ["", "t_ns,host_w\n0,1\n", "t_ns,system_w\n0,x\n", "t_ns,system_w\n0,nan\n",
     "t_ns,system_w\n0\n", "t_ns,system_w\n0,1,2\n"],
)  # fmt: skip
def test_bad_meter_files_are_refused(text: str) -> None:
    with pytest.raises(EnergyError):
        read_meter_csv(text, "pdu")
