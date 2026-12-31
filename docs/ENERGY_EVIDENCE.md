<!--
SPDX-FileCopyrightText: Donovan Worrell
SPDX-License-Identifier: Apache-2.0
Catalyst-File-ID: urn:uuid:9e3bc42a-06a4-4c62-9e09-b06b0c8bfd0c
-->

# Energy evidence

This is the record format and calculator for [issue #41](https://github.com/dlworrell/openCUDA/issues/41). It takes recorded power and temperature samples from finished runs, checks them, and reports the cheapest run, the fastest run and the best trade-offs. It reads files only. It never changes a clock, a power limit or a fan.

No measurement of the real machine exists yet. The example and tests use made-up numbers.

```bash
python -m opencuda.energy input.json > report.json
python -m opencuda.energy report.json --verify --markdown
```

The exit code is 0 if a run was selected, 1 if none was eligible, and 2 if the file was refused. `--verify` calculates the whole report again from the samples inside it.

There is a small [input](../python/tests/fixtures/energy/input.json) and its [report](../python/tests/fixtures/energy/report.json).

## Input

`schema` is `opencuda.energy-input` and `schema_version` is 1. A change that could break a reader gets a new version number.

| Field | Contents |
|---|---|
| `workload` | `id`, `unit`, `target_units` to project to, `correctness_gate` in words, and an optional `deadline_seconds` |
| `tariff` | `id`, `currency`, `projection_starts`, and either `price_per_kwh` or `intervals` with `start`, `end` and `price_per_kwh` |
| `pue` | Optional building overhead, 1.0 if left out |
| `policy` | Optional changes to the limits below |
| `runs` | 1 to 64 runs. Repeats of one candidate have the same `candidate` |

Each run has:

| Field | Contents |
|---|---|
| `candidate` | `id`, `profile` with the settings used, and anything that identifies the executable, such as a checksum |
| `environment` | Hardware and software conditions. It must match in every run being compared |
| `utc_at_zero` | The UTC time when the shared clock read zero |
| `providers` | `id`, `version` and `kind`: `wall-meter`, `bmc`, `component`, `controller` or `ambient` |
| `phases` | `idle`, `warmup` and `recorded`, with `start_ns` and `end_ns` |
| `samples` | `t_ns`, `series` as `provider/metric`, `unit` and `value`, in time order, on one steady clock |
| `power` | Which series count toward the total, and the `domain` each one covers |
| `temperature_limits_c` | One limit for every temperature series |
| `air` | Optional `inlet` and `exhaust` series |
| `events` | `t_ns` and `kind`, such as `thermal-throttle`, `fan-fault`, `cancelled` or `note` |
| `correctness` | `passed`, true or false |
| `completed_units` | Work finished in the recorded phase |

An unavailable reading is `null` with a `reason`. It is never left out or written as zero.

An external meter's CSV log can be read with `read_meter_csv`. Its columns are `t_ns,system_w`, or `t_ns,host_w,expansion_w` for separate meters on the server and the Cubix.

## Who measured it

The calculator works out the tier from the meters. The input cannot claim one.

| Tier | Meters | Has a cost |
|---|---|---|
| `whole-system-meter` | One wall meter for `system` | Yes |
| `summed-subsystem-meters` | Wall meters for `host` and `expansion` | Yes |
| `server-meter-plus-components` | A host meter, and perhaps component readings | No |
| `component-estimate` | Component readings only | No |

The last two still report energy, but cannot be selected. They miss the losses in the Cubix power supplies and fans. A domain or series that would be counted twice is refused.

## Calculation

- **Energy** uses the trapezoidal rule on each power series. Values at the edges of a phase are interpolated. If any part has no reading, or two readings are further apart than the limit, there is no total.
- **Cost** is energy times PUE times the price that applied in each interval. A period without a price is an error.
- **Projection** scales the energy and time per unit to `target_units`, starting at `projection_starts`. With repeated runs it adds a 95% range for the mean. With one run it says there is no range.
- **Steady state** needs every temperature to be nearly flat over the last part of the recorded phase. A run that is still warming up is not projected.

| Setting | Default |
|---|---:|
| `max_gap_seconds` | 5 |
| `steady_window_seconds` | 300 |
| `steady_max_slope_c_per_minute` | 0.2 |
| `steady_max_range_c` | 3 |
| `max_plausible_watts` | 10,000 |

These defaults are starting points, chosen without measurements. Check them against the first real runs. The report always includes the values used.

## What makes a run ineligible

The report gives every reason that applies: `cancelled`, `clock-rollback`, `ecc-error`, `environment-differs`, `fan-fault`, `idle-baseline-missing`, `implausible-value`, `incorrect-result`, `not-authoritative`, `over-temperature`, `power-throttle`, `provider-changed`, `sensor-fault`, `steady-state-not-shown`, `telemetry-incomplete`, `temperature-limit-missing`, `temperature-limit-reached`, `temperature-missing` and `thermal-throttle`. A candidate can also have `deadline-missed`.

If one run of a candidate is ineligible, the candidate is. Its samples and results stay in the report.

## Report

`schema` is `opencuda.energy-report`. It is one line of JSON with sorted keys and no spaces. `fingerprint` is `sha256:` followed by the lowercase hexadecimal SHA-256 of that line without the `fingerprint` field and the final newline. It holds the whole input, one result per run, one per candidate, and `selected`, `fastest` and `pareto`. Results are rounded to nine decimal places. The Markdown is made from the JSON.

## For Catalyst EVO

EVO can read either document. Suggested use:

1. Check `schema` and `schema_version`. Refuse a version it does not know.
2. Match `candidates[].candidate` to its own candidate.
3. Use `eligible` and `reasons` as they are. A missing number is `null`, never zero.
4. Rank by its own rules. `selected` is openCUDA's lowest-cost choice, not a ranking that EVO must follow.

## Safety and privacy

- A `profile` that names a clock, a power or thermal limit, or a fan is refused.
- Text that looks like an IP address, MAC address or UUID is refused, and so are fields named for serial numbers, accounts or passwords. This is a safety net, so still read the evidence before you publish it.
- Text is limited to 256 characters and an input to 500,000 samples.
- The fan controller from [issue #38](https://github.com/dlworrell/openCUDA/issues/38) works without this program, and nothing here can override it.

## Still open

- Recorders on the live USB that write synchronized iLO, Intel, NVIDIA and fan-controller samples in this format.
- A real wall meter on each power supply domain, and the first real runs. See [the lab session guide](LAB_SESSION.md).
- EVO's own reader.
