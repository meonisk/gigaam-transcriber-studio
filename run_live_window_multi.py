"""Параллельный live-захват нескольких окон (видео+аудио) с одной общей моделью.

Каждое выбранное окно пишется в свою папку сессии:
    final.mp4 (видео+аудио), session.wav (исходный звук в полном качестве),
    сегменты, transcript.{txt,json,srt}.

Модель GigaAM грузится ОДИН раз и шарится между всеми сессиями через
ThreadSafeTranscriber-прокси (сериализующий мьютекс).

⚠ Заметка по ресурсам: каждое окно поднимает свой ffmpeg-процесс. Для
NVENC у потребительских GPU есть лимит одновременных энкодинг-сессий
(обычно 3–5 без NVENC-патча). Если один из ffmpeg-ов не поднимется —
поставьте `live.video.encoder: libx264` в config.yaml для CPU-кодирования
без лимитов.

Использование:
    python run_live_window_multi.py                       # multi-select picker
    python run_live_window_multi.py --hwnd 111 --hwnd 222 # сразу по HWND
    python run_live_window_multi.py --list                # показать окна и выйти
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


def _pick_windows_multi():
    """Multi-select picker. Возвращает список WindowInfo."""
    from gigaam_transcriber.live.pickers import list_capture_windows

    wins = list_capture_windows()
    if not wins:
        err_console.print("[yellow]Подходящих окон не найдено.[/yellow]")
        return []

    # без TTY — берём первое окно
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return wins[:1]

    import questionary
    from questionary import Choice

    choices = []
    for w in wins:
        title = (w.title[:48] + "…") if len(w.title) > 49 else w.title
        label = f"{title:<50}  {w.width}×{w.height}  PID={w.pid}"
        choices.append(Choice(title=label, value=w))

    selected = questionary.checkbox(
        "Выберите окна для параллельной записи "
        "(Space — отметить, Enter — подтвердить)",
        choices=choices,
        qmark="›",
    ).ask()

    return list(selected) if selected else []


def _find_window_by_hwnd(hwnd: int):
    from gigaam_transcriber.live.pickers import list_capture_windows
    for w in list_capture_windows():
        if w.hwnd == hwnd:
            return w
    return None


@app.command()
def main(
    hwnd: Optional[List[int]] = typer.Option(
        None, "--hwnd",
        help="HWND окна. Можно указать несколько раз: --hwnd 111 --hwnd 222.",
    ),
    list_wins: bool = typer.Option(False, "--list", help="Показать окна и выйти."),
    config: str = typer.Option("config.yaml", "--config", "-c"),
) -> None:
    """Записать N окон параллельно (видео+аудио), разделяя одну модель."""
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

    wins: list = []
    if hwnd:
        for h in hwnd:
            w = _find_window_by_hwnd(h)
            if w is None:
                err_console.print(f"[red]HWND {h} не найден среди видимых окон.[/red]")
                raise typer.Exit(1)
            wins.append(w)
    else:
        wins = _pick_windows_multi()

    if not wins:
        console.print("[dim](ничего не выбрано — выходим)[/dim]")
        return

    # дедуп по HWND с сохранением порядка
    seen = set()
    unique = []
    for w in wins:
        if w.hwnd not in seen:
            seen.add(w.hwnd)
            unique.append(w)
    wins = unique

    console.print(
        f"[dim]Загружаю модель один раз для {len(wins)} сессий…[/dim]"
    )
    transcriber = preload_transcriber(cfg)

    from gigaam_transcriber.live.multi_runner import (
        ThreadSafeTranscriber,
        dedup_audio_pids,
        run_multi_session_with_progress,
    )
    from gigaam_transcriber.live.session import LiveSession

    shared = ThreadSafeTranscriber(transcriber)

    # Несколько окон одного браузера/мессенджера делят один аудиосервис —
    # два proc-tap к одному PID либо падают, либо оба сваливаются в
    # системный loopback и пишут идентичное аудио. Поэтому звук пишет одна
    # сессия группы (первая по порядку), остальные — только видео.
    specs = dedup_audio_pids([{"win": w, "pid": w.pid} for w in wins])
    audio_off = [s["win"] for s in specs if not s["with_audio"]]
    if audio_off:
        console.print(
            "[yellow]⚠ Окна делят один аудио-источник (общий процесс): "
            f"{len(audio_off)} сессий запишутся БЕЗ аудио (только видео), "
            "чтобы не дублировать звук и не словить краш proc-tap.[/yellow]"
        )

    sessions = []
    for spec in specs:
        w = spec["win"]
        sessions.append(
            LiveSession.create_window(
                cfg=cfg,
                hwnd=w.hwnd,
                pid=w.pid,
                title=w.title,
                transcriber=shared,
                with_audio=spec["with_audio"],
            )
        )

    run_multi_session_with_progress(sessions, cfg)


if __name__ == "__main__":
    app()
