"""Strict, versioned data contract shared by the Android app and sync gateway.

Contract v3 represents complete UPSERT snapshots of the Room entities. The
application archives entities instead of hard-deleting them, so DELETE is not
part of this contract.
"""
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator, model_validator

DATA_CONTRACT_VERSION = 3


class PayloadModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class PlayerPayload(PayloadModel):
    displayName: StrictStr = Field(min_length=2, max_length=60)
    freeFireUid: StrictStr = Field(pattern=r"^[0-9]{5,20}$")
    mobileNumber: StrictStr = Field(pattern=r"^\+?[0-9]{7,15}$")
    archived: StrictBool
    archivedAt: StrictInt | None
    createdAt: StrictInt = Field(gt=0)
    updatedAt: StrictInt = Field(gt=0)

    @model_validator(mode="after")
    def archive_timestamp_matches_state(self):
        if self.archived and (self.archivedAt is None or self.archivedAt <= 0):
            raise ValueError("archived players require a positive archivedAt")
        if not self.archived and self.archivedAt is not None:
            raise ValueError("active players must have archivedAt=null")
        return self


class RecordPayload(PayloadModel):
    recordName: StrictStr = Field(min_length=2, max_length=48)
    displayId: StrictStr = Field(min_length=3, max_length=64)
    status: Literal["ACTIVE", "FINALIZED", "ARCHIVED"]
    createdAt: StrictInt = Field(gt=0)
    updatedAt: StrictInt = Field(gt=0)
    killsWeight: StrictInt = Field(ge=0, le=100)
    damageWeight: StrictInt = Field(ge=0, le=100)
    survivalWeight: StrictInt = Field(ge=0, le=100)
    scoringVersion: StrictInt = Field(ge=1, le=2)
    finalizedAt: StrictInt | None
    archivedAt: StrictInt | None
    statusBeforeArchive: Literal["ACTIVE", "FINALIZED"] | None
    reopenedAt: StrictInt | None
    reopenReason: StrictStr | None = Field(min_length=5, max_length=240)

    @model_validator(mode="after")
    def validate_lifecycle_and_weights(self):
        if self.killsWeight + self.damageWeight + self.survivalWeight != 100:
            raise ValueError("legacy weight snapshot must total 100")
        if self.scoringVersion == 2 and (self.killsWeight, self.damageWeight, self.survivalWeight) != (100, 0, 0):
            raise ValueError("current scoring records must carry the fixed compatibility weight snapshot")
        if self.status == "FINALIZED" and (self.finalizedAt is None or self.finalizedAt <= 0):
            raise ValueError("finalized records require a positive finalizedAt")
        if self.status == "ARCHIVED":
            if self.archivedAt is None or self.archivedAt <= 0:
                raise ValueError("archived records require a positive archivedAt")
            if self.statusBeforeArchive not in {"ACTIVE", "FINALIZED"}:
                raise ValueError("archived records require statusBeforeArchive")
            if self.statusBeforeArchive == "FINALIZED" and (self.finalizedAt is None or self.finalizedAt <= 0):
                raise ValueError("records archived from FINALIZED require finalizedAt")
        elif self.archivedAt is not None or self.statusBeforeArchive is not None:
            raise ValueError("non-archived records must clear archive metadata")
        if (self.reopenedAt is None) != (self.reopenReason is None):
            raise ValueError("reopenedAt and reopenReason must either both be set or both be null")
        if self.reopenedAt is not None and self.reopenedAt <= 0:
            raise ValueError("reopenedAt must be positive")
        return self


