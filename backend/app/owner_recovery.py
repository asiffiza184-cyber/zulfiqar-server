"""One-time local-console recovery for the legacy fixed Owner account."""
from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sqlite3
import sys
from pathlib import Path

from .security import SecurityStore
from .settings import Settings

LEGACY_USERNAME = "hussain"


def _legacy_owner_exists(database_path: str) -> bool:
    path = Path(database_path)
    if not path.exists():
        return False
    try:
        with sqlite3.connect(path) as db:
            row = db.execute(
                "SELECT 1 FROM admins WHERE username=? COLLATE NOCASE AND role='owner' LIMIT 1",
                (LEGACY_USERNAME,),
            ).fetchone()
        return row is not None
    except sqlite3.Error:
        return False


async def _reset_owner(database_path: str) -> None:
    store = SecurityStore(database_path)
    await store.initialize()
    current_username = input(f"Existing legacy Owner username [{LEGACY_USERNAME}]: ").strip() or LEGACY_USERNAME
    new_username = input("New Owner username: ").strip()
    password = getpass.getpass("New Owner password (12+ characters): ")
    confirm = getpass.getpass("Confirm new Owner password: ")
    if password != confirm:
        raise SystemExit("Passwords did not match. No changes were made.")
    if not new_username or not password:
        raise SystemExit("Username and password are required. No changes were made.")
    print("\nThis local operation will change the Owner credentials and revoke existing sessions.")
    confirm_action = input("Type RESET OWNER to continue: ").strip()
    if confirm_action != "RESET OWNER":
        raise SystemExit("Cancelled. No changes were made.")
    result = await store.recover_legacy_owner(current_username, new_username, password)
    print(f"Owner credentials updated for account: {result['username']}")
    print("All existing admin sessions were revoked. Sign in again when the server UI is available.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Local-only migration for the old fixed Owner account.")
    parser.add_argument("--check", action="store_true", help="fail when the legacy fixed Owner account still exists")
    parser.add_argument("--reset-legacy-owner", action="store_true", help="interactively rotate the legacy Owner credentials")
    parser.add_argument("--database", default=None, help="override ADMIN_SECURITY_DB")
    args = parser.parse_args()
    database_path = args.database or Settings().security_database_path

    if args.check:
        if _legacy_owner_exists(database_path):
            print("Legacy fixed Owner account detected. Run: python -m app.owner_recovery --reset-legacy-owner", file=sys.stderr)
            return 3
        print("No legacy fixed Owner account detected.")
        return 0

    if args.reset_legacy_owner:
        asyncio.run(_reset_owner(database_path))
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
