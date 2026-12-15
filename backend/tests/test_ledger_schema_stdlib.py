"""Standard-library tests for ledger migrations and SQLite invariants."""
import sqlite3

import pytest

from app.ledger_schema import LEDGER_SCHEMA_VERSION, initialize_ledger_schema


def create_legacy_ledger(path):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE changes (
            cursor INTEGER PRIMARY KEY AUTOINCREMENT,
            change_id TEXT NOT NULL UNIQUE,
            device_id TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            base_version INTEGER NOT NULL,
            version INTEGER NOT NULL,
            operation TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at_ms INTEGER NOT NULL
        );
        CREATE INDEX idx_changes_entity ON changes(entity_type, entity_id, version);
        CREATE TABLE entity_heads (
            entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, version INTEGER NOT NULL,
            PRIMARY KEY(entity_type, entity_id)
        );
        CREATE TABLE provider_state (
            provider TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0,
            reachable INTEGER, message TEXT, last_test_ms INTEGER
        );
        CREATE TABLE provider_delivery (
            change_id TEXT NOT NULL, provider TEXT NOT NULL, state TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT, updated_at_ms INTEGER NOT NULL,
            PRIMARY KEY(change_id, provider)
        );
        INSERT INTO changes(change_id,device_id,entity_type,entity_id,base_version,version,operation,payload_json,created_at_ms)
        VALUES('change-000001','phone-one','player','player-one',0,1,'UPSERT','{"displayName":"ALI"}',1765000000000);
        INSERT INTO entity_heads(entity_type,entity_id,version) VALUES('player','player-one',1);
        INSERT INTO provider_state(provider,enabled) VALUES('firebase',0);
        INSERT INTO provider_delivery(change_id,provider,state,attempts,last_error,updated_at_ms)
        VALUES('change-000001','firebase','SYNCED',1,NULL,1765000001000);
        INSERT INTO provider_delivery(change_id,provider,state,attempts,last_error,updated_at_ms)
        VALUES('orphan-change','firebase','PENDING',0,NULL,1765000001000);
    """)
    db.commit()
    db.close()


def test_legacy_migration_preserves_valid_rows_and_drops_orphan_outbox(tmp_path):
    path = tmp_path / "sync.sqlite3"
    create_legacy_ledger(path)
    db = sqlite3.connect(path)
    try:
        assert initialize_ledger_schema(db) == LEDGER_SCHEMA_VERSION
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        assert db.execute("SELECT COUNT(*) FROM changes").fetchone()[0] == 1
        row = db.execute("SELECT state, attempts FROM provider_delivery").fetchone()
        assert row == ("SYNCED", 1)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        db.close()


def test_new_ledger_schema_enforces_version_chain_and_append_only_history(tmp_path):
    path = tmp_path / "new.sqlite3"
    db = sqlite3.connect(path)
    try:
        initialize_ledger_schema(db)
        with pytest.raises(sqlite3.IntegrityError, match="invalid ledger version step"):
            db.execute("""INSERT INTO changes
                (change_id,device_id,entity_type,entity_id,base_version,version,operation,payload_json,created_at_ms)
                VALUES('bad-change','device','player','p1',0,3,'UPSERT','{}',1765000000000)""")
        db.execute("""INSERT INTO changes
            (change_id,device_id,entity_type,entity_id,base_version,version,operation,payload_json,created_at_ms)
            VALUES('good-change','device','player','p1',0,1,'UPSERT','{}',1765000000000)""")
        db.execute("INSERT INTO entity_heads(entity_type,entity_id,version) VALUES('player','p1',1)")
        db.commit()
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("UPDATE changes SET payload_json='{}' WHERE change_id='good-change'")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("DELETE FROM changes WHERE change_id='good-change'")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("""INSERT INTO provider_delivery
                (change_id,provider,state,attempts,updated_at_ms)
                VALUES('missing-change','firebase','PENDING',0,1765000000000)""")
    finally:
        db.close()


def test_entity_head_cannot_skip_or_rewind_versions(tmp_path):
    path = tmp_path / "heads.sqlite3"
    db = sqlite3.connect(path)
    try:
        initialize_ledger_schema(db)
        db.execute("""INSERT INTO changes
            (change_id,device_id,entity_type,entity_id,base_version,version,operation,payload_json,created_at_ms)
            VALUES('change-1','device','record','r1',0,1,'UPSERT','{}',1765000000000)""")
        db.execute("INSERT INTO entity_heads(entity_type,entity_id,version) VALUES('record','r1',1)")
        db.commit()
        with pytest.raises(sqlite3.IntegrityError, match="increment by one"):
            db.execute("UPDATE entity_heads SET version=4 WHERE entity_type='record' AND entity_id='r1'")
    finally:
        db.close()


def test_entity_head_upsert_advances_existing_entity_and_migration_repairs_v2_trigger(tmp_path):
    path = tmp_path / "ledger-v2.sqlite3"
    db = sqlite3.connect(path)
    try:
        initialize_ledger_schema(db)
        # Simulate an existing v2 installation with its old unconditional INSERT trigger.
        db.execute("DROP TRIGGER entity_heads_validate_insert")
        db.execute("""CREATE TRIGGER entity_heads_validate_insert
            BEFORE INSERT ON entity_heads BEGIN
                SELECT CASE WHEN NEW.version <> 1
                    THEN RAISE(ABORT, 'new entity head must start at version 1') END;
                SELECT CASE WHEN NOT EXISTS (
                    SELECT 1 FROM changes WHERE entity_type=NEW.entity_type
                    AND entity_id=NEW.entity_id AND version=NEW.version
                ) THEN RAISE(ABORT, 'entity head requires a matching journal change') END;
            END""")
        db.execute("PRAGMA user_version=2")
        db.commit()

        assert initialize_ledger_schema(db) == 3
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3

        db.execute("""INSERT INTO changes
            (change_id,device_id,entity_type,entity_id,base_version,version,operation,payload_json,created_at_ms)
            VALUES('phase4-change-1','device','player','player-one',0,1,'UPSERT','{}',1765000000001)""")
        db.execute("INSERT INTO entity_heads(entity_type,entity_id,version) VALUES('player','player-one',1)")
        db.execute("""INSERT INTO changes
            (change_id,device_id,entity_type,entity_id,base_version,version,operation,payload_json,created_at_ms)
            VALUES('phase4-change-2','device','player','player-one',1,2,'UPSERT','{}',1765000000002)""")
        # This is the exact INSERT .. ON CONFLICT DO UPDATE used by SyncLedger.accept.
        db.execute("""INSERT INTO entity_heads(entity_type,entity_id,version) VALUES('player','player-one',2)
            ON CONFLICT(entity_type,entity_id) DO UPDATE SET version=excluded.version""")
        assert db.execute("SELECT version FROM entity_heads WHERE entity_type='player' AND entity_id='player-one'").fetchone()[0] == 2
        db.commit()
    finally:
        db.close()


def test_migration_refuses_newer_database_schema(tmp_path):
    path = tmp_path / "future.sqlite3"
    db = sqlite3.connect(path)
    try:
        db.execute("PRAGMA user_version=999")
        with pytest.raises(RuntimeError, match="newer than this server supports"):
            initialize_ledger_schema(db)
    finally:
        db.close()


def test_migration_fails_closed_on_inconsistent_legacy_head(tmp_path):
    path = tmp_path / "bad-legacy.sqlite3"
    create_legacy_ledger(path)
    db = sqlite3.connect(path)
    try:
        db.execute("UPDATE entity_heads SET version=3 WHERE entity_type='player'")
        db.commit()
        with pytest.raises(RuntimeError, match="entity heads do not match"):
            initialize_ledger_schema(db)
        # A failed migration is rolled back; the original history remains present.
        assert db.execute("SELECT COUNT(*) FROM changes").fetchone()[0] == 1
    finally:
        db.close()
