"""Batch-транскрипция файла или папки.

Использование:
    python run_transcribe.py data/lecture.mp3
    python run_transcribe.py ./folder --recursive
    python run_transcribe.py file.mp4 --model v3_e2e_rnnt --backend onnx

    # Доп.команды
    python run_transcribe.py convert data/file.mp4 -o ./output
    python run_transcribe.py segment file.wav --target 25
    python run_transcribe.py cleanup
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List, Optional

_SRC = Path(__file__).resolve().parent / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from gigaam_transcriber.ui._helpers import (
    configure_logging,
    console,
    err_console,
    load_cfg,
    make_progress,
    setup_console_utf8,
)

setup_console_utf8()

import typer
from rich.panel import Panel
from rich.table import Table

from gigaam_transcriber.core.converter import (
    AudioConverter,
    SUPPORTED_EXTENSIONS,
    collect_files,
)
from gigaam_transcriber.core.pipeline import (
    cleanup,
    format_duration,
    preview_cleanup,
    run_pipeline_batch,
)
from gigaam_transcriber.core.progress import ProgressEvent, STAGE_LABEL


app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Batch-транскрипция: файл/папка → TXT/JSON/SRT.",
)


@app.command("run", help="Полный пайплайн: convert → smart-segment → transcribe → save.")
def cmd_run(
    input: Path = typer.Argument(..., exists=True, help="Файл или папка с медиа."),
    model: Optional[str] = typer.Option(None, "--model", "-m"),
    backend: Optional[str] = typer.Option(None, "--backend", "-b"),
    device: Optional[str] = typer.Option(None, "--device", "-d"),
    out: Optional[Path] = typer.Option(None, "--out", "-o"),
    recursive: bool = typer.Option(False, "--recursive", "-r"),
    force: bool = typer.Option(False, "--force", "-f",
        help="Перезапустить все этапы, игнорируя кэш."),
    force_resegment: bool = typer.Option(False, "--force-resegment"),
    force_retranscribe: bool = typer.Option(False, "--force-retranscribe"),
    config: str = typer.Option("config.yaml", "--config", "-c"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    configure_logging(verbose)
    cfg = load_cfg(config)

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

    with make_progress() as prog:
        task = prog.add_task("starting…", total=100)
        cur_file: dict = {"name": ""}

        def on_event(ev: ProgressEvent) -> None:
            head = cur_file["name"]
            stage = STAGE_LABEL.get(ev.stage, ev.stage)
            tag = " [dim](кэш)[/dim]" if ev.cached else ""
            sub = ""
            if ev.sub_total > 1 and ev.stage == "transcribe":
                sub = f" [dim]{ev.sub_done}/{ev.sub_total}[/dim]"
            detail = f" — {ev.detail}" if ev.detail else ""
            prog.update(
                task,
                description=f"[cyan]{head}[/cyan]  {stage}{sub}{tag}{detail}",
                completed=int(ev.fraction * 100),
            )

        def on_item(idx: int, total: int, fp: Path) -> None:
            cur_file["name"] = f"{idx}/{total} {fp.name}"
            console.rule(f"[cyan]{idx}/{total}[/cyan] {fp.name}")
            prog.update(task, completed=0)

        batch = run_pipeline_batch(
            files,
            cfg=cfg,
            model_version=model, backend=backend, device=device,
            out_dir=out,
            progress_cb=on_event,
            item_cb=on_item,
            force=force,
            force_resegment=force_resegment,
            force_retranscribe=force_retranscribe,
        )

    for it in batch.items:
        if it.ok and it.result:
            tag = ""
            if it.result.cached_transcripts:
                tag = " [dim](всё из кэша)[/dim]"
            elif it.result.cached_segments:
                tag = f" [dim](сегменты из кэша, ASR {it.result.transcribed_count})[/dim]"
            elif it.result.transcribed_count:
                tag = f" [dim]({it.result.transcribed_count} ASR)[/dim]"
            console.print(
                f"[green]✓[/green] {it.file.name}: "
                f"{len(it.result.payload['segments'])} сегмент(ов), "
                f"длит. {format_duration(it.result.payload['duration'] or 0)}, "
                f"за {format_duration(it.result.elapsed_seconds)}{tag}"
            )
            console.print(f"    → {it.result.txt_path}")
        else:
            err_console.print(f"[red]✗ {it.file.name}:[/red] {it.error}")

    if batch.fail_count:
        raise typer.Exit(1)


@app.command("convert", help="Только конвертация медиа → mono 16 kHz WAV.")
def cmd_convert(
    input: Path = typer.Argument(..., exists=True),
    out: Optional[Path] = typer.Option(None, "--out", "-o"),
    recursive: bool = typer.Option(False, "--recursive", "-r"),
    config: str = typer.Option("config.yaml", "--config", "-c"),
) -> None:
    cfg = load_cfg(config)
    files = collect_files(input, recursive=recursive)
    if not files:
        err_console.print("[yellow]Файлов не найдено.[/yellow]")
        raise typer.Exit(1)
    out_dir = (out or Path(cfg.get("output.dir", "./output"))).expanduser().resolve() / "converted"
    conv = AudioConverter(cfg.data["converter"])
    with make_progress() as prog:
        task = prog.add_task("Конвертация", total=len(files))
        for fp in files:
            try:
                wav = conv.convert_to_wav(fp, out_dir)
                console.print(f"[green]✓[/green] {wav.name}")
            except Exception as exc:
                err_console.print(f"[red]✗ {fp.name}:[/red] {exc}")
            prog.advance(task)


@app.command("segment", help="Только сегментация WAV (silero-vad).")
def cmd_segment(
    wav: Path = typer.Argument(..., exists=True, help="Файл WAV (16 kHz mono)."),
    target: float = typer.Option(25.0, "--target", "-t"),
    min_dur: float = typer.Option(5.0, "--min"),
    max_dur: float = typer.Option(30.0, "--max"),
    silence_ms: int = typer.Option(300, "--silence"),
    pad_ms: int = typer.Option(200, "--pad"),
    out: Optional[Path] = typer.Option(None, "--out", "-o"),
) -> None:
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


@app.command("cleanup", help="Удалить промежуточные segments/converted (не трогает transcripts).")
def cmd_cleanup(
    out: Optional[Path] = typer.Option(None, "--out", "-o"),
    segments: bool = typer.Option(True, "--segments/--no-segments"),
    converted: bool = typer.Option(True, "--converted/--no-converted"),
    config: str = typer.Option("config.yaml", "--config", "-c"),
    yes: bool = typer.Option(False, "--yes", "-y"),
) -> None:
    if not segments and not converted:
        console.print("[yellow]Нечего удалять — оба флага --no-...[/yellow]")
        raise typer.Exit(0)

    cfg = load_cfg(config)
    output_root = (out or Path(cfg.get("output.dir", "./output"))).expanduser().resolve()

    if not output_root.exists():
        console.print(f"[yellow]Папка output не найдена:[/yellow] {output_root}")
        return

    targets: List[str] = []
    if segments: targets.append("segments")
    if converted: targets.append("converted")

    found = preview_cleanup(output_root, targets)
    total_dirs = sum(len(v) for v in found.values())
    if not total_dirs:
        console.print(f"[yellow]Нет папок {' / '.join(targets)} под:[/yellow] {output_root}")
        return

    total_files = 0
    total_size = 0
    for dirs in found.values():
        for d in dirs:
            for p in d.rglob("*"):
                if p.is_file():
                    total_files += 1
                    total_size += p.stat().st_size

    console.print(
        f"[bold]Будет удалено:[/bold] {total_files} файл(ов), "
        f"[cyan]{total_size / 1_048_576:.1f} MB[/cyan]"
    )
    for name, dirs in found.items():
        if not dirs: continue
        console.print(f"[bold]{name}/[/bold] — {len(dirs)} директор(ий):")
        for d in dirs[:5]:
            console.print(f"  • {d}")
        if len(dirs) > 5:
            console.print(f"  … и ещё {len(dirs) - 5}")

    if not yes and not typer.confirm("Удалить?"):
        console.print("[yellow]Отменено.[/yellow]")
        raise typer.Exit(0)

    summary = []
    for kind in targets:
        rep = cleanup(output_root, kind)
        summary.append(f"{kind}: {rep.dirs} дир, {rep.files} файл(ов), {rep.mb:.1f} MB")
    console.print("[green]✓ Удалено:[/green]\n  " + "\n  ".join(summary))


# Удобный shortcut: `python run_transcribe.py file.mp3` без подкоманды `run`.
@app.callback(invoke_without_command=True)
def _root(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is not None:
        return
    # без аргументов — печатаем хелп
    console.print(ctx.get_help())


if __name__ == "__main__":
    # Если первый позиционный аргумент — путь, и нет подкоманды,
    # то по умолчанию запускаем `run`.
    argv = sys.argv[1:]
    known = {"run", "convert", "segment", "cleanup", "--help", "-h"}
    if argv and argv[0] not in known and not argv[0].startswith("-"):
        sys.argv.insert(1, "run")
    app()
