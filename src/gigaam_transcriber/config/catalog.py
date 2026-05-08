"""GigaAM model catalog — descriptions, capabilities, cache lookup.

Single source of truth for human-readable info about each variant.
Used by CLI `models` command, the interactive model picker, and the Gradio UI.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List


@dataclass(frozen=True)
class ModelInfo:
    version: str
    family: str          # "ASR" or "SSL"
    decoder: str         # "CTC" / "RNN-T" / "—"
    e2e: bool            # has built-in punctuation/normalization
    speed: str           # human-readable relative speed
    vram_gb: str         # approximate
    description: str     # short tagline
    long_help: str       # multi-line guidance
    asr_ready: bool = True


_MODELS: List[ModelInfo] = [
    ModelInfo(
        version="v3_ctc",
        family="ASR",
        decoder="CTC",
        e2e=False,
        speed="fastest",
        vram_gb="~2",
        description="Базовый CTC — быстрый, без пунктуации.",
        long_help=(
            "Самый быстрый вариант, минимальный расход VRAM.\n"
            "Текст без пунктуации/нормализации (нужно постпроцессить).\n"
            "Подходит как стартовый выбор и для длинных лекций.\n"
            "Уже скачан в кэше у большинства пользователей (v3_ctc.ckpt)."
        ),
    ),
    ModelInfo(
        version="v3_rnnt",
        family="ASR",
        decoder="RNN-T",
        e2e=False,
        speed="medium",
        vram_gb="~3",
        description="RNN-T — точнее на разговорной речи, без пунктуации.",
        long_help=(
            "Точнее CTC на быстрой речи и шумных записях.\n"
            "Без пунктуации. Хорош для интервью и диалогов.\n"
            "Если нужен потоковый/стрим-режим — выбирать его."
        ),
    ),
    ModelInfo(
        version="v3_e2e_ctc",
        family="ASR",
        decoder="CTC",
        e2e=True,
        speed="medium",
        vram_gb="~2.5",
        description="E2E CTC — пунктуация и нормализация чисел встроены.",
        long_help=(
            "CTC с дополнительными головами для пунктуации и нормализации\n"
            "(числительные → цифры: «тысяча двадцать пять» → «1025»).\n"
            "Готовый текст для чтения. Чуть медленнее v3_ctc."
        ),
    ),
    ModelInfo(
        version="v3_e2e_rnnt",
        family="ASR",
        decoder="RNN-T",
        e2e=True,
        speed="slowest",
        vram_gb="~3.5",
        description="E2E RNN-T — максимум качества + пунктуация.",
        long_help=(
            "Лучший выбор для финальных транскриптов лекций и подкастов.\n"
            "Самый «красивый» вывод: пунктуация + нормализация + RNN-T точность.\n"
            "Чуть медленнее всех. По умолчанию рекомендуется именно его."
        ),
    ),
    ModelInfo(
        version="v3_ssl",
        family="SSL",
        decoder="—",
        e2e=False,
        speed="—",
        vram_gb="~2",
        description="Foundation модель (эмбеддинги). НЕ для транскрипции.",
        long_help=(
            "SSL = self-supervised. Это foundation-модель,\n"
            "она возвращает векторные представления, а не текст.\n"
            "Использовать для дообучения, поиска похожих фрагментов, кластеризации.\n"
            "Если нужен текст — выберите любой ASR-вариант (v3_ctc/v3_rnnt/...)."
        ),
        asr_ready=False,
    ),
]


MODEL_INFO: Dict[str, ModelInfo] = {m.version: m for m in _MODELS}

# Versions ordered the way they appear in CLI menus / web UI dropdowns.
ORDERED_VERSIONS: List[str] = [m.version for m in _MODELS]

# What we recommend by default in fresh installs.
DEFAULT_RECOMMENDED = "v3_e2e_rnnt"


def gigaam_cache_dir() -> Path:
    """Return GigaAM's local cache dir (matches the library's own default)."""
    return Path.home() / ".cache" / "gigaam"


def is_cached(version: str) -> bool:
    """Whether the .ckpt file for *version* is already in ~/.cache/gigaam/."""
    return (gigaam_cache_dir() / f"{version}.ckpt").exists()


def asr_versions() -> List[str]:
    """Just the versions usable for transcription (excludes SSL)."""
    return [m.version for m in _MODELS if m.asr_ready]
