import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# The test runner supplies isolated database paths through environment variables.
os.environ.setdefault("REQUIRE_HTTPS", "true")
os.environ.setdefault("ALLOW_INSECURE_LOOPBACK", "false")
os.environ["ALLOWED_HOSTS"] = "testserver"
os.environ.setdefault("SECURITY_JWT_SECRET", "local-api-tests-secret-that-is-long-enough-123")
os.environ.setdefault("ZULFIQAR_SETUP_TOKEN", "one-time-test-setup-secret-with-32-byte-minimum")

from app.main import app  # noqa: E402


@pytest.fixture
def api_client(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNC_GATEWAY_DB", str(tmp_path / "sync.sqlite3"))
    monkeypatch.setenv("ADMIN_SECURITY_DB", str(tmp_path / "security.sqlite3"))
    monkeypatch.setenv("REQUIRE_HTTPS", "true")
    monkeypatch.setenv("ALLOW_INSECURE_LOOPBACK", "false")
    monkeypatch.setenv("ZULFIQAR_SETUP_TOKEN", "one-time-test-setup-secret-with-32-byte-minimum")
    monkeypatch.setenv("SECURITY_JWT_SECRET", "local-api-tests-secret-that-is-long-enough-123")
    with TestClient(app, base_url="https://testserver") as client:
        yield client


def test_api_bootstrap_login_and_role_enforcement(api_client):
    setup = api_client.post(
        "/v1/security/bootstrap",
        headers={"X-Setup-Token": "one-time-test-setup-secret-with-32-byte-minimum"},
        json={"username": "owner_one", "password": "A-long-and-unique-Password-2026"},
    )
    assert setup.status_code == 200

    login = api_client.post("/v1/security/login", json={
        "username": "owner_one", "password": "A-long-and-unique-Password-2026"
    })
    assert login.status_code == 200
    owner_token = login.json()["accessToken"]
    owner_headers = {"Authorization": f"Bearer {owner_token}"}

    create = api_client.post("/v1/security/admins", headers=owner_headers, json={
        "username": "results_one", "password": "Results-Editor-Password-2026", "role": "results_editor"
    })
    assert create.status_code == 200

    editor_login = api_client.post("/v1/security/login", json={
        "username": "results_one", "password": "Results-Editor-Password-2026"
    })
    editor_headers = {"Authorization": f"Bearer {editor_login.json()['accessToken']}"}

    assert api_client.get("/v1/security/me", headers=editor_headers).json()["role"] == "results_editor"
    assert api_client.get("/v1/security/admins", headers=editor_headers).status_code == 403
    assert api_client.post("/v1/sync/retry", headers=editor_headers).status_code == 403
    assert api_client.get("/v1/security/audit", headers=editor_headers).status_code == 403
    assert api_client.get("/v1/security/audit", headers=owner_headers).status_code == 200


def test_api_password_change_revokes_old_token(api_client):
    setup = api_client.post(
        "/v1/security/bootstrap",
        headers={"X-Setup-Token": "one-time-test-setup-secret-with-32-byte-minimum"},
        json={"username": "owner_two", "password": "Another-long-unique-Password-2026"},
    )
    assert setup.status_code == 200, setup.text
    login = api_client.post("/v1/security/login", json={
        "username": "owner_two", "password": "Another-long-unique-Password-2026"
    })
    assert login.status_code == 200, login.text
    token = login.json()["accessToken"]
    headers = {"Authorization": f"Bearer {token}"}
    changed = api_client.post("/v1/security/me/password", headers=headers, json={
        "currentPassword": "Another-long-unique-Password-2026",
        "newPassword": "Changed-password-is-long-2026"
    })
    assert changed.status_code == 200
    assert api_client.get("/v1/security/me", headers=headers).status_code == 401


def test_bootstrap_rejects_wrong_setup_secret(api_client):
    response = api_client.post(
        "/v1/security/bootstrap",
        headers={"X-Setup-Token": "wrong"},
        json={"username": "owner_three", "password": "A-third-long-unique-Password-2026"},
    )
    assert response.status_code == 401


def _authorize_test_device(client, owner_headers, device_id: str, token: str):
    requested = client.post("/v1/devices/request", headers=owner_headers, json={
        "deviceId": device_id, "displayName": f"Test {device_id}", "appVersion": "0.25.0-phase4",
        "deviceToken": token,
    })
    assert requested.status_code == 200, requested.text
    approved = client.post(f"/v1/devices/{device_id}/approve", headers=owner_headers)
    assert approved.status_code == 200, approved.text
    return {**owner_headers, "X-ZFQ-Device-Token": token}


def test_sync_conflict_snapshot_is_admin_only_and_returns_latest_change(api_client):
    setup = api_client.post(
        "/v1/security/bootstrap",
        headers={"X-Setup-Token": "one-time-test-setup-secret-with-32-byte-minimum"},
        json={"username": "snapshot_owner", "password": "Snapshot-owner-password-2026"},
    )
    assert setup.status_code == 200
    login = api_client.post("/v1/security/login", json={
        "username": "snapshot_owner", "password": "Snapshot-owner-password-2026"
    })
    owner_headers = {"Authorization": f"Bearer {login.json()['accessToken']}"}

    device_one_headers = _authorize_test_device(
        api_client, owner_headers, "device-one", "A" * 43
    )
    device_two_headers = _authorize_test_device(
        api_client, owner_headers, "device-two", "B" * 43
    )

    first = {
        "changeId": "snapshot-change-1", "deviceId": "device-one",
        "entityType": "player", "entityId": "player-1", "baseVersion": 0, "version": 1,
        "operation": "UPSERT", "payload": {
            "displayName": "Player One", "freeFireUid": "123456789",
            "mobileNumber": "03001234567", "archived": False, "archivedAt": None,
            "createdAt": 1765000000000, "updatedAt": 1765000000000
        }, "createdAtEpochMillis": 1765000000000
    }
    pushed = api_client.post("/v1/sync/push", headers=device_one_headers, json={
        "contractVersion": 3, "deviceId": "device-one", "changes": [first]
    })
    assert pushed.status_code == 503, pushed.text
    assert pushed.json()["detail"]["code"] == "RECORD_SYNC_DISABLED"

    conflict = dict(first)
    conflict.update({
        "changeId": "snapshot-change-2", "deviceId": "device-two",
        "baseVersion": 0, "version": 1,
        "payload": first["payload"] | {"displayName": "Other Local Name"}
    })
    rejected = api_client.post("/v1/sync/push", headers=device_two_headers, json={
        "contractVersion": 3, "deviceId": "device-two", "changes": [conflict]
    })
    assert rejected.status_code == 503

    snapshot = api_client.get(
        "/v1/sync/entity/player/player-1?deviceId=device-one", headers=device_one_headers
    )
    assert snapshot.status_code == 503
    assert snapshot.json()["detail"]["code"] == "RECORD_SYNC_DISABLED"

    editor = api_client.post("/v1/security/admins", headers=owner_headers, json={
        "username": "snapshot_editor", "password": "Snapshot-editor-password-2026", "role": "results_editor"
    })
    assert editor.status_code == 200
    editor_login = api_client.post("/v1/security/login", json={
        "username": "snapshot_editor", "password": "Snapshot-editor-password-2026"
    })
    editor_headers = {"Authorization": f"Bearer {editor_login.json()['accessToken']}"}
    assert api_client.get("/v1/sync/entity/player/player-1", headers=editor_headers).status_code == 403


def test_authentication_endpoints_reject_plain_http(api_client):
    # The same endpoint must reject HTTP even when the host is otherwise allowed.
    from fastapi.testclient import TestClient
    with TestClient(app, base_url="http://testserver") as insecure_client:
        response = insecure_client.post("/v1/security/bootstrap", headers={
            "X-Setup-Token": "one-time-test-setup-secret-with-32-byte-minimum"
        }, json={"username": "http_owner", "password": "Http-owner-password-long-2026"})
    assert response.status_code == 400


def test_public_contract_handshake_reports_v3(api_client):
    response = api_client.get("/v1/contract")
    assert response.status_code == 200
    body = response.json()
    assert body["dataContractVersion"] == 3
    assert body["operation"] == "UPSERT_ONLY"
    assert body["playerCapacityPerRecord"] == 48
    assert body["financialFieldsIncluded"] is False
    assert body["recordSynchronizationEnabledByAndroidRelease"] is False
    assert body["recordSynchronizationEnabledByServerRelease"] is False
    assert body["deviceAuthorization"] == "OWNER_APPROVED_PER_INSTALLATION"
    assert set(body["supportedEntities"]) == {"player", "record", "match_stat", "slot_history", "scoring_rule"}


def test_pull_requires_matching_data_contract(api_client):
    setup = api_client.post(
        "/v1/security/bootstrap",
        headers={"X-Setup-Token": "one-time-test-setup-secret-with-32-byte-minimum"},
        json={"username": "contract_owner", "password": "Contract-owner-password-2026"},
    )
    assert setup.status_code == 200
    login = api_client.post("/v1/security/login", json={
        "username": "contract_owner", "password": "Contract-owner-password-2026"
    })
    headers = {"Authorization": f"Bearer {login.json()['accessToken']}"}

    mismatch = api_client.get("/v1/sync/pull?cursor=0&limit=10&contractVersion=1&deviceId=pull-device", headers=headers)
    assert mismatch.status_code == 409
    assert mismatch.json()["detail"]["code"] == "DATA_CONTRACT_MISMATCH"

    device_token = "C" * 43
    request = api_client.post("/v1/devices/request", headers=headers, json={
        "deviceId": "pull-device", "displayName": "Pull Test Device",
        "appVersion": "0.25.0-phase4", "deviceToken": device_token,
    })
    assert request.status_code == 200, request.text
    approved = api_client.post("/v1/devices/pull-device/approve", headers=headers)
    assert approved.status_code == 200, approved.text
    device_headers = {**headers, "X-ZFQ-Device-Token": device_token}
    matching = api_client.get(
        "/v1/sync/pull?cursor=0&limit=10&contractVersion=3&deviceId=pull-device",
        headers=device_headers,
    )
    assert matching.status_code == 503
    assert matching.json()["detail"]["code"] == "RECORD_SYNC_DISABLED"


def test_api_login_refresh_rotates_session_without_password_prompt(api_client):
    setup = api_client.post(
        "/v1/security/bootstrap",
        headers={"X-Setup-Token": "one-time-test-setup-secret-with-32-byte-minimum"},
        json={"username": "refresh_owner", "password": "Refresh-owner-password-2026"},
    )
    assert setup.status_code == 200, setup.text
    login = api_client.post("/v1/security/login", json={
        "username": "refresh_owner", "password": "Refresh-owner-password-2026"
    })
    assert login.status_code == 200, login.text
    first = login.json()
    assert first["accessToken"] and first["refreshToken"]

    refreshed = api_client.post("/v1/security/refresh", json={"refreshToken": first["refreshToken"]})
    assert refreshed.status_code == 200, refreshed.text
    second = refreshed.json()
    assert second["accessToken"] != first["accessToken"]
    assert second["refreshToken"] != first["refreshToken"]
    headers = {"Authorization": f"Bearer {second['accessToken']}"}
    assert api_client.get("/v1/security/me", headers=headers).status_code == 200

    replay = api_client.post("/v1/security/refresh", json={"refreshToken": first["refreshToken"]})
    assert replay.status_code == 401

    logged_out = api_client.post("/v1/security/logout", headers=headers)
    assert logged_out.status_code == 200
    after_logout = api_client.post("/v1/security/refresh", json={"refreshToken": second["refreshToken"]})
    assert after_logout.status_code == 401


def test_refresh_endpoint_rejects_plain_http(api_client):
    from fastapi.testclient import TestClient
    with TestClient(app, base_url="http://testserver") as insecure_client:
        response = insecure_client.post("/v1/security/refresh", json={"refreshToken": "x" * 48})
    assert response.status_code == 400


def test_device_authorization_is_owner_approved_and_revocation_blocks_sync(api_client):
    setup = api_client.post(
        "/v1/security/bootstrap",
        headers={"X-Setup-Token": "one-time-test-setup-secret-with-32-byte-minimum"},
        json={"username": "device_api_owner", "password": "Device-api-owner-password-2026"},
    )
    assert setup.status_code == 200
    login = api_client.post("/v1/security/login", json={
        "username": "device_api_owner", "password": "Device-api-owner-password-2026"
    })
    owner_headers = {"Authorization": f"Bearer {login.json()['accessToken']}"}

    token = "D" * 43
    request = api_client.post("/v1/devices/request", headers=owner_headers, json={
        "deviceId": "phone-install-001", "displayName": "Owner Android",\
        "appVersion": "0.25.0-phase4", "deviceToken": token,
    })
    assert request.status_code == 200, request.text
    assert request.json()["status"] == "PENDING"
    assert "deviceToken" not in request.json() and "token_hash" not in request.text

    push_body = {"contractVersion": 3, "deviceId": "phone-install-001", "changes": []}
    assert api_client.post("/v1/sync/push", headers=owner_headers, json=push_body).status_code == 403
    pending_headers = {**owner_headers, "X-ZFQ-Device-Token": token}
    assert api_client.get(
        "/v1/sync/pull?cursor=0&limit=10&contractVersion=3&deviceId=phone-install-001",
        headers=pending_headers,
    ).status_code == 403

    non_owner = api_client.post("/v1/security/admins", headers=owner_headers, json={
        "username": "device_editor", "password": "Device-editor-password-2026", "role": "administrator"
    })
    assert non_owner.status_code == 200
    editor_login = api_client.post("/v1/security/login", json={
        "username": "device_editor", "password": "Device-editor-password-2026"
    })
    editor_headers = {"Authorization": f"Bearer {editor_login.json()['accessToken']}"}
    assert api_client.post("/v1/devices/phone-install-001/approve", headers=editor_headers).status_code == 403

    approved = api_client.post("/v1/devices/phone-install-001/approve", headers=owner_headers)
    assert approved.status_code == 200 and approved.json()["status"] == "APPROVED"
    assert api_client.post("/v1/sync/push", headers=pending_headers, json=push_body).status_code == 503

    revoked = api_client.post("/v1/devices/phone-install-001/revoke", headers=owner_headers)
    assert revoked.status_code == 200 and revoked.json()["status"] == "REVOKED"
    assert api_client.post("/v1/sync/push", headers=pending_headers, json=push_body).status_code == 403
    assert api_client.get("/v1/devices", headers=owner_headers).status_code == 200


def test_device_authorization_rejects_unknown_and_cross_device_tokens(api_client):
    api_client.post("/v1/security/bootstrap", headers={
        "X-Setup-Token": "one-time-test-setup-secret-with-32-byte-minimum"
    }, json={"username": "device_cross_owner", "password": "Device-cross-owner-password-2026"})
    login = api_client.post("/v1/security/login", json={
        "username": "device_cross_owner", "password": "Device-cross-owner-password-2026"
    })
    headers = {"Authorization": f"Bearer {login.json()['accessToken']}"}
    token = "E" * 43
    api_client.post("/v1/devices/request", headers=headers, json={
        "deviceId": "phone-install-002", "displayName": "Phone A",\
        "appVersion": "0.25.0-phase4", "deviceToken": token,
    })
    api_client.post("/v1/devices/phone-install-002/approve", headers=headers)
    push_body = {"contractVersion": 3, "deviceId": "phone-install-002", "changes": []}
    assert api_client.post("/v1/sync/push", headers={**headers, "X-ZFQ-Device-Token": "F" * 43}, json=push_body).status_code == 403
    mismatch = dict(push_body, deviceId="other-phone-install")
    assert api_client.post("/v1/sync/push", headers={**headers, "X-ZFQ-Device-Token": token}, json=mismatch).status_code == 403


def test_sync_endpoints_require_owner_approved_device_and_remain_release_disabled(api_client):
    setup = api_client.post(
        "/v1/security/bootstrap",
        headers={"X-Setup-Token": "one-time-test-setup-secret-with-32-byte-minimum"},
        json={"username": "sync_gate_owner", "password": "Sync-gate-owner-password-2026"},
    )
    assert setup.status_code == 200
    login = api_client.post("/v1/security/login", json={
        "username": "sync_gate_owner", "password": "Sync-gate-owner-password-2026"
    })
    owner_headers = {"Authorization": f"Bearer {login.json()['accessToken']}"}

    # No approval, wrong token, or a revoked device must never bypass the device boundary.
    pending = api_client.post("/v1/devices/request", headers=owner_headers, json={
        "deviceId": "gate-device-001", "displayName": "Gate Test", "appVersion": "0.25.0-phase4",
        "deviceToken": "C" * 43,
    })
    assert pending.status_code == 200
    pending_headers = {**owner_headers, "X-ZFQ-Device-Token": "C" * 43}
    payload = {"contractVersion": 3, "deviceId": "gate-device-001", "changes": []}
    assert api_client.post("/v1/sync/push", headers=pending_headers, json=payload).status_code == 403

    approved_headers = _authorize_test_device(
        api_client, owner_headers, "gate-device-002", "D" * 43
    )
    # The server-side release gate remains OFF even for an approved device.
    pushed = api_client.post("/v1/sync/push", headers=approved_headers, json={
        "contractVersion": 3, "deviceId": "gate-device-002", "changes": []
    })
    assert pushed.status_code == 503
    assert pushed.json()["detail"]["code"] == "RECORD_SYNC_DISABLED"

    pull = api_client.get(
        "/v1/sync/pull?cursor=0&limit=10&contractVersion=3&deviceId=gate-device-002",
        headers=approved_headers,
    )
    assert pull.status_code == 503
    snapshot = api_client.get(
        "/v1/sync/entity/player/player-1?deviceId=gate-device-002", headers=approved_headers
    )
    assert snapshot.status_code == 503

    # Revocation immediately removes authorization, independent of the release gate.
    revoked = api_client.post("/v1/devices/gate-device-002/revoke", headers=owner_headers)
    assert revoked.status_code == 200
    rejected = api_client.post("/v1/sync/push", headers=approved_headers, json={
        "contractVersion": 3, "deviceId": "gate-device-002", "changes": []
    })
    assert rejected.status_code == 403


def test_device_management_requires_owner_for_approval_and_listing(api_client):
    setup = api_client.post(
        "/v1/security/bootstrap",
        headers={"X-Setup-Token": "one-time-test-setup-secret-with-32-byte-minimum"},
        json={"username": "device_roles_owner", "password": "Device-roles-owner-password-2026"},
    )
    assert setup.status_code == 200
    owner_login = api_client.post("/v1/security/login", json={
        "username": "device_roles_owner", "password": "Device-roles-owner-password-2026"
    })
    owner_headers = {"Authorization": f"Bearer {owner_login.json()['accessToken']}"}
    created = api_client.post("/v1/security/admins", headers=owner_headers, json={
        "username": "device_editor", "password": "Device-editor-password-long-2026", "role": "results_editor"
    })
    assert created.status_code == 200
    editor_login = api_client.post("/v1/security/login", json={
        "username": "device_editor", "password": "Device-editor-password-long-2026"
    })
    editor_headers = {"Authorization": f"Bearer {editor_login.json()['accessToken']}"}
    requested = api_client.post("/v1/devices/request", headers=editor_headers, json={
        "deviceId": "role-device-001", "displayName": "Editor Device", "appVersion": "0.25.0-phase4",
        "deviceToken": "E" * 43,
    })
    assert requested.status_code == 200
    assert api_client.get("/v1/devices", headers=editor_headers).status_code == 403
    assert api_client.post("/v1/devices/role-device-001/approve", headers=editor_headers).status_code == 403
    assert api_client.get("/v1/devices/role-device-001/status", headers=editor_headers).status_code == 200
