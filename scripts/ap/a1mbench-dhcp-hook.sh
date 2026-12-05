#!/usr/bin/env bash
set -euo pipefail

ACTION="${1:-}"
MAC="${2:-}"
IP="${3:-}"

ENV_FILE="${A1BENCH_AP_ENV:-/etc/a1mbench-ap/ap.env}"
if [[ -f "$ENV_FILE" ]]; then
  # shellcheck disable=SC1090
  source "$ENV_FILE"
fi

A1BENCH_DIR="${A1BENCH_DIR:-/opt/a1bench}"
A1BENCH_VENV_PY="${A1BENCH_VENV_PY:-$A1BENCH_DIR/.venv/bin/python}"
A1BENCH_ENV="${A1BENCH_ENV:-$A1BENCH_DIR/.env}"
export A1BENCH_ENV
SYNC_SCRIPT="/usr/local/sbin/a1mbench-sync-printer.py"

if [[ "$ACTION" != "add" && "$ACTION" != "old" ]]; then
  exit 0
fi

if [[ -z "$IP" || ! -x "$A1BENCH_VENV_PY" || ! -f "$SYNC_SCRIPT" ]]; then
  exit 0
fi

mkdir -p /run/a1mbench-ap
nohup "$A1BENCH_VENV_PY" "$SYNC_SCRIPT" "$IP" "$MAC" \
  >> /run/a1mbench-ap/sync.log 2>&1 </dev/null &
