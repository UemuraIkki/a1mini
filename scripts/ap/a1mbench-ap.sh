#!/usr/bin/env bash
set -euo pipefail

ENV_FILE="${A1BENCH_AP_ENV:-/etc/a1mbench-ap/ap.env}"
if [[ -f "$ENV_FILE" ]]; then
  # shellcheck disable=SC1090
  source "$ENV_FILE"
fi

STA_IFACE="${STA_IFACE:-wlp4s0}"
AP_IFACE="${AP_IFACE:-ap0}"
AP_SSID="${AP_SSID:-A1Bench-AP}"
AP_CIDR="${AP_CIDR:-10.42.10.1/24}"
AP_IP="${AP_IP:-10.42.10.1}"
AP_SUBNET="${AP_SUBNET:-10.42.10.0/24}"
AP_DHCP_START="${AP_DHCP_START:-10.42.10.20}"
AP_DHCP_END="${AP_DHCP_END:-10.42.10.50}"
AP_COUNTRY="${AP_COUNTRY:-JP}"
ENABLE_NAT="${ENABLE_NAT:-1}"

RUN_DIR="/run/a1mbench-ap"
STATE_DIR="/var/lib/a1mbench-ap"
CONF_DIR="/etc/a1mbench-ap"
LAST_CH_FILE="$STATE_DIR/last_channel"
CH_FILE="$RUN_DIR/channel"
HOSTAPD_CONF="$RUN_DIR/hostapd.conf"
DNSMASQ_CONF="$RUN_DIR/dnsmasq.conf"
DNSMASQ_PID="$RUN_DIR/dnsmasq.pid"
LEASES_FILE="$STATE_DIR/dnsmasq.leases"

read_sta_24g_channel() {
  local info freq ch=""
  info=$(iw dev "$STA_IFACE" info 2>/dev/null || true)
  freq=$(printf '%s\n' "$info" | sed -n 's/.*(\([0-9][0-9]*\) MHz).*/\1/p' | head -n1)
  if [[ -z "$freq" ]]; then
    freq=$(iw dev "$STA_IFACE" link 2>/dev/null | sed -n 's/.*freq: \([0-9][0-9]*\).*/\1/p' | head -n1)
  fi
  if [[ -n "$freq" ]]; then
    if (( freq >= 2412 && freq <= 2472 )); then
      ch=$(( (freq - 2407) / 5 ))
    elif (( freq >= 5000 )); then
      echo "Warning: $STA_IFACE is on ${freq} MHz (5 GHz); using fallback 2.4 GHz channel" >&2
    fi
  fi
  if [[ -z "$ch" ]]; then
    ch=$(printf '%s\n' "$info" | sed -n 's/.*channel \([0-9][0-9]*\) .*/\1/p' | head -n1)
    if [[ -n "$ch" ]] && (( ch < 1 || ch > 13 )); then
      ch=""
    fi
  fi
  printf '%s' "$ch"
}

detect_channel() {
  local ch
  ch=$(read_sta_24g_channel)
  if [[ -n "$ch" ]] && (( ch >= 1 && ch <= 13 )); then
    mkdir -p "$STATE_DIR"
    printf '%s\n' "$ch" > "$LAST_CH_FILE"
    printf '%s' "$ch"
    return 0
  fi
  if [[ -f "$LAST_CH_FILE" ]]; then
    ch=$(tr -d '[:space:]' < "$LAST_CH_FILE")
    if [[ "$ch" =~ ^[0-9]+$ ]] && (( ch >= 1 && ch <= 13 )); then
      printf '%s' "$ch"
      return 0
    fi
  fi
  printf '9'
}

compute_ap_mac() {
  local sta_mac
  sta_mac=$(tr -d '[:space:]' < "/sys/class/net/$STA_IFACE/address")
  IFS=':' read -r b0 b1 b2 b3 b4 b5 <<< "$sta_mac"
  local n0=$(( (0x$b0 | 0x02) & 0xfe ))
  local n5=$(( 0x$b5 ^ 0x01 ))
  printf '%02x:%s:%s:%s:%s:%02x' "$n0" "$b1" "$b2" "$b3" "$b4" "$n5"
}

remove_iptables_rules() {
  while iptables -w -t nat -D POSTROUTING -s "$AP_SUBNET" -o "$STA_IFACE" -j MASQUERADE 2>/dev/null; do
    :
  done
  while iptables -w -D FORWARD -i "$AP_IFACE" -o "$STA_IFACE" -j ACCEPT 2>/dev/null; do
    :
  done
  while iptables -w -D FORWARD -i "$STA_IFACE" -o "$AP_IFACE" -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT 2>/dev/null; do
    :
  done
}

cleanup_runtime() {
  if [[ -f "$DNSMASQ_PID" ]]; then
    local pid
    pid=$(tr -d '[:space:]' < "$DNSMASQ_PID" 2>/dev/null || true)
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      kill -TERM "$pid" 2>/dev/null || true
      for _ in 1 2 3 4 5; do
        kill -0 "$pid" 2>/dev/null || break
        sleep 0.2
      done
      kill -KILL "$pid" 2>/dev/null || true
    fi
    rm -f "$DNSMASQ_PID"
  fi
  remove_iptables_rules
  if iw dev "$AP_IFACE" info >/dev/null 2>&1; then
    ip link set dev "$AP_IFACE" down 2>/dev/null || true
    ip addr flush dev "$AP_IFACE" 2>/dev/null || true
    iw dev "$AP_IFACE" del 2>/dev/null || true
  fi
  rm -f "$HOSTAPD_CONF" "$DNSMASQ_CONF" "$CH_FILE"
}

