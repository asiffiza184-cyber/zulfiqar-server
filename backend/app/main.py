from contextlib import asynccontextmanager
import asyncio
import sqlite3
import time
from typing import Any
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .security import AdminPrincipal, SecurityStore, require_roles
from .security_routes import router as security_router
from .device_routes import router as device_router
from .ledger import SyncLedger
from .providers.base import ProviderError
from .providers.registry import ProviderRegistry
from .schemas import DATA_CONTRACT_VERSION, ENTITY_FIELDS, SyncPushRequest
from .settings import Settings

SERVER_API_VERSION = "1.3.0"
# Phase 3 hard release boundary: even an approved installation cannot exchange
# player/match records until a later release completes recovery validation.
RECORD_SYNC_RELEASE_ENABLED = False


def require_record_sync_release(request: Request) -> None:
    if not RECORD_SYNC_RELEASE_ENABLED:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "RECORD_SYNC_DISABLED",
                "message": "Record synchronization is disabled by this server release; local records remain authoritative.",
            },
        )


def _sqlite_health(path: str) -> dict[str, Any]:
    """Return a private, bounded SQLite health snapshot without exposing paths."""
    database = Path(path).expanduser().resolve()
    if not database.is_file():
        return {"healthy": False, "sizeBytes": 0}
    try:
        uri = database.as_uri() + "?mode=ro"
        with sqlite3.connect(uri, uri=True, timeout=2.0) as connection:
            result = connection.execute("PRAGMA quick_check(1)").fetchone()
            healthy = bool(result and result[0] == "ok")
        return {"healthy": healthy, "sizeBytes": database.stat().st_size if healthy else 0}
    except (OSError, sqlite3.Error):
        return {"healthy": False, "sizeBytes": 0}


def change_to_dict(change) -> dict[str, Any]:
    return change.model_dump(by_alias=True)


async def deliver_one(app: FastAPI, provider_name: str, change: dict[str, Any]) -> bool:
    provider = app.state.providers.get(provider_name)
    await app.state.ledger.set_delivery(change["changeId"], provider_name, "PENDING")
    try:
        await provider.write_change(change)
        await app.state.ledger.set_delivery(change["changeId"], provider_name, "SYNCED")
        return True
    except Exception as exc:
        # Exception text can contain provider URLs, usernames or credentials. Persist only the class.
        await app.state.ledger.set_delivery(
            change["changeId"], provider_name, "FAILED", f"Provider operation failed ({exc.__class__.__name__})"
        )
        return False


async def retry_provider(app: FastAPI, provider_name: str, limit: int = 200) -> tuple[int, int]:
    changes = await app.state.ledger.pending_deliveries(provider_name, limit)
    succeeded = 0
    failed = 0
    for change in changes:
        if await deliver_one(app, provider_name, change):
            succeeded += 1
        else:
            failed += 1
    return succeeded, failed



async def drain_provider(app: FastAPI, provider_name: str, batch: int = 200, max_batches: int = 100) -> tuple[int, int]:
    """Send every pending local change to one cloud provider. Local data is never deleted."""
    succeeded = 0
    failed = 0
    for _ in range(max_batches):
        ok, bad = await retry_provider(app, provider_name, batch)
        succeeded += ok
        failed += bad
        if ok + bad == 0:
            break
        if ok == 0:
            break
    return succeeded, failed


