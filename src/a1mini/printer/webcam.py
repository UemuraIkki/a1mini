"""Local V4L2 USB webcam discovery, DHT normalization, and shared MJPEG streaming."""

from __future__ import annotations

import errno
import fcntl
import os
import re
import shutil
import signal
import struct
import subprocess
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from threading import Condition, Lock, Thread, current_thread
from time import monotonic
from typing import BinaryIO

MAX_FRAME_BYTES = 16 * 1024 * 1024
WEBCAM_BOUNDARY = "a1benchframe"
VALID_ROTATIONS = (0, 90, 180, 270)
_GST_FLIP_METHOD: dict[int, str] = {
    90: "clockwise",
    180: "rotate-180",
    270: "counterclockwise",
}
_FFMPEG_ROTATE_VF: dict[int, str] = {
    90: "transpose=1",
    180: "hflip,vflip",
    270: "transpose=2",
}

_DEVICE_RE = re.compile(r"^/dev/(?:video\d+|v4l/by-(?:id|path)/[A-Za-z0-9._:+@-]+)$")
_RESOLUTION_RE = re.compile(r"^(\d{3,4})x(\d{3,4})$")
_VIDEO_NAME_RE = re.compile(r"^video(\d+)$")
_BY_ID_INDEX_RE = re.compile(r"-video-index\d+$")
_SLUG_RE = re.compile(r"[^a-z0-9]+")

# Linux V4L2 ioctl constants for VIDIOC_QUERYCAP.
_VIDIOC_QUERYCAP = (2 << 30) | (104 << 16) | (ord("V") << 8) | 0
_V4L2_CAP_VIDEO_CAPTURE = 0x00000001
_V4L2_CAP_DEVICE_CAPS = 0x80000000

