"""Small command line for key management inside the container: python -m app.cli create-key|list-keys."""

from __future__ import annotations

import argparse
import json
import sys

from . import folders
from .config import FILE_MODES, Settings
from .db import Database
from .keys import RightsError, context_for, display_prefix, generate_key, hash_key, normalize_rights
from .paths import ToolError


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="app.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-key", help="create an access key and print its secret once")
    c.add_argument("--name", required=True)
    c.add_argument("--mode", default="read_only", choices=["read_only", "read_write"])
    c.add_argument("--folder", default="", help="custom key folder relative to the data root (default: the key's "
                                                 "own folder mcpk_…)")
    c.add_argument("--file-mode", default="workspace", choices=list(FILE_MODES))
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
        rights = normalize_rights({"mode": args.mode, "folder": args.folder, "file_mode": args.file_mode,
                                   "tools": [t for t in args.tools.split(",") if t.strip()] or None,
                                   "models": [m for m in args.models.split(",") if m.strip()] or None})
        folders.check_custom(db, settings, rights)
        key, prefix = folders.new_key_with_folder(db, settings, generate_key, display_prefix)
        key_id = db.insert_key(args.name, "", prefix, hash_key(key), rights, None, folder=prefix)
        row = db.get_key(key_id)
        folders.prepare_key(settings, context_for(row, settings), row)
    except (RightsError, ToolError, folders.FolderError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    where = rights["folder"] or prefix
    print(f"key id {key_id} ({args.name}, {rights['mode']}, {rights['file_mode']} mode, folder '{where}'):")
    print(key)
    return 0


if __name__ == "__main__":
    sys.exit(main())
