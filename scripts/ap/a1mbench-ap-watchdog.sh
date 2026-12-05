#!/usr/bin/env bash
set -euo pipefail

ENV_FILE="${A1BENCH_AP_ENV:-/etc/a1mbench-ap/ap.env}"
if [[ -f "$ENV_FILE" ]]; then
  # shellcheck disable=SC1090
  source "$ENV_FILE"
fi

STA_IFACE="${STA_IFACE:-wlp4s0}"
A1BENCH_DIR="${A1BENCH_DIR:-/opt/a1bench}"
A1BENCH_VENV_PY="${A1BENCH_VENV_PY:-$A1BENCH_DIR/.venv/bin/python}"
A1BENCH_ENV="${A1BENCH_ENV:-$A1BENCH_DIR/.env}"
export A1BENCH_ENV
SYNC_SCRIPT="/usr/local/sbin/a1mbench-sync-printer.py"
RUN_DIR="/run/a1mbench-ap"
CH_FILE="$RUN_DIR/channel"
LEASES_FILE="/var/lib/a1mbench-ap/dnsmasq.leases"

mkdir -p "$RUN_DIR"
exec 9>"$RUN_DIR/watchdog.lock"
if ! flock -n 9; then
  exit 0
fi

iw dev "$STA_IFACE" set power_save off 2>/dev/null || true

sta_ch=""
freq=$(iw dev "$STA_IFACE" info 2>/dev/null | sed -n 's/.*(\([0-9][0-9]*\) MHz).*/\1/p' | head -n1 || true)
if [[ -z "$freq" ]]; then
  freq=$(iw dev "$STA_IFACE" link 2>/dev/null | sed -n 's/.*freq: \([0-9][0-9]*\).*/\1/p' | head -n1 || true)
fi
if [[ -n "$freq" ]] && (( freq >= 2412 && freq <= 2472 )); then
  sta_ch=$(( (freq - 2407) / 5 ))
fi

ap_ch=""
if [[ -f "$CH_FILE" ]]; then
  ap_ch=$(tr -d '[:space:]' < "$CH_FILE" || true)
fi

if ! systemctl is-active --quiet a1mbench-ap.service; then
  logger -t a1mbench-watchdog "a1mbench-ap.service is not active; starting"
  systemctl start a1mbench-ap.service
elif [[ -n "$sta_ch" && "$sta_ch" != "$ap_ch" ]]; then
  logger -t a1mbench-watchdog "STA channel changed ($ap_ch -> $sta_ch); restarting a1mbench-ap.service"
  systemctl restart a1mbench-ap.service
fi

if [[ -s "$LEASES_FILE" && -x "$A1BENCH_VENV_PY" && -f "$SYNC_SCRIPT" ]]; then
  "$A1BENCH_VENV_PY" "$SYNC_SCRIPT" >/dev/null 2>&1 || true
fi
