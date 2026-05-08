"""Modern Typer + Rich CLI for the GigaAM transcription tool.

Subcommands:
  transcribe   Full pipeline: convert → smart-segment → transcribe → save
  convert      Just convert media → mono 16 kHz WAV
  segment      Just split a WAV with silero-vad (smart pause-aware)
  models       Show available GigaAM model variants with descriptions
  export-onnx  Export a PyTorch checkpoint to ONNX (for `--backend onnx`)
  serve        Launch the Gradio Web UI
  config       Inspect / edit config.yaml

Run with no arguments to drop into an interactive menu (legacy UX).
"""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from typing import List, Optional, Tuple

# Belt-and-suspenders for Windows: ensure stdout speaks UTF-8 before Rich init.
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

import typer
from rich.console import Console
from rich.logging import RichHandler
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
)
from rich.table import Table

from gigaam_transcriber.config.manager import ConfigManager
from gigaam_transcriber.core.converter import (
    AudioConverter,
    SUPPORTED_EXTENSIONS,
    collect_files,
    require_ffmpeg,
)
from gigaam_transcriber.config.catalog import (
    DEFAULT_RECOMMENDED,
    MODEL_INFO,
    ORDERED_VERSIONS,
    asr_versions,
    is_cached,
)
from gigaam_transcriber.ui.pickers import (
    pick_action,
    pick_backend,
    pick_device,
    pick_model,
    pick_path,
    pick_text,
    pick_yes_no,
)
from gigaam_transcriber.core.transcriber import Transcriber, TranscriberError

console = Console()
err_console = Console(stderr=True)


# ── Typer app ──────────────────────────────────────────────────────────────

app = typer.Typer(
    name="gigaam-cli",
    help="GigaAM транскриптор — современный CLI с умной сегментацией.",
    no_args_is_help=False,           # so we can fall into interactive menu
    add_completion=False,
    rich_markup_mode="rich",
    pretty_exceptions_show_locals=False,
)


# ── Logging ─────────────────────────────────────────────────────────────────


def _configure_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(message)s",
        datefmt="[%X]",
        handlers=[RichHandler(console=console, show_time=False, show_path=False)],
    )


# ── Common helpers ──────────────────────────────────────────────────────────


def _load_cfg(path: str = "config.yaml") -> ConfigManager:
    return ConfigManager(path)


def _make_progress() -> Progress:
    return Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(bar_width=None),
        TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
        TimeElapsedColumn(),
        console=console,
        transient=False,
    )