async def catchup_loop(app: FastAPI) -> None:
    """If Firebase/MongoDB/PostgreSQL is connected, keep copying local history until it is caught up."""
    while True:
        try:
            await asyncio.sleep(20)
            for name, provider in app.state.providers.providers.items():
                if not provider.configured:
                    continue
                if not await app.state.ledger.provider_enabled(name):
                    continue
                await app.state.ledger.enqueue_provider_history(name)
                await drain_provider(app, name, batch=100, max_batches=5)
        except asyncio.CancelledError:
            raise
        except Exception:
            continue


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.settings = Settings()
    settings = app.state.settings
    if len(settings.security_jwt_secret.encode("utf-8")) < 32:
        raise RuntimeError("Configure SECURITY_JWT_SECRET with at least 32 random bytes before starting the server")
    if not settings.allowed_hosts or any("*" in item for item in settings.allowed_hosts):
        raise RuntimeError("ALLOWED_HOSTS must contain exact hostnames; wildcard hosts are not allowed")

    sync_db_path = Path(settings.database_path).expanduser().resolve()
    security_db_path = Path(settings.security_database_path).expanduser().resolve()
    if sync_db_path == security_db_path:
        raise RuntimeError("SYNC_GATEWAY_DB and ADMIN_SECURITY_DB must point to separate SQLite files")

    app.state.started_monotonic = time.monotonic()
    app.state.started_epoch_seconds = int(time.time())
    app.state.ledger = SyncLedger(str(sync_db_path))
    app.state.providers = ProviderRegistry(settings)
    app.state.security_store = SecurityStore(str(security_db_path))
    await app.state.ledger.initialize()
    await app.state.security_store.initialize()

    if await app.state.security_store.legacy_default_owner_exists():
        raise RuntimeError(
            "The legacy fixed Owner account is still present. Run `python -m app.owner_recovery "
            "--reset-legacy-owner` from the backend directory, then restart the server."
        )
    if await app.state.security_store.admin_count() == 0 and len(settings.security_setup_token.encode("utf-8")) < 32:
        raise RuntimeError(
            "No Owner exists yet. Configure ZULFIQAR_SETUP_TOKEN with at least 32 random bytes before first setup."
        )

    catchup = asyncio.create_task(catchup_loop(app))
    yield
    catchup.cancel()
    await app.state.providers.close()


app = FastAPI(
    title="ZULFIQAR E SPORTS Sync Gateway",
    version=SERVER_API_VERSION,
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url=None,
)

# Host allow-list is read from the protected server environment, never wildcarded.
_import_settings = Settings()
if not _import_settings.allowed_hosts or any("*" in item for item in _import_settings.allowed_hosts):
    raise RuntimeError("ALLOWED_HOSTS must contain exact hostnames; wildcard hosts are not allowed")
app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(_import_settings.allowed_hosts))
app.include_router(security_router)
app.include_router(device_router)


@app.middleware("http")
async def response_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    if request.url.path.startswith("/v1/"):
        response.headers.setdefault("Cache-Control", "no-store")
    if request.url.scheme.lower() == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


@app.get("/health")
async def health(request: Request):
    started = getattr(request.app.state, "started_monotonic", time.monotonic())
    return {
        "status": "ok",
        "service": "zulfiqar-sync-gateway",
        "apiVersion": SERVER_API_VERSION,
        "dataContractVersion": DATA_CONTRACT_VERSION,
        "uptimeSeconds": max(0, int(time.monotonic() - started)),
    }


@app.get("/health/ready")
async def readiness(request: Request):
    settings = request.app.state.settings
    sync_health, security_health = await asyncio.gather(
        asyncio.to_thread(_sqlite_health, settings.database_path),
        asyncio.to_thread(_sqlite_health, settings.security_database_path),
    )
    ready = sync_health["healthy"] and security_health["healthy"]
    result = {
        "status": "ready" if ready else "not_ready",
        "service": "zulfiqar-sync-gateway",
        "apiVersion": SERVER_API_VERSION,
        "dataContractVersion": DATA_CONTRACT_VERSION,
        "databases": {
            "syncLedger": sync_health["healthy"],
            "adminSecurity": security_health["healthy"],
        },
    }
    if not ready:
        raise HTTPException(status_code=503, detail=result)
    return result


