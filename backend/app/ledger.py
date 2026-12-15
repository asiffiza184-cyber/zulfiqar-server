"""Durable SQLite sync journal and provider-delivery outbox."""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import aiosqlite

from .ledger_schema import LEDGER_SCHEMA_VERSION, initialize_ledger_schema


class SyncLedger:
    """Append-only sync journal with transactional entity heads and outbox.

    Android Room/SQLite remains the offline-first store. This server journal
    accepts versioned snapshots before optional provider replication. It is
    durable across process restarts and intentionally has no history deletion.
    """

    BUSY_TIMEOUT_MS = 30_000
    ALLOWED_DELIVERY_STATES = {"PENDING", "FAILED", "SYNCED"}
    ALLOWED_ENTITIES = {"player", "record", "match_stat", "slot_history", "scoring_rule"}

    def __init__(self, path: str):
        raw_path = str(path)
        if raw_path == ":memory:":
            raise ValueError("The sync ledger must use a persistent SQLite file, not :memory:")
        self.path = str(Path(raw_path).expanduser().resolve())

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[aiosqlite.Connection]:
        db = await aiosqlite.connect(self.path, timeout=self.BUSY_TIMEOUT_MS / 1000)
        try:
            await db.execute("PRAGMA foreign_keys=ON")
            await db.execute(f"PRAGMA busy_timeout={self.BUSY_TIMEOUT_MS}")
            await db.execute("PRAGMA synchronous=FULL")
            await db.execute("PRAGMA wal_autocheckpoint=1000")
            yield db
        finally:
            await db.close()

    def _initialize_sync(self) -> int:
        path = Path(self.path).expanduser().resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path, timeout=self.BUSY_TIMEOUT_MS / 1000)
        try:
            connection.execute(f"PRAGMA busy_timeout={self.BUSY_TIMEOUT_MS}")
            version = initialize_ledger_schema(connection)
        finally:
            connection.close()
        try:
            os.chmod(path, 0o600)
        except OSError:
            # Some filesystems (for example shared or emulated storage) do not
            # support POSIX modes. The server still relies on its private data dir.
            pass
        return version

    async def initialize(self) -> None:
        Path(self.path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(self._initialize_sync)

    async def accept(self, change: dict[str, Any], providers: list[str] | None = None) -> tuple[str, int]:
        """Atomically append a change, advance its entity head, and queue delivery."""
        providers = sorted(set(providers or []))
        try:
            base_version = int(change["baseVersion"])
            version = int(change["version"])
            entity_type = str(change["entityType"])
            entity_id = str(change["entityId"])
            change_id = str(change["changeId"])
            device_id = str(change["deviceId"])
            operation = str(change["operation"])
            created_at = int(change["createdAtEpochMillis"])
            canonical_payload = json.dumps(
                change["payload"], separators=(",", ":"), sort_keys=True, allow_nan=False
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Malformed sync change supplied to ledger") from exc

        if entity_type not in self.ALLOWED_ENTITIES or operation != "UPSERT":
            raise ValueError("Unsupported sync entity or operation")
        if not change_id or not device_id or not entity_id:
            raise ValueError("Sync identifiers must not be empty")
        if base_version < 0 or version != base_version + 1:
            raise ValueError("Sync version must equal baseVersion + 1")
        if created_at <= 0:
            raise ValueError("Sync timestamp must be positive")

        async with self._connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                duplicate = await (await db.execute(
                    "SELECT entity_type, entity_id, base_version, version, operation, payload_json, device_id "
                    "FROM changes WHERE change_id=?", (change_id,)
                )).fetchone()
                if duplicate:
                    same = (
                        duplicate[0] == entity_type and duplicate[1] == entity_id
                        and duplicate[2] == base_version and duplicate[3] == version
                        and duplicate[4] == operation and duplicate[5] == canonical_payload
                        and duplicate[6] == device_id
                    )
                    if same:
                        for provider in providers:
                            await db.execute(
                                "INSERT OR IGNORE INTO provider_delivery(change_id, provider, state, updated_at_ms) "
                                "VALUES(?, ?, 'PENDING', ?)", (change_id, provider, int(time.time() * 1000))
                            )
                    await db.commit()
                    return ("duplicate" if same else "idempotency_mismatch"), version

                row = await (await db.execute(
                    "SELECT version FROM entity_heads WHERE entity_type=? AND entity_id=?",
                    (entity_type, entity_id),
                )).fetchone()
                current = int(row[0]) if row else 0
                if current != base_version:
                    await db.rollback()
                    return "conflict", current

                now_ms = int(time.time() * 1000)
                await db.execute(
                    "INSERT INTO changes(change_id, device_id, entity_type, entity_id, base_version, version, operation, payload_json, created_at_ms) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    (change_id, device_id, entity_type, entity_id, base_version, version,
                     operation, canonical_payload, created_at),
                )
                await db.execute(
                    "INSERT INTO entity_heads(entity_type, entity_id, version) VALUES(?,?,?) "
                    "ON CONFLICT(entity_type, entity_id) DO UPDATE SET version=excluded.version",
                    (entity_type, entity_id, version),
                )
                for provider in providers:
                    await db.execute(
                        "INSERT OR IGNORE INTO provider_delivery(change_id, provider, state, updated_at_ms) "
                        "VALUES(?, ?, 'PENDING', ?)", (change_id, provider, now_ms)
                    )
                await db.commit()
                return "accepted", current
            except Exception:
                await db.rollback()
                raise

    async def get_changes(self, cursor: int, limit: int) -> list[dict[str, Any]]:
        if cursor < 0 or limit < 1:
            raise ValueError("cursor must be non-negative and limit must be positive")
        async with self._connect() as db:
            db.row_factory = aiosqlite.Row
            rows = await (await db.execute(
                "SELECT * FROM changes WHERE cursor>? ORDER BY cursor LIMIT ?", (cursor, limit)
            )).fetchall()
        return [self._row_to_change(row) | {"cursor": row["cursor"]} for row in rows]

    @staticmethod
    def _row_to_change(row: aiosqlite.Row) -> dict[str, Any]:
        return {
            "changeId": row["change_id"], "deviceId": row["device_id"],
            "entityType": row["entity_type"], "entityId": row["entity_id"],
            "baseVersion": row["base_version"], "version": row["version"],
            "operation": row["operation"], "payload": json.loads(row["payload_json"]),
            "createdAtEpochMillis": row["created_at_ms"],
        }

    async def get_entity_state(self, entity_type: str, entity_id: str) -> dict[str, Any] | None:
        async with self._connect() as db:
            db.row_factory = aiosqlite.Row
            head = await (await db.execute(
                "SELECT version FROM entity_heads WHERE entity_type=? AND entity_id=?",
                (entity_type, entity_id),
            )).fetchone()
            if head is None:
                return None
            row = await (await db.execute(
                "SELECT * FROM changes WHERE entity_type=? AND entity_id=? ORDER BY cursor DESC LIMIT 1",
                (entity_type, entity_id),
            )).fetchone()
        if row is None:
            raise RuntimeError("Ledger invariant violation: entity head has no matching change")
        if int(row["version"]) != int(head["version"]):
            raise RuntimeError("Ledger invariant violation: entity head does not match latest change")
        return {"version": int(head["version"]), "change": self._row_to_change(row)}

    async def latest_cursor(self) -> int:
        async with self._connect() as db:
            row = await (await db.execute("SELECT COALESCE(MAX(cursor),0) FROM changes")).fetchone()
            return int(row[0])

    async def set_provider_enabled(self, provider: str, enabled: bool) -> None:
        async with self._connect() as db:
            await db.execute(
                "INSERT INTO provider_state(provider, enabled) VALUES(?,?) "
                "ON CONFLICT(provider) DO UPDATE SET enabled=excluded.enabled",
                (provider, int(enabled)),
            )
            await db.commit()

    async def set_provider_health(self, provider: str, reachable: bool, message: str | None = None) -> None:
        async with self._connect() as db:
            await db.execute(
                "INSERT INTO provider_state(provider, enabled, reachable, message, last_test_ms) "
                "VALUES(?,0,?,?,?) ON CONFLICT(provider) DO UPDATE SET "
                "reachable=excluded.reachable, message=excluded.message, last_test_ms=excluded.last_test_ms",
                (provider, int(reachable), (message or "")[:400] or None, int(time.time() * 1000)),
            )
            await db.commit()

    async def provider_health(self, provider: str) -> tuple[bool | None, str | None]:
        async with self._connect() as db:
            row = await (await db.execute(
                "SELECT reachable, message FROM provider_state WHERE provider=?", (provider,)
            )).fetchone()
        if not row or row[0] is None:
            return None, row[1] if row else None
        return bool(row[0]), row[1]

    async def provider_enabled(self, provider: str) -> bool:
        async with self._connect() as db:
            row = await (await db.execute(
                "SELECT enabled FROM provider_state WHERE provider=?", (provider,)
            )).fetchone()
            return bool(row[0]) if row else False

    async def enqueue_provider_history(self, provider: str) -> None:
        async with self._connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                await db.execute("INSERT OR IGNORE INTO provider_state(provider, enabled) VALUES(?,0)", (provider,))
                await db.execute(
                    "INSERT OR IGNORE INTO provider_delivery(change_id, provider, state, updated_at_ms) "
                    "SELECT change_id, ?, 'PENDING', ? FROM changes",
                    (provider, int(time.time() * 1000)),
                )
                await db.commit()
            except Exception:
                await db.rollback()
                raise

    async def set_delivery(self, change_id: str, provider: str, state: str, error: str | None = None) -> None:
        if state not in self.ALLOWED_DELIVERY_STATES:
            raise ValueError("Unsupported provider delivery state")
        now_ms = int(time.time() * 1000)
        safe_error = (error or "")[:500] or None
        async with self._connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                await db.execute("""INSERT INTO provider_delivery
                    (change_id, provider, state, attempts, last_error, updated_at_ms)
                    VALUES(?,?,?,?,?,?)
                    ON CONFLICT(change_id, provider) DO UPDATE SET
                        state=excluded.state,
                        attempts=provider_delivery.attempts + CASE WHEN excluded.state='PENDING' THEN 1 ELSE 0 END,
                        last_error=excluded.last_error,
                        updated_at_ms=excluded.updated_at_ms""",
                    (change_id, provider, state, 1 if state == "PENDING" else 0, safe_error, now_ms))
                await db.commit()
            except Exception:
                await db.rollback()
                raise

    async def pending_deliveries(self, provider: str, limit: int = 200) -> list[dict[str, Any]]:
        if limit < 1:
            raise ValueError("limit must be positive")
        async with self._connect() as db:
            db.row_factory = aiosqlite.Row
            rows = await (await db.execute("""SELECT c.* FROM changes c
                JOIN provider_delivery d ON d.change_id=c.change_id
                WHERE d.provider=? AND d.state IN ('PENDING','FAILED')
                ORDER BY c.cursor LIMIT ?""", (provider, limit))).fetchall()
        return [self._row_to_change(row) for row in rows]

    async def provider_counts(self, provider: str) -> tuple[int, int, int | None]:
        async with self._connect() as db:
            rows = await (await db.execute("""SELECT
                SUM(CASE WHEN state='PENDING' THEN 1 ELSE 0 END),
                SUM(CASE WHEN state='FAILED' THEN 1 ELSE 0 END),
                MAX(CASE WHEN state='SYNCED' THEN updated_at_ms ELSE NULL END)
                FROM provider_delivery WHERE provider=?""", (provider,))).fetchone()
        return int(rows[0] or 0), int(rows[1] or 0), int(rows[2]) if rows[2] is not None else None

    async def integrity_report(self) -> dict[str, Any]:
        async with self._connect() as db:
            quick_check = (await (await db.execute("PRAGMA quick_check")).fetchone())[0]
            foreign_keys = await (await db.execute("PRAGMA foreign_key_check")).fetchall()
            schema_version = int((await (await db.execute("PRAGMA user_version")).fetchone())[0])
            row = await (await db.execute("SELECT COUNT(*), COALESCE(MAX(cursor),0) FROM changes")).fetchone()
            head_count = int((await (await db.execute("SELECT COUNT(*) FROM entity_heads")).fetchone())[0])
            delivery_count = int((await (await db.execute("SELECT COUNT(*) FROM provider_delivery")).fetchone())[0])
        return {
            "ok": quick_check == "ok" and not foreign_keys and schema_version == LEDGER_SCHEMA_VERSION,
            "quickCheck": quick_check,
            "foreignKeyViolations": len(foreign_keys),
            "schemaVersion": schema_version,
            "changeCount": int(row[0]),
            "latestCursor": int(row[1]),
            "entityHeadCount": head_count,
            "providerDeliveryCount": delivery_count,
        }

    async def checkpoint(self, mode: str = "PASSIVE") -> dict[str, int]:
        normalized = mode.upper()
        if normalized not in {"PASSIVE", "FULL", "RESTART", "TRUNCATE"}:
            raise ValueError("Unsupported WAL checkpoint mode")
        async with self._connect() as db:
            row = await (await db.execute(f"PRAGMA wal_checkpoint({normalized})")).fetchone()
        return {"busy": int(row[0]), "logFrames": int(row[1]), "checkpointedFrames": int(row[2])}
