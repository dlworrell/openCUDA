<!--
SPDX-FileCopyrightText: Donovan Worrell
SPDX-License-Identifier: Apache-2.0
Catalyst-File-ID: urn:uuid:9edb368a-b308-49d9-8592-76e5e0eb7809
-->

# CUDA Graph tests for the K80

These programs find out which CUDA Graph features work on the Tesla K80 with R470 and CUDA 11.x, for [issue #27](https://github.com/dlworrell/openCUDA/issues/27). **They have not been run on a K80 yet**, so nothing here says that a feature works. openCUDA will not emulate graphs unless these results show that something useful is missing.

What is known so far, from December 26, 2026: the program compiles for `sm_37` with CUDA 11.4 without warnings, and the R470 driver library exports the graph functions. Neither shows that the device accepts them.

## Run it

On the K80 machine, with CUDA 11.x and a compiler that it supports:

```bash
nvcc -std=c++14 -arch=sm_37 -o graph_probe tests/cuda_graph/graph_probe.cu
python3 tests/cuda_graph/run_graph_probe.py ./graph_probe --output graph-report.json
```

CUDA 11.4 failed here with the g++ 11 and 13 headers and worked with g++ 9. If the default compiler is too new, add `-ccbin g++-9`.

| Option | Default | Meaning |
|---|---:|---|
| `--device` | 0 | The GPU to test |
| `--attempts` | 20 | Separate processes for each feature |
| `--repeat` | 100 | Launches inside one process, for the features that repeat |
| `--timeout` | 60 | Seconds allowed for each process |

Run it once for each GPU with `--device`. The one exception is `one_graph_per_device`, which uses **every** visible GPU on every run, whatever `--device` says. To limit it, set `CUDA_VISIBLE_DEVICES`. Follow [the lab session guide](../../docs/LAB_SESSION.md) first, because cooling comes before any GPU load. Keep the report with the exact kernel, driver and toolkit versions.

## What it tests

Each feature does the same work with ordinary stream calls and as a graph, then compares every value. The steps give a different answer if they run in the wrong order. Each feature runs in its own process, 20 times unless you change `--attempts`, so a crash or a hang in one cannot hide another.

The features are creating and destroying a graph, kernel nodes, explicit dependencies, copies in three directions, memset, host functions, repeated launches, stream capture, events before and after a launch, child graphs, changed kernel arguments, event nodes (CUDA 11.1), memory nodes (CUDA 11.4), and a separate graph on each GPU.

## Reading the report

| Verdict | Meaning |
|---|---|
| `correct` | Every attempt matched the ordinary stream version |
| `incorrect` | It ran, and gave wrong values |
| `rejected` | A graph call returned an error. The report has the call and the code |
| `unavailable` | The toolkit is too old to have the feature |
| `inconclusive` | Something other than the graph call failed first |
| `crashed`, `timed-out` | The process did not finish |
| `unstable` | Attempts gave different results |

Only `correct` gives the recommendation `native`. Everything else says `needs-review`: a person decides between `lowerable` and `unsupported`, and records the restrictions.
