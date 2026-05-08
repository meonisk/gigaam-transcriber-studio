"""Список моделей GigaAM и экспорт в ONNX.

Использование:
    python run_models.py                    # таблица всех моделей
    python run_models.py info v3_e2e_rnnt   # подробное описание
    python run_models.py export v3_e2e_rnnt # экспорт в ONNX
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
from rich.panel import Panel
from rich.table import Table

from gigaam_transcriber.config.catalog import (
    DEFAULT_RECOMMENDED,
    MODEL_INFO,
    ORDERED_VERSIONS,
    is_cached,
)
from gigaam_transcriber.core.pipeline import ModelValidationError, validate_model
from gigaam_transcriber.core.transcriber import Transcriber


app = typer.Typer(
    add_completion=False,
    no_args_is_help=False,
    help="Каталог моделей GigaAM.",
)


@app.command("list", help="Показать таблицу всех моделей.")
def cmd_list() -> None:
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
        f"Подробнее: [bold]python run_models.py info <version>[/bold][/dim]"
    )


@app.command("info", help="Подробная справка по модели.")
def cmd_info(version: str = typer.Argument(..., help="например v3_e2e_rnnt")) -> None:
    if version not in MODEL_INFO:
        err_console.print(f"[red]Нет такой модели:[/red] {version}")
        raise typer.Exit(2)
    m = MODEL_INFO[version]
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


@app.command("export", help="Экспорт PyTorch-весов в ONNX.")
def cmd_export(
    version: str = typer.Argument(..., help="Версия модели, например v3_e2e_rnnt."),
    out: Optional[Path] = typer.Option(
        None, "--out", "-o", help="Куда складывать (default: ./models/onnx/<version>/)."
    ),
    force: bool = typer.Option(
        False, "--force", "-f",
        help="Удалить старый каталог экспорта перед запуском.",
    ),
    config: str = typer.Option("config.yaml", "--config", "-c"),
) -> None:
    try:
        validate_model(version)
    except ModelValidationError as exc:
        err_console.print(f"[red]{exc}[/red]")
        raise typer.Exit(2)

    cfg = load_cfg(config)
    cfg.set("model.version", version)
    cfg.set("model.backend", "torch")
    cfg.set("model.use_onnx", False)
    tr = Transcriber(cfg.data)
    target = tr.export_onnx(out, force=force)
    console.print(f"[green]✓ ONNX готов:[/green] {target}")


@app.callback(invoke_without_command=True)
def _root(ctx: typer.Context) -> None:
    """Без аргументов — показываем таблицу."""
    if ctx.invoked_subcommand is None:
        cmd_list()


if __name__ == "__main__":
    app()
