# ZULFIQAR E SPORTS Personal Server — Termux

Phase 1 starts the API on same-device loopback only. It is not exposed to the LAN or public internet yet.

## Install

```bash
pkg update
pkg install python tur-repo
```

From the repository root:

```bash
bash termux/start-server.sh
```

The script creates a private `backend/.env`, generates a random JWT signing secret and a one-time Owner bootstrap token, clears inherited Firebase/MongoDB/PostgreSQL credentials for this local-only phase, sets file permissions, checks dependencies, and refuses to start if the legacy fixed Owner account remains. Provider connector code is preserved, but cloud replication stays disabled.

The Termux dependency set is pinned to Python 3.14 and Pydantic 2.14.4 / pydantic-core 2.50.5. The script installs the community-maintained Termux User Repository (TUR) and uses its PyPI index for the prebuilt Android wheel. TUR is separate from the official core Termux repository; see the upstream TUR instructions before installing it.

On a fresh database, the launcher opens a local terminal prompt to create the first Owner before starting the API. The password is hidden while typing, and the setup token is read locally from `.env`; it is removed from `.env` immediately after successful setup. This is only for the server Owner account, not an app-launch lock. After an Owner exists, bootstrap is permanently rejected by the database. If you need to regenerate a setup token before Owner creation, run:

```bash
cd backend
source .venv/bin/activate
python ../termux/prepare_server.py --env-file .env --data-dir data --rotate-setup-token
```

## Existing installation migration

The old startup script created a fixed Owner account. If the server reports that this legacy account is still present, run this local recovery command once:

```bash
cd backend
source .venv/bin/activate
python -m app.owner_recovery --reset-legacy-owner
```

This is a local-console-only operation. It asks for a new username and password without echoing the password, requires the literal confirmation `RESET OWNER`, updates the existing Owner account, and revokes every previous admin session. It does not reset or delete player/record data in the sync ledger.

Then start again:

```bash
cd ..
bash termux/start-server.sh
```

## Local connection

The default server address is `http://127.0.0.1:8080`. Plain HTTP is accepted only when both the request host and client are loopback and `ALLOW_INSECURE_LOOPBACK=true`. This is intended only for the app and server running on the same phone.

LAN/remote binding is intentionally disabled in this phase. Do not change `SERVER_HOST` to `0.0.0.0` or a LAN address until HTTPS, trusted proxy configuration and device pairing have been completed.

## Secrets and data

- `.env` permissions are set to owner read/write only where the filesystem supports it.
- `backend/data/` is owner-only and excluded from source archives.
- No fixed Owner username/password or global Owner bypass token is supported.
- Do not upload `.env`, `*.sqlite3`, `.venv/`, tokens, or provider credentials.
- If a secret was previously committed or shared, rotate it. Deleting it from the current folder does not erase old Git history.
