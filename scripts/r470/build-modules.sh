#!/usr/bin/env sh
# Compile the patched R470 modules against one prepared kernel tree and record
# the result as JSON. This never installs or loads a module and needs no GPU.
set -eu

usage() {
    echo "usage: build-modules.sh KERNEL_BUILD_DIR OUTPUT_DIR" >&2
    echo "  CC            compiler to use (default: cc)" >&2
    echo "  R470_CACHE_DIR  cache used by apply-series.sh (default: .cache/r470)" >&2
    exit 2
}

[ "$#" -eq 2 ] || usage

ROOT=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
CACHE=${R470_CACHE_DIR:-"$ROOT/.cache/r470"}
CC=${CC:-cc}
KERNEL_DIR=$(CDPATH='' cd -- "$1" && pwd)
# Debian splits headers into an output tree whose Makefile includes the source
# tree. NVIDIA's conftest needs both paths.
KERNEL_SOURCE=$(sed -n 's/^include \(\/.*\)\/Makefile$/\1/p' "$KERNEL_DIR/Makefile" | head -n 1)
[ -n "$KERNEL_SOURCE" ] || KERNEL_SOURCE=$KERNEL_DIR
mkdir -p "$2"
OUT=$(CDPATH='' cd -- "$2" && pwd)

# shellcheck disable=SC1091
. "$ROOT/patches/nvidia-r470/UPSTREAM"

PATCHED="$CACHE/work/NVIDIA-Linux-x86_64-$NVIDIA_DRIVER_VERSION/kernel"
if [ ! -d "$PATCHED" ]; then
    echo "error: patched source not found; run scripts/r470/apply-series.sh first" >&2
    exit 3
fi
for tool in "$CC" make modinfo; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        echo "error: $tool is required" >&2
        exit 5
    fi
done
if [ ! -f "$KERNEL_DIR/Module.symvers" ]; then
    echo "error: $KERNEL_DIR has no Module.symvers; unresolved symbols could not be detected" >&2
    exit 4
fi

BUILD=$(mktemp -d "${TMPDIR:-/tmp}/r470-build.XXXXXX")
trap 'rm -rf "$BUILD"' EXIT HUP INT TERM
cp -R "$PATCHED/." "$BUILD/"

release=$(make -s -C "$KERNEL_DIR" kernelrelease 2>/dev/null | tail -n 1)
[ -n "$release" ] || release=$(basename "$KERNEL_DIR" | sed 's/^linux-headers-//')
log="$OUT/$release.log"

jobs=$(getconf _NPROCESSORS_ONLN)

# BTF is type information for BPF tracing. Generating it needs the pahole
# version the kernel was packaged with, and the driver does not use it.
status=pass
if ! make -C "$BUILD" -j"$jobs" modules CONFIG_DEBUG_INFO_BTF_MODULES= \
    CC="$CC" IGNORE_CC_MISMATCH=1 SYSSRC="$KERNEL_SOURCE" SYSOUT="$KERNEL_DIR" \
    >"$log" 2>&1; then
    status=fail
fi

# modpost can report an undefined symbol as a warning, which would only surface
# when the module is loaded. Treat it as a failure here.
if grep -Eq 'undefined!|GPL-incompatible module' "$log"; then
    status=fail
fi

modules=''
for name in nvidia nvidia-modeset nvidia-drm nvidia-uvm nvidia-peermem; do
    if [ -f "$BUILD/$name.ko" ]; then
        vermagic=$(modinfo -F vermagic "$BUILD/$name.ko" | sed 's/ *$//')
        version=$(modinfo -F version "$BUILD/$name.ko")
        entry=$(printf '{"name":"%s","built":true,"version":"%s","vermagic":"%s"}' \
            "$name" "$version" "$vermagic")
    else
        entry=$(printf '{"name":"%s","built":false}' "$name")
        status=fail
    fi
    modules="$modules${modules:+,}$entry"
done

compiler=$("$CC" --version | head -n 1 | tr -d '"')
kernel_compiler=$(sed -n 's/^CONFIG_CC_VERSION_TEXT="\(.*\)"$/\1/p' \
    "$KERNEL_DIR/.config" 2>/dev/null || true)
warnings=$(grep 'warning:' "$log" | grep -vc 'objtool:' || true)
# NVIDIA's binary object predates the kernel's return-thunk mitigations. The
# count is kept because it is a security limit of R470, not a build defect.
objtool_warnings=$(grep -c 'warning: objtool:' "$log" || true)

cat >"$OUT/$release.json" <<EOF
{
  "schema_version": 1,
  "evidence": "compile-only",
  "result": "$status",
  "kernel_release": "$release",
  "driver": "$NVIDIA_DRIVER_VERSION",
  "patch_upstream_commit": "$PATCH_UPSTREAM_COMMIT",
  "compiler": "$compiler",
  "kernel_compiler": "$kernel_compiler",
  "compiler_warnings": $warnings,
  "objtool_warnings": $objtool_warnings,
  "modules": [$modules]
}
EOF

echo "$release: $status (log: $log)"
[ "$status" = pass ]
