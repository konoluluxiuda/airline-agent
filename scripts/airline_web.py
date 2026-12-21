#!/usr/bin/env python3
"""Independent local airline entry point; --init and --check never start HTTP.

Examples (choose a new state name and an independently checked port):
  python scripts/airline_web.py --sqlite-reference --state runtime/airline-NEW --init
  python scripts/airline_web.py --sqlite-reference --state runtime/airline-NEW --check
  python scripts/airline_web.py --sqlite-reference --state runtime/airline-NEW --port PORT

Tokens stay in this instance's private credentials.json and are never printed.
There is no model/Agent provider, upstream execution, external bind or reload mode.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys


# Support direct invocation from any cwd without importing old config modules.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from support_workbench.airline.bootstrap import (  # noqa: E402
    SetupError, bind_listener, initialize_state, load_state, validate_port,
)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state", required=True, type=Path,
                        help="new direct runtime/airline-* child in Support-Workbench")
    parser.add_argument("--sqlite-reference", action="store_true",
                        help="explicit local reference mode; no production or Agent claim")
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument("--init", action="store_true", help="create a fresh private state and exit; refuses overwrite")
    operation.add_argument("--check", action="store_true", help="read-only source/state validation and exit")
    parser.add_argument("--port", type=int, help="required only to start; independent unprivileged loopback port")
    args = parser.parse_args(argv)
    if not args.sqlite_reference:
        parser.error("explicit --sqlite-reference is required")
    if (args.init or args.check) and args.port is not None:
        parser.error("--init/--check do not start HTTP and do not accept --port")
    if not args.init and not args.check and args.port is None:
        parser.error("normal startup requires an explicit --port")
    listener = None
    try:
        if args.init:
            state = initialize_state(args.state)
        else:
            if args.port is not None:
                validate_port(args.port)
            state = load_state(args.state)
        if args.init or args.check:
            print(json.dumps({"status": "initialized" if args.init else "checked",
                              "storage_mode": "sqlite-reference",
                              "runtime_mode": "deterministic_business_only",
                              "state": str(state.path),
                              "credentials_file": str(state.path / "credentials.json"),
                              "account_aliases": sorted(state.metadata["accounts"]),
                              "source_commit": state.metadata["upstream_commit"],
                              "seed_counts": state.metadata["seed_counts"]},
                             ensure_ascii=False, sort_keys=True))
            return 0
        # Load only the new instance's explicit DB/identity map, with no env DSN,
        # provider token, old state directory, model dependency or seed endpoint.
        from support_workbench.airline.repository import SQLiteRepository
        from support_workbench.airline.service import AirlineService
        from support_workbench.airline.api import create_app
        import uvicorn

        repository = SQLiteRepository(state.path / "airline.sqlite3")
        repository.initialize()
        service = AirlineService(repository, workspace=state.workspace)
        app = create_app(service, state.token_hashes)
        listener = bind_listener(args.port)
        print(json.dumps({"status": "starting", "storage_mode": "sqlite-reference",
                          "runtime_mode": "deterministic_business_only",
                          "url": "http://127.0.0.1:" + str(args.port),
                          "state": str(state.path)}, sort_keys=True), flush=True)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port,
                                               access_log=False, log_level="warning"))
        server.run(sockets=[listener])
        return 0
    except SetupError as error:
        parser.exit(2, "airline setup failed: " + str(error) + "\n")
    except ImportError:
        parser.exit(2, "airline startup dependency unavailable; use an existing prepared environment\n")
    except Exception:
        # Do not reflect raw provider/env/SQL/configuration errors into output.
        parser.exit(2, "airline operation failed; outcome may require local state review\n")
    finally:
        if listener is not None:
            listener.close()


if __name__ == "__main__":
    raise SystemExit(main())
