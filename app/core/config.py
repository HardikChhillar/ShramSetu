from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: Literal["development", "test", "production"] = "production"
    database_url: str
    # Per web process, and also the number of its requests that work at the same time.
    # Keep processes x connections, plus about 20 for the jobs, below max_connections (100).
    db_connections: int = Field(default=10, ge=1)
    redis_url: str = "redis://localhost:6379/0"
    secret_key: SecretStr = Field(min_length=32)
    # "fake" keeps messages in Redis for the developer inbox. Launch needs a real provider.
    sms_provider: Literal["fake"] = "fake"
    # Protects the SMS bill: codes sent per hour to numbers we do not know yet.
    new_number_sms_per_hour: int = 1000
    storage_dir: str = "var/files"
    # Two files from scripts/get_models.py, for attendance by face.
    face_models_dir: str = "models"
    sample_data_enabled: bool = False

    @model_validator(mode="after")
    def safe_production(self) -> Self:
        if self.app_env == "production" and self.sample_data_enabled:
            raise ValueError("SAMPLE_DATA_ENABLED must be off in production")
        if self.app_env == "production" and self.sms_provider == "fake":
            raise ValueError("SMS_PROVIDER must be a real provider in production")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
