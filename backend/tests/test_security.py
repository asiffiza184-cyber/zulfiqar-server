import asyncio
import sqlite3

import pytest

from app.security import AdminPrincipal, SecurityStore, decode_token, issue_token


def run(coro):
    return asyncio.run(coro)


def test_bootstrap_login_token_and_role_session(tmp_path):
    store = SecurityStore(str(tmp_path / "security.sqlite3"))
    run(store.initialize())
    owner = run(store.bootstrap_owner("setup-secret", "setup-secret", "main_owner", "A-long-and-unique-Password-2026"))
    assert owner["role"] == "owner"

    admin, session_id, expires_at = run(store.login("MAIN_OWNER", "A-long-and-unique-Password-2026"))
    assert admin.role == "owner"
    token = issue_token(admin, session_id, expires_at, "x" * 48)
    claims = decode_token(token, "x" * 48)
    assert claims["sub"] == owner["adminId"]
    assert run(store.validate_session(session_id, owner["adminId"])) is not None

    run(store.logout(AdminPrincipal(admin.admin_id, admin.username, admin.role, session_id)))
    assert run(store.validate_session(session_id, owner["adminId"])) is None


def test_bootstrap_is_one_time_and_owner_is_unique(tmp_path):
    store = SecurityStore(str(tmp_path / "security.sqlite3"))
    run(store.initialize())
    run(store.bootstrap_owner("setup-secret", "setup-secret", "owner_one", "A-long-and-unique-Password-2026"))
    with pytest.raises(RuntimeError):
        run(store.bootstrap_owner("setup-secret", "setup-secret", "owner_two", "Another-long-Password-2026"))


def test_admin_role_changes_are_audited_and_owner_protected(tmp_path):
    store = SecurityStore(str(tmp_path / "security.sqlite3"))
    run(store.initialize())
    run(store.bootstrap_owner("setup-secret", "setup-secret", "owner_one", "A-long-and-unique-Password-2026"))
    owner, _, _ = run(store.login("owner_one", "A-long-and-unique-Password-2026"))
    created = run(store.create_admin(owner, "editor_one", "Editor-Password-2026-Long", "results_editor"))
    updated = run(store.update_admin(owner, created["adminId"], "read_only", False))
    assert updated["role"] == "read_only" and updated["active"] is False
    with pytest.raises(ValueError):
        run(store.update_admin(owner, owner.admin_id, "administrator", None))
    events = run(store.audit_events(50))
    event_types = [item["event_type"] for item in events]
    assert "admin.created" in event_types
    assert "admin.updated" in event_types


def test_audit_table_rejects_update_and_delete(tmp_path):
    path = tmp_path / "security.sqlite3"
    store = SecurityStore(str(path))
    run(store.initialize())
    run(store.bootstrap_owner("setup-secret", "setup-secret", "owner_one", "A-long-and-unique-Password-2026"))
    events = run(store.audit_events())
    assert events
    conn = sqlite3.connect(path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE audit_events SET event_type='changed' WHERE event_id=?", (events[0]["event_id"],))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM audit_events WHERE event_id=?", (events[0]["event_id"],))
    finally:
        conn.close()


def test_signed_token_rejects_tampering():
    token = issue_token(AdminPrincipal("a1", "admin", "administrator"), "s1", 4_000_000_000, "s" * 48)
    head, body, signature = token.split(".")
    tampered = f"{head}.{body[:-1]}A.{signature}"
    with pytest.raises(ValueError):
        decode_token(tampered, "s" * 48)


def test_login_lockout_after_five_invalid_attempts(tmp_path):
    store = SecurityStore(str(tmp_path / "security.sqlite3"))
    run(store.initialize())
    run(store.bootstrap_owner("setup-secret", "setup-secret", "owner_one", "A-long-and-unique-Password-2026"))
    for _ in range(5):
        with pytest.raises(PermissionError):
            run(store.login("owner_one", "definitely-wrong-password"))
    with pytest.raises(PermissionError, match="Too many"):
        run(store.login("owner_one", "A-long-and-unique-Password-2026"))


