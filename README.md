# ZULFIQAR E SPORTS — Personal Server Source

This is the **companion Python FastAPI server source package** for ZULFIQAR E SPORTS. The Android app bundles this source archive internally and exports it from **Settings → Server Management → Download Server ZIP**. A separate server ZIP is not required with the app delivery.

## Project contents

- `backend/` — FastAPI application, SQLite sync journal, admin-security database, contract v3, provider adapter source, tests and `.env.example`.
- `termux/` — same-device Termux launcher and safe environment preparation helper.
- `docs/server/` — security, contract, database reliability and Android connection notes.
- `tools/server-validation/` — repeatable schema/security/SQLite validation command.

## Termux setup (same Android phone)

The launcher targets Python 3.14 and the Termux User Repository (TUR) wheel for `pydantic-core`. From this extracted server folder:

```bash
pkg update
pkg install python tur-repo
bash termux/start-server.sh
```

The launcher creates a private `backend/.env`, generates random secrets, installs the pinned Termux dependencies, verifies server state, and binds only to `127.0.0.1:8080`. On a new database it asks you to create the first Owner account in the local terminal; the password is not shown while typing.

In the Android app's **Settings → Personal Server**, the same-device address is `http://127.0.0.1:8080`.

This HTTP exception is restricted to same-device loopback. The server does not accept LAN/public binding in this release. Do not change the host to `0.0.0.0` or expose the port to the internet.

## Desktop development setup

Use Python 3.13 (the included CI workflow uses 3.13). In a terminal:

```bash
cd backend
python -m venv .venv
# Linux/macOS:
source .venv/bin/activate
# Windows PowerShell:
# .venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Copy `.env.example` to `.env`; set unique random `SECURITY_JWT_SECRET` and `ZULFIQAR_SETUP_TOKEN` values (at least 32 bytes each) before first startup. Keep `.env` private and never put real credentials in source packages or the Android app. Create the first Owner locally with `python -m app.owner_setup`, then run from `backend/` using `python run.py`.

The Termux launcher is the recommended ready-to-use path on Android; the manual desktop setup is for development and local verification.

## Existing legacy Owner recovery

If the server refuses startup because an older database contains a legacy fixed Owner account, run locally from `backend/`:

```bash
python -m app.owner_recovery --reset-legacy-owner
```

Follow the local prompt and confirmation. This rotates the Owner account and revokes old sessions; it does not delete sync-ledger data.

## Database and privacy

- Server data is created at runtime under `backend/data/`; it is not included in this source ZIP.
- The sync journal and admin-security data use separate SQLite databases.
- Database status and backup/verify/restore commands are documented in `backend/README.md`.
- Server backups contain administrator hashes/session material and player payloads; keep them private. Server database maintenance backups are integrity-checked but are not encrypted by this tool.
- Provider integrations are source code only; cloud replication is not configured by this delivery.
- Do not upload `.env`, SQLite files, backups, `.venv/`, tokens or service-account credentials.

## Android connection boundary

The companion app can manually check `/health` and `/v1/contract`, then sign in from Settings. **Record push/pull and WorkManager synchronization are intentionally disabled.** A successful server connection does not mean player or record data is being uploaded.

## Deployment readiness boundary

The bundled Termux launcher intentionally binds to same-device loopback only. Public hosting/domain deployment is not enabled by the Termux profile in this package. Although a Dockerfile is included for later deployment work, do not treat this release as a production multi-device service until the hosted deployment profile, trusted-proxy HTTPS handling, hostname configuration, persistent storage and remote authorization tests are completed.

## Validation

With server dependencies installed:

```bash
cd backend
python -m compileall -q app tests
python -m pytest -q tests
```

The included helper runs the pure schema/security/SQLite subset:

```bash
bash tools/server-validation/run-available-checks.sh
```

In this workspace, the helper runs 45 schema, Android contract parity, standard-library SQLite reliability and hardening checks. A temporary, unshipped standard-library SQLite compatibility adapter was also used to run 92 backend tests, including security and API routes. That adapter is synchronous and does not verify native `aiosqlite` scheduling or concurrency; `.github/workflows/server-ci.yml` installs the real requirements and runs the full suite.

## CI

`.github/workflows/server-ci.yml` installs the server requirements and runs the complete backend suite on Python 3.13.


## Phase 3 — installation authorization boundary

- Server package version: `1.3.0`; API version: `1.3.0`.
- Security database schema: `3`; existing admin/session rows are preserved during initialization/migration.
- `POST /v1/devices/request` registers a pending installation. Only Owner can list every installation, approve, or revoke.
- Tokens are validated by SHA-256 hash and compared with constant-time comparison; raw device tokens are not persisted or returned.
- Record sync endpoints require administrator authentication plus the matching Owner-approved device token.
- The server release gate is hard-coded OFF in this phase. Push, pull and conflict snapshot return `503 RECORD_SYNC_DISABLED`, even for approved devices.
- Do not set this release gate ON manually. End-to-end recovery, deletion/replacement semantics and multi-device conflict testing remain future work.

The Android app manages pairing from Settings → Server Management → Device authorization. A pending request must be approved by the Owner.

## Phase 4 — sync-ledger integrity

- Package version: `1.3.0`; API version: `1.3.0`; data contract: `3`.
- Sync-ledger schema is now `3`. The additive migration corrects the entity-head insert guard for SQLite UPSERTs; it does not rewrite journal data.
- Existing entity updates continue through the `entity_heads_validate_update` trigger, which enforces one-step version progression and a matching journal row.
- Refresh rotation now moves the access-session expiry forward monotonically, including immediate refreshes within the same second.
- See `docs/phase12/PHASE_4_LEDGER_INTEGRITY.md` for migration details.
- Record push/pull and background sync remain disabled by the release gate.

