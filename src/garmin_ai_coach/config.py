"""Environment configuration, independent of athlete-specific settings."""

from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="COACH_", env_file=".env", extra="ignore")
    data_dir: Path = Path("data")
    timezone: str = "UTC"
    max_import_bytes: int = Field(50 * 1024 * 1024, ge=1024, le=512 * 1024 * 1024)
    max_import_rows: int = Field(200_000, ge=1, le=2_000_000)
    garmin_enabled: bool = False
    garmin_personal_api_key: SecretStr | None = None
    garmin_region: Literal["com", "cn"] = "com"
    garmin_request_interval_seconds: float = Field(2, ge=1)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "WARNING"

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        ZoneInfo(value)
        return value

    @property
    def database_path(self) -> Path:
        return self.data_dir / "coach.sqlite3"
