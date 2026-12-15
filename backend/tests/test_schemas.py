import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.schemas import DATA_CONTRACT_VERSION, ENTITY_PAYLOAD_MODELS, SyncChangeIn, SyncPushRequest


def payload_for(entity_type: str):
    if entity_type == "player":
        return {
            "displayName": "ALI GAMER", "freeFireUid": "1234567890",
            "mobileNumber": "+923001234567", "archived": False,
            "archivedAt": None, "createdAt": 1765000000000, "updatedAt": 1765000000000,
        }
    if entity_type == "record":
        return {
            "recordName": "Record 001", "displayId": "ZFQ-260101-ABCD",
            "status": "ACTIVE", "createdAt": 1765000000000, "updatedAt": 1765000000000,
            "killsWeight": 50, "damageWeight": 30, "survivalWeight": 20, "scoringVersion": 1,
            "finalizedAt": None, "archivedAt": None, "statusBeforeArchive": None,
            "reopenedAt": None, "reopenReason": None,
        }
    if entity_type == "match_stat":
        return {
            "playerId": "player-001", "recordId": "record-001", "slotNumber": 1,
            "scoringVersion": 1, "kills": 7, "damage": 1200, "survivalSeconds": 800, "booyah": False,
            "assignedAt": 1765000000000, "updatedAt": 1765000001000,
            "statsUpdatedAt": 1765000001000, "playerNameSnapshot": "ALI GAMER",
            "freeFireUidSnapshot": "1234567890",
        }
    if entity_type == "slot_history":
        return {
            "recordId": "record-001", "slotNumber": 1,
            "previousPlayerId": None, "newPlayerId": "player-001",
            "changedAt": 1765000000000,
        }
    if entity_type == "scoring_rule":
        return {"killsWeight": 50, "damageWeight": 30, "survivalWeight": 20, "updatedAt": 1765000000000}
    raise AssertionError(entity_type)


def make_change(entity_type="match_stat", **overrides):
    entity_id = "record-001:1" if entity_type == "match_stat" else "entity-001"
    data = {
        "changeId": "change-000001", "deviceId": "admin-phone-1",
        "entityType": entity_type, "entityId": entity_id,
        "baseVersion": 0, "version": 1, "operation": "UPSERT",
        "payload": payload_for(entity_type), "createdAtEpochMillis": 1765000000000,
    }
    data.update(overrides)
    return data


def test_contract_version_is_v3():
    assert DATA_CONTRACT_VERSION == 3


def test_all_android_entities_are_supported():
    for entity in ("player", "record", "match_stat", "slot_history", "scoring_rule"):
        change = SyncChangeIn.model_validate(make_change(entity))
        assert change.entityType == entity



def test_current_scoring_record_requires_fixed_compatibility_weights():
    payload = payload_for("record") | {"scoringVersion": 2, "killsWeight": 50}
    with pytest.raises(ValidationError):
        SyncChangeIn.model_validate(make_change("record", payload=payload))
    payload = payload_for("record") | {"scoringVersion": 2, "killsWeight": 100, "damageWeight": 0, "survivalWeight": 0}
    change = SyncChangeIn.model_validate(make_change("record", payload=payload))
    assert change.payload["scoringVersion"] == 2


def test_elimination_number_is_range_checked_and_booyah_is_winner_only():
    payload = payload_for("match_stat") | {"scoringVersion": 2, "damage": None, "survivalSeconds": None, "eliminationNumber": 49}
    with pytest.raises(ValidationError):
        SyncChangeIn.model_validate(make_change("match_stat", payload=payload))
    payload = payload_for("match_stat") | {"scoringVersion": 2, "damage": None, "survivalSeconds": None, "eliminationNumber": 2, "booyah": True}
    with pytest.raises(ValidationError):
        SyncChangeIn.model_validate(make_change("match_stat", payload=payload))
    payload = payload_for("match_stat") | {"scoringVersion": 2, "damage": None, "survivalSeconds": None, "eliminationNumber": 1, "booyah": True}
    change = SyncChangeIn.model_validate(make_change("match_stat", payload=payload))
    assert change.payload["eliminationNumber"] == 1


def test_current_match_stats_reject_legacy_metrics_and_historical_stats_reject_elimination_numbers():
    current = payload_for("match_stat") | {"scoringVersion": 2, "damage": None, "survivalSeconds": None, "eliminationNumber": 1, "booyah": True}
    SyncChangeIn.model_validate(make_change("match_stat", payload=current))
    contaminated = current | {"damage": 2500}
    with pytest.raises(ValidationError):
        SyncChangeIn.model_validate(make_change("match_stat", payload=contaminated))
    historical_with_new_field = payload_for("match_stat") | {"eliminationNumber": 1}
    with pytest.raises(ValidationError):
        SyncChangeIn.model_validate(make_change("match_stat", payload=historical_with_new_field))

def test_sync_push_requires_matching_contract_version():
    change = make_change()
    valid = SyncPushRequest.model_validate({"contractVersion": 3, "deviceId": change["deviceId"], "changes": [change]})
    assert valid.contractVersion == 3
    with pytest.raises(ValidationError):
        SyncPushRequest.model_validate({"contractVersion": 1, "deviceId": change["deviceId"], "changes": [change]})


def test_version_must_increment_by_one():
    with pytest.raises(ValidationError):
        SyncChangeIn.model_validate(make_change(baseVersion=4, version=8))


