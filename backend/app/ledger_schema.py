"""SQLite schema migrations and invariants for the sync ledger.

This module intentionally uses the standard-library sqlite3 API so migrations
can be inspected and tested independently of the async request layer.
"""
from __future__ import annotations

import sqlite3

LEDGER_SCHEMA_VERSION = 3


def _execute_all(db: sqlite3.Connection, statements: tuple[str, ...]) -> None:
    for statement in statements:
        db.execute(statement)


def _migration_1(db: sqlite3.Connection) -> None:
    """Create the original durable journal schema without deleting old data."""
    _execute_all(db, (
        """CREATE TABLE IF NOT EXISTS changes (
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
        )""",
        "CREATE INDEX IF NOT EXISTS idx_changes_entity ON changes(entity_type, entity_id, version)",
        """CREATE TABLE IF NOT EXISTS entity_heads (
            entity_type TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            version INTEGER NOT NULL,
            PRIMARY KEY(entity_type, entity_id)
        )""",
        """CREATE TABLE IF NOT EXISTS provider_state (
            provider TEXT PRIMARY KEY,
            enabled INTEGER NOT NULL DEFAULT 0,
            reachable INTEGER,
            message TEXT,
            last_test_ms INTEGER
        )""",
        """CREATE TABLE IF NOT EXISTS provider_delivery (
            change_id TEXT NOT NULL,
            provider TEXT NOT NULL,
            state TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            updated_at_ms INTEGER NOT NULL,
            PRIMARY KEY(change_id, provider)
        )""",
    ))


def _migration_2(db: sqlite3.Connection) -> None:
    """Make provider delivery rows referentially safe and state-constrained."""
    db.execute("DROP TABLE IF EXISTS provider_delivery_v2")
    db.execute("""CREATE TABLE provider_delivery_v2 (
        change_id TEXT NOT NULL REFERENCES changes(change_id) ON DELETE CASCADE,
        provider TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('PENDING','FAILED','SYNCED')),
        attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
        last_error TEXT CHECK(last_error IS NULL OR length(last_error) <= 500),
        updated_at_ms INTEGER NOT NULL CHECK(updated_at_ms > 0),
        PRIMARY KEY(change_id, provider)
    )""")
    db.execute("""INSERT INTO provider_delivery_v2
        (change_id, provider, state, attempts, last_error, updated_at_ms)
        SELECT d.change_id, d.provider,
               CASE WHEN d.state IN ('PENDING','FAILED','SYNCED') THEN d.state ELSE 'FAILED' END,
               MAX(d.attempts, 0),
               CASE WHEN d.last_error IS NULL THEN NULL ELSE substr(d.last_error, 1, 500) END,
               MAX(d.updated_at_ms, 1)
        FROM provider_delivery d
        JOIN changes c ON c.change_id=d.change_id""")
    db.execute("DROP TABLE provider_delivery")
    db.execute("ALTER TABLE provider_delivery_v2 RENAME TO provider_delivery")
    db.execute("CREATE INDEX IF NOT EXISTS idx_provider_delivery_state ON provider_delivery(provider, state, updated_at_ms)")


def _migration_3(db: sqlite3.Connection) -> None:
    """Fix the entity-head INSERT guard so UPSERT updates reach UPDATE invariants.

    SQLite runs a BEFORE INSERT trigger before resolving ON CONFLICT DO UPDATE.
    The v2 trigger therefore rejected every second version of an existing entity.
    Restrict the INSERT guard to genuinely new entity-head rows; the existing
    UPDATE trigger validates the version increment for conflict updates.
    """
    db.execute("DROP TRIGGER IF EXISTS entity_heads_validate_insert")
    db.execute("""CREATE TRIGGER entity_heads_validate_insert
        BEFORE INSERT ON entity_heads
        WHEN NOT EXISTS (
            SELECT 1 FROM entity_heads
            WHERE entity_type=NEW.entity_type AND entity_id=NEW.entity_id
        )
        BEGIN
            SELECT CASE WHEN NEW.version <> 1
                THEN RAISE(ABORT, 'new entity head must start at version 1') END;
            SELECT CASE WHEN NOT EXISTS (
                SELECT 1 FROM changes WHERE entity_type=NEW.entity_type
                AND entity_id=NEW.entity_id AND version=NEW.version
            ) THEN RAISE(ABORT, 'entity head requires a matching journal change') END;
        END""")


