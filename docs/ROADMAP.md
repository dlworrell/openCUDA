<!--
SPDX-FileCopyrightText: Donovan Worrell
SPDX-License-Identifier: Apache-2.0
Catalyst-File-ID: urn:uuid:a5f9ed5b-56fa-4799-99d8-068cace06063
-->

# Roadmap

## Build on what already works

Other projects already run on Kepler cards. Checked December 24, 2026; speeds and test results are the authors' own.

| Project | What it shows | License |
|---|---|---|
| [llama.cpp-kepler](https://github.com/cbwinslow/llama.cpp-kepler), from [legacy-cuda](https://github.com/larfus303/legacy-cuda) | Patches that run llama.cpp v1.2.0 on K80 and K40 cards and pass its operation tests | MIT |
| [Moltra](https://github.com/dcherrera/Moltra) | One model split across the four GPUs of two K80 boards | AGPL-3.0 |
| [Pytorch-for-Kepler](https://github.com/xiaoran007/Pytorch-for-Kepler) and [vllm37](https://github.com/dogkeeper886/vllm37/pull/88) | PyTorch built from source for `sm_37`, up to 2.4.1 in vllm37 | Check before use |

So openCUDA uses these to test hardware and as a baseline, and does not rebuild them. Its own work is what they do not offer: a stable interface for general programs, and placing work across eight GPUs using the real PCIe and NUMA layout. Do not copy AGPL-3.0 code into this Apache-2.0 repository.

## Phase 0 — Bootstrap

- [x] Cross-platform C17/C++20 build.
- [x] Python package skeleton and tests.
- [x] Linux/macOS/Windows assembly abstraction with portable fallback.
- [x] Optional CUDA 11.x `sm_37` compile boundary.
- [x] Cross-platform portable CI.
- [x] Initial compatibility and reference-platform documentation.

## Phase 1 — Hardware discovery

First, prove the cards with software that already works. Follow [Hardware execution security](HARDWARE_EXECUTION_SECURITY.md); it applies to other projects' code too. The order of work is in the [lab session guide](LAB_SESSION.md).

- [ ] Finish the cooling and power checks before any load (#38, #41).
- [ ] Review and pin the llama.cpp commit and the Kepler patches.
- [ ] Run its operation tests and one small model on a single GPU, then on each of the eight in turn.
- [ ] Run one model across all eight GPUs.
- [ ] Record correctness, speed, temperature and power as the baseline.

Then build discovery:

- [ ] Stable device descriptor ABI.
- [ ] CUDA Driver API backend for GPU discovery.
- [ ] GPU UUID and PCI bus identity mapping.
- [ ] NUMA/PCIe topology collector.
- [ ] Negotiated PCIe generation/width capture.
- [ ] ECC state/error telemetry.
- [ ] P2P capability and benchmark matrix.

## Phase 2 — Legacy execution service

- [ ] Long-lived daemon owning CUDA 11.x contexts.
- [ ] Versioned command protocol.
- [ ] Shared-memory bulk transport.
- [ ] Pinned-memory staging pool.
- [ ] Stream/event abstraction.
- [ ] Stable opaque device/memory/job handles.
- [ ] Clean shutdown/recovery semantics.

## Phase 3 — Scheduler

This is the main thing openCUDA can add. It needs the discovery and execution service from Phases 1 and 2.

- [ ] NUMA-aware worker placement.
- [ ] Per-GPU memory accounting.
- [ ] Coarse-grained queue across eight K80 devices.
- [ ] P2P-aware transfer planning.
- [ ] Local reduction primitives.
- [ ] Logical multi-device arrays that preserve physical-memory truth.
- [ ] Comparison with the Phase 1 baseline, showing where openCUDA is faster, slower or no different.

## Phase 4 — Numerical libraries

- [ ] cuBLAS compatibility wrapper.
- [ ] cuFFT compatibility wrapper.
- [ ] cuRAND compatibility wrapper.
- [ ] sparse-library evaluation.
- [ ] project-owned kernels for operations missing from the legacy libraries.
- [ ] deterministic correctness tests versus CPU reference implementations.

## Phase 5 — Compiler/lowering work

- [ ] Define a small versioned operation IR.
- [ ] Source-level `sm_37` build helper.
- [ ] Capability database. Started: a Kepler profile from published documents, with no device results yet.
- [x] Native/lowerable/fallback/unsupported classification. See [ADR-0001](adr/ADR-0001-truthful-capability.md).
- [ ] Replacement-kernel registry.
- [ ] Compatibility reports emitted during build and at runtime.

## Phase 6 — Python and scientific front ends

- [ ] Native Python extension or FFI layer over the C ABI.
- [ ] NumPy interoperability.
- [ ] asynchronous job API.
- [ ] memoryview/buffer-protocol support where safe.

## Phase 7 — PyTorch `kepler:` backend research

PyTorch 2.4.1 has already been built for `sm_37`, so a separate backend has to earn its place.

- [ ] Run an existing Kepler build of PyTorch on the reference platform and record what works.
- [ ] Decide whether openCUDA still needs its own backend, and write down why. One reason could be PyTorch releases that can no longer be built with CUDA 11.x.

Only if the answer is yes:

- [ ] Minimal `PrivateUse1` registration proof of concept.
- [ ] device guard, storage, stream, event, and generator integration.
- [ ] initial tensor allocation/copy operators.
- [ ] basic elementwise operators.
- [ ] matrix multiplication via legacy cuBLAS.
- [ ] explicit CPU fallback policy.
- [ ] autograd coverage for supported operators.

## Phase 8 — General legacy CUDA framework

- [ ] Abstract architecture profiles beyond Kepler.
- [ ] Maxwell profile.
- [ ] Pascal profile.
- [ ] per-generation toolkit/driver containment.
- [ ] compatibility-matrix generation and automated regression testing.
