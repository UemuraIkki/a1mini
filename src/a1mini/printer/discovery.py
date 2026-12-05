"""Passive LAN discovery and read-only service diagnostics."""

import errno
import ftplib
import re
import socket
import ssl
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from ipaddress import IPv4Address
from time import monotonic

from a1mini.models import ConnectionDiagnostics

from .camera_client import BambuCameraClient
from .ftps_client import BambuFtpsClient
from .mqtt_client import BambuMqttClient


def _advertisement(packet: bytes, sender: str) -> dict[str, str] | None:
    headers = {
        key.strip().lower(): value.strip()
        for line in packet.decode("utf-8", errors="replace").splitlines()
        if (parts := line.partition(":"))[1]
        for key, _, value in [parts]
    }
    service = headers.get("nt", headers.get("st", "")).lower()
    if not (service.startswith("urn:bambulab-com:device:") or "devmodel.bambu.com" in headers):
        return None
    serial = headers.get("usn", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", serial):
        return None
    try:
        host = str(IPv4Address(headers.get("location", sender)))
    except ValueError:
        return None
    if host != sender:
        return None
    return {
        "host": host,
        "serial": serial,
        "model": headers.get("devmodel.bambu.com", ""),
        "name": headers.get("devname.bambu.com", ""),
        "firmware_version": headers.get("devversion.bambu.com", ""),
    }


def discover_printers(timeout: float = 3.0) -> list[dict[str, str]]:
    printers: dict[str, dict[str, str]] = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("", 2021))
        with suppress(OSError):
            group = socket.inet_aton("239.255.255.250") + socket.inet_aton("0.0.0.0")
            listener.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, group)
        deadline = monotonic() + timeout
        while (remaining := deadline - monotonic()) > 0:
            listener.settimeout(remaining)
            try:
                packet, (sender, _) = listener.recvfrom(8192)
            except TimeoutError:
                break
            if discovered := _advertisement(packet, sender):
                printers[discovered["serial"]] = discovered
    return sorted(printers.values(), key=lambda item: item["serial"])


def _local_ipv4() -> list[str]:
    for cmd in (("/sbin/ifconfig",), ("ip", "-4", "addr", "show")):
        try:
            output = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=2)
        except (OSError, subprocess.SubprocessError):
            continue
        addresses = {IPv4Address(ip) for ip in re.findall(r"\binet (\d+(?:\.\d+){3})", output)}
        return sorted(str(ip) for ip in addresses if not ip.is_loopback and not ip.is_unspecified)
    return []


def _problem(error: Exception) -> str:
    # Printer replies can contain arbitrary text. Return local descriptions only.
    if isinstance(error, TimeoutError):
        return "タイムアウト"
    if isinstance(error, ssl.SSLError):
        return "TLS 接続に失敗"
    if isinstance(error, ConnectionRefusedError):
        return "接続が拒否されました"
    if isinstance(error, OSError) and error.errno in {errno.EHOSTUNREACH, errno.ENETUNREACH}:
        return "ホストへの経路がありません"
    if isinstance(error, ftplib.error_perm):
        return "ログインまたは SD カードへのアクセスが拒否されました"
    if isinstance(error, socket.gaierror):
        return "ホスト名を解決できません"
    if isinstance(error, ValueError):
        return "設定または応答の形式が不正です"
    return "接続または通信に失敗"


def diagnose_connection(
    host: str,
    serial: str,
    access_code: str,
    timeout: float = 5.0,
    *,
    mqtt_client: BambuMqttClient | None = None,
) -> ConnectionDiagnostics:
    diagnostics = ConnectionDiagnostics(
        mode="lan", host=host, serial=serial, local_ips=_local_ipv4()
    )
    if not host or not serial or not access_code:
        diagnostics.message = "ホスト、シリアル番号、LAN アクセスコードを設定してください。"
        return diagnostics

    def mqtt_check() -> None:
        client = mqtt_client or BambuMqttClient(host, serial, access_code, timeout=timeout)
        try:
            client.refresh(timeout)
        finally:
            if mqtt_client is None:
                client.close()

    def ftp_check() -> None:
        BambuFtpsClient(host, access_code, timeout=timeout).test_connect()

    def camera_check() -> int:
        return len(BambuCameraClient(host, access_code).capture_frame(timeout))

    checks = (
        ("mqtt", mqtt_check, "8883: 購読後にステータスを受信"),
        ("ftps", ftp_check, "990: ログインと LIST に成功"),
        ("camera", camera_check, "6000: 認証後に JPEG を受信"),
    )
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(check) for _, check, _ in checks]
        for (name, _, success), future in zip(checks, futures, strict=True):
            try:
                value = future.result()
            except (OSError, ValueError, EOFError, ftplib.Error) as error:
                setattr(diagnostics, f"{name}_detail", _problem(error))
            else:
                setattr(diagnostics, f"{name}_connected", True)
                setattr(diagnostics, f"{name}_detail", success)
                if name == "camera":
                    diagnostics.camera_frame_bytes = value

    connected = (
        diagnostics.mqtt_connected,
        diagnostics.ftps_connected,
        diagnostics.camera_connected,
    )
    diagnostics.host_reachable = any(connected)
    diagnostics.message = (
        "LAN 接続を確認しました。" if all(connected) else "LAN 診断で未接続の項目があります。"
    )
    if not all(connected):
        diagnostics.troubleshooting = [
            "Mac と A1 mini が同じ Wi-Fi に接続しているか確認してください。",
            "寮や学校の Wi-Fi では AP の端末間通信が遮断される場合があります。"
            "Mac と A1 mini を共通の 2.4 GHz Wi-Fi またはスマートフォンの 2.4 GHz "
            "テザリングに接続してください。iPhone では"
            "「互換性を優先」をオンにし、新しい IP を Settings または .env に設定してください。",
            "macOS の「システム設定 → プライバシーとセキュリティ → "
            "ローカルネットワーク」で、"
            "起動元のアプリにアクセスを許可してください。",
            "プリンター側の LAN モード、アクセスコード、SD カード、カメラ設定を確認してください。",
        ]
    return diagnostics
