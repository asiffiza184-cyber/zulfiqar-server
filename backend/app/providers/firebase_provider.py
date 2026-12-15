from typing import Any
import asyncio
import os

from .base import SyncProvider, ProviderError


class FirebaseProvider(SyncProvider):
    name = "firebase"

    def __init__(self, project_id: str, credentials_path: str = ""):
        self.project_id = project_id
        self.credentials_path = credentials_path
        self._db = None
        self._app = None

    @property
    def configured(self) -> bool:
        # Project ID is required. Credentials may come from ADC/workload identity.
        return bool(self.project_id)

    def _client(self):
        if self._db is not None:
            return self._db
        try:
            import firebase_admin
            from firebase_admin import credentials, firestore
            try:
                self._app = firebase_admin.get_app()
            except ValueError:
                cred = credentials.Certificate(self.credentials_path) if self.credentials_path else credentials.ApplicationDefault()
                self._app = firebase_admin.initialize_app(cred, {"projectId": self.project_id})
            self._db = firestore.client(app=self._app)
            return self._db
        except Exception as exc:
            raise ProviderError(f"Firebase initialization failed: {exc.__class__.__name__}") from exc

    async def test_connection(self) -> None:
        db = self._client()
        # Firestore Admin SDK calls are synchronous; move network work off the event loop.
        await asyncio.to_thread(lambda: list(db.collection("zfq_sync_changes").limit(1).stream()))

    async def write_change(self, change: dict[str, Any]) -> None:
        db = self._client()
        document = {
            "changeId": change["changeId"],
            "deviceId": change["deviceId"],
            "entityType": change["entityType"],
            "entityId": change["entityId"],
            "baseVersion": change["baseVersion"],
            "version": change["version"],
            "operation": change["operation"],
            "payload": change["payload"],
            "createdAtEpochMillis": change["createdAtEpochMillis"],
        }
        def write_documents():
            import hashlib
            from google.cloud.firestore_v1 import transactional
            entity_key = hashlib.sha256(f"{change['entityType']}:{change['entityId']}".encode("utf-8")).hexdigest()
            change_key = hashlib.sha256(change["changeId"].encode("utf-8")).hexdigest()
            entity_ref = db.collection("zfq_entities").document(entity_key)
            change_ref = db.collection("zfq_sync_changes").document(change_key)
            transaction = db.transaction()

            @transactional
            def apply_entity(txn):
                snapshot = entity_ref.get(transaction=txn)
                current_version = int(snapshot.get("version")) if snapshot.exists else 0
                if current_version < int(change["version"]):
                    txn.set(entity_ref, {
                        "entityType": change["entityType"],
                        "entityId": change["entityId"],
                        "version": change["version"],
                        "deleted": change["operation"] == "DELETE",
                        "payload": change["payload"],
                        "updatedAtEpochMillis": change["createdAtEpochMillis"],
                    })

            change_ref.set(document)
            apply_entity(transaction)

        await asyncio.to_thread(write_documents)
