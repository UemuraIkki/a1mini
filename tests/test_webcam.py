"""Tests for USB webcam DHT normalization, multipart parsing, discovery, API, and MCP."""

from __future__ import annotations

import errno
import io
import os
import struct
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from a1mini.api.app import create_app
from a1mini.config import Settings
from a1mini.mcp_server import create_mcp_server
from a1mini.printer import webcam
from a1mini.printer.manager import PrinterManager
from a1mini.printer.webcam import (
    STANDARD_MJPEG_DHT,
    WebcamDevice,
    WebcamManager,
    WebcamStream,
    _pipeline_commands,
    discover_usb_cameras,
    ensure_jpeg_huffman_tables,
    iter_multipart_jpeg_frames,
    parse_resolution,
    validate_webcam_device,
    validate_webcam_rotation,
)


def _sample_jpeg(size: tuple[int, int] = (32, 24), color: tuple[int, int, int] = (20, 140, 60)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _strip_dht(jpeg: bytes) -> bytes:
    assert jpeg.startswith(b"\xff\xd8")
    out = bytearray(jpeg[:2])
    pos = 2
    removed = False
    while pos < len(jpeg):
        if jpeg[pos] != 0xFF:
            out.extend(jpeg[pos:])
            break
        marker_start = pos
        while pos < len(jpeg) and jpeg[pos] == 0xFF:
            pos += 1
        marker = jpeg[pos]
        pos += 1
        if marker == 0xDA:
            out.extend(jpeg[marker_start:])
            break
        seg_len = struct.unpack_from(">H", jpeg, pos)[0]
        seg_end = pos + seg_len
        if marker == 0xC4:
            removed = True
        else:
            out.extend(jpeg[marker_start:seg_end])
        pos = seg_end
    assert removed, "Expected fixture JPEG to contain a DHT segment"
    return bytes(out)


def _multipart_chunk(frame: bytes, boundary: str = "a1benchframe", *, with_len: bool = True):
    header = f"--{boundary}\r\nContent-Type: image/jpeg\r\n"
    if with_len:
        header += f"Content-Length: {len(frame)}\r\n"
    header += "\r\n"
    return header.encode("ascii") + frame + b"\r\n"


class _TrickleReader(io.RawIOBase):
    def __init__(self, payload: bytes, max_chunk: int = 17):
        self._data = payload
        self._pos = 0
        self._max_chunk = max_chunk

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        if self._pos >= len(self._data):
            return 0
        end = min(len(self._data), self._pos + min(len(buffer), self._max_chunk))
        view = memoryview(buffer)
        size = end - self._pos
        view[:size] = self._data[self._pos : end]
        self._pos = end
        return size


def test_validate_device_and_resolution():
    assert validate_webcam_device("") == ""
    assert validate_webcam_device(" off ") == "off"
    assert validate_webcam_device("/dev/video0") == "/dev/video0"
    by_id = "/dev/v4l/by-id/usb-046d_C270_HD_WEBCAM-video-index0"
    assert validate_webcam_device(by_id) == by_id
    for bad in ("../etc/passwd", "/etc/hosts", "/dev/video0;rm", "/dev/v4l/by-id/../video0"):
        with pytest.raises(ValueError):
            validate_webcam_device(bad)
    assert parse_resolution("1280x720") == (1280, 720)
    for bad_res in ("1280", "100x100", "9999x1080"):
        with pytest.raises(ValueError):
            parse_resolution(bad_res)
    for valid_rot in (0, 90, 180, 270):
        assert validate_webcam_rotation(valid_rot) == valid_rot
    for bad_rot in (45, -90, 360, True):
        with pytest.raises(ValueError):
            validate_webcam_rotation(bad_rot)


def test_pipeline_commands_rotation(monkeypatch):
    bins = {"gst-launch-1.0": "/usr/bin/gst-launch-1.0", "ffmpeg": "/usr/bin/ffmpeg"}
    monkeypatch.setattr(webcam.shutil, "which", lambda name: bins.get(name))

    normal = _pipeline_commands("/dev/video0", 1280, 720, 15, rotation=0)
    assert "videoflip" not in normal[0]
    assert "jpegparse" in normal[0]
    assert "copy" in normal[-1]

    flipped = _pipeline_commands("/dev/video0", 1280, 720, 15, rotation=180)
    assert "jpegdec" in flipped[0]
    assert "videoflip" in flipped[0]
    assert "method=rotate-180" in flipped[0]
    assert "jpegenc" in flipped[0]
    assert "videoflip" in flipped[2]
    assert "method=rotate-180" in flipped[2]
    assert "-vf" in flipped[-1] and "hflip,vflip" in flipped[-1]


def test_ensure_jpeg_huffman_tables_noop_and_injection():
    original = _sample_jpeg((64, 48), (180, 60, 40))
    assert b"\xff\xc4" in original
    assert ensure_jpeg_huffman_tables(original) is original

    stripped = _strip_dht(original)
    assert b"\xff\xc4" not in stripped
    assert len(STANDARD_MJPEG_DHT) == 420
    restored = ensure_jpeg_huffman_tables(stripped)
    assert b"\xff\xc4" in restored
    decoded = Image.open(io.BytesIO(restored)).convert("RGB")
    assert decoded.size == (64, 48)
    r, g, b = decoded.getpixel((32, 24))
    assert r > 150 and g < 90 and b < 70


def test_iter_multipart_jpeg_frames_content_length_and_boundary():
    f1 = _strip_dht(_sample_jpeg((32, 24), (255, 0, 0)))
    f2 = _sample_jpeg((32, 24), (0, 0, 255))

    with_length = _multipart_chunk(f1) + _multipart_chunk(f2) + b"--a1benchframe--\r\n"
    frames = list(iter_multipart_jpeg_frames(io.BufferedReader(_TrickleReader(with_length, 13))))
    assert len(frames) == 2
    assert all(b"\xff\xc4" in frame for frame in frames)
    assert Image.open(io.BytesIO(frames[0])).convert("RGB").size == (32, 24)
    assert Image.open(io.BytesIO(frames[1])).convert("RGB").size == (32, 24)

    boundary_only = (
        _multipart_chunk(f1, with_len=False)
        + _multipart_chunk(f2, with_len=False)
        + b"--a1benchframe--\r\n"
    )
    frames_b = list(iter_multipart_jpeg_frames(io.BytesIO(boundary_only)))
    assert len(frames_b) == 2
    assert all(frame.startswith(b"\xff\xd8") and frame.endswith(b"\xff\xd9") for frame in frames_b)

    bad = _multipart_chunk(b"not-a-jpeg") + b"--a1benchframe--\r\n"
    with pytest.raises(ValueError):
        list(iter_multipart_jpeg_frames(io.BytesIO(bad)))


def test_discover_usb_cameras_filters_metadata_and_handles_permissions(tmp_path, monkeypatch):
    sysfs = tmp_path / "sys_video4linux"
    by_id = tmp_path / "by-id"
    sysfs.mkdir()
    by_id.mkdir()
    for name, label, index in (
        ("video0", "C270 HD WEBCAM", "0"),
        ("video1", "C270 HD WEBCAM", "1"),
        ("video2", "Second Cam", "0"),
    ):
        node = sysfs / name
        node.mkdir()
        (node / "name").write_text(label + "\n")
        (node / "index").write_text(index + "\n")

    link = by_id / "usb-046d_C270_HD_WEBCAM-video-index0"
    # Resolve via monkeypatch because /dev/video0 does not exist on non-Linux hosts.
    link.symlink_to("/dev/video0")
    orig_resolve = Path.resolve

    def fake_resolve(self: Path, strict: bool = False) -> Path:
        if self == link:
            return Path("/dev/video0")
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", fake_resolve)

    def fake_caps(dev: Path):
        if str(dev) == "/dev/video0":
            return True, "C270 HD WEBCAM"
        if str(dev) == "/dev/video1":
            return False, "C270 HD WEBCAM"
        if str(dev) == "/dev/video2":
            raise PermissionError(errno.EACCES, "Permission denied")
        raise FileNotFoundError()

    monkeypatch.setattr(webcam, "_read_v4l2_caps", fake_caps)

    found = discover_usb_cameras(sysfs_root=sysfs, by_id_root=by_id)
    assert len(found) == 2
    assert found[0].id == "usb-046d-c270-hd-webcam"
    assert found[0].available is True
    assert found[0].device == str(link)
    assert found[1].real_device == "/dev/video2"
    assert found[1].available is False
    assert "Permission denied" in found[1].detail

    assert discover_usb_cameras(configured_device="off", sysfs_root=sysfs, by_id_root=by_id) == []

    # Configured device is moved to the front even if second.
    reordered = discover_usb_cameras(
        configured_device="/dev/video2", sysfs_root=sysfs, by_id_root=by_id
    )
    assert reordered[0].real_device == "/dev/video2"

    # Explicit configured path missing from sysfs still shows up as unavailable.
    explicit = discover_usb_cameras(
        configured_device="/dev/video9", sysfs_root=sysfs, by_id_root=by_id
    )
    assert explicit[0].device == "/dev/video9"
    assert explicit[0].available is False


class _FakeProc:
    def __init__(self, payload: bytes, *, delay: float = 0.01):
        self.pid = os.getpid() + 999999
        r_fd, w_fd = os.pipe()
        er_fd, ew_fd = os.pipe()
        self.stdout = os.fdopen(r_fd, "rb")
        self.stderr = os.fdopen(er_fd, "rb")
        self._done = threading.Event()
        self._returncode: int | None = None

        def writer():
            try:
                with os.fdopen(w_fd, "wb") as out:
                    for offset in range(0, len(payload), 256):
                        if self._done.is_set():
                            break
                        out.write(payload[offset : offset + 256])
                        out.flush()
                        if delay:
                            time.sleep(delay)
            except BrokenPipeError:
                pass
            finally:
                try:
                    os.close(ew_fd)
                except OSError:
                    pass
                self._returncode = 0
                self._done.set()

        self._writer = threading.Thread(target=writer, daemon=True)
        self._writer.start()

    def poll(self):
        return self._returncode

    def terminate(self):
        self._done.set()
        self._returncode = -15

    def kill(self):
        self._done.set()
        self._returncode = -9

    def wait(self, timeout=None):
        self._done.wait(timeout=timeout)
        return self._returncode or 0


def test_webcam_stream_shares_frames_and_stops_when_idle(monkeypatch):
    f1 = _sample_jpeg((16, 16), (255, 0, 0))
    f2 = _sample_jpeg((16, 16), (0, 255, 0))
    f3 = _sample_jpeg((16, 16), (0, 0, 255))
    payload = _multipart_chunk(f1) + _multipart_chunk(f2) + _multipart_chunk(f3) * 10
    monkeypatch.setattr(webcam, "_pipeline_commands", lambda *args: [["fake-cam"]])
    monkeypatch.setattr(
        webcam.subprocess,
        "Popen",
        lambda *args, **kwargs: _FakeProc(payload, delay=0.005),
    )

    stream = WebcamStream("/dev/video0", "640x480", 15, idle_timeout=0.15)
    try:
        stream.acquire_consumer()
        seq1, frame1 = stream.wait_next_frame(0, timeout=3.0)
        assert frame1.startswith(b"\xff\xd8")
        captured = stream.capture_frame(timeout=3.0)
        assert captured.startswith(b"\xff\xd8")
        seq2, _ = stream.wait_next_frame(seq1, timeout=3.0)
        assert seq2 > seq1
        stream.release_consumer()
        # Allow idle timeout to expire and stop the worker thread.
        deadline = time.monotonic() + 2.0
        while stream._running and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not stream._running
    finally:
        stream.close()


def test_webcam_api_settings_and_mcp(tmp_path, monkeypatch):
    usb_frame = _sample_jpeg((80, 60), (20, 90, 200))
    fake_device = WebcamDevice(
        id="usb-046d-c270-hd-webcam",
        label="C270 HD WEBCAM",
        device="/dev/v4l/by-id/usb-046d_C270_HD_WEBCAM-video-index0",
        real_device="/dev/video0",
        available=True,
        detail="/dev/video0",
    )

    class _FakeStream:
        def __init__(self):
            self.width = 1280
            self.height = 720
            self.fps = 15
            self.is_closed = False
            self.consumers = 0

        def acquire_consumer(self):
            self.consumers += 1

        def release_consumer(self):
            self.consumers -= 1

        def wait_next_frame(self, last_seq: int, timeout: float = 5.0):
            if last_seq >= 2:
                raise TimeoutError("done")
            return last_seq + 1, usb_frame

        def capture_frame(self, timeout: float = 8.0):
            return usb_frame

        def close(self):
            self.is_closed = True

    fake_stream = _FakeStream()
    orig_get_stream = WebcamManager.get_stream

    def fake_get_stream(
        self,
        *,
        configured_device: str,
        resolution: str,
        fps: int,
        source: str,
        rotation: int = 0,
    ):
        self.resolve(configured_device, source)
        return fake_stream

    assert orig_get_stream is not None
    monkeypatch.setattr(WebcamManager, "discover", lambda self, cfg="": [fake_device])
    monkeypatch.setattr(WebcamManager, "get_stream", fake_get_stream)

    settings = Settings(
        _env_file=tmp_path / ".env",
        mode="mock",
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "output",
    )
    with TestClient(create_app(settings)) as client:
        catalog = client.get("/api/cameras").json()
        assert catalog["default_camera_id"] == "usb-046d-c270-hd-webcam"
        assert [cam["id"] for cam in catalog["cameras"]] == [
            "usb-046d-c270-hd-webcam",
            "printer",
        ]

        # Default camera frame stays A1 mini built-in (640x360 mock).
        printer_frame = client.get("/api/camera/frame").content
        assert Image.open(io.BytesIO(printer_frame)).size == (640, 360)

        # USB alias and explicit ID return the webcam frame.
        for source in ("webcam", "usb-046d-c270-hd-webcam"):
            resp = client.get(f"/api/camera/frame?source={source}")
            assert resp.status_code == 200
            assert Image.open(io.BytesIO(resp.content)).size == (80, 60)

        # Unknown camera source returns 404.
        assert client.get("/api/camera/frame?source=usb-missing").status_code == 404
        assert client.get("/api/camera/stream?source=usb-missing").status_code == 404

        # Live MJPEG stream delivers multiple frames and releases the consumer.
        with client.stream("GET", "/api/camera/stream?source=webcam") as stream_resp:
            assert stream_resp.status_code == 200
            assert "multipart/x-mixed-replace" in stream_resp.headers["content-type"]
            body = b"".join(stream_resp.iter_bytes())
        assert body.count(b"--frame\r\n") == 2
        assert fake_stream.consumers == 0

        # Settings persistence and validation.
        saved = client.put(
            "/api/settings",
            json={
                "webcam_device": "/dev/video0",
                "webcam_resolution": "640x480",
                "webcam_fps": 20,
                "webcam_rotation": 180,
            },
        )
        assert saved.status_code == 200
        data = saved.json()
        assert data["webcam_device"] == "/dev/video0"
        assert data["webcam_resolution"] == "640x480"
        assert data["webcam_fps"] == 20
        assert data["webcam_rotation"] == 180

        rotated_catalog = client.get("/api/cameras").json()
        assert rotated_catalog["cameras"][0]["rotation"] == 180
        assert "180°" in rotated_catalog["cameras"][0]["detail"]

        for bad_device in ("../etc/passwd", "/etc/hosts", "foo;rm"):
            resp = client.put("/api/settings", json={"webcam_device": bad_device})
            assert resp.status_code == 422

        assert client.put("/api/settings", json={"webcam_rotation": 45}).status_code == 422

        # ConnectionTest must reject webcam fields.
        assert (
            client.post("/api/connection/test", json={"webcam_device": "/dev/video0"}).status_code
            == 422
        )
        assert client.post("/api/connection/test", json={"webcam_rotation": 180}).status_code == 422


@pytest.mark.asyncio
async def test_mcp_capture_camera_supports_usb_source(tmp_path):
    usb_frame = _sample_jpeg((100, 75), (40, 120, 40))
    fake_device = WebcamDevice(
        id="usb-046d-c270-hd-webcam",
        label="C270 HD WEBCAM",
        device="/dev/video0",
        real_device="/dev/video0",
        available=True,
        detail="/dev/video0",
    )
    settings = Settings(
        _env_file=None,
        mode="mock",
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "output",
    )
    manager = PrinterManager(settings)
    server = create_mcp_server(manager=manager)
    try:
        def fake_capture(
            *,
            configured_device: str,
            resolution: str,
            fps: int,
            source: str,
            rotation: int = 0,
        ):
            manager.webcam.resolve(configured_device, source)
            return usb_frame

        with (
            patch.object(manager.webcam, "discover", return_value=[fake_device]),
            patch.object(manager.webcam, "capture_frame", side_effect=fake_capture),
        ):
            meta = (
                await server.call_tool("capture_camera", {"source": "webcam"})
            ).structured_content
            assert meta["width"] == 100 and meta["height"] == 75
            assert Path(meta["path"]).exists()
            with pytest.raises(Exception, match="Unknown camera source"):
                await server.call_tool("capture_camera", {"source": "usb-nope"})
    finally:
        manager.close()
