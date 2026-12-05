"""FastAPI application, local browser access, and SPA serving."""

from contextlib import asynccontextmanager
from ftplib import Error as FTPError
from ipaddress import ip_address, ip_network
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import ValidationError

from a1mini.config import Settings
from a1mini.gcode.slicer import SlicerNotInstalledError
from a1mini.printer.manager import PrinterManager

from .routes import router

VITE_ORIGINS = [
    f"http://{hostname}:{port}"
    for hostname in ("localhost", "127.0.0.1", "[::1]")
    for port in (5173, 4173)
]
TAILSCALE_IPV4_NETWORK = ip_network("100.64.0.0/10")
TAILSCALE_IPV6_NETWORK = ip_network("fd7a:115c:a1e0::/48")


def _is_trusted_hostname(hostname: str | None) -> bool:
    if not hostname:
        return False
    lowered = hostname.lower().rstrip(".")
    if lowered == "localhost":
        return True
    if not lowered.startswith(".") and (
        (lowered.endswith(".ts.net") and len(lowered) > len(".ts.net"))
        or (lowered.endswith(".local") and len(lowered) > len(".local"))
    ):
        return True
    try:
        addr = ip_address(lowered)
    except ValueError:
        return False
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr in TAILSCALE_IPV4_NETWORK
        or addr in TAILSCALE_IPV6_NETWORK
    )


def is_local_origin(origin: str, host: str) -> bool:
    if origin in VITE_ORIGINS:
        return True
    try:
        parsed = urlsplit(origin)
        if parsed.netloc.lower() != host.lower() or parsed.scheme not in {"http", "https"}:
            return False
        return _is_trusted_hostname(parsed.hostname)
    except ValueError:
        return False


def _validation_errors(exc: ValidationError | RequestValidationError) -> list[dict]:
    return [
        {"loc": error["loc"], "type": error["type"], "msg": "Invalid value"}
        for error in exc.errors()
    ]


def create_app(settings: Settings | None = None, *, web_dist: Path | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI):
        manager = PrinterManager(settings) if settings is not None else PrinterManager.shared()
        application.state.printer_manager = manager
        try:
            yield
        finally:
            manager.close()

    application = FastAPI(title="A1Bench", lifespan=lifespan)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=VITE_ORIGINS,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Content-Type"],
    )

    @application.middleware("http")
    async def check_origin(request: Request, call_next):
        origin = request.headers.get("origin")
        if (
            request.method in {"POST", "PUT", "DELETE"}
            and origin
            and not is_local_origin(origin, request.headers.get("host", ""))
        ):
            return JSONResponse({"detail": "Untrusted browser origin"}, status_code=403)
        return await call_next(request)

    async def validation_error(request: Request, exc: RequestValidationError | ValidationError):
        return JSONResponse({"detail": _validation_errors(exc)}, status_code=422)

    async def bad_input(request: Request, exc: ValueError):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    async def missing_file(request: Request, exc: FileNotFoundError):
        return JSONResponse(
            {"detail": "Requested file, preset, or job was not found"}, status_code=404
        )

    async def unavailable(request: Request, exc: Exception):
        return JSONResponse(
            {"detail": "The printer or local service is unavailable"}, status_code=503
        )

    application.add_exception_handler(RequestValidationError, validation_error)
    application.add_exception_handler(ValidationError, validation_error)
    application.add_exception_handler(ValueError, bad_input)
    application.add_exception_handler(FileNotFoundError, missing_file)
    for error in (OSError, FTPError, EOFError, SlicerNotInstalledError):
        application.add_exception_handler(error, unavailable)
    application.include_router(router)

    dist = (web_dist if web_dist is not None else Path("web/dist")).resolve()

    @application.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404)
        candidate = (dist / path).resolve()
        if candidate.is_relative_to(dist) and candidate.is_file():
            return FileResponse(candidate)
        index = dist / "index.html"
        if index.is_file():
            return FileResponse(index)
        raise HTTPException(404, "Web UI build is unavailable")

    return application


app = create_app()
