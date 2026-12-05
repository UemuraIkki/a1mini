"""Show or merge an A1 mini stdio server entry into a Gemini MCP config."""

import argparse
import json
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

PROJECT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = Path.home() / ".gemini" / "config" / "mcp_config.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    flags = parser.add_mutually_exclusive_group()
    flags.add_argument("--dry-run", action="store_true", help="Show the entry without writing")
    flags.add_argument("--apply", action="store_true", help="Write the merged config")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    args = parser.parse_args(argv)
    path = args.config.expanduser()
    entry = {"command": "uv", "args": ["--directory", str(PROJECT), "run", "a1mini", "mcp"]}

    try:
        if path.exists():
            text = path.read_text(encoding="utf-8")
            config = json.loads(text) if text.strip() else {}
        else:
            config = {}
        if not isinstance(config, dict):
            raise ValueError("Expected a JSON object in the MCP config")
        servers = config.setdefault("mcpServers", {})
        if not isinstance(servers, dict):
            raise ValueError("Expected mcpServers to be a JSON object")
        servers["a1mini"] = entry
        if not args.apply:
            print(f"Dry run. Planned a1mini entry for {path}")
            print(json.dumps({"mcpServers": {"a1mini": entry}}, indent=2))
            return 0
        path = path.resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as temp:
            staged = Path(temp.name)
            try:
                json.dump(config, temp, indent=2, ensure_ascii=False)
                temp.write("\n")
                temp.close()
                staged.chmod(0o600)
                staged.replace(path)
            finally:
                staged.unlink(missing_ok=True)
    except (OSError, ValueError) as exc:
        print(f"Could not merge {path}: {exc}", file=sys.stderr)
        return 1

    print(f"Merged a1mini into {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
