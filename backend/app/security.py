"""Role-based administrator security, signed sessions, and append-only audit log."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
import uuid
from pathlib import Path
from dataclasses import dataclass
from typing import Any

import aiosqlite
from contextlib import asynccontextmanager
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

ROLES = {"owner", "administrator", "results_editor", "read_only"}
ISSUER = "zulfiqar-e-sports"
PASSWORD_SCRYPT_N = 1 << 15
PASSWORD_SCRYPT_R = 8
PASSWORD_SCRYPT_P = 1
PASSWORD_SALT_BYTES = 16
PASSWORD_HASH_BYTES = 32
ACCESS_TOKEN_SECONDS = 8 * 60 * 60
REFRESH_TOKEN_SECONDS = 90 * 24 * 60 * 60
bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AdminPrincipal:
    admin_id: str
    username: str
    role: str
    session_id: str | None = None


class SecurityStore:
    def __init__(self, database_path: str):
        self.database_path = str(Path(database_path).expanduser().resolve())

    @asynccontextmanager
    async def _connect(self):
        async with aiosqlite.connect(self.database_path, timeout=30) as db:
            db.row_factory = aiosqlite.Row
            await db.execute("PRAGMA foreign_keys=ON")
            await db.execute("PRAGMA busy_timeout=30000")
            await db.execute("PRAGMA synchronous=FULL")
            await db.execute("PRAGMA wal_autocheckpoint=1000")
            yield db

    async def initialize(self):
        parent = os.path.dirname(os.path.abspath(self.database_path))
        os.makedirs(parent, exist_ok=True)
        async with self._connect() as db:
            current_schema = int((await (await db.execute("PRAGMA user_version")).fetchone())[0])
            if current_schema > 3:
                raise RuntimeError(f"Admin security database schema {current_schema} is newer than this server supports (3)")
            await db.execute("PRAGMA journal_mode=WAL")
            await db.executescript("""
                CREATE TABLE IF NOT EXISTS admins (
                    admin_id TEXT PRIMARY KEY,
                    username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                    password_salt BLOB NOT NULL,
                    password_hash BLOB NOT NULL,
                    role TEXT NOT NULL CHECK(role IN ('owner','administrator','results_editor','read_only')),
                    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS one_owner_only ON admins(role) WHERE role='owner';
                CREATE TABLE IF NOT EXISTS admin_sessions (
                    session_id TEXT PRIMARY KEY,
                    admin_id TEXT NOT NULL REFERENCES admins(admin_id),
                    expires_at INTEGER NOT NULL,
                    revoked_at INTEGER,
                    created_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS sessions_admin_idx ON admin_sessions(admin_id);
                CREATE TABLE IF NOT EXISTS login_limits (
                    username_key TEXT PRIMARY KEY,
                    failures INTEGER NOT NULL DEFAULT 0,
                    locked_until INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS audit_events (
                    event_id TEXT PRIMARY KEY,
                    actor_id TEXT NOT NULL,
                    actor_username TEXT NOT NULL,
                    actor_role TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    target_id TEXT,
                    details_json TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS audit_created_idx ON audit_events(created_at DESC);
                CREATE TABLE IF NOT EXISTS registered_devices (
                    device_id TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL CHECK(length(display_name) BETWEEN 1 AND 80),
                    app_version TEXT NOT NULL CHECK(length(app_version) BETWEEN 1 AND 40),
                    token_hash BLOB NOT NULL UNIQUE CHECK(length(token_hash)=32),
                    status TEXT NOT NULL CHECK(status IN ('PENDING','APPROVED','REVOKED')),
                    requested_by TEXT NOT NULL REFERENCES admins(admin_id),
                    requested_at INTEGER NOT NULL CHECK(requested_at > 0),
                    approved_by TEXT REFERENCES admins(admin_id),
                    approved_at INTEGER,
                    revoked_by TEXT REFERENCES admins(admin_id),
                    revoked_at INTEGER,
                    last_seen_at INTEGER,
                    CHECK(status <> 'APPROVED' OR (approved_by IS NOT NULL AND approved_at IS NOT NULL)),
                    CHECK(status <> 'REVOKED' OR (revoked_by IS NOT NULL AND revoked_at IS NOT NULL))
                );
                CREATE INDEX IF NOT EXISTS registered_devices_status_idx ON registered_devices(status, requested_at DESC);
                CREATE TRIGGER IF NOT EXISTS audit_no_update
                    BEFORE UPDATE ON audit_events BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;
                CREATE TRIGGER IF NOT EXISTS audit_no_delete
                    BEFORE DELETE ON audit_events BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;
            """)
            # Add refresh-token fields without invalidating existing admin sessions.
            session_columns = {row[1] for row in await (await db.execute("PRAGMA table_info(admin_sessions)")).fetchall()}
            if "refresh_token_hash" not in session_columns:
                await db.execute("ALTER TABLE admin_sessions ADD COLUMN refresh_token_hash BLOB")
            if "refresh_expires_at" not in session_columns:
                await db.execute("ALTER TABLE admin_sessions ADD COLUMN refresh_expires_at INTEGER")
            await db.execute("CREATE INDEX IF NOT EXISTS sessions_refresh_hash_idx ON admin_sessions(refresh_token_hash)")
            await db.execute("PRAGMA user_version=3")
            await db.commit()
            quick_check = str((await (await db.execute("PRAGMA quick_check")).fetchone())[0])
            if quick_check != "ok":
                raise RuntimeError(f"Admin security SQLite quick_check failed: {quick_check}")
            fk_errors = await (await db.execute("PRAGMA foreign_key_check")).fetchall()
            if fk_errors:
                raise RuntimeError("Admin security database contains foreign-key violations")
        try:
            os.chmod(self.database_path, 0o600)
        except OSError:
            pass

    @staticmethod
    def normalize_username(username: str) -> str:
        value = username.strip().lower()
        if not 3 <= len(value) <= 40 or not all(c.isalnum() or c in "._-" for c in value):
            raise ValueError("Username must be 3–40 characters using letters, numbers, dot, underscore or hyphen")
        return value

    @staticmethod
    def hash_password(password: str) -> tuple[bytes, bytes]:
        if not 12 <= len(password) <= 256:
            raise ValueError("Password must contain 12–256 characters")
        salt = secrets.token_bytes(PASSWORD_SALT_BYTES)
        derived = hashlib.scrypt(
            password.encode("utf-8"), salt=salt,
            n=PASSWORD_SCRYPT_N, r=PASSWORD_SCRYPT_R, p=PASSWORD_SCRYPT_P,
            maxmem=128 * 1024 * 1024, dklen=PASSWORD_HASH_BYTES,
        )
        return salt, derived

    @staticmethod
    def verify_password(password: str, salt: bytes, expected: bytes) -> bool:
        try:
            derived = hashlib.scrypt(
                password.encode("utf-8"), salt=salt,
                n=PASSWORD_SCRYPT_N, r=PASSWORD_SCRYPT_R, p=PASSWORD_SCRYPT_P,
                maxmem=128 * 1024 * 1024, dklen=len(expected),
            )
            return hmac.compare_digest(derived, expected)
        except (ValueError, MemoryError):
            return False

    async def admin_count(self) -> int:
        async with self._connect() as db:
            row = await (await db.execute("SELECT COUNT(*) AS n FROM admins")).fetchone()
            return int(row["n"])

    async def legacy_default_owner_exists(self) -> bool:
        """Detect the fixed Owner username used by the old Termux bootstrap script."""
        async with self._connect() as db:
            row = await (await db.execute(
                "SELECT 1 FROM admins WHERE username='hussain' COLLATE NOCASE AND role='owner' LIMIT 1"
            )).fetchone()
            return row is not None

    async def recover_legacy_owner(self, current_username: str, new_username: str, new_password: str) -> dict[str, str]:
        """Rotate the legacy fixed Owner from the local server console only.

        No HTTP route exposes this operation. It preserves the Owner row and app data,
        changes the credential hash, and revokes every existing session for that Owner.
        """
        current = self.normalize_username(current_username)
        normalized = self.normalize_username(new_username)
        if current != "hussain":
            raise ValueError("This recovery tool only migrates the known legacy fixed Owner account")
        if normalized == "hussain":
            raise ValueError("Choose a new Owner username; the legacy fixed username cannot be retained")
        salt, digest = self.hash_password(new_password)
        now = int(time.time())
        async with self._connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            row = await (await db.execute(
                "SELECT admin_id, username, role FROM admins WHERE username=? COLLATE NOCASE",
                (current,),
            )).fetchone()
            if row is None or row["role"] != "owner":
                await db.rollback()
                raise LookupError("The specified legacy Owner account was not found")
            owner_count = await (await db.execute(
                "SELECT COUNT(*) AS n FROM admins WHERE role='owner'"
            )).fetchone()
            if int(owner_count["n"]) != 1:
                await db.rollback()
                raise ValueError("Recovery requires exactly one Owner account")
            try:
                await db.execute(
                    "UPDATE admins SET username=?, password_salt=?, password_hash=?, active=1, updated_at=? WHERE admin_id=?",
                    (normalized, salt, digest, now, row["admin_id"]),
                )
            except Exception as exc:
                await db.rollback()
                # Do not reveal the database error; it may include internal details.
                raise ValueError("The new Owner username is already in use") from None
            await db.execute(
                "UPDATE admin_sessions SET revoked_at=? WHERE admin_id=? AND revoked_at IS NULL",
                (now, row["admin_id"]),
            )
            actor = AdminPrincipal(row["admin_id"], normalized, "owner")
            await self._append_audit(
                db, actor, "admin.legacy_owner_credentials_rotated", row["admin_id"],
                {"reasonCode": "local_console_security_migration"},
            )
            await db.commit()
        return {"adminId": row["admin_id"], "username": normalized, "role": "owner"}

    async def _append_audit(self, db, actor: AdminPrincipal, event_type: str,
                            target_id: str | None = None, details: dict[str, Any] | None = None):
        allowed = {"role", "active", "reasonCode", "sessionId", "provider", "acceptedCount", "conflictCount", "providerFailures", "retrySuccess", "retryFailed"}
        clean = {k: v for k, v in (details or {}).items() if k in allowed}
        await db.execute(
            "INSERT INTO audit_events(event_id,actor_id,actor_username,actor_role,event_type,target_id,details_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), actor.admin_id, actor.username, actor.role,
             event_type[:80], target_id, json.dumps(clean, separators=(",", ":")), int(time.time())),
        )

    async def bootstrap_owner(self, setup_token: str, expected_setup_token: str,

                              username: str, password: str) -> dict[str, str]:
        if not expected_setup_token or not hmac.compare_digest(setup_token, expected_setup_token):
            raise PermissionError("Invalid setup token")
        normalized = self.normalize_username(username)
        if normalized == "hussain":
            raise ValueError("This legacy fixed Owner username is reserved; choose a different username")
        salt, digest = self.hash_password(password)
        now = int(time.time())
        async with self._connect() as db:
            async with db.execute("BEGIN IMMEDIATE"):
                row = await (await db.execute("SELECT COUNT(*) AS n FROM admins")).fetchone()
                if int(row["n"]) != 0:
                    raise RuntimeError("Administrator bootstrap has already been completed")
                admin_id = str(uuid.uuid4())
                await db.execute(
                    "INSERT INTO admins(admin_id,username,password_salt,password_hash,role,active,created_at,updated_at) VALUES(?,?,?,?, 'owner',1,?,?)",
                    (admin_id, normalized, salt, digest, now, now),
                )
                actor = AdminPrincipal(admin_id, normalized, "owner")
                await self._append_audit(db, actor, "admin.bootstrap_owner", admin_id, {"role": "owner"})
                await db.commit()
        return {"adminId": admin_id, "username": normalized, "role": "owner"}

    async def login(self, username: str, password: str) -> tuple[AdminPrincipal, str, int]:
        """Backward-compatible login method used by existing server tests/tools."""
        admin, session_id, access_expires_at, _refresh_token = await self.login_with_refresh(username, password)
        return admin, session_id, access_expires_at

    async def login_with_refresh(self, username: str, password: str) -> tuple[AdminPrincipal, str, int, str]:
        normalized = self.normalize_username(username)
        now = int(time.time())
        async with self._connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            limit = await (await db.execute("SELECT failures,locked_until FROM login_limits WHERE username_key=?", (normalized,))).fetchone()
            if limit and int(limit["locked_until"]) > now:
                await db.rollback()
                raise PermissionError("Too many failed sign-in attempts. Try again later.")
            row = await (await db.execute(
                "SELECT admin_id,username,password_salt,password_hash,role,active FROM admins WHERE username=?",
                (normalized,),
            )).fetchone()
            valid = bool(row and row["active"] and self.verify_password(password, bytes(row["password_salt"]), bytes(row["password_hash"])))
            if not valid:
                previous = int(limit["failures"]) if limit else 0
                failures = previous + 1
                locked_until = now + 900 if failures >= 5 else 0
                await db.execute(
                    "INSERT INTO login_limits(username_key,failures,locked_until) VALUES(?,?,?) "
                    "ON CONFLICT(username_key) DO UPDATE SET failures=excluded.failures, locked_until=excluded.locked_until",
                    (normalized, failures, locked_until),
                )
                await db.commit()
                raise PermissionError("Invalid username or password")
            await db.execute("DELETE FROM login_limits WHERE username_key=?", (normalized,))
            admin = AdminPrincipal(row["admin_id"], row["username"], row["role"])
            session_id = str(uuid.uuid4())
            access_expires_at = now + ACCESS_TOKEN_SECONDS
            refresh_expires_at = now + REFRESH_TOKEN_SECONDS
            refresh_token = secrets.token_urlsafe(48)
            refresh_hash = hashlib.sha256(refresh_token.encode("utf-8")).digest()
            await db.execute(
                "INSERT INTO admin_sessions(session_id,admin_id,expires_at,revoked_at,created_at,refresh_token_hash,refresh_expires_at) "
                "VALUES(?,?,?,NULL,?,?,?)",
                (session_id, admin.admin_id, access_expires_at, now, refresh_hash, refresh_expires_at),
            )
            await self._append_audit(db, admin, "admin.login", admin.admin_id, {"sessionId": session_id})
            await db.commit()
        return admin, session_id, access_expires_at, refresh_token

    async def refresh_session(self, refresh_token: str) -> tuple[AdminPrincipal, str, int, str]:
        if not refresh_token or len(refresh_token) > 256:
            raise PermissionError("Refresh session is invalid or expired")
        now = int(time.time())
        supplied_hash = hashlib.sha256(refresh_token.encode("utf-8")).digest()
        new_refresh_token = secrets.token_urlsafe(48)
        new_refresh_hash = hashlib.sha256(new_refresh_token.encode("utf-8")).digest()
        access_expires_at = now + ACCESS_TOKEN_SECONDS
        refresh_expires_at = now + REFRESH_TOKEN_SECONDS
        async with self._connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            row = await (await db.execute(
                "SELECT a.admin_id,a.username,a.role,a.active,s.session_id,s.expires_at,s.revoked_at,s.refresh_expires_at "
                "FROM admin_sessions s JOIN admins a ON a.admin_id=s.admin_id WHERE s.refresh_token_hash=?",
                (supplied_hash,),
            )).fetchone()
            if (not row or not row["active"] or row["revoked_at"] is not None
                    or row["refresh_expires_at"] is None or int(row["refresh_expires_at"]) <= now):
                await db.rollback()
                raise PermissionError("Refresh session is invalid, revoked or expired")
            admin = AdminPrincipal(row["admin_id"], row["username"], row["role"], row["session_id"])
            # A refresh can happen in the same wall-clock second as login (or a prior
            # refresh). Keep the session expiry strictly monotonic so a successful
            # rotation always advances the server-side session deadline.
            access_expires_at = max(access_expires_at, int(row["expires_at"]) + 1)
            cursor = await db.execute(
                "UPDATE admin_sessions SET expires_at=?,refresh_token_hash=?,refresh_expires_at=? "
                "WHERE session_id=? AND refresh_token_hash=? AND revoked_at IS NULL",
                (access_expires_at, new_refresh_hash, refresh_expires_at, row["session_id"], supplied_hash),
            )
            if cursor.rowcount != 1:
                await db.rollback()
                raise PermissionError("Refresh session has already been used")
            await self._append_audit(db, admin, "admin.session_refreshed", admin.admin_id, {"sessionId": row["session_id"]})
            await db.commit()
        return admin, row["session_id"], access_expires_at, new_refresh_token

    async def validate_session(self, session_id: str, admin_id: str) -> AdminPrincipal | None:
        now = int(time.time())
        async with self._connect() as db:
            row = await (await db.execute(
                "SELECT a.admin_id,a.username,a.role,a.active,s.expires_at,s.revoked_at "
                "FROM admin_sessions s JOIN admins a ON a.admin_id=s.admin_id WHERE s.session_id=? AND a.admin_id=?",
                (session_id, admin_id),
            )).fetchone()
            if not row or not row["active"] or row["revoked_at"] is not None or int(row["expires_at"]) <= now:
                return None
            return AdminPrincipal(row["admin_id"], row["username"], row["role"], session_id)

    async def logout(self, principal: AdminPrincipal):
        if not principal.session_id:
            return
        async with self._connect() as db:
            await db.execute("UPDATE admin_sessions SET revoked_at=? WHERE session_id=? AND revoked_at IS NULL",
                             (int(time.time()), principal.session_id))
            await self._append_audit(db, principal, "admin.logout", principal.admin_id,
                                     {"sessionId": principal.session_id})
            await db.commit()

    async def list_admins(self) -> list[dict[str, Any]]:
        async with self._connect() as db:
            rows = await (await db.execute(
                "SELECT admin_id,username,role,active,created_at,updated_at FROM admins ORDER BY created_at"
            )).fetchall()
            return [dict(r) for r in rows]

    async def create_admin(self, actor: AdminPrincipal, username: str, password: str, role: str):
        if role not in ROLES - {"owner"}:
            raise ValueError("New admins may be administrator, results_editor or read_only")
        normalized = self.normalize_username(username)
        if normalized == "hussain":
            raise ValueError("This legacy fixed Owner username is reserved; choose a different username")
        salt, digest = self.hash_password(password)
        now, admin_id = int(time.time()), str(uuid.uuid4())
        async with self._connect() as db:
            try:
                await db.execute(
                    "INSERT INTO admins(admin_id,username,password_salt,password_hash,role,active,created_at,updated_at) VALUES(?,?,?,?,?,1,?,?)",
                    (admin_id, normalized, salt, digest, role, now, now),
                )
            except aiosqlite.IntegrityError as exc:
                raise ValueError("Username already exists") from exc
            await self._append_audit(db, actor, "admin.created", admin_id, {"role": role})
            await db.commit()
        return {"adminId": admin_id, "username": normalized, "role": role, "active": True}

    async def update_admin(self, actor: AdminPrincipal, admin_id: str, role: str | None, active: bool | None):
        if role is not None and role not in ROLES - {"owner"}:
            raise ValueError("Owner role cannot be assigned or transferred through this endpoint")
        async with self._connect() as db:
            row = await (await db.execute("SELECT role,active FROM admins WHERE admin_id=?", (admin_id,))).fetchone()
            if not row:
                raise LookupError("Administrator not found")
            if row["role"] == "owner":
                raise ValueError("The owner account cannot be modified here")
            new_role = role if role is not None else row["role"]
            new_active = int(active) if active is not None else int(row["active"])
            await db.execute("UPDATE admins SET role=?,active=?,updated_at=? WHERE admin_id=?",
                             (new_role, new_active, int(time.time()), admin_id))
            await self._append_audit(db, actor, "admin.updated", admin_id,
                                     {"role": new_role, "active": bool(new_active)})
            await db.commit()
        return {"adminId": admin_id, "role": new_role, "active": bool(new_active)}

    async def reset_password(self, actor: AdminPrincipal, admin_id: str, password: str):
        salt, digest = self.hash_password(password)
        async with self._connect() as db:
            row = await (await db.execute("SELECT role FROM admins WHERE admin_id=?", (admin_id,))).fetchone()
            if not row:
                raise LookupError("Administrator not found")
            if row["role"] == "owner":
                raise ValueError("Owner password must be changed through a dedicated owner recovery process")
            await db.execute("UPDATE admins SET password_salt=?,password_hash=?,updated_at=? WHERE admin_id=?",
                             (salt, digest, int(time.time()), admin_id))
            await db.execute("UPDATE admin_sessions SET revoked_at=? WHERE admin_id=? AND revoked_at IS NULL",
                             (int(time.time()), admin_id))
            await self._append_audit(db, actor, "admin.password_reset", admin_id)
            await db.commit()

    async def append_audit(self, actor: AdminPrincipal, event_type: str,
                           target_id: str | None = None, details: dict[str, Any] | None = None):
        async with self._connect() as db:
            await self._append_audit(db, actor, event_type, target_id, details)
            await db.commit()

    async def change_own_password(self, actor: AdminPrincipal, current_password: str, new_password: str):
        salt, digest = self.hash_password(new_password)
        async with self._connect() as db:
            row = await (await db.execute(
                "SELECT password_salt,password_hash FROM admins WHERE admin_id=? AND active=1",
                (actor.admin_id,),
            )).fetchone()
            if not row or not self.verify_password(current_password, bytes(row["password_salt"]), bytes(row["password_hash"])):
                raise PermissionError("Current password is incorrect")
            now = int(time.time())
            await db.execute(
                "UPDATE admins SET password_salt=?,password_hash=?,updated_at=? WHERE admin_id=?",
                (salt, digest, now, actor.admin_id),
            )
            await db.execute(
                "UPDATE admin_sessions SET revoked_at=? WHERE admin_id=? AND revoked_at IS NULL",
                (now, actor.admin_id),
            )
            await self._append_audit(db, actor, "admin.own_password_changed", actor.admin_id)
            await db.commit()


    @staticmethod
    def _device_dict(row) -> dict[str, Any]:
        return {
            "deviceId": row["device_id"],
            "displayName": row["display_name"],
            "appVersion": row["app_version"],
            "status": row["status"],
            "requestedBy": row["requested_by"],
            "requestedAtEpochSeconds": int(row["requested_at"]),
            "approvedBy": row["approved_by"],
            "approvedAtEpochSeconds": int(row["approved_at"]) if row["approved_at"] is not None else None,
            "revokedBy": row["revoked_by"],
            "revokedAtEpochSeconds": int(row["revoked_at"]) if row["revoked_at"] is not None else None,
            "lastSeenAtEpochSeconds": int(row["last_seen_at"]) if row["last_seen_at"] is not None else None,
        }

    async def request_device(self, actor: AdminPrincipal, device_id: str, display_name: str,
                             app_version: str, device_token: str) -> dict[str, Any]:
        if not 8 <= len(device_id) <= 120 or not all(c.isalnum() or c in "._:-" for c in device_id):
            raise ValueError("Device ID format is invalid")
        display_name = display_name.strip()
        app_version = app_version.strip()
        if not 1 <= len(display_name) <= 80:
            raise ValueError("Device name must contain 1–80 characters")
        if not 1 <= len(app_version) <= 40:
            raise ValueError("App version must contain 1–40 characters")
        if (len(device_token) != 43 or not device_token.isascii()
                or not all(c.isalnum() or c in "_-" for c in device_token)):
            raise ValueError("Device authorization token must be a 32-byte URL-safe random token")
        try:
            decoded_token = base64.urlsafe_b64decode(device_token + "=")
        except (ValueError, base64.binascii.Error) as exc:
            raise ValueError("Device authorization token encoding is invalid") from exc
        if len(decoded_token) != 32:
            raise ValueError("Device authorization token must decode to exactly 32 bytes")
        token_hash = hashlib.sha256(device_token.encode("ascii")).digest()
        now = int(time.time())
        async with self._connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            token_owner = await (await db.execute(
                "SELECT device_id FROM registered_devices WHERE token_hash=? AND device_id<>?",
                (token_hash, device_id),
            )).fetchone()
            if token_owner:
                await db.rollback()
                raise ValueError("This authorization token is already bound to another installation")
            row = await (await db.execute(
                "SELECT * FROM registered_devices WHERE device_id=?", (device_id,)
            )).fetchone()
            if row and hmac.compare_digest(bytes(row["token_hash"]), token_hash):
                await db.commit()
                return self._device_dict(row)
            if row and row["status"] != "REVOKED":
                await db.rollback()
                raise ValueError("This device ID is already registered with a different authorization token")
            active_count = int((await (await db.execute(
                "SELECT COUNT(*) FROM registered_devices WHERE status IN ('PENDING','APPROVED')"
            )).fetchone())[0])
            if not row and active_count >= 20:
                await db.rollback()
                raise ValueError("The server has reached its limit of 20 pending/approved devices")
            if row:
                await db.execute(
                    "UPDATE registered_devices SET display_name=?,app_version=?,token_hash=?,status='PENDING',"
                    "requested_by=?,requested_at=?,approved_by=NULL,approved_at=NULL,revoked_by=NULL,revoked_at=NULL,last_seen_at=NULL "
                    "WHERE device_id=?",
                    (display_name, app_version, token_hash, actor.admin_id, now, device_id),
                )
            else:
                await db.execute(
                    "INSERT INTO registered_devices(device_id,display_name,app_version,token_hash,status,requested_by,requested_at) "
                    "VALUES(?,?,?,?,'PENDING',?,?)",
                    (device_id, display_name, app_version, token_hash, actor.admin_id, now),
                )
            await self._append_audit(db, actor, "device.authorization_requested", device_id,
                                     {"displayName": display_name, "appVersion": app_version})
            created = await (await db.execute(
                "SELECT * FROM registered_devices WHERE device_id=?", (device_id,)
            )).fetchone()
            await db.commit()
            return self._device_dict(created)

    async def list_devices(self) -> list[dict[str, Any]]:
        async with self._connect() as db:
            rows = await (await db.execute(
                "SELECT * FROM registered_devices ORDER BY CASE status WHEN 'PENDING' THEN 0 WHEN 'APPROVED' THEN 1 ELSE 2 END, requested_at DESC"
            )).fetchall()
            return [self._device_dict(row) for row in rows]

    async def get_device(self, device_id: str) -> dict[str, Any] | None:
        async with self._connect() as db:
            row = await (await db.execute(
                "SELECT * FROM registered_devices WHERE device_id=?", (device_id,)
            )).fetchone()
            return self._device_dict(row) if row else None

    async def approve_device(self, actor: AdminPrincipal, device_id: str) -> dict[str, Any]:
        now = int(time.time())
        async with self._connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            row = await (await db.execute(
                "SELECT * FROM registered_devices WHERE device_id=?", (device_id,)
            )).fetchone()
            if not row:
                await db.rollback()
                raise LookupError("Device request was not found")
            if row["status"] == "REVOKED":
                await db.rollback()
                raise ValueError("A revoked device must submit a new authorization request")
            if row["status"] == "PENDING":
                await db.execute(
                    "UPDATE registered_devices SET status='APPROVED',approved_by=?,approved_at=? WHERE device_id=? AND status='PENDING'",
                    (actor.admin_id, now, device_id),
                )
                await self._append_audit(db, actor, "device.authorization_approved", device_id,
                                         {"displayName": row["display_name"]})
            updated = await (await db.execute(
                "SELECT * FROM registered_devices WHERE device_id=?", (device_id,)
            )).fetchone()
            await db.commit()
            return self._device_dict(updated)

    async def revoke_device(self, actor: AdminPrincipal, device_id: str) -> dict[str, Any]:
        now = int(time.time())
        async with self._connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            row = await (await db.execute(
                "SELECT * FROM registered_devices WHERE device_id=?", (device_id,)
            )).fetchone()
            if not row:
                await db.rollback()
                raise LookupError("Device was not found")
            if row["status"] != "REVOKED":
                await db.execute(
                    "UPDATE registered_devices SET status='REVOKED',revoked_by=?,revoked_at=? WHERE device_id=?",
                    (actor.admin_id, now, device_id),
                )
                await self._append_audit(db, actor, "device.authorization_revoked", device_id,
                                         {"previousStatus": row["status"]})
            updated = await (await db.execute(
                "SELECT * FROM registered_devices WHERE device_id=?", (device_id,)
            )).fetchone()
            await db.commit()
            return self._device_dict(updated)

    async def validate_device_authorization(self, device_id: str, device_token: str) -> bool:
        if (len(device_token) != 43 or not device_token.isascii()
                or not all(c.isalnum() or c in "_-" for c in device_token)):
            return False
        try:
            if len(base64.urlsafe_b64decode(device_token + "=")) != 32:
                return False
        except (ValueError, base64.binascii.Error):
            return False
        supplied_hash = hashlib.sha256(device_token.encode("ascii")).digest()
        now = int(time.time())
        async with self._connect() as db:
            row = await (await db.execute(
                "SELECT token_hash,status FROM registered_devices WHERE device_id=?", (device_id,)
            )).fetchone()
            if not row or row["status"] != "APPROVED":
                return False
            if not hmac.compare_digest(bytes(row["token_hash"]), supplied_hash):
                return False
            await db.execute(
                "UPDATE registered_devices SET last_seen_at=? WHERE device_id=? AND status='APPROVED'",
                (now, device_id),
            )
            await db.commit()
            return True

    async def audit_events(self, limit: int = 100) -> list[dict[str, Any]]:
        async with self._connect() as db:
            rows = await (await db.execute(
                "SELECT event_id,actor_id,actor_username,actor_role,event_type,target_id,details_json,created_at "
                "FROM audit_events ORDER BY created_at DESC LIMIT ?", (max(1, min(limit, 500)),)
            )).fetchall()
            return [dict(r) for r in rows]


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def issue_token(admin: AdminPrincipal, session_id: str, expires_at: int, secret: str) -> str:
    if len(secret.encode("utf-8")) < 32:
        raise RuntimeError("SECURITY_JWT_SECRET must be at least 32 bytes")
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "iss": ISSUER, "sub": admin.admin_id, "usr": admin.username,
        "role": admin.role, "jti": session_id, "iat": int(time.time()), "exp": expires_at,
    }
    head = _b64url(json.dumps(header, separators=(",", ":")).encode())
    body = _b64url(json.dumps(payload, separators=(",", ":")).encode())
    signing = f"{head}.{body}".encode("ascii")
    signature = hmac.new(secret.encode("utf-8"), signing, hashlib.sha256).digest()
    return f"{head}.{body}.{_b64url(signature)}"


def decode_token(token: str, secret: str) -> dict[str, Any]:
    try:
        head, body, signature = token.split(".")
        signing = f"{head}.{body}".encode("ascii")
        expected = hmac.new(secret.encode("utf-8"), signing, hashlib.sha256).digest()
        if not hmac.compare_digest(expected, base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4))):
            raise ValueError("Invalid token signature")
        header = json.loads(base64.urlsafe_b64decode(head + "=" * (-len(head) % 4)))
        payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if header != {"alg": "HS256", "typ": "JWT"} or payload.get("iss") != ISSUER:
            raise ValueError("Unsupported token")
        if int(payload.get("exp", 0)) <= int(time.time()):
            raise ValueError("Token expired")
        if not payload.get("sub") or not payload.get("jti") or payload.get("role") not in ROLES:
            raise ValueError("Token claims are incomplete")
        return payload
    except Exception as exc:
        raise ValueError("Invalid or expired access token") from exc


async def resolve_principal(request: Request, token: str) -> AdminPrincipal:
    settings = request.app.state.settings
    payload = decode_token(token, settings.security_jwt_secret)
    principal = await request.app.state.security_store.validate_session(payload["jti"], payload["sub"])
    if not principal:
        raise ValueError("Session has been revoked or disabled")
    # Role is read from DB on each request; a changed role takes effect immediately.
    return principal


def ensure_secure_transport(request: Request):
    """Require HTTPS, except explicitly enabled same-device loopback development.

    A plain-HTTP request is never accepted from a LAN/WAN client. Forwarded headers are
    not trusted here; Uvicorn must validate proxy IPs before setting request.url.scheme.
    """
    settings = request.app.state.settings
    if request.url.scheme.lower() == "https":
        return
    if settings.require_https:
        raise HTTPException(status_code=400, detail="HTTPS is required for authentication")
    if not settings.allow_insecure_loopback:
        raise HTTPException(status_code=400, detail="HTTP is disabled; enable HTTPS")

    import ipaddress

    host = (request.url.hostname or "").strip("[]").lower()
    client_host = request.client.host if request.client else ""
    try:
        host_is_loopback = host == "localhost" or ipaddress.ip_address(host).is_loopback
        client_is_loopback = ipaddress.ip_address(client_host).is_loopback
    except ValueError:
        host_is_loopback = host == "localhost"
        client_is_loopback = False
    if not (host_is_loopback and client_is_loopback):
        raise HTTPException(status_code=400, detail="Insecure HTTP is allowed only for same-device loopback")


def require_roles(*allowed_roles: str):
    async def dependency(request: Request,
                         credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> AdminPrincipal:
        if credentials is None or credentials.scheme.lower() != "bearer":
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Administrator sign-in required")
        try:
            principal = await resolve_principal(request, credentials.credentials)
        except Exception:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired admin session")
        if allowed_roles and principal.role not in allowed_roles:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Your admin role cannot perform this action")
        ensure_secure_transport(request)
        return principal
    return dependency


async def require_admin(request: Request,
                        credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> AdminPrincipal:
    """Compatibility dependency: authenticated administrator of any role."""
    return await require_roles(*ROLES)(request, credentials)
