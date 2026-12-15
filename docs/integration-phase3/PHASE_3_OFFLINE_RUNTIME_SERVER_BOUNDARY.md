# Integration Phase 3 — Offline Runtime & Personal Server Boundary

**Canonical Android baseline:** `0.21.0-hybrid` (version code 21)  
**Room schema:** 9  
**Data contract:** v2  
**Scope:** stabilization only; no new end-user features and no record synchronization activation.

## 1. Runtime source of truth

Room/SQLite in app-private storage remains the only operational database for players, records, player slots, match statistics, scoring settings, and local audit events. The player and record ViewModels explicitly inject `OfflineChangeJournal`; its methods are no-ops and do not enqueue network work. Local repository transactions remain independent of Personal Server availability.

`ZulfiqarApplication` does not initialize a server client, load an admin session, configure `SyncRuntime`, or schedule record synchronization. The app does not automatically check the configured server on launch.

## 2. Optional Personal Server connection

The Personal Server page is reachable only from Settings. A user action invokes the read-only health and compatibility check:

- `GET /health`
- `GET /v1/contract`

The client requires data contract version 2, a 48-player record capacity, and the required entity set. It does not send player, record, match-stat, or scoring data during the health check.

Administrator sign-in is separate from app access. It is available only after the manual health/contract check and stores access/refresh tokens through the Android Keystore-backed secret store. The app does not impose an app-launch PIN, password, or fingerprint prompt.

## 3. Endpoint and transport policy

- Remote Personal Server endpoints must use HTTPS.
- Cleartext HTTP is accepted only for same-device `127.0.0.1` or `localhost` Termux access.
- Endpoint URLs reject embedded credentials, query strings, fragments, API subpaths, missing hosts, and invalid ports.
- Android network security denies cleartext by default and has only the two loopback exceptions.
- Redirect following is disabled for the health and administrator API clients.
- Health/contract JSON responses are limited to 64 KiB. Administrator API success responses are limited to 2 MiB and error responses to 64 KiB. Non-JSON success responses are rejected.

### Session isolation when the server address changes

The current legacy session key names are device-global rather than endpoint-scoped. Therefore, when the administrator saves a different normalized server URL, all locally stored access-token, refresh-token, and expiry values are cleared **before** the app saves/tests the new endpoint. This prevents a credential created for Server A from being sent to Server B.

This local clearing does not guarantee revocation of the old session on Server A. The old server-side session remains subject to its expiry or must be revoked using that server's administrator controls.

## 4. Record synchronization remains disabled

Record push/pull is deliberately unavailable in this release at three layers:

1. `RecordSyncGate.ENABLED` is `false`.
2. `SyncWorkScheduler` refuses to enqueue periodic or one-time record sync while the gate is closed.
3. `SyncWorker` fails closed if a previously queued work request is invoked, and `SyncRepository.syncNow()` checks the same gate before any API or outbox operation.

No app runtime call site schedules record synchronization. WorkManager remains a dependency because it is used by the separately enabled-by-user encrypted local automatic-backup feature; that does not mean record synchronization is running.

Device authorization/pairing, conflict reconciliation, safe initial import, and end-to-end push/pull recovery tests remain prerequisites before changing the record-sync gate.

## 5. Compatibility preserved

- Android version remains `0.21.0-hybrid` / version code 21.
- Room remains schema version 9.
- The existing migration chain remains continuous from schema 1 through schema 9.
- No destructive migration fallback is introduced.
- The FastAPI server and Termux launcher are retained as source; this phase does not deploy or expose a server.
- Existing branding, Settings pages, local scoring, record lifecycle, CSV workflow, result reports, and encrypted backup sources are not replaced.

## 6. Validation

The dependency-free source validator is `tools/validation/test_integration_phase3_server_boundary.py`. It checks startup isolation, explicit Settings-only health checks, endpoint-change credential clearing order, endpoint/transport restrictions, bounded JSON responses, local no-op journaling, the three-layer record-sync gate, and Room schema compatibility.

The Kotlin/JUnit source tests added in this phase cover endpoint-policy edge cases, bounded response reading, JSON content types, and the disabled record-sync gate. They require the Android Gradle test task to execute.

The Python release/regression checks were executed in the preparation environment. An Android SDK is not configured here, so no Android Gradle build, APK, emulator run, or physical-device test is claimed.
