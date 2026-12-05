#!/usr/bin/env python3
"""Verify A1 mini presence on the virtual AP and sync its IP into A1Bench settings."""

from __future__ import annotations

import os
import re
import socket
import sys
import time
from ipaddress import IPv4Address
from pathlib import Path

import httpx
from dotenv import dotenv_values

from a1mini.printer.discovery import diagnose_connection

A1BENCH_ENV = Path(os.environ.get("A1BENCH_ENV", "/opt/a1bench/.env"))
A1BENCH_URL = os.environ.get("A1BENCH_URL", "http://127.0.0.1:8420").rstrip("/")
LEASES_FILE = Path(os.environ.get("AP_LEASES_FILE", "/var/lib/a1mbench-ap/dnsmasq.leases"))
STATIC_CONF = Path(
    os.environ.get("AP_STATIC_CONF", "/etc/a1mbench-ap/dnsmasq.d/a1mini-static.conf")
)
MAC_PATTERN = re.compile(r"^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}$")


def _load_candidates(argv: list[str]) -> list[tuple[str, str]]:
    if len(argv) >= 2:
        ip = argv[1].strip()
        mac = argv[2].strip().lower() if len(argv) >= 3 else ""
        return [(ip, mac)] if ip else []
    if not LEASES_FILE.is_file():
        return []
    candidates: list[tuple[str, str]] = []
    for raw_line in LEASES_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = raw_line.split()
        if len(parts) >= 3:
            candidates.append((parts[2].strip(), parts[1].strip().lower()))
    return candidates


def _tcp_8883_open(ip: str, attempts: int) -> bool:
    for idx in range(attempts):
        try:
            with socket.create_connection((ip, 8883), timeout=1.5):
                return True
        except OSError:
            if idx + 1 < attempts:
                time.sleep(1.5)
    return False


def _pin_static_lease(mac: str, ip: str) -> None:
    if not MAC_PATTERN.fullmatch(mac):
        return
    desired = f"dhcp-host={mac},{ip},a1mini,24h\n"
    if STATIC_CONF.is_file() and STATIC_CONF.read_text(encoding="utf-8") == desired:
        return
    STATIC_CONF.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATIC_CONF.with_suffix(".tmp")
    tmp.write_text(desired, encoding="utf-8")
    tmp.chmod(0o644)
    tmp.replace(STATIC_CONF)
    print(f"Pinned static DHCP lease for a1mini ({mac} -> {ip})")


def main(argv: list[str]) -> int:
    candidates = _load_candidates(argv)
    if not candidates:
        return 0

    env_vals = dotenv_values(A1BENCH_ENV) if A1BENCH_ENV.is_file() else {}
    serial = (env_vals.get("A1MINI_SERIAL") or "").strip()
    access_code = (env_vals.get("A1MINI_ACCESS_CODE") or "").strip()
    if not serial or not access_code:
        print("A1MINI_SERIAL or A1MINI_ACCESS_CODE missing; skipping sync", file=sys.stderr)
        return 1

    attempts = 2 if len(argv) >= 2 else 1
    for raw_ip, mac in candidates:
        try:
            ip = str(IPv4Address(raw_ip))
        except ValueError:
            continue
        if not _tcp_8883_open(ip, attempts=attempts):
            continue

        diag = diagnose_connection(ip, serial, access_code, timeout=4.0)
        if not diag.mqtt_connected:
            print(f"Candidate {ip}: port 8883 open, MQTT check failed ({diag.mqtt_detail})")
            continue

        try:
            current = httpx.get(f"{A1BENCH_URL}/api/settings", timeout=4.0).json()
            if current.get("mode") != "lan" or current.get("host") != ip:
                resp = httpx.put(
                    f"{A1BENCH_URL}/api/settings",
                    json={"mode": "lan", "host": ip},
                    timeout=6.0,
                )
                resp.raise_for_status()
                print(f"Updated A1Bench settings to mode=lan host={ip}")
        except httpx.HTTPError as exc:
            print(f"Failed to update A1Bench settings for {ip}: {exc}", file=sys.stderr)
            return 1

        _pin_static_lease(mac, ip)
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
