"""Small command line for key management inside the container: python -m app.cli create-key|list-keys."""

from __future__ import annotations

import argparse
import json
import sys

from .config import Settings
from .db import Database
from .keys import RightsError, display_prefix, generate_key, hash_key, normalize_rights
from .paths import Resolver, ToolError


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="app.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-key", help="create an access key and print its secret once")
    c.add_argument("--name", required=True)
    c.add_argument("--mode", default="read_only", choices=["read_only", "read_write"])
    c.add_argument("--subdir", default="")
    c.add_argument("--tools", default="", help="comma-separated tool names (default: all)")
    c.add_argument("--models", default="", help="comma-separated Ollama models the key may use via the proxy "
                                                 "(default: all)")
    sub.add_parser("list-keys", help="list keys (without secrets)")
    args = p.parse_args(argv)

    settings = Settings.from_env()
    db = Database(settings.db_path)
    if args.cmd == "list-keys":
        for k in db.list_keys():
            print(json.dumps({x: k[x] for x in ("id", "name", "prefix", "enabled", "rights")}))
        return 0
    try:
        rights = normalize_rights({"mode": args.mode, "subdir": args.subdir,
                                   "tools": [t for t in args.tools.split(",") if t.strip()] or None,
                                   "models": [m for m in args.models.split(",") if m.strip()] or None})
        Resolver(settings.workspace, rights["subdir"], settings.exclude_names, settings.follow_symlinks)
    except (RightsError, ToolError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    key = generate_key()
    key_id = db.insert_key(args.name, "", display_prefix(key), hash_key(key), rights, None)
    print(f"key id {key_id} ({args.name}, {rights['mode']}, subdir '{rights['subdir'] or '/'}'):")
    print(key)
    return 0


if __name__ == "__main__":
    sys.exit(main())
