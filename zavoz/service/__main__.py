"""Generate private demo credentials and bind a local dispatcher API process."""

import argparse
import json
import os
from pathlib import Path
from secrets import token_urlsafe
import sys

import uvicorn

from .api import ROLES, create_app

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")


def _write_credentials(path, credentials):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        json.dump(credentials, file, indent=2)
    print(f"Created private role file {path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "serve", "init-tenants", "serve-tenants"))
    parser.add_argument("--db", type=Path, default=Path(".local/zavoz.sqlite"))
    parser.add_argument("--tokens", type=Path, default=Path(".local/roles.json"))
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--host", default="127.0.0.1",
                        help="network interface for the local API server")
    parser.add_argument("--tenant-tokens", type=Path, default=Path(".local/organization-roles.json"))
    parser.add_argument("--state-dir", type=Path, default=Path(".local/organizations"))
    parser.add_argument("--data-root", type=Path, default=Path("data"))
    parser.add_argument("--legacy-db", type=Path, help="explicitly adopt a legacy LORP database or its copy")
    parser.add_argument("--organization", action="append", default=[],
                        help="include this configured organization when generating tenant credentials")
    args = parser.parse_args()
    if args.command == "init":
        credentials = {token_urlsafe(32): (f"demo-{role}", role) for role in sorted(ROLES)}
        try:
            _write_credentials(args.tokens, credentials)
        except FileExistsError:
            parser.error("role file already exists")
        return

    if args.command in {"init-tenants", "serve-tenants"}:
        from ..domain import InvalidInput
        from .profiles import load_profile
        from .tenancy import create_tenant_app, read_credentials

        try:
            if args.command == "init-tenants":
                if not args.organization or len(set(args.organization)) != len(args.organization):
                    parser.error("give each --organization exactly once")
                for name in args.organization:
                    load_profile(args.data_root, name)
                credentials = {token_urlsafe(32): (name, f"demo-{role}", role)
                               for name in args.organization for role in sorted(ROLES)}
                _write_credentials(args.tenant_tokens, credentials)
                return
            credentials = read_credentials(args.tenant_tokens)
            if (not isinstance(credentials, dict) or not credentials
                    or any(not isinstance(binding, (tuple, list)) or len(binding) != 3
                           or not isinstance(binding[0], str) for binding in credentials.values())):
                raise ValueError("organization credentials require [organization, actor, role]")
            profiles = {name: load_profile(args.data_root, name)
                        for name in sorted({binding[0] for binding in credentials.values()})}
            app = create_tenant_app(profiles, state_dir=args.state_dir, credentials=credentials,
                                    legacy_db=args.legacy_db)
        except (OSError, InvalidInput, ValueError) as exc:
            if isinstance(exc, OSError):
                parser.error("cannot read or create the configured organization credential file")
            parser.error(str(exc))
    else:
        os.environ["ZAVOZ_TOKENS_FILE"] = str(args.tokens.resolve())
        app = create_app(db_path=args.db)

    os.umask(0o077)
    uvicorn.run(app, host=args.host, port=args.port, proxy_headers=False,
                limit_concurrency=20, timeout_keep_alive=5, access_log=False)


if __name__ == "__main__":
    main()