# Standard ITU-T T.81 Annex K.3 / MJPEG Huffman tables (420 bytes).
# Logitech C270 and similar UVC cameras emit MJPG frames omitting the DHT segment.
_STD_DC_LUM_BITS = bytes([0, 1, 5, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0])
_STD_DC_LUM_VALS = bytes([0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11])
_STD_DC_CHM_BITS = bytes([0, 3, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0])
_STD_DC_CHM_VALS = bytes([0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11])
_STD_AC_LUM_BITS = bytes([0, 2, 1, 3, 3, 2, 4, 3, 5, 5, 4, 4, 0, 0, 1, 0x7D])
_STD_AC_LUM_VALS = bytes(
    [
        0x01, 0x02, 0x03, 0x00, 0x04, 0x11, 0x05, 0x12,
        0x21, 0x31, 0x41, 0x06, 0x13, 0x51, 0x61, 0x07,
        0x22, 0x71, 0x14, 0x32, 0x81, 0x91, 0xA1, 0x08,
        0x23, 0x42, 0xB1, 0xC1, 0x15, 0x52, 0xD1, 0xF0,
        0x24, 0x33, 0x62, 0x72, 0x82, 0x09, 0x0A, 0x16,
        0x17, 0x18, 0x19, 0x1A, 0x25, 0x26, 0x27, 0x28,
        0x29, 0x2A, 0x34, 0x35, 0x36, 0x37, 0x38, 0x39,
        0x3A, 0x43, 0x44, 0x45, 0x46, 0x47, 0x48, 0x49,
        0x4A, 0x53, 0x54, 0x55, 0x56, 0x57, 0x58, 0x59,
        0x5A, 0x63, 0x64, 0x65, 0x66, 0x67, 0x68, 0x69,
        0x6A, 0x73, 0x74, 0x75, 0x76, 0x77, 0x78, 0x79,
        0x7A, 0x83, 0x84, 0x85, 0x86, 0x87, 0x88, 0x89,
        0x8A, 0x92, 0x93, 0x94, 0x95, 0x96, 0x97, 0x98,
        0x99, 0x9A, 0xA2, 0xA3, 0xA4, 0xA5, 0xA6, 0xA7,
        0xA8, 0xA9, 0xAA, 0xB2, 0xB3, 0xB4, 0xB5, 0xB6,
        0xB7, 0xB8, 0xB9, 0xBA, 0xC2, 0xC3, 0xC4, 0xC5,
        0xC6, 0xC7, 0xC8, 0xC9, 0xCA, 0xD2, 0xD3, 0xD4,
        0xD5, 0xD6, 0xD7, 0xD8, 0xD9, 0xDA, 0xE1, 0xE2,
        0xE3, 0xE4, 0xE5, 0xE6, 0xE7, 0xE8, 0xE9, 0xEA,
        0xF1, 0xF2, 0xF3, 0xF4, 0xF5, 0xF6, 0xF7, 0xF8,
        0xF9, 0xFA,
    ]
)
_STD_AC_CHM_BITS = bytes([0, 2, 1, 2, 4, 4, 3, 4, 7, 5, 4, 4, 0, 1, 2, 0x77])
_STD_AC_CHM_VALS = bytes(
    [
        0x00, 0x01, 0x02, 0x03, 0x11, 0x04, 0x05, 0x21,
        0x31, 0x06, 0x12, 0x41, 0x51, 0x07, 0x61, 0x71,
        0x13, 0x22, 0x32, 0x81, 0x08, 0x14, 0x42, 0x91,
        0xA1, 0xB1, 0xC1, 0x09, 0x23, 0x33, 0x52, 0xF0,
        0x15, 0x62, 0x72, 0xD1, 0x0A, 0x16, 0x24, 0x34,
        0xE1, 0x25, 0xF1, 0x17, 0x18, 0x19, 0x1A, 0x26,
        0x27, 0x28, 0x29, 0x2A, 0x35, 0x36, 0x37, 0x38,
        0x39, 0x3A, 0x43, 0x44, 0x45, 0x46, 0x47, 0x48,
        0x49, 0x4A, 0x53, 0x54, 0x55, 0x56, 0x57, 0x58,
        0x59, 0x5A, 0x63, 0x64, 0x65, 0x66, 0x67, 0x68,
        0x69, 0x6A, 0x73, 0x74, 0x75, 0x76, 0x77, 0x78,
        0x79, 0x7A, 0x82, 0x83, 0x84, 0x85, 0x86, 0x87,
        0x88, 0x89, 0x8A, 0x92, 0x93, 0x94, 0x95, 0x96,
        0x97, 0x98, 0x99, 0x9A, 0xA2, 0xA3, 0xA4, 0xA5,
        0xA6, 0xA7, 0xA8, 0xA9, 0xAA, 0xB2, 0xB3, 0xB4,
        0xB5, 0xB6, 0xB7, 0xB8, 0xB9, 0xBA, 0xC2, 0xC3,
        0xC4, 0xC5, 0xC6, 0xC7, 0xC8, 0xC9, 0xCA, 0xD2,
        0xD3, 0xD4, 0xD5, 0xD6, 0xD7, 0xD8, 0xD9, 0xDA,
        0xE2, 0xE3, 0xE4, 0xE5, 0xE6, 0xE7, 0xE8, 0xE9,
        0xEA, 0xF2, 0xF3, 0xF4, 0xF5, 0xF6, 0xF7, 0xF8,
        0xF9, 0xFA,
    ]
)

_DHT_BODY = (
    b"\x00" + _STD_DC_LUM_BITS + _STD_DC_LUM_VALS
    + b"\x01" + _STD_DC_CHM_BITS + _STD_DC_CHM_VALS
    + b"\x10" + _STD_AC_LUM_BITS + _STD_AC_LUM_VALS
    + b"\x11" + _STD_AC_CHM_BITS + _STD_AC_CHM_VALS
)
STANDARD_MJPEG_DHT = b"\xff\xc4" + struct.pack(">H", len(_DHT_BODY) + 2) + _DHT_BODY


def validate_webcam_device(value: str) -> str:
    """Validate an empty auto-detect marker, 'off', or a safe V4L2 device path."""
    cleaned = value.strip()
    if cleaned in {"", "off"}:
        return cleaned
    if ".." in cleaned or not _DEVICE_RE.fullmatch(cleaned):
        raise ValueError(
            "Webcam device must be empty (auto), 'off', /dev/videoN, or /dev/v4l/by-{id,path}/..."
        )
    return cleaned


def parse_resolution(value: str) -> tuple[int, int]:
    """Validate a WIDTHxHEIGHT webcam resolution string."""
    match = _RESOLUTION_RE.fullmatch(value.strip())
    if not match:
        raise ValueError("Webcam resolution must match WIDTHxHEIGHT (e.g. 1280x720)")
    width, height = int(match.group(1)), int(match.group(2))
    if not (160 <= width <= 3840 and 120 <= height <= 2160):
        raise ValueError("Webcam resolution must be within 160x120 to 3840x2160")
    return width, height


