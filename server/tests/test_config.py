"""The configuration names only free-tier models and reads the API key from .env."""

import pytest
from tizzai.config import FREE_TIER_MODELS, ConfigError, load_config


def write_env(tmp_path, text):
    env = tmp_path / ".env"
    env.write_text(text)
    return env


def test_the_api_key_is_read_from_the_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    config = load_config(write_env(tmp_path, "GEMINI_API_KEY=test-key-123\n"))
    assert config.api_key == "test-key-123"


def test_the_api_key_never_shows_in_the_config_repr(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    config = load_config(write_env(tmp_path, "GEMINI_API_KEY=test-key-123\n"))
    assert "test-key-123" not in repr(config)


def test_gemini_4_live_is_the_default_model(tmp_path, monkeypatch):
    monkeypatch.delenv("TIZZAI_MODEL", raising=False)
    config = load_config(write_env(tmp_path, "GEMINI_API_KEY=k\n"))
    assert config.model == "models/gemini-4-live"


def test_gemini_3_8_live_can_be_chosen_as_the_fallback(tmp_path, monkeypatch):
    monkeypatch.delenv("TIZZAI_MODEL", raising=False)
    config = load_config(
        write_env(tmp_path, "GEMINI_API_KEY=k\nTIZZAI_MODEL=models/gemini-3.8-live\n")
    )
    assert config.model == "models/gemini-3.8-live"


def test_a_model_outside_the_free_tier_is_refused(tmp_path, monkeypatch):
    monkeypatch.delenv("TIZZAI_MODEL", raising=False)
    env = write_env(tmp_path, "GEMINI_API_KEY=k\nTIZZAI_MODEL=models/gemini-2.5-pro\n")
    with pytest.raises(ConfigError, match="free tier"):
        load_config(env)


def test_only_live_models_on_the_free_tier_are_named():
    assert FREE_TIER_MODELS == ("models/gemini-4-live", "models/gemini-3.8-live")


def test_a_missing_api_key_is_refused(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ConfigError, match="GEMINI_API_KEY"):
        load_config(write_env(tmp_path, "\n"))


def test_sessions_are_traced_into_the_untracked_sessions_folder(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    config = load_config(write_env(tmp_path, "GEMINI_API_KEY=k\n"))
    assert config.trace_dir.name == "sessions"
    assert (config.trace_dir.parent / ".gitignore").read_text().count("\nsessions/\n") == 1
