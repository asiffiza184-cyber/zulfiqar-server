#!/usr/bin/env python3
"""Create a private server .env without storing fixed/default credentials.

Uses only the Python standard library so it can run before backend dependencies install.
"""
from __future__ import annotations

import argparse
import os
import secrets
import shlex
import sqlite3
import sys
from pathlib import Path

LEGACY_SECRET_KEYS = {"ZULFIQAR_ADMIN_TOKEN", "OWNER_USERNAME", "OWNER_PASSWORD"}
# Phase 1 is local-only. Preserve connector source, but never inherit old cloud credentials.
DISABLED_PROVIDER_KEYS = {"FIREBASE_PROJECT_ID", "GOOGLE_APPLICATION_CREDENTIALS", "MONGODB_URI", "POSTGRES_DSN"}
DEFAULTS = {
    "PORT": "8080",
    "SERVER_HOST": "127.0.0.1",
    "REQUIRE_HTTPS": "false",
    "ALLOW_INSECURE_LOOPBACK": "true",
    "ALLOWED_HOSTS": "localhost,127.0.0.1,[::1]",
    "SYNC_GATEWAY_DB": "./data/sync_gateway.sqlite3",
    "ADMIN_SECURITY_DB": "./data/admin_security.sqlite3",
    "SYNC_PAGE_MAX": "500",
    "FIREBASE_PROJECT_ID": "",
    "GOOGLE_APPLICATION_CREDENTIALS": "",
    "MONGODB_URI": "",
    "MONGODB_DATABASE": "zulfiqar_sync",
    "POSTGRES_DSN": "",
}


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text or text.startswith("#") or "=" not in text:
            continue
        key, value = text.split("=", 1)
        key = key.strip()
        if not key or not key.replace("_", "").isalnum():
            continue
        value = value.strip()
        try:
            parts = shlex.split(value, comments=False, posix=True)
            if len(parts) == 1:
                value = parts[0]
            elif len(parts) == 0:
                value = ""
        except ValueError:
            pass
        values[key] = value
    return values


def owner_count(db_path: Path) -> int:
    if not db_path.exists():
        return 0
    try:
        with sqlite3.connect(db_path) as db:
            row = db.execute("SELECT COUNT(*) FROM admins").fetchone()
        return int(row[0])
    except sqlite3.Error:
        return 0


def write_env(path: Path, values: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = "# Private ZULFIQAR E SPORTS server environment. Do not commit or share.\n"
    data += "".join(f"{key}={shlex.quote(value)}\n" for key, value in sorted(values.items()))
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(data, encoding="utf-8")
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)
    os.chmod(path, 0o600)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--shell", action="store_true", help="write shell-safe export commands to stdout")
    parser.add_argument("--rotate-setup-token", action="store_true")
    args = parser.parse_args()

    args.data_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(args.data_dir, 0o700)
    values = read_env(args.env_file)
    legacy_keys_found = bool(LEGACY_SECRET_KEYS.intersection(values))
    for key in LEGACY_SECRET_KEYS:
        values.pop(key, None)

    for key, value in DEFAULTS.items():
        values.setdefault(key, value)

    # Prevent old environment files from silently re-enabling cloud replication.
    for key in DISABLED_PROVIDER_KEYS:
        values[key] = ""

    jwt = values.get("SECURITY_JWT_SECRET", "")
    jwt_was_rotated = False
    if legacy_keys_found or len(jwt.encode("utf-8")) < 32 or jwt.lower().startswith(("replace", "change-me", "your-")):
        values["SECURITY_JWT_SECRET"] = secrets.token_urlsafe(48)
        jwt_was_rotated = True

    setup_token_generated = False
    if args.rotate_setup_token or legacy_keys_found:
        values["ZULFIQAR_SETUP_TOKEN"] = secrets.token_urlsafe(32)
        setup_token_generated = True
    elif len(values.get("ZULFIQAR_SETUP_TOKEN", "").encode("utf-8")) < 32:
        values["ZULFIQAR_SETUP_TOKEN"] = secrets.token_urlsafe(32)
        setup_token_generated = True

    security_db_value = values.get("ADMIN_SECURITY_DB", "./data/admin_security.sqlite3")
    security_db = Path(security_db_value)
    if not security_db.is_absolute():
        security_db = (args.env_file.parent / security_db).resolve()
    admins_exist = owner_count(security_db) > 0
    marker = args.data_dir / ".setup-token-created"
    if setup_token_generated:
        marker.unlink(missing_ok=True)

    # Once an Owner exists, bootstrap is permanently closed by the DB; remove the now-useless secret.
    if admins_exist:
        values.pop("ZULFIQAR_SETUP_TOKEN", None)
        marker.unlink(missing_ok=True)
    else:
        if not marker.exists():
            print("\nFIRST-TIME OWNER SETUP IS READY.", file=sys.stderr)
            print("Run `python -m app.owner_setup` from the backend directory to create the Owner locally.", file=sys.stderr)
            print("The random setup token stays in the private .env and is removed after successful setup.\n", file=sys.stderr)
            marker.write_text("shown\n", encoding="utf-8")
            os.chmod(marker, 0o600)

    if legacy_keys_found:
        print("Legacy global admin token/fixed Owner environment values were removed.", file=sys.stderr)
        print("The JWT signing secret was rotated; existing server sessions will need fresh sign-in.", file=sys.stderr)
    elif jwt_was_rotated:
        print("A strong JWT signing secret was generated and saved privately.", file=sys.stderr)

    write_env(args.env_file, values)
    if args.shell:
        for key, value in sorted(values.items()):
            print(f"export {key}={shlex.quote(value)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