def validate_webcam_rotation(value: int) -> int:
    """Validate webcam rotation angle in degrees (0, 90, 180, or 270)."""
    if isinstance(value, bool) or value not in VALID_ROTATIONS:
        raise ValueError("Webcam rotation must be 0, 90, 180, or 270")
    return int(value)


def ensure_jpeg_huffman_tables(frame: bytes) -> bytes:
    """Insert standard ITU-T T.81 MJPEG DHT tables before SOS when absent."""
    if not frame.startswith(b"\xff\xd8"):
        raise ValueError("Webcam frame is missing JPEG SOI marker")
    pos = 2
    length = len(frame)
    while pos < length:
        if frame[pos] != 0xFF:
            raise ValueError("Malformed JPEG marker stream")
        while pos < length and frame[pos] == 0xFF:
            pos += 1
        if pos >= length:
            break
        marker = frame[pos]
        pos += 1
        if marker == 0xC4:  # DHT already present
            return frame
        if marker == 0xDA:  # SOS: insert DHT right before the marker bytes
            return frame[: pos - 2] + STANDARD_MJPEG_DHT + frame[pos - 2 :]
        if marker == 0xD9:  # EOI before SOS
            raise ValueError("JPEG frame ended before start of scan")
        if marker == 0x00 or marker == 0x01 or 0xD0 <= marker <= 0xD7:
            continue
        if pos + 2 > length:
            raise ValueError("Truncated JPEG marker length")
        seg_len = struct.unpack_from(">H", frame, pos)[0]
        if seg_len < 2 or pos + seg_len > length:
            raise ValueError("Invalid JPEG marker segment length")
        pos += seg_len
    raise ValueError("JPEG frame is missing start of scan marker")


def _read_exact(stream: BinaryIO, size: int) -> bytes:
    received = bytearray()
    while len(received) < size:
        chunk = stream.read(size - len(received))
        if not chunk:
            return bytes(received)
        received.extend(chunk)
    return bytes(received)


def _normalize_jpeg_frame(raw: bytes) -> bytes:
    frame = raw.rstrip(b"\r\n")
    if not 4 <= len(frame) <= MAX_FRAME_BYTES:
        raise ValueError("Webcam returned an invalid JPEG frame size")
    if not (frame.startswith(b"\xff\xd8") and frame.endswith(b"\xff\xd9")):
        raise ValueError("Webcam frame is missing JPEG markers")
    return ensure_jpeg_huffman_tables(frame)


def iter_multipart_jpeg_frames(
    stream: BinaryIO,
    boundary: str = WEBCAM_BOUNDARY,
) -> Iterator[bytes]:
    """Yield complete normalized JPEG frames from a multipart/x-mixed-replace stream."""
    marker = f"--{boundary}".encode("ascii")
    at_boundary = False
    while True:
        if not at_boundary:
            line = stream.readline(4096)
            if not line:
                return
            stripped = line.strip()
            if not stripped:
                continue
            if stripped == marker + b"--":
                return
            if stripped != marker:
                continue
        at_boundary = False

        content_length: int | None = None
        while True:
            header = stream.readline(4096)
            if not header:
                return
            header_stripped = header.strip()
            if not header_stripped:
                break
            key, sep, value = header_stripped.partition(b":")
            if sep and key.strip().lower() == b"content-length":
                try:
                    parsed = int(value.strip())
                except ValueError:
                    raise ValueError("Invalid multipart Content-Length header") from None
                if not 0 < parsed <= MAX_FRAME_BYTES:
                    raise ValueError("Multipart JPEG Content-Length out of range")
                content_length = parsed

        if content_length is not None:
            payload = _read_exact(stream, content_length)
            if len(payload) < content_length:
                return
            yield _normalize_jpeg_frame(payload)
            continue

        # Boundary-delimited fallback when Content-Length is omitted.
        buffer = bytearray()
        needle = b"\r\n" + marker
        while len(buffer) <= MAX_FRAME_BYTES:
            chunk = stream.readline(65536)
            if not chunk:
                if buffer:
                    yield _normalize_jpeg_frame(bytes(buffer))
                return
            chunk_stripped = chunk.strip()
            if chunk_stripped in {marker, marker + b"--"}:
                if buffer:
                    yield _normalize_jpeg_frame(bytes(buffer))
                if chunk_stripped == marker + b"--":
                    return
                at_boundary = True
                break
            buffer.extend(chunk)
            idx = buffer.find(needle)
            if idx != -1:
                yield _normalize_jpeg_frame(bytes(buffer[:idx]))
                at_boundary = True
                break
        else:
            raise ValueError("Multipart JPEG frame exceeded maximum size")


