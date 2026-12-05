"""Command-line entries for API, MCP, connection diagnostics, and local jobs."""

import argparse
import json
import shutil
import sys
from pathlib import Path

import uvicorn
from pydantic import ValidationError

from .api.app import create_app
from .api.routes import slicer_info
from .config import Settings
from .gcode.pipeline import JobPipeline
from .gcode.slicer import SlicerNotInstalledError
from .jobs import build_request, validate_source
from .mcp_server import create_mcp_server
from .printer.manager import PrinterManager


def _args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="a1mini")
    commands = parser.add_subparsers(dest="command", required=True)
    doctor = commands.add_parser("doctor", help="Run read-only connection checks")
    doctor.add_argument("--mode", choices=("mock", "lan"))
    serve = commands.add_parser("serve", help="Serve the local HTTP API and web app")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8420)
    serve.add_argument("--mode", choices=("mock", "lan"))
    mcp = commands.add_parser("mcp", help="Start the MCP server")
    mcp.add_argument("--transport", choices=("stdio", "streamable-http"), default="stdio")
    mcp.add_argument("--host", default="127.0.0.1")
    mcp.add_argument("--port", type=int, default=8421)
    validate = commands.add_parser("validate", help="Validate a .gcode or .gcode.3mf file")
    validate.add_argument("file", type=Path)
    build = commands.add_parser("build", help="Build and validate a print job")
    build.add_argument("file", type=Path)
    build.add_argument("--preset", default="pla_balanced_stock")
    build.add_argument("--direct", action="store_true")
    build.add_argument("-o", "--output", type=Path)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _args(argv)
    mode = getattr(args, "mode", None)
    try:
        if mode == "mock":
            settings = Settings(_env_file=None, mode="mock")
        elif mode == "lan":
            settings = Settings(mode="lan")
        else:
            settings = Settings()

        if args.command == "serve":
            uvicorn.run(create_app(settings), host=args.host, port=args.port)
            return 0
        if args.command in {"doctor", "mcp"}:
            manager = PrinterManager(settings)
            try:
                if args.command == "mcp":
                    options = (
                        {"host": args.host, "port": args.port} if args.transport != "stdio" else {}
                    )
                    create_mcp_server(manager=manager).run(args.transport, **options)
                    return 0
                diagnostics = manager.test_connection()
                print(
                    json.dumps(
                        {
                            "python": sys.version.split()[0],
                            "uv": shutil.which("uv"),
                            "settings": settings.to_public().model_dump(mode="json"),
                            "slicer": slicer_info(settings),
                            "connection": diagnostics.model_dump(mode="json"),
                        },
                        indent=2,
                        ensure_ascii=False,
                    )
                )
                return 0 if diagnostics.mqtt_connected else 1
            finally:
                manager.close()
        if args.command == "validate":
            report = validate_source(settings, None, args.file)
            print(report.model_dump_json(indent=2))
            return 0 if report.is_valid else 1
        result = JobPipeline(settings).build(
            build_request(
                file_path=args.file,
                preset_id=args.preset,
                direct=args.direct,
            )
        )
        if args.output is not None and result.archive_path is not None:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            if args.output.resolve() != result.archive_path.resolve():
                shutil.copyfile(result.archive_path, args.output)
            result = result.model_copy(update={"archive_path": args.output})
        print(result.model_dump_json(indent=2))
        return 0 if result.report.is_valid else 1
    except ValidationError:
        print("Invalid settings or job inputs", file=sys.stderr)
    except (OSError, ValueError, SlicerNotInstalledError) as exc:
        print(str(exc), file=sys.stderr)
    return 1
