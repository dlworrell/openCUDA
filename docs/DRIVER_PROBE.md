<!--
SPDX-FileCopyrightText: Donovan Worrell
SPDX-License-Identifier: Apache-2.0
Catalyst-File-ID: urn:uuid:b61896cc-4255-4b1e-914a-46a2b34f8bf7
-->

# CUDA driver probe

This is a research tool for [issue #30](https://github.com/dlworrell/openCUDA/issues/30). On Linux it sits between a program and the CUDA driver library, records twelve calls, and passes each one on. Results come back unchanged, with one exception: `cuGetProcAddress` refuses any function outside the twelve. Programs that use the CUDA 11.3 or newer runtime look up most functions that way, so many of them will not run under the probe.

**Recommendation: keep it a developer diagnostic.** It should not become a compatibility layer, an installed library, or part of the public openCUDA ABI. That follows [ADR-0001](adr/ADR-0001-truthful-capability.md): the probe reports what the driver said, and never changes the compute capability.

## Use it

Build the project with tests on 64-bit Linux. The CMake option `OPENCUDA_BUILD_DRIVER_PROBE` is on by default, and has no effect on other systems or when tests are off. Set `-DOPENCUDA_BUILD_DRIVER_PROBE=OFF` to leave the probe out. The probe is `driver-probe/libcuda.so.1` in the build directory. It is never installed. Run one program with it:

```bash
LD_LIBRARY_PATH="$PWD/build/driver-probe" \
OPENCUDA_PROBE_REAL_LIBCUDA=/usr/lib/x86_64-linux-gnu/libcuda.so.470.256.02 \
OPENCUDA_PROBE_TRACE="$PWD/trace.jsonl" \
./your-program
```

Do not export these variables for a whole login session, and do not copy the probe into a system library directory.

| Variable | Meaning |
|---|---|
| `OPENCUDA_PROBE_REAL_LIBCUDA` | Required. Absolute path of the real driver library. |
| `OPENCUDA_PROBE_TRACE` | Optional. File that receives the trace. Without it, calls are passed on and not recorded. |

## What it supports

[`config/driver-probe-symbols.json`](../config/driver-probe-symbols.json) is the full list: discovery calls, `cuModuleLoadData`, `cuModuleLoadDataEx` and `cuGetProcAddress`. The real R470 library exports 550 functions whose names start with `cu`, so this is a small part of it.

Anything else fails:

- A program linked against another driver function stops with the loader's "undefined symbol" error.
- `dlsym` finds nothing.
- `cuGetProcAddress` returns 500, "not found", even when the real driver has the function.
- A supported function that the real library lacks returns 302.

This means that **most real CUDA programs will not run under the probe**, including programs that use the CUDA runtime library. It is for small Driver API programs written to test discovery and module loading.

## Trace format

The trace is JSON Lines, schema version 1. The first record lists which supported functions the real library has. Then there is one record per call:

```json
{"schema_version":1,"event":"call","sequence":2,"symbol":"cuDriverGetVersion","result":0,"version":11040}
```

`result` is the driver's own return code. With several threads, `sequence` numbers are unique, but they show when a call was recorded, not when it started. Loading the library again starts a new `open` record.

Board UUIDs are written as `redacted`. Module contents are never written. The probe reads at most the first four bytes to record whether a module is `elf`, `fatbin`, `text` or `unknown`. Device names and PCI addresses are recorded, so read a trace before you publish it.

## How it finds the real driver

1. It reads the absolute path. It never searches for a library by name.
2. It refuses a path that is its own file.
3. It loads that file with `RTLD_LOCAL`, then looks up each function in it.
4. It refuses any function whose address is inside the probe.

If any of the first three steps fails, every call returns 303, "shared object initialization failed", with one line on standard error. If the driver calls one of its own functions through the probe, that call is passed on and is not recorded.

The driver's functions have no symbol versions in R470, so a plain lookup is enough. For `cuGetProcAddress`, the real driver chooses which version of a function to return, and the probe then returns its matching wrapper.

## Security

Any library placed ahead of the real one can see and change everything the program does. That is how the probe works, and it is also how a library hijack works.

- Use the probe only on a program you started, with variables set for that one command.
- `OPENCUDA_PROBE_REAL_LIBCUDA` chooses code to run. Whoever can set it, or write to that file or directory, controls the program.
- The two variables are ignored in set-user-ID programs. The Linux loader also ignores `LD_LIBRARY_PATH` directories there.
- The trace file is created for its owner only. The probe does not follow a symbolic link in the last part of the path.
- The probe does not check a signature or checksum of the real library.

## What was tested

Checked December 26, 2026:

- **With a stand-in driver, on every build:** the same program output with and without the probe, eight threads making 3,200 calls, 50 load and unload cycles with no leaked file, missing and unsupported functions, five wrong paths, and redaction. See `tests/probe/`.
- **With NVIDIA's real 470.256.02 library, in a cloud container without a GPU:** the test program printed the same output with and without the probe, all twelve functions were found, and `cuGetProcAddress` returned the right wrapper. `cuInit` returned 100, "no device".

Still needed: the same comparison on the K80 machine, where real devices answer. Then [the lab session guide](LAB_SESSION.md) applies.

## Windows: not built

A Windows version is possible in principle but was not written, because it could not be tested. No supported Windows machine with a K80 was available, and shipping an untested DLL that replaces a driver's name would be unsafe. These are the constraints for anyone who takes it up:

- Unless a program is packaged or asks for a full path, Windows looks in the program's own folder before `System32`. A proxy `nvcuda.dll` would therefore go in the test program's folder only. [Microsoft's search order](https://learn.microsoft.com/en-us/windows/win32/dlls/dynamic-link-library-search-order) has several earlier steps, including any `nvcuda.dll` already loaded.
- A program that loads only from `System32`, or uses a full path, will skip the proxy.
- The proxy must open the real file by its full `System32` path. Loading it by name could return the proxy itself.
- NVIDIA declares these functions as `__stdcall`. That matters for 32-bit code. On 64-bit Windows there is one convention, and a 64-bit program needs a 64-bit proxy.
- Export forwarding to the same file name would point back to the proxy, so each function needs a real wrapper.
- Never replace the file in `System32`.