@app.get("/v1/server/status")
async def server_runtime_status(
    request: Request,
    _: AdminPrincipal = Depends(require_roles("owner", "administrator", "results_editor", "read_only")),
):
    """Authenticated operational summary; database paths and provider secrets stay private."""
    settings = request.app.state.settings
    sync_health, security_health = await asyncio.gather(
        asyncio.to_thread(_sqlite_health, settings.database_path),
        asyncio.to_thread(_sqlite_health, settings.security_database_path),
    )
    provider_rows = []
    pending_total = 0
    failed_total = 0
    configured_total = 0
    enabled_total = 0
    for name, provider in request.app.state.providers.providers.items():
        pending, failed, last_success = await request.app.state.ledger.provider_counts(name)
        enabled = await request.app.state.ledger.provider_enabled(name)
        configured_total += int(bool(provider.configured))
        enabled_total += int(bool(enabled))
        pending_total += int(pending)
        failed_total += int(failed)
        provider_rows.append({
            "name": name,
            "configured": bool(provider.configured),
            "enabled": bool(enabled),
            "pending": int(pending),
            "failed": int(failed),
            "lastSuccessEpochMillis": last_success,
        })

    started = getattr(request.app.state, "started_monotonic", time.monotonic())
    return {
        "status": "healthy" if sync_health["healthy"] and security_health["healthy"] else "degraded",
        "apiVersion": SERVER_API_VERSION,
        "dataContractVersion": DATA_CONTRACT_VERSION,
        "uptimeSeconds": max(0, int(time.monotonic() - started)),
        "latestCursor": await request.app.state.ledger.latest_cursor(),
        "databases": {
            "syncLedger": sync_health,
            "adminSecurity": security_health,
        },
        "providers": {
            "configured": configured_total,
            "enabled": enabled_total,
            "pending": pending_total,
            "failed": failed_total,
            "items": provider_rows,
        },
        "recordSyncEnabledByAppRelease": False,
        "recordSyncEnabledByServerRelease": RECORD_SYNC_RELEASE_ENABLED,
    }


@app.get("/v1/contract")
async def contract_info():
    """Public, non-sensitive compatibility handshake for clients before pairing/sync."""
    return {
        "apiVersion": SERVER_API_VERSION,
        "dataContractVersion": DATA_CONTRACT_VERSION,
        "supportedEntities": sorted(ENTITY_FIELDS),
        "entityFields": {name: sorted(fields) for name, fields in ENTITY_FIELDS.items()},
        "maxBatchSize": 200,
        "operation": "UPSERT_ONLY",
        "recordLifecycle": ["ACTIVE", "FINALIZED", "ARCHIVED"],
        "playerCapacityPerRecord": 48,
        "financialFieldsIncluded": False,
        "hostingProfile": "managed-tls-proxy-v1",
        "recordSynchronizationEnabledByAndroidRelease": False,
        "recordSynchronizationEnabledByServerRelease": RECORD_SYNC_RELEASE_ENABLED,
        "deviceAuthorization": "OWNER_APPROVED_PER_INSTALLATION",
        "syncRequiresDeviceToken": True,
    }


@app.get("/v1/providers")
async def provider_statuses(request: Request, _: str = Depends(require_roles("owner", "administrator", "results_editor", "read_only"))):
    result = []
    for name, provider in request.app.state.providers.providers.items():
        pending, failed, last_success = await request.app.state.ledger.provider_counts(name)
        enabled = await request.app.state.ledger.provider_enabled(name)
        reachable, health_message = await request.app.state.ledger.provider_health(name)
        result.append({
            "provider": name,
            "configured": provider.configured,
            "enabled": enabled,
            "reachable": reachable,
            "pending": pending,
            "failed": failed,
            "lastSuccessEpochMillis": last_success,
            "message": health_message if health_message else (None if provider.configured else "Set provider credentials on the FastAPI server."),
        })
    return {"providers": result}


