"""Live-TUI: полноэкранный Textual для записи приложения/окна (Windows-only).

Использование:
    python run_live_tui.py
    python run_live_tui.py --config custom.yaml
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

from gigaam_transcriber.live.runner import check_windows


app = typer.Typer(add_completion=False, no_args_is_help=False)


@app.command()
def main(
    config: str = typer.Option("config.yaml", "--config", "-c"),
) -> None:
    """Запустить live-TUI."""
    if not check_windows():
        raise typer.Exit(1)
    try:
        from gigaam_transcriber.live.tui import LiveTuiApp
    except ImportError as exc:
        err_console.print(
            f"[red]live TUI недоступен[/red]: {exc}\n"
            f"Проверьте, что установлен textual."
        )
        raise typer.Exit(1)
    LiveTuiApp(config_path=config).run()


if __name__ == "__main__":
    app()