class MatchStatPayload(PayloadModel):
    playerId: StrictStr | None
    recordId: StrictStr = Field(min_length=1, max_length=120)
    slotNumber: StrictInt = Field(ge=1, le=48)
    scoringVersion: StrictInt = Field(ge=1, le=2)
    kills: StrictInt | None = Field(ge=0, le=999)
    damage: StrictInt | None = Field(ge=0, le=999_999)
    survivalSeconds: StrictInt | None = Field(default=None, ge=0, le=86_400)
    eliminationNumber: StrictInt | None = Field(default=None, ge=1, le=48)
    booyah: StrictBool | None
    assignedAt: StrictInt | None
    updatedAt: StrictInt = Field(gt=0)
    statsUpdatedAt: StrictInt | None
    playerNameSnapshot: StrictStr | None = Field(min_length=2, max_length=60)
    freeFireUidSnapshot: StrictStr | None = Field(pattern=r"^[0-9]{5,20}$")

    @model_validator(mode="after")
    def validate_player_snapshot(self):
        if self.playerId is None and (self.playerNameSnapshot is not None or self.freeFireUidSnapshot is not None):
            raise ValueError("empty player slots must not contain identity snapshots")
        if self.assignedAt is not None and self.assignedAt <= 0:
            raise ValueError("assignedAt must be positive")
        if self.statsUpdatedAt is not None and self.statsUpdatedAt <= 0:
            raise ValueError("statsUpdatedAt must be positive")
        if self.scoringVersion == 2:
            if self.damage is not None or self.survivalSeconds is not None:
                raise ValueError("current scoring records cannot carry retired metric values")
            if self.booyah is True and self.eliminationNumber != 1:
                raise ValueError("Booyah can only be assigned to elimination number 1")
        elif self.eliminationNumber is not None:
            raise ValueError("historical scoring records cannot carry elimination numbers")
        return self


class SlotHistoryPayload(PayloadModel):
    recordId: StrictStr = Field(min_length=1, max_length=120)
    slotNumber: StrictInt = Field(ge=1, le=48)
    previousPlayerId: StrictStr | None
    newPlayerId: StrictStr | None
    changedAt: StrictInt = Field(gt=0)

    @model_validator(mode="after")
    def require_actual_change(self):
        if self.previousPlayerId == self.newPlayerId:
            raise ValueError("slot history must represent an actual player change")
        return self


class ScoringRulePayload(PayloadModel):
    killsWeight: StrictInt = Field(ge=0, le=100)
    damageWeight: StrictInt = Field(ge=0, le=100)
    survivalWeight: StrictInt = Field(ge=0, le=100)
    updatedAt: StrictInt = Field(gt=0)

    @model_validator(mode="after")
    def weights_total_one_hundred(self):
        if self.killsWeight + self.damageWeight + self.survivalWeight != 100:
            raise ValueError("scoring weights must total 100")
        return self


ENTITY_PAYLOAD_MODELS: dict[str, type[PayloadModel]] = {
    "player": PlayerPayload,
    "record": RecordPayload,
    "slot_history": SlotHistoryPayload,
    "match_stat": MatchStatPayload,
    "scoring_rule": ScoringRulePayload,
}
ENTITY_FIELDS: dict[str, set[str]] = {
    entity: set(model.model_fields.keys()) for entity, model in ENTITY_PAYLOAD_MODELS.items()
}


class SyncChangeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    changeId: str = Field(min_length=8, max_length=80)
    deviceId: str = Field(min_length=1, max_length=120)
    entityType: str
    entityId: str = Field(min_length=1, max_length=120)
    baseVersion: int = Field(ge=0)
    version: int = Field(gt=0)
    # The app uses archive/restore lifecycle states; hard DELETE is unsupported.
    operation: Literal["UPSERT"]
    payload: dict[str, Any]
    createdAtEpochMillis: int = Field(gt=0)

    @field_validator("entityType")
    @classmethod
    def known_entity(cls, value: str) -> str:
        if value not in ENTITY_PAYLOAD_MODELS:
            raise ValueError("Unsupported entity type")
        return value

    @model_validator(mode="after")
    def validate_change(self):
        if self.version != self.baseVersion + 1:
            raise ValueError("version must equal baseVersion + 1")
        payload_model = ENTITY_PAYLOAD_MODELS[self.entityType].model_validate(self.payload)
        normalized_payload = payload_model.model_dump(mode="json", exclude_none=False)
        if self.entityType == "match_stat":
            expected_id = f"{normalized_payload['recordId']}:{normalized_payload['slotNumber']}"
            if self.entityId != expected_id:
                raise ValueError("match_stat entityId must be '<recordId>:<slotNumber>'")
        self.payload = normalized_payload
        return self


class SyncPushRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contractVersion: Literal[DATA_CONTRACT_VERSION]
    deviceId: str = Field(min_length=1, max_length=120)
    changes: list[SyncChangeIn] = Field(max_length=200)

    @model_validator(mode="after")
    def matching_device(self):
        if any(change.deviceId != self.deviceId for change in self.changes):
            raise ValueError("Every change must belong to the request deviceId")
        if len({change.changeId for change in self.changes}) != len(self.changes):
            raise ValueError("Duplicate changeId in batch")
        return self
