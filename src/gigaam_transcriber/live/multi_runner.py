"""Параллельный запуск нескольких LiveSession с одной общей моделью.

Каждая сессия пишет свою аудио-дорожку в свою папку (session.wav,
сегменты, транскрипт). Все сессии шарят один экземпляр Transcriber через
``ThreadSafeTranscriber``-прокси: вызовы ``transcribe(...)`` сериализуются
на общем мьютексе, чтобы не порушить состояние модели (PyTorch-инференс
не thread-safe; ONNX в нашей обёртке тоже не предполагает конкурентных
вызовов).

UI — общая Rich-таблица «по строке на сессию». Ctrl+C останавливает все
сессии одновременно (стопаем в параллельных тредах, чтобы не ждать
последовательно пока один воркер сначала добьёт свою очередь).
"""

from __future__ import annotations

import logging
import signal
import threading
import time
from pathlib import Path
from typing import Iterable, List, Sequence

from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.table import Table


log = logging.getLogger(__name__)

_console = Console()
_err = Console(stderr=True)


def dedup_audio_pids(specs):
    """Отметить какие источники должны иметь аудио-цепочку.

    Принимает список dict-ов с ключом ``pid`` (может быть ``None`` —
    тогда захват пойдёт через системный loopback). Возвращает тот же
    список, обогащённый ключом ``with_audio``: True для первого вхождения
    каждого PID и для всех ``pid is None`` (но среди None оставляем тоже
    лишь первый — иначе будет N одинаковых системных loopback-записей).

    Используется multi-launcher'ами и GUI: несколько окон одного браузера
    делят один аудио-сервис, два независимых ProcessAudioCapture для одного
    PID конфликтуют (либо падают, либо оба падают на системный loopback и
    пишут одинаковое аудио). Поэтому звук поднимаем только в одной сессии
    группы, остальные — video-only.
    """
    seen_pids = set()
    seen_loopback = False
    out = []
    for spec in specs:
        spec = dict(spec)
        pid = spec.get("pid")
        if pid is None:
            with_audio = not seen_loopback
            seen_loopback = True
        else:
            with_audio = pid not in seen_pids
            seen_pids.add(pid)
        spec["with_audio"] = with_audio
        out.append(spec)
    return out


class ThreadSafeTranscriber:
    """Сериализующий прокси над ``Transcriber``.

    TranscribeWorker дёргает только ``transcribe(path)`` — этот метод
    оборачиваем мьютексом. Остальные атрибуты прокидываем напрямую через
    ``__getattr__`` (вызывается лишь когда атрибут не найден на прокси).
    """

    def __init__(self, inner) -> None:
        self._inner = inner
        self._lock = threading.Lock()

    def transcribe(self, audio_path):
        with self._lock:
            return self._inner.transcribe(audio_path)

    def transcribe_batch(self, audio_paths, **kw):
        with self._lock:
            return self._inner.transcribe_batch(audio_paths, **kw)

    def __getattr__(self, name):
        # вызывается только если атрибут не найден на самом прокси
        return getattr(self._inner, name)


def _label(sess) -> str:
    raw = getattr(sess, "source_label", "") or ""
    if len(raw) > 24:
        return raw[:23] + "…"
    return raw or "—"