@app.post("/v1/providers/{provider_name}/test")
async def test_provider(provider_name: str, request: Request, actor: AdminPrincipal = Depends(require_roles("owner", "administrator"))):
    try:
        provider = request.app.state.providers.get(provider_name)
    except KeyError:
        raise HTTPException(status_code=404, detail="Unknown provider")
    if not provider.configured:
        raise HTTPException(status_code=409, detail="Provider credentials are not configured on the server")
    try:
        await provider.test_connection()
        await request.app.state.ledger.set_provider_health(provider_name, True, "Connection successful")
        await request.app.state.security_store.append_audit(actor, "provider.connection_test", details={"provider": provider_name})
        return {"provider": provider_name, "reachable": True, "message": "Connection successful"}
    except ProviderError as exc:
        # Provider exception messages may embed a URI/credential; never return or persist them.
        message = f"Connection failed ({exc.__class__.__name__})"
        await request.app.state.ledger.set_provider_health(provider_name, False, message)
        raise HTTPException(status_code=502, detail=message) from exc
    except Exception as exc:
        message = f"Connection test failed: {exc.__class__.__name__}"
        await request.app.state.ledger.set_provider_health(provider_name, False, message)
        raise HTTPException(status_code=502, detail=message) from exc


@app.post("/v1/providers/{provider_name}/enable")
async def enable_provider(provider_name: str, request: Request, actor: AdminPrincipal = Depends(require_roles("owner", "administrator"))):
    try:
        provider = request.app.state.providers.get(provider_name)
    except KeyError:
        raise HTTPException(status_code=404, detail="Unknown provider")
    if not provider.configured:
        raise HTTPException(status_code=409, detail="Configure this provider on the server before connecting")
    try:
        await provider.test_connection()
        await request.app.state.ledger.set_provider_health(provider_name, True, "Connection successful")
    except Exception as exc:
        message = f"Provider test failed: {exc.__class__.__name__}"
        await request.app.state.ledger.set_provider_health(provider_name, False, message)
        raise HTTPException(status_code=502, detail=message) from exc
    await request.app.state.ledger.set_provider_enabled(provider_name, True)
    await request.app.state.ledger.enqueue_provider_history(provider_name)
    succeeded, failed = await drain_provider(request.app, provider_name)
    await request.app.state.security_store.append_audit(
        actor, "provider.enabled", details={"provider": provider_name, "retrySuccess": succeeded, "retryFailed": failed}
    )
    return {"provider": provider_name, "enabled": True, "replayed": succeeded, "failed": failed}


@app.post("/v1/providers/{provider_name}/disable")
async def disable_provider(provider_name: str, request: Request, actor: AdminPrincipal = Depends(require_roles("owner", "administrator"))):
    try:
        request.app.state.providers.get(provider_name)
    except KeyError:
        raise HTTPException(status_code=404, detail="Unknown provider")
    await request.app.state.ledger.set_provider_enabled(provider_name, False)
    await request.app.state.security_store.append_audit(actor, "provider.disabled", details={"provider": provider_name})
    # Disconnect only stops future replication. Existing data at the remote provider is not deleted.
    return {"provider": provider_name, "enabled": False, "remoteDataDeleted": False}


@app.post("/v1/sync/push")
async def push_changes(
    body: SyncPushRequest, request: Request,
    actor: AdminPrincipal = Depends(require_roles("owner", "administrator", "results_editor")),
    device_token: str = Header(default="", alias="X-ZFQ-Device-Token"),
):
    authorized = await request.app.state.security_store.validate_device_authorization(body.deviceId, device_token)
    if not authorized:
        raise HTTPException(status_code=403, detail="This installation is not owner-approved for record synchronization")
    require_record_sync_release(request)
    accepted: list[str] = []
    conflicts: list[dict[str, Any]] = []
    provider_failures = 0
    enabled = [name for name in request.app.state.providers.providers
               if await request.app.state.ledger.provider_enabled(name)]

    for model in body.changes:
        change = change_to_dict(model)
        state, server_version = await request.app.state.ledger.accept(change, enabled)
        if state in {"accepted", "duplicate"}:
            accepted.append(change["changeId"])
            # A duplicate may be a retry after an earlier process crash. It is safe to replay.
            delivery_results = await asyncio.gather(*(
                deliver_one(request.app, provider_name, change) for provider_name in enabled
            ))
            provider_failures += sum(1 for ok in delivery_results if not ok)
        else:
            conflicts.append({
                "changeId": change["changeId"],
                "entityType": change["entityType"],
                "entityId": change["entityId"],
                "serverVersion": server_version,
                "reason": ("This changeId was already used for different content." if state == "idempotency_mismatch" else "The server has a newer version. Keep this edit for manual conflict resolution."),
            })

    await request.app.state.security_store.append_audit(
        actor, "sync.changes_pushed", details={
            "acceptedCount": len(accepted), "conflictCount": len(conflicts), "providerFailures": provider_failures
        }
    )
    return {
        "contractVersion": DATA_CONTRACT_VERSION,
        "acceptedChangeIds": accepted,
        "conflicts": conflicts,
        "providerFailures": provider_failures,
        "gatewayDurable": True,
    }


