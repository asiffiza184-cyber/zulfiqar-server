# Phase 4 — Sync Ledger Integrity Migration

Server package `1.2.1` keeps API `1.2.0` and data contract `2`. It migrates the sync-ledger SQLite schema from version 2 to version 3 without rewriting journal data.

The v2 `BEFORE INSERT` trigger on `entity_heads` also ran for `INSERT ... ON CONFLICT DO UPDATE`, causing existing entities to be rejected when advancing beyond version 1. Migration 3 recreates that trigger with a `WHEN NOT EXISTS` guard. New entity heads must still begin at version 1 and match the journal; an existing head is checked by the update trigger and must advance exactly one version.

A runtime test covers `SyncLedger.accept` across versions 1 and 2. A schema migration regression test simulates a v2 database with the old trigger, applies the migration and validates the UPSERT.

The admin-security schema remains version 3. Android Room remains version 9. Record synchronization remains disabled by both release gates.