@dataclass(frozen=True)
class WebcamDevice:
    id: str
    label: str
    device: str
    real_device: str
    available: bool
    detail: str = ""


def _read_v4l2_caps(dev_path: Path) -> tuple[bool, str | None]:
    """Return (is_capture_device, card_name) via VIDIOC_QUERYCAP."""
    fd = os.open(dev_path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        buf = bytearray(104)
        fcntl.ioctl(fd, _VIDIOC_QUERYCAP, buf)
    finally:
        os.close(fd)
    _driver, card, _bus, _version, caps, dev_caps = struct.unpack_from("16s32s32sIII", buf, 0)
    eff_caps = dev_caps if (caps & _V4L2_CAP_DEVICE_CAPS) else caps
    card_name = card.rstrip(b"\0").decode("utf-8", errors="replace").strip() or None
    return bool(eff_caps & _V4L2_CAP_VIDEO_CAPTURE), card_name


def _make_slug(text: str) -> str:
    slug = _SLUG_RE.sub("-", text.lower()).strip("-")
    return slug or "camera"


def _device_id(by_id_path: Path | None, label: str, node_name: str, used: set[str]) -> str:
    if by_id_path is not None:
        base = _BY_ID_INDEX_RE.sub("", by_id_path.name)
    else:
        base = f"{label}-{node_name}"
    slug = _make_slug(base)
    candidate = slug if slug.startswith("usb-") else f"usb-{slug}"
    if candidate not in used:
        used.add(candidate)
        return candidate
    suffix = 2
    while f"{candidate}-{suffix}" in used:
        suffix += 1
    unique = f"{candidate}-{suffix}"
    used.add(unique)
    return unique


def _read_text_or_empty(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def discover_usb_cameras(
    *,
    configured_device: str = "",
    sysfs_root: Path = Path("/sys/class/video4linux"),
    by_id_root: Path = Path("/dev/v4l/by-id"),
) -> list[WebcamDevice]:
    """Discover V4L2 video capture devices from sysfs and /dev/v4l/by-id."""
    cleaned = validate_webcam_device(configured_device)
    if cleaned == "off":
        return []

    by_real_path: dict[str, Path] = {}
    if by_id_root.exists():
        for entry in sorted(by_id_root.iterdir(), key=lambda item: item.name):
            if not entry.is_symlink():
                continue
            try:
                resolved = str(entry.resolve(strict=True))
            except OSError:
                continue
            by_real_path.setdefault(resolved, entry)

    devices: list[WebcamDevice] = []
    used_ids: set[str] = set()

    if sysfs_root.exists():
        nodes: list[tuple[int, Path]] = []
        for entry in sysfs_root.iterdir():
            match = _VIDEO_NAME_RE.fullmatch(entry.name)
            if match:
                nodes.append((int(match.group(1)), entry))
        for _, node in sorted(nodes, key=lambda item: item[0]):
            real_path = Path("/dev") / node.name
            real_str = str(real_path)
            by_id_path = by_real_path.get(real_str)
            preferred = str(by_id_path) if by_id_path is not None else real_str
            sysfs_label = _read_text_or_empty(node / "name")
            sysfs_index = _read_text_or_empty(node / "index")
            try:
                is_capture, card_name = _read_v4l2_caps(real_path)
            except PermissionError:
                if sysfs_index and sysfs_index != "0":
                    continue
                label = sysfs_label or node.name
                cam_id = _device_id(by_id_path, label, node.name, used_ids)
                devices.append(
                    WebcamDevice(
                        id=cam_id,
                        label=label,
                        device=preferred,
                        real_device=real_str,
                        available=False,
                        detail=f"Permission denied ({real_str})",
                    )
                )
                continue
            except OSError as exc:
                if exc.errno in {errno.ENOENT, errno.ENODEV}:
                    continue
                if sysfs_index and sysfs_index != "0":
                    continue
                label = sysfs_label or node.name
                cam_id = _device_id(by_id_path, label, node.name, used_ids)
                devices.append(
                    WebcamDevice(
                        id=cam_id,
                        label=label,
                        device=preferred,
                        real_device=real_str,
                        available=False,
                        detail=f"Unavailable ({real_str})",
                    )
                )
                continue

            if not is_capture:
                continue
            label = card_name or sysfs_label or node.name
            cam_id = _device_id(by_id_path, label, node.name, used_ids)
            devices.append(
                WebcamDevice(
                    id=cam_id,
                    label=label,
                    device=preferred,
                    real_device=real_str,
                    available=True,
                    detail=real_str,
                )
            )

    if cleaned:
        configured_real = cleaned
        try:
            configured_real = str(Path(cleaned).resolve(strict=False))
        except OSError:
            pass
        match_index = next(
            (
                idx
                for idx, item in enumerate(devices)
                if item.device == cleaned or item.real_device == configured_real
            ),
            None,
        )
        if match_index is not None:
            selected = devices.pop(match_index)
            devices.insert(0, selected)
        else:
            path = Path(cleaned)
            available = False
            detail = f"Not found ({cleaned})"
            label = path.name
            if path.exists():
                try:
                    is_capture, card_name = _read_v4l2_caps(path)
                except PermissionError:
                    detail = f"Permission denied ({cleaned})"
                except OSError:
                    detail = f"Unavailable ({cleaned})"
                else:
                    if is_capture:
                        available = True
                        detail = str(path.resolve(strict=False))
                        label = card_name or path.name
                    else:
                        detail = f"Not a video capture device ({cleaned})"
            cam_id = _device_id(
                path if "by-id" in cleaned else None,
                label,
                path.name,
                used_ids,
            )
            devices.insert(
                0,
                WebcamDevice(
                    id=cam_id,
                    label=label,
                    device=cleaned,
                    real_device=configured_real,
                    available=available,
                    detail=detail,
                ),
            )

    return devices


def _pipeline_commands(
    device: str,
    width: int,
    height: int,
    fps: int,
    rotation: int = 0,
) -> list[list[str]]:
    angle = validate_webcam_rotation(rotation)
    flip_method = _GST_FLIP_METHOD.get(angle)
    ffmpeg_vf = _FFMPEG_ROTATE_VF.get(angle)
    commands: list[list[str]] = []
    gst = shutil.which("gst-launch-1.0")
    if gst:
        jpeg_tail = (
            [
                "jpegparse",
                "!",
                "jpegdec",
                "!",
                "videoflip",
                f"method={flip_method}",
                "!",
                "jpegenc",
                "quality=85",
            ]
            if flip_method
            else ["jpegparse"]
        )
        raw_flip = ["videoflip", f"method={flip_method}", "!"] if flip_method else []
        commands.append(
            [
                gst,
                "-q",
                "v4l2src",
                f"device={device}",
                "!",
                f"image/jpeg,width={width},height={height},framerate={fps}/1",
                "!",
                *jpeg_tail,
                "!",
                "multipartmux",
                f"boundary={WEBCAM_BOUNDARY}",
                "!",
                "fdsink",
                "fd=1",
            ]
        )
        commands.append(
            [
                gst,
                "-q",
                "v4l2src",
                f"device={device}",
                "!",
                "image/jpeg",
                "!",
                *jpeg_tail,
                "!",
                "multipartmux",
                f"boundary={WEBCAM_BOUNDARY}",
                "!",
                "fdsink",
                "fd=1",
            ]
        )
        commands.append(
            [
                gst,
                "-q",
                "v4l2src",
                f"device={device}",
                "!",
                "videoconvert",
                "!",
                "videoscale",
                "!",
                f"video/x-raw,width={width},height={height}",
                "!",
                "videorate",
                "!",
                f"video/x-raw,framerate={fps}/1",
                "!",
                *raw_flip,
                "jpegenc",
                "quality=85",
                "!",
                "multipartmux",
                f"boundary={WEBCAM_BOUNDARY}",
                "!",
                "fdsink",
                "fd=1",
            ]
        )
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        codec_args = (
            ["-vf", ffmpeg_vf, "-c:v", "mjpeg", "-q:v", "5"] if ffmpeg_vf else ["-c:v", "copy"]
        )
        commands.append(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "v4l2",
                "-input_format",
                "mjpeg",
                "-video_size",
                f"{width}x{height}",
                "-framerate",
                str(fps),
                "-i",
                device,
                *codec_args,
                "-f",
                "mpjpeg",
                "-boundary_tag",
                WEBCAM_BOUNDARY,
                "pipe:1",
            ]
        )
    return commands


def _terminate_process_group(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except OSError:
        proc.terminate()
    try:
        proc.wait(timeout=2.0)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    except OSError:
        proc.kill()
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        pass


def _drain_stderr(pipe: BinaryIO | None, sink: deque[str]) -> None:
    if pipe is None:
        return
    for raw_line in iter(pipe.readline, b""):
        text = raw_line.decode("utf-8", errors="replace").strip()
        if text:
            sink.append(text)


class WebcamStream:
    """Shared background capture worker serving frames to snapshots and MJPEG consumers."""

    def __init__(
        self,
        device: str,
        resolution: str = "1280x720",
        fps: int = 15,
        *,
        rotation: int = 0,
        idle_timeout: float = 30.0,
    ):
        self.device = validate_webcam_device(device)
        if self.device in {"", "off"}:
            raise ValueError("WebcamStream requires a concrete V4L2 device path")
        self.width, self.height = parse_resolution(resolution)
        self.fps = fps
        self.rotation = validate_webcam_rotation(rotation)
        self.idle_timeout = idle_timeout

        self._cond = Condition()
        self._latest_frame: bytes | None = None
        self._seq = 0
        self._error: str | None = None
        self._active_consumers = 0
        self._last_access = monotonic()
        self._running = False
        self._stop_requested = False
        self._closed = False
        self._thread: Thread | None = None
        self._proc: subprocess.Popen[bytes] | None = None

    def _ensure_started(self) -> None:
        with self._cond:
            if self._closed:
                raise ConnectionError("Webcam stream has closed")
            self._last_access = monotonic()
            if self._running:
                return
            self._error = None
            self._stop_requested = False
            self._running = True
            self._latest_frame = None
            self._seq = 0
            thread = Thread(target=self._run, name=f"webcam-{Path(self.device).name}", daemon=True)
            self._thread = thread
            thread.start()

    @property
    def is_closed(self) -> bool:
        with self._cond:
            return self._closed

    def _should_stop(self) -> bool:
        with self._cond:
            if self._stop_requested or self._closed:
                return True
            idle = monotonic() - self._last_access
            return self._active_consumers == 0 and idle >= self.idle_timeout

    def _run(self) -> None:
        commands = _pipeline_commands(self.device, self.width, self.height, self.fps, self.rotation)
        last_error = "No webcam capture backend (gst-launch-1.0 or ffmpeg) is installed"
        if commands:
            for command in commands:
                if self._should_stop():
                    break
                got_frame = False
                stderr_lines: deque[str] = deque(maxlen=20)
                proc: subprocess.Popen[bytes] | None = None
                try:
                    proc = subprocess.Popen(
                        command,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        start_new_session=True,
                    )
                    with self._cond:
                        self._proc = proc
                        if self._stop_requested or self._closed:
                            _terminate_process_group(proc)
                            break

                    err_thread = Thread(
                        target=_drain_stderr,
                        args=(proc.stderr, stderr_lines),
                        daemon=True,
                    )
                    err_thread.start()

                    assert proc.stdout is not None
                    for frame in iter_multipart_jpeg_frames(proc.stdout):
                        got_frame = True
                        with self._cond:
                            self._latest_frame = frame
                            self._seq += 1
                            self._error = None
                            self._cond.notify_all()
                            idle_expired = (
                                self._active_consumers == 0
                                and (monotonic() - self._last_access) >= self.idle_timeout
                            )
                            stop = self._stop_requested or self._closed or idle_expired
                        if stop:
                            break
                    err_thread.join(timeout=1.0)
                except (OSError, ValueError) as exc:
                    last_error = str(exc)
                finally:
                    if proc is not None:
                        _terminate_process_group(proc)
                        for pipe in (proc.stdout, proc.stderr):
                            if pipe is not None:
                                try:
                                    pipe.close()
                                except OSError:
                                    pass
                    with self._cond:
                        if self._proc is proc:
                            self._proc = None

                if got_frame:
                    if self._should_stop():
                        break
                    last_error = "Webcam stream ended unexpectedly"
                    break
                if stderr_lines:
                    last_error = stderr_lines[-1]

        with self._cond:
            self._running = False
            self._thread = None
            if not self._stop_requested and not self._closed:
                self._error = last_error
            self._cond.notify_all()

    def acquire_consumer(self) -> None:
        with self._cond:
            self._active_consumers += 1
            self._last_access = monotonic()
        self._ensure_started()

    def release_consumer(self) -> None:
        with self._cond:
            if self._active_consumers > 0:
                self._active_consumers -= 1
            self._last_access = monotonic()

    def wait_next_frame(self, last_seq: int, timeout: float = 5.0) -> tuple[int, bytes]:
        self._ensure_started()
        deadline = monotonic() + timeout
        with self._cond:
            self._last_access = monotonic()
            while self._seq <= last_seq:
                if self._closed or self._stop_requested:
                    raise ConnectionError("Webcam stream stopped")
                if not self._running:
                    raise OSError(self._error or "Webcam stream unavailable")
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError("Timed out waiting for webcam frame")
                self._cond.wait(timeout=remaining)
            assert self._latest_frame is not None
            self._last_access = monotonic()
            return self._seq, self._latest_frame

    def capture_frame(self, timeout: float = 8.0) -> bytes:
        with self._cond:
            already_seq = self._seq
            self._last_access = monotonic()
        seq, frame = self.wait_next_frame(0, timeout=timeout)
        # On cold start, wait briefly for a second frame so auto-exposure settles.
        if already_seq == 0 and seq == 1:
            try:
                _, frame = self.wait_next_frame(1, timeout=0.5)
            except (TimeoutError, OSError, ConnectionError):
                pass
        return frame

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._stop_requested = True
            proc = self._proc
            thread = self._thread
            self._cond.notify_all()
        if proc is not None:
            _terminate_process_group(proc)
        if thread is not None and thread is not current_thread():
            thread.join(timeout=3.0)


class WebcamManager:
    """Process-wide registry of discovered USB webcams and their shared capture workers."""

    def __init__(self, *, idle_timeout: float = 30.0):
        self._lock = Lock()
        self._idle_timeout = idle_timeout
        self._streams: dict[str, WebcamStream] = {}

    def discover(self, configured_device: str = "") -> list[WebcamDevice]:
        return discover_usb_cameras(configured_device=configured_device)

    def resolve(self, configured_device: str, source: str) -> WebcamDevice:
        devices = self.discover(configured_device)
        if source == "webcam":
            if not devices:
                raise KeyError("No USB webcam detected")
            preferred = next((item for item in devices if item.available), devices[0])
            if not preferred.available:
                raise OSError(preferred.detail or f"Webcam {preferred.label} is unavailable")
            return preferred
        for item in devices:
            if item.id == source:
                if not item.available:
                    raise OSError(item.detail or f"Webcam {item.label} is unavailable")
                return item
        raise KeyError(f"Unknown camera source: {source}")

    def get_stream(
        self,
        *,
        configured_device: str,
        resolution: str,
        fps: int,
        source: str,
        rotation: int = 0,
    ) -> WebcamStream:
        angle = validate_webcam_rotation(rotation)
        device = self.resolve(configured_device, source)
        with self._lock:
            stream = self._streams.get(device.device)
            if (
                stream is None
                or stream.is_closed
                or f"{stream.width}x{stream.height}" != resolution.strip()
                or stream.fps != fps
                or stream.rotation != angle
            ):
                old = stream
                stream = WebcamStream(
                    device.device,
                    resolution,
                    fps,
                    rotation=angle,
                    idle_timeout=self._idle_timeout,
                )
                self._streams[device.device] = stream
            else:
                old = None
        if old is not None:
            old.close()
        return stream

    def capture_frame(
        self,
        *,
        configured_device: str,
        resolution: str,
        fps: int,
        source: str,
        rotation: int = 0,
        timeout: float = 8.0,
    ) -> bytes:
        stream = self.get_stream(
            configured_device=configured_device,
            resolution=resolution,
            fps=fps,
            source=source,
            rotation=rotation,
        )
        return stream.capture_frame(timeout=timeout)

    def reset(self) -> None:
        with self._lock:
            streams = list(self._streams.values())
            self._streams.clear()
        for stream in streams:
            stream.close()

    def close(self) -> None:
        self.reset()
