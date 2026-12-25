"""Persistent Bambu MQTT transport and incremental status decoding."""

import json
import re
from collections.abc import Sequence
from copy import deepcopy
from datetime import UTC, datetime
from itertools import count
from math import isfinite
from threading import Condition, Event, Lock
from time import monotonic

import paho.mqtt.client as mqtt

from a1mini.models import SPEED_LABELS, CalibrationConfig, PrinterStatus

from .base import SPEED, print_filename, validate_inline_gcode
from .ftps_client import bambu_tls_context

STAGE_PHASES = {
    1: "BED_LEVELING",
    2: "PREHEATING",
    3: "VIBRATION_CALIBRATION",
    7: "PREHEATING",
    8: "FLOW_CALIBRATION",
    19: "FLOW_CALIBRATION",
    25: "VIBRATION_CALIBRATION",
}
STATE_PHASES = {
    "IDLE": "IDLE",
    "RUNNING": "PRINTING",
    "PRINTING": "PRINTING",
    "PREPARE": "PREHEATING",
    "SLICING": "PREHEATING",
    "PAUSE": "PAUSED",
    "PAUSED": "PAUSED",
    "FINISH": "FINISH",
    "FAILED": "FAILED",
    "CANCELLED": "CANCELLED",
    "CANCELED": "CANCELLED",
    "STOP": "CANCELLED",
}


def _merge(target: dict, delta: dict) -> None:
    for key, value in delta.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _merge(target[key], value)
        else:
            target[key] = deepcopy(value)


def _number(value, *, integer=False, minimum=None, maximum=None):
    if isinstance(value, bool):
        return None
    try:
        value = int(value) if integer else float(value)
        if (
            not isfinite(value)
            or (minimum is not None and value < minimum)
            or (maximum is not None and value > maximum)
        ):
            return None
    except (TypeError, ValueError, OverflowError):
        return None
    return value


def _text(value) -> str | None:
    return str(value) if isinstance(value, str | int) else None


def _status(report: dict, connected: bool, updated_at: datetime | None) -> PrinterStatus:
    data = report.get("print", {})
    state = _text(data.get("gcode_state")) or "unknown"
    stage = _number(data.get("stg_cur"), integer=True)
    phase = STATE_PHASES.get(state.upper(), "UNKNOWN")
    if phase in {"PRINTING", "PREHEATING", "UNKNOWN"}:
        phase = STAGE_PHASES.get(stage, phase)
    speed = _number(data.get("spd_lvl"), integer=True, minimum=1, maximum=4)
    fan = _number(data.get("cooling_fan_speed"), minimum=0, maximum=15)
    remaining = _number(data.get("mc_remaining_time"), integer=True, minimum=0)
    info = report.get("info", {})
    modules = info.get("module", [])
    firmware = _text(data.get("firmware_version"))
    if firmware is None and isinstance(modules, list):
        versions = {
            item.get("name"): _text(item.get("sw_ver"))
            for item in modules
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        }
        firmware = next(
            (versions[name] for name in ("ota", "rv1126", "esp32") if versions.get(name)), None
        )
    lights = data.get("lights_report")
    chamber = (
        next(
            (
                item.get("mode") == "on"
                for item in lights
                if isinstance(item, dict)
                and item.get("node") in {"chamber_light", "camera_light", "chamber_light2"}
            ),
            None,
        )
        if isinstance(lights, list)
        else None
    )
    hms = data.get("hms")
    ams = data.get("ams", {})
    sd = data.get("sdcard")
    vt_tray = data.get("vt_tray")
    external_spool = None
    if isinstance(vt_tray, dict) and (
        _text(vt_tray.get("tray_type")) or vt_tray.get("tray_info_idx")
    ):
        raw_color = str(vt_tray.get("tray_color") or "").strip().lstrip("#")
        color_hex = (
            f"#{raw_color[:6].upper()}"
            if len(raw_color) in {6, 8} and all(c in "0123456789abcdefABCDEF" for c in raw_color)
            else None
        )
        k_val = _number(vt_tray.get("k"))
        external_spool = {
            "material": _text(vt_tray.get("tray_type")) or "",
            "color": color_hex,
            "tray_info_idx": _text(vt_tray.get("tray_info_idx")),
            "nozzle_temp_min_c": _number(vt_tray.get("nozzle_temp_min"), integer=True, minimum=0),
            "nozzle_temp_max_c": _number(vt_tray.get("nozzle_temp_max"), integer=True, minimum=0),
            "k": round(k_val, 4) if k_val is not None else None,
        }
    return PrinterStatus(
        mode="lan",
        connected=connected,
        state=state,
        phase=phase,
        stage=stage,
        progress_percent=_number(data.get("mc_percent"), minimum=0, maximum=100),
        nozzle_temp_c=_number(data.get("nozzle_temper")),
        nozzle_target_c=_number(data.get("nozzle_target_temper")),
        bed_temp_c=_number(data.get("bed_temper")),
        bed_target_c=_number(data.get("bed_target_temper")),
        layer_num=_number(data.get("layer_num"), integer=True, minimum=0),
        total_layer_num=_number(data.get("total_layer_num"), integer=True, minimum=0),
        filename=_text(data.get("gcode_file")),
        subtask_name=_text(data.get("subtask_name")),
        remaining_time_s=remaining * 60 if remaining is not None else None,
        speed_level=speed,
        speed_label=SPEED_LABELS.get(speed),
        fan_part_percent=round(fan * 100 / 15, 1) if fan is not None else None,
        nozzle_diameter_mm=_number(data.get("nozzle_diameter")),
        nozzle_type=_text(data.get("nozzle_type")),
        external_spool=external_spool,
        firmware_version=firmware,
        wifi_signal=_text(data.get("wifi_signal")),
        chamber_light=chamber,
        hms_errors=[item for item in hms if isinstance(item, dict)]
        if isinstance(hms, list)
        else [],
        sd_present=(sd is True or sd == 1 or str(sd).lower() in {"1", "true", "present", "normal"}),
        ams_enabled=bool(ams.get("ams")) if isinstance(ams, dict) else False,
        updated_at=updated_at,
        raw_print_keys=sorted(data),
    )