def test_financial_payload_fields_are_rejected():
    payload = payload_for("player") | {"contributionAmount": 25.0, "prizePayout": 10}
    with pytest.raises(ValidationError):
        SyncChangeIn.model_validate(make_change("player", payload=payload))


def test_unknown_entity_is_rejected():
    with pytest.raises(ValidationError):
        SyncChangeIn.model_validate(make_change(entityType="payout"))


def test_device_mismatch_in_batch_is_rejected():
    item = make_change()
    item["deviceId"] = "other-device"
    with pytest.raises(ValidationError):
        SyncPushRequest.model_validate({"contractVersion": 3, "deviceId": "admin-phone-1", "changes": [item]})


def test_duplicate_change_id_in_batch_is_rejected():
    item = make_change()
    with pytest.raises(ValidationError):
        SyncPushRequest.model_validate({"contractVersion": 3, "deviceId": "admin-phone-1", "changes": [item, item]})


def test_hard_delete_is_not_supported_archives_are_upserts():
    with pytest.raises(ValidationError):
        SyncChangeIn.model_validate(make_change(operation="DELETE"))


@pytest.mark.parametrize("status,extra,valid", [
    ("ACTIVE", {}, True),
    ("FINALIZED", {"finalizedAt": 1765000000000}, True),
    ("ARCHIVED", {"archivedAt": 1765000000000, "statusBeforeArchive": "ACTIVE"}, True),
    ("active", {}, False),
    ("ARCHIVED", {}, False),
])
def test_record_lifecycle_contract(status, extra, valid):
    payload = payload_for("record") | {"status": status} | extra
    try:
        SyncChangeIn.model_validate(make_change("record", payload=payload))
        outcome = True
    except ValidationError:
        outcome = False
    assert outcome is valid


def test_reopened_record_preserves_reopen_metadata():
    payload = payload_for("record") | {
        "status": "ACTIVE", "finalizedAt": 1765000000000,
        "reopenedAt": 1765000005000, "reopenReason": "Corrected player statistics",
    }
    change = SyncChangeIn.model_validate(make_change("record", payload=payload))
    assert change.payload["reopenReason"] == "Corrected player statistics"


def test_match_stat_entity_id_must_match_record_and_slot():
    with pytest.raises(ValidationError):
        SyncChangeIn.model_validate(make_change("match_stat", entityId="record-001:2"))


def test_match_stat_enforces_app_limits_and_snapshots():
    payload = payload_for("match_stat") | {"damage": 1_000_000}
    with pytest.raises(ValidationError):
        SyncChangeIn.model_validate(make_change("match_stat", payload=payload))
    payload = payload_for("match_stat") | {"playerNameSnapshot": None, "freeFireUidSnapshot": None}
    change = SyncChangeIn.model_validate(make_change("match_stat", payload=payload))
    assert change.payload["playerNameSnapshot"] is None


def test_empty_slot_cannot_carry_player_identity_snapshot():
    payload = payload_for("match_stat") | {"playerId": None}
    with pytest.raises(ValidationError):
        SyncChangeIn.model_validate(make_change("match_stat", payload=payload))


def test_slot_history_rejects_noop_identity_change():
    payload = payload_for("slot_history") | {"previousPlayerId": "player-001", "newPlayerId": "player-001"}
    with pytest.raises(ValidationError):
        SyncChangeIn.model_validate(make_change("slot_history", payload=payload))


def test_scoring_weights_must_total_100():
    payload = payload_for("scoring_rule") | {"killsWeight": 70}
    with pytest.raises(ValidationError):
        SyncChangeIn.model_validate(make_change("scoring_rule", payload=payload))


def _without_schema_annotations(value):
    """Normalize generated Pydantic JSON Schema against the checked-in contract."""
    if isinstance(value, dict):
        ignored = {"$schema", "$id", "title", "description"}
        return {key: _without_schema_annotations(item) for key, item in sorted(value.items()) if key not in ignored}
    if isinstance(value, list):
        return [_without_schema_annotations(item) for item in value]
    return value


def test_checked_in_json_schema_matches_every_pydantic_entity_field_and_constraint():
    contract_path = Path(__file__).resolve().parents[1] / "contracts" / "data-contract-v3.schema.json"
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    assert contract["contractVersion"] == DATA_CONTRACT_VERSION
    for entity_name, model in ENTITY_PAYLOAD_MODELS.items():
        machine_schema = contract["$defs"][f"{entity_name}Payload"]
        generated_schema = model.model_json_schema()
        assert _without_schema_annotations(machine_schema) == _without_schema_annotations(generated_schema), entity_name


def test_reopen_timestamp_and_reason_must_be_paired():
    payload = payload_for("record") | {"reopenedAt": 1765000005000, "reopenReason": None}
    with pytest.raises(ValidationError):
        SyncChangeIn.model_validate(make_change("record", payload=payload))


def test_archived_player_requires_archived_timestamp():
    payload = payload_for("player") | {"archived": True, "archivedAt": None}
    with pytest.raises(ValidationError):
        SyncChangeIn.model_validate(make_change("player", payload=payload))


def test_empty_slot_cannot_carry_identity_snapshots():
    payload = payload_for("match_stat") | {
        "playerId": None,
        "playerNameSnapshot": "ALI GAMER",
        "freeFireUidSnapshot": "1234567890",
    }
    with pytest.raises(ValidationError):
        SyncChangeIn.model_validate(make_change("match_stat", payload=payload))
