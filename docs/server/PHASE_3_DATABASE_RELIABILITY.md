# Server Phase 3 — Database Reliability

This phase hardens the existing FastAPI SQLite stores. It adds no new user-facing application features and does not enable Android network access.

## Sync ledger durability

- SQLite journal mode is WAL.
- Every ledger connection enables foreign keys, a 30-second busy timeout, `synchronous=FULL`, and WAL auto-checkpointing.
- Ledger schema is tracked through `PRAGMA user_version` (current version 2).
- Existing pre-versioned Phase 2 databases migrate in place without deleting valid change history.
- Provider outbox rows now reference an existing journal change and constrain delivery states/attempt counts.
- Database triggers enforce UPSERT-only journal events, `version = baseVersion + 1`, sequential entity-head advancement, and append-only change history.
- Startup validates SQLite quick-check, foreign keys, contiguous per-entity versions, and entity-head consistency. It fails closed on inconsistent history rather than guessing or rewriting data.
- The existing server ledger remains the authoritative server sync journal. Optional Firebase/MongoDB/PostgreSQL replication remains disabled until a separate deliberate configuration step.

## Admin security database

The separate admin-security SQLite database uses WAL, `synchronous=FULL`, a 30-second busy timeout, auto-checkpointing, `PRAGMA user_version=1`, startup integrity checks, and private file mode where supported. `SYNC_GATEWAY_DB` and `ADMIN_SECURITY_DB` must point to different files.

## Paired backup and recovery

Run these commands from `backend/` inside the configured Python environment. The maintenance command reads `backend/.env` without executing it as shell code.

```bash
# Inspect both live SQLite databases
python -m app.database_maintenance status

# Create a verified online backup pair
python -m app.database_maintenance backup --output-dir ./backups

# Verify an existing backup folder
python -m app.database_maintenance verify ./backups/zfq-server-backup-<timestamp>-<id>

# Restore a verified pair (STOP the server first)
python -m app.database_maintenance restore ./backups/zfq-server-backup-<timestamp>-<id> --confirm-server-stopped
```

Backups use SQLite's online backup API, so committed WAL content is included. Both databases receive SHA-256 checksums and SQLite integrity/foreign-key checks. The two DB files are snapshotted sequentially, not as one cross-database transaction; each file is a valid SQLite snapshot. For a strict maintenance-window restore, stop the server first. Restore is refused without the explicit `--confirm-server-stopped` flag and creates a verified safety backup of the current pair before replacement.

Backup folders contain sensitive admin credential hashes, sessions, sync payloads, and player information. Keep the backup directory private and do not upload backups into a source repository or public storage.

## Recovery boundaries

- Backup verification checks checksums, SQLite integrity, foreign keys, and supported schema versions (sync ledger 2; admin security 1).
- Restore requires both live DB files to exist and the FastAPI/Termux process to be stopped.
- The restore tool verifies the source backup before touching live files.
- It creates a safety backup, stages both restored files, replaces the pair, and rolls back any already-replaced file if the process reports an error.
- A sudden power loss between the two file replacements cannot be made globally atomic with two independent SQLite files. Keep the safety backup until the restored server has passed status and login checks.
- The maintenance utility does not encrypt server backup files. Store them only in private storage or in a separately encrypted volume/archive. The Docker image declares `/var/lib/zulfiqar` as a volume; deployments must attach a persistent named volume or private host mount.

## Verification

The source package includes standard-library SQLite migration tests and paired backup/restore tests, plus async `SyncLedger` runtime tests for accepted/duplicate/conflicting changes, provider attempt counting, and concurrent writers (run by CI after installing backend requirements):

```bash
cd backend
PYTHONPATH=. python -m pytest -q tests/test_ledger_schema_stdlib.py tests/test_database_maintenance_stdlib.py
```

The repository validation runner also invokes these tests. The current code environment used for this release did not contain `aiosqlite`, and package-index DNS was unavailable; therefore the async `SyncLedger` runtime tests, full FastAPI/auth/provider test suite, and live Termux startup were not executed here. The dependency remains pinned in the server requirements. Android app source is unchanged in this phase; Android APK build and app-device testing remain separate verification tasks.
