#!/usr/bin/env bash
# Run one freshly staged scenario on the disposable Ubuntu x64 KVM Runner.
set -euo pipefail
umask 077

: "${QA:?Scenario directory with media and upstream inputs}"
: "${HARNESS:?Pinned 8bcf303 Windows QA checkout}"
: "${CLOUD_SOURCE:?Published 0.27.0 fixture checkout}"
: "${CLOUD_PYTHON:?Python with the fixture runtime installed}"
: "${BOOTABLE_ISO:?Verified Microsoft LTSC boot ISO prepared by the pinned harness}"

scripts="$(cd "$(dirname "$0")" && pwd)"
qa_python="${QA_PYTHON:-python3}"
test -f "$QA/media/candidate.json"
test -f "$BOOTABLE_ISO"
test -r /dev/kvm
test -w /dev/kvm
"$qa_python" - <<'PY'
import fcntl
import os
with open("/dev/kvm", "rb+", buffering=0) as device:
    assert fcntl.ioctl(device, 0xAE00) == 12
    os.close(fcntl.ioctl(device, 0xAE01, 0))
PY

scenario="$(jq -er .scenario "$QA/media/candidate.json")"
case "$scenario" in
    full-offline|lite-existing|migration) network=restricted; restrict=on ;;
    lite-missing|full-missing) network=webview-bootstrap; restrict=off ;;
    *) printf 'Unknown Windows guest scenario\n' >&2; exit 2 ;;
esac

mkdir "$QA/private" "$QA/tpm"
xorriso -as mkisofs -quiet -V PANWATCH_QA -J -r -o "$QA/acceptance.iso" "$QA/media"
qemu-img create -q -f qcow2 "$QA/clean-client.qcow2" 72G
cp /usr/share/OVMF/OVMF_VARS_4M.ms.fd "$QA/ovmf-vars.fd"

vm=
cloud=
tpm=
stop_process() {
    local pid="$1" _
    if [[ -z "$pid" ]]; then return; fi
    kill -TERM "$pid" 2>/dev/null || true
    for _ in {1..25}; do
        if ! kill -0 "$pid" 2>/dev/null; then wait "$pid" 2>/dev/null || true; return; fi
        sleep .2
    done
    kill -KILL "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
}
cleanup() {
    stop_process "$vm"
    stop_process "$cloud"
    stop_process "$tpm"
    if [[ -s "$QA/upstream/version-retry.json" && ! -f "$QA/evidence/version-retry.json" ]]; then
        mkdir -p "$QA/receipts"
        cp "$QA/upstream/version-retry.json" "$QA/receipts/version-retry.json"
    fi
    if [[ -f "$QA/private/watchdog.serial" ]]; then
        mkdir -p "$QA/receipts"
        "$qa_python" "$scripts/watchdog-report.py" --serial "$QA/private/watchdog.serial" \
            --manifest "$QA/media/candidate.json" --output "$QA/receipts/watchdog.json" || true
    fi
}
trap cleanup EXIT

swtpm socket --tpm2 --tpmstate "dir=$QA/tpm" --ctrl "type=unixio,path=$QA/tpm.sock" \
    --log "file=$QA/private/swtpm.log,level=5" >"$QA/private/swtpm-start.log" 2>&1 &
tpm=$!
"$CLOUD_PYTHON" "$scripts/qa.py" serve --harness "$HARNESS" --source "$CLOUD_SOURCE" \
    --manifest "$QA/media/candidate.json" --upstream "$QA/upstream" >"$QA/private/upstream.log" 2>&1 &
cloud=$!
cloud_port=
for _ in {1..80}; do
    kill -0 "$cloud"
    if [[ -s "$QA/upstream/host-endpoint.json" && -S "$QA/tpm.sock" ]]; then
        cloud_port="$(jq -er .port "$QA/upstream/host-endpoint.json")"
        if [[ "$cloud_port" =~ ^[0-9]+$ ]] && curl -fsS --noproxy '*' --max-time 2 \
            --cacert "$QA/upstream/qa-ca.pem" "https://127.0.0.1:$cloud_port/api/health" >/dev/null; then
            break
        fi
    fi
    sleep 1
done
test -S "$QA/tpm.sock"
[[ "$cloud_port" =~ ^[0-9]+$ ]]
curl -fsS --noproxy '*' --max-time 3 --cacert "$QA/upstream/qa-ca.pem" \
    "https://127.0.0.1:$cloud_port/api/health" >/dev/null

