# ZULFIQAR E SPORTS FastAPI Server

The sync gateway is aligned to Android app `0.31.0-major-scoring` data contract v3. Contract v3 carries scoring-version and elimination-number fields while retaining historical payload columns for recovery. Android can manually check server health and sign in from Settings using encrypted, rotating sessions. Record push/pull is intentionally disabled; multi-device sync is not verified.

## Phase 1 security baseline

- No fixed Owner username/password is created at startup.
- No global `ZULFIQAR_ADMIN_TOKEN` Owner bypass exists.
- First Owner creation uses a random one-time setup token. The Termux launcher offers a local hidden-password prompt through `python -m app.owner_setup`; the server also retains its one-time bootstrap endpoint for future trusted clients.
- Access uses individual admin accounts, hashed passwords, expiring sessions and role checks.
- The known legacy fixed Owner account must be rotated through the local console recovery tool before startup.
- HTTPS is required by default. Plain HTTP can be allowed only for same-device loopback when explicitly enabled.
- `run.py` binds to `127.0.0.1` by default and refuses LAN/public bind in this phase.
- `ALLOWED_HOSTS` must be an exact allowlist; wildcard hosts are rejected.
- Provider exception strings are not returned or persisted because they can contain database URLs or credentials.
- `.env`, database files, virtual environments and caches are excluded from source packages.

## Install dependencies

```bash
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows: .venv\\Scripts\\activate
python -m pip install -r requirements.txt
```

For manual setup, copy `.env.example` to `.env`, configure a random `SECURITY_JWT_SECRET` and (until Owner bootstrap) a random `ZULFIQAR_SETUP_TOKEN`, and keep both outside source control. Use persistent storage for the two SQLite databases.

Run local server:

```bash
python run.py
```

The local `run.py` launcher binds to loopback only. Hosted remote binding is handled separately by `run_hosted.py` after its HTTPS, host allow-list, trusted proxy/direct-TLS and persistent-volume checks. For same-device Termux, use `../termux/start-server.sh` from the repository root. The Termux launcher targets Python 3.14 and resolves the Android `pydantic-core` wheel through the community-maintained Termux User Repository (TUR) PyPI index. TUR is not part of the official core Termux repository; its setup guidance is documented at the upstream TUR project.

## First Owner setup (Termux)

The Termux launcher checks the administrator database. If it is empty, it runs `python -m app.owner_setup` before starting the API. The username and password are entered locally; password input is hidden. This password protects server administration only and does not lock the Android app or prompt on every app launch. The setup token is removed from `.env` after successful Owner creation.

## Legacy Owner recovery

If an existing database contains the old fixed Owner, the server refuses startup. From this directory run:

```bash
python -m app.owner_recovery --reset-legacy-owner
```

The tool requires local terminal access, asks for a new username/password, and revokes old sessions. Player/record sync-ledger data is not deleted.

## Current verification boundary

Source syntax and offline contract tests can be run from `tests/`. Real deployment, Termux package installation, provider connections, Android integration and multi-device synchronization require a configured environment and must be verified separately.

## Termux dependency note

The Termux launcher targets Python 3.14. It installs the community-maintained Termux User Repository (TUR) and points pip at TUR's PyPI index for the Android-specific `pydantic-core` wheel. Pydantic is pinned to 2.14.4 (core 2.50.5). TUR is a community repository separate from official core Termux packages; actual on-device installation still needs to be verified on the target Termux installation.

See `../docs/server/PHASE_1_SECURITY_CLEANUP.md` for the security migration steps and the limits of this phase.



## Android shared data contract

The gateway uses shared data contract **v3** with Android app v0.31.0-major-scoring. Contract v3 adds `scoringVersion` to records and `eliminationNumber` to match-stat snapshots while preserving historical nullable legacy columns so old records remain restorable. Before sync, clients must call `GET /v1/contract` and require `dataContractVersion == 3`. Push requests must include `contractVersion: 3`; pull requests must include `contractVersion=3`. Full field definitions and lifecycle rules are documented in `../docs/server/contracts/DATA_CONTRACT_V3.md`.

