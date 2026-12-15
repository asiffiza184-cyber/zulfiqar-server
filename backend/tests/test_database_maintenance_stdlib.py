from pathlib import Path
"""Standard-library tests for paired SQLite backup/verify/restore tooling."""
import sqlite3

import pytest

from app.database_maintenance import create_backup, restore_backup, verify_backup


def make_database(path, table, value, schema_version):
    db = sqlite3.connect(path)
    db.execute(f"CREATE TABLE {table}(id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
    db.execute(f"INSERT INTO {table}(value) VALUES(?)", (value,))
    db.execute(f"PRAGMA user_version={int(schema_version)}")
    db.commit()
    db.close()


def read_value(path, table):
    db = sqlite3.connect(path)
    try:
        return db.execute(f"SELECT value FROM {table} WHERE id=1").fetchone()[0]
    finally:
        db.close()


def test_online_backup_and_manifest_verification(tmp_path):
    sync = tmp_path / "live" / "sync.sqlite3"
    security = tmp_path / "live" / "security.sqlite3"
    sync.parent.mkdir()
    make_database(sync, "changes", "record-a", 2)
    make_database(security, "admins", "owner-a", 1)

    folder = create_backup(sync, security, tmp_path / "backups")
    report = verify_backup(folder)

    assert report["valid"] is True
    assert report["files"]["sync_gateway.sqlite3"]["userVersion"] == 2
    assert report["files"]["admin_security.sqlite3"]["userVersion"] == 1
    assert read_value(folder / "sync_gateway.sqlite3", "changes") == "record-a"
    assert read_value(folder / "admin_security.sqlite3", "admins") == "owner-a"


def test_manifest_checksum_tampering_is_rejected(tmp_path):
    sync = tmp_path / "sync.sqlite3"
    security = tmp_path / "security.sqlite3"
    make_database(sync, "changes", "before", 2)
    make_database(security, "admins", "owner", 1)
    folder = create_backup(sync, security, tmp_path / "backups")
    with (folder / "sync_gateway.sqlite3").open("ab") as stream:
        stream.write(b"tamper")
    with pytest.raises(ValueError, match="size does not match"):
        verify_backup(folder)


def test_restore_requires_explicit_server_stopped_confirmation(tmp_path):
    sync = tmp_path / "sync.sqlite3"
    security = tmp_path / "security.sqlite3"
    make_database(sync, "changes", "live", 2)
    make_database(security, "admins", "live-owner", 1)
    folder = create_backup(sync, security, tmp_path / "backups")
    with pytest.raises(PermissionError, match="Stop the FastAPI/Termux server"):
        restore_backup(folder, sync, security, server_stopped=False)
    assert read_value(sync, "changes") == "live"


def test_restore_creates_safety_snapshot_and_restores_both_databases(tmp_path):
    sync = tmp_path / "live" / "sync.sqlite3"
    security = tmp_path / "live" / "security.sqlite3"
    sync.parent.mkdir()
    make_database(sync, "changes", "old-data", 2)
    make_database(security, "admins", "old-owner", 1)

    restore_folder = create_backup(sync, security, tmp_path / "restore-source")
    # Change current DBs after the restore point was captured.
    db = sqlite3.connect(sync)
    db.execute("UPDATE changes SET value='new-live-data'")
    db.commit(); db.close()
    db = sqlite3.connect(security)
    db.execute("UPDATE admins SET value='new-live-owner'")
    db.commit(); db.close()

    result = restore_backup(
        restore_folder, sync, security, server_stopped=True,
        safety_backup_dir=tmp_path / "safety",
    )

    assert result["restored"] is True
    assert read_value(sync, "changes") == "old-data"
    assert read_value(security, "admins") == "old-owner"
    assert verify_backup(result["safetyBackup"])["valid"] is True
    assert read_value(Path(result["safetyBackup"]) / "sync_gateway.sqlite3", "changes") == "new-live-data"


def test_backup_rejects_same_file_for_both_database_roles(tmp_path):
    db_path = tmp_path / "same.sqlite3"
    make_database(db_path, "anything", "x", 0)
    with pytest.raises(ValueError, match="must be separate files"):
        create_backup(db_path, db_path, tmp_path / "backups")


def test_backup_verification_rejects_unsupported_database_schema(tmp_path):
    sync = tmp_path / "sync.sqlite3"
    security = tmp_path / "security.sqlite3"
    make_database(sync, "changes", "data", 99)
    make_database(security, "admins", "owner", 1)
    folder = create_backup(sync, security, tmp_path / "backups")
    with pytest.raises(ValueError, match="this server supports 2"):
        verify_backup(folder)