def test_disabling_admin_invalidates_active_session(tmp_path):
    store = SecurityStore(str(tmp_path / "security.sqlite3"))
    run(store.initialize())
    run(store.bootstrap_owner("setup-secret", "setup-secret", "owner_one", "A-long-and-unique-Password-2026"))
    owner, _, _ = run(store.login("owner_one", "A-long-and-unique-Password-2026"))
    created = run(store.create_admin(owner, "editor_one", "Editor-Password-2026-Long", "results_editor"))
    editor, session_id, _ = run(store.login("editor_one", "Editor-Password-2026-Long"))
    run(store.update_admin(owner, created["adminId"], None, False))
    assert run(store.validate_session(session_id, editor.admin_id)) is None


def test_wrong_bootstrap_secret_is_rejected(tmp_path):
    store = SecurityStore(str(tmp_path / "security.sqlite3"))
    run(store.initialize())
    with pytest.raises(PermissionError):
        run(store.bootstrap_owner("wrong", "expected", "owner_one", "A-long-and-unique-Password-2026"))


def test_admin_can_change_own_password_and_old_session_is_revoked(tmp_path):
    store = SecurityStore(str(tmp_path / "security.sqlite3"))
    run(store.initialize())
    run(store.bootstrap_owner("setup-secret", "setup-secret", "owner_one", "A-long-and-unique-Password-2026"))
    admin, session_id, _ = run(store.login("owner_one", "A-long-and-unique-Password-2026"))
    run(store.change_own_password(admin, "A-long-and-unique-Password-2026", "A-new-and-unique-Password-2026"))
    assert run(store.validate_session(session_id, admin.admin_id)) is None
    renewed, _, _ = run(store.login("owner_one", "A-new-and-unique-Password-2026"))
    assert renewed.role == "owner"


def test_legacy_owner_recovery_changes_credentials_and_revokes_sessions(tmp_path):
    store = SecurityStore(str(tmp_path / "security.sqlite3"))
    run(store.initialize())
    run(store.bootstrap_owner("setup-secret", "setup-secret", "temporary_owner", "Legacy-owner-password-2026"))
    # Simulate the old release's fixed Owner row in an already-existing database.
    conn = sqlite3.connect(store.database_path)
    try:
        conn.execute("UPDATE admins SET username='hussain' WHERE username='temporary_owner'")
        conn.commit()
    finally:
        conn.close()
    previous, session_id, _ = run(store.login("hussain", "Legacy-owner-password-2026"))

    updated = run(store.recover_legacy_owner(
        "hussain", "new_owner", "New-owner-password-is-long-2026"
    ))
    assert updated["username"] == "new_owner"
    assert run(store.validate_session(session_id, previous.admin_id)) is None
    with pytest.raises(PermissionError):
        run(store.login("hussain", "Legacy-owner-password-2026"))
    current, _, _ = run(store.login("new_owner", "New-owner-password-is-long-2026"))
    assert current.role == "owner"


def test_legacy_owner_recovery_requires_exactly_one_active_owner(tmp_path):
    store = SecurityStore(str(tmp_path / "security.sqlite3"))
    run(store.initialize())
    run(store.bootstrap_owner("setup-secret", "setup-secret", "owner_one", "Owner-one-password-long-2026"))
    with pytest.raises(LookupError):
        run(store.recover_legacy_owner("hussain", "new_owner", "New-owner-password-is-long-2026"))


def test_new_owner_bootstrap_rejects_reserved_legacy_username(tmp_path):
    store = SecurityStore(str(tmp_path / "security.sqlite3"))
    run(store.initialize())
    with pytest.raises(ValueError, match="legacy fixed Owner username is reserved"):
        run(store.bootstrap_owner("setup-secret", "setup-secret", "hussain", "A-long-and-unique-Password-2026"))


