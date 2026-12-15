# Server Phase 4 — Android Connection and Administrator Session

## Scope

This phase activates the already existing server connection/authentication path inside the Android application. It does not activate player or match-data synchronization and does not add new user-facing product features beyond making the Personal Server settings page operational.

## Android changes

- Android app version is `0.21.0-hybrid` (version code 21); Room schema remains 9.
- `Settings → Personal Server` stores a validated base URL and allows an explicit **Save & Test Connection** action.
- The connection test calls `GET /health` and `GET /v1/contract`.
- The client requires data contract v2, 48-player capacity, and the complete current entity set before offering administrator sign-in.
- Remote server URLs must use HTTPS. Cleartext HTTP is restricted by both application URL validation and Android Network Security Configuration to same-device `127.0.0.1` / `localhost`.
- One-time administrator sign-in is only requested inside this Settings page. There is no app-launch password, PIN, or mandatory fingerprint.
- Access and rotating refresh tokens are stored through `AndroidKeystoreSecretStore` (AES-GCM with an Android Keystore key).
- The client silently refreshes the access token using the refresh token when a server session is checked and the access token is missing or near expiry. Network failures do not erase a still-stored session. Server 401/403 refresh rejection clears local token material.
- Disconnect always clears local token material; if the server cannot be reached, the UI warns that remote session revocation could not be confirmed.

## Server changes

- Admin-security database schema advances from version 1 to version 2 without dropping administrators or existing sessions.
- Added `refresh_token_hash` and `refresh_expires_at` to admin sessions, plus an index on the hash.
- Login endpoint now issues an 8-hour access token and a rotating 90-day refresh token.
- Server persists only the SHA-256 hash of the refresh token, not the raw token.
- `POST /v1/security/refresh` validates the session, active administrator and refresh expiry, rotates the refresh token, and rejects replay of a previous refresh token.
- Logout, password changes, admin deactivation and session revocation make refresh sessions unusable through the existing session state checks.
- Existing Python `SecurityStore.login()` retains its prior 3-value return contract for internal/backward-compatible callers; the API uses `login_with_refresh()`.

## Explicitly not active in Phase 4

- No automatic server test or sign-in happens at app startup.
- No WorkManager sync job is initialized or scheduled.
- No player, record, match-stat, scoring-rule, or audit data is pushed to the server.
- No registered-device approval/pairing system is implemented yet; the authenticated session is currently an administrator session stored on that Android installation.
- No LAN/public server binding is enabled by the Termux launcher.
- Firebase, MongoDB and PostgreSQL provider credentials remain disabled by default.

Room + SQLite remains the Android local source of truth. Actual push/pull and conflict-safe multi-device synchronization belong to Server Phase 5.

## Validation performed

- Repository static validation: 71 checks passed.
- Phase 4 connection contract checks: 19/19 passed.
- Existing Settings regression checks: 38/38 passed.
- Shared data contract v2 checks: 17/17 passed.
- Backup contract checks: 28/28 passed.
- Server database maintenance tests: 11 passed.
- Phase 4 Python source compilation: passed.
- Android URL-policy standalone compilation/checks: passed where a local Kotlin compiler is available.

## Not verified in this environment

- Full Android Gradle/KSP compilation and APK generation.
- Real Android 8.1 device connection to Termux.
- Live FastAPI authentication and refresh API tests requiring `aiosqlite`.
- End-to-end sign-in and token refresh against an installed server.
- LAN/VPS HTTPS deployment.

These require the actual Android/Termux environment and must be completed before calling the system production-ready.
