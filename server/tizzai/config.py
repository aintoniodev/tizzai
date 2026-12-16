"""Configuration for a live session, read from ``.env`` at the repository root.

The configuration names free-tier models only (spec, "Cost"). Gemini 4 Live is
the default: Pipecat 1.18 supports it by model id, and treats it as supporting
non-blocking tools. Gemini 3.8 Live is the fallback (set ``TIZZAI_MODEL``).

Public lessons are read from ``lessons/`` in the repository. Private lessons are
read from ``TIZZAI_PRIVATE_LESSONS``, a folder that must lie outside the
repository (ADR-0004). ``TIZZAI_LESSON`` names the lesson given when a device
does not choose one.

``TIZZAI_VAD_SILENCE_MS`` and ``TIZZAI_VAD_END_SENSITIVITY`` (``high`` or ``low``)
set how Gemini Live hears that the learner has finished speaking (see
:data:`DEFAULT_END_OF_TURN`).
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
class EndOfTurn:
    """How Gemini Live's own voice detection hears that the learner has finished.

    ``silence_ms`` is the silence it waits for before it ends the learner's turn;
    ``sensitivity`` (``high`` or ``low``) how readily it ends it. None keeps Gemini's
    default for that setting.
    """

    silence_ms: int | None = None
    sensitivity: str | None = None


END_SENSITIVITIES = ("high", "low")

# Measured on the live interruption tests (Gemini 4 Live, December 2026), from the
# learner stopping to the answer starting:
# - Gemini's defaults: 1.4-1.9 s over 7 interruptions; in 2 more (of 9) Gemini ended
#   the learner's turn at the pause after "Perdona," and answered that alone.
# - 300 ms of silence: 0.9-1.25 s over 5 interruptions; in 1 more (of 6) it answered
#   "Perdona." alone, then the question once the learner finished.
# - 150 ms of silence: 0.93-1.07 s over 3 interruptions; in 1 more (of 4) the same.
# 300 ms answers about half a second sooner than the defaults, and cuts the learner
# off no more often than they do.
DEFAULT_END_OF_TURN = EndOfTurn(silence_ms=300)


@dataclass(frozen=True)
class Config:
    api_key: str = field(repr=False)
    model: str
    default_lesson: str
    public_lessons: Path
    private_lessons: Path | None
    trace_dir: Path
    end_of_turn: EndOfTurn = DEFAULT_END_OF_TURN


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
        end_of_turn=_end_of_turn(values),
    )


def _end_of_turn(values: dict) -> EndOfTurn:
    silence = values.get("TIZZAI_VAD_SILENCE_MS") or None
    sensitivity = values.get("TIZZAI_VAD_END_SENSITIVITY") or None
    if silence is not None:
        if not silence.isdigit():
            raise ConfigError(f"TIZZAI_VAD_SILENCE_MS ({silence}) must be milliseconds, as 300")
        silence = int(silence)
    if sensitivity is not None and sensitivity not in END_SENSITIVITIES:
        raise ConfigError(
            f"TIZZAI_VAD_END_SENSITIVITY ({sensitivity}) must be one of {END_SENSITIVITIES}"
        )
    if silence is None and sensitivity is None:
        return DEFAULT_END_OF_TURN
    if silence is None:
        silence = DEFAULT_END_OF_TURN.silence_ms
    return EndOfTurn(silence_ms=silence, sensitivity=sensitivity)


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
