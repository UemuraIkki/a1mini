"""Read the length-prefixed TLS JPEG stream on the A1 mini."""

import socket
import struct
from collections.abc import Iterator
from contextlib import closing
from time import monotonic

from .ftps_client import bambu_tls_context

MAX_FRAME_BYTES = 16 * 1024 * 1024


def _read_exact(sock: socket.socket, size: int, deadline: float) -> bytes:
    received = bytearray()
    while len(received) < size:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("Camera frame timed out")
        sock.settimeout(remaining)
        data = sock.recv(size - len(received))
        if not data:
            raise ConnectionError("Camera disconnected before sending the complete frame")
        received.extend(data)
    return bytes(received)


class BambuCameraClient:
    def __init__(self, host: str, access_code: str, *, port: int = 6000):
        self.host = host
        self.port = port
        try:
            password = access_code.encode("ascii")
        except UnicodeEncodeError:
            raise ValueError("Camera access code must use ASCII") from None
        if len(password) > 32 or b"\0" in password:
            raise ValueError("Invalid camera access code length or format")
        auth = bytearray(80)
        struct.pack_into("<II", auth, 0, 0x40, 0x3000)
        auth[16:20] = b"bblp"
        auth[48 : 48 + len(password)] = password
        self._auth = bytes(auth)

    def _connect(self, timeout: float) -> socket.socket:
        context = bambu_tls_context()
        raw = socket.create_connection((self.host, self.port), timeout)
        try:
            return context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise

    def iter_frames(self, timeout: float = 8.0) -> Iterator[bytes]:
        with self._connect(timeout) as sock:
            sock.sendall(self._auth)
            while True:
                deadline = monotonic() + timeout
                header = _read_exact(sock, 16, deadline)
                size = struct.unpack_from("<I", header)[0]
                if not 4 <= size <= MAX_FRAME_BYTES:
                    raise ValueError("Camera returned an invalid JPEG frame size")
                frame = _read_exact(sock, size, deadline)
                if not (frame.startswith(b"\xff\xd8") and frame.endswith(b"\xff\xd9")):
                    raise ValueError("Camera frame is missing JPEG markers")
                yield frame

    def capture_frame(self, timeout: float = 8.0) -> bytes:
        with closing(self.iter_frames(timeout)) as frames:
            return next(frames)
