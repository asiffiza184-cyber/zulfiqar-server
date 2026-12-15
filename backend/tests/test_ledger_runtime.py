"""Async runtime tests for transactional sync-ledger behavior (requires aiosqlite)."""
from __future__ import annotations

import asyncio

import pytest

from app.ledger import SyncLedger


EPOCH = 1_765_000_000_000


def make_change(change_id: str, *, base: int = 0, version: int | None = None,
                entity_id: str = "player-001", payload: dict | None = None) -> dict:
    return {
        "changeId": change_id,
        "deviceId": "device-one",
        "entityType": "player",
        "entityId": entity_id,
        "baseVersion": base,
        "version": version if version is not None else base + 1,
        "operation": "UPSERT",
        "payload": payload or {"displayName": "ALI GAMER", "freeFireUid": "123456789"},
        "createdAtEpochMillis": EPOCH + version if version else EPOCH + base + 1,
    }


def run(coro):
    return asyncio.run(coro)


def test_ledger_accept_duplicate_conflict_and_snapshot(tmp_path):
    async def scenario():
        ledger = SyncLedger(str(tmp_path / "sync.sqlite3"))
        await ledger.initialize()

        first = make_change("change-000001")
        assert await ledger.accept(first, ["firebase"]) == ("accepted", 0)
        assert await ledger.accept(first, ["firebase"]) == ("duplicate", 1)

        mismatch = make_change("change-000001", payload={"displayName": "OTHER", "freeFireUid": "123456789"})
        assert (await ledger.accept(mismatch))[0] == "idempotency_mismatch"

        stale = make_change("change-000002", base=0, version=1)
        assert await ledger.accept(stale) == ("conflict", 1)

        second = make_change("change-000003", base=1, version=2, payload={"displayName": "ALI KING", "freeFireUid": "123456789"})
        assert await ledger.accept(second) == ("accepted", 1)

        state = await ledger.get_entity_state("player", "player-001")
        assert state["version"] == 2
        assert state["change"]["payload"]["displayName"] == "ALI KING"
        changes = await ledger.get_changes(0, 10)
        assert [item["version"] for item in changes] == [1, 2]
        assert changes[-1]["cursor"] == 2
        report = await ledger.integrity_report()
        assert report["ok"] is True
        checkpoint = await ledger.checkpoint("PASSIVE")
        assert set(checkpoint) == {"busy", "logFrames", "checkpointedFrames"}

    run(scenario())


def test_provider_delivery_attempts_count_attempts_not_state_transitions(tmp_path):
    async def scenario():
        ledger = SyncLedger(str(tmp_path / "sync.sqlite3"))
        await ledger.initialize()
        change = make_change("change-outbox-1")
        assert (await ledger.accept(change, ["firebase"]))[0] == "accepted"

        pending = await ledger.pending_deliveries("firebase")
        assert len(pending) == 1
        await ledger.set_delivery(change["changeId"], "firebase", "PENDING")
        await ledger.set_delivery(change["changeId"], "firebase", "SYNCED")

        assert await ledger.pending_deliveries("firebase") == []
        pending_count, failed_count, last_success = await ledger.provider_counts("firebase")
        assert (pending_count, failed_count) == (0, 0)
        assert last_success is not None

        # A later explicit retry increments attempts once more, not on success/failure transition.
        await ledger.set_delivery(change["changeId"], "firebase", "PENDING")
        await ledger.set_delivery(change["changeId"], "firebase", "FAILED", "provider failed")
        async with ledger._connect() as db:
            row = await (await db.execute(
                "SELECT attempts, state FROM provider_delivery WHERE change_id=? AND provider='firebase'",
                (change["changeId"],),
            )).fetchone()
        assert tuple(row) == (2, "FAILED")

    run(scenario())


def test_concurrent_writers_cannot_advance_same_entity_from_same_base(tmp_path):
    async def scenario():
        ledger = SyncLedger(str(tmp_path / "sync.sqlite3"))
        await ledger.initialize()
        one = make_change("concurrent-change-one")
        two = make_change("concurrent-change-two", payload={"displayName": "OTHER", "freeFireUid": "987654321"})
        results = await asyncio.gather(ledger.accept(one), ledger.accept(two))
        states = sorted(result[0] for result in results)
        assert states == ["accepted", "conflict"]
        report = await ledger.integrity_report()
        assert report["ok"] is True
        assert report["changeCount"] == 1

    run(scenario())


def test_ledger_rejects_bad_version_and_delivery_state(tmp_path):
    async def scenario():
        ledger = SyncLedger(str(tmp_path / "sync.sqlite3"))
        await ledger.initialize()
        with pytest.raises(ValueError, match=r"baseVersion \+ 1"):
            await ledger.accept(make_change("bad-version", base=2, version=9))
        with pytest.raises(ValueError, match="delivery state"):
            await ledger.set_delivery("does-not-exist", "firebase", "UNKNOWN")

    run(scenario())
