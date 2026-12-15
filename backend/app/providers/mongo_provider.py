from typing import Any
from .base import SyncProvider, ProviderError


class MongoProvider(SyncProvider):
    name = "mongodb"

    def __init__(self, uri: str, database: str):
        self.uri = uri
        self.database_name = database
        self._client = None

    @property
    def configured(self) -> bool:
        return bool(self.uri)

    def _get_collection(self):
        if self._client is None:
            try:
                from pymongo import AsyncMongoClient
                self._client = AsyncMongoClient(self.uri, serverSelectionTimeoutMS=8000)
            except Exception as exc:
                raise ProviderError(f"MongoDB client initialization failed: {exc.__class__.__name__}") from exc
        return self._client, self._client[self.database_name]["sync_changes"]

    async def test_connection(self) -> None:
        try:
            client, _ = self._get_collection()
            await client.admin.command("ping")
        except Exception as exc:
            raise ProviderError(f"MongoDB connection failed: {exc.__class__.__name__}") from exc

    async def write_change(self, change: dict[str, Any]) -> None:
        try:
            _, collection = self._get_collection()
            document = dict(change)
            document["_id"] = change["changeId"]
            await collection.replace_one({"_id": change["changeId"]}, document, upsert=True)

            entity_collection = collection.database["entities"]
            entity_key = f"{change['entityType']}__{change['entityId']}"
            entity_snapshot = {
                "_id": entity_key,
                "entityType": change["entityType"],
                "entityId": change["entityId"],
                "version": change["version"],
                "deleted": change["operation"] == "DELETE",
                "payload": change["payload"],
                "updatedAtEpochMillis": change["createdAtEpochMillis"],
            }
            update_fields = {key: value for key, value in entity_snapshot.items() if key != "_id"}
            result = await entity_collection.update_one(
                {"_id": entity_key, "version": {"$lt": change["version"]}},
                {"$set": update_fields},
            )
            if result.matched_count == 0:
                try:
                    await entity_collection.insert_one(entity_snapshot)
                except Exception as exc:
                    # A duplicate means another delivery won the insert race; update only if newer.
                    from pymongo.errors import DuplicateKeyError
                    if not isinstance(exc, DuplicateKeyError):
                        raise
                    await entity_collection.update_one(
                        {"_id": entity_key, "version": {"$lt": change["version"]}},
                        {"$set": update_fields},
                    )
        except Exception as exc:
            raise ProviderError(f"MongoDB write failed: {exc.__class__.__name__}") from exc

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None
