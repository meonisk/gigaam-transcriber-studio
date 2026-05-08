"""Textual TUI — тонкий слой над core.pipeline.

UI сводит виджеты к ConfigManager и зовёт run_pipeline_batch. Никакой
бизнес-логики (сборка артефактов, кэш, файл-коллектор) в этом файле нет.

Tabs:
    Файл              — путь к источнику, рекурсивный обход папки, --force
    Модель            — выбор v3_*, описание справа в реальном времени
    Сегментация       — target / min / max / silence / pad
    Производительность — backend / device
    Запуск            — кнопка, прогресс, лог пайплайна

Hotkeys:
    Ctrl+R   запустить пайплайн
    Ctrl+S   сохранить выбор в config.yaml
    Tab      переход между вкладками
    q        выход
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import (
    Button,
    Footer,
    Header,
    Input,
    Label,
    Log,
    ProgressBar,
    RadioButton,
    RadioSet,
    Static,
    Switch,
    TabbedContent,
    TabPane,
)

from gigaam_transcriber.config.catalog import (
    DEFAULT_RECOMMENDED,
    MODEL_INFO,
    ORDERED_VERSIONS,
    is_cached,
)
from gigaam_transcriber.config.manager import ConfigManager
from gigaam_transcriber.core.converter import collect_files
from gigaam_transcriber.core.pipeline import (
    format_duration,
    run_pipeline_batch,
)
from gigaam_transcriber.core.progress import ProgressEvent, STAGE_LABEL


# ── App ─────────────────────────────────────────────────────────────────────


class GigaAMTUI(App):
    """Full-screen TUI for GigaAM transcription."""

    TITLE = "GigaAM Transcriber"
    SUB_TITLE = "TUI · Textual"

    CSS = """
    Screen {
        background: $surface;
    }

    TabbedContent {
        height: 1fr;
    }

    .pane-pad {
        padding: 1 2;
    }

    .field-label {
        padding: 1 0 0 0;
        color: $text-muted;
    }

    #model_radio {
        width: 28;
        border: round $primary;
        padding: 0 1;
    }

    #model_help {
        height: 1fr;
        padding: 1 2;
        border: round $accent;
        background: $boost;
    }

    #run_log {
        height: 1fr;
        border: round $accent;
    }

    #progress {
        height: 3;
        margin: 1 0;
    }

    #stage_label {
        color: $accent;
        padding: 0 1;
    }

    #run_btn {
        width: 32;
        margin: 1 0;
    }

    .row {
        height: 3;
        align: left middle;
    }

    .row Static {
        padding: 0 1;
    }

    Input {
        width: 24;
    }

    RadioSet {
        border: round $primary;
        padding: 0 1;
        height: auto;
        width: auto;
    }
    """

    BINDINGS = [
        Binding("ctrl+r", "run_pipeline", "Запустить", priority=True),
        Binding("ctrl+s", "save_config", "Сохранить"),
        Binding("q", "quit", "Выход"),
    ]

    def __init__(self, cfg: ConfigManager):
        super().__init__()
        self.cfg = cfg
        self._selected_model = self._initial_model()

    def _initial_model(self) -> str:
        v = str(self.cfg.get("model.version", DEFAULT_RECOMMENDED))
        if v not in MODEL_INFO or not MODEL_INFO[v].asr_ready:
            v = DEFAULT_RECOMMENDED
        return v

    # ── Layout ──────────────────────────────────────────────────────────────

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)

        with TabbedContent(initial="files"):
            with TabPane("Файл", id="files"):
                yield from self._compose_files()
            with TabPane("Модель", id="model"):
                yield from self._compose_model()
            with TabPane("Сегментация", id="seg"):
                yield from self._compose_seg()
            with TabPane("Производительность", id="perf"):
                yield from self._compose_perf()
            with TabPane("Запуск", id="run"):
                yield from self._compose_run()

        yield Footer()

    def _compose_files(self) -> ComposeResult:
        with VerticalScroll(classes="pane-pad"):
            yield Static("[b]Источник[/b]", classes="field-label")
            yield Input(
                placeholder="data/lecture.mp3 или папка",
                id="input_path",
            )
            yield Static(
                "[dim]Поддерживаются: .mp3 .wav .m4a .aac .mp4 .mkv .ogg .flac …[/dim]",
                classes="field-label",
            )
            with Horizontal(classes="row"):
                yield Switch(id="recursive", value=False)
                yield Static("Рекурсивно по папке", classes="field-label")
            with Horizontal(classes="row"):
                yield Switch(id="force_cache", value=False)
                yield Static("Игнорировать кэш (--force)", classes="field-label")

            yield Static("\n[b]Куда сохранять[/b]", classes="field-label")
            yield Input(
                value=str(self.cfg.get("output.dir", "./output")),
                placeholder="./output",
                id="out_path",
            )

    def _compose_model(self) -> ComposeResult:
        radios = [
            RadioButton(
                f"{v}{'  ✓' if is_cached(v) else ''}"
                + ("  (SSL)" if not MODEL_INFO[v].asr_ready else ""),
                id=f"mdl_{v}",
                value=(v == self._selected_model),
            )
            for v in ORDERED_VERSIONS
        ]
        with Horizontal(classes="pane-pad"):
            yield RadioSet(*radios, id="model_radio")
            yield Static(self._render_model_help(self._selected_model), id="model_help")

    def _render_model_help(self, version: str) -> str:
        m = MODEL_INFO[version]
        cached = "[green]✓ скачано[/green]" if is_cached(version) else "[dim]не скачано[/dim]"
        warn = (
            "\n[red]⚠ Это foundation-модель (SSL). Текста не вернёт — выберите ASR.[/red]"
            if not m.asr_ready
            else ""
        )
        return (
            f"[b cyan]{m.version}[/b cyan]   ({m.family} · декодер: {m.decoder})\n"
            f"Скорость: {m.speed}    VRAM: {m.vram_gb}    {cached}\n"
            f"E2E (пунктуация/нормализация): {'[green]✓[/green]' if m.e2e else '—'}\n\n"
            f"{m.long_help}"
            f"{warn}"
        )

    def _compose_seg(self) -> ComposeResult:
        seg = self.cfg.data["segmenter"]
        with VerticalScroll(classes="pane-pad"):
            yield Static("[b]silero-vad умная нарезка[/b]", classes="field-label")
            yield Static(
                "[dim]Алгоритм находит паузы и режет так, чтобы чанки были близки к "
                "target и никогда не обрывались посреди слова.[/dim]",
                classes="field-label",
            )

            yield Static("\nЦелевая длина чанка, сек:", classes="field-label")
            yield Input(value=str(seg["target_seconds"]), id="seg_target", type="number")

            yield Static("Минимальная длина, сек:", classes="field-label")
            yield Input(value=str(seg["min_seconds"]), id="seg_min", type="number")

            yield Static("Максимальная длина (форс-кат), сек:", classes="field-label")
            yield Input(value=str(seg["max_seconds"]), id="seg_max", type="number")

            yield Static("Минимальная пауза для разреза, мс:", classes="field-label")
            yield Input(value=str(seg["min_silence_ms"]), id="seg_silence", type="integer")

            yield Static("Padding по краям, мс:", classes="field-label")
            yield Input(value=str(seg["pad_ms"]), id="seg_pad", type="integer")

            yield Static("\nДвижок:", classes="field-label")
            engine = str(seg.get("engine", "silero"))
            yield RadioSet(
                RadioButton("silero (умная)", id="eng_silero", value=(engine == "silero")),
                RadioButton("fixed (по времени)", id="eng_fixed", value=(engine == "fixed")),
                id="seg_engine",
            )

    def _compose_perf(self) -> ComposeResult:
        backend = str(self.cfg.get("model.backend", "auto"))
        device = str(self.cfg.get("model.device", "auto"))
        with VerticalScroll(classes="pane-pad"):
            yield Static("[b]Backend инференса[/b]", classes="field-label")
            yield Static(
                "[dim]auto: ONNX, если экспортирован — иначе PyTorch.\n"
                "torch: всегда PyTorch.\n"
                "onnx:  только ONNX (требует `gigaam-cli export-onnx <version>`).[/dim]",
                classes="field-label",
            )
            yield RadioSet(
                RadioButton("auto", id="be_auto", value=(backend == "auto")),
                RadioButton("torch", id="be_torch", value=(backend == "torch")),
                RadioButton("onnx", id="be_onnx", value=(backend == "onnx")),
                id="backend_set",
            )

            yield Static("\n[b]Устройство[/b]", classes="field-label")
            yield RadioSet(
                RadioButton("auto", id="dv_auto", value=(device == "auto")),
                RadioButton("cpu", id="dv_cpu", value=(device == "cpu")),
                RadioButton("cuda", id="dv_cuda", value=(device == "cuda")),
                id="device_set",
            )

    def _compose_run(self) -> ComposeResult:
        with Vertical(classes="pane-pad"):
            with Horizontal():
                yield Button("▶ Запустить пайплайн (Ctrl+R)", id="run_btn", variant="primary")
                yield Static(" ")
                yield Button("Сохранить выбор (Ctrl+S)", id="save_btn", variant="default")
            yield Static("", id="stage_label")
            yield ProgressBar(total=100, id="progress", show_eta=True)
            yield Log(id="run_log", highlight=True)

    # ── Events ──────────────────────────────────────────────────────────────

    def on_radio_set_changed(self, event: RadioSet.Changed) -> None:
        if event.radio_set.id == "model_radio":
            pressed_id = event.pressed.id or ""
            if pressed_id.startswith("mdl_"):
                version = pressed_id[len("mdl_"):]
                self._selected_model = version
                self.query_one("#model_help", Static).update(
                    self._render_model_help(version)
                )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "run_btn":
            self.action_run_pipeline()
        elif event.button.id == "save_btn":
            self.action_save_config()

    # ── Actions ─────────────────────────────────────────────────────────────

    def action_run_pipeline(self) -> None:
        try:
            self._capture_into_cfg()
        except ValueError as exc:
            self.notify(str(exc), severity="error", timeout=6)
            return

        path_str = self.query_one("#input_path", Input).value.strip()
        if not path_str:
            self.notify("Укажите путь к файлу или папке.", severity="error")
            self.query_one(TabbedContent).active = "files"
            return
        path = Path(path_str).expanduser().resolve()
        if not path.exists():
            self.notify(f"Не найдено: {path}", severity="error")
            return

        m = MODEL_INFO[self._selected_model]
        if not m.asr_ready:
            self.notify(
                f"{m.version} — SSL модель, текста не возвращает. "
                f"Выберите ASR-вариант.",
                severity="error",
                timeout=6,
            )
            self.query_one(TabbedContent).active = "model"
            return

        self.query_one(TabbedContent).active = "run"
        log = self.query_one("#run_log", Log)
        progress = self.query_one("#progress", ProgressBar)
        progress.update(total=100, progress=0)
        log.clear()
        log.write_line(
            f"▶ {path.name}  ·  модель {m.version}  ·  "
            f"backend {self.cfg.get('model.backend')}  ·  device {self.cfg.get('model.device')}"
        )

        out_str = self.query_one("#out_path", Input).value.strip()
        out_dir = Path(out_str).expanduser().resolve() if out_str else None
        recursive = self.query_one("#recursive", Switch).value
        force = self.query_one("#force_cache", Switch).value
        self._run_pipeline_worker(path, out_dir, recursive, force)

    def action_save_config(self) -> None:
        try:
            self._capture_into_cfg()
        except ValueError as exc:
            self.notify(str(exc), severity="error")
            return
        self.cfg.save()
        self.notify(f"Сохранено в {self.cfg.path}", severity="information")

    # ── Internals ───────────────────────────────────────────────────────────

    def _capture_into_cfg(self) -> None:
        cfg = self.cfg
        cfg.set("model.version", self._selected_model)

        target = float(self.query_one("#seg_target", Input).value or 25.0)
        min_s = float(self.query_one("#seg_min", Input).value or 5.0)
        max_s = float(self.query_one("#seg_max", Input).value or 30.0)
        if not (0 < min_s <= target <= max_s <= 60):
            raise ValueError("Некорректные длины: нужно 0 < min ≤ target ≤ max ≤ 60.")
        cfg.set("segmenter.target_seconds", target)
        cfg.set("segmenter.min_seconds", min_s)
        cfg.set("segmenter.max_seconds", max_s)
        cfg.set("segmenter.min_silence_ms", int(self.query_one("#seg_silence", Input).value or 300))
        cfg.set("segmenter.pad_ms", int(self.query_one("#seg_pad", Input).value or 200))
        cfg.set("segmenter.engine", self._selected_radio("seg_engine", default="silero", strip="eng_"))

        cfg.set("model.backend", self._selected_radio("backend_set", default="auto", strip="be_"))
        cfg.set("model.device", self._selected_radio("device_set", default="auto", strip="dv_"))
        cfg.set("model.use_onnx", cfg.get("model.backend") == "onnx")

        out_str = self.query_one("#out_path", Input).value.strip()
        if out_str:
            cfg.set("output.dir", out_str)

    def _selected_radio(self, set_id: str, *, default: str, strip: str) -> str:
        try:
            rs = self.query_one(f"#{set_id}", RadioSet)
        except Exception:
            return default
        pressed = rs.pressed_button
        if pressed is None or not pressed.id:
            return default
        return pressed.id[len(strip):] if pressed.id.startswith(strip) else default

    @work(thread=True, exclusive=True)
    def _run_pipeline_worker(
        self,
        path: Path,
        out_dir: Optional[Path],
        recursive: bool,
        force: bool,
    ) -> None:
        """Запустить пайплайн в worker-потоке; стримить ProgressEvent в UI."""
        log = self.query_one("#run_log", Log)
        progress = self.query_one("#progress", ProgressBar)
        stage_label = self.query_one("#stage_label", Static)

        files = collect_files(path, recursive=recursive)
        if not files:
            self.call_from_thread(log.write_line, f"✗ Подходящих файлов не найдено в {path}")
            return

        last_stage = {"v": ""}

        def on_event(ev: ProgressEvent) -> None:
            self.call_from_thread(progress.update, total=100, progress=ev.percent)
            head = STAGE_LABEL.get(ev.stage, ev.stage)
            if ev.cached:
                head += " (кэш)"
            if ev.sub_total > 1 and ev.stage == "transcribe":
                head += f"  {ev.sub_done}/{ev.sub_total}"
            label = head + (f"  ·  {ev.detail}" if ev.detail else "")
            self.call_from_thread(stage_label.update, label)
            # лог: только смены этапа + транскрипция «N/N» — чтобы не флудить
            if ev.stage != last_stage["v"]:
                last_stage["v"] = ev.stage
                self.call_from_thread(log.write_line, f"  · {label}")
            elif ev.stage == "transcribe" and ev.sub_total > 0 and ev.sub_done == ev.sub_total:
                self.call_from_thread(log.write_line, f"  · {label}")

        def on_item(idx: int, total: int, fp: Path) -> None:
            last_stage["v"] = ""
            self.call_from_thread(log.write_line, f"\n[{idx}/{total}] {fp.name}")

        batch = run_pipeline_batch(
            files,
            cfg=self.cfg,
            out_dir=out_dir,
            progress_cb=on_event,
            item_cb=on_item,
            force=force,
        )

        for it in batch.items:
            if it.ok and it.result:
                tag = ""
                if it.result.cached_transcripts:
                    tag = "  (всё из кэша)"
                elif it.result.cached_segments:
                    tag = f"  (сегменты из кэша, ASR {it.result.transcribed_count})"
                elif it.result.transcribed_count:
                    tag = f"  ({it.result.transcribed_count} ASR)"
                self.call_from_thread(
                    log.write_line,
                    f"  ✓ {it.file.name}: {len(it.result.payload['segments'])} сегмент(ов), "
                    f"{format_duration(it.result.payload['duration'] or 0)}, "
                    f"за {format_duration(it.result.elapsed_seconds)}{tag}",
                )
                self.call_from_thread(log.write_line, f"    → {it.result.txt_path}")
            else:
                self.call_from_thread(log.write_line, f"  ✗ {it.file.name}: {it.error}")

        self.call_from_thread(progress.update, total=100, progress=100)
        self.call_from_thread(stage_label.update, "Готово")
        self.call_from_thread(log.write_line, "\n[bold green]Готово.[/bold green]")


# ── Public entry point ──────────────────────────────────────────────────────


def run_tui(cfg: ConfigManager) -> None:
    """Launch the TUI with the given config."""
    GigaAMTUI(cfg).run()


if __name__ == "__main__":
    cfg = ConfigManager("config.yaml")
    run_tui(cfg)