def run_multi_session_with_progress(sessions: Sequence, cfg) -> List[Path]:
    """Запустить несколько LiveSession параллельно и показывать общий live-стол.

    Возвращает список путей к папкам сессий (в том же порядке, что и вход).
    Сессии, которые не смогли стартовать, в выводе отмечены, и для них
    путь — ``None`` в финальном принте.
    """
    stop_evt = threading.Event()

    def _on_signal(*_):
        stop_evt.set()

    signal.signal(signal.SIGINT, _on_signal)
    try:
        signal.signal(signal.SIGBREAK, _on_signal)   # type: ignore[attr-defined]
    except Exception:
        pass

    started = []
    failed = []
    for s in sessions:
        try:
            s.start()
            started.append(s)
        except Exception as exc:
            failed.append((s, exc))
            _err.print(f"[red]Не запустилось «{s.source_label}»: {exc}[/red]")

    if not started:
        _err.print("[red]Ни одна сессия не стартовала.[/red]")
        return []

    _console.print(Panel.fit(
        f"[bold green]Записываю {len(started)} аудио-поток(ов) параллельно[/bold green]\n"
        + "\n".join(
            f"  • [cyan]{s.session_dir}[/cyan]" for s in started
        )
        + "\n[dim]Ctrl+C — остановить все и сохранить транскрипты[/dim]",
        border_style="green",
    ))

    has_window = any(getattr(s, "mode", "audio") == "window" for s in started)

    def _render() -> Table:
        t = Table(
            show_header=True,
            header_style="bold",
            expand=False,
            padding=(0, 1),
        )
        t.add_column("#", justify="right", style="dim", no_wrap=True)
        t.add_column("Источник", no_wrap=True)
        t.add_column("Статус", no_wrap=True)
        t.add_column("Длит.", justify="right", no_wrap=True)
        t.add_column("Сегм. ✓ / Σ / queue", justify="right", no_wrap=True)
        if has_window:
            t.add_column("Видео-кадров", justify="right", no_wrap=True)
        t.add_column("Уровень", no_wrap=True)
        t.add_column("Последний", overflow="fold")

        for idx, s in enumerate(started, 1):
            snap = s.snapshot()
            bar_n = max(0, min(20, int(snap.rms * 20)))
            bar = "█" * bar_n + "·" * (20 - bar_n)
            speech = "▶" if snap.is_speech else "◌"
            preview = snap.last_text or ""
            if len(preview) > 60:
                preview = preview[:59] + "…"
            row = [
                str(idx),
                _label(s),
                snap.state,
                f"{snap.duration_sec:5.1f}s",
                f"{snap.segments_transcribed}/{snap.segments_emitted}/{snap.queued}",
            ]
            if has_window:
                if getattr(s, "mode", "audio") == "window":
                    row.append(
                        f"{snap.video_frames_written} (drop {snap.video_frames_dropped})"
                    )
                else:
                    row.append("—")
            row += [f"[{bar}] {speech}", preview]
            t.add_row(*row)
        return t

    try:
        with Live(_render(), refresh_per_second=4, console=_console) as live:
            while not stop_evt.is_set():
                live.update(_render())
                time.sleep(0.25)
    except KeyboardInterrupt:
        pass

    _console.print(
        "[yellow]Останавливаю все записи и дописываю транскрипцию "
        "(модель общая — сегменты обрабатываются по очереди)…[/yellow]"
    )

    # Стопаем сессии параллельно: каждая в своём треде делает sequential
    # winddown (capture → consumer → worker drain). Воркеры разных сессий
    # шарят transcribe-lock, так что фактическая транскрипция всё равно
    # сериализуется — но запись в WAV/json/srt и закрытие captures идут
    # одновременно.
    threads = [
        threading.Thread(
            target=_safe_stop, args=(s,), name=f"stop-{idx}", daemon=False,
        )
        for idx, s in enumerate(started, 1)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    out_dirs = [s.session_dir for s in started]
    summary = Table.grid(padding=(0, 2))
    summary.add_column(justify="right", style="dim")
    summary.add_column()
    for idx, s in enumerate(started, 1):
        summary.add_row(f"#{idx}", f"[cyan]{s.session_dir}[/cyan]")
    _console.print(Panel(summary, title="[bold green]Готово[/bold green]", border_style="green"))

    if bool(cfg.get("live.ui.auto_open_session_dir", True)):
        from .session import open_in_explorer
        # открываем только первую — иначе спам окон Проводника
        if out_dirs:
            open_in_explorer(out_dirs[0])

    return out_dirs


def _safe_stop(sess) -> None:
    try:
        sess.stop()
    except Exception:
        log.exception("session stop failed: %s", getattr(sess, "source_label", ""))
