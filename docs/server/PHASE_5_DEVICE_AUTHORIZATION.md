# Phase 5 — Owner-approved installation authorization

Server/API release: `1.2.0`  
Admin security SQLite schema: `3`

## Registration and approval

Each Android installation has a random installation identifier and a separate 32-byte URL-safe random token. The Android application stores the token through its Keystore-backed secret store. The request endpoint stores only the token's SHA-256 digest and records the registration as `PENDING`.

`POST /v1/devices/request` requires an authenticated administrator role. `GET /v1/devices`, `POST /v1/devices/{device_id}/approve`, and `POST /v1/devices/{device_id}/revoke` are Owner-only. A non-Owner can only inspect the device request that they submitted. Approval and revocation are append-audited. Repeated requests with the same token are idempotent. A revoked device must rotate its local token and send a new pending request.

## Authorization on record-sync routes

The push body, pull query and entity-snapshot query identify the installation. The caller must also provide `X-ZFQ-Device-Token`. The server validates the administrator session/role, then confirms that the matching installation has status `APPROVED` and the token digest matches using `hmac.compare_digest`. Pending, revoked, unknown and cross-device tokens are rejected.

## Phase release boundary

This release includes the authorization mechanisms but deliberately does not activate record exchange. `RECORD_SYNC_RELEASE_ENABLED` is a hard-coded `False` for this release. After authentication and device authorization, `/v1/sync/push`, `/v1/sync/pull` and `/v1/sync/entity/...` return HTTP `503` with `RECORD_SYNC_DISABLED`. Android also retains `RecordSyncGate.ENABLED = false`.

Do not manually switch this release gate on. A later phase must first complete initial import, apply/reconcile, deletion/replacement handling, recovery verification, multi-device conflict testing and real Android/hosted runtime checks.
