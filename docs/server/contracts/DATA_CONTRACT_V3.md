# ZULFIQAR E SPORTS — Shared App/Server Data Contract v3

**Status:** Major scoring update contract  
**Android source target:** v0.31.0-major-scoring  
**Server API:** `/v1`  
**Data contract version:** `3`

This contract describes the existing Android Room entities and existing FastAPI sync gateway. It does not add user-facing features.

## Compatibility handshake

`GET /v1/contract` returns `apiVersion`, `dataContractVersion`, `supportedEntities`, `operation`, `recordLifecycle`, `playerCapacityPerRecord`, and `financialFieldsIncluded`. A client must check that `dataContractVersion` equals `3` before sending or applying changes. A mismatch is a hard compatibility error.

## Change envelope

Every push contains `contractVersion: 3`, `deviceId`, and at most 200 changes. Each change contains a stable `changeId`, `deviceId`, `entityType`, `entityId`, `baseVersion`, `version` (`version = baseVersion + 1`), `operation`, full `payload`, and positive `createdAtEpochMillis`.

Only `UPSERT` is supported. The current app archives/restores entities and preserves history; it does not hard-delete synchronized entities. This avoids remote deletion semantics that the current Room adapter does not implement.

## Canonical entities

### `player`

| Field | Type | Meaning |
|---|---|---|
| `displayName` | string, 2–60 | Current registry name |
| `freeFireUid` | digit string, 5–20 | Free Fire UID |
| `mobileNumber` | phone string, 7–15 digits, optional leading `+` | Private phone number; transmit only over authenticated HTTPS |
| `archived` | boolean | Player archive state |
| `archivedAt` | positive integer or null | Required when archived |
| `createdAt`, `updatedAt` | positive integer | Epoch milliseconds |

### `record`

| Field | Type | Meaning |
|---|---|---|
| `recordName` | string, 2–48 | Record title |
| `displayId` | string, 3–64 | Human-readable ID |
| `status` | `ACTIVE`, `FINALIZED`, `ARCHIVED` | Canonical uppercase lifecycle state |
| `createdAt`, `updatedAt` | positive integer | Epoch milliseconds |
| `killsWeight`, `damageWeight`, `survivalWeight` | integers, 0–100 | Legacy compatibility snapshot; current records use fixed 100/0/0 compatibility values |
| `scoringVersion` | integer (`1` or `2`) | `1` preserves historical weighted records; `2` selects the current elimination-based scoring model |
| `finalizedAt` | positive integer or null | Required for FINALIZED |
| `archivedAt` | positive integer or null | Required for ARCHIVED |
| `statusBeforeArchive` | `ACTIVE`, `FINALIZED`, or null | State restored when unarchiving |
| `reopenedAt` | positive integer or null | Last explicit reopen time |
| `reopenReason` | string, 5–240, or null | Paired with reopenedAt |

When status is ARCHIVED, `statusBeforeArchive` must be ACTIVE or FINALIZED. When not archived, `archivedAt` and `statusBeforeArchive` must be null. Finalization metadata remains after reopening, matching Room lifecycle behavior.

### `match_stat`

Stable `entityId` is exactly `<recordId>:<slotNumber>`.

| Field | Type | Meaning |
|---|---|---|
| `playerId` | string or null | Assigned registry player |
| `recordId` | string | Parent record |
| `slotNumber` | integer, 1–48 | Fixed player slot |
| `scoringVersion` | integer (`1` or `2`) | Must match the parent record; version 1 carries historical fields, version 2 carries current elimination scoring |
| `kills` | integer 0–999 or null | Kills |
| `damage` | integer 0–999999 or null | Damage |
| `survivalSeconds` | integer 0–86400 or null | Historical field retained only for older record restoration |
| `eliminationNumber` | integer 1–48 or null | Current scoring input; values are unique across the 48 players |
| `booyah` | boolean or null | Informational flag |
| `assignedAt` | integer or null | Assignment time |
| `updatedAt` | positive integer | Slot update time |
| `statsUpdatedAt` | integer or null | Statistics update time |
| `playerNameSnapshot` | string 2–60 or null | Historical player name captured at assignment |
| `freeFireUidSnapshot` | digit string 5–20 or null | Historical UID captured at assignment |

For scoring version 2, `damage` and `survivalSeconds` must be null; Booyah is allowed only with elimination number 1. For scoring version 1, `eliminationNumber` must be null. Every match-stat event carries `scoringVersion`, and the Android pull adapter checks it against the parent record before applying the slot snapshot. An empty slot (`playerId=null`) cannot carry player identity snapshots. These snapshots prevent later registry renames from rewriting old results.

### `slot_history`

`recordId`, `slotNumber` (1–48), `previousPlayerId`, `newPlayerId`, and positive `changedAt`. Previous and new IDs must differ. Phone numbers and financial fields are excluded.

### `scoring_rule`

This entity is retained only for migration and historical backup compatibility. Current scoring does not read or expose editable weights. `updatedAt` is a positive epoch-millisecond timestamp.

## Privacy and scope

- `mobileNumber` is private player data. It is synchronized only because the current Room player entity contains it; API bodies must never be written to logs.
- Player contribution, investment, prize, payout, and organizer-remainder fields are excluded. They do not exist in the current app data model.
- No provider credentials are embedded in Android.
- App remains usable offline; sync is optional.

## Legacy v1 events

Old server ledger events may have been written by the previous reference mapper. It hard-coded lowercase `status="active"`, omitted record lifecycle fields and player identity snapshots, and omitted archivedAt/scoring updatedAt in some payloads.

The Android reference pull adapter normalizes lowercase legacy status, applies a safe fallback timestamp for archived players, and uses the local player registry if old match-stat snapshots are missing. New writes must always use contract v3. Because the old mapper hard-coded record status to active, an old event cannot reconstruct whether that record was really finalized or archived. When reconciling that entity, the current local Room record is authoritative if it contains the correct lifecycle state; the administrator should keep the local version.

## Acceptance checklist

- App and server identify contract version 3.
- All five entities validate against the exact contract.
- Record lifecycle and reasons survive round-trip.
- Player identity snapshots survive round-trip.
- Scoring version, elimination number, historical fields and timestamps survive round-trip.
- Each match-stat scoring version matches its parent record; current and historical fields cannot be mixed.
- Unknown/financial fields, invalid ranges/states, mismatched IDs, and DELETE are rejected.
- Legacy event handling is explicit and does not invent historical finalization state.


## Current scoring semantics (Android scoring version 2)

For 48-player matches, the remaining-player/elimination number is in the range 1–48 and unique per player. Elimination points equal `49 - eliminationNumber`; each kill adds one point; the single Booyah winner at elimination number 1 receives two bonus points. Totals are calculated by Android from source inputs; points are not accepted as user-supplied input. Exact total-score ties share the same rank. Historical scoring-version-1 records remain historical and are never silently recalculated because their elimination numbers are unavailable.
