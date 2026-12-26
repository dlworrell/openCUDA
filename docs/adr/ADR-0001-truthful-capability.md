<!--
SPDX-FileCopyrightText: Donovan Worrell
SPDX-License-Identifier: Apache-2.0
Catalyst-File-ID: urn:uuid:0171c3b8-f583-44f8-a850-46005d095f41
-->

# ADR-0001: Truthful capability and explicit lowering

Status: Accepted when the Project Owner merges it
Date: 2026-12-26
Issue: [#26](https://github.com/dlworrell/openCUDA/issues/26)
Provenance: [Discussion #14](https://github.com/dlworrell/openCUDA/discussions/14)

## Context

Discussion #14 collected ideas for running newer CUDA software on a Tesla K80,
including reporting a newer GPU, rewriting PTX, and imitating Unified Memory.
Each can get past an API check and still compute the wrong answer. Issue #26
proposed five rules that keep compatibility claims tied to shown behavior.

## Decision

1. **Report the real hardware.** openCUDA reports the physical GPU generation
   and compute capability. It does not present Kepler as a newer CUDA device.
   A project-owned profile may list what openCUDA can offer. It has its own
   name, and never replaces the CUDA compute capability.
2. **Do not promise modern binaries.** openCUDA makes no claim to run CUDA 12 or
   13 cubins or SASS, or to translate arbitrary PTX backwards.
3. **Decide per operation.** Each request is `native`, `lowerable`, `fallback` or
   `unsupported`. Native is preferred. Lowering needs stated conditions and
   tests. Fallback needs the caller's permission. Everything else is refused
   with a reason.
4. **Keep memories separate.** Each GK210 is its own device and memory domain.
   A K80 board, or a chassis of them, is never reported as one memory space.
5. **Interposition is a diagnostic.** Intercepting the CUDA Driver API may be
   used to trace and probe. The project's own ABI and execution service remain
   the architecture.

Reporting a false compute capability is prohibited by default. A research
experiment may do it only if it is narrowly scoped, isolated from normal builds,
and documents why it is safe. That exception needs its own ADR.

A PTX transformation may enter production only with written conditions,
examples it must refuse, and a CPU or native reference that shows the results
match.

## Alternatives considered

- **Report a newer GPU and fix what breaks.** Rejected. Callers would choose
  code paths the hardware cannot run, and some failures would be silent.
- **Intercept the whole CUDA driver as the main design.** Rejected. It ties the
  project to an ABI it does not control.
- **Decide per device instead of per operation.** Rejected. It hides which
  operations are native and which are replaced.

## Consequences

- [`python/opencuda/capability.py`](../../python/opencuda/capability.py) implements
  rules 1 and 3 on a mock device. The profile in
  [`config/capabilities/`](../../config/capabilities/kepler-sm37.json) is a draft
  based on NVIDIA's documentation. It is not hardware evidence.
- [PTX lowering](../PTX_LOWERING.md), the [memory model](../MEMORY_MODEL.md) and
  the [driver probe](../DRIVER_PROBE.md) follow these rules.
- Discussion #14 stays the record of where the ideas came from. It is not
  accepted architecture.
- Results from issues #27 to #31 become implementation work only when their
  evidence supports it.
