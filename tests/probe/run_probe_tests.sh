#!/bin/sh
# Compare a Driver API program with and without the probe, using a fake driver.
set -eu

app=$1
probe_dir=$2
fake=$3

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT HUP INT TERM
trace=$work/trace.jsonl

fail() {
    echo "FAIL: $1" >&2
    exit 1
}

# run_probe REAL_LIBRARY MODE
run_probe() {
    LD_LIBRARY_PATH=$probe_dir OPENCUDA_PROBE_REAL_LIBCUDA=$1 \
        OPENCUDA_PROBE_TRACE=$trace "$app" "$2"
}

LD_LIBRARY_PATH=$(dirname "$fake") "$app" discover > "$work/without"
run_probe "$fake" discover > "$work/with"
cmp "$work/without" "$work/with" || fail "the probe changed what the program saw"
grep -q '3\.7$' "$work/with" || fail "the physical compute capability was not reported"

grep -q '"event":"open"' "$trace" || fail "the trace has no opening record"
grep -q '"cuDeviceGetUuid_v2":false' "$trace" || fail "a missing symbol was not recorded"
grep -q '"name":"Fake \\"K80\\" 0"' "$trace" || fail "a device name was not escaped"
grep -q '"uuid":"redacted"' "$trace" || fail "the UUID call was not recorded"
if grep -q 'SSSS\|SECRETKERNEL' "$trace"; then
    fail "the trace holds a UUID or module contents"
fi
grep -q '"image_kind":"text"' "$trace" || fail "the PTX module was not classified"
grep -q '"image_kind":"elf"' "$trace" || fail "the ELF module was not classified"
[ "$(grep -c '"symbol":"cuDeviceGetCount"' "$trace")" -eq 1 ] ||
    fail "a call made by the driver itself was recorded"

rm -f "$trace"
run_probe "$fake" threads || fail "a threaded call failed"
[ "$(wc -l < "$trace")" -eq 3201 ] || fail "the threaded trace lost records"
[ "$(grep -c '^{.*}$' "$trace")" -eq 3201 ] || fail "threads mixed their records"

run_probe "$fake" lookup || fail "an unsupported symbol was handed out"
run_probe "$fake" reload || fail "loading the probe repeatedly failed or leaked files"

# Every bad setting must stop with error 303 instead of guessing.
for bad in "" "libcuda.so.1" "/nonexistent/libcuda.so.1" "$probe_dir" "$probe_dir/libcuda.so.1"; do
    [ "$(run_probe "$bad" init 2> "$work/error")" = 303 ] || fail "'$bad' was accepted"
    grep -q '^opencuda-probe: ' "$work/error" || fail "'$bad' gave no explanation"
done

# A symbolic link is never followed for the trace.
: > "$work/target"
ln -s "$work/target" "$work/link"
trace=$work/link
[ "$(run_probe "$fake" init 2> /dev/null)" = 0 ] || fail "a bad trace path broke the program"
[ ! -s "$work/target" ] || fail "the trace followed a symbolic link"

echo "driver probe tests passed"
