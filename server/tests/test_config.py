"""The configuration names only free-tier models and reads the API key from .env."""

import dataclasses

import pytest
from tizzai.config import (
    DEFAULT_END_OF_TURN,
    FREE_TIER_MODELS,
    REPO_ROOT,
    ConfigError,
    EndOfTurn,
    load_config,
)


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


def test_private_lessons_are_read_from_the_configured_folder(tmp_path, monkeypatch):
    monkeypatch.delenv("TIZZAI_PRIVATE_LESSONS", raising=False)
    private = tmp_path / "private-lessons"
    private.mkdir()
    config = load_config(
        write_env(tmp_path, f"GEMINI_API_KEY=k\nTIZZAI_PRIVATE_LESSONS={private}\n")
    )
    assert config.private_lessons == private.resolve()


def test_without_a_private_folder_only_public_lessons_are_read(tmp_path, monkeypatch):
    monkeypatch.delenv("TIZZAI_PRIVATE_LESSONS", raising=False)
    config = load_config(write_env(tmp_path, "GEMINI_API_KEY=k\n"))
    assert config.private_lessons is None
    assert config.public_lessons == REPO_ROOT / "lessons"


@pytest.mark.parametrize("inside", ["lessons-private", "lessons", ".", "server/../lessons-private"])
def test_a_private_lessons_folder_inside_the_repository_is_refused(tmp_path, monkeypatch, inside):
    monkeypatch.delenv("TIZZAI_PRIVATE_LESSONS", raising=False)
    env = write_env(tmp_path, f"GEMINI_API_KEY=k\nTIZZAI_PRIVATE_LESSONS={REPO_ROOT / inside}\n")
    with pytest.raises(ConfigError, match="outside the repository"):
        load_config(env)


def test_a_link_from_outside_into_the_repository_is_refused(tmp_path, monkeypatch):
    monkeypatch.delenv("TIZZAI_PRIVATE_LESSONS", raising=False)
    link = tmp_path / "looks-outside"
    link.symlink_to(REPO_ROOT / "lessons")
    env = write_env(tmp_path, f"GEMINI_API_KEY=k\nTIZZAI_PRIVATE_LESSONS={link}\n")
    with pytest.raises(ConfigError, match="outside the repository"):
        load_config(env)


def test_a_private_lessons_folder_that_does_not_exist_is_refused(tmp_path, monkeypatch):
    monkeypatch.delenv("TIZZAI_PRIVATE_LESSONS", raising=False)
    env = write_env(tmp_path, f"GEMINI_API_KEY=k\nTIZZAI_PRIVATE_LESSONS={tmp_path / 'nope'}\n")
    with pytest.raises(ConfigError, match="not a folder"):
        load_config(env)


def test_the_walking_skeleton_lesson_is_the_default_lesson(tmp_path, monkeypatch):
    monkeypatch.delenv("TIZZAI_LESSON", raising=False)
    config = load_config(write_env(tmp_path, "GEMINI_API_KEY=k\n"))
    assert config.default_lesson == "juez-en-dos-trazos"


def test_gemini_ends_the_learners_turn_after_300_ms_of_silence_by_default(tmp_path, monkeypatch):
    for name in ("TIZZAI_VAD_SILENCE_MS", "TIZZAI_VAD_END_SENSITIVITY"):
        monkeypatch.delenv(name, raising=False)
    config = load_config(write_env(tmp_path, "GEMINI_API_KEY=k\n"))
    assert config.end_of_turn == DEFAULT_END_OF_TURN == EndOfTurn(silence_ms=300)


def test_how_gemini_hears_the_end_of_the_learners_turn_can_be_set(tmp_path, monkeypatch):
    for name in ("TIZZAI_VAD_SILENCE_MS", "TIZZAI_VAD_END_SENSITIVITY"):
        monkeypatch.delenv(name, raising=False)
    env = "GEMINI_API_KEY=k\nTIZZAI_VAD_SILENCE_MS=300\nTIZZAI_VAD_END_SENSITIVITY=high\n"
    config = load_config(write_env(tmp_path, env))
    assert config.end_of_turn == EndOfTurn(silence_ms=300, sensitivity="high")


@pytest.mark.parametrize(
    "line",
    ["TIZZAI_VAD_SILENCE_MS=soon", "TIZZAI_VAD_SILENCE_MS=-5", "TIZZAI_VAD_END_SENSITIVITY=max"],
)
def test_a_bad_end_of_turn_setting_is_refused(tmp_path, monkeypatch, line):
    for name in ("TIZZAI_VAD_SILENCE_MS", "TIZZAI_VAD_END_SENSITIVITY"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ConfigError, match="TIZZAI_VAD"):
        load_config(write_env(tmp_path, f"GEMINI_API_KEY=k\n{line}\n"))


def test_the_end_of_turn_setting_reaches_gemini_live(tmp_path):
    from google.genai.types import EndSensitivity
    from tizzai.gemini import gemini_live
    from tizzai.lesson import load_lesson
    from tizzai.session import Session

    config = load_config(write_env(tmp_path, "GEMINI_API_KEY=k\n"))
    config = dataclasses.replace(config, end_of_turn=EndOfTurn(silence_ms=300, sensitivity="low"))
    lesson = load_lesson(REPO_ROOT / "lessons" / "juez-en-dos-trazos.yaml")
    session = Session(lesson, trace_dir=tmp_path, model=config.model)

    vad = gemini_live(config, session)._settings.vad
    assert vad.silence_duration_ms == 300
    assert vad.end_sensitivity == EndSensitivity.END_SENSITIVITY_LOW
