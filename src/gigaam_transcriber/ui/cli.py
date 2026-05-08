"""Compatibility shim.

Раньше здесь жил большой Typer-app со всеми подкомандами
(`transcribe`, `serve`, `tui`, `live`, …).

Сейчас каждое приложение запускается отдельным launcher-скриптом в корне
проекта (`run_transcribe.py`, `run_webui.py`, `run_tui.py`,
`run_live_audio.py`, `run_live_window.py`, `run_live_tui.py`,
`run_models.py`), а `main.py` — интерактивное меню-роутер.

Этот модуль оставлен для обратной совместимости: `gigaam-cli` (точка входа
из pyproject.toml) и старый `from cli import CLI` продолжают работать —
оба просто открывают меню `main.py`.
"""

from __future__ import annotations

import runpy
import sys
from pathlib import Path


def _launch_main() -> int:
    """Запустить корневой main.py (меню запуска приложений)."""
    here = Path(__file__).resolve().parents[3]
    main_py = here / "main.py"
    if not main_py.exists():
        # как fallback — печатаем подсказку
        print(
            "main.py не найден. Запустите конкретный launcher напрямую, "
            "например: python run_webui.py",
            file=sys.stderr,
        )
        return 1
    try:
        runpy.run_path(str(main_py), run_name="__main__")
        return 0
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        return code


def app() -> None:
    """Entry-point из pyproject.toml: `gigaam-cli`."""
    raise SystemExit(_launch_main())


class CLI:
    """Legacy wrapper: `from cli import CLI; CLI().run()` всё ещё работает."""

    def __init__(self, *_args, **_kwargs) -> None:
        pass

    def run(self) -> None:
        raise SystemExit(_launch_main())


if __name__ == "__main__":
    app()
