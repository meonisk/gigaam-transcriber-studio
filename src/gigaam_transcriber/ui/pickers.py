"""Reusable interactive pickers built on `questionary`.

Used by the interactive menu in cli.py for arrow-key navigation.

Each picker returns the chosen value, or `None` if the user pressed
Ctrl-C / ESC. Callers should treat `None` as "cancel — don't do anything".

When stdin is not a TTY (piped, tested headless, etc.) the pickers fall
through to the provided default so smoke-tests still work.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List, Optional

import questionary
from questionary import Choice, Style

from gigaam_transcriber.config.catalog import (
    DEFAULT_RECOMMENDED,
    MODEL_INFO,
    ORDERED_VERSIONS,
    asr_versions,
    is_cached,
)


# ── Style ───────────────────────────────────────────────────────────────────


_STYLE = Style(
    [
        ("qmark", "fg:#00afff bold"),         # the leading ?
        ("question", "bold"),
        ("answer", "fg:#5fd700 bold"),        # confirmed answer
        ("pointer", "fg:#00afff bold"),       # arrow on focused option
        ("highlighted", "fg:#00afff bold"),   # focused option
        ("selected", "fg:#5fd700"),
        ("separator", "fg:#666666"),
        ("instruction", "fg:#999999 italic"),
        ("text", ""),
        ("disabled", "fg:#858585 italic"),
    ]
)


# Arrow-key instruction shown under each select prompt.
_NAV_HINT = "(стрелки ↑↓, Enter — выбор, Ctrl+C — отмена)"


def _is_tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


# ── Action / menu ───────────────────────────────────────────────────────────


# Top-level actions of the interactive menu. Order matters — это что увидит
# пользователь. Подкоманды Typer-приложения остаются доступны через `--help`.
ACTIONS: List[Choice] = [
    Choice("Полный пайплайн транскрибации", value="transcribe"),
    Choice("🔴 Live: запись приложения (аудио)", value="live-audio"),
    Choice("🔴 Live: запись окна (видео+аудио)", value="live-window"),
    Choice("Только конвертация в WAV", value="convert"),
    Choice("Только умная сегментация WAV (silero-vad)", value="segment"),
    Choice("Список моделей с пояснениями", value="models"),
    Choice("Экспорт модели в ONNX", value="export-onnx"),
    Choice("Web UI (Gradio)", value="serve"),
    Choice("TUI со вкладками (Textual)", value="tui"),
    Choice("Показать config.yaml", value="config-show"),
    Choice("Выход", value="quit"),
]


def pick_action(default: str = "tui") -> Optional[str]:
    """Ask which action to perform. Returns action key or None on cancel."""
    if not _is_tty():
        return default
    return questionary.select(
        "Что делаем?",
        choices=ACTIONS,
        default=default,
        instruction=_NAV_HINT,
        style=_STYLE,
        use_shortcuts=True,
        qmark="›",
    ).ask()


# ── Model picker ────────────────────────────────────────────────────────────


def _model_label(version: str) -> str:
    """Human-friendly one-liner for the model picker."""
    m = MODEL_INFO[version]
    badges: List[str] = []
    if is_cached(version):
        badges.append("✓ кэш")
    if m.e2e:
        badges.append("E2E")
    if not m.asr_ready:
        badges.append("SSL — не ASR")
    badge_str = "  [" + " · ".join(badges) + "]" if badges else ""
    return f"{m.version:<13}  {m.description}{badge_str}"


def pick_model(
    default: Optional[str] = None,
    *,
    asr_only: bool = True,
    title: str = "Выберите модель",
) -> Optional[str]:
    """Pick a GigaAM version with arrow keys. Description shown inline."""
    versions = asr_versions() if asr_only else ORDERED_VERSIONS
    default = default if default in versions else DEFAULT_RECOMMENDED

    if not _is_tty():
        return default

    choices = [
        Choice(
            title=_model_label(v),
            value=v,
            disabled="не для транскрипции" if asr_only and not MODEL_INFO[v].asr_ready else None,
        )
        for v in versions
    ]
    return questionary.select(
        title,
        choices=choices,
        default=default,
        instruction=_NAV_HINT + "  (* — рекомендуется)",
        style=_STYLE,
        qmark="›",
    ).ask()


# ── Path picker ─────────────────────────────────────────────────────────────


def pick_path(
    title: str = "Файл или папка",
    *,
    default: str = "",
    must_exist: bool = True,
) -> Optional[str]:
    """Ask for a filesystem path with Tab-completion."""
    if not _is_tty():
        return default or None

    def _validate(text: str) -> bool | str:
        if not text.strip():
            return "Путь не может быть пустым."
        if must_exist and not Path(text.strip().strip('"\'')).expanduser().exists():
            return "Путь не найден."
        return True

    answer = questionary.path(
        title,
        default=default,
        only_directories=False,
        validate=_validate,
        style=_STYLE,
        instruction="(Tab — автодополнение)",
        qmark="›",
    ).ask()
    return answer.strip().strip('"\'') if answer else None


# ── Backend / device ────────────────────────────────────────────────────────


_BACKENDS: List[Choice] = [
    Choice("auto    — ONNX, если экспортирован, иначе PyTorch", value="auto"),
    Choice("torch   — всегда PyTorch", value="torch"),
    Choice("onnx    — только ONNX (нужен export-onnx)", value="onnx"),
]

_DEVICES: List[Choice] = [
    Choice("auto    — CUDA если доступна, иначе CPU", value="auto"),
    Choice("cpu     — всегда CPU", value="cpu"),
    Choice("cuda    — всегда GPU (ошибка если CUDA недоступна)", value="cuda"),
]


def pick_backend(default: str = "auto") -> Optional[str]:
    if not _is_tty():
        return default
    return questionary.select(
        "Backend инференса",
        choices=_BACKENDS,
        default=default,
        instruction=_NAV_HINT,
        style=_STYLE,
        qmark="›",
    ).ask()


def pick_device(default: str = "auto") -> Optional[str]:
    if not _is_tty():
        return default
    return questionary.select(
        "Устройство",
        choices=_DEVICES,
        default=default,
        instruction=_NAV_HINT,
        style=_STYLE,
        qmark="›",
    ).ask()


# ── Y/N ─────────────────────────────────────────────────────────────────────


def pick_yes_no(question: str, *, default: bool = False) -> bool:
    if not _is_tty():
        return default
    return bool(
        questionary.confirm(
            question,
            default=default,
            auto_enter=False,
            style=_STYLE,
            qmark="›",
        ).ask()
    )


# ── Free-form text (for config get/set etc.) ────────────────────────────────


def pick_text(
    question: str,
    *,
    default: str = "",
    validate=None,
) -> Optional[str]:
    if not _is_tty():
        return default
    return questionary.text(
        question,
        default=default,
        validate=validate,
        style=_STYLE,
        qmark="›",
    ).ask()
