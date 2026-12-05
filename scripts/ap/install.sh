#!/usr/bin/env bash
set -euo pipefail

STAGE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

mkdir -p /etc/NetworkManager/conf.d /etc/NetworkManager/dispatcher.d /etc/udev/rules.d /etc/a1mbench-ap/dnsmasq.d /etc/sysctl.d

rm -f /etc/NetworkManager/conf.d/99-a1mbench-ap.conf
cat <<'EOF' > /etc/NetworkManager/conf.d/zz-a1mbench-ap.conf
[device-a1mbench-ap]
match-device=interface-name:ap0
managed=0

[connection-a1mbench-powersave]
wifi.powersave=2
EOF
chmod 644 /etc/NetworkManager/conf.d/zz-a1mbench-ap.conf

cat <<'EOF' > /etc/udev/rules.d/99-a1mbench-ap-unmanaged.rules
ACTION=="add|change", SUBSYSTEM=="net", KERNEL=="ap0", ENV{NM_UNMANAGED}="1"
EOF
chmod 644 /etc/udev/rules.d/99-a1mbench-ap-unmanaged.rules

udevadm control --reload-rules
systemctl reload NetworkManager
echo "=== NM MERGED PRECEDENCE CHECK ==="
NetworkManager --print-config | grep -A3 -E "device-a1mbench-ap|connection-a1mbench-powersave" || true

install -m 755 "$STAGE_DIR/a1mbench-ap.sh" /usr/local/sbin/a1mbench-ap.sh
install -m 755 "$STAGE_DIR/a1mbench-dhcp-hook.sh" /usr/local/sbin/a1mbench-dhcp-hook.sh
install -m 755 "$STAGE_DIR/a1mbench-sync-printer.py" /usr/local/sbin/a1mbench-sync-printer.py
install -m 755 "$STAGE_DIR/a1mbench-ap-watchdog.sh" /usr/local/sbin/a1mbench-ap-watchdog.sh
install -m 755 "$STAGE_DIR/90-a1mbench-ap" /etc/NetworkManager/dispatcher.d/90-a1mbench-ap

install -m 644 "$STAGE_DIR/a1mbench-ap.service" /etc/systemd/system/a1mbench-ap.service
install -m 644 "$STAGE_DIR/a1mbench-ap-watchdog.service" /etc/systemd/system/a1mbench-ap-watchdog.service
install -m 644 "$STAGE_DIR/a1mbench-ap-watchdog.timer" /etc/systemd/system/a1mbench-ap-watchdog.timer

AP_SSID="${AP_SSID:-A1Bench-AP}"
A1BENCH_DIR="${A1BENCH_DIR:-/opt/a1bench}"
AP_ENV="/etc/a1mbench-ap/ap.env"
if [[ ! -f "$AP_ENV" ]]; then
  PASS=$(python3 -c 'import secrets; alphabet="abcdefghjkmnpqrstuvwxyz23456789"; print("".join(secrets.choice(alphabet) for _ in range(10)))')
  umask 077
  cat > "$AP_ENV" <<EOF
STA_IFACE=wlp4s0
AP_IFACE=ap0
AP_SSID=$AP_SSID
AP_PASS=$PASS
AP_CIDR=10.42.10.1/24
AP_IP=10.42.10.1
AP_SUBNET=10.42.10.0/24
AP_DHCP_START=10.42.10.20
AP_DHCP_END=10.42.10.50
AP_COUNTRY=JP
ENABLE_NAT=1
A1BENCH_DIR=$A1BENCH_DIR
A1BENCH_ENV=$A1BENCH_DIR/.env
A1BENCH_VENV_PY=$A1BENCH_DIR/.venv/bin/python
EOF
  chmod 600 "$AP_ENV"
  echo "GENERATED_AP_SSID=$AP_SSID"
  echo "GENERATED_AP_PASS=$PASS"
else
  chmod 600 "$AP_ENV"
  echo "EXISTING_AP_ENV_PRESERVED=1"
fi

cat <<'EOF' > /etc/sysctl.d/99-a1mbench-ap.conf
net.ipv4.ip_forward = 1
EOF
chmod 644 /etc/sysctl.d/99-a1mbench-ap.conf
sysctl --system >/dev/null

systemctl daemon-reload
systemctl stop a1mbench-ap-rollback.timer 2>/dev/null || true
systemctl reset-failed a1mbench-ap-rollback.timer a1mbench-ap-rollback.service 2>/dev/null || true
systemd-run --unit=a1mbench-ap-rollback --on-active=120s /bin/sh -c 'systemctl stop a1mbench-ap.service; /usr/local/sbin/a1mbench-ap.sh stop'

systemctl restart a1mbench-ap.service
sleep 4

echo "=== AP SERVICE STATUS ==="
systemctl status a1mbench-ap.service --no-pager -n 25 || true
echo "=== IW DEV ==="
iw dev || true
echo "=== IP ADDR ==="
ip -4 -br addr || true
echo "=== LISTENERS ON 10.42.10.1 / 67 ==="
ss -ulnp | grep -E "10\.42\.10\.1|:67\b" || true