start_ap() {
  if [[ -z "${AP_PASS:-}" ]] || (( ${#AP_PASS} < 8 )); then
    echo "AP_PASS must be set in $ENV_FILE and at least 8 characters long" >&2
    exit 1
  fi

  cleanup_runtime
  mkdir -p "$RUN_DIR" "$STATE_DIR" "$CONF_DIR/dnsmasq.d"
  chmod 755 "$RUN_DIR" "$STATE_DIR"

  iw dev "$STA_IFACE" set power_save off 2>/dev/null || true

  local channel sta_mac ap_cur_mac ap_mac
  channel=$(detect_channel)
  printf '%s\n' "$channel" > "$CH_FILE"

  iw dev "$STA_IFACE" interface add "$AP_IFACE" type __ap
  udevadm settle --timeout=3 2>/dev/null || true
  sta_mac=$(tr -d '[:space:]' < "/sys/class/net/$STA_IFACE/address")
  ap_cur_mac=$(tr -d '[:space:]' < "/sys/class/net/$AP_IFACE/address")
  if [[ "$ap_cur_mac" == "$sta_mac" ]]; then
    ap_mac=$(compute_ap_mac)
    if ! ip link set dev "$AP_IFACE" address "$ap_mac" 2>/dev/null; then
      echo "Notice: keeping driver-assigned MAC for $AP_IFACE" >&2
    fi
  fi

  ip addr flush dev "$AP_IFACE"
  ip addr add "$AP_CIDR" dev "$AP_IFACE"
  ip link set dev "$AP_IFACE" up

  umask 077
  cat > "$HOSTAPD_CONF" <<EOF
interface=$AP_IFACE
driver=nl80211
ssid=$AP_SSID
country_code=$AP_COUNTRY
ieee80211d=1
hw_mode=g
channel=$channel
ieee80211n=1
wmm_enabled=1
auth_algs=1
wpa=2
wpa_passphrase=$AP_PASS
wpa_key_mgmt=WPA-PSK
rsn_pairwise=CCMP
ap_isolate=0
ignore_broadcast_ssid=0
EOF
  chmod 600 "$HOSTAPD_CONF"

  umask 022
  cat > "$DNSMASQ_CONF" <<EOF
interface=$AP_IFACE
bind-interfaces
listen-address=$AP_IP
except-interface=lo
user=root
dhcp-authoritative
dhcp-range=$AP_DHCP_START,$AP_DHCP_END,255.255.255.0,24h
dhcp-option=option:router,$AP_IP
dhcp-option=option:dns-server,$AP_IP
server=1.1.1.1
server=8.8.8.8
no-resolv
dhcp-leasefile=$LEASES_FILE
dhcp-script=/usr/local/sbin/a1mbench-dhcp-hook.sh
conf-dir=$CONF_DIR/dnsmasq.d,*.conf
pid-file=$DNSMASQ_PID
EOF

  /usr/sbin/dnsmasq --conf-file="$DNSMASQ_CONF" --test
  /usr/sbin/dnsmasq --conf-file="$DNSMASQ_CONF"

  if [[ "$ENABLE_NAT" == "1" ]]; then
    sysctl -w net.ipv4.ip_forward=1 >/dev/null
    iptables -w -t nat -A POSTROUTING -s "$AP_SUBNET" -o "$STA_IFACE" -j MASQUERADE
    iptables -w -A FORWARD -i "$AP_IFACE" -o "$STA_IFACE" -j ACCEPT
    iptables -w -A FORWARD -i "$STA_IFACE" -o "$AP_IFACE" -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
  fi

  exec /usr/sbin/hostapd "$HOSTAPD_CONF"
}

status_ap() {
  echo "=== STA ($STA_IFACE) ==="
  iw dev "$STA_IFACE" info 2>/dev/null || true
  iw dev "$STA_IFACE" get power_save 2>/dev/null || true
  echo "=== AP ($AP_IFACE) ==="
  iw dev "$AP_IFACE" info 2>/dev/null || echo "$AP_IFACE not present"
  echo "=== Connected Stations ==="
  iw dev "$AP_IFACE" station dump 2>/dev/null || true
  echo "=== Active DHCP Leases ==="
  if [[ -f "$LEASES_FILE" ]]; then
    cat "$LEASES_FILE"
  else
    echo "(none)"
  fi
  echo "=== A1Bench Settings Host ==="
  curl -fsS --max-time 3 http://127.0.0.1:8420/api/settings 2>/dev/null || echo "(unavailable)"
  echo ""
}

case "${1:-}" in
  start)
    start_ap
    ;;
  stop)
    cleanup_runtime
    ;;
  status)
    status_ap
    ;;
  *)
    echo "Usage: $0 {start|stop|status}" >&2
    exit 2
    ;;
esac
