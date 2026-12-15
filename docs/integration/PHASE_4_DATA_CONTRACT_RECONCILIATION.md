# ZULFIQAR E SPORTS — Integration Phase 4
## Android / Backend Data Contract Reconciliation

**Baseline:** Android `0.21.0-hybrid` · Room schema `9` · FastAPI data contract `v2`
**Status:** Source integration complete; device/build verification pending.

### Canonical contract kept unchanged

This phase does not bump the data-contract version. Contract v2 already defines the five synchronized entity types (`player`, `record`, `match_stat`, `slot_history`, `scoring_rule`), uppercase record lifecycle states, archived-player timestamps, immutable historical identity snapshots, scoring snapshots, epoch-millisecond timestamps, UPSERT-only writes, a maximum push batch of 200, and a fixed 48-slot record. The checked-in JSON Schema was compared to the Pydantic-generated schemas for every entity; their fields, required fields, and constraints match.

### Reconciliation changes

- `SyncApiClient` now uses the shared bounded UTF-8 JSON response reader instead of unbounded `readText()` calls. Successful API responses must declare JSON content type. Response bodies are capped at 1 MiB.
- Raw FastAPI error bodies are no longer copied into app exceptions because validation bodies can echo private player data. The app reports the HTTP status instead.
- Push input is checked client-side for the 200-change limit, matching device IDs, supported entity names, UPSERT-only operation, sequential versions, positive timestamps, and duplicate change IDs.
- Pull input validates non-negative cursors and the server limit. Pull pages reject duplicate change IDs, backwards/non-advancing cursors, oversized pages, and `hasMore` without cursor progress.
- Incoming and outgoing `match_stat` events enforce the stable composite entity key `<recordId>:<slotNumber>` and slot range 1–48.
- The contract-version handshake now accepts only integer JSON values, not coercible strings or floating-point values.
- The checked-in JSON Schema and backend Pydantic models are covered by a direct schema parity test. Additional lifecycle tests cover archived-player timestamps, paired reopen metadata, and empty-slot identity snapshots.

### Existing behavior preserved

- Room remains schema 9; migration chain 1→9 is unchanged.
- Local Room/SQLite remains the app source of truth.
- Existing player phone numbers remain private contract fields and may only be sent via the authenticated HTTPS server path; public result exports continue excluding them.
- No financial/investment/payout fields are introduced.
- Personal Server connection remains optional and manually initiated from Settings.
- Record push/pull and background synchronization remain explicitly disabled. This phase does not connect the app to Firebase, MongoDB, or PostgreSQL.

### Verification

- Repository validation script: pass.
- Release static checks: 75/75.
- Phase 3 offline/server boundary checks: 25/25.
- Phase 2 branding/UI checks: 35/35.
- Backup/security checks: 28/28.
- Server connection checks: 19/19.
- Data contract v2 static checks: 27/27.
- Settings regression checks: 38/38.
- Room migration checks: 7/7.
- Source archive hygiene: 9/9.
- Backend Pydantic schema/lifecycle tests: 24/24.
- Database reliability tests: 11/11.
- Kotlin `SyncContractPolicy` production sources compile with the local Kotlin compiler; policy assertions are run separately as a standalone smoke check.

### Remaining environment limits

The full backend pytest suite cannot be collected in this environment because `aiosqlite` is not installed and external package download failed due DNS/network unavailability. Android Gradle/SDK compilation and physical-device testing were not performed. The source archive therefore must not be treated as a verified APK or a live multi-device sync release.
