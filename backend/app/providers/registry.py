from .base import SyncProvider
from .firebase_provider import FirebaseProvider
from .mongo_provider import MongoProvider
from .postgres_provider import PostgresProvider
from ..settings import Settings


class ProviderRegistry:
    def __init__(self, settings: Settings):
        self.providers: dict[str, SyncProvider] = {
            "firebase": FirebaseProvider(settings.firebase_project_id, settings.google_application_credentials),
            "mongodb": MongoProvider(settings.mongodb_uri, settings.mongodb_database),
            "postgresql": PostgresProvider(settings.postgres_dsn),
        }

    def get(self, name: str) -> SyncProvider:
        if name not in self.providers:
            raise KeyError("Unknown provider")
        return self.providers[name]

    async def close(self) -> None:
        for provider in self.providers.values():
            await provider.close()