@app.get("/v1/sync/pull")
async def pull_changes(
    request: Request,
    cursor: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=500),
    contractVersion: int = Query(..., ge=1),
    deviceId: str = Query(..., min_length=8, max_length=120),
    _: str = Depends(require_roles("owner", "administrator", "results_editor", "read_only")),
    device_token: str = Header(default="", alias="X-ZFQ-Device-Token"),
):
    if contractVersion != DATA_CONTRACT_VERSION:
        raise HTTPException(status_code=409, detail={
            "code": "DATA_CONTRACT_MISMATCH",
            "serverContractVersion": DATA_CONTRACT_VERSION,
            "clientContractVersion": contractVersion,
        })
    authorized = await request.app.state.security_store.validate_device_authorization(deviceId, device_token)
    if not authorized:
        raise HTTPException(status_code=403, detail="This installation is not owner-approved for record synchronization")
    require_record_sync_release(request)
    rows = await request.app.state.ledger.get_changes(cursor, limit)
    cursor_next = int(rows[-1]["cursor"]) if rows else cursor
    for row in rows:
        row.pop("cursor", None)
    return {
        "contractVersion": DATA_CONTRACT_VERSION,
        "changes": rows,
        "cursorNext": cursor_next,
        "hasMore": len(rows) == limit,
    }


@app.get("/v1/sync/entity/{entity_type}/{entity_id}")
async def current_entity_state(
    entity_type: str,
    entity_id: str,
    request: Request,
    deviceId: str = Query(..., min_length=8, max_length=120),
    _: str = Depends(require_roles("owner", "administrator")),
    device_token: str = Header(default="", alias="X-ZFQ-Device-Token"),
):
    """Fetch the latest server version for an explicit owner-approved device conflict decision."""
    authorized = await request.app.state.security_store.validate_device_authorization(deviceId, device_token)
    if not authorized:
        raise HTTPException(status_code=403, detail="This installation is not owner-approved for record synchronization")
    require_record_sync_release(request)
    if entity_type not in ENTITY_FIELDS:
        raise HTTPException(status_code=404, detail="Unknown synchronized entity")
    state = await request.app.state.ledger.get_entity_state(entity_type, entity_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Server entity was not found")
    return {"contractVersion": DATA_CONTRACT_VERSION, **state}


@app.get("/v1/sync/status")
async def sync_status(request: Request, _: str = Depends(require_roles("owner", "administrator", "results_editor", "read_only"))):
    return {
        "contractVersion": DATA_CONTRACT_VERSION,
        "latestCursor": await request.app.state.ledger.latest_cursor(),
        "providers": await provider_statuses(request, _),
    }


@app.post("/v1/sync/retry")
async def retry_all(request: Request, actor: AdminPrincipal = Depends(require_roles("owner", "administrator"))):
    totals = {}
    for name in request.app.state.providers.providers:
        if await request.app.state.ledger.provider_enabled(name):
            succeeded, failed = await retry_provider(request.app, name, 100)
            totals[name] = {"succeeded": succeeded, "failed": failed}
    await request.app.state.security_store.append_audit(actor, "sync.retry_requested", details={
        "retrySuccess": sum(x["succeeded"] for x in totals.values()),
        "retryFailed": sum(x["failed"] for x in totals.values()),
    })
    return {"providers": totals}
