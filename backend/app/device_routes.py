from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from .security import AdminPrincipal, require_roles

router = APIRouter(prefix="/v1/devices", tags=["device-authorization"])


class DeviceAuthorizationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    deviceId: str = Field(min_length=8, max_length=120, pattern=r"^[A-Za-z0-9._:-]+$")
    displayName: str = Field(min_length=1, max_length=80)
    appVersion: str = Field(min_length=1, max_length=40)
    deviceToken: SecretStr = Field(min_length=43, max_length=43)


@router.post("/request")
async def request_authorization(
    body: DeviceAuthorizationRequest,
    request: Request,
    actor: AdminPrincipal = Depends(require_roles("owner", "administrator", "results_editor")),
):
    try:
        device = await request.app.state.security_store.request_device(
            actor, body.deviceId, body.displayName, body.appVersion, body.deviceToken.get_secret_value()
        )
        return device
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("")
async def list_registered_devices(
    request: Request,
    _: AdminPrincipal = Depends(require_roles("owner")),
):
    return {"devices": await request.app.state.security_store.list_devices()}


@router.get("/{device_id}/status")
async def device_status(
    device_id: str,
    request: Request,
    actor: AdminPrincipal = Depends(require_roles("owner", "administrator", "results_editor", "read_only")),
):
    device = await request.app.state.security_store.get_device(device_id)
    if not device or (actor.role != "owner" and device["requestedBy"] != actor.admin_id):
        raise HTTPException(status_code=404, detail="Device request was not found")
    return device


@router.post("/{device_id}/approve")
async def approve_device(
    device_id: str,
    request: Request,
    actor: AdminPrincipal = Depends(require_roles("owner")),
):
    try:
        return await request.app.state.security_store.approve_device(actor, device_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{device_id}/revoke")
async def revoke_device(
    device_id: str,
    request: Request,
    actor: AdminPrincipal = Depends(require_roles("owner")),
):
    try:
        return await request.app.state.security_store.revoke_device(actor, device_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
