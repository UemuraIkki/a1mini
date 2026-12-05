"""Bambu implicit FTPS with TLS session reuse for protected data sockets."""

import ftplib
import posixpath
import re
import socket
import ssl
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from a1mini.models import SDFileEntry

from .base import sd_path

UNIX_LIST = re.compile(
    r"^([d-])[rwxstST-]{9}[+@.]?\s+\d+\s+\S+\s+\S+\s+(\d+)\s+"
    r"\S+\s+\d+\s+(?:\d{1,2}:\d\d|\d{4})\s+(.+)$"
)


def bambu_tls_context() -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


class ImplicitFTP_TLS(ftplib.FTP_TLS):
    port = 990

    def connect(self, host="", port=0, timeout=None, source_address=None):
        self.host = host or self.host
        self.port = port or self.port
        if timeout is not None:
            self.timeout = timeout
        if source_address is not None:
            self.source_address = source_address
        raw = socket.create_connection(
            (self.host, self.port),
            self.timeout,
            self.source_address,
        )
        try:
            self.af = raw.family
            self.sock = self.context.wrap_socket(raw, server_hostname=self.host)
            self.file = self.sock.makefile("r", encoding=self.encoding)
            self.welcome = self.getresp()
            return self.welcome
        except BaseException:
            self.close()
            raw.close()
            raise

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            try:
                conn = self.context.wrap_socket(
                    conn,
                    server_hostname=self.host,
                    session=self.sock.session,
                )
            except BaseException:
                conn.close()
                raise
        return conn, size

    def storbinary(self, cmd, fp, blocksize=8192, callback=None, rest=None):
        """Upload binary data without hanging on Bambu FTPS TLS unwrap()."""
        self.voidcmd("TYPE I")
        with self.transfercmd(cmd, rest) as conn:
            while buf := fp.read(blocksize):
                conn.sendall(buf)
                if callback:
                    callback(buf)
        return self.voidresp()

    def retrbinary(self, cmd, callback, blocksize=8192, rest=None):
        """Download binary data without hanging on Bambu FTPS TLS unwrap()."""
        self.voidcmd("TYPE I")
        with self.transfercmd(cmd, rest) as conn:
            while data := conn.recv(blocksize):
                callback(data)
        return self.voidresp()


def parse_list_line(line: str, path: str = "/") -> SDFileEntry | None:
    match = UNIX_LIST.match(line)
    if not match:
        return None
    kind, size, name = match.groups()
    if name in {".", ".."} or "/" in name:
        return None
    return SDFileEntry(
        name=name,
        path=posixpath.join(sd_path(path), name),
        size_bytes=int(size),
        is_directory=kind == "d",
    )


class BambuFtpsClient:
    def __init__(self, host: str, access_code: str, timeout: float = 5.0):
        self.host = host
        self._access_code = access_code
        self.timeout = timeout

    @contextmanager
    def _session(self):
        with ImplicitFTP_TLS(context=bambu_tls_context(), timeout=self.timeout) as ftp:
            ftp.connect(self.host)
            ftp.login("bblp", self._access_code)
            ftp.prot_p()
            ftp.set_pasv(True)
            yield ftp

    def test_connect(self) -> None:
        with self._session() as ftp:
            ftp.retrlines("LIST /", lambda line: None)

    def list_files(self, path: str = "/") -> list[SDFileEntry]:
        path = sd_path(path)
        with self._session() as ftp:
            try:
                entries = list(ftp.mlsd(path))
            except ftplib.error_perm as error:
                if str(error)[:3] not in {"500", "501", "502", "504", "550"}:
                    raise
                parsed = []

                def receive(line: str) -> None:
                    if entry := parse_list_line(line, path):
                        parsed.append(entry)

                ftp.retrlines(f"LIST {path}", receive)
                return parsed
        return [
            SDFileEntry(
                name=name,
                path=posixpath.join(path, name),
                size_bytes=int(facts.get("size", "0")),
                is_directory=facts.get("type") == "dir",
            )
            for name, facts in entries
            if name not in {".", ".."} and "/" not in name and facts.get("type") in {"file", "dir"}
        ]

    def upload_file(self, local_path: Path, remote_path: str) -> None:
        target = sd_path(remote_path)
        with Path(local_path).open("rb") as source, self._session() as ftp:
            ftp.storbinary(f"STOR {target}", source)

    def download_file(self, remote_path: str, local_path: Path) -> None:
        source = sd_path(remote_path)
        local_path = Path(local_path)
        with NamedTemporaryFile(dir=local_path.parent, delete=False) as temp:
            staged = Path(temp.name)
            try:
                with self._session() as ftp:
                    ftp.retrbinary(f"RETR {source}", temp.write)
                temp.close()
                staged.replace(local_path)
            finally:
                staged.unlink(missing_ok=True)

    def delete_file(self, remote_path: str) -> None:
        with self._session() as ftp:
            ftp.delete(sd_path(remote_path))
