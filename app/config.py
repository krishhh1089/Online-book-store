"""Application settings loaded from environment variables."""

from functools import lru_cache
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Configuration sourced from environment variables or a local .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = f"sqlite:///{(BASE_DIR / 'books_nepal.db').as_posix()}"
    secret_key: str = "dev-only-insecure-secret-change-in-production"
    admin_username: str = "admin"
    admin_password_hash: str = ""
    low_stock_threshold: int = 5
    upi_id: str = "templesbooks@upi"
    upi_payee_name: str = "Himalayan Temple Books"
    upload_dir: str = str(BASE_DIR / "app" / "static" / "uploads")
    environment: str = "development"
    session_cookie_name: str = "htb_session"
    session_max_age_seconds: int = 60 * 60 * 24 * 7  # 7 days

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def is_production(self) -> bool:
        return self.environment.lower() == "production"


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
