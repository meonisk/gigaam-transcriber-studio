"""Перечисление аудио-процессов (pycaw) и окон верхнего уровня (pywin32).

Используется и в CLI (questionary-меню), и в TUI (DataTable).
Все вызовы Windows-only — на других ОС возвращаем пустые списки.
"""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass
from typing import List, Optional


log = logging.getLogger(__name__)


@dataclass
class AudioProcessInfo:
    pid: int
    name: str
    display_name: str
    is_active: bool             # True = AudioSessionStateActive (играет звук сейчас)


@dataclass
class WindowInfo:
    hwnd: int
    title: str
    pid: int
    width: int
    height: int


def list_audio_processes() -> List[AudioProcessInfo]:
    """Перечислить процессы с активными аудио-сессиями через pycaw."""
    if sys.platform != "win32":
        return []
    try:
        from pycaw.pycaw import AudioUtilities
    except ImportError:
        log.warning("pycaw не установлен — список процессов недоступен.")
        return []

    out: List[AudioProcessInfo] = []
    try:
        sessions = AudioUtilities.GetAllSessions()
    except Exception:
        log.exception("AudioUtilities.GetAllSessions failed")
        return []

    for s in sessions:
        if s.Process is None:
            # системные звуки (system audio events) — пропускаем
            continue
        try:
            pid = int(s.Process.pid)
            name = str(s.Process.name())
        except Exception:
            continue
        try:
            display = str(s.DisplayName) if s.DisplayName else name
        except Exception:
            display = name
        try:
            state = int(s.State)
        except Exception:
            state = 0
        is_active = state == 1   # AudioSessionStateActive
        out.append(AudioProcessInfo(
            pid=pid, name=name, display_name=display, is_active=is_active,
        ))

    # дедуп по PID — у одного процесса может быть несколько sessions
    seen = {}
    for info in out:
        existing = seen.get(info.pid)
        if existing is None or (info.is_active and not existing.is_active):
            seen[info.pid] = info
    result = list(seen.values())
    result.sort(key=lambda x: (not x.is_active, x.name.lower()))
    return result


def list_capture_windows(
    *,
    min_width: int = 100,
    min_height: int = 100,
) -> List[WindowInfo]:
    """Перечислить видимые top-level окна с непустым заголовком."""
    if sys.platform != "win32":
        return []
    try:
        import win32gui
        import win32process
    except ImportError:
        log.warning("pywin32 не установлен — список окон недоступен.")
        return []

    out: List[WindowInfo] = []

    def _enum_cb(hwnd: int, _arg) -> bool:
        if not win32gui.IsWindowVisible(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd)
        if not title:
            return True
        try:
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        except Exception:
            return True
        w, h = right - left, bottom - top
        if w < min_width or h < min_height:
            return True
        try:
            _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
        except Exception:
            pid = 0
        out.append(WindowInfo(
            hwnd=int(hwnd), title=title, pid=int(pid), width=int(w), height=int(h),
        ))
        return True

    try:
        win32gui.EnumWindows(_enum_cb, None)
    except Exception:
        log.exception("EnumWindows failed")
        return out

    out.sort(key=lambda x: x.title.lower())
    return out


def find_window_by_title(needle: str) -> Optional[WindowInfo]:
    """Найти окно с заголовком, содержащим *needle* (case-insensitive)."""
    if not needle:
        return None
    needle_low = needle.lower()
    for w in list_capture_windows():
        if needle_low in w.title.lower():
            return w
    return None
