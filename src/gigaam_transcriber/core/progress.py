"""Единое событие прогресса для всех UI.

CLI/TUI/WebUI отображают одинаковую телеметрию — для этого ядро эмитит
ProgressEvent, а UI лишь форматирует. Событие самодостаточно: содержит
номер этапа, его суб-прогресс и расчётный fraction (0..1) для прогресс-бара.

Этапы пайплайна:
    convert     ffmpeg → mono 16 kHz WAV
    segment     silero-vad → список чанков
    transcribe  GigaAM → текст для каждого чанка
    diarize     определение говорящих
    save        запись TXT/JSON/SRT

Ядро также эмитит служебные события: 'init', 'done', 'error'.
UI должны игнорировать неизвестные stage и показывать `label`/`detail`.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional


STAGE_ORDER = ("convert", "segment", "transcribe", "diarize", "save")
STAGE_LABEL = {
    "init":       "Подготовка",
    "convert":    "Конвертация в WAV",
    "segment":    "Поиск пауз и сегментация",
    "transcribe": "Транскрипция",
    "diarize":    "Определение говорящих",
    "save":       "Сохранение",
    "done":       "Готово",
    "error":      "Ошибка",
}


@dataclass
class ProgressEvent:
    """Снимок состояния пайплайна, который ядро отдаёт UI."""

    stage: str                         # "convert" / "segment" / "transcribe" / "save" / "init" / "done" / "error"
    label: str = ""                    # короткая шапка ("Транскрипция · 12/47")
    detail: str = ""                   # подробности (имя файла-сегмента, размер WAV, ETA…)
    sub_done: int = 0                  # прогресс внутри этапа (например, готовых сегментов)
    sub_total: int = 0                 # сколько всего шагов внутри этапа
    cached: bool = False               # True, если этап взят из кэша (мы пропустили работу)
    started_at: float = field(default_factory=time.monotonic)
    extra: Dict[str, Any] = field(default_factory=dict)

    @property
    def stage_index(self) -> int:
        try:
            return STAGE_ORDER.index(self.stage)
        except ValueError:
            return -1

    @property
    def stage_total(self) -> int:
        return len(STAGE_ORDER)

    @property
    def fraction(self) -> float:
        """Общий прогресс пайплайна, 0.0..1.0."""
        if self.stage == "done":
            return 1.0
        if self.stage == "init":
            return 0.0
        i = self.stage_index
        if i < 0:
            return 0.0
        base = i / self.stage_total
        if self.sub_total > 0:
            base += (min(self.sub_done, self.sub_total) / self.sub_total) / self.stage_total
        return min(max(base, 0.0), 1.0)

    @property
    def percent(self) -> int:
        return int(round(self.fraction * 100))


ProgressCb = Callable[[ProgressEvent], None]


def noop(_event: ProgressEvent) -> None:  # удобный default
    pass


# ── Обратная совместимость ──────────────────────────────────────────────────


LegacyCb = Callable[[str, float, int], None]


def adapt_legacy(cb: Optional[LegacyCb]) -> ProgressCb:
    """Обернуть старый callback (label, cur, total) → ProgressCb.

    Используется только если внешний код всё ещё передаёт старую функцию.
    Внутри ядра мы эмитим ProgressEvent.
    """
    if cb is None:
        return noop

    def _wrap(ev: ProgressEvent) -> None:
        cb(ev.label or STAGE_LABEL.get(ev.stage, ev.stage),
           float(ev.fraction * len(STAGE_ORDER)),
           len(STAGE_ORDER))
    return _wrap
