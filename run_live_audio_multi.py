"""Параллельный live-захват нескольких аудио-процессов с одной общей моделью.

Каждый выбранный процесс пишется в свою папку сессии (session.wav,
сегменты, transcript.{txt,json,srt}). Модель GigaAM грузится ОДИН раз и
шарится между всеми сессиями через ThreadSafeTranscriber-прокси.

Использование:
    python run_live_audio_multi.py                        # multi-select picker
    python run_live_audio_multi.py --pid 1234 --pid 5678  # сразу по PID-ам
    python run_live_audio_multi.py --list                 # показать процессы и выйти
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List, Optional

_SRC = Path(__file__).resolve().parent / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from gigaam_transcriber.ui._helpers import (
    console,
    err_console,
    load_cfg,
    preload_transcriber,
    setup_console_utf8,
)

setup_console_utf8()

import typer
from rich.table import Table

from gigaam_transcriber.live.runner import check_windows


app = typer.Typer(add_completion=False, no_args_is_help=False)


def _pick_audio_processes_multi() -> List[int]:
    """Multi-select picker через questionary checkbox. Возвращает список PID."""
    from gigaam_transcriber.live.pickers import list_audio_processes

    procs = list_audio_processes()
    if not procs:
        err_console.print(
            "[yellow]Аудио-сессий не найдено. Проиграй звук в нужных "
            "приложениях и запусти снова.[/yellow]"
        )
        return []

    # без TTY — берём все активные процессы автоматически
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        actives = [p.pid for p in procs if p.is_active]
        if actives:
            return actives
        return [procs[0].pid]

    import questionary
    from questionary import Choice

    active = [p for p in procs if p.is_active]
    inactive = [p for p in procs if not p.is_active]
    ordered = active + inactive

    choices = []
    for p in ordered:
        marker = "▶" if p.is_active else "◌"
        label = f"{marker}  {p.display_name:<32}  PID={p.pid}  ({p.name})"
        # активные предотмечены
        choices.append(Choice(title=label, value=p.pid, checked=p.is_active))

    selected = questionary.checkbox(
        "Выберите процессы для параллельной записи "
        "(Space — отметить, Enter — подтвердить)",
        choices=choices,
        qmark="›",
    ).ask()

    return list(selected) if selected else []


def _label_for_pid(pid: int) -> str:
    try:
        from gigaam_transcriber.live.pickers import list_audio_processes
        for p in list_audio_processes():
            if p.pid == pid:
                return p.name
    except Exception:
        pass
    return f"pid_{pid}"


@app.command()
def main(
    pid: Optional[List[int]] = typer.Option(
        None, "--pid",
        help="PID процесса. Можно указать несколько раз: --pid 111 --pid 222.",
    ),
    list_procs: bool = typer.Option(False, "--list", help="Показать процессы и выйти."),
    config: str = typer.Option("config.yaml", "--config", "-c"),
) -> None:
    """Записать N аудио-потоков параллельно, разделяя одну модель."""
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

    pids: List[int] = list(pid) if pid else _pick_audio_processes_multi()
    if not pids:
        console.print("[dim](ничего не выбрано — выходим)[/dim]")
        return

    # дедуп с сохранением порядка
    seen = set()
    pids = [p for p in pids if not (p in seen or seen.add(p))]

    console.print(
        f"[dim]Загружаю модель один раз для {len(pids)} сессий…[/dim]"
    )
    transcriber = preload_transcriber(cfg)

    from gigaam_transcriber.live.multi_runner import (
        ThreadSafeTranscriber,
        run_multi_session_with_progress,
    )
    from gigaam_transcriber.live.session import LiveSession

    shared = ThreadSafeTranscriber(transcriber)

    # Дедуп PID на этом уровне не нужен — pids уже выше дедуплицированы
    # с сохранением порядка. Audio-mode без аудио-цепочки бессмыслен,
    # поэтому with_audio=True для всех.
    sessions = []
    for p in pids:
        sessions.append(
            LiveSession.create_audio(
                cfg=cfg,
                pid=p,
                source_label=_label_for_pid(p),
                transcriber=shared,
            )
        )

    run_multi_session_with_progress(sessions, cfg)


if __name__ == "__main__":
    app()
