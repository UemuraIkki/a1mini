import errno
import ftplib
import json
import struct
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from a1mini.config import Settings
from a1mini.models import CalibrationConfig
from a1mini.printer.base import validate_inline_gcode
from a1mini.printer.camera_client import BambuCameraClient
from a1mini.printer.ftps_client import ImplicitFTP_TLS, parse_list_line
from a1mini.printer.lan_client import LanPrinterClient
from a1mini.printer.mqtt_client import BambuMqttClient


def test_ftps_wraps_data_socket_with_control_session(monkeypatch):
    ftp = ImplicitFTP_TLS()
    ftp.host = "127.0.0.1"
    ftp.sock = SimpleNamespace(session=object())
    ftp._prot_p = True
    ftp.context = Mock()
    data = Mock()
    monkeypatch.setattr(ftplib.FTP, "ntransfercmd", lambda *args: (data, 9))
    assert ftp.ntransfercmd("LIST")[1] == 9
    ftp.context.wrap_socket.assert_called_once_with(
        data, server_hostname="127.0.0.1", session=ftp.sock.session
    )


def test_bambu_unix_list_preserves_spaces():
    entry = parse_list_line("-rw-r--r-- 1 bblp bblp 123 Dec 05 10:20 Test vase.gcode.3mf", "/cache")
    assert (entry.name, entry.path, entry.size_bytes) == (
        "Test vase.gcode.3mf",
        "/cache/Test vase.gcode.3mf",
        123,
    )
    assert parse_list_line("drwxr-xr-x 1 root root 4096 Dec 05 2026 cache", "/").is_directory
    assert parse_list_line("total 10", "/") is None


def test_mqtt_merges_delta_and_builds_project_file(monkeypatch):
    mqtt = BambuMqttClient("127.0.0.1", "FAKE-SERIAL", "mock-code")
    mqtt.ingest_report(
        {
            "print": {
                "nozzle_temper": 25,
                "gcode_state": "PREPARE",
                "stg_cur": 2,
                "ams": {"a": 1, "b": 2},
                "spd_lvl": 2,
            }
        }
    )
    mqtt.ingest_report({"print": {"nozzle_target_temper": 215, "ams": {"b": 3}}})
    status = mqtt.get_status(connect=False)
    assert (status.nozzle_temp_c, status.nozzle_target_c, status.phase) == (25, 215, "PREHEATING")
    assert status.speed_label == "standard"
    assert mqtt.report["print"]["ams"] == {"a": 1, "b": 3}
    sent = Mock()
    monkeypatch.setattr(mqtt, "_publish", sent)
    mqtt.start_project_file(
        "test vase.gcode.3mf",
        CalibrationConfig(fast_start=True, flow_dynamics_calibration=True),
        use_ams=True,
        timelapse=True,
        plate=2,
    )
    payload = json.loads(json.dumps(sent.call_args.args[0]))["print"]
    assert payload == {
        "sequence_id": payload["sequence_id"],
        "command": "project_file",
        "url": "file:///sdcard/test vase.gcode.3mf",
        "param": "Metadata/plate_2.gcode",
        "subtask_id": "0",
        "subtask_name": "test vase",
        "use_ams": True,
        "timelapse": True,
        "flow_cali": True,
        "bed_leveling": True,
        "layer_inspect": True,
        "vibration_cali": False,
    }


def test_mqtt_set_chamber_light_publishes_ledctrl(monkeypatch):
    mqtt = BambuMqttClient("127.0.0.1", "FAKE-SERIAL", "mock-code")
    sent = Mock()
    monkeypatch.setattr(mqtt, "_publish", sent)
    mqtt.set_chamber_light(True)
    mqtt.set_chamber_light(False)
    payloads = [json.loads(json.dumps(call.args[0]))["system"] for call in sent.call_args_list]
    assert payloads[0] == {
        "sequence_id": payloads[0]["sequence_id"],
        "command": "ledctrl",
        "led_node": "chamber_light",
        "led_mode": "on",
        "led_on_time": 500,
        "led_off_time": 500,
        "loop_times": 1,
        "interval_time": 1000,
    }
    assert payloads[1]["led_mode"] == "off"


