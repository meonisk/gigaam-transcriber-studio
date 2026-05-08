"""Typer-подкоманда `gigaam-cli live …`.

Команды:
  audio    — захват аудио процесса + транскрипция
  window   — захват окна (видео+аудио) + транскрипция
  ls       — список процессов с аудио и захватываемых окон (отладка)
  tui      — отдельный live-TUI

Все команды Windows-only — на других ОС печатают понятную ошибку.
"""

from __future__ import annotations

import logging
import signal
import sys
import threading
import time
from pathlib import Path
from typing import List, Optional

import typer
from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text


console = Console()
err = Console(stderr=True)


live_app = typer.Typer(
    name="live",
    help="Live-режим: захват аудио процесса / окна с потоковой транскрипцией.",
    no_args_is_help=True,
)


def _check_windows() -> bool:
    if sys.platform != "win32":
        err.print("[red]Live-режим работает только на Windows.[/red]")
        return False
    return True


def _load_cfg(path: str = "config.yaml"):
    from gigaam_transcriber.config.manager import ConfigManager
    return ConfigManager(path)


# ── ls ──────────────────────────────────────────────────────────────────


@live_app.command("ls")
def cmd_ls() -> None:
    """Показать процессы с аудио-сессиями и окна для захвата."""
    if not _check_windows():
        raise typer.Exit(code=1)

    from .pickers import list_audio_processes, list_capture_windows

    procs = list_audio_processes()
    wins = list_capture_windows()

    t1 = Table(title="Аудио-сессии (pycaw)", show_lines=False)
    t1.add_column("PID", justify="right")
    t1.add_column("Имя процесса")
    t1.add_column("Display name")
    t1.add_column("Активна")
    if not procs:
        t1.add_row("-", "(пусто)", "", "")
    for p in procs:
        t1.add_row(str(p.pid), p.name, p.display_name, "▶" if p.is_active else "◌")
    console.print(t1)

    t2 = Table(title="Окна для захвата (pywin32)", show_lines=False)
    t2.add_column("HWND", justify="right")
    t2.add_column("PID", justify="right")
    t2.add_column("Размер")
    t2.add_column("Заголовок")
    if not wins:
        t2.add_row("-", "-", "-", "(пусто)")
    for w in wins:
        t2.add_row(str(w.hwnd), str(w.pid), f"{w.width}×{w.height}", w.title)
    console.print(t2)


# ── audio ───────────────────────────────────────────────────────────────


def _pick_audio_process() -> Optional[int]:
    """Интерактивный picker процесса. Возвращает PID или None при отмене."""
    from .pickers import list_audio_processes
    procs = list_audio_processes()
    if not procs:
        err.print("[yellow]Аудио-сессий не найдено. Проиграй звук в нужном "
                  "приложении и запусти снова.[/yellow]")
        return None

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        # без TTY — берём первый активный
        for p in procs:
            if p.is_active:
                return p.pid
        return procs[0].pid

    import questionary
    from questionary import Choice

    # активные сначала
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


@live_app.command("audio")
def cmd_audio(
    pid: Optional[int] = typer.Option(None, "--pid", help="PID процесса (если задан, picker не показывается)."),
    config: str = typer.Option("config.yaml", "--config", "-c"),
) -> None:
    """Захват аудио конкретного процесса + потоковая транскрипция."""
    if not _check_windows():
        raise typer.Exit(code=1)

    cfg = _load_cfg(config)

    if pid is None:
        pid = _pick_audio_process()
        if pid is None:
            console.print("[dim](отменено)[/dim]")
            return

    label = f"pid_{pid}"
    # лейбл получше: имя процесса
    try:
        from .pickers import list_audio_processes
        for p in list_audio_processes():
            if p.pid == pid:
                label = p.name
                break
    except Exception:
        pass

    from .session import LiveSession, open_in_explorer

    sess = LiveSession.create_audio(cfg=cfg, pid=pid, source_label=label)
    _run_session_with_progress(sess, cfg)


# ── window ──────────────────────────────────────────────────────────────


def _pick_window():
    """Возвращает WindowInfo или None."""
    from .pickers import list_capture_windows
    wins = list_capture_windows()
    if not wins:
        err.print("[yellow]Подходящих окон не найдено.[/yellow]")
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


