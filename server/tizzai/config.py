"""Configuration for a live session, read from ``.env`` at the repository root.

The configuration names free-tier models only (spec, "Cost"). Gemini 4 Live is
the default: Pipecat 1.18 supports it by model id, and treats it as supporting
non-blocking tools. Gemini 3.8 Live is the fallback (set ``TIZZAI_MODEL``).
"""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

REPO_ROOT = Path(__file__).resolve().parents[2]

FREE_TIER_MODELS = ("models/gemini-4-live", "models/gemini-3.8-live")
DEFAULT_LESSON = REPO_ROOT / "lessons" / "juez-en-dos-trazos.yaml"


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    api_key: str = field(repr=False)
    model: str
    lesson_path: Path
    trace_dir: Path


def load_config(env_file: Path | str = REPO_ROOT / ".env") -> Config:
    """Read the configuration; variables already in the environment win over ``.env``."""
    values = {**dotenv_values(env_file), **os.environ}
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
        lesson_path=Path(values.get("TIZZAI_LESSON") or DEFAULT_LESSON),
        trace_dir=REPO_ROOT / "sessions",
    )
