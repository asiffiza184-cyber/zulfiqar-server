"""Interactive first-Owner setup using local server files only.

This helper never asks for a password on an HTTP request and does not create an
app-launch lock. It is a one-time administrator bootstrap for the server.
"""
from __future__ import annotations

import asyncio
import getpass
import os
import shlex
import sys
from pathlib import Path


def _load_private_env(env_path: Path) -> None:
    """Read simple KEY=VALUE pairs without executing .env as shell code."""
    if not env_path.is_file():
        raise SystemExit("backend/.env is missing. Run the Termux server launcher first.")
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, raw_value = line.split("=", 1)
        key = key.strip()
        if not key or not key.replace("_", "").isalnum():
            continue
        try:
            parts = shlex.split(raw_value.strip(), comments=False, posix=True)
            value = parts[0] if parts else ""
        except ValueError:
            value = raw_value.strip()
        os.environ.setdefault(key, value)


def _remove_setup_token(env_path: Path) -> None:
    lines = env_path.read_text(encoding="utf-8").splitlines()
    filtered = [line for line in lines if line.split("=", 1)[0].strip() != "ZULFIQAR_SETUP_TOKEN"]
    temporary = env_path.with_suffix(env_path.suffix + ".tmp")
    temporary.write_text("\n".join(filtered).rstrip() + "\n", encoding="utf-8")
    os.chmod(temporary, 0o600)
    os.replace(temporary, env_path)
    os.chmod(env_path, 0o600)


async def _create_owner() -> None:
    from .security import SecurityStore
    from .settings import Settings

    settings = Settings()
    if len(settings.security_setup_token.encode("utf-8")) < 32:
        raise SystemExit("One-time setup token is missing. Run the Termux server preparation again.")

    store = SecurityStore(settings.security_database_path)
    await store.initialize()
    if await store.admin_count() != 0:
        raise SystemExit("Owner setup is already complete. No account changes were made.")

    print("\nFirst-time ZULFIQAR E SPORTS server Owner setup")
    print("This password is for server administration only; it is NOT an Android app-launch lock.")
    username = input("Choose Owner username: ").strip()
    password = getpass.getpass("Choose Owner password (12+ characters): ")
    confirm = getpass.getpass("Confirm Owner password: ")
    if password != confirm:
        raise SystemExit("Passwords did not match. No account was created.")

    confirmation = input("Type CREATE OWNER to continue: ").strip()
    if confirmation != "CREATE OWNER":
        raise SystemExit("Cancelled. No account was created.")

    try:
        owner = await store.bootstrap_owner(
            settings.security_setup_token,
            settings.security_setup_token,
            username,
            password,
        )
    except (ValueError, PermissionError, RuntimeError) as exc:
        raise SystemExit(f"Owner setup failed: {exc}") from None

    env_path = Path(__file__).resolve().parents[1] / ".env"
    if env_path.exists():
        _remove_setup_token(env_path)
    data_dir = Path(settings.security_database_path).resolve().parent
    marker = data_dir / ".setup-token-created"
    marker.unlink(missing_ok=True)
    os.environ.pop("ZULFIQAR_SETUP_TOKEN", None)
    print(f"Owner account created: {owner['username']}")
    print("The one-time setup token was removed. Save the server Owner credentials securely.")


def main() -> int:
    backend_dir = Path(__file__).resolve().parents[1]
    env_path = backend_dir / ".env"
    _load_private_env(env_path)
    asyncio.run(_create_owner())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
