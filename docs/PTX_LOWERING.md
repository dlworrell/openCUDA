<!--
SPDX-FileCopyrightText: Donovan Worrell
SPDX-License-Identifier: Apache-2.0
Catalyst-File-ID: urn:uuid:66aeea6b-1f9b-4e01-b110-bc4f7c0ae89b
-->

# PTX lowering laboratory

This is a research tool for issues [#28](https://github.com/dlworrell/openCUDA/issues/28) and [#29](https://github.com/dlworrell/openCUDA/issues/29). It takes a small subset of PTX and either rewrites it for `sm_37` or says why it will not. It is not a runtime translator. **Translating arbitrary PTX 8.x to Kepler is not supported.**

```bash
python -m opencuda.ptx program.ptx --output kepler.ptx
```

The command prints a JSON report. It exits with 0 if the program was accepted, 1 if it was refused, and 2 if the file could not be read. Nothing is written when a program is refused.

## Two findings that change the original plan

Both come from NVIDIA's [PTX ISA reference](https://docs.nvidia.com/cuda/parallel-thread-execution/index.html), checked December 26, 2026.

1. **Kepler already has generic loads and stores.** PTX generic addressing and `cvta` need only `sm_20`. Discussion #14 suggested rewriting them to `.global`, but no rewrite is needed, and that one is wrong for shared and local pointers.
2. **Kepler already has `shfl.sync`.** It needs `sm_30`. Removing `.sync` is not needed either. The real difference is convergence: below `sm_70`, every thread named in the mask must reach the instruction together. `bar.sync` has the same rule for the whole warp.

## How a program is checked

The parser builds a structured module. It refuses syntax it does not know, so nothing passes through unread. The printer has one canonical form, and printing then parsing gives back the same module.

Each instruction must be on the reviewed `sm_37` list in `lowering.py` or match a transform below. Floating-point arithmetic, atomics, vector loads, function calls, and debug directives are not on the list yet, so programs that use them are refused.

| Transform | Applies when | Refused when |
|---|---|---|
| `retarget` | Every instruction is accepted | Anything else in the file is refused |
| `lop3-to-logic` | `lop3.b32` has a constant truth table from 0 to 255 | The table is a register, or the `BoolOp` form is used |
| `keep-converged` | `shfl.sync` with mask `0xffffffff`, or `bar.sync`, in straight-line code | There is a guard, or any earlier label, branch, `ret` or `exit` |
| `specialize-address` | One state space is proven on every path | See the next section |

The conditions are also in the code, in `REGISTRY`, and each report entry names its transform.

`keep-converged` applies to source for `sm_70` or newer. Code for older targets already has to meet the condition itself. A program that relies on threads of one warp making progress separately, such as one thread waiting in a loop for another, can hang on Kepler. The atomics and volatile accesses that such code needs are not on the list, so it is refused.

## Address spaces

A generic address points to global memory unless it falls in the shared, local, constant or parameter window. Leaving out the space on a load therefore does **not** mean global.

Every generic load or store gets one class:

| Class | Meaning | Proof |
|---|---|---|
| `proven-global`, `proven-shared`, `proven-local`, `proven-const` | One space on every path | `cvta.<space>` of an address, followed through moves, selects and merges |
| `runtime-discriminated` | A test at run time shows the space | The access is on the true side of an `isspacep` result, and neither register changed since |
| `ambiguous` | No proof | The default |

These stay `ambiguous`:

- a pointer passed to the kernel, even when it is marked `.ptr .global`, until `cvta.global` turns it into a generic address
- a pointer loaded from memory or built with logic operations
- a pointer that has different spaces on two paths
- a pointer with an offset, unless `--assume-in-bounds` is given

`--assume-in-bounds` states that pointer arithmetic never leaves the object, as C++ requires. Handwritten PTX might break this, so it is off by default and every access that depends on it says so.

By default the accesses are only classified. `--specialize-addresses` rewrites proven ones to `cvta.to.<space>` and a direct load or store. This can only make a program faster. It is never needed for compatibility.

## What has been checked

| Check | Result |
|---|---|
| All 256 `lop3` truth tables, on a CPU evaluator | Match the PTX definition |
| A pointer that may be shared or global | Ours gives the right value. The blind `.global` rewrite reads outside every buffer |
| Real `nvcc` 11.4 output, before and after lowering, one thread | Same results |
| All output assembled for `sm_37` with `ptxas` 11.4.152 | Accepted. The same `ptxas` rejects the original `lop3` |
| Running on a Tesla K80 | **Not done** |
| Comparing with a modern GPU | **Not done** |

To repeat the `ptxas` check, which needs CUDA 11.x but no GPU:

```bash
python tests/ptx/check_with_ptxas.py /path/to/cuda/bin/ptxas
```

The CPU evaluator runs one thread. It cannot check anything that depends on other threads, such as shuffles and barriers.

## Parser choice

| Option | Why not |
|---|---|
| Regular expressions over the text | Cannot follow registers or branches, and passes unknown syntax through |
| LLVM's NVPTX backend | It writes PTX but does not read it |
| A full PTX grammar in a parser generator | Adds a dependency for syntax the laboratory would refuse anyway |
| **A small handwritten parser** | **Chosen.** No dependencies, exact line numbers, and refuses by default |

## Recommendation

- Use the address classes from #29 as an analysis in #28. Do not rewrite generic addresses for compatibility.
- Add floating-point instructions one family at a time, with their rounding and flush rules.
- Do not connect this to a runtime until accepted output has matched a CPU reference on a K80.
