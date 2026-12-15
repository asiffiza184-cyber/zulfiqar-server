"""Safe local launcher for the ZULFIQAR E SPORTS personal server."""
from __future__ import annotations

import ipaddress
import os
import shlex
from pathlib import Path


def _load_private_env() -> None:
    """Load a simple KEY=VALUE .env without executing it as shell code."""
    env_path = Path(__file__).resolve().parent / ".env"
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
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
        os.environ.setdefault(key, value)


def main() -> None:
    _load_private_env()
    import uvicorn

    host = os.getenv("SERVER_HOST", "127.0.0.1").strip()
    port = int(os.getenv("PORT", "8080"))
    if not 1 <= port <= 65535:
        raise SystemExit("PORT must be between 1 and 65535")
    try:
        loopback = host.lower() == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = False
    if not loopback:
        raise SystemExit(
            "Phase 1 server launcher binds to loopback only. Remote/LAN binding is intentionally disabled "
            "until HTTPS and trusted-device pairing are completed."
        )
    uvicorn.run("app.main:app", host=host, port=port, reload=False, proxy_headers=False)


if __name__ == "__main__":
    main()
