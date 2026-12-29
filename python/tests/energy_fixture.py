"""A simulated reference machine for the energy tests. Every number is made up."""

from __future__ import annotations

import math
from typing import Any

SECOND = 1_000_000_000
IDLE, WARMUP, RECORDED = (0, 60), (60, 300), (300, 900)

COMPONENTS = {
    "pcm/cpu0_package": 55.0,
    "pcm/cpu1_package": 52.0,
    "nvml/quadro6000": 60.0,
    "phi/5110p": 110.0,
    **{f"nvml/k80_{number}": 105.0 + number for number in range(6)},
}
TEMPERATURES = {
    "pi/inlet": 22.0,
    "pi/exhaust": 41.0,
    "pcm/cpu0": 58.0,
    "pcm/cpu1": 57.0,
    "nvml/quadro6000_temp": 66.0,
    "phi/5110p_temp": 63.0,
    **{f"nvml/k80_{number}_temp": 70.0 + number / 2 for number in range(6)},
}
PROVIDERS = [
    {"id": "pdu", "kind": "wall-meter", "version": "simulated-1"},
    {"id": "ilo", "kind": "bmc", "version": "simulated-1"},
    {"id": "pcm", "kind": "component", "version": "simulated-1"},
    {"id": "nvml", "kind": "component", "version": "simulated-1"},
    {"id": "phi", "kind": "component", "version": "simulated-1"},
    {"id": "pi", "kind": "controller", "version": "simulated-1"},
]


def make_run(
    name: str = "all-gpus",
    *,
    load: float = 1.0,
    units: float = 600.0,
    drift: float = 0.0,
    period: int = 2,
    full: bool = True,
) -> dict[str, Any]:
    """``load`` scales the power above idle. ``drift`` is degrees C per minute."""
    samples: list[dict[str, Any]] = []

    def add(second: int, series: str, unit: str, value: float) -> None:
        samples.append(
            {"t_ns": second * SECOND, "series": series, "unit": unit, "value": round(value, 3)}
        )

    for second in range(0, RECORDED[1] + 1, period):
        busy = load if second >= IDLE[1] else 0.0
        heat = 1 - math.exp(-max(0, second - IDLE[1]) / 45) if busy else 0.0
        climb = drift * max(0, second - RECORDED[0]) / 60
        add(second, "pdu/host", "W", 190 + 260 * busy)
        add(second, "pdu/expansion", "W", 210 + 700 * busy)
        for series, value in TEMPERATURES.items():
            if full or series.startswith(("pi/", "nvml/k80_0")):
                add(second, series, "C", 24 + (value - 24) * heat + climb)
        if full:
            add(second, "ilo/server_input", "W", 185 + 255 * busy)
            add(second, "pi/fan_tach", "rpm", 5200)
            for series, value in COMPONENTS.items():
                add(second, series, "W", 15 + (value - 15) * busy)
    return {
        "candidate": {"id": name, "profile": {"gpu_count": 6, "batch": 32}},
        "environment": {"machine": "simulated-reference-node", "driver": "470-series"},
        "utc_at_zero": "2026-01-10T07:50:00Z",
        "providers": [dict(p) for p in PROVIDERS if full or p["id"] in ("pdu", "nvml", "pi")],
        "phases": [
            {"name": label, "start_ns": start * SECOND, "end_ns": end * SECOND}
            for label, (start, end) in (("idle", IDLE), ("warmup", WARMUP), ("recorded", RECORDED))
        ],
        "power": [
            {"series": "pdu/host", "domain": "host"},
            {"series": "pdu/expansion", "domain": "expansion"},
        ],
        "air": {"inlet": "pi/inlet", "exhaust": "pi/exhaust"},
        "temperature_limits_c": {
            series: 85.0
            for series in TEMPERATURES
            if full or series.startswith(("pi/", "nvml/k80_0"))
        },
        "events": [],
        "correctness": {"passed": True},
        "completed_units": units,
        "samples": samples,
    }


def make_input(*runs: dict[str, Any], **changes: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "schema": "opencuda.energy-input",
        "schema_version": 1,
        "workload": {
            "id": "simulated-solve",
            "unit": "steps",
            "target_units": 3600,
            "correctness_gate": "matches the CPU reference",
        },
        "tariff": {
            "id": "made-up-rate",
            "currency": "USD",
            "price_per_kwh": 0.2,
            "projection_starts": "2026-01-10T08:00:00Z",
        },
        "pue": 1.0,
        "runs": list(runs) or [make_run()],
    }
    return {**document, **changes}