def test_lan_client_implements_the_client_protocol_and_controls_light(monkeypatch):
    settings = Settings(
        _env_file=None, mode="lan", host="127.0.0.1", serial="FAKE-SERIAL", access_code="mock-code"
    )
    client = LanPrinterClient(settings)
    sent = Mock()
    monkeypatch.setattr(client._mqtt, "_publish", sent)
    client.set_chamber_light(False)
    payload = json.loads(json.dumps(sent.call_args.args[0]))["system"]
    assert (payload["command"], payload["led_node"], payload["led_mode"]) == (
        "ledctrl",
        "chamber_light",
        "off",
    )


@pytest.mark.parametrize(
    "line",
    [
        "M502",
        "n12 m0999",
        "M112",
        "M104 R301",
        "M190 S81",
        "M109 S301 S200",
        "M105\nM112",
        "G1 X1 M112",
        "M104 S3e2",
        "M140 S1e2",
    ],
)
def test_inline_rejects_unsafe_or_ambiguous_lines(line):
    with pytest.raises(ValueError):
        validate_inline_gcode(line)


def test_camera_sends_auth_and_reads_fragmented_frame(monkeypatch):
    client = BambuCameraClient("127.0.0.1", "mock-code")
    fake = Mock()
    jpeg = b"\xff\xd8payload\xff\xd9"
    stream = iter(
        [
            struct.pack("<I", len(jpeg))[:2],
            struct.pack("<I", len(jpeg))[2:] + bytes(12),
            jpeg[:3],
            jpeg[3:],
        ]
    )
    fake.recv.side_effect = lambda size: next(stream)
    fake.__enter__ = Mock(return_value=fake)
    fake.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(client, "_connect", lambda timeout: fake)
    assert client.capture_frame() == jpeg
    packet = fake.sendall.call_args.args[0]
    assert len(packet) == 80
    assert struct.unpack_from("<II", packet) == (0x40, 0x3000)
    assert packet[16:20] == b"bblp"
    assert packet[48:57] == b"mock-code"


def test_mqtt_subscribes_and_refreshes_without_opening_another_connection(monkeypatch):
    import ssl

    from a1mini.printer import mqtt_client

    backend = Mock()
    backend.loop_start.return_value = 0
    backend.publish.return_value.rc = 0
    monkeypatch.setattr(mqtt_client.mqtt, "Client", lambda *args: backend)
    client = BambuMqttClient("127.0.0.1", "FAKE-MINI", "mock-code", timeout=0.01)

    def loop_start():
        backend.on_connect(backend, None, None, 0, None)
        backend.on_subscribe(backend, None, 1, [SimpleNamespace(is_failure=False)], None)
        return 0

    def publish(topic, encoded):
        request = json.loads(encoded)
        if request.get("pushing", {}).get("command") == "pushall":
            report = b'{"print":{"command":"push_status","gcode_state":"IDLE","mc_percent":0}}'
            backend.on_message(
                backend, None, SimpleNamespace(topic=client.report_topic, payload=report)
            )
        return SimpleNamespace(rc=0)

    backend.loop_start.side_effect = loop_start
    backend.publish.side_effect = publish

    assert client.get_status().connected
    client.refresh()
    assert client.get_status().phase == "IDLE"
    backend.connect_async.assert_called_once_with("127.0.0.1", 8883, keepalive=30)
    backend.username_pw_set.assert_called_once_with("bblp", "mock-code")
    backend.subscribe.assert_called_once_with("device/FAKE-MINI/report")
    assert backend.tls_set_context.call_args.args[0].verify_mode == ssl.CERT_NONE
    assert {call.args[0] for call in backend.publish.call_args_list} == {"device/FAKE-MINI/request"}
    client.close()
    backend.loop_stop.assert_called_once()


