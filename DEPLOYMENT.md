# ZULFIQAR E SPORTS — Hosted Server Deployment (Phase 2)

This package includes a provider-neutral hosted deployment profile. Use a hosting
provider that supports Docker (or a Python runtime), persistent writable storage,
HTTPS, and configuration of the trusted reverse-proxy network. A domain/URL alone
is not sufficient: the app rejects insecure remote HTTP.

## 1. What the hosted profile does

- Binds the API to `0.0.0.0` inside the hosted container.
- Requires HTTPS for every admin authentication and protected API request.
- Trusts `X-Forwarded-Proto` only from configured proxy IPs/CIDR networks, or can
  terminate TLS directly when both certificate file paths are configured.
- Requires an exact `ALLOWED_HOSTS` list; wildcard host entries are rejected.
- Stores both server SQLite databases under one configured persistent-volume path.
- Runs as a non-root container user and exposes `/health/ready` for health checks.
- Provides authenticated read-only monitoring at `/v1/server/status`.
- Leaves Android record synchronization disabled in this app release. A connected
  server is not a signal that player/match records are currently uploading.

## 2. Required hosting configuration

Copy `backend/.env.hosted.example` into protected environment settings at the host.
Do not place real secrets in Git, the source ZIP, screenshots, issue reports, or
shared chat messages.

Required values:

| Variable | What to set |
|---|---|
| `ALLOWED_HOSTS` | Exact host from the hosting provider, e.g. `zfqsrv.example-host.com`; no `*` or scheme |
| `TRUSTED_PROXY_IPS` | Exact proxy IPs/CIDR supplied by the host, unless using direct TLS files |
| `SECURITY_JWT_SECRET` | Unique cryptographically random value, at least 32 bytes |
| `ZULFIQAR_SETUP_TOKEN` | Different one-time random value, at least 32 bytes; needed only until first Owner creation |
| `REQUIRE_HTTPS` | Must be `true` |
| `ALLOW_INSECURE_LOOPBACK` | Must be `false` |
| `ZFQ_DATA_DIR` | Persistent writable volume mount, default `/var/lib/zulfiqar` |
| `SYNC_GATEWAY_DB` | Must stay under `ZFQ_DATA_DIR` |
| `ADMIN_SECURITY_DB` | Must stay under `ZFQ_DATA_DIR` and be a different file |
| `PORT` | Port assigned by the hosting provider; the image defaults to `8000` |

Generate two distinct secrets on a trusted machine, for example with Python:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Run it twice. Never reuse the same value for both variables.

### Reverse-proxy TLS

Most managed hosting platforms terminate HTTPS at their edge and forward requests
to the container over a private network. Set `TRUSTED_PROXY_IPS` to the proxy's
published IP addresses or CIDR ranges. The hosted launcher enables Uvicorn proxy
headers only for those configured peers. Do not use `*`, do not guess a proxy
range, and do not trust a client-supplied `X-Forwarded-Proto` header.

If the provider does not publish a stable trusted-proxy range, use its documented
private service-network feature or configure end-to-end TLS directly with both
`TLS_CERTFILE` and `TLS_KEYFILE` pointing to mounted certificate files. Leave both
empty when using managed proxy TLS. Never bundle a private TLS key in the app ZIP.

## 3. Docker deployment

Build from the `backend/` directory:

```bash
docker build -t zulfiqar-e-sports-server -f Dockerfile .
```

Attach a persistent volume at `/var/lib/zulfiqar`. The volume must survive container
restarts, redeployments, and image upgrades. Example Compose template:

```bash
cp .env.hosted.example .env.hosted
# Edit .env.hosted in a private editor and set all required values.
docker compose -f compose.hosted.example.yaml up -d --build
```

The example Compose file includes a named persistent volume and non-root/read-only
container hardening. The `ports` mapping is for a local reverse-proxy/test setup;
managed hosts normally configure their own service port and persistent disk.

For a provider's Docker service, set the Docker build context to `backend/`, use
`Dockerfile`, set the service port to the assigned `PORT`, and mount persistent
storage at `/var/lib/zulfiqar`. If the provider uses a start command instead of the
Dockerfile, use `python run_hosted.py` from `backend/` with the same environment.

## 4. First Owner setup

After the service is healthy, run the included helper from a trusted computer:

```bash
python backend/tools/bootstrap_owner.py
```

The helper asks for the HTTPS server origin, username, one-time setup token, and
new Owner password. Password/token input is hidden, redirects are rejected, and
only HTTPS is accepted. It calls the one-time `/v1/security/bootstrap` endpoint.

Immediately after successful bootstrap, remove `ZULFIQAR_SETUP_TOKEN` from the
hosting provider's environment and restart/redeploy the service. The server permits
startup without this token once an active Owner already exists. Keep the Owner
credentials privately; they are entered into the ZFQ Android app's Server page.

## 5. Connect from the ZFQ Android app

1. Open **Settings → Server Management**.
2. Enter the provider's HTTPS origin, such as `https://your-server.example`.
3. Tap **Save & Test Connection**. The app checks `/health` and `/v1/contract`.
4. Sign in with the Owner/admin credentials created above.
5. Use **Refresh Server Monitoring** to inspect operational status.

The app stores only the validated URL in preferences. Admin access/refresh tokens
remain encrypted through Android Keystore. Changing server origin clears tokens
before sending another request, preventing Server A credentials from being sent to
Server B.

## 6. Monitoring and health checks

- `GET /health`: liveness and API/data-contract identity; no private information.
- `GET /health/ready`: verifies both SQLite databases with bounded read-only checks;
  returns HTTP 503 when either database is unhealthy.
- `GET /v1/server/status`: authenticated operational summary including uptime,
  database health/size, latest journal cursor, and provider configured/enabled,
  pending and failed delivery counts. It never returns database paths or credentials.

Use `/health/ready` as the hosting provider's health-check path. Use `/health` only
for basic process liveness.

## 7. Current release boundary

- This Phase 2 completes secure hosted deployment preparation, URL handshake,
  authentication compatibility and operational monitoring.
- App-level record push/pull is **still disabled**. Do not treat `/v1/sync/*` support
  or successful sign-in as a completed multi-device synchronization release.
- Before enabling sync, Phase 3 must complete device authorization, record
  reconciliation, deletion/replacement semantics, concurrent-edit conflict review,
  restore-from-backup scenarios, and end-to-end tests with two independent devices.
- Keep a separate backup of the persistent hosting volume. Never expose SQLite files
  or provider credentials through a public static-file route.

## 8. Updating the server

The Android app carries the matching server source ZIP. Use **Download Server ZIP**
from **Settings → Server Management** to export it. Compare the bundled package
version with the deployed server's `/health` API version and contract version before
upgrading. Back up the persistent volume before replacing a deployment. Preserve
both database files; do not delete them when rebuilding the container.
