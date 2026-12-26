<!--
SPDX-FileCopyrightText: Donovan Worrell
SPDX-License-Identifier: Apache-2.0
Catalyst-File-ID: urn:uuid:fb97dd16-4b29-47f2-acd6-8d6baf2aa2e3
-->

# Compatibility Policy

## Hard boundary: Kepler and modern CUDA

NVIDIA's CUDA architecture matrix lists Kepler compute capability 3.5/3.7 as supported through CUDA 11.x, with R470 as the final driver branch. The openCUDA Kepler backend therefore targets the final vendor-supported execution generation rather than attempting to coerce CUDA 12+ into compiling `sm_37`.

Reference: https://docs.nvidia.com/datacenter/tesla/drivers/latest/cuda-toolkit-driver-and-architecture-matrix.html

## What can be bridged

openCUDA can reasonably bridge:

1. Modern host applications to a legacy execution service.
2. Stable project-owned APIs to old CUDA libraries.
3. Source-level kernels that can still be compiled as `sm_37`.
4. Modern operations that can be lowered into Kepler-supported primitives.
5. Library functions that have mathematically equivalent legacy implementations.
6. Unsupported accelerator operations to CPU fallback when correctness is preserved and the user has not disabled fallback.

## What cannot be assumed

openCUDA must not assume that it can:

- execute cubins compiled only for modern GPU architectures;
- JIT arbitrary new PTX backwards to Kepler;
- reproduce tensor cores, BF16/FP8 hardware, or new synchronization semantics by changing a device ID;
- present eight independent K80 GPU memories as one physically coherent 96-GB VRAM space;
- make a legacy driver secure merely by wrapping it.

## Physical capability and openCUDA profiles

[ADR-0001](adr/ADR-0001-truthful-capability.md) sets this boundary:

| | Physical CUDA capability | openCUDA profile |
|---|---|---|
| Describes | What the GPU is | What openCUDA can offer on it |
| Source | The NVIDIA driver | A reviewed file in `config/capabilities/` |
| Example | `3.7` | `opencuda-kepler-sm37-draft` |
| May be changed by openCUDA | Never | Through review |

A profile gives each operation one of the four classes in the [architecture](ARCHITECTURE.md#5-capabilitylowering-layer). An operation that is not listed is `unsupported`. `lowerable` and `fallback` entries must say what they need to stay correct, and fallback also needs the caller's permission.

To try it on a mock K80, run:

```bash
python -m opencuda.capability python/tests/fixtures/capability/request.json \
  --profile config/capabilities/kepler-sm37.json
```

The command prints the decisions and exits with status 1, because the request includes operations that a K80 cannot provide.

## OpenCore/OCLP analogy

The project borrows the *method*, not implementation code, from OpenCore/OCLP:

- detect actual hardware;
- restore or substitute only missing functionality;
- avoid broad, unnecessary patching;
- retain native behavior where it exists;
- describe unsupported boundaries explicitly.

OCLP documents injected components, kernel patches, device properties, and on-disk restoration of graphics frameworks/drivers for older hardware. openCUDA applies the same compatibility discipline to a user-space compute stack.

Reference: https://github.com/dortania/OpenCore-Legacy-Patcher/blob/main/docs/PATCHEXPLAIN.md

## Compatibility report

A future `opencuda inspect` command should generate a machine-readable report containing:

- host OS/ISA;
- driver version;
- CUDA toolkit/runtime versions;
- visible GPUs and UUIDs;
- compute capabilities;
- memory per GPU;
- ECC mode and error counters when available;
- PCIe negotiated generation/width;
- NUMA affinity;
- P2P matrix;
- supported openCUDA operations and lowering paths.
