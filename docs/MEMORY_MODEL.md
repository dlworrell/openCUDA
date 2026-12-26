<!--
SPDX-FileCopyrightText: Donovan Worrell
SPDX-License-Identifier: Apache-2.0
Catalyst-File-ID: urn:uuid:68eb9c74-ff02-4926-9647-07bbc06c21ba
-->

# Memory model

This document says which copy of a buffer is current, who may use it, and how data moves. It answers the design part of [issue #31](https://github.com/dlworrell/openCUDA/issues/31). [`python/opencuda/memory_model.py`](../python/opencuda/memory_model.py) is an executable version of the rules. It runs on host memory only and is tested against a plain host reference. Measurements on the K80 machine are still open.

Two rules come before the rest:

- Each GK210 has its own 12 GB. Several of them are never reported as one memory.
- Nothing moves on its own. A convenience function may do several steps, but each step is one of those below.

## Memory kinds

| Kind | Owner and lifetime | Who can use it | Limit |
|---|---|---|---|
| Pageable host | The buffer, until released | CPU | Host memory |
| Pinned host | The buffer or the staging pool | CPU, and GPUs by explicit copy | A fixed pool, because pinning too much slows the host |
| Device | The buffer, on one named GPU | Kernels on that GPU | That GPU's free memory |
| Peer-accessible device | Same as device | Another GPU, by copy, if that direction was measured | Same as device |
| Replicated | One buffer with several copies | Many readers, or one writer | Each copy counts in full |
| Tiled | One allocation per tile | The tile's own GPU | The sum is a list of tiles, not an address range |

## States

Each copy is in one state. Several copies may be valid at once. At most one can be writing, and then no other is valid.

| State | Can be read | Can be written |
|---|---|---|
| Stale | No | Only if the whole buffer is overwritten |
| Pending | No | No |
| Valid | Yes, by many | Yes, if nothing else is using any copy |
| Writing | No | By the one writer |

| Step | Needs | This copy | Other copies |
|---|---|---|---|
| Place storage | Free space | Stale | No change |
| Begin transfer | A valid source, target idle | Pending | The source is held as a reader |
| Observe transfer finished | The event | Valid | The source is let go |
| Transfer failed | The event | Stale | The source stays valid |
| Begin write | Every copy idle | Writing | Stale |
| End write | The writer | Valid | Stale |
| Write failed | The writer | Stale | Stale, so the contents are lost |
| Release storage | Copy idle | Gone | Dropping the only valid copy must be asked for |

Other copies become stale when a write **begins**. If they stayed valid until it ended, a reader could mix old and new data. The cost is that a failed write loses the buffer. Work that must survive a failure should write to a second buffer.

## Moving data

| From and to | Route |
|---|---|
| Pageable and pinned | Host copy |
| Pinned and device | Direct copy |
| Pageable and device | Through pinned staging |
| Device to device, that direction measured | Peer copy |
| Device to device, otherwise | Through pinned staging |

The shortest route wins, then the fastest measured one. A peer route is used only if a measurement for that exact direction exists. Two GPUs on one K80 board get no special treatment.

Staging takes space from the pinned pool in chunks. If the pool is full, the transfer fails before anything changes.

## Events

A transfer or kernel is asynchronous. Starting it proves nothing about its result. Its output may be read only after the event has been observed as finished, in the thread that will read it. Until then the target is pending, the source cannot be written, and neither can be released.

## Failure and CPU fallback

- **No room:** the request fails with an out-of-memory error. It is never moved to host memory or another GPU silently. The scheduler may then choose something else, and should say so.
- **CPU fallback:** the CPU may run the operation only after the kernel's event has finished and a host copy has been brought up to date. If the CPU writes, the GPU copies become stale, and need a transfer before the next kernel.

## CUDA managed memory on Kepler

This is a separate feature of NVIDIA's driver. openCUDA does not build on it.

Kepler GPUs do not have the page-fault hardware, so `CU_DEVICE_ATTRIBUTE_CONCURRENT_MANAGED_ACCESS` is expected to be 0. The table below follows NVIDIA's CUDA 11.4 header text for devices with that value. **It has not been tested on the K80s**, so it is a prediction, not a compatibility claim.

| Behavior | Class | Why |
|---|---|---|
| Allocate managed memory on one GPU | Usable with restrictions | The CPU must not touch it while a kernel runs |
| Several GPUs, all with peer access | Usable with restrictions | It lives on the GPU that was active at allocation. The others read it over PCIe, and it does not migrate between them |
| Several GPUs, some without peer access | Replaceable with explicit transfers | On Linux the driver moves it all to host memory, and creating a context can then fail |
| `cudaMemPrefetchAsync` and similar hints | Replaceable with explicit transfers | They need concurrent managed access |
| More managed memory than the GPU has | Not reproducible correctly | Needs eviction by page fault |
| CPU and GPU using it at the same time | Not reproducible correctly | Needs hardware coherence |
| GPU reading ordinary `malloc` memory | Not reproducible correctly | Needs pageable memory access |

## Requirements for the C ABI

1. A buffer handle is opaque. It is not a pointer and never holds a `CUdeviceptr`.
2. A handle carries a generation number, so using it after release is an error and not a crash.
3. Size and domain are explicit in every call. There is no "current device".
4. An access is opened and closed. The address is valid only in between, and only in the process that owns the backend.
5. Starting work returns an event. The library never waits unless the caller asks.
6. State, free space and route can be queried, so a caller can see what a convenience call did.

## Recommendation for the execution service

Give the service the steps in the table above as its only memory operations: create, place, transfer, begin and end access, evict, destroy. It should own the CUDA contexts, the pinned pool and the measured peer table. Clients share bulk data through host shared memory and never see device addresses. If a client disappears, the service waits for that client's events, then releases its buffers.

Automatic placement can come later, as a policy that calls these same steps.

## Still open, and needs the K80 machine

- Read `CONCURRENT_MANAGED_ACCESS` and confirm or correct the managed-memory table.
- Measure pageable, pinned, staged and peer copies in each direction between all visible GPUs.
- Keep long-lived buffers on every GPU at once, and force an allocation failure.
- Check that this model's event rules match what the hardware does.

[The lab session guide](LAB_SESSION.md) lists these with the other hardware work.
