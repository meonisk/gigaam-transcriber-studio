"""Простой Tkinter GUI для live-режима (Windows-only).

Использование:
    python run_gui.py
    python run_gui.py --config custom.yaml
"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from gigaam_transcriber.ui._helpers import (
    err_console,
    setup_console_utf8,
)

setup_console_utf8()

import typer

app = typer.Typer(add_completion=False, no_args_is_help=False)


@app.command()
def main(
    config: str = typer.Option("config.yaml", "--config", "-c"),
) -> None:
    """Tkinter-окно: выбор audio/window → Start/Stop → live-транскрипт."""
    if sys.platform != "win32":
        err_console.print("[red]Live GUI работает только на Windows.[/red]")
        raise typer.Exit(1)
    try:
        from gigaam_transcriber.ui.gui import LiveGUI
    except Exception as exc:
        err_console.print(f"[red]GUI не загружается:[/red] {exc}")
        raise typer.Exit(1)
    LiveGUI(config_path=config).run()


if __name__ == "__main__":
    app()
