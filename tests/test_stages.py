"""Stage-level behaviour that does not depend on data."""

from secdelta import stages
from secdelta.config import AppSettings, EmbeddingSettings, OptionalSecrets, PathSettings


def test_detect_runs_without_labels_when_no_api_key_is_set(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(stages, "load_optional_secrets", lambda: OptionalSecrets.model_construct())
    settings = AppSettings(
        paths=PathSettings(bronze_dir=tmp_path / "bronze", warehouse=tmp_path / "wh.duckdb"),
        embeddings=EmbeddingSettings(backend="hashing"),
    )
    assert settings.llm.enabled
    summary = stages.detect(settings)
    assert summary.units_sent_to_llm == 0
    assert "ANTHROPIC_API_KEY is not set" in caplog.text