watchdog_args=()
if [[ -f "$QA/media/guest-watchdog.ps1" ]]; then
    watchdog_args=(-serial "file:$QA/private/watchdog.serial")
fi
isolated=()
if [[ "$network" == webview-bootstrap ]]; then isolated=(-S); fi
qemu-system-x86_64 "${isolated[@]}" -machine q35,smm=on,accel=kvm -cpu host -smp 4 -m 6144 \
    -global driver=cfi.pflash01,property=secure,value=on \
    -drive if=pflash,unit=0,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.ms.fd \
    -drive "if=pflash,unit=1,format=raw,file=$QA/ovmf-vars.fd" \
    -chardev "socket,id=tpmchar,path=$QA/tpm.sock" -tpmdev emulator,id=tpm0,chardev=tpmchar \
    -device tpm-tis,tpmdev=tpm0 \
    -drive "if=none,id=client-disk,file=$QA/clean-client.qcow2,format=qcow2" \
    -device ide-hd,drive=client-disk,bus=ide.0,bootindex=0 \
    -drive "if=none,id=windows-media,file=$BOOTABLE_ISO,format=raw,media=cdrom,readonly=on" \
    -device ide-cd,drive=windows-media,bus=ide.1,bootindex=1 \
    -drive "if=none,id=qa-media,file=$QA/acceptance.iso,format=raw,media=cdrom,readonly=on" \
    -device ide-cd,drive=qa-media,bus=ide.2 \
    -netdev "user,id=pwnet,restrict=$restrict,guestfwd=tcp:10.0.2.100:8443-cmd:/usr/bin/nc 127.0.0.1 $cloud_port" -device e1000e,id=pweth,netdev=pwnet \
    -display none -vga std -usb -device usb-tablet \
    -qmp "unix:$QA/client.qmp,server=on,wait=off" -serial "file:$QA/private/client.serial" \
    "${watchdog_args[@]}" \
    >"$QA/private/qemu.log" 2>&1 &
vm=$!
if [[ "$network" == webview-bootstrap ]]; then
    "$qa_python" "$scripts/qa-bootstrap-network.py" "$QA/client.qmp" isolate-and-boot
fi

last_stage=
probe_count=0
for _ in {1..160}; do
    probe_count=$((probe_count + 1))
    if [[ "$network" == webview-bootstrap && "$last_stage" == "" && $((probe_count % 9)) == 0 ]]; then
        "$qa_python" "$scripts/qa-bootstrap-network.py" "$QA/client.qmp" boot-progress || true
    fi
    kill -0 "$vm" || { printf 'Windows guest exited; inspect private QEMU diagnostics.\n' >&2; exit 1; }
    serial="$QA/private/client.serial"
    if [[ -f "$serial" ]]; then
        stage="$(LC_ALL=C grep -aoE 'PANWATCH_(BOOT1 [a-z-]+|EDITION1 STAGE [0-9a-f]{32} [a-z0-9-]+)' "$serial" | tail -n 1 || true)"
        if [[ -n "$stage" && "$stage" != "$last_stage" ]]; then
            printf '%s\n' "$stage"
            last_stage="$stage"
            if [[ "$stage" == *" bootstrap-wait-network" && "$network" == webview-bootstrap ]]; then
                "$qa_python" "$scripts/qa-bootstrap-network.py" "$QA/client.qmp" online
            fi
        fi
        if grep -aqE 'PANWATCH_EDITION1 FINAL [0-9a-f]{32} (PASS|FAIL)' "$serial"; then
            "$qa_python" "$scripts/qa.py" collect --harness "$HARNESS" --serial "$serial" \
                --manifest "$QA/media/candidate.json" --upstream "$QA/upstream" \
                --network "$network" --output "$QA/evidence"
            cleanup
            trap - EXIT
            exit 0
        fi
        if grep -aqE 'PANWATCH_BOOT1 (candidate-startup-failed|candidate-script-missing)' "$serial"; then
            printf 'Windows first-logon bootstrap failed.\n' >&2
            exit 1
        fi
    fi
    sleep 20
done
printf 'Timed out waiting for Windows %s receipt.\n' "$scenario" >&2
exit 1
