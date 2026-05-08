"""Запуск Gradio Web UI для транскрипции.

Использование:
    python run_webui.py                    # http://127.0.0.1:7860
    python run_webui.py --port 8080
    python run_webui.py --host 0.0.0.0 --share
"""

from __future__ import annotations

import sys
from pathlib import Path

# bootstrap sys.path до src/, без `pip install -e .`
_SRC = Path(__file__).resolve().parent / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from gigaam_transcriber.ui._helpers import (
    bootstrap_sys_path,
    console,
    err_console,
    load_cfg,
    setup_console_utf8,
)

setup_console_utf8()
bootstrap_sys_path()

import typer

app = typer.Typer(add_completion=False, no_args_is_help=False)


@app.command()
def main(
    host: str = typer.Option("127.0.0.1", "--host"),
    port: int = typer.Option(7860, "--port"),
    share: bool = typer.Option(False, "--share"),
    config: str = typer.Option("config.yaml", "--config", "-c"),
) -> None:
    """Поднять Gradio Web UI."""
    try:
        from gigaam_transcriber.ui.webui import build_ui
    except ImportError as exc:
        err_console.print(
            f"[red]gradio не установлен[/red]: {exc}\n"
            f"Установите: [bold]pip install gradio[/bold]"
        )
        raise typer.Exit(1)
    cfg = load_cfg(config)
    ui = build_ui(cfg)
    try:
        ui.launch(
            server_name=host, server_port=port, share=share,
            prevent_thread_lock=True, inbrowser=True, quiet=False,
        )
    except Exception as exc:
        if "startup-events" not in str(exc):
            raise
        console.print("[dim](Gradio self-check ругнулся, но сервер на самом деле работает.)[/dim]")

    console.print(
        f"\n[bold green]Web UI запущен:[/bold green] http://{host}:{port}\n"
        f"[dim]Ctrl+C — остановить.[/dim]\n"
    )
    try:
        ui.block_thread()
    except (KeyboardInterrupt, AttributeError):
        import time
        try:
            while True:
                time.sleep(60)
        except KeyboardInterrupt:
            pass
    console.print("[yellow]Сервер остановлен.[/yellow]")


if __name__ == "__main__":
    app()
