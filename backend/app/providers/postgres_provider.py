import json
from typing import Any
from .base import SyncProvider, ProviderError


class PostgresProvider(SyncProvider):
    name = "postgresql"

    def __init__(self, dsn: str):
        self.dsn = dsn
        self._engine = None

    @property
    def configured(self) -> bool:
        return bool(self.dsn)

    def _get_engine(self):
        if self._engine is None:
            try:
                from sqlalchemy.ext.asyncio import create_async_engine
                self._engine = create_async_engine(self.dsn, pool_pre_ping=True, pool_size=3, max_overflow=2)
            except Exception as exc:
                raise ProviderError(f"PostgreSQL engine initialization failed: {exc.__class__.__name__}") from exc
        return self._engine

    async def _ensure_tables(self) -> None:
        from sqlalchemy import text
        engine = self._get_engine()
        async with engine.begin() as connection:
            await connection.execute(text("""
                CREATE TABLE IF NOT EXISTS zfq_sync_changes (
                    change_id TEXT PRIMARY KEY,
                    entity_type TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    version BIGINT NOT NULL,
                    change_json JSONB NOT NULL,
                    received_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """))
            await connection.execute(text("""
                CREATE TABLE IF NOT EXISTS zfq_entities (
                    entity_key TEXT PRIMARY KEY,
                    entity_type TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    version BIGINT NOT NULL,
                    deleted BOOLEAN NOT NULL,
                    payload JSONB NOT NULL,
                    updated_at_ms BIGINT NOT NULL
                )
            """))

    async def test_connection(self) -> None:
        from sqlalchemy import text
        try:
            engine = self._get_engine()
            async with engine.begin() as connection:
                await connection.execute(text("SELECT 1"))
            await self._ensure_tables()
        except Exception as exc:
            raise ProviderError(f"PostgreSQL connection failed: {exc.__class__.__name__}") from exc

    async def write_change(self, change: dict[str, Any]) -> None:
        from sqlalchemy import text
        try:
            await self._ensure_tables()
            engine = self._get_engine()
            async with engine.begin() as connection:
                await connection.execute(text("""
                    INSERT INTO zfq_sync_changes(change_id, entity_type, entity_id, version, change_json)
                    VALUES(:change_id, :entity_type, :entity_id, :version, CAST(:change_json AS JSONB))
                    ON CONFLICT(change_id) DO NOTHING
                """), {
                    "change_id": change["changeId"],
                    "entity_type": change["entityType"],
                    "entity_id": change["entityId"],
                    "version": change["version"],
                    "change_json": json.dumps(change, separators=(",", ":")),
                })
                await connection.execute(text("""
                    INSERT INTO zfq_entities(entity_key, entity_type, entity_id, version, deleted, payload, updated_at_ms)
                    VALUES(:entity_key, :entity_type, :entity_id, :version, :deleted, CAST(:payload AS JSONB), :updated_at_ms)
                    ON CONFLICT(entity_key) DO UPDATE SET
                        entity_type=EXCLUDED.entity_type,
                        entity_id=EXCLUDED.entity_id,
                        version=EXCLUDED.version,
                        deleted=EXCLUDED.deleted,
                        payload=EXCLUDED.payload,
                        updated_at_ms=EXCLUDED.updated_at_ms
                    WHERE zfq_entities.version < EXCLUDED.version
                """), {
                    "entity_key": f"{change['entityType']}__{change['entityId']}",
                    "entity_type": change["entityType"],
                    "entity_id": change["entityId"],
                    "version": change["version"],
                    "deleted": change["operation"] == "DELETE",
                    "payload": json.dumps(change["payload"], separators=(",", ":")),
                    "updated_at_ms": change["createdAtEpochMillis"],
                })
        except Exception as exc:
            raise ProviderError(f"PostgreSQL write failed: {exc.__class__.__name__}") from exc

    async def close(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None
