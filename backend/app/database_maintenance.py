"""Verified backup, integrity-check, and guarded restore for server SQLite DBs.

Run from backend/:
  python -m app.database_maintenance status
  python -m app.database_maintenance backup --output-dir ./backups
  python -m app.database_maintenance verify ./backups/<backup-folder>
  python -m app.database_maintenance restore ./backups/<backup-folder> --confirm-server-stopped

Restore is deliberately refused unless the operator explicitly confirms that
FastAPI/Termux has been stopped. A safety snapshot is created before replacement.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import shlex
import shutil
import sqlite3
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .settings import Settings

BACKUP_FORMAT_VERSION = 1
BACKUP_FILES = {
    "sync_gateway.sqlite3": "sync",
    "admin_security.sqlite3": "security",
}
SUPPORTED_DB_SCHEMA_VERSIONS = {"sync_gateway.sqlite3": 2, "admin_security.sqlite3": 1}


def _load_backend_env() -> None:
    """Load backend/.env without evaluating it as shell source."""
    env_path = Path(__file__).resolve().parents[1] / ".env"
    if not env_path.is_file():
        return
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or not key.replace("_", "").isalnum():
            continue
        try:
            parts = shlex.split(value.strip(), comments=False, posix=True)
            parsed = parts[0] if parts else ""
        except ValueError:
            parsed = value.strip()
        os.environ.setdefault(key, parsed)


def _connect_readonly(path: Path) -> sqlite3.Connection:
    uri = path.resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=30)
    connection.execute("PRAGMA busy_timeout=30000")
    return connection


def _sqlite_health(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"Database file is missing: {path}")
    connection = _connect_readonly(path)
    try:
        integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
        foreign_key_errors = connection.execute("PRAGMA foreign_key_check").fetchall()
        user_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        journal_mode = str(connection.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        tables = {
            str(row[0]) for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        if integrity != "ok":
            raise RuntimeError(f"SQLite integrity check failed for {path.name}: {integrity}")
        if foreign_key_errors:
            raise RuntimeError(f"SQLite foreign-key check failed for {path.name}")
        return {
            "integrity": integrity,
            "foreignKeyViolations": len(foreign_key_errors),
            "userVersion": user_version,
            "journalMode": journal_mode,
            "tableCount": len(tables),
        }
    finally:
        connection.close()


def _online_snapshot(source: Path, destination: Path) -> dict[str, Any]:
    """Use SQLite's online backup API, which includes committed WAL content."""
    source = source.resolve()
    destination = destination.resolve()
    if source == destination:
        raise ValueError("Backup destination must differ from the live database")
    if not source.is_file():
        raise FileNotFoundError(f"Live database is missing: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.unlink(missing_ok=True)
    src = sqlite3.connect(source, timeout=30)
    dst = sqlite3.connect(destination, timeout=30)
    try:
        src.execute("PRAGMA busy_timeout=30000")
        dst.execute("PRAGMA busy_timeout=30000")
        src.backup(dst, pages=256, sleep=0.05)
        dst.commit()
    finally:
        dst.close()
        src.close()
    health = _sqlite_health(destination)
    try:
        os.chmod(destination, 0o600)
    except OSError:
        pass
    return health


def checkpoint_database(path: str | Path, mode: str = "PASSIVE") -> dict[str, int]:
    normalized = mode.upper()
    if normalized not in {"PASSIVE", "FULL", "RESTART", "TRUNCATE"}:
        raise ValueError("Unsupported WAL checkpoint mode")
    db_path = Path(path).expanduser().resolve()
    if not db_path.is_file():
        raise FileNotFoundError(f"Database file is missing: {db_path}")
    connection = sqlite3.connect(db_path, timeout=30)
    try:
        connection.execute("PRAGMA busy_timeout=30000")
        row = connection.execute(f"PRAGMA wal_checkpoint({normalized})").fetchone()
        return {"busy": int(row[0]), "logFrames": int(row[1]), "checkpointedFrames": int(row[2])}
    finally:
        connection.close()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def create_backup(sync_database: str | Path, security_database: str | Path,
                  output_dir: str | Path) -> Path:
    sync_path = Path(sync_database).expanduser().resolve()
    security_path = Path(security_database).expanduser().resolve()
    if sync_path == security_path:
        raise ValueError("SYNC_GATEWAY_DB and ADMIN_SECURITY_DB must be separate files")

    output_root = Path(output_dir).expanduser().resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(output_root, 0o700)
    except OSError:
        pass

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    final_dir = output_root / f"zfq-server-backup-{stamp}-{uuid.uuid4().hex[:8]}"
    temp_dir = Path(tempfile.mkdtemp(prefix=".zfq-backup-building-", dir=output_root))
    try:
        source_map = {
            "sync_gateway.sqlite3": sync_path,
            "admin_security.sqlite3": security_path,
        }
        entries: dict[str, dict[str, Any]] = {}
        for filename, source in source_map.items():
            target = temp_dir / filename
            health = _online_snapshot(source, target)
            entries[filename] = {
                "sha256": _sha256(target),
                "sizeBytes": target.stat().st_size,
                "sqlite": health,
            }

        manifest = {
            "format": "ZULFIQAR_SERVER_BACKUP",
            "formatVersion": BACKUP_FORMAT_VERSION,
            "createdAtUtc": datetime.now(timezone.utc).isoformat(),
            "files": entries,
        }
        manifest_path = temp_dir / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        try:
            os.chmod(manifest_path, 0o600)
        except OSError:
            pass
        os.replace(temp_dir, final_dir)
        try:
            os.chmod(final_dir, 0o700)
        except OSError:
            pass
        return final_dir
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


def verify_backup(backup_dir: str | Path) -> dict[str, Any]:
    folder = Path(backup_dir).expanduser().resolve()
    manifest_path = folder / "manifest.json"
    if not folder.is_dir() or not manifest_path.is_file():
        raise FileNotFoundError("Backup folder or manifest.json was not found")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("format") != "ZULFIQAR_SERVER_BACKUP":
        raise ValueError("Unsupported backup format")
    if manifest.get("formatVersion") != BACKUP_FORMAT_VERSION:
        raise ValueError("Unsupported server backup format version")
    files = manifest.get("files")
    if not isinstance(files, dict) or set(files) != set(BACKUP_FILES):
        raise ValueError("Backup must contain exactly the sync and admin-security databases")

    verified: dict[str, Any] = {}
    for filename in BACKUP_FILES:
        path = folder / filename
        metadata = files.get(filename)
        if not isinstance(metadata, dict) or not path.is_file():
            raise ValueError(f"Backup file is missing: {filename}")
        if path.stat().st_size != int(metadata.get("sizeBytes", -1)):
            raise ValueError(f"Backup file size does not match manifest: {filename}")
        if not hmac.compare_digest(_sha256(path), str(metadata.get("sha256", ""))):
            raise ValueError(f"Backup checksum mismatch: {filename}")
        health = _sqlite_health(path)
        expected_health = metadata.get("sqlite") or {}
        if int(expected_health.get("userVersion", -1)) != health["userVersion"]:
            raise ValueError(f"Backup SQLite schema version mismatch: {filename}")
        supported_version = SUPPORTED_DB_SCHEMA_VERSIONS[filename]
        if health["userVersion"] != supported_version:
            raise ValueError(
                f"Backup schema for {filename} is {health['userVersion']}; "
                f"this server supports {supported_version}"
            )
        verified[filename] = health | {"sizeBytes": path.stat().st_size}

    return {
        "valid": True,
        "formatVersion": BACKUP_FORMAT_VERSION,
        "createdAtUtc": manifest.get("createdAtUtc"),
        "files": verified,
    }


def restore_backup(backup_dir: str | Path, sync_database: str | Path,
                   security_database: str | Path, *, server_stopped: bool,
                   safety_backup_dir: str | Path | None = None) -> dict[str, Any]:
    if not server_stopped:
        raise PermissionError("Stop the FastAPI/Termux server and pass --confirm-server-stopped before restore")
    folder = Path(backup_dir).expanduser().resolve()
    verified = verify_backup(folder)
    sync_path = Path(sync_database).expanduser().resolve()
    security_path = Path(security_database).expanduser().resolve()
    if sync_path == security_path:
        raise ValueError("SYNC_GATEWAY_DB and ADMIN_SECURITY_DB must be separate files")
    if not sync_path.is_file() or not security_path.is_file():
        raise FileNotFoundError("Both live databases must exist before a paired restore can run")

    safety_root = Path(safety_backup_dir).expanduser().resolve() if safety_backup_dir else sync_path.parent / "pre-restore-safety"
    safety = create_backup(sync_path, security_path, safety_root)

    targets = {
        "sync_gateway.sqlite3": sync_path,
        "admin_security.sqlite3": security_path,
    }
    staged: dict[str, Path] = {}
    replaced: list[Path] = []
    transaction_id = uuid.uuid4().hex[:10]
    try:
        for filename, target in targets.items():
            target.parent.mkdir(parents=True, exist_ok=True)
            stage = target.with_name(f".{target.name}.restore-{transaction_id}.tmp")
            _online_snapshot(folder / filename, stage)
            staged[filename] = stage

        # The service must be stopped: remove stale WAL/SHM sidecars only after
        # the verified staged snapshots and safety copy are ready.
        for target in targets.values():
            for suffix in ("-wal", "-shm"):
                Path(str(target) + suffix).unlink(missing_ok=True)

        for filename, target in targets.items():
            os.replace(staged[filename], target)
            replaced.append(target)
            try:
                os.chmod(target, 0o600)
            except OSError:
                pass

        # Validate the restored pair after replacement.
        restored_health = {name: _sqlite_health(path) for name, path in targets.items()}
        return {
            "restored": True,
            "safetyBackup": str(safety),
            "databases": restored_health,
        }
    except Exception:
        # Roll back any target already replaced, using the verified safety copy.
        verify_backup(safety)
        for filename, target in targets.items():
            if target in replaced:
                rollback_stage = target.with_name(f".{target.name}.rollback-{transaction_id}.tmp")
                _online_snapshot(safety / filename, rollback_stage)
                os.replace(rollback_stage, target)
        raise
    finally:
        for stage in staged.values():
            stage.unlink(missing_ok=True)


def _load_live_settings() -> Settings:
    _load_backend_env()
    settings = Settings()
    if Path(settings.database_path).expanduser().resolve() == Path(settings.security_database_path).expanduser().resolve():
        raise ValueError("SYNC_GATEWAY_DB and ADMIN_SECURITY_DB must point to different files")
    return settings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ZULFIQAR E SPORTS server database maintenance")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="Check live database integrity and schema versions")
    checkpoint_parser = sub.add_parser("checkpoint", help="Checkpoint WAL files for both server databases")
    checkpoint_parser.add_argument("--mode", choices=["PASSIVE", "FULL", "RESTART", "TRUNCATE"], default="PASSIVE")
    backup_parser = sub.add_parser("backup", help="Create a verified online backup of both server databases")
    backup_parser.add_argument("--output-dir", default="./backups")
    verify_parser = sub.add_parser("verify", help="Verify hashes and SQLite integrity of a backup folder")
    verify_parser.add_argument("backup_dir")
    restore_parser = sub.add_parser("restore", help="Restore both DBs after stopping the server")
    restore_parser.add_argument("backup_dir")
    restore_parser.add_argument("--confirm-server-stopped", action="store_true")
    restore_parser.add_argument("--safety-backup-dir", default=None)
    args = parser.parse_args(argv)

    try:
        settings = _load_live_settings()
        sync_path = Path(settings.database_path).expanduser().resolve()
        security_path = Path(settings.security_database_path).expanduser().resolve()
        if args.command == "status":
            report = {
                "syncGateway": _sqlite_health(sync_path),
                "adminSecurity": _sqlite_health(security_path),
                "pathsAreSeparate": sync_path != security_path,
            }
        elif args.command == "checkpoint":
            report = {
                "syncGateway": checkpoint_database(sync_path, args.mode),
                "adminSecurity": checkpoint_database(security_path, args.mode),
            }
        elif args.command == "backup":
            folder = create_backup(sync_path, security_path, args.output_dir)
            report = {"backupCreated": True, "folder": str(folder), "verification": verify_backup(folder)}
        elif args.command == "verify":
            report = verify_backup(args.backup_dir)
        else:
            report = restore_backup(
                args.backup_dir, sync_path, security_path,
                server_stopped=args.confirm_server_stopped,
                safety_backup_dir=args.safety_backup_dir,
            )
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0
    except Exception as exc:
        print(f"Database maintenance failed: {exc.__class__.__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