class BambuMqttClient:
    def __init__(
        self,
        host: str,
        serial: str,
        access_code: str,
        *,
        port: int = 8883,
        timeout: float = 5.0,
    ):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", serial):
            raise ValueError("Invalid printer serial")
        self.host = host
        self.port = port
        self.timeout = timeout
        self.report_topic = f"device/{serial}/report"
        self.request_topic = f"device/{serial}/request"
        self._connection_lock = Lock()
        self._request_lock = Lock()
        self._changed = Condition()
        self._subscribed = Event()
        self._connected = Event()
        self._report_received = Event()
        self._info_received = Event()
        self._report: dict = {}
        self._report_count = 0
        self._updated_at: datetime | None = None
        self._sequence = count(1)
        self._started = False
        self._closed = False
        self._client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self._client.username_pw_set("bblp", access_code)
        self._client.tls_set_context(bambu_tls_context())
        self._client.reconnect_delay_set(min_delay=1, max_delay=30)
        self._client.connect_timeout = timeout
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_subscribe = self._on_subscribe
        self._client.on_message = self._on_message

    @property
    def report(self) -> dict:
        with self._changed:
            return deepcopy(self._report)

    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    def _payload(self, section: str, command: str, **fields) -> dict:
        return {section: {"sequence_id": str(next(self._sequence)), "command": command, **fields}}

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code == 0:
            self._connected.set()
            client.subscribe(self.report_topic)

    def _on_subscribe(self, client, userdata, mid, reason_codes, properties):
        if reason_codes and all(not reason.is_failure for reason in reason_codes):
            self._subscribed.set()
            client.publish(self.request_topic, json.dumps(self._payload("pushing", "pushall")))
            client.publish(self.request_topic, json.dumps(self._payload("info", "get_version")))

    def _on_disconnect(self, client, userdata, flags, reason_code, properties):
        self._subscribed.clear()
        self._connected.clear()
        self._report_received.clear()
        self._info_received.clear()

    def _on_message(self, client, userdata, message):
        if message.topic != self.report_topic:
            return
        try:
            data = json.loads(message.payload)
        except (UnicodeError, ValueError):
            return
        self.ingest_report(data)

    def ingest_report(self, report: dict) -> None:
        if not isinstance(report, dict):
            return
        delta = {key: report[key] for key in ("print", "info") if isinstance(report.get(key), dict)}
        with self._changed:
            _merge(self._report, delta)
            if isinstance(delta.get("info"), dict) and delta["info"].get("module"):
                self._info_received.set()
            if delta.get("print", {}).keys() - {"sequence_id", "command", "result", "reason"}:
                self._updated_at = datetime.now(UTC)
                self._report_count += 1
                self._report_received.set()
                self._changed.notify_all()

    def _connect(self, timeout: float | None = None) -> None:
        with self._connection_lock:
            if self._closed:
                raise ConnectionError("MQTT client is closed")
            if not self._started:
                self._client.connect_async(self.host, self.port, keepalive=30)
                if self._client.loop_start() != mqtt.MQTT_ERR_SUCCESS:
                    raise ConnectionError("MQTT network loop could not start")
                self._started = True
        if not self._subscribed.wait(self.timeout if timeout is None else timeout):
            raise TimeoutError("MQTT connection or report subscription timed out")

    def refresh(self, timeout: float | None = None) -> None:
        timeout = self.timeout if timeout is None else timeout
        with self._request_lock:
            deadline = monotonic() + timeout
            self._connect(timeout)
            with self._changed:
                previous = self._report_count
                message = self._client.publish(
                    self.request_topic,
                    json.dumps(self._payload("pushing", "pushall")),
                )
                if message.rc != mqtt.MQTT_ERR_SUCCESS:
                    raise ConnectionError("MQTT status request could not be published")
                if not self._changed.wait_for(
                    lambda: self._report_count > previous, timeout=max(0, deadline - monotonic())
                ):
                    raise TimeoutError("MQTT status report timed out")

    def get_status(self, *, connect: bool = True) -> PrinterStatus:
        if connect:
            deadline = monotonic() + self.timeout
            try:
                self._connect()
                if self._report_received.wait(max(0, deadline - monotonic())):
                    if not self._info_received.is_set():
                        self._info_received.wait(min(0.6, max(0, deadline - monotonic())))
            except (ConnectionError, TimeoutError):
                pass
        with self._changed:
            return _status(
                self._report,
                self.connected and self._report_received.is_set(),
                self._updated_at,
            )

    def _publish(self, payload: dict) -> None:
        self._connect()
        with self._request_lock:
            message = self._client.publish(self.request_topic, json.dumps(payload))
            if message.rc != mqtt.MQTT_ERR_SUCCESS:
                raise ConnectionError("MQTT command could not be published")
            message.wait_for_publish(timeout=self.timeout)
            if not message.is_published():
                raise TimeoutError("MQTT command publication timed out")

    def _command(self, command: str, **fields) -> None:
        self._publish(self._payload("print", command, **fields))

    def start_project_file(
        self,
        remote_filename: str,
        calibration: CalibrationConfig,
        use_ams: bool = False,
        timelapse: bool = False,
        plate: int = 1,
    ) -> None:
        if type(plate) is not int or plate < 1:
            raise ValueError("Plate must be a positive integer")
        filename = print_filename(remote_filename)
        self._command(
            "project_file",
            url=f"file:///sdcard/{filename}",
            param=f"Metadata/plate_{plate}.gcode",
            subtask_id="0",
            subtask_name=filename.removesuffix(".gcode.3mf"),
            use_ams=use_ams,
            timelapse=timelapse,
            flow_cali=calibration.flow_dynamics_calibration,
            bed_leveling=calibration.bed_leveling,
            layer_inspect=True,
            vibration_cali=calibration.vibration_calibration and not calibration.fast_start,
        )

    def pause(self) -> None:
        self._command("pause")

    def resume(self) -> None:
        self._command("resume")

    def stop(self) -> None:
        self._command("stop")

    def set_speed_level(self, level: int) -> None:
        self._command("print_speed", param=str(SPEED.validate_python(level)))

    def set_chamber_light(self, on: bool) -> None:
        # The camera light is an LED node driven through the system section;
        # the timing fields are always present as the protocol requires them.
        self._publish(
            self._payload(
                "system",
                "ledctrl",
                led_node="chamber_light",
                led_mode="on" if on else "off",
                led_on_time=500,
                led_off_time=500,
                loop_times=1,
                interval_time=1000,
            )
        )

    def send_gcode_line(self, line: str) -> None:
        self._command("gcode_line", param=validate_inline_gcode(line) + "\n")

    def send_gcode_lines(self, lines: Sequence[str], *, max_bytes: int = 450) -> None:
        validated = [validate_inline_gcode(line) for line in lines]
        batch: list[str] = []
        batch_bytes = 0
        for line in validated:
            encoded_len = len(line) + 1
            if batch and batch_bytes + encoded_len > max_bytes:
                self._command("gcode_line", param="\n".join(batch) + "\n")
                batch = []
                batch_bytes = 0
            batch.append(line)
            batch_bytes += encoded_len
        if batch:
            self._command("gcode_line", param="\n".join(batch) + "\n")

    def close(self) -> None:
        with self._connection_lock:
            if self._closed:
                return
            self._closed = True
            if self._started:
                self._client.disconnect()
                self._client.loop_stop()
        self._connected.clear()
        self._report_received.clear()
        self._info_received.clear()
        self._subscribed.clear()
