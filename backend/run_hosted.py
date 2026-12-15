"""Production-style launcher for a TLS-terminating hosted deployment.

The hosting platform must provide HTTPS at its edge and forward requests from
known proxy IPs/networks. Only those proxy peers may supply X-Forwarded-Proto.
The Termux run.py launcher remains loopback-only and unchanged.
"""
from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import os
import sqlite3
from pathlib import Path
from typing import Mapping


@dataclass(frozen=True)
class HostedConfig:
    port: int
    allowed_hosts: tuple[str, ...]
    trusted_proxy_ips: tuple[str, ...]
    data_dir: Path
    sync_db: Path
    security_db: Path
    proxy_headers: bool
    tls_certfile: str | None
    tls_keyfile: str | None


def _split_csv(value: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in value.split(",") if part.strip())


def _validate_host_entry(value: str) -> bool:
    if not value or "*" in value or "/" in value or " " in value:
        return False
    candidate = value.strip("[]")
    try:
        ipaddress.ip_address(candidate)
        return True
    except ValueError:
        pass
    if len(value) > 253 or value.startswith(".") or value.endswith("."):
        return False
    labels = value.split(".")
    return all(
        1 <= len(label) <= 63
        and label[0].isalnum()
        and label[-1].isalnum()
        and all(ch.isalnum() or ch == "-" for ch in label)
        for label in labels
    )


def _owner_already_bootstrapped(database_path: Path) -> bool:
    if not database_path.is_file():
        return False
    try:
        with sqlite3.connect(f"file:{database_path}?mode=ro", uri=True, timeout=1.0) as db:
            exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='admins'"
            ).fetchone()
            if not exists:
                return False
            return db.execute("SELECT 1 FROM admins WHERE role='owner' AND active=1 LIMIT 1").fetchone() is not None
    except sqlite3.Error:
        return False


def validate_hosted_environment(env: Mapping[str, str]) -> HostedConfig:
    """Validate production requirements before binding to 0.0.0.0."""
    if env.get("REQUIRE_HTTPS", "true").strip().lower() not in {"1", "true", "yes", "on"}:
        raise ValueError("Hosted deployments require REQUIRE_HTTPS=true")

    jwt_secret = env.get("SECURITY_JWT_SECRET", "")
    setup_token = env.get("ZULFIQAR_SETUP_TOKEN", "")
    if len(jwt_secret.encode("utf-8")) < 32:
        raise ValueError("SECURITY_JWT_SECRET must contain at least 32 random bytes")
    if setup_token and len(setup_token.encode("utf-8")) < 32:
        raise ValueError("ZULFIQAR_SETUP_TOKEN must contain at least 32 random bytes")
    if setup_token and jwt_secret == setup_token:
        raise ValueError("JWT secret and one-time setup token must be different values")

    allowed_hosts = _split_csv(env.get("ALLOWED_HOSTS", ""))
    if not allowed_hosts or any(not _validate_host_entry(host) for host in allowed_hosts):
        raise ValueError("ALLOWED_HOSTS must list exact hostnames or IPs; wildcard and empty values are not allowed")

    certfile = env.get("TLS_CERTFILE", "").strip() or None
    keyfile = env.get("TLS_KEYFILE", "").strip() or None
    if bool(certfile) != bool(keyfile):
        raise ValueError("Set both TLS_CERTFILE and TLS_KEYFILE for direct TLS, or leave both empty")
    proxy_entries = _split_csv(env.get("TRUSTED_PROXY_IPS", ""))
    if certfile and keyfile:
        if not Path(certfile).expanduser().is_file() or not Path(keyfile).expanduser().is_file():
            raise ValueError("TLS_CERTFILE and TLS_KEYFILE must point to mounted readable files")
        if not os.access(Path(certfile).expanduser(), os.R_OK) or not os.access(Path(keyfile).expanduser(), os.R_OK):
            raise ValueError("TLS certificate and private key must be readable by the non-root server user")
        proxy_headers = False
        proxy_entries = ()
    else:
        if not proxy_entries or "*" in proxy_entries:
            raise ValueError("Managed TLS hosting requires TRUSTED_PROXY_IPS with exact proxy IPs/CIDRs; '*' is forbidden")
        for entry in proxy_entries:
            try:
                ipaddress.ip_network(entry, strict=False)
            except ValueError as exc:
                raise ValueError(f"Invalid trusted proxy IP/network: {entry}") from exc
        proxy_headers = True

    try:
        port = int(env.get("PORT", "8000"))
    except ValueError as exc:
        raise ValueError("PORT must be an integer between 1 and 65535") from exc
    if not 1 <= port <= 65535:
        raise ValueError("PORT must be an integer between 1 and 65535")

    data_dir = Path(env.get("ZFQ_DATA_DIR", "/var/lib/zulfiqar")).expanduser().resolve()
    sync_db = Path(env.get("SYNC_GATEWAY_DB", str(data_dir / "sync_gateway.sqlite3"))).expanduser().resolve()
    security_db = Path(env.get("ADMIN_SECURITY_DB", str(data_dir / "admin_security.sqlite3"))).expanduser().resolve()
    if sync_db == security_db:
        raise ValueError("SYNC_GATEWAY_DB and ADMIN_SECURITY_DB must be separate persistent SQLite files")
    if data_dir not in sync_db.parents or data_dir not in security_db.parents:
        raise ValueError("Both server databases must live under ZFQ_DATA_DIR so one persistent volume protects them")
    if not setup_token and not _owner_already_bootstrapped(security_db):
        raise ValueError("ZULFIQAR_SETUP_TOKEN must contain at least 32 random bytes until the first Owner is created")

    data_dir.mkdir(parents=True, exist_ok=True)
    probe = data_dir / ".write-test"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise ValueError("ZFQ_DATA_DIR is not writable; attach a persistent writable volume at this path") from exc

    return HostedConfig(port, allowed_hosts, tuple(proxy_entries), data_dir, sync_db, security_db, proxy_headers, certfile, keyfile)


def main() -> None:
    config = validate_hosted_environment(os.environ)
    os.environ["REQUIRE_HTTPS"] = "true"
    os.environ["ALLOW_INSECURE_LOOPBACK"] = "false"
    os.environ["SYNC_GATEWAY_DB"] = str(config.sync_db)
    os.environ["ADMIN_SECURITY_DB"] = str(config.security_db)
    os.environ["ALLOWED_HOSTS"] = ",".join(config.allowed_hosts)

    import uvicorn

    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=config.port,
        reload=False,
        proxy_headers=config.proxy_headers,
        forwarded_allow_ips=",".join(config.trusted_proxy_ips),
        ssl_certfile=config.tls_certfile,
        ssl_keyfile=config.tls_keyfile,
        server_header=False,
        access_log=False,
        timeout_keep_alive=5,
        limit_concurrency=200,
    )


if __name__ == "__main__":
    main()
