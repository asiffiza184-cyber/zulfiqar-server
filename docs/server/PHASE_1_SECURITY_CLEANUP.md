# Server Phase 1 — Security & Cleanup

## Scope

This phase hardens the existing FastAPI sync gateway without adding end-user features and without connecting the Android `0.20.0-offline` app yet. The Android app source and Room schema are unchanged.

## Security changes

- Removed the fixed Owner bootstrap path from server startup.
- Removed the legacy global `ZULFIQAR_ADMIN_TOKEN` Owner bypass. Protected API routes now require an individually issued bearer token backed by a server-side admin session.
- First Owner creation remains a one-time bootstrap using a randomly generated setup token. The Termux launcher runs a local hidden-password setup tool that reads the token from the private `.env`; the token is removed after successful setup. After an Owner exists, bootstrap is permanently closed by the database.
- Reserved the former fixed Owner username for migration only. New Owner bootstrap cannot recreate it.
- Added a local-console-only migration command for an old database that contains the historical fixed Owner account. It changes that account's username/password hash, revokes prior sessions, and writes an audit event; it does not delete sync-ledger data.
- Required a random JWT signing secret of at least 32 bytes.
- Enforced HTTPS by default. The Termux development launcher allows plain HTTP only when both URL host and client are same-device loopback and the setting is explicitly enabled.
- Restricted the Termux launcher to `127.0.0.1`/localhost/IPv6 loopback. LAN and public binding remain disabled in this phase.
- Rejected wildcard trusted-host entries.
- Sanitized provider error details before saving them or returning them to API clients.
- Loaded `.env` as simple key/value configuration rather than executing it as shell code; private files receive owner-only permissions where supported.
- Cleared old Firebase, MongoDB, and PostgreSQL provider credentials from the active Termux environment so the local-only Phase 1 server cannot silently resume cloud replication. Provider source connectors remain preserved for a later decision.
- Removed a duplicate legacy-owner recovery method and added regression checks for bootstrap reservation, token cleanup, and setup-token rotation.

## Existing server installation migration

The old Termux release may have created a fixed Owner account and stored static credentials in `.env`. Treat any previously shared/committed credentials as exposed and rotate them. The new launcher removes legacy environment keys and rotates the JWT signing secret. If the existing admin database still contains the old fixed Owner, the launcher refuses to start until the local migration is completed.

From the repository root:

```bash
cd backend
source .venv/bin/activate
python -m app.owner_recovery --reset-legacy-owner
cd ..
bash termux/start-server.sh
```

The recovery tool prompts locally for the former Owner username and a new username/password. Password input is not echoed. It asks for the literal confirmation `RESET OWNER`. It does not expose a remote reset route. All existing admin sessions are revoked, so administrators must sign in again when a management client is available.

If the first-run setup preparation needs to be repeated before Owner creation, regenerate the private setup token (it is not printed to the terminal):

```bash
cd backend
source .venv/bin/activate
python ../termux/prepare_server.py --env-file .env --data-dir data --rotate-setup-token
```

## Termux dependency baseline

The Termux launcher targets Python 3.14 and pins Pydantic 2.14.4, which requires `pydantic-core` 2.50.5. It uses the community-maintained Termux User Repository (TUR) PyPI index for the prebuilt Android wheel instead of downloading a wheel from an archived third-party GitHub release. TUR is not part of the official core Termux repository; installing it is an explicit dependency choice. The launcher runs `pip check` and verifies the resolved Pydantic/core versions before starting the server.

The Termux dependency installation and actual phone startup have **not** been executed in this preparation environment. Existing cloud-provider configuration is intentionally disabled in this phase; any credentials that were previously shared or committed should be rotated before being configured again in a later phase.

## Current network boundary

- Termux default: `127.0.0.1:8080`.
- Same-device plain HTTP is allowed only for local loopback development.
- Non-loopback binding is rejected by `backend/run.py` and `termux/start-server.sh`.
- Docker uses an internal container listener; the container deployment still requires a correctly configured HTTPS reverse proxy and exact `ALLOWED_HOSTS` before any remote use.
- No public/LAN exposure or app sync integration is enabled by this phase.

## Verification performed

- Python source compilation: pass.
- Termux shell syntax: pass.
- Phase 1 standard-library regression tests: pass.
- Existing schema unit tests: pass.
- ZIP content/sensitive-file scan: run during packaging.
- Existing full async security/API suite: not run because `aiosqlite` was unavailable in the preparation environment and package installation could not reach the package index.
- Real Termux install, live server startup, HTTPS deployment, and Android-to-server synchronization: not verified.

## Not included

No new app screens, no new server feature set, no remote hosting, no PostgreSQL migration, no Firebase/MongoDB setup, and no app-lock behavior are introduced in Phase 1.
