"""Shared helpers used by run_*.py launcher scripts.

Чтобы не дублировать `_make_progress`, `_load_cfg`, `console` и пр. в каждом
launcher-е — выносим в один модуль.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from rich.console import Console
from rich.logging import RichHandler
from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
)

if TYPE_CHECKING:
    from gigaam_transcriber.config.manager import ConfigManager


def setup_console_utf8() -> None:
    """UTF-8 на Windows-консоли — иначе Rich давится cyrillic/arrows."""
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
        except (AttributeError, OSError):
            pass


def bootstrap_sys_path() -> None:
    """Allow `python run_*.py` from project root without `pip install -e .`."""
    src = Path(__file__).resolve().parents[2]
    if src.is_dir() and str(src) not in sys.path:
        sys.path.insert(0, str(src))


console = Console()
err_console = Console(stderr=True)


def configure_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(message)s",
        datefmt="[%X]",
        handlers=[RichHandler(console=console, show_time=False, show_path=False)],
    )


def load_cfg(path: str = "config.yaml") -> "ConfigManager":
    from gigaam_transcriber.config.manager import ConfigManager
    return ConfigManager(path)


def preload_transcriber(cfg) -> "object":
    """Инстанциировать и `setup()` Transcriber (загрузка ONNX/PyTorch).

    Возвращает готовый объект. Долгий вызов — обычно секунды. Подходит для
    запуска в фоновом потоке при старте UI чтобы потом записи стартовали
    без задержки.
    """
    from gigaam_transcriber.core.transcriber import Transcriber
    tr = Transcriber(cfg.data)
    tr.setup()
    return tr


def make_progress() -> Progress:
    """Подробный Rich-прогресс: spinner, описание, бар, %, elapsed, ETA."""
    return Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(bar_width=None),
        TaskProgressColumn(),
        TextColumn("[dim]elapsed[/dim]"),
        TimeElapsedColumn(),
        TextColumn("[dim]ETA[/dim]"),
        TimeRemainingColumn(),
        console=console,
        transient=False,
        refresh_per_second=15,
    )
