"""Live-захват окна (видео+аудио) с потоковой транскрипцией (Windows-only).

Использование:
    python run_live_window.py                       # interactive picker окна
    python run_live_window.py --title "VLC"         # по подстроке заголовка
    python run_live_window.py --hwnd 123456         # по HWND
    python run_live_window.py --list                # показать окна и выйти
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

_SRC = Path(__file__).resolve().parent / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from gigaam_transcriber.ui._helpers import (
    console,
    err_console,
    load_cfg,
    setup_console_utf8,
)

setup_console_utf8()

import typer
from rich.table import Table

from gigaam_transcriber.live.runner import check_windows, run_session_with_progress


app = typer.Typer(add_completion=False, no_args_is_help=False)


def _pick_window():
    """Возвращает WindowInfo или None."""
    from gigaam_transcriber.live.pickers import list_capture_windows

    wins = list_capture_windows()
    if not wins:
        err_console.print("[yellow]Подходящих окон не найдено.[/yellow]")
        return None

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return wins[0]

    import questionary
    from questionary import Choice

    choices = []
    for w in wins:
        label = f"{w.title[:50]:<50}  {w.width}×{w.height}  PID={w.pid}"
        choices.append(Choice(title=label, value=w))
    choices.append(Choice(title="Отмена", value=None))
    return questionary.select(
        "Выберите окно для записи",
        choices=choices,
        instruction="(стрелки ↑↓, Enter — выбор)",
        qmark="›",
    ).ask()


@app.command()
def main(
    title: Optional[str] = typer.Option(None, "--title", help="Подстрока заголовка."),
    hwnd: Optional[int] = typer.Option(None, "--hwnd", help="HWND окна."),
    list_wins: bool = typer.Option(False, "--list", help="Показать окна и выйти."),
    config: str = typer.Option("config.yaml", "--config", "-c"),
) -> None:
    """Захват видео окна + аудио процесса + транскрипция."""
    if not check_windows():
        raise typer.Exit(1)

    if list_wins:
        from gigaam_transcriber.live.pickers import list_capture_windows
        t = Table(title="Окна для захвата (pywin32)")
        t.add_column("HWND", justify="right")
        t.add_column("PID", justify="right")
        t.add_column("Размер")
        t.add_column("Заголовок")
        for w in list_capture_windows():
            t.add_row(str(w.hwnd), str(w.pid), f"{w.width}×{w.height}", w.title)
        console.print(t)
        return

    cfg = load_cfg(config)

    win = None
    if hwnd is not None:
        from gigaam_transcriber.live.pickers import list_capture_windows
        for w in list_capture_windows():
            if w.hwnd == hwnd:
                win = w
                break
        if win is None:
            err_console.print(f"[red]HWND {hwnd} не найден среди видимых окон.[/red]")
            raise typer.Exit(1)
    elif title:
        from gigaam_transcriber.live.pickers import find_window_by_title
        win = find_window_by_title(title)
        if win is None:
            err_console.print(f"[red]Окно с заголовком '{title}' не найдено.[/red]")
            raise typer.Exit(1)
    else:
        win = _pick_window()
        if win is None:
            console.print("[dim](отменено)[/dim]")
            return

    from gigaam_transcriber.live.session import LiveSession

    sess = LiveSession.create_window(
        cfg=cfg, hwnd=win.hwnd, pid=win.pid, title=win.title,
    )
    run_session_with_progress(sess, cfg)


if __name__ == "__main__":
    app()