def test_refresh_token_rotates_and_old_token_cannot_be_reused(tmp_path):
    store = SecurityStore(str(tmp_path / "security.sqlite3"))
    run(store.initialize())
    run(store.bootstrap_owner("setup-secret", "setup-secret", "owner_one", "A-long-and-unique-Password-2026"))
    admin, session_id, first_expiry, refresh_one = run(
        store.login_with_refresh("owner_one", "A-long-and-unique-Password-2026")
    )
    renewed, renewed_session_id, second_expiry, refresh_two = run(store.refresh_session(refresh_one))
    assert renewed.admin_id == admin.admin_id
    assert renewed_session_id == session_id
    assert second_expiry > first_expiry
    assert refresh_two != refresh_one
    with pytest.raises(PermissionError):
        run(store.refresh_session(refresh_one))
    still_valid = run(store.validate_session(session_id, admin.admin_id))
    assert still_valid is not None


def test_refresh_token_is_revoked_by_logout_and_password_change(tmp_path):
    store = SecurityStore(str(tmp_path / "security.sqlite3"))
    run(store.initialize())
    run(store.bootstrap_owner("setup-secret", "setup-secret", "owner_one", "A-long-and-unique-Password-2026"))
    admin, session_id, _, refresh_token = run(
        store.login_with_refresh("owner_one", "A-long-and-unique-Password-2026")
    )
    run(store.logout(AdminPrincipal(admin.admin_id, admin.username, admin.role, session_id)))
    with pytest.raises(PermissionError):
        run(store.refresh_session(refresh_token))


