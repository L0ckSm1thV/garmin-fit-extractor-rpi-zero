"""Console administration for Garmin Node.

    sudo -u garmin-node PYTHONPATH=/opt/garmin-node \\
        /opt/garmin-node/.venv/bin/python -m garmin_node.admin_cli set-pin

Uses the same database as the web UI (``GARMIN_NODE_DATABASE``, by default
/home/garmin-node/data/runtime/garmin-node.db). The PIN is read at a hidden
prompt and stored only as a scrypt hash.
"""
from __future__ import annotations

import argparse
import getpass

from .auth import AuthManager, PinError
from .config import Settings
from .database import Database


def main(argv=None, *, ask=getpass.getpass) -> int:
    parser = argparse.ArgumentParser(description="Garmin Node administration")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("set-pin", help="set or replace the web UI PIN (at least six digits)")
    args = parser.parse_args(argv)
    settings = Settings.from_env()
    auth = AuthManager(Database(settings.database_path))
    auth.initialize()
    if args.command == "set-pin":
        first = ask("New numeric PIN (at least 6 digits): ")
        if ask("Confirm PIN: ") != first:
            raise SystemExit("PIN values do not match")
        try:
            auth.set_pin(first)
        except PinError as exc:
            raise SystemExit(str(exc)) from exc
        print(f"PIN updated in {settings.database_path}; existing web sessions were signed out.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
