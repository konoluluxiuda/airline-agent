#!/usr/bin/env python3
"""A13 offline backup/verify/one-time same-host restore. No service activation."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from support_workbench.airline_postgres_backup import BackupError, cold_backup, restore_backup, verify_backup


class Parser(argparse.ArgumentParser):
    def error(self, _message):
        self.exit(2, "airline backup arguments invalid; use --help\n")


def main(argv=None):
    parser = Parser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    backup = commands.add_parser("backup")
    backup.add_argument("--pgdata", required=True)
    backup.add_argument("--state", required=True)
    backup.add_argument("--output", required=True)
    verify = commands.add_parser("verify")
    verify.add_argument("--backup", required=True)
    restore = commands.add_parser("restore")
    restore.add_argument("--backup", required=True)
    restore.add_argument("--database-target", required=True)
    restore.add_argument("--state-target", required=True)
    restore.add_argument("--port", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "backup":
            result = cold_backup(args.pgdata, args.state, args.output)
        elif args.command == "verify":
            manifest = verify_backup(args.backup)
            result = {"status": "backup_verified", "backup_id": manifest["backup_id"],
                      "pgdata_bytes": manifest["pgdata"]["total_bytes"], "provider_calls": 0}
        else:
            result = restore_backup(args.backup, args.database_target, args.state_target, args.port)
        print(json.dumps(result, sort_keys=True), flush=True)
        return 0
    except BackupError:
        # No arbitrary exception text/code/path/DSN reaches stdout/stderr.
        print(json.dumps({"status": "rejected", "code": "offline_backup_rejected"}), flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
