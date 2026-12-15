from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field

from .security import AdminPrincipal, ROLES, ensure_secure_transport, issue_token, require_roles

router = APIRouter(prefix="/v1/security", tags=["admin-security"])


class BootstrapRequest(BaseModel):
    username: str = Field(min_length=3, max_length=40)
    password: str = Field(min_length=12, max_length=256)


class LoginRequest(BaseModel):
    username: str = Field(min_length=3, max_length=40)
    password: str = Field(min_length=1, max_length=256)


class RefreshRequest(BaseModel):
    refreshToken: str = Field(min_length=32, max_length=256)


class CreateAdminRequest(BaseModel):
    username: str = Field(min_length=3, max_length=40)
    password: str = Field(min_length=12, max_length=256)
    role: Literal["administrator", "results_editor", "read_only"]


class UpdateAdminRequest(BaseModel):
    role: Literal["administrator", "results_editor", "read_only"] | None = None
    active: bool | None = None


class ResetPasswordRequest(BaseModel):
    password: str = Field(min_length=12, max_length=256)


class ChangeOwnPasswordRequest(BaseModel):
    currentPassword: str = Field(min_length=1, max_length=256)
    newPassword: str = Field(min_length=12, max_length=256)


@router.post("/bootstrap")
async def bootstrap_owner(body: BootstrapRequest, request: Request,
                          setup_token: str = Header(default="", alias="X-Setup-Token")):
    ensure_secure_transport(request)
    try:
        result = await request.app.state.security_store.bootstrap_owner(
            setup_token, request.app.state.settings.security_setup_token,
            body.username, body.password,
        )
        return {"created": True, **result}
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/login")
async def login(body: LoginRequest, request: Request):
    ensure_secure_transport(request)
    try:
        admin, session_id, expires_at, refresh_token = await request.app.state.security_store.login_with_refresh(body.username, body.password)
        token = issue_token(admin, session_id, expires_at, request.app.state.settings.security_jwt_secret)
        return {
            "accessToken": token,
            "refreshToken": refresh_token,
            "tokenType": "Bearer",
            "expiresAtEpochSeconds": expires_at,
            "admin": {"adminId": admin.admin_id, "username": admin.username, "role": admin.role},
        }
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc




@router.post("/refresh")
async def refresh_session(body: RefreshRequest, request: Request):
    """Rotate a Keystore-held refresh secret without showing an app launch password prompt."""
    ensure_secure_transport(request)
    try:
        admin, session_id, expires_at, refresh_token = await request.app.state.security_store.refresh_session(body.refreshToken)
        access_token = issue_token(admin, session_id, expires_at, request.app.state.settings.security_jwt_secret)
        return {
            "accessToken": access_token,
            "refreshToken": refresh_token,
            "tokenType": "Bearer",
            "expiresAtEpochSeconds": expires_at,
            "admin": {"adminId": admin.admin_id, "username": admin.username, "role": admin.role},
        }
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc


@router.get("/me")
async def me(admin: AdminPrincipal = Depends(require_roles(*ROLES))):
    return {"adminId": admin.admin_id, "username": admin.username, "role": admin.role}


@router.post("/logout")
async def logout(request: Request, admin: AdminPrincipal = Depends(require_roles(*ROLES))):
    await request.app.state.security_store.logout(admin)
    return {"loggedOut": True}


@router.post("/me/password")
async def change_own_password(body: ChangeOwnPasswordRequest, request: Request,
                              actor: AdminPrincipal = Depends(require_roles(*ROLES))):
    try:
        await request.app.state.security_store.change_own_password(actor, body.currentPassword, body.newPassword)
        return {"passwordChanged": True, "sessionsRevoked": True, "signInAgain": True}
    except PermissionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/admins")
async def list_admins(request: Request, _: AdminPrincipal = Depends(require_roles("owner"))):
    return {"admins": await request.app.state.security_store.list_admins()}


@router.post("/admins")
async def create_admin(body: CreateAdminRequest, request: Request,
                       actor: AdminPrincipal = Depends(require_roles("owner"))):
    try:
        created = await request.app.state.security_store.create_admin(actor, body.username, body.password, body.role)
        return created
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.patch("/admins/{admin_id}")
async def update_admin(admin_id: str, body: UpdateAdminRequest, request: Request,
                       actor: AdminPrincipal = Depends(require_roles("owner"))):
    if body.role is None and body.active is None:
        raise HTTPException(status_code=422, detail="Provide role or active")
    try:
        return await request.app.state.security_store.update_admin(actor, admin_id, body.role, body.active)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/admins/{admin_id}/reset-password")
async def reset_admin_password(admin_id: str, body: ResetPasswordRequest, request: Request,
                               actor: AdminPrincipal = Depends(require_roles("owner"))):
    try:
        await request.app.state.security_store.reset_password(actor, admin_id, body.password)
        return {"passwordReset": True, "sessionsRevoked": True}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/audit")
async def read_audit(request: Request, limit: int = 100,
                     _: AdminPrincipal = Depends(require_roles("owner", "administrator"))):
    return {"events": await request.app.state.security_store.audit_events(limit)}
