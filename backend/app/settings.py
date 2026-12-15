from dataclasses import dataclass, field
import os


def _csv_env(name: str, default: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in os.getenv(name, default).split(",") if part.strip())


@dataclass(frozen=True)
class Settings:
    # Read environment at instance creation time, not module import time.
    database_path: str = field(default_factory=lambda: os.getenv("SYNC_GATEWAY_DB", "./data/sync_gateway.sqlite3"))
    page_max: int = field(default_factory=lambda: int(os.getenv("SYNC_PAGE_MAX", "500")))
    firebase_project_id: str = field(default_factory=lambda: os.getenv("FIREBASE_PROJECT_ID", ""))
    google_application_credentials: str = field(default_factory=lambda: os.getenv("GOOGLE_APPLICATION_CREDENTIALS", ""))
    mongodb_uri: str = field(default_factory=lambda: os.getenv("MONGODB_URI", ""))
    mongodb_database: str = field(default_factory=lambda: os.getenv("MONGODB_DATABASE", "zulfiqar_sync"))
    postgres_dsn: str = field(default_factory=lambda: os.getenv("POSTGRES_DSN", ""))
    require_https: bool = field(default_factory=lambda: os.getenv("REQUIRE_HTTPS", "true").strip().lower() in {"1", "true", "yes", "on"})
    allow_insecure_loopback: bool = field(default_factory=lambda: os.getenv("ALLOW_INSECURE_LOOPBACK", "false").strip().lower() in {"1", "true", "yes", "on"})
    server_host: str = field(default_factory=lambda: os.getenv("SERVER_HOST", "127.0.0.1").strip())
    security_database_path: str = field(default_factory=lambda: os.getenv("ADMIN_SECURITY_DB", "./data/admin_security.sqlite3"))
    security_setup_token: str = field(default_factory=lambda: os.getenv("ZULFIQAR_SETUP_TOKEN", ""))
    security_jwt_secret: str = field(default_factory=lambda: os.getenv("SECURITY_JWT_SECRET", ""))
    allowed_hosts: tuple[str, ...] = field(default_factory=lambda: _csv_env("ALLOWED_HOSTS", "localhost,127.0.0.1"))
    trusted_proxy_ips: tuple[str, ...] = field(default_factory=lambda: _csv_env("TRUSTED_PROXY_IPS", "127.0.0.1"))
    environment: str = field(default_factory=lambda: os.getenv("ZFQ_ENVIRONMENT", "local").strip().lower())

    @property
    def firebase_configured(self) -> bool:
        return bool(self.firebase_project_id)

    @property
    def mongodb_configured(self) -> bool:
        return bool(self.mongodb_uri)

    @property
    def postgresql_configured(self) -> bool:
        return bool(self.postgres_dsn)
