"""Load pipeline settings from config/settings.yaml and secrets from .env.

Everything is validated with Pydantic at startup, so a typo in the config fails
immediately with a clear message instead of halfway through a run.
"""

from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_CONFIG_PATH = Path("config/settings.yaml")


class RetrySettings(BaseModel):
    max_attempts: int = Field(5, ge=1)
    backoff_initial_seconds: float = Field(1.0, gt=0)
    backoff_max_seconds: float = Field(60.0, gt=0)


class SecSettings(BaseModel):
    data_base_url: str = "https://data.sec.gov"
    archives_base_url: str = "https://www.sec.gov"
    max_requests_per_second: float = Field(8.0, gt=0, le=10)
    burst_capacity: float = Field(1.0, ge=1)
    timeout_seconds: float = Field(30.0, gt=0)
    retry: RetrySettings = RetrySettings()


class IngestSettings(BaseModel):
    universe_file: Path = Path("config/companies.csv")
    forms: list[str] = ["10-K"]
    amendment_forms: list[str] = ["10-K/A"]
    years_back: int = Field(5, ge=1)


class PathSettings(BaseModel):
    bronze_dir: Path = Path("data/bronze")
    warehouse: Path = Path("data/warehouse.duckdb")


class AppSettings(BaseModel):
    sec: SecSettings = SecSettings()
    ingest: IngestSettings = IngestSettings()
    paths: PathSettings = PathSettings()


class Secrets(BaseSettings):
    """Values read from environment variables or the .env file."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    sec_user_agent: str

    @field_validator("sec_user_agent")
    @classmethod
    def _must_look_like_name_and_email(cls, value: str) -> str:
        return validate_user_agent(value)


def validate_user_agent(value: str) -> str:
    """SEC asks for a descriptive User-Agent with a contact email; refuse anything else."""
    value = value.strip()
    if not value or "@" not in value or "example.com" in value:
        raise ValueError(
            "SEC_USER_AGENT must be your name and a real contact email, "
            "e.g. 'Jane Doe jane@university.edu'. Set it in .env (see .env.example)."
        )
    return value


def load_settings(path: Path = DEFAULT_CONFIG_PATH) -> AppSettings:
    with path.open(encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    return AppSettings.model_validate(raw)


def load_secrets() -> Secrets:
    return Secrets()  # type: ignore[call-arg]  # values come from env/.env
