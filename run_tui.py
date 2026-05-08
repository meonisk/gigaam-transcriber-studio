"""Запуск полноэкранного Textual TUI (batch-режим транскрипции).

Использование:
    python run_tui.py
    python run_tui.py --config custom.yaml
"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from gigaam_transcriber.ui._helpers import (
    err_console,
    load_cfg,
    setup_console_utf8,
)

setup_console_utf8()

import typer

app = typer.Typer(add_completion=False, no_args_is_help=False)


@app.command()
def main(
    config: str = typer.Option("config.yaml", "--config", "-c"),
) -> None:
    """Запустить Textual TUI со вкладками."""
    try:
        from gigaam_transcriber.ui.tui import run_tui
    except ImportError as exc:
        err_console.print(
            f"[red]textual не установлен[/red]: {exc}\n"
            f"Установите: [bold]pip install textual[/bold]"
        )
        raise typer.Exit(1)
    cfg = load_cfg(config)
    run_tui(cfg)


if __name__ == "__main__":
    app()
