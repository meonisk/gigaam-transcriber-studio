"""GigaAM Transcriber — интерактивное меню выбора приложения.

Без аргументов — показывает стрелочное меню (questionary). Каждый пункт
запускает соответствующий run_*.py launcher.

Запуск отдельных приложений напрямую:
    python run_webui.py             # Gradio Web UI
    python run_tui.py               # Textual TUI (batch)
    python run_transcribe.py FILE   # batch CLI
    python run_live_audio.py        # захват аудио процесса (Windows)
    python run_live_window.py       # захват окна+аудио (Windows)
    python run_live_tui.py          # live TUI (Windows)
    python run_gui.py               # простой Tkinter-GUI для live (Windows)
    python run_models.py            # каталог моделей / экспорт ONNX
"""

from __future__ import annotations

import runpy
import subprocess
import sys
from pathlib import Path

# bootstrap sys.path до src/ (без `pip install -e .`)
_HERE = Path(__file__).resolve().parent
_SRC = _HERE / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

# UTF-8 на Windows-консоли
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass


from rich.console import Console
from rich.panel import Panel

console = Console()
err_console = Console(stderr=True)


# id → (имя файла, описание)
APPS: list[tuple[str, str, str]] = [
    ("desktop",     "run_desktop.py",     "Файлы → текст по говорящим (простое окно)"),
    ("gui",         "run_gui.py",         "🔴 Live GUI (Tkinter, простое окно)"),
    ("transcribe",  "run_transcribe.py",  "Batch-транскрипция файла или папки"),
    ("live-audio",  "run_live_audio.py",  "🔴 Live: запись аудио приложения (CLI)"),
    ("live-window", "run_live_window.py", "🔴 Live: запись окна — видео+аудио (CLI)"),
    ("live-tui",    "run_live_tui.py",    "🔴 Live TUI (Textual, со вкладками)"),
    ("tui",         "run_tui.py",         "TUI: полноэкранный Textual (batch)"),
    ("webui",       "run_webui.py",       "Web UI: Gradio в браузере"),
    ("models",      "run_models.py",      "Каталог моделей GigaAM / ONNX-экспорт"),
]


def _is_tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _run_script(script_name: str, *args: str) -> int:
    """Запустить run_*.py в текущем процессе (или дочернем для UI с собственным
    event-loop'ом — Web UI / Textual TUI крутят свой event-loop, нам это норм).

    Используем runpy чтобы избежать лишнего subprocess + сохранить argv.
    """
    script_path = _HERE / script_name
    if not script_path.exists():
        err_console.print(f"[red]Не найден:[/red] {script_path}")
        return 1
    saved_argv = sys.argv
    try:
        sys.argv = [str(script_path), *args]
        runpy.run_path(str(script_path), run_name="__main__")
        return 0
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        return code
    finally:
        sys.argv = saved_argv


def _pick_app() -> str | None:
    if not _is_tty():
        console.print(
            "[yellow]Не интерактивный режим (нет TTY).[/yellow]\n"
            "Запусти один из лаунчеров напрямую, например:\n"
            "  [bold]python run_transcribe.py FILE[/bold]\n"
            "  [bold]python run_webui.py[/bold]\n"
        )
        return None

    import questionary
    from questionary import Choice, Style

    style = Style([
        ("qmark", "fg:#00afff bold"),
        ("question", "bold"),
        ("answer", "fg:#5fd700 bold"),
        ("pointer", "fg:#00afff bold"),
        ("highlighted", "fg:#00afff bold"),
        ("selected", "fg:#5fd700"),
        ("instruction", "fg:#999999 italic"),
    ])
    choices = [
        Choice(title=f"{desc:<48}  [{script}]", value=app_id)
        for app_id, script, desc in APPS
    ]
    choices.append(Choice(title="Выход", value="quit"))

    return questionary.select(
        "Что запускаем?",
        choices=choices,
        instruction="(стрелки ↑↓, Enter — выбор, Ctrl+C — отмена)",
        style=style,
        qmark="›",
        use_shortcuts=False,
    ).ask()


def main() -> int:
    console.print(
        Panel.fit(
            "[bold cyan]GigaAM Transcriber[/bold cyan]  ·  меню запуска\n"
            "[dim]Каждое приложение можно запустить и напрямую: python run_*.py[/dim]",
            border_style="cyan",
        )
    )

    last_choice: str | None = None
    while True:
        choice = _pick_app()
        if choice in (None, "quit"):
            return 0
        last_choice = choice

        # имя скрипта по id
        script = next(s for app_id, s, _d in APPS if app_id == choice)

        try:
            rc = _run_script(script)
            if rc != 0:
                err_console.print(f"[yellow]{script} завершился с кодом {rc}[/yellow]")
        except KeyboardInterrupt:
            console.print("[dim](прервано Ctrl+C)[/dim]")

        # после Web UI / TUI возвращаемся в меню — спросим хочет ли продолжить
        try:
            ans = input("\n[Enter] — обратно в меню,  q — выход: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return 0
        if ans in ("q", "quit", "exit"):
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
