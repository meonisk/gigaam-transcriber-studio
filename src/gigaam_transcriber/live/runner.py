"""Общий runner для CLI-launcher'ов live-режима.

Используется и в run_live_audio.py, и в run_live_window.py — содержит
платформенную проверку и Rich-цикл с поллингом snapshot()→рендер.
"""

from __future__ import annotations

import signal
import sys
import threading
import time

from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text


_console = Console()
_err = Console(stderr=True)


def check_windows() -> bool:
    if sys.platform != "win32":
        _err.print("[red]Live-режим работает только на Windows.[/red]")
        return False
    return True


def run_session_with_progress(sess, cfg) -> None:
    """Запустить сессию и показывать live-таблицу до Ctrl+C."""
    stop_evt = threading.Event()

    def _on_signal(*_):
        stop_evt.set()

    signal.signal(signal.SIGINT, _on_signal)
    try:
        signal.signal(signal.SIGBREAK, _on_signal)   # type: ignore[attr-defined]
    except Exception:
        pass

    try:
        sess.start()
    except Exception as exc:
        _err.print(f"[red]Ошибка запуска: {exc}[/red]")
        raise SystemExit(1)

    _console.print(Panel.fit(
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
            t.add_row(
                "Видео-кадров:",
                f"{snap.video_frames_written} (drop {snap.video_frames_dropped})",
            )
        if snap.last_text:
            preview = snap.last_text[:80] + ("…" if len(snap.last_text) > 80 else "")
            t.add_row("Последний:", Text(preview, style="green"))
        return t

    try:
        with Live(_render(), refresh_per_second=4, console=_console) as live:
            while not stop_evt.is_set():
                live.update(_render())
                time.sleep(0.25)
    except KeyboardInterrupt:
        pass

    _console.print("[yellow]Останавливаю запись и дописываю транскрипцию…[/yellow]")
    out_dir = sess.stop()
    _console.print(Panel.fit(
        f"[bold green]Готово[/bold green]\n"
        f"Папка сессии: [cyan]{out_dir}[/cyan]",
        border_style="green",
    ))
    if bool(cfg.get("live.ui.auto_open_session_dir", True)):
        from gigaam_transcriber.live.session import open_in_explorer
        open_in_explorer(out_dir)
