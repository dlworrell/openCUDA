# R470 compatibility status

This file records openCUDA's own validation state. Upstream patch availability does not imply openCUDA support.

| Kernel line | Patch source | Apply status | Build status | K80 runtime status | openCUDA tier |
|---|---|---:|---:|---:|---|
| 6.12 LTS | pinned upstream series | applies | build-tested | pending | reference-candidate |
| 6.18 LTS | pinned upstream series | applies | build-tested | pending | build-test-target |
| 7.2 | pinned upstream series | applies | build-tested | pending | build-test-target |
| 7.3 development | pinned upstream series | applies | build-tested | pending | experimental |

Promotion requires evidence from `tests/r470/REFERENCE_VALIDATION.md`.

"Build-tested" means that all five modules compiled and linked on December 26, 2026, against packaged kernel headers, with no unresolved symbols. No module has been installed or loaded, and no K80 was involved. The exact kernels, compilers and checksums are in [the build record](evidence/2026-12-26-module-builds.json).

On 6.12, the kernel's `objtool` reports 63,696 return instructions in NVIDIA's binary object that lack the kernel's return-thunk protection. The 6.18, 7.2 and 7.3 builds report none only because an upstream patch turns that check off there. The binary object is the same, so treat the weakness as present on every kernel.

To repeat a build, run `scripts/r470/apply-series.sh`, then:

```bash
CC=gcc-14 sh scripts/r470/build-modules.sh /usr/src/linux-headers-<release> build-records
```

Linux 7.4 is out, and the pinned patches do not cover it. The upstream project has added a 7.4 patch since the pin. Moving the pin needs its own review.