def _install_invariant_triggers(db: sqlite3.Connection) -> None:
    _execute_all(db, (
        """CREATE TRIGGER IF NOT EXISTS changes_validate_insert
        BEFORE INSERT ON changes BEGIN
            SELECT CASE WHEN NEW.change_id='' OR NEW.device_id='' OR NEW.entity_id=''
                THEN RAISE(ABORT, 'ledger identifiers must not be empty') END;
            SELECT CASE WHEN NEW.entity_type NOT IN ('player','record','match_stat','slot_history','scoring_rule')
                THEN RAISE(ABORT, 'unsupported ledger entity type') END;
            SELECT CASE WHEN NEW.operation <> 'UPSERT'
                THEN RAISE(ABORT, 'unsupported ledger operation') END;
            SELECT CASE WHEN NEW.base_version < 0 OR NEW.version <> NEW.base_version + 1
                THEN RAISE(ABORT, 'invalid ledger version step') END;
            SELECT CASE WHEN COALESCE((SELECT version FROM entity_heads
                WHERE entity_type=NEW.entity_type AND entity_id=NEW.entity_id), 0) <> NEW.base_version
                THEN RAISE(ABORT, 'ledger base version mismatch') END;
            SELECT CASE WHEN NEW.created_at_ms <= 0
                THEN RAISE(ABORT, 'ledger timestamp must be positive') END;
        END""",
        """CREATE TRIGGER IF NOT EXISTS entity_heads_validate_insert
        BEFORE INSERT ON entity_heads
        WHEN NOT EXISTS (
            SELECT 1 FROM entity_heads
            WHERE entity_type=NEW.entity_type AND entity_id=NEW.entity_id
        )
        BEGIN
            SELECT CASE WHEN NEW.version <> 1
                THEN RAISE(ABORT, 'new entity head must start at version 1') END;
            SELECT CASE WHEN NOT EXISTS (
                SELECT 1 FROM changes WHERE entity_type=NEW.entity_type
                AND entity_id=NEW.entity_id AND version=NEW.version
            ) THEN RAISE(ABORT, 'entity head requires a matching journal change') END;
        END""",
        """CREATE TRIGGER IF NOT EXISTS entity_heads_validate_update
        BEFORE UPDATE ON entity_heads BEGIN
            SELECT CASE WHEN NEW.version <> OLD.version + 1
                THEN RAISE(ABORT, 'entity head version must increment by one') END;
            SELECT CASE WHEN NOT EXISTS (
                SELECT 1 FROM changes WHERE entity_type=NEW.entity_type
                AND entity_id=NEW.entity_id AND version=NEW.version
            ) THEN RAISE(ABORT, 'entity head requires a matching journal change') END;
        END""",
        """CREATE TRIGGER IF NOT EXISTS entity_heads_no_delete
        BEFORE DELETE ON entity_heads BEGIN
            SELECT RAISE(ABORT, 'entity heads are durable and cannot be deleted');
        END""",
        """CREATE TRIGGER IF NOT EXISTS changes_no_update
        BEFORE UPDATE ON changes BEGIN
            SELECT RAISE(ABORT, 'sync journal is append-only');
        END""",
        """CREATE TRIGGER IF NOT EXISTS changes_no_delete
        BEFORE DELETE ON changes BEGIN
            SELECT RAISE(ABORT, 'sync journal is append-only');
        END""",
    ))


def _validate_existing_history(db: sqlite3.Connection) -> None:
    """Fail closed if existing journal data is inconsistent; never rewrite it."""
    bad_change = db.execute("""SELECT COUNT(*) FROM changes
        WHERE base_version < 0 OR version <> base_version + 1
           OR operation <> 'UPSERT' OR created_at_ms <= 0
           OR entity_type NOT IN ('player','record','match_stat','slot_history','scoring_rule')""").fetchone()[0]
    if bad_change:
        raise RuntimeError(f"Sync ledger contains {bad_change} invalid change rows; restore a verified backup before starting")

    bad_heads = db.execute("""SELECT COUNT(*) FROM entity_heads h
        LEFT JOIN (SELECT entity_type, entity_id, MAX(version) AS max_version, COUNT(*) AS row_count,
                          MIN(version) AS min_version
                   FROM changes GROUP BY entity_type, entity_id) c
          ON c.entity_type=h.entity_type AND c.entity_id=h.entity_id
        WHERE c.max_version IS NULL OR h.version <> c.max_version
           OR c.min_version <> 1 OR c.row_count <> c.max_version""").fetchone()[0]
    missing_heads = db.execute("""SELECT COUNT(*) FROM (
        SELECT DISTINCT c.entity_type, c.entity_id FROM changes c
        LEFT JOIN entity_heads h ON h.entity_type=c.entity_type AND h.entity_id=c.entity_id
        WHERE h.entity_id IS NULL
    )""").fetchone()[0]
    if bad_heads or missing_heads:
        raise RuntimeError(
            "Sync ledger entity heads do not match the change journal; "
            "restore a verified backup before starting"
        )

    orphan_deliveries = db.execute("""SELECT COUNT(*) FROM provider_delivery d
        LEFT JOIN changes c ON c.change_id=d.change_id WHERE c.change_id IS NULL""").fetchone()[0]
    if orphan_deliveries:
        raise RuntimeError("Sync ledger has orphan provider-delivery rows; restore a verified backup before starting")


def initialize_ledger_schema(db: sqlite3.Connection) -> int:
    """Apply additive, data-preserving migrations and validate ledger invariants."""
    current = int(db.execute("PRAGMA user_version").fetchone()[0])
    if current > LEDGER_SCHEMA_VERSION:
        raise RuntimeError(
            f"Sync ledger schema {current} is newer than this server supports ({LEDGER_SCHEMA_VERSION})"
        )

    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=30000")

    db.execute("BEGIN IMMEDIATE")
    try:
        if current < 1:
            _migration_1(db)
            current = 1
        if current < 2:
            _migration_2(db)
            current = 2
        _install_invariant_triggers(db)
        if current < 3:
            _migration_3(db)
            current = 3
        _validate_existing_history(db)
        db.execute(f"PRAGMA user_version={LEDGER_SCHEMA_VERSION}")
        db.commit()
    except Exception:
        db.rollback()
        raise

    integrity = db.execute("PRAGMA quick_check").fetchone()[0]
    if integrity != "ok":
        raise RuntimeError(f"Sync ledger SQLite quick_check failed: {integrity}")
    fk_errors = db.execute("PRAGMA foreign_key_check").fetchall()
    if fk_errors:
        raise RuntimeError("Sync ledger contains foreign-key violations; restore a verified backup before starting")
    return LEDGER_SCHEMA_VERSION
