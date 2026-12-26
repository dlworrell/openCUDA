"""Energy evidence: turn recorded power and temperature samples into a comparison.

The input and the report are described in docs/ENERGY_EVIDENCE.md. This module
reads records only. It never changes a clock, a power limit or a fan, and it
refuses a run profile that tries to.

A missing reading stays missing. It is never treated as zero, and a run with a
gap has no energy total.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import re
import statistics
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

INPUT_SCHEMA = "opencuda.energy-input"
REPORT_SCHEMA = "opencuda.energy-report"
SCHEMA_VERSION = 1
JOULES_PER_KWH = 3_600_000.0
NANOSECONDS = 1_000_000_000
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

MAX_RUNS = 64
MAX_SAMPLES = 500_000
MAX_TEXT = 256
MAX_DEPTH = 12

WHOLE_SYSTEM = "whole-system-meter"
SUBSYSTEMS = "summed-subsystem-meters"
SERVER_PLUS_COMPONENTS = "server-meter-plus-components"
COMPONENTS = "component-estimate"
AUTHORITATIVE = (WHOLE_SYSTEM, SUBSYSTEMS)

PROVIDER_KINDS = frozenset({"wall-meter", "bmc", "component", "controller", "ambient"})
UNITS = frozenset({"W", "C", "rpm", "percent", "MHz", "bytes", "count", "state"})
PHASES = ("idle", "warmup", "recorded")
BLOCKING_EVENTS = frozenset(
    {
        "cancelled",
        "ecc-error",
        "fan-fault",
        "over-temperature",
        "power-throttle",
        "provider-changed",
        "sensor-fault",
        "thermal-throttle",
    }
)
POLICY_DEFAULTS: dict[str, float] = {
    "max_gap_seconds": 5.0,
    "steady_window_seconds": 300.0,
    "steady_max_slope_c_per_minute": 0.2,
    "steady_max_range_c": 3.0,
    "max_plausible_watts": 10_000.0,
}

_FORBIDDEN_PROFILE = re.compile(r"clock|power_?limit|thermal_?limit|temperature_?limit|fan", re.I)
_SENSITIVE_KEY = re.compile(
    r"serial|password|secret|token|credential|account|hostname|mac_address|ip_address|uuid", re.I
)
_SENSITIVE_TEXT = re.compile(
    r"\b(?:\d{1,3}\.){3}\d{1,3}\b"
    r"|\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b"
    r"|\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b"
    r"|(?:[0-9a-f]{1,4}:){4,7}[0-9a-f]{1,4}",
    re.I,
)
# Two-sided 95% Student t values for 1 to 30 degrees of freedom.
_T95 = (
    12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228,
    2.201, 2.179, 2.160, 2.145, 2.131, 2.120, 2.110, 2.101, 2.093, 2.086,
    2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042,
)  # fmt: skip


class EnergyError(ValueError):
    """The input does not follow the format."""


Point = tuple[int, float | None]


# Reading the input


def _need(mapping: Mapping[str, Any], key: str, kind: type | tuple[type, ...], where: str) -> Any:
    if not isinstance(mapping, Mapping):
        raise EnergyError(f"{where}: expected an object")
    value = mapping.get(key)
    if not isinstance(value, kind) or (isinstance(value, bool) and kind is not bool):
        raise EnergyError(f"{where}: '{key}' is missing or has the wrong type")
    return value


def _number(value: Any, where: str, *, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise EnergyError(f"{where}: expected a finite number")
    if minimum is not None and value < minimum:
        raise EnergyError(f"{where}: must be at least {minimum:g}")
    return float(value)


def _positive(value: Any, where: str) -> float:
    number = _number(value, where)
    if number <= 0:
        raise EnergyError(f"{where}: must be greater than zero")
    return number


def _utc(text: Any, where: str) -> int:
    """Nanoseconds since 1970, so that no later step rounds a time."""
    if not isinstance(text, str) or not text.endswith("Z"):
        raise EnergyError(f"{where}: expected a UTC time that ends in Z")
    try:
        moment = datetime.fromisoformat(text[:-1] + "+00:00")
        return (moment - _EPOCH) // timedelta(microseconds=1) * 1000
    except ValueError:
        raise EnergyError(f"{where}: not a valid time") from None


def _screen(value: Any, where: str = "input", depth: int = 0) -> None:
    """Refuse identifiers that must not enter evidence, and oversized values."""
    if depth > MAX_DEPTH:
        raise EnergyError(f"{where}: nested too deeply")
    if isinstance(value, str):
        if len(value) > MAX_TEXT:
            raise EnergyError(f"{where}: text is longer than {MAX_TEXT} characters")
        if _SENSITIVE_TEXT.search(value):
            raise EnergyError(f"{where}: looks like an address or hardware identifier")
    elif isinstance(value, Mapping):
        for key, item in value.items():
            if _SENSITIVE_KEY.search(str(key)):
                raise EnergyError(f"{where}: '{key}' must not be in evidence")
            _screen(item, f"{where}.{key}", depth + 1)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _screen(item, f"{where}[{index}]", depth + 1)
    elif isinstance(value, float) and not math.isfinite(value):
        raise EnergyError(f"{where}: not a finite number")


# Integration


def _between(before: tuple[int, float], after: tuple[int, float], moment: int) -> float:
    (t0, v0), (t1, v1) = before, after
    return v0 if t1 == t0 else v0 + (v1 - v0) * (moment - t0) / (t1 - t0)


def integrate(points: Sequence[Point], start: int, end: int, max_gap: int) -> float | None:
    """Watt samples to joules with the trapezoidal rule, or None if a part is missing.

    The value at an edge is interpolated from the samples on both sides of it.
    An unavailable sample counts as a gap from its last good neighbour to the next.
    """
    if end <= start:
        raise ValueError("the end must come after the start")
    parts: list[float] = []
    covered = start
    previous: tuple[int, float] | None = None
    broken = False
    for moment, value in points:
        if value is None:
            broken = True
            continue
        if previous is not None and not broken and moment > covered and previous[0] <= covered:
            if moment - previous[0] > max_gap:
                return None
            stop = min(moment, end)
            here = (moment, value)
            first = _between(previous, here, covered)
            last = _between(previous, here, stop)
            parts.append((first + last) / 2 * (stop - covered) / NANOSECONDS)
            covered = stop
            if covered >= end:
                return math.fsum(parts)
        previous, broken = (moment, value), False
        if moment > covered:
            return None
    return None


def _window(points: Sequence[Point], start: int, end: int) -> list[tuple[int, float]]:
    return [(t, v) for t, v in points if start <= t <= end and v is not None]


def _slope_per_minute(points: Sequence[tuple[int, float]]) -> float:
    minutes = [(t - points[0][0]) / NANOSECONDS / 60 for t, _ in points]
    return statistics.linear_regression(minutes, [v for _, v in points]).slope


# One run


@dataclass(frozen=True, slots=True)
class _Run:
    raw: Mapping[str, Any]
    where: str
    series: Mapping[str, list[Point]]
    units: Mapping[str, str]
    kinds: Mapping[str, str]
    phases: Mapping[str, tuple[int, int]]
    problems: tuple[str, ...]


def _read_run(raw: Any, where: str) -> _Run:
    if not isinstance(raw, Mapping):
        raise EnergyError(f"{where}: expected an object")
    candidate = _need(raw, "candidate", Mapping, where)
    _need(candidate, "id", str, f"{where}.candidate")
    profile = _need(candidate, "profile", Mapping, f"{where}.candidate")
    for key in profile:
        if _FORBIDDEN_PROFILE.search(str(key)):
            raise EnergyError(f"{where}: a profile may not set '{key}'")
    _need(raw, "environment", Mapping, where)
    _utc(raw.get("utc_at_zero"), f"{where}.utc_at_zero")
    _positive(raw.get("completed_units"), f"{where}.completed_units")
    _need(_need(raw, "correctness", Mapping, where), "passed", bool, f"{where}.correctness")

    kinds: dict[str, str] = {}
    for provider in _need(raw, "providers", list, where):
        name = _need(provider, "id", str, f"{where}.providers")
        _need(provider, "version", str, f"{where}.providers")
        kind = provider.get("kind")
        if kind not in PROVIDER_KINDS or name in kinds or "/" in name:
            raise EnergyError(f"{where}: provider '{name}' is repeated or has an unknown kind")
        kinds[name] = kind

    phases: dict[str, tuple[int, int]] = {}
    order = -1
    for phase in _need(raw, "phases", list, where):
        name = _need(phase, "name", str, f"{where}.phases")
        start = _need(phase, "start_ns", int, f"{where}.phases")
        end = _need(phase, "end_ns", int, f"{where}.phases")
        if name not in PHASES or name in phases or PHASES.index(name) < order or end <= start:
            raise EnergyError(f"{where}: phases must be idle, warmup, recorded, each once")
        if phases and start < max(stop for _, stop in phases.values()):
            raise EnergyError(f"{where}: phases overlap")
        order = PHASES.index(name)
        phases[name] = (start, end)
    if "recorded" not in phases:
        raise EnergyError(f"{where}: there is no recorded phase")

    problems: set[str] = set()
    series: dict[str, list[Point]] = {}
    units: dict[str, str] = {}
    clock: int | None = None
    for index, sample in enumerate(_need(raw, "samples", list, where)):
        spot = f"{where}.samples[{index}]"
        if not isinstance(sample, Mapping):
            raise EnergyError(f"{spot}: expected an object")
        moment = _need(sample, "t_ns", int, spot)
        name = _need(sample, "series", str, spot)
        unit = sample.get("unit")
        if name.partition("/")[0] not in kinds or "/" not in name:
            raise EnergyError(f"{spot}: a series is named provider/metric")
        if unit not in UNITS or units.setdefault(name, unit) != unit:
            raise EnergyError(f"{spot}: unknown or changing unit")
        if "value" not in sample:
            raise EnergyError(f"{spot}: write null for an unavailable value")
        value = sample["value"]
        if value is None:
            _need(sample, "reason", str, spot)
        else:
            value = _number(value, spot)
        points = series.setdefault(name, [])
        if (clock is not None and moment < clock) or (points and moment <= points[-1][0]):
            problems.add("clock-rollback")
        clock = moment
        points.append((moment, value))
    return _Run(raw, where, series, units, kinds, phases, tuple(sorted(problems)))


def _authority(run: _Run) -> tuple[str, list[str], list[str]]:
    """Work out the tier from the meters used. The input does not get to claim one."""
    domains: dict[str, str] = {}
    for meter in _need(run.raw, "power", list, run.where):
        name = _need(meter, "series", str, f"{run.where}.power")
        domain = _need(meter, "domain", str, f"{run.where}.power")
        if run.units.get(name) != "W":
            raise EnergyError(f"{run.where}: '{name}' has no power samples")
        if domain in domains or name in domains.values():
            raise EnergyError(f"{run.where}: '{domain}' or '{name}' would be counted twice")
        domains[domain] = name
    if not domains:
        raise EnergyError(f"{run.where}: no power series is declared")
    if "system" in domains and len(domains) > 1:
        raise EnergyError(f"{run.where}: a whole-system meter already covers the other domains")
    kinds = {domain: run.kinds[name.partition("/")[0]] for domain, name in domains.items()}
    if kinds == {"system": "wall-meter"}:
        tier = WHOLE_SYSTEM
    elif kinds == {"host": "wall-meter", "expansion": "wall-meter"}:
        tier = SUBSYSTEMS
    elif kinds.get("host") in ("wall-meter", "bmc"):
        tier = SERVER_PLUS_COMPONENTS
    else:
        tier = COMPONENTS
    return tier, sorted(domains), [domains[domain] for domain in sorted(domains)]


def _temperatures(
    run: _Run, policy: Mapping[str, float], start: int, end: int, problems: set[str]
) -> tuple[dict[str, Any], str]:
    limits = _need(run.raw, "temperature_limits_c", Mapping, run.where)
    unknown = set(limits) - {name for name, unit in run.units.items() if unit == "C"}
    if unknown:
        raise EnergyError(f"{run.where}: a limit names an unknown series: {min(unknown)}")
    window = int(policy["steady_window_seconds"] * NANOSECONDS)
    max_gap = int(policy["max_gap_seconds"] * NANOSECONDS)
    summary: dict[str, Any] = {}
    states: set[str] = set()
    for name in sorted(name for name, unit in run.units.items() if unit == "C"):
        points = _window(run.series[name], start, end)
        entry: dict[str, Any] = {"peak_c": None, "headroom_c": None, "slope_c_per_minute": None}
        limit = None
        if name in limits:
            limit = _number(limits[name], f"{run.where}.temperature_limits_c")
        else:
            problems.add("temperature-limit-missing")
        state = "unknown"
        if points:
            peak = max(value for _, value in points)
            entry["peak_c"] = round(peak, 3)
            if limit is not None:
                entry["headroom_c"] = round(limit - peak, 3)
                if peak >= limit:
                    problems.add("temperature-limit-reached")
            if any(not -40 <= value <= 150 for _, value in points):
                problems.add("implausible-value")
        complete = integrate(run.series[name], start, end, max_gap) is not None
        if not complete:
            problems.add("telemetry-incomplete")
        recent = [point for point in points if point[0] >= end - window]
        if complete and end - start >= window and len(recent) >= 3:
            slope = _slope_per_minute(recent)
            spread = max(value for _, value in recent) - min(value for _, value in recent)
            entry["slope_c_per_minute"] = round(slope, 6)
            steady = (
                abs(slope) <= policy["steady_max_slope_c_per_minute"]
                and spread <= policy["steady_max_range_c"]
            )
            state = "steady" if steady else "not-reached"
        entry["state"] = state
        states.add(state)
        summary[name] = entry
    if not states:
        problems.add("temperature-missing")
    overall = "unknown"
    if "not-reached" in states:
        overall = "not-reached"
    elif states == {"steady"}:
        overall = "steady"
    if overall != "steady":
        problems.add("steady-state-not-shown")
    return summary, overall


def _air_rise(run: _Run, start: int, end: int, max_gap: int) -> float | None:
    names = run.raw.get("air")
    if names is None:
        return None
    means = []
    for key in ("inlet", "exhaust"):
        name = _need(names, key, str, f"{run.where}.air")
        if run.units.get(name) != "C":
            raise EnergyError(f"{run.where}: '{name}' has no temperature samples")
        total = integrate(run.series[name], start, end, max_gap)
        if total is None:
            return None
        means.append(total / ((end - start) / NANOSECONDS))
    return round(means[1] - means[0], 3)


def _measure(run: _Run, policy: Mapping[str, float], tariff: _Tariff, pue: float) -> dict[str, Any]:
    problems = set(run.problems)
    tier, domains, names = _authority(run)
    if tier not in AUTHORITATIVE:
        problems.add("not-authoritative")
    start, end = run.phases["recorded"]
    seconds = (end - start) / NANOSECONDS
    max_gap = int(policy["max_gap_seconds"] * NANOSECONDS)

    def energy(first: int, last: int) -> float | None:
        parts = [integrate(run.series[name], first, last, max_gap) for name in names]
        if "clock-rollback" in problems or any(part is None for part in parts):
            return None
        return math.fsum(part for part in parts if part is not None)

    for name in names:
        for _, value in run.series[name]:
            if value is not None and not 0 <= value <= policy["max_plausible_watts"]:
                problems.add("implausible-value")
    joules = energy(start, end)
    if joules is None:
        problems.add("telemetry-incomplete")

    idle = None
    if "idle" in run.phases:
        idle_start, idle_end = run.phases["idle"]
        idle_joules = energy(idle_start, idle_end)
        if idle_joules is not None:
            idle = idle_joules / ((idle_end - idle_start) / NANOSECONDS)
    if idle is None:
        problems.add("idle-baseline-missing")

    temperatures, steady = _temperatures(run, policy, start, end, problems)
    events = []
    for event in _need(run.raw, "events", list, run.where):
        kind = _need(event, "kind", str, f"{run.where}.events")
        _need(event, "t_ns", int, f"{run.where}.events")
        if kind not in BLOCKING_EVENTS and kind != "note":
            raise EnergyError(f"{run.where}: unknown event '{kind}'")
        if kind != "note":
            problems.add(kind)
        events.append(kind)
    if not run.raw["correctness"]["passed"]:
        problems.add("incorrect-result")

    cost = None
    if joules is not None and tier in AUTHORITATIVE:
        zero = _utc(run.raw["utc_at_zero"], run.where)
        parts = []
        for first, last, price in tariff.pieces(zero + start, zero + end):
            piece = energy(first - zero, last - zero)
            assert piece is not None
            parts.append(piece / JOULES_PER_KWH * pue * price)
        cost = math.fsum(parts)

    # Peaks can be added only where every meter was read at the same moments.
    windows = [_window(run.series[name], start, end) for name in names]
    peak = None
    if joules is not None and len({tuple(t for t, _ in window) for window in windows}) == 1:
        sums = [math.fsum(value for _, value in row) for row in zip(*windows, strict=True)]
        peak = max(sums, default=None)
    units = float(run.raw["completed_units"])
    return {
        "candidate": run.raw["candidate"]["id"],
        "authority": tier,
        "coverage": domains,
        "duration_seconds": seconds,
        "completed_units": units,
        "energy_joules": joules,
        "energy_wh": None if joules is None else joules / 3600,
        "average_watts": None if joules is None else joules / seconds,
        "peak_watts": peak,
        "idle_watts": idle,
        "joules_per_unit": None if joules is None else joules / units,
        "units_per_joule": None if not joules else units / joules,
        "measured_cost": cost,
        "air_rise_c": _air_rise(run, start, end, max_gap),
        "temperatures": temperatures,
        "steady_state": steady,
        "events": sorted(events),
        "eligible": not problems,
        "reasons": sorted(problems),
    }


# Prices


@dataclass(frozen=True, slots=True)
class _Tariff:
    currency: str
    flat: float | None
    intervals: tuple[tuple[int, int, float], ...]
    starts: int

    def pieces(self, start: int, end: int) -> Iterator[tuple[int, int, float]]:
        """Split a period where the price changes. A period without a price is an error."""
        if self.flat is not None:
            yield start, end, self.flat
            return
        reached = start
        for first, last, price in self.intervals:
            if first <= reached < last:
                stop = min(last, end)
                yield reached, stop, price
                reached = stop
                if reached >= end:
                    return
        raise EnergyError("the tariff does not cover the whole period")


def _read_tariff(raw: Mapping[str, Any]) -> _Tariff:
    where = "tariff"
    _need(raw, "id", str, where)
    currency = _need(raw, "currency", str, where)
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise EnergyError("tariff: the currency is a three-letter code")
    starts = _utc(raw.get("projection_starts"), f"{where}.projection_starts")
    if ("price_per_kwh" in raw) == ("intervals" in raw):
        raise EnergyError("tariff: give either one price or a list of intervals")
    if "price_per_kwh" in raw:
        price = _number(raw["price_per_kwh"], f"{where}.price_per_kwh", minimum=0)
        return _Tariff(currency, price, (), starts)
    intervals: list[tuple[int, int, float]] = []
    for item in _need(raw, "intervals", list, where):
        first = _utc(_need(item, "start", str, where), where)
        last = _utc(_need(item, "end", str, where), where)
        if last <= first or (intervals and first < intervals[-1][1]):
            raise EnergyError("tariff: intervals must be in order and not overlap")
        price = _number(item.get("price_per_kwh"), where, minimum=0)
        intervals.append((first, last, price))
    return _Tariff(currency, None, tuple(intervals), starts)


# Comparison


def _bounds(values: Sequence[float]) -> list[float] | None:
    """The 95% range of the mean over repeated runs. One run has none."""
    if len(values) < 2:
        return None
    factor = _T95[min(len(values) - 1, len(_T95)) - 1]
    half = factor * statistics.stdev(values) / math.sqrt(len(values))
    middle = statistics.fmean(values)
    return [max(0.0, middle - half), middle + half]


def _project(
    name: str, runs: list[dict[str, Any]], tariff: _Tariff, pue: float, target: float, deadline: Any
) -> dict[str, Any]:
    reasons = sorted({reason for run in runs for reason in run["reasons"]})
    result: dict[str, Any] = {
        "candidate": name,
        "runs": len(runs),
        "projected_seconds": None,
        "projected_seconds_95": None,
        "projected_cost": None,
        "projected_cost_95": None,
        "projected_kwh": None,
        "units_per_currency": None,
    }
    if not reasons:
        seconds = [run["duration_seconds"] * target / run["completed_units"] for run in runs]
        kwh = [run["joules_per_unit"] * target / JOULES_PER_KWH * pue for run in runs]
        costs = []
        for duration, energy in zip(seconds, kwh, strict=True):
            length = max(1, round(duration * NANOSECONDS))
            pieces = tariff.pieces(tariff.starts, tariff.starts + length)
            costs.append(math.fsum(energy * (b - a) / length * price for a, b, price in pieces))
        cost = statistics.fmean(costs)
        result.update(
            projected_seconds=statistics.fmean(seconds),
            projected_seconds_95=_bounds(seconds),
            projected_cost=cost,
            projected_cost_95=_bounds(costs),
            projected_kwh=statistics.fmean(kwh),
            units_per_currency=target / cost if cost > 0 else None,
        )
        slowest = (result["projected_seconds_95"] or [0, result["projected_seconds"]])[1]
        if deadline is not None and slowest > deadline:
            reasons.append("deadline-missed")
    result["eligible"] = not reasons
    result["reasons"] = reasons
    return result


def _round(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 9)
    if isinstance(value, Mapping):
        return {key: _round(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_round(item) for item in value]
    return value


def canonical_json(document: Mapping[str, Any]) -> str:
    """The one spelling of a document that a fingerprint is taken from."""
    return json.dumps(
        document, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )


def _fingerprint(document: Mapping[str, Any]) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(document).encode("ascii")).hexdigest()


def compare(document: Mapping[str, Any]) -> dict[str, Any]:
    """Check an input document and build the report."""
    if not isinstance(document, Mapping):
        raise EnergyError("input: expected an object")
    if document.get("schema") != INPUT_SCHEMA or document.get("schema_version") != SCHEMA_VERSION:
        raise EnergyError(f"input: expected {INPUT_SCHEMA} version {SCHEMA_VERSION}")
    raw_runs = _need(document, "runs", list, "input")
    if not 0 < len(raw_runs) <= MAX_RUNS:
        raise EnergyError(f"input: give 1 to {MAX_RUNS} runs")
    total = sum(len(r["samples"]) for r in raw_runs if isinstance(r, Mapping) and "samples" in r
                and isinstance(r["samples"], list))  # fmt: skip
    if total > MAX_SAMPLES:
        raise EnergyError(f"input: more than {MAX_SAMPLES} samples")
    _screen(document)
    workload = _need(document, "workload", Mapping, "input")
    for key in ("id", "unit", "correctness_gate"):
        _need(workload, key, str, "workload")
    target = _positive(workload.get("target_units"), "workload.target_units")
    deadline = workload.get("deadline_seconds")
    if deadline is not None:
        deadline = _positive(deadline, "workload.deadline_seconds")
    pue = _number(document.get("pue", 1.0), "pue", minimum=1)
    tariff = _read_tariff(_need(document, "tariff", Mapping, "input"))
    given = document.get("policy", {})
    if not isinstance(given, Mapping) or set(given) - set(POLICY_DEFAULTS):
        raise EnergyError("policy: unknown setting")
    policy = POLICY_DEFAULTS | {key: _positive(value, "policy") for key, value in given.items()}

    runs = [_read_run(raw, f"runs[{index}]") for index, raw in enumerate(raw_runs)]
    measured = [_measure(run, policy, tariff, pue) for run in runs]
    groups: dict[str, list[dict[str, Any]]] = {}
    identities: dict[str, str] = {}
    for run, result in zip(runs, measured, strict=True):
        name = result["candidate"]
        identity = canonical_json(run.raw["candidate"])
        if identities.setdefault(name, identity) != identity:
            raise EnergyError(f"{run.where}: candidate '{name}' is described in two ways")
        groups.setdefault(name, []).append(result)
    settings = ("environment", "providers", "power")
    if len({canonical_json({k: run.raw[k] for k in settings}) for run in runs}) > 1:
        for result in measured:
            result["reasons"] = sorted({*result["reasons"], "environment-differs"})
            result["eligible"] = False
    candidates = [
        _project(name, groups[name], tariff, pue, target, deadline) for name in sorted(groups)
    ]
    # Round before choosing, so the choice can be checked from the report alone.
    candidates = _round(candidates)

    def rank(item: Mapping[str, Any], *fields: str) -> tuple[Any, ...]:
        return (*(item[name] for name in fields), item["candidate"])

    able = [item for item in candidates if item["eligible"]]
    cheapest = min(able, key=lambda c: rank(c, "projected_cost", "projected_seconds"), default=None)
    fastest = min(able, key=lambda c: rank(c, "projected_seconds", "projected_cost"), default=None)
    frontier = [
        item
        for item in sorted(able, key=lambda c: rank(c, "projected_seconds", "projected_cost"))
        if not any(
            other["projected_cost"] <= item["projected_cost"]
            and other["projected_seconds"] <= item["projected_seconds"]
            and (other["projected_cost"], other["projected_seconds"])
            != (item["projected_cost"], item["projected_seconds"])
            for other in able
        )
    ]
    report: dict[str, Any] = {
        "schema": REPORT_SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "integration": "trapezoidal",
        "policy": policy,
        "currency": tariff.currency,
        "pue": pue,
        "runs": _round(measured),
        "candidates": candidates,
        "selected": cheapest and cheapest["candidate"],
        "fastest": fastest and fastest["candidate"],
        "pareto": [item["candidate"] for item in frontier],
        "input": json.loads(canonical_json(document)),
    }
    report["fingerprint"] = _fingerprint(report)
    return report


def verify(report: Mapping[str, Any]) -> None:
    """Build the report again from the samples inside it, and compare."""
    if report.get("schema") != REPORT_SCHEMA or not isinstance(report.get("input"), Mapping):
        raise EnergyError("report: not an energy report")
    if canonical_json(compare(report["input"])) != canonical_json(report):
        raise EnergyError("report: the results do not follow from the recorded samples")


def _cell(value: Any, digits: int = 3) -> str:
    if value is None:
        return "unavailable"
    if isinstance(value, float):
        return f"{value:,.{digits}f}"
    return str(value).replace("|", "\\|").replace("\n", " ")


def markdown(report: Mapping[str, Any]) -> str:
    """A readable view of the report. The JSON stays the record."""
    workload = report["input"]["workload"]
    lines = [
        "# Energy comparison",
        "",
        f"- Workload: {_cell(workload['id'])}, {_cell(float(workload['target_units']), 0)} "
        f"{_cell(workload['unit'])}",
        f"- Lowest cost: {_cell(report['selected'] or 'none eligible')}",
        f"- Fastest: {_cell(report['fastest'] or 'none eligible')}",
        f"- Best trade-offs: {_cell(', '.join(report['pareto']) or 'none eligible')}",
        f"- PUE: {_cell(report['pue'])}",
        f"- Evidence: `{report['fingerprint']}`",
        "",
        f"| Candidate | Runs | Projected seconds | Projected kWh | Cost ({report['currency']}) "
        "| Eligible |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for item in report["candidates"]:
        eligible = "yes" if item["eligible"] else "no: " + ", ".join(item["reasons"])
        lines.append(
            f"| {_cell(item['candidate'])} | {item['runs']} | {_cell(item['projected_seconds'])} "
            f"| {_cell(item['projected_kwh'], 6)} | {_cell(item['projected_cost'], 6)} "
            f"| {eligible} |"
        )
    lines += [
        "",
        "| Run of | Meters | Joules | Average W | Idle W | Steady state |",
        "|---|---|---:|---:|---:|---|",
    ]
    for run in report["runs"]:
        lines.append(
            f"| {_cell(run['candidate'])} | {run['authority']} | {_cell(run['energy_joules'])} "
            f"| {_cell(run['average_watts'])} | {_cell(run['idle_watts'])} "
            f"| {run['steady_state']} |"
        )
    return "\n".join(lines) + "\n"


# Meter files


def read_meter_csv(text: str, provider: str) -> list[dict[str, Any]]:
    """Read an external meter's log: one whole-system column, or one per power domain.

    The columns are ``t_ns`` and either ``system_w`` or both ``host_w`` and
    ``expansion_w``. An empty cell is an unavailable reading.
    """
    reader = csv.DictReader(io.StringIO(text), strict=True)
    columns = tuple(reader.fieldnames or ())
    if columns not in (("t_ns", "system_w"), ("t_ns", "host_w", "expansion_w")):
        raise EnergyError("meter: expected t_ns,system_w or t_ns,host_w,expansion_w")
    samples: list[dict[str, Any]] = []
    for row in reader:
        where = f"meter line {reader.line_num}"
        if None in row or None in row.values():
            raise EnergyError(f"{where}: wrong number of cells")
        try:
            moment = int(row["t_ns"])
            values = {c: float(row[c]) if row[c].strip() else None for c in columns[1:]}
        except ValueError:
            raise EnergyError(f"{where}: not a number") from None
        for column, value in values.items():
            sample: dict[str, Any] = {
                "t_ns": moment,
                "series": f"{provider}/{column.removesuffix('_w')}",
                "unit": "W",
                "value": None if value is None else _number(value, where),
            }
            if value is None:
                sample["reason"] = "the meter gave no reading"
            samples.append(sample)
    return samples


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare recorded runs by energy cost.")
    parser.add_argument("input", type=Path, help="input document, or a report with --verify")
    parser.add_argument("--markdown", action="store_true", help="print Markdown instead of JSON")
    parser.add_argument("--verify", action="store_true", help="check an existing report")
    arguments = parser.parse_args(argv)
    try:
        document = json.loads(arguments.input.read_text(encoding="utf-8"))
        if arguments.verify:
            verify(document)
            report = document
        else:
            report = compare(document)
    except (OSError, RecursionError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    sys.stdout.write(markdown(report) if arguments.markdown else canonical_json(report) + "\n")
    return 0 if report["selected"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