def _format_duration(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _validate_model(version: str) -> str:
    if version not in MODEL_INFO:
        err_console.print(
            f"[red]Неизвестная модель[/red]: {version!r}. "
            f"Доступно: {', '.join(ORDERED_VERSIONS)}"
        )
        raise typer.Exit(2)
    if not MODEL_INFO[version].asr_ready:
        err_console.print(
            f"[yellow]{version}[/yellow] — это SSL foundation модель, она не "
            f"возвращает текст. Выберите ASR-модель: {', '.join(asr_versions())}"
        )
        raise typer.Exit(2)
    return version


def _save_srt(segments: List[dict], srt_path: Path) -> None:
    """Write a minimal SRT file from segment dicts."""
    def _ts(t: float) -> str:
        ms = int(round(t * 1000))
        h, ms = divmod(ms, 3_600_000)
        m, ms = divmod(ms, 60_000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    srt_path.parent.mkdir(parents=True, exist_ok=True)
    with open(srt_path, "w", encoding="utf-8") as fh:
        for i, seg in enumerate(segments, 1):
            fh.write(f"{i}\n{_ts(seg['start'])} --> {_ts(seg['end'])}\n{seg['text']}\n\n")


# ── Pipeline (reusable from CLI and Web UI) ─────────────────────────────────


def run_pipeline(
    input_path: Path,
    *,
    cfg: ConfigManager,
    model_version: Optional[str] = None,
    backend: Optional[str] = None,
    device: Optional[str] = None,
    out_dir: Optional[Path] = None,
    progress_cb=None,                # callable(label: str, current: int, total: int)
) -> Tuple[Path, dict]:
    """Run convert → smart-segment → transcribe pipeline on a single file.

    Returns (txt_path, payload_dict). payload_dict matches what's saved as JSON.
    """
    require_ffmpeg()

    # Apply per-call overrides
    if model_version:
        cfg.set("model.version", _validate_model(model_version))
    if backend:
        cfg.set("model.backend", backend)
        cfg.set("model.use_onnx", backend == "onnx")
    if device:
        cfg.set("model.device", device)

    output_root = (out_dir or Path(cfg.get("output.dir", "./output"))).expanduser().resolve()
    conv_dir = output_root / "converted"
    seg_root = output_root / "segments"
    trans_dir = output_root / "transcripts"

    # The pipeline is reported as a single bar of length 4. The transcription
    # stage spans positions 2→3 and is sub-divided per segment internally.
    TOTAL = 4

    def emit(label: str, cur: float) -> None:
        if progress_cb:
            progress_cb(label, cur, TOTAL)

    # 1. Convert
    emit("Конвертация в WAV", 0)
    conv = AudioConverter(cfg.data["converter"])
    wav = conv.convert_to_wav(input_path, conv_dir)
    emit("Конвертация в WAV", 1)

    # 2. Segment
    emit("Поиск пауз и сегментация", 1)
    seg_cfg = cfg.data["segmenter"]
    segments_dir = seg_root / input_path.stem
    segments = _segment(wav, segments_dir, seg_cfg, conv)
    if not segments:
        raise RuntimeError("Сегменты не созданы — silero-vad не нашёл речи.")
    emit(f"Сегментов найдено: {len(segments)}", 2)

    # 3. Transcribe — per-segment sub-progress mapped onto the 2..3 slice.
    tr = Transcriber(cfg.data)
    tr.setup()

    def _segment_cb(done: int, total: int, label: str) -> None:
        emit(label, 2 + (done / max(total, 1)))

    results = tr.transcribe_segments(segments, progress_cb=_segment_cb)
    emit(f"Транскрипция готова ({len(results)} сегмент.)", 3)

    # 4. Save
    emit("Сохранение результатов", 3)
    out_stem = trans_dir / f"{input_path.stem}_gigaam"
    duration = segments[-1][2]
    tr.save_results(results, out_stem, original=input_path.name, duration=duration)

    if cfg.get("output.save_srt", True):
        _save_srt(results, out_stem.with_suffix(".srt"))

    emit("Готово", 4)
    payload = {
        "original_file": input_path.name,
        "duration": duration,
        "segments": results,
    }
    return out_stem.with_suffix(".txt"), payload


def _segment(
    wav: Path,
    segments_dir: Path,
    seg_cfg: dict,
    conv: AudioConverter,
) -> List[Tuple[Path, float, float]]:
    engine = str(seg_cfg.get("engine", "silero")).lower()
    if engine == "fixed":
        return conv.segment_fixed(wav, segments_dir)
    # silero (default), with graceful fallback
    try:
        from gigaam_transcriber.core.segmenter import smart_segments

        return smart_segments(
            wav,
            segments_dir,
            target_seconds=float(seg_cfg.get("target_seconds", 25.0)),
            min_seconds=float(seg_cfg.get("min_seconds", 5.0)),
            max_seconds=float(seg_cfg.get("max_seconds", 30.0)),
            min_silence_ms=int(seg_cfg.get("min_silence_ms", 300)),
            pad_ms=int(seg_cfg.get("pad_ms", 200)),
        )
    except Exception as exc:
        err_console.print(
            f"[yellow]silero-vad недоступен ({exc}); fallback на fixed-window.[/yellow]"
        )
        return conv.segment_fixed(wav, segments_dir)


# ── transcribe ──────────────────────────────────────────────────────────────


@app.command("transcribe", help="Полный пайплайн: конвертация → сегменты → текст.")
def cmd_transcribe(
    input: Path = typer.Argument(..., exists=True, help="Файл или папка с медиа."),
    model: Optional[str] = typer.Option(
        None, "--model", "-m", help="Версия модели GigaAM. См. `models`.",
        rich_help_panel="Модель",
    ),
    backend: Optional[str] = typer.Option(
        None, "--backend", "-b", help="auto | torch | onnx",
        rich_help_panel="Производительность",
    ),
    device: Optional[str] = typer.Option(
        None, "--device", "-d", help="auto | cpu | cuda",
        rich_help_panel="Производительность",
    ),
    out: Optional[Path] = typer.Option(
        None, "--out", "-o", help="Куда писать результаты (default ./output).",
        rich_help_panel="I/O",
    ),
    recursive: bool = typer.Option(
        False, "--recursive", "-r", help="Если input — папка, идти рекурсивно.",
        rich_help_panel="I/O",
    ),
    config: str = typer.Option("config.yaml", "--config", "-c", help="Путь к config.yaml."),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
):
    """Run the full pipeline on a file or folder."""
    _configure_logging(verbose)
    cfg = _load_cfg(config)

    files = collect_files(input, recursive=recursive)
    if not files:
        err_console.print(
            f"[yellow]Подходящих файлов не найдено в {input}.[/yellow] "
            f"Поддерживаются: {', '.join(sorted(SUPPORTED_EXTENSIONS))}"
        )
        raise typer.Exit(1)

    console.print(
        Panel.fit(
            f"[bold]Файлов:[/bold] {len(files)}    "
            f"[bold]Модель:[/bold] {model or cfg.get('model.version')}    "
            f"[bold]Backend:[/bold] {backend or cfg.get('model.backend')}",
            title="GigaAM transcribe",
            border_style="cyan",
        )
    )

    failures = 0
    for idx, fp in enumerate(files, 1):
        console.rule(f"[cyan]{idx}/{len(files)}[/cyan] {fp.name}")
        try:
            with _make_progress() as prog:
                task = prog.add_task("starting…", total=4)

                def _cb(label: str, cur: int, total: int) -> None:
                    prog.update(task, description=label, completed=cur, total=total)

                txt_path, payload = run_pipeline(
                    fp, cfg=cfg, model_version=model, backend=backend,
                    device=device, out_dir=out, progress_cb=_cb,
                )
            console.print(
                f"[green]✓[/green] {len(payload['segments'])} сегмент(ов), "
                f"длит. {_format_duration(payload['duration'] or 0)} → {txt_path}"
            )
        except Exception as exc:
            failures += 1
            err_console.print(f"[red]✗ {fp.name}:[/red] {exc}")
            if verbose:
                err_console.print_exception()

    if failures:
        raise typer.Exit(1)


# ── convert ─────────────────────────────────────────────────────────────────


@app.command("convert", help="Конвертация медиа → mono 16 kHz WAV (без транскрипции).")
def cmd_convert(
    input: Path = typer.Argument(..., exists=True),
    out: Optional[Path] = typer.Option(None, "--out", "-o"),
    recursive: bool = typer.Option(False, "--recursive", "-r"),
    config: str = typer.Option("config.yaml", "--config", "-c"),
):
    cfg = _load_cfg(config)
    files = collect_files(input, recursive=recursive)
    if not files:
        err_console.print("[yellow]Файлов не найдено.[/yellow]")
        raise typer.Exit(1)
    out_dir = (out or Path(cfg.get("output.dir", "./output"))).expanduser().resolve() / "converted"
    conv = AudioConverter(cfg.data["converter"])
    with _make_progress() as prog:
        task = prog.add_task("Конвертация", total=len(files))
        for fp in files:
            try:
                wav = conv.convert_to_wav(fp, out_dir)
                console.print(f"[green]✓[/green] {wav.name}")
            except Exception as exc:
                err_console.print(f"[red]✗ {fp.name}:[/red] {exc}")
            prog.advance(task)


# ── segment ─────────────────────────────────────────────────────────────────


@app.command("segment", help="Только сегментация WAV (silero-vad умная нарезка).")
def cmd_segment(
    wav: Path = typer.Argument(..., exists=True, help="Файл WAV (16 kHz mono)."),
    target: float = typer.Option(25.0, "--target", "-t", help="Целевая длина чанка, сек."),
    min_dur: float = typer.Option(5.0, "--min", help="Минимум, сек."),
    max_dur: float = typer.Option(30.0, "--max", help="Максимум, сек (форс-кат)."),
    silence_ms: int = typer.Option(300, "--silence", help="Минимальная пауза, мс."),
    pad_ms: int = typer.Option(200, "--pad", help="Padding по краям, мс."),
    out: Optional[Path] = typer.Option(None, "--out", "-o"),
):
    from gigaam_transcriber.core.segmenter import smart_segments

    out_dir = (out or Path("./output/segments") / wav.stem).expanduser().resolve()
    console.print(f"Сегментация → [cyan]{out_dir}[/cyan]")
    chunks = smart_segments(
        wav, out_dir,
        target_seconds=target, min_seconds=min_dur, max_seconds=max_dur,
        min_silence_ms=silence_ms, pad_ms=pad_ms,
    )
    if not chunks:
        err_console.print("[yellow]Речь не найдена.[/yellow]")
        raise typer.Exit(1)

    table = Table(title=f"{len(chunks)} сегмент(ов)", show_lines=False)
    table.add_column("#", style="dim", justify="right")
    table.add_column("start")
    table.add_column("end")
    table.add_column("dur, с", justify="right")
    table.add_column("file")
    for i, (path, s, e) in enumerate(chunks):
        table.add_row(str(i), f"{s:.2f}", f"{e:.2f}", f"{e - s:.2f}", path.name)
    console.print(table)


# ── models ──────────────────────────────────────────────────────────────────


@app.command("models", help="Список вариантов GigaAM с пояснениями.")
def cmd_models(
    detail: Optional[str] = typer.Argument(
        None, help="Если указано — показать подробное описание этой версии."
    ),
):
    if detail:
        if detail not in MODEL_INFO:
            err_console.print(f"[red]Нет такой модели:[/red] {detail}")
            raise typer.Exit(2)
        m = MODEL_INFO[detail]
        cached = "[green]✓ скачано[/green]" if is_cached(m.version) else "[dim]не скачано[/dim]"
        console.print(
            Panel(
                f"[bold]{m.version}[/bold]  ({m.family} · декодер: {m.decoder})\n"
                f"Скорость: {m.speed}    VRAM: {m.vram_gb}    {cached}\n"
                f"E2E (пунктуация/нормализация): {'✓' if m.e2e else '—'}\n\n"
                f"{m.long_help}",
                title=m.description,
                border_style="cyan",
            )
        )
        return

    table = Table(title="GigaAM model variants", show_lines=False)
    table.add_column("Версия", style="bold")
    table.add_column("Тип")
    table.add_column("Декодер")
    table.add_column("E2E", justify="center")
    table.add_column("Скорость")
    table.add_column("VRAM")
    table.add_column("Кэш")
    table.add_column("Описание")
    for v in ORDERED_VERSIONS:
        m = MODEL_INFO[v]
        table.add_row(
            v + (" *" if v == DEFAULT_RECOMMENDED else ""),
            m.family,
            m.decoder,
            "✓" if m.e2e else "—",
            m.speed,
            m.vram_gb,
            "[green]✓[/green]" if is_cached(v) else "[dim]–[/dim]",
            m.description,
        )
    console.print(table)
    console.print(
        f"\n[dim]* — рекомендованный по умолчанию. "
        f"Подробнее: [bold]gigaam-cli models <version>[/bold][/dim]"
    )


# ── export-onnx ─────────────────────────────────────────────────────────────


@app.command("export-onnx", help="Экспорт PyTorch-весов в ONNX (для backend=onnx).")
def cmd_export_onnx(
    version: str = typer.Argument(..., help="Версия модели, например v3_e2e_rnnt."),
    out: Optional[Path] = typer.Option(
        None, "--out", "-o", help="Куда складывать. По умолчанию ./models/onnx/<version>/."
    ),
    config: str = typer.Option("config.yaml", "--config", "-c"),
):
    _validate_model(version)
    cfg = _load_cfg(config)
    cfg.set("model.version", version)
    cfg.set("model.backend", "torch")    # force PyTorch loading for export
    cfg.set("model.use_onnx", False)
    tr = Transcriber(cfg.data)
    target = tr.export_onnx(out)
    console.print(f"[green]✓ ONNX готов:[/green] {target}")


# ── tui (Textual) ───────────────────────────────────────────────────────────


@app.command("tui", help="Полноэкранный TUI со вкладками (Textual).")
def cmd_tui(
    config: str = typer.Option("config.yaml", "--config", "-c"),
):
    try:
        from gigaam_transcriber.ui.tui import run_tui
    except ImportError as exc:
        err_console.print(
            f"[red]textual не установлен[/red]: {exc}\n"
            f"Установите: [bold]pip install textual[/bold]"
        )
        raise typer.Exit(1)
    cfg = _load_cfg(config)
    run_tui(cfg)


# ── serve (Gradio) ──────────────────────────────────────────────────────────


@app.command("serve", help="Поднять Gradio Web UI.")
def cmd_serve(
    host: str = typer.Option("127.0.0.1", "--host"),
    port: int = typer.Option(7860, "--port"),
    share: bool = typer.Option(False, "--share", help="Публичная ссылка через gradio.live."),
    config: str = typer.Option("config.yaml", "--config", "-c"),
):
    try:
        from gigaam_transcriber.ui.webui import build_ui
    except ImportError as exc:
        err_console.print(
            f"[red]gradio не установлен[/red]: {exc}\n"
            f"Установите: [bold]pip install gradio[/bold]"
        )
        raise typer.Exit(1)
    cfg = _load_cfg(config)
    ui = build_ui(cfg)
    # Gradio 5.x has a known startup-events self-check bug on Windows where
    # uvicorn returns 503 transiently and `launch()` raises even though the
    # server is fully up. We launch in non-blocking mode, swallow the spurious
    # error, and block on a wait-loop ourselves.
    try:
        ui.launch(
            server_name=host,
            server_port=port,
            share=share,
            prevent_thread_lock=True,
            inbrowser=True,
            quiet=False,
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
        # block_thread() may not exist on some Gradio versions; fall through.
        import time
        try:
            while True:
                time.sleep(60)
        except KeyboardInterrupt:
            pass
    console.print("[yellow]Сервер остановлен.[/yellow]")


# ── config ──────────────────────────────────────────────────────────────────


config_app = typer.Typer(help="Чтение и правка config.yaml.")
app.add_typer(config_app, name="config")


@config_app.command("show")
def cfg_show(path: str = typer.Option("config.yaml", "--config", "-c")):
    cfg = _load_cfg(path)
    console.print(Panel(cfg.formatted(), title=str(cfg.path), border_style="cyan"))


@config_app.command("get")
def cfg_get(
    key: str = typer.Argument(..., help="Например: model.version"),
    path: str = typer.Option("config.yaml", "--config", "-c"),
):
    console.print(_load_cfg(path).get(key))


@config_app.command("set")
def cfg_set(
    key: str = typer.Argument(...),
    value: str = typer.Argument(...),
    path: str = typer.Option("config.yaml", "--config", "-c"),
):
    cfg = _load_cfg(path)
    casted: object = value
    if value.lower() in ("true", "false"):
        casted = value.lower() == "true"
    else:
        try:
            casted = float(value) if "." in value else int(value)
        except ValueError:
            pass
    cfg.set(key, casted)
    cfg.save()
    console.print(f"[green]✓[/green] {key} = {casted!r}  →  {cfg.path}")


# ── interactive menu (no-args fallback) ─────────────────────────────────────


def _interactive() -> None:
    """Arrow-key driven interactive menu (questionary-based)."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        console.print(
            "[yellow]Не интерактивный режим (нет TTY). "
            "Используйте подкоманды:[/yellow]\n"
            "  python main.py --help"
        )
        return
    console.print(
        Panel.fit(
            "[bold cyan]GigaAM Transcriber[/bold cyan]  ·  интерактивный режим\n"
            "[dim]Совет: используйте флаги — `python main.py --help`[/dim]",
            border_style="cyan",
        )
    )
    cfg = _load_cfg()
    last_action = "tui"     # remember the user's last pick across iterations

    while True:
        action = pick_action(default=last_action)
        if action in (None, "quit"):
            return
        last_action = action

        try:
            if action == "transcribe":
                _flow_transcribe(cfg)
            elif action == "convert":
                _flow_convert()
            elif action == "segment":
                _flow_segment()
            elif action == "models":
                cmd_models(None)
            elif action == "export-onnx":
                _flow_export_onnx()
            elif action == "serve":
                cmd_serve(host="127.0.0.1", port=7860, share=False, config="config.yaml")
                return
            elif action == "tui":
                cmd_tui(config="config.yaml")
            elif action == "config-show":
                cfg_show("config.yaml")
        except typer.Exit:
            pass
        except KeyboardInterrupt:
            console.print("[dim](отменено)[/dim]")
        except Exception as exc:
            err_console.print(f"[red]Ошибка:[/red] {exc}")


# ── Interactive flows (used by the menu) ────────────────────────────────────


def _flow_transcribe(cfg: ConfigManager) -> None:
    path_str = pick_path("Файл или папка с медиа", must_exist=True)
    if not path_str:
        return
    path = Path(path_str).expanduser().resolve()

    recursive = path.is_dir() and pick_yes_no("Рекурсивно по подпапкам?", default=False)

    model = pick_model(default=str(cfg.get("model.version", DEFAULT_RECOMMENDED)))
    if not model:
        return

    advanced = pick_yes_no("Настроить backend / устройство?", default=False)
    backend = device = None
    if advanced:
        backend = pick_backend(default=str(cfg.get("model.backend", "auto")))
        device = pick_device(default=str(cfg.get("model.device", "auto")))

    cmd_transcribe(
        path,
        model=model, backend=backend, device=device,
        out=None, recursive=recursive, config="config.yaml", verbose=False,
    )


def _flow_convert() -> None:
    path_str = pick_path("Файл или папка с медиа", must_exist=True)
    if not path_str:
        return
    path = Path(path_str).expanduser().resolve()
    recursive = path.is_dir() and pick_yes_no("Рекурсивно по подпапкам?", default=False)
    cmd_convert(path, out=None, recursive=recursive, config="config.yaml")


def _flow_segment() -> None:
    path_str = pick_path("WAV-файл (16 kHz mono)", must_exist=True)
    if not path_str:
        return

    def _is_pos_num(s: str) -> bool | str:
        try:
            return float(s) > 0 or "Число должно быть > 0"
        except ValueError:
            return "Введите число."

    target = pick_text("Целевая длина чанка, сек", default="25", validate=_is_pos_num)
    if target is None:
        return
    silence = pick_text("Минимальная пауза для разреза, мс", default="300",
                        validate=_is_pos_num)
    if silence is None:
        return
    cmd_segment(
        Path(path_str).expanduser().resolve(),
        target=float(target), min_dur=5.0, max_dur=30.0,
        silence_ms=int(float(silence)), pad_ms=200, out=None,
    )


def _flow_export_onnx() -> None:
    version = pick_model(
        default=DEFAULT_RECOMMENDED,
        title="Какую модель экспортировать в ONNX?",
    )
    if not version:
        return
    cmd_export_onnx(version, out=None, config="config.yaml")


# ── Top-level callback (fires when no subcommand given) ─────────────────────


@app.callback(invoke_without_command=True)
def _root(ctx: typer.Context):
    if ctx.invoked_subcommand is None:
        _interactive()


# Compatibility shim: keep the old `from cli import CLI` import alive.
class CLI:
    """Legacy wrapper: old `main.py` did `CLI().run()`. Now drops to interactive."""
    def __init__(self, *_args, **_kwargs) -> None:
        pass

    def run(self) -> None:
        _interactive()


if __name__ == "__main__":
    app()