Android connection Phase 4 verifies this contract before exposing the admin sign-in form. The current contract is UPSERT-only. Player/record archive and restore states are synchronized; hard deletion is not supported. Record lifecycle timestamps, per-record scoring weights, player identity snapshots, and scoring-rule timestamps are part of the canonical payload. Financial/contribution fields are not included.


## Server database reliability (Phase 3)

- The sync journal uses SQLite WAL, full synchronous writes, foreign keys, a 30-second busy timeout, and WAL auto-checkpointing on every connection. Its `PRAGMA user_version` is 3 (Phase 4 migration repairs the existing-entity UPSERT trigger).
- Journal writes enforce a one-step version chain (`version = baseVersion + 1`), append-only change history, and matching entity heads. Provider delivery rows reference real journal entries. Startup fails closed if existing journal history is inconsistent.
- The admin-security database used the same durability settings; its current Phase 3 installation-authorization schema is `PRAGMA user_version=3`. The sync ledger and admin-security DB must be different files.

Run from this `backend/` directory after configuring `.env`:

```bash
python -m app.database_maintenance status
python -m app.database_maintenance checkpoint --mode PASSIVE
python -m app.database_maintenance backup --output-dir ./backups
python -m app.database_maintenance verify ./backups/<backup-folder>
# Stop the FastAPI/Termux process before restore.
python -m app.database_maintenance restore ./backups/<backup-folder> --confirm-server-stopped
```

The online backup command snapshots both databases using SQLite's backup API and produces a SHA-256 manifest. The two databases are snapshotted sequentially, not as one cross-database atomic transaction. Restore verifies the pair first, requires the server-stopped confirmation, and creates a safety backup before replacing either file. See `../docs/server/PHASE_3_DATABASE_RELIABILITY.md` for the original reliability design and `../docs/phase12/PHASE_4_LEDGER_INTEGRITY.md` for the current schema-3 trigger migration. Backups contain admin password hashes, session data, sync payloads and player information; keep them private. The maintenance tool verifies integrity but does not encrypt server backup files.


### Container persistence

The Docker image declares `/var/lib/zulfiqar` as a persistent data volume. When running a container, mount a named volume or a private host directory at that path; removing a container without a persistent volume can remove its database files. Keep the mount restricted to the server operator.


## Android connection status (Phase 4)

The Android app may call the public `/health` and `/v1/contract` endpoints after the user opens Settings → Personal Server and selects **Save & Test Connection**. Remote HTTPS is required; same-device loopback HTTP is permitted for Termux. The administrator signs in once from that Settings page. The server issues an 8-hour access token and a rotating 90-day refresh token; only the token hashes are stored server-side, and the Android client encrypts token values with Android Keystore. The app does not prompt for a password at launch. This connection remains limited to health/contract/authentication and installation approval: record data push/pull and background sync remain disabled by both Phase 3 release gates.


## Hosted runtime (Phase 2)

For hosted deployment use `python run_hosted.py` (or the included Dockerfile), not `python run.py`. The hosted launcher validates HTTPS, exact host names, trusted reverse-proxy IPs/CIDRs or mounted direct-TLS files, distinct database files, and a writable persistent data volume before binding to `0.0.0.0`. See `../DEPLOYMENT.md` and `.env.hosted.example`. The local/Termux `run.py` launcher remains loopback-only.

Use `/health/ready` as the provider health-check route and authenticated `/v1/server/status` for database/provider monitoring. Android record synchronization remains disabled pending end-to-end authorization and recovery tests.


## Phase 3 installation authorization

The security database is schema `3`. Existing administrator and session rows are retained, while a new `registered_devices` table stores each installation's metadata, Owner approval state and SHA-256 hash of its 32-byte random authorization token. The raw token is never written to SQLite or included in API responses.

`POST /v1/devices/request` creates a `PENDING` request. `GET /v1/devices` and the approve/revoke actions are Owner-only. A non-Owner may only inspect the device request created by that same administrator. Revocation rejects subsequent sync requests immediately.

Push, pull and conflict-snapshot routes require a valid admin session and a matching `X-ZFQ-Device-Token` for the supplied installation ID. However, the Phase 3 server release gate is deliberately hard-disabled: those routes return `503 RECORD_SYNC_DISABLED`, including for approved installations. This is an intentional release boundary, not a server deployment failure.
