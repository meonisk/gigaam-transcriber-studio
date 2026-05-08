"""Live-TUI на Textual: выбор источника, индикаторы записи и live-лог
транскрипции. Запускается через `gigaam-cli live tui`.

Вкладки:
  Источник       — radio (Процесс / Окно), таблица процессов и окон
  Сегментация    — параметры VAD
  Видео          — для режима «Окно»
  Запись         — кнопка старт/стоп, RMS-bar, счётчики, live-транскрипт
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path
from typing import Dict, List, Optional

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.reactive import reactive
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    Log,
    RadioButton,
    RadioSet,
    Static,
    TabbedContent,
    TabPane,
)


from gigaam_transcriber.config.manager import ConfigManager


class LiveTuiApp(App):
    """Live-режим Textual TUI."""

    TITLE = "GigaAM Live"
    SUB_TITLE = "Запись приложения / окна с транскрипцией"

    CSS = """
    Screen { background: $surface; }
    TabbedContent { height: 1fr; }
    .pane-pad { padding: 1 2; }
    .field-label { padding: 1 0 0 0; color: $text-muted; }

    #src_table {
        height: 1fr;
        border: round $primary;
    }

    #rec_log {
        height: 1fr;
        border: round $accent;
    }

    #rms_bar {
        height: 3;
        border: round $accent;
        padding: 1 1;
    }

    #status_panel {
        border: round $primary;
        padding: 1 2;
        height: auto;
    }

    .big_btn {
        width: 24;
        margin: 1 0;
    }
    """

    BINDINGS = [
        Binding("ctrl+r", "start_recording", "Старт"),
        Binding("ctrl+s", "stop_recording", "Стоп"),
        Binding("q", "quit", "Выход"),
    ]

    rec_state: reactive[str] = reactive("idle")     # idle | running | stopping | stopped

    def __init__(self, *, config_path: str = "config.yaml") -> None:
        super().__init__()
        self.cfg = ConfigManager(config_path)
        self._mode = "audio"                       # "audio" | "window"
        self._session = None                        # LiveSession instance
        self._poll_timer = None
        self._procs: List = []
        self._wins: List = []

    # ── Layout ───────────────────────────────────────────────────────────

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with TabbedContent(initial="t_source"):
            with TabPane("Источник", id="t_source"):
                with Vertical(classes="pane-pad"):
                    yield Label("Режим записи:", classes="field-label")
                    with RadioSet(id="mode_radio"):
                        yield RadioButton("Процесс (только аудио)", id="mode_audio", value=True)
                        yield RadioButton("Окно (видео + аудио)", id="mode_window")
                    yield Label("Источник:", classes="field-label")
                    yield DataTable(id="src_table", cursor_type="row")
                    yield Button("🔄 Обновить список", id="refresh_btn")

            with TabPane("Сегментация", id="t_seg"):
                seg = self.cfg.get("live.segmenter", {}) or {}
                with Vertical(classes="pane-pad"):
                    yield Label("speech_threshold (0..1):", classes="field-label")
                    yield Input(value=str(seg.get("speech_threshold", 0.5)), id="seg_thr")
                    yield Label("min_silence_ms:", classes="field-label")
                    yield Input(value=str(seg.get("min_silence_ms", 400)), id="seg_sil")
                    yield Label("min_segment_sec:", classes="field-label")
                    yield Input(value=str(seg.get("min_segment_sec", 3.0)), id="seg_min")
                    yield Label("max_segment_sec:", classes="field-label")
                    yield Input(value=str(seg.get("max_segment_sec", 25.0)), id="seg_max")
                    yield Label("pad_ms:", classes="field-label")
                    yield Input(value=str(seg.get("pad_ms", 200)), id="seg_pad")

            with TabPane("Видео", id="t_video"):
                v = self.cfg.get("live.video", {}) or {}
                with Vertical(classes="pane-pad"):
                    yield Label("fps:", classes="field-label")
                    yield Input(value=str(v.get("fps", 30)), id="vid_fps")
                    yield Label("crf (ниже = лучше качество):", classes="field-label")
                    yield Input(value=str(v.get("crf", 23)), id="vid_crf")
                    yield Label("preset (ultrafast..veryslow):", classes="field-label")
                    yield Input(value=str(v.get("preset", "medium")), id="vid_preset")
                    yield Label("max_height (0 = native):", classes="field-label")
                    yield Input(value=str(v.get("max_height", 1080)), id="vid_maxh")

            with TabPane("Запись", id="t_rec"):
                with Vertical(classes="pane-pad"):
                    with Horizontal():
                        yield Button("🔴 Начать", id="start_btn", classes="big_btn", variant="error")
                        yield Button("⏹ Стоп", id="stop_btn", classes="big_btn", disabled=True)
                    yield Static("Статус: ожидание", id="status_panel")
                    yield Static("Уровень: [····················] ◌", id="rms_bar")
                    yield Label("Live-транскрипт:", classes="field-label")
                    yield Log(id="rec_log", highlight=False, max_lines=2000)

        yield Footer()

    # ── Lifecycle ────────────────────────────────────────────────────────

    def on_mount(self) -> None:
        self._populate_source_table()
        self._poll_timer = self.set_interval(0.25, self._poll)

    def _populate_source_table(self) -> None:
        from .pickers import list_audio_processes, list_capture_windows
        table = self.query_one("#src_table", DataTable)
        table.clear(columns=True)
        if self._mode == "audio":
            self._procs = list_audio_processes()
            table.add_columns("PID", "Имя", "Display", "Активна")
            for p in self._procs:
                table.add_row(
                    str(p.pid),
                    p.name,
                    p.display_name,
                    "▶" if p.is_active else "◌",
                )
        else:
            self._wins = list_capture_windows()
            table.add_columns("HWND", "PID", "Размер", "Заголовок")
            for w in self._wins:
                table.add_row(
                    str(w.hwnd), str(w.pid), f"{w.width}×{w.height}", w.title,
                )

    def on_radio_set_changed(self, event: RadioSet.Changed) -> None:
        if event.radio_set.id != "mode_radio":
            return
        pressed = event.pressed
        if pressed.id == "mode_audio":
            self._mode = "audio"
        elif pressed.id == "mode_window":
            self._mode = "window"
        self._populate_source_table()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "refresh_btn":
            self._populate_source_table()
        elif bid == "start_btn":
            self.action_start_recording()
        elif bid == "stop_btn":
            self.action_stop_recording()

    # ── Actions ──────────────────────────────────────────────────────────

    def action_start_recording(self) -> None:
        if self.rec_state == "running":
            return

        # применить значения сегментера/видео в cfg в памяти (без save)
        try:
            self.cfg.set("live.segmenter.speech_threshold", float(self.query_one("#seg_thr", Input).value))
            self.cfg.set("live.segmenter.min_silence_ms", int(float(self.query_one("#seg_sil", Input).value)))
            self.cfg.set("live.segmenter.min_segment_sec", float(self.query_one("#seg_min", Input).value))
            self.cfg.set("live.segmenter.max_segment_sec", float(self.query_one("#seg_max", Input).value))
            self.cfg.set("live.segmenter.pad_ms", int(float(self.query_one("#seg_pad", Input).value)))
            self.cfg.set("live.video.fps", int(float(self.query_one("#vid_fps", Input).value)))
            self.cfg.set("live.video.crf", int(float(self.query_one("#vid_crf", Input).value)))
            self.cfg.set("live.video.preset", str(self.query_one("#vid_preset", Input).value))
            self.cfg.set("live.video.max_height", int(float(self.query_one("#vid_maxh", Input).value)))
        except (ValueError, TypeError) as exc:
            self._notify(f"Ошибка в полях: {exc}", error=True)
            return

        table = self.query_one("#src_table", DataTable)
        if table.cursor_row is None or table.cursor_row < 0:
            self._notify("Выберите строку в таблице источника.", error=True)
            return

        from .session import LiveSession

        try:
            if self._mode == "audio":
                if table.cursor_row >= len(self._procs):
                    self._notify("Строка вне диапазона.", error=True)
                    return
                p = self._procs[table.cursor_row]
                self._session = LiveSession.create_audio(
                    cfg=self.cfg, pid=p.pid, source_label=p.name,
                    on_segment_done=self._on_segment_done_threadsafe,
                )
            else:
                if table.cursor_row >= len(self._wins):
                    self._notify("Строка вне диапазона.", error=True)
                    return
                w = self._wins[table.cursor_row]
                self._session = LiveSession.create_window(
                    cfg=self.cfg, hwnd=w.hwnd, pid=w.pid, title=w.title,
                    on_segment_done=self._on_segment_done_threadsafe,
                )
            self._session.start()
        except Exception as exc:
            self._notify(f"Ошибка запуска: {exc}", error=True)
            self._session = None
            return

        self.rec_state = "running"
        self.query_one("#start_btn", Button).disabled = True
        self.query_one("#stop_btn", Button).disabled = False
        log = self.query_one("#rec_log", Log)
        log.clear()
        log.write_line(f"[start] → {self._session.session_dir}")

    def action_stop_recording(self) -> None:
        if self._session is None or self.rec_state != "running":
            return
        self.rec_state = "stopping"
        self._stop_in_thread()

    @work(thread=True)
    def _stop_in_thread(self) -> None:
        sess = self._session
        try:
            out = sess.stop() if sess else None
        except Exception as exc:
            self.call_from_thread(self._notify, f"Ошибка остановки: {exc}", True)
            out = None
        self.call_from_thread(self._on_stopped, out)

    def _on_stopped(self, out: Optional[Path]) -> None:
        self.rec_state = "stopped"
        self.query_one("#start_btn", Button).disabled = False
        self.query_one("#stop_btn", Button).disabled = True
        log = self.query_one("#rec_log", Log)
        if out is not None:
            log.write_line(f"[stop] готово → {out}")
            if bool(self.cfg.get("live.ui.auto_open_session_dir", True)):
                from .session import open_in_explorer
                open_in_explorer(out)

    def _on_segment_done_threadsafe(self, rec: Dict) -> None:
        # вызывается из транскрибер-треда — переключаемся на UI-тред
        try:
            self.call_from_thread(self._append_transcript, rec)
        except Exception:
            pass

    def _append_transcript(self, rec: Dict) -> None:
        log = self.query_one("#rec_log", Log)
        line = f"[{rec.get('start_fmt','?')} → {rec.get('end_fmt','?')}] {rec.get('text','')}"
        log.write_line(line)

    # ── Polling ──────────────────────────────────────────────────────────

    def _poll(self) -> None:
        if self._session is None:
            return
        snap = self._session.snapshot()
        # RMS bar
        n = max(0, min(20, int(snap.rms * 20)))
        bar = "█" * n + "·" * (20 - n)
        speech = "▶ речь" if snap.is_speech else "◌ тишина"
        self.query_one("#rms_bar", Static).update(f"Уровень: [{bar}] {speech}")

        lines = [
            f"Статус: {snap.state}",
            f"Длительность: {snap.duration_sec:6.1f}s",
            f"Сегментов: {snap.segments_emitted}  · "
            f"транскрибировано: {snap.segments_transcribed}  · "
            f"в очереди: {snap.queued}",
        ]
        if self._session.mode == "window":
            lines.append(
                f"Видео: записано {snap.video_frames_written} кадров "
                f"(drop {snap.video_frames_dropped})"
            )
        if snap.error:
            lines.append(f"[red]Ошибка:[/red] {snap.error}")
        self.query_one("#status_panel", Static).update("\n".join(lines))

    def _notify(self, msg: str, error: bool = False) -> None:
        try:
            self.notify(msg, severity="error" if error else "information")
        except Exception:
            log = self.query_one("#rec_log", Log)
            log.write_line(f"[notice] {msg}")
