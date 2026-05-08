"""Live-захват аудио процесса с потоковой транскрипцией (Windows-only).

Использование:
    python run_live_audio.py                   # interactive picker процесса
    python run_live_audio.py --pid 1234        # сразу по PID
    python run_live_audio.py --list            # показать процессы и выйти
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


def _pick_audio_process() -> Optional[int]:
    """Интерактивный picker процесса. Возвращает PID или None при отмене."""
    from gigaam_transcriber.live.pickers import list_audio_processes

    procs = list_audio_processes()
    if not procs:
        err_console.print(
            "[yellow]Аудио-сессий не найдено. Проиграй звук в нужном "
            "приложении и запусти снова.[/yellow]"
        )
        return None

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        for p in procs:
            if p.is_active:
                return p.pid
        return procs[0].pid

    import questionary
    from questionary import Choice

    active = [p for p in procs if p.is_active]
    inactive = [p for p in procs if not p.is_active]
    ordered = active + inactive

    choices = []
    for p in ordered:
        marker = "▶" if p.is_active else "◌"
        label = f"{marker}  {p.display_name:<32}  PID={p.pid}  ({p.name})"
        choices.append(Choice(title=label, value=p.pid))
    choices.append(Choice(title="Отмена", value=None))

    return questionary.select(
        "Выберите приложение для захвата звука",
        choices=choices,
        instruction="(стрелки ↑↓, Enter — выбор)",
        qmark="›",
    ).ask()


@app.command()
def main(
    pid: Optional[int] = typer.Option(None, "--pid", help="PID процесса напрямую."),
    list_procs: bool = typer.Option(False, "--list", help="Показать процессы и выйти."),
    config: str = typer.Option("config.yaml", "--config", "-c"),
) -> None:
    """Захват аудио конкретного процесса + потоковая транскрипция."""
    if not check_windows():
        raise typer.Exit(1)

    if list_procs:
        from gigaam_transcriber.live.pickers import list_audio_processes
        t = Table(title="Аудио-сессии (pycaw)")
        t.add_column("PID", justify="right")
        t.add_column("Имя процесса")
        t.add_column("Display name")
        t.add_column("Активна")
        for p in list_audio_processes():
            t.add_row(str(p.pid), p.name, p.display_name, "▶" if p.is_active else "◌")
        console.print(t)
        return

    cfg = load_cfg(config)

    if pid is None:
        pid = _pick_audio_process()
        if pid is None:
            console.print("[dim](отменено)[/dim]")
            return

    label = f"pid_{pid}"
    try:
        from gigaam_transcriber.live.pickers import list_audio_processes
        for p in list_audio_processes():
            if p.pid == pid:
                label = p.name
                break
    except Exception:
        pass

    from gigaam_transcriber.live.session import LiveSession

    sess = LiveSession.create_audio(cfg=cfg, pid=pid, source_label=label)
    run_session_with_progress(sess, cfg)


if __name__ == "__main__":
    app()