def test_diagnostic_reports_three_protocols_and_route_troubleshooting(monkeypatch):
    from a1mini.printer import discovery

    mqtt = Mock()
    ftps = Mock()
    camera = Mock()
    ftps.test_connect.side_effect = OSError(errno.EHOSTUNREACH, "No route to host")
    camera.capture_frame.return_value = b"\xff\xd8example\xff\xd9"
    monkeypatch.setattr(discovery, "BambuFtpsClient", lambda *args, **kwargs: ftps)
    monkeypatch.setattr(discovery, "BambuCameraClient", lambda *args: camera)
    monkeypatch.setattr(discovery, "_local_ipv4", lambda: ["192.168.0.1"])
    result = discovery.diagnose_connection("127.0.0.1", "FAKE-MINI", "example", mqtt_client=mqtt)
    assert result.mqtt_connected and result.camera_connected
    assert result.camera_frame_bytes == 11
    assert result.host_reachable
    assert not result.ftps_connected and "経路" in result.ftps_detail
    assert result.local_ips == ["192.168.0.1"]
    assert "2.4 GHz" in " ".join(result.troubleshooting)
    assert "ローカルネットワーク" in " ".join(result.troubleshooting)
    assert "example" not in result.model_dump_json()


def test_ftps_storbinary_and_retrbinary_skip_tls_unwrap(monkeypatch):
    import io

    ftp = ImplicitFTP_TLS()
    ftp.voidcmd = Mock(return_value="200 OK")
    ftp.voidresp = Mock(return_value="226 Transfer complete")

    upload_conn = Mock()
    upload_conn.__enter__ = Mock(return_value=upload_conn)
    upload_conn.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(ftp, "transfercmd", lambda cmd, rest=None: upload_conn)

    resp = ftp.storbinary("STOR /test.gcode.3mf", io.BytesIO(b"hello bambu"), blocksize=5)
    assert resp == "226 Transfer complete"
    assert [call.args[0] for call in upload_conn.sendall.call_args_list] == [
        b"hello",
        b" bamb",
        b"u",
    ]
    upload_conn.unwrap.assert_not_called()

    chunks = iter([b"abc", b"def", b""])
    download_conn = Mock()
    download_conn.recv.side_effect = lambda size: next(chunks)
    download_conn.__enter__ = Mock(return_value=download_conn)
    download_conn.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(ftp, "transfercmd", lambda cmd, rest=None: download_conn)

    buf = io.BytesIO()
    resp_dl = ftp.retrbinary("RETR /test.gcode.3mf", buf.write)
    assert resp_dl == "226 Transfer complete"
    assert buf.getvalue() == b"abcdef"
    download_conn.unwrap.assert_not_called()


def test_mqtt_parses_live_a1mini_snapshot_with_info_and_vt_tray():
    mqtt = BambuMqttClient("127.0.0.1", "FAKE-A1MINI", "mock-code")
    mqtt.ingest_report(
        {
            "info": {
                "command": "get_version",
                "module": [
                    {"name": "ota", "sw_ver": "01.09.00.00", "hw_ver": "OTA"},
                    {"name": "esp32", "sw_ver": "01.16.43.28", "hw_ver": "AP07"},
                ],
            }
        }
    )
    mqtt.ingest_report(
        {
            "print": {
                "gcode_state": "FINISH",
                "stg_cur": 255,
                "mc_percent": 100,
                "layer_num": 25,
                "total_layer_num": 25,
                "nozzle_temper": 23.625,
                "nozzle_target_temper": 0,
                "bed_temper": 23.125,
                "bed_target_temper": 0,
                "nozzle_diameter": "0.4",
                "nozzle_type": "stainless_steel",
                "cooling_fan_speed": "0",
                "spd_lvl": 2,
                "sdcard": True,
                "lights_report": [{"node": "chamber_light", "mode": "off"}],
                "hms": [],
                "subtask_name": "Sample.gcode.3mf",
                "gcode_file": "",
                "vt_tray": {
                    "tray_info_idx": "GFA00",
                    "tray_type": "PLA",
                    "tray_color": "FFFFFFFF",
                    "nozzle_temp_min": "190",
                    "nozzle_temp_max": "240",
                    "k": 0.019999999552965164,
                },
            }
        }
    )
    status = mqtt.get_status(connect=False)
    assert status.phase == "FINISH"
    assert status.firmware_version == "01.09.00.00"
    assert status.nozzle_diameter_mm == 0.4
    assert status.nozzle_type == "stainless_steel"
    assert status.chamber_light is False
    assert status.sd_present is True
    assert status.external_spool == {
        "material": "PLA",
        "color": "#FFFFFF",
        "tray_info_idx": "GFA00",
        "nozzle_temp_min_c": 190,
        "nozzle_temp_max_c": 240,
        "k": 0.02,
    }