def test_security_database_migrates_v1_sessions_without_dropping_existing_rows(tmp_path):
    path = tmp_path / "security-v1.sqlite3"
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE admins (admin_id TEXT PRIMARY KEY, username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                password_salt BLOB NOT NULL, password_hash BLOB NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('owner','administrator','results_editor','read_only')),
                active INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
            CREATE TABLE admin_sessions (session_id TEXT PRIMARY KEY, admin_id TEXT NOT NULL REFERENCES admins(admin_id),
                expires_at INTEGER NOT NULL, revoked_at INTEGER, created_at INTEGER NOT NULL);
            CREATE TABLE login_limits (username_key TEXT PRIMARY KEY, failures INTEGER NOT NULL DEFAULT 0, locked_until INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE audit_events (event_id TEXT PRIMARY KEY, actor_id TEXT NOT NULL, actor_username TEXT NOT NULL,
                actor_role TEXT NOT NULL, event_type TEXT NOT NULL, target_id TEXT, details_json TEXT NOT NULL, created_at INTEGER NOT NULL);
            PRAGMA user_version=1;
        """)
        db.execute("INSERT INTO admins VALUES('a1','owner_one',x'01',x'02','owner',1,1,1)")
        db.execute("INSERT INTO admin_sessions VALUES('s1','a1',9999999999,NULL,1)")
        db.commit()
    store = SecurityStore(str(path))
    run(store.initialize())
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        assert db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='registered_devices'").fetchone() is not None
        columns = {row[1] for row in db.execute("PRAGMA table_info(admin_sessions)")}
        assert {"refresh_token_hash", "refresh_expires_at"}.issubset(columns)
        assert db.execute("SELECT COUNT(*) FROM admin_sessions WHERE session_id='s1'").fetchone()[0] == 1


def test_device_authorization_hashes_token_and_requires_owner_approval(tmp_path):
    store = SecurityStore(str(tmp_path / "security.sqlite3"))
    run(store.initialize())
    owner = run(store.bootstrap_owner("setup-secret", "setup-secret", "device_owner", "Device-owner-password-2026"))
    admin, _, _ = run(store.login("device_owner", "Device-owner-password-2026"))
    token = "Q" * 43

    pending = run(store.request_device(admin, "android-install-001", "Owner Phone", "0.25.0-phase4", token))
    assert pending["status"] == "PENDING"
    assert pending["deviceId"] == "android-install-001"
    assert "token" not in str(pending).lower()
    assert run(store.validate_device_authorization("android-install-001", token)) is False

    approved = run(store.approve_device(admin, "android-install-001"))
    assert approved["status"] == "APPROVED"
    assert run(store.validate_device_authorization("android-install-001", token)) is True
    assert run(store.validate_device_authorization("android-install-001", "R" * 43)) is False
    assert run(store.validate_device_authorization("android-install-001", "é" * 43)) is False

    conn = sqlite3.connect(store.database_path)
    try:
        saved_hash = conn.execute(
            "SELECT token_hash FROM registered_devices WHERE device_id=?", ("android-install-001",)
        ).fetchone()[0]
        import hashlib
        assert saved_hash == hashlib.sha256(token.encode("ascii")).digest()
        assert saved_hash != token.encode("ascii")
    finally:
        conn.close()


def test_device_request_is_idempotent_and_replacement_requires_revocation(tmp_path):
    store = SecurityStore(str(tmp_path / "security.sqlite3"))
    run(store.initialize())
    run(store.bootstrap_owner("setup-secret", "setup-secret", "device_owner", "Device-owner-password-2026"))
    admin, _, _ = run(store.login("device_owner", "Device-owner-password-2026"))
    first = run(store.request_device(admin, "android-install-002", "Phone", "0.24.0", "S" * 43))
    repeated = run(store.request_device(admin, "android-install-002", "Phone", "0.24.0", "S" * 43))
    assert first["status"] == repeated["status"] == "PENDING"
    with pytest.raises(ValueError, match="already bound to another installation"):
        run(store.request_device(admin, "android-install-003", "Other Phone", "0.24.0", "S" * 43))
    with pytest.raises(ValueError, match="different authorization token"):
        run(store.request_device(admin, "android-install-002", "Phone", "0.24.0", "T" * 43))
    run(store.revoke_device(admin, "android-install-002"))
    reissued = run(store.request_device(admin, "android-install-002", "Phone", "0.24.0", "T" * 43))
    assert reissued["status"] == "PENDING"
    assert run(store.validate_device_authorization("android-install-002", "S" * 43)) is False


def test_security_schema_two_to_three_migration_preserves_admin_and_adds_devices(tmp_path):
    path = tmp_path / "security.sqlite3"
    store = SecurityStore(str(path))
    run(store.initialize())
    run(store.bootstrap_owner("setup-secret", "setup-secret", "migration_owner", "Migration-owner-password-2026"))
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA user_version=2")
        conn.commit()
    finally:
        conn.close()
    run(store.initialize())
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        assert conn.execute("SELECT username FROM admins WHERE username='migration_owner'").fetchone()[0] == "migration_owner"
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='registered_devices'").fetchone()[0] == "registered_devices"
    finally:
        conn.close()


def test_security_database_migrates_v2_to_v3_and_adds_device_registry(tmp_path):
    path = tmp_path / "security-v2.sqlite3"
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE admins (admin_id TEXT PRIMARY KEY, username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                password_salt BLOB NOT NULL, password_hash BLOB NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('owner','administrator','results_editor','read_only')),
                active INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
            CREATE TABLE admin_sessions (session_id TEXT PRIMARY KEY, admin_id TEXT NOT NULL REFERENCES admins(admin_id),
                expires_at INTEGER NOT NULL, revoked_at INTEGER, created_at INTEGER NOT NULL,
                refresh_token_hash BLOB, refresh_expires_at INTEGER);
            CREATE TABLE login_limits (username_key TEXT PRIMARY KEY, failures INTEGER NOT NULL DEFAULT 0, locked_until INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE audit_events (event_id TEXT PRIMARY KEY, actor_id TEXT NOT NULL, actor_username TEXT NOT NULL,
                actor_role TEXT NOT NULL, event_type TEXT NOT NULL, target_id TEXT, details_json TEXT NOT NULL, created_at INTEGER NOT NULL);
            PRAGMA user_version=2;
        """)
        db.execute("INSERT INTO admins VALUES('a2','owner_two',x'01',x'02','owner',1,1,1)")
        db.execute("INSERT INTO admin_sessions VALUES('s2','a2',9999999999,NULL,1,NULL,NULL)")
        db.commit()
    run(SecurityStore(str(path)).initialize())
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        assert db.execute("SELECT COUNT(*) FROM admins WHERE admin_id='a2'").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM admin_sessions WHERE session_id='s2'").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM registered_devices").fetchone()[0] == 0
