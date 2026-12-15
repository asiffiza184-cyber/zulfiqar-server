# Server Phase 2 — App/Server Data Contract Alignment

**App baseline:** Android v0.20.0-offline  
**Server baseline:** FastAPI Sync Gateway Phase 1  
**Data contract:** v2  
**Room schema:** unchanged at v9

## Scope

No new end-user feature, app lock, UI page, remote provider activation, LAN/public binding, or Android internet permission was added. This phase aligns the existing Android data model and preserved Android sync reference with the existing FastAPI gateway.

## Mismatches found and fixed

1. The Android sync journal previously hard-coded every record status as lowercase `active`. The Room record supports `ACTIVE`, `FINALIZED`, and `ARCHIVED`, with timestamps and reopen metadata. The journal now sends the actual lifecycle fields and the pull adapter restores them.
2. Player sync omitted `archivedAt`. The payload now sends and restores the exact archived timestamp.
3. Match-stat sync omitted `playerNameSnapshot` and `freeFireUidSnapshot`. Those are now transmitted and applied so later profile edits do not rewrite historical record identity.
4. Scoring-rule sync omitted `updatedAt`. It is now included and preserved.
5. The server accepted hard DELETE even though the Android Room sync adapter only applies UPSERT and the app uses archive/restore. Contract v2 is explicitly UPSERT-only.
6. The API had no explicit data-contract negotiation. The server now exposes `GET /v1/contract`; push/pull requests and responses identify contract v2, and older clients are rejected instead of silently exchanging incompatible payloads.
7. Entity payloads were only checked for unknown top-level keys. They now use strict per-entity typed validation with exact bounds and lifecycle consistency.

## Contract entities

- `player`
- `record`
- `match_stat`
- `slot_history`
- `scoring_rule`

The complete field specification is `docs/server/contracts/DATA_CONTRACT_V2.md`; a machine-readable JSON Schema is `backend/contracts/data-contract-v3.schema.json`.

## Legacy compatibility

Existing server ledger rows were stored as JSON snapshots, not normalized entity tables. The Android reference pull adapter has explicit compatibility handling for old v1 events: lowercase record status is normalized, archived player timestamps are safely defaulted only when the old event omitted them, and missing historical match-stat snapshots fall back to the local player registry.

An old v1 record event cannot recover whether a record was actually finalized/archived because the old Android mapper hard-coded its status to active. During reconciliation, the current local Room row is authoritative when it contains the correct lifecycle state; the operator must choose the local version for that conflict.

## Verification performed

- `backend/tests/test_schemas.py` plus Android/server static parity tests: 24 tests passed.
- Existing Phase 1 hardening, contract schema, and parity subset: 32 tests passed.
- `tools/validation/run_repository_checks.sh`: 57 release checks, 7 Room snapshot/migration tests, 28 backup/security checks, 16 contract parity checks, and 36 Settings/UI regression checks passed.
- Python source compilation and JSON Schema parse passed.

The full backend API/security suite could not be executed in this environment because `aiosqlite` is not installed and package-index DNS is unavailable. The GitHub Actions workflow now installs the declared backend requirements and runs the complete backend suite in CI.

Android Gradle build, generated Room/KSP compile, Termux deployment, and live Android-to-server sync remain unverified. The app is still intentionally offline; connector code is reference-only and outside `app/src/main`.

## Files changed

- `backend/app/schemas.py`
- `backend/app/main.py`
- `backend/contracts/data-contract-v3.schema.json`
- `backend/tests/test_schemas.py`
- `backend/tests/test_android_contract_parity.py`
- `backend/tests/test_security_api.py`
- `future-server-connectivity/android-client-reference/sync/data/RoomChangeJournal.kt`
- `future-server-connectivity/android-client-reference/sync/data/RoomLocalSyncStore.kt`
- `future-server-connectivity/android-client-reference/sync/data/SyncRepository.kt`
- `future-server-connectivity/android-client-reference/sync/api/SyncApiClient.kt`
- `docs/server/contracts/DATA_CONTRACT_V2.md`

No Room migration was required; Android schema remains v9.


## Source location update (Server Phase 4)

The Android sync mapper, local sync store and API client initially lived in `future-server-connectivity/android-client-reference/`. In Server Phase 4 they were moved into the active Gradle source under `app/src/main/java/com/zulfiqaresports/app/sync/`. The old duplicate folder has been removed to avoid maintaining two copies.
