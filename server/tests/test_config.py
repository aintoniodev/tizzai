"""The configuration names only free-tier models and reads the API key from .env."""

import pytest
from tizzai.config import FREE_TIER_MODELS, REPO_ROOT, ConfigError, load_config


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
