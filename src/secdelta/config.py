"""Load pipeline settings from config/settings.yaml and secrets from .env.

Everything is validated with Pydantic at startup, so a typo in the config fails
immediately with a clear message instead of halfway through a run.
"""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator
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
    exhibit13_tickers: list[str] = []


class PathSettings(BaseModel):
    bronze_dir: Path = Path("data/bronze")
    warehouse: Path = Path("data/warehouse.duckdb")


class ParseSettings(BaseModel):
    parser_version: str = "1.0"
    workers: int = Field(1, ge=1)
    sections: list[Literal["1A", "3", "7", "9A"]] = ["1A"]
    min_section_chars: int = Field(2000, ge=0)
    max_heading_chars: int = Field(400, gt=0)
    min_headings_for_unit_split: int = Field(3, ge=1)
    min_paragraph_chars: int = Field(40, ge=0)


class EmbeddingSettings(BaseModel):
    backend: Literal["sentence_transformers", "hashing"] = "sentence_transformers"
    model_name: str = "sentence-transformers/all-MiniLM-L6-v2"
    hashing_dim: int = Field(4096, gt=0)


class AlignmentSettings(BaseModel):
    unchanged_threshold: float = Field(0.97, gt=0, le=1)
    modified_threshold: float = Field(0.70, gt=0, le=1)
    unchanged_min_fuzzy: float = Field(0.95, ge=0, le=1)
    unchanged_max_edit_words: int = Field(7, ge=0)
    name_aliases: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _ordered(self) -> "AlignmentSettings":
        if self.modified_threshold >= self.unchanged_threshold:
            raise ValueError("modified_threshold must be below unchanged_threshold")
        return self


class LLMSettings(BaseModel):
    enabled: bool = True
    provider: Literal["anthropic"] = "anthropic"
    model: str = "claude-opus-5-5"
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    max_tokens: int = Field(2048, gt=0)
    max_units_per_filing: int = Field(150, ge=0)
    prompt_version: str = "classify_change_v1"
    price_input_per_mtok: float = Field(4.0, ge=0)
    price_output_per_mtok: float = Field(20.0, ge=0)


class FinancialSettings(BaseModel):
    anomaly_z: float = Field(2.0, gt=0)
    min_history_points: int = Field(3, ge=2)
    min_sector_peers: int = Field(3, ge=2)


class EventSettings(BaseModel):
    rules_file: Path = Path("config/event_rules.yaml")


class AlertSettings(BaseModel):
    rules_file: Path = Path("config/alert_rules.yaml")
    watchlist: list[str] = []
    digest_dir: Path = Path("data/digests")
    digest_min_materiality: Literal["high", "medium", "low"] = "high"


class AppSettings(BaseModel):
    sec: SecSettings = SecSettings()
    ingest: IngestSettings = IngestSettings()
    paths: PathSettings = PathSettings()
    parse: ParseSettings = ParseSettings()
    embeddings: EmbeddingSettings = EmbeddingSettings()
    alignment: AlignmentSettings = AlignmentSettings()
    llm: LLMSettings = LLMSettings()
    financials: FinancialSettings = FinancialSettings()
    events: EventSettings = EventSettings()
    alerts: AlertSettings = AlertSettings()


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


class OptionalSecrets(BaseSettings):
    """Secrets that only some stages need. Missing values are allowed here; the stage
    that needs one raises a clear error if it is absent."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    anthropic_api_key: str | None = None
    slack_webhook_url: str | None = None


def load_optional_secrets() -> OptionalSecrets:
    return OptionalSecrets()
