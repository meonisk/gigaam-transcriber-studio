"""Запуск внешних утилит без всплывающих консольных окон.

В windowed-сборке (PyInstaller `console=False`) само приложение консоли не
имеет, но каждый вызов ffmpeg/ffprobe — это отдельный консольный процесс,
и Windows на долю секунды показывает для него чёрное окно. Флаг
CREATE_NO_WINDOW убирает его, не трогая перехват stdout/stderr.
"""

from __future__ import annotations

import subprocess
import sys
from typing import Any, Dict

# CREATE_NO_WINDOW есть только в subprocess на Windows.
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def no_window_kwargs() -> Dict[str, Any]:
    """Дополнительные kwargs для subprocess.run/Popen. Вне Windows — пусто."""
    if sys.platform != "win32":
        return {}
    return {"creationflags": _CREATE_NO_WINDOW}
