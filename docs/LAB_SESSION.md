<!--
SPDX-FileCopyrightText: Donovan Worrell
SPDX-License-Identifier: Apache-2.0
Catalyst-File-ID: urn:uuid:f6d8e2fe-f31b-476f-8869-331e355dcb8c
-->

# Lab session guide

This is the order for the work that needs the real machine: the DL380p Gen8, the Cubix enclosure and the four Tesla K80 boards. Everything here is still to do. No result in this repository comes from that machine yet.

Follow [Hardware execution security](HARDWARE_EXECUTION_SECURITY.md). Run reviewed commits only, by hand, from a clean checkout. Never register the machine as a runner for this public repository.

## Rules for every step

- Stop at the first failure. Later steps depend on earlier ones.
- Never put a compute load on a K80 without working, checked airflow. The boards have no fans of their own.
- Save output under a dated folder, with the commit, kernel, driver, compiler and toolkit versions.
- Remove serial numbers, UUIDs, IP and MAC addresses, and account names before you publish anything.
- Write "not measured" for anything you skipped. A guess is not a result.

## 1. Machine powered off

| Do | Record | For |
|---|---|---|
| Read the labels on the Cubix, its power supplies, host card and cables | Part numbers, revisions, ratings | [#32](https://github.com/dlworrell/openCUDA/issues/32), [#33](https://github.com/dlworrell/openCUDA/issues/33) |
| Photograph the boards and connectors, with serial numbers covered | Pictures and markings | [#32](https://github.com/dlworrell/openCUDA/issues/32) |
| Note the server's riser slots, network card and disk controller | Slot by slot list | [#36](https://github.com/dlworrell/openCUDA/issues/36) |
| When a K80 is open, map every thermal pad and measure its thickness | Pad map | [#38](https://github.com/dlworrell/openCUDA/issues/38) |

A K80 is rated at up to 300 W. Check the Cubix power supply rating and the limit for each slot against that before you plan a load on four boards.

## 2. Inventory, with no load

Start the server and capture what is installed:

```bash
./scripts/diagnose_kepler_host.sh | tee opencuda-host-diagnostic.txt
python3 scripts/opencuda_doctor.py > opencuda-doctor.json
```

The [live USB scanner](BOOTABLE_REFERENCE_HOST_SCAN.md) can collect the same facts without touching the installed disks. **Its load test comes later**, in step 6.

Also read the iLO 4, system ROM and Smart Array firmware versions, and compare them with [the HPE inventory](reference/HPE_DL380P_GEN8_ASSET_INVENTORY.md). Then answer the six questions in [Reference platform](REFERENCE_PLATFORM.md) that need no load. This covers the machine part of [#36](https://github.com/dlworrell/openCUDA/issues/36) and the chassis part of [#32](https://github.com/dlworrell/openCUDA/issues/32).

## 3. Cooling, on the bench

This is [#38](https://github.com/dlworrell/openCUDA/issues/38), and it blocks every step from 5 on. The controller design is in [dlworrell/fanpico](https://github.com/dlworrell/fanpico). It has not been built or measured.

1. Measure one fan alone: start-up current, running current, speed signal and control input.
2. Check each controller output and sensor with no K80 connected.
3. Cause each fault on purpose: unplug a sensor, short a sensor, stop a fan, reset the controller, and disconnect the supervising computer. The fans must go to full speed, or keep running where the design says so.
4. Fit one duct to one board and check for leaks around the heatsink.

Pass: every fault gives the safe result, with a written record.

## 4. Driver

This is [#34](https://github.com/dlworrell/openCUDA/issues/34). Start with kernel 6.12, the reference candidate. All four kernel lines already compile, so this step is about loading.

```bash
sh scripts/r470/fetch-upstream.sh
sh scripts/r470/apply-series.sh
CC=<the compiler that built the kernel> sh scripts/r470/build-modules.sh /usr/src/linux-headers-<release> build-records
```

Then work through [the R470 checklist](../tests/r470/REFERENCE_VALIDATION.md), up to device discovery and `nvidia-smi -q`. Keep the fans at full speed. An idle K80 still makes heat.

Pass: eight GK210 devices, each reported as compute capability 3.7, and no Xid or PCIe error in the kernel log.

## 5. Short checks, one GPU at a time

Watch the temperature the whole time. Stop if a fan fault appears, or if a temperature reaches the limit that you set in step 3.

1. Allocation, copies and one `sm_37` kernel on each GPU, from the R470 checklist.
2. Peer access for every ordered pair of GPUs, and copy speed in each direction. This feeds the route table in [Memory model](MEMORY_MODEL.md), [#31](https://github.com/dlworrell/openCUDA/issues/31).
3. The value of `CU_DEVICE_ATTRIBUTE_CONCURRENT_MANAGED_ACCESS`. The memory model predicts 0.
4. [The CUDA Graph programs](../tests/cuda_graph/README.md), once for each GPU, [#27](https://github.com/dlworrell/openCUDA/issues/27).
5. One program with and without [the driver probe](DRIVER_PROBE.md), [#30](https://github.com/dlworrell/openCUDA/issues/30). The output must be the same.

## 6. Sustained load and power

Only after steps 3 to 5 pass. This is the rest of [#38](https://github.com/dlworrell/openCUDA/issues/38) and the measured part of [#41](https://github.com/dlworrell/openCUDA/issues/41).

1. Load one board until its temperatures are flat, then add boards one at a time.
2. Put a wall meter on the server and on the Cubix. Without both, the energy report cannot give a cost.
3. Record idle, warm-up and the measured period on one clock, in [the energy record format](ENERGY_EVIDENCE.md).
4. Run the same work at least three times, so that the report can show a range.
5. Check ECC counters and the kernel log after each run.

## 7. After the session

- Update the R470 matrix, the graph capability report, the memory model table and the energy fixtures from the evidence.
- Change a claim only as far as the evidence goes. One good run on one GPU is one good run on one GPU.
- Open an issue for each failure, with its exact versions.