@live_app.command("window")
def cmd_window(
    title: Optional[str] = typer.Option(None, "--title", help="Подстрока заголовка окна (без — picker)."),
    hwnd: Optional[int] = typer.Option(None, "--hwnd", help="HWND окна напрямую."),
    config: str = typer.Option("config.yaml", "--config", "-c"),
) -> None:
    """Захват видео окна + аудио процесса + транскрипция."""
    if not _check_windows():
        raise typer.Exit(code=1)

    cfg = _load_cfg(config)

    win = None
    if hwnd is not None:
        from .pickers import list_capture_windows
        for w in list_capture_windows():
            if w.hwnd == hwnd:
                win = w
                break
        if win is None:
            err.print(f"[red]HWND {hwnd} не найден среди видимых окон.[/red]")
            raise typer.Exit(code=1)
    elif title:
        from .pickers import find_window_by_title
        win = find_window_by_title(title)
        if win is None:
            err.print(f"[red]Окно с заголовком '{title}' не найдено.[/red]")
            raise typer.Exit(code=1)
    else:
        win = _pick_window()
        if win is None:
            console.print("[dim](отменено)[/dim]")
            return

    from .session import LiveSession

    sess = LiveSession.create_window(
        cfg=cfg, hwnd=win.hwnd, pid=win.pid, title=win.title,
    )
    _run_session_with_progress(sess, cfg)


# ── tui ─────────────────────────────────────────────────────────────────


@live_app.command("tui")
def cmd_tui(
    config: str = typer.Option("config.yaml", "--config", "-c"),
) -> None:
    """Полноэкранный live-TUI (Textual)."""
    if not _check_windows():
        raise typer.Exit(code=1)
    from .tui import LiveTuiApp
    LiveTuiApp(config_path=config).run()


# ── Helpers (CLI runner) ────────────────────────────────────────────────


def _run_session_with_progress(sess, cfg) -> None:
    """Запустить сессию и показывать live-таблицу до Ctrl+C."""
    stop_evt = threading.Event()

    def _on_signal(*_):
        stop_evt.set()

    # NOTE: на Windows SIGBREAK тоже может прилететь
    signal.signal(signal.SIGINT, _on_signal)
    try:
        signal.signal(signal.SIGBREAK, _on_signal)   # type: ignore[attr-defined]
    except Exception:
        pass

    try:
        sess.start()
    except Exception as exc:
        err.print(f"[red]Ошибка запуска: {exc}[/red]")
        raise typer.Exit(code=1)

    console.print(Panel.fit(
        f"[bold green]Запись началась[/bold green]\n"
        f"Сессия: [cyan]{sess.session_dir}[/cyan]\n"
        f"[dim]Ctrl+C — остановить и сохранить[/dim]",
        border_style="green",
    ))

    def _render() -> Table:
        snap = sess.snapshot()
        t = Table.grid(padding=(0, 2))
        t.add_column(justify="right", style="dim")
        t.add_column()
        t.add_row("Статус:", snap.state)
        t.add_row("Длительность:", f"{snap.duration_sec:6.1f}s")
        t.add_row("Сегментов:", f"{snap.segments_emitted}")
        t.add_row("Транскрибировано:", f"{snap.segments_transcribed}")
        t.add_row("В очереди:", f"{snap.queued}")
        bar = "█" * int(snap.rms * 20) + "·" * (20 - int(snap.rms * 20))
        speech = "▶ речь" if snap.is_speech else "◌ тишина"
        t.add_row("Уровень:", f"[{bar}] {speech}")
        if sess.mode == "window":
            t.add_row("Видео-кадров:", f"{snap.video_frames_written} (drop {snap.video_frames_dropped})")
        if snap.last_text:
            preview = snap.last_text[:80] + ("…" if len(snap.last_text) > 80 else "")
            t.add_row("Последний:", Text(preview, style="green"))
        return t

    try:
        with Live(_render(), refresh_per_second=4, console=console) as live:
            while not stop_evt.is_set():
                live.update(_render())
                time.sleep(0.25)
    except KeyboardInterrupt:
        pass

    console.print("[yellow]Останавливаю запись и дописываю транскрипцию…[/yellow]")
    out_dir = sess.stop()
    console.print(Panel.fit(
        f"[bold green]Готово[/bold green]\n"
        f"Папка сессии: [cyan]{out_dir}[/cyan]",
        border_style="green",
    ))
    if bool(cfg.get("live.ui.auto_open_session_dir", True)):
        from .session import open_in_explorer
        open_in_explorer(out_dir)
