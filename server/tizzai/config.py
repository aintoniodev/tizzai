"""Configuration for a live session, read from ``.env`` at the repository root.

The configuration names free-tier models only (spec, "Cost"). Gemini 4 Live is
the default: Pipecat 1.18 supports it by model id, and treats it as supporting
non-blocking tools. Gemini 3.8 Live is the fallback (set ``TIZZAI_MODEL``).

Public lessons are read from ``lessons/`` in the repository. Private lessons are
read from ``TIZZAI_PRIVATE_LESSONS``, a folder that must lie outside the
repository (ADR-0004). ``TIZZAI_LESSON`` names the lesson given when a device
does not choose one.
"""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

REPO_ROOT = Path(__file__).resolve().parents[2]

FREE_TIER_MODELS = ("models/gemini-4-live", "models/gemini-3.8-live")
PUBLIC_LESSONS = REPO_ROOT / "lessons"
DEFAULT_LESSON = "juez-en-dos-trazos"


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    api_key: str = field(repr=False)
    model: str
    default_lesson: str
    public_lessons: Path
    private_lessons: Path | None
    trace_dir: Path


def _values(env_file: Path | str) -> dict:
    """``.env`` with the environment over it: variables already in the environment win."""
    return {**dotenv_values(env_file), **os.environ}


def load_config(env_file: Path | str = REPO_ROOT / ".env") -> Config:
    """Read the configuration; variables already in the environment win over ``.env``."""
    values = _values(env_file)
    api_key = values.get("GEMINI_API_KEY")
    if not api_key:
        raise ConfigError(f"GEMINI_API_KEY is not set; put it in {env_file}")
    model = values.get("TIZZAI_MODEL") or FREE_TIER_MODELS[0]
    if model not in FREE_TIER_MODELS:
        raise ConfigError(
            f"{model} is not a Gemini Live model on the free tier; use one of {FREE_TIER_MODELS}"
        )
    return Config(
        api_key=api_key,
        model=model,
        default_lesson=values.get("TIZZAI_LESSON") or DEFAULT_LESSON,
        public_lessons=PUBLIC_LESSONS,
        private_lessons=_private_lessons(values.get("TIZZAI_PRIVATE_LESSONS")),
        trace_dir=REPO_ROOT / "sessions",
    )


def private_lessons_folder(env_file: Path | str = REPO_ROOT / ".env") -> Path:
    """The configured private lessons folder, without needing the rest of the configuration."""
    folder = _private_lessons(_values(env_file).get("TIZZAI_PRIVATE_LESSONS"))
    if folder is None:
        raise ConfigError(
            f"TIZZAI_PRIVATE_LESSONS is not set; name a folder outside the repository in {env_file}"
        )
    return folder


def _private_lessons(setting: str | None) -> Path | None:
    """The private lessons folder: it must exist, and lie outside the repository (ADR-0004)."""
    if not setting:
        return None
    folder = Path(setting).expanduser().resolve()  # follows links, so none can lead back in
    repo = REPO_ROOT.resolve()
    if folder == repo or repo in folder.parents:
        raise ConfigError(
            f"TIZZAI_PRIVATE_LESSONS ({setting}) points inside the repository; private lessons "
            "must live in a folder outside the repository (ADR-0004)"
        )
    if not folder.is_dir():
        raise ConfigError(f"TIZZAI_PRIVATE_LESSONS ({setting}) is not a folder")
    return folder
