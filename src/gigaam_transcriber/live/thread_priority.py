"""Тонкие хелперы для приоритета потоков на Windows.

Recording (audio capture, video encoder) — критичные real-time потоки;
любой залип здесь = щёлкнувший звук или подвинутый кадр. Их ставим
ABOVE_NORMAL.

ASR (transcribe worker) — best-effort, может работать пакетно. Чтобы
GigaAM-инференс не воровал ядра у захвата/энкода — ставим
BELOW_NORMAL.

На не-Windows платформах функции — no-op.
"""

from __future__ import annotations

import logging
import sys


log = logging.getLogger(__name__)


# Win32 thread priority constants (THREAD_PRIORITY_*)
_BELOW_NORMAL = -1
_NORMAL = 0
_ABOVE_NORMAL = 1


def _set_priority(level: int) -> bool:
    """Установить приоритет ТЕКУЩЕГО потока. True если получилось."""
    if sys.platform != "win32":
        return False
    try:
        import win32api
        import win32process
        h = win32api.GetCurrentThread()
        win32process.SetThreadPriority(h, level)
        return True
    except Exception:
        log.debug("SetThreadPriority(%d) failed", level, exc_info=True)
        return False


def set_realtime_capture() -> None:
    """Поднять приоритет: захват аудио/видео должен идти без проседаний."""
    if _set_priority(_ABOVE_NORMAL):
        log.debug("thread priority: ABOVE_NORMAL (capture)")


def set_low_priority_asr() -> None:
    """Понизить приоритет: ASR не должен мешать записи."""
    if _set_priority(_BELOW_NORMAL):
        log.debug("thread priority: BELOW_NORMAL (asr)")
