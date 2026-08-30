"""Simple desktop UI for file transcription and speaker diarization."""

from __future__ import annotations

import os
import queue
import sys
import threading
import traceback
from pathlib import Path


# PyInstaller's windowed mode intentionally starts without a console, so
# sys.stdout/sys.stderr are None.  ML libraries (GigaAM, torch, tqdm) still
# write diagnostic messages there and otherwise crash with
# "'NoneType' object has no attribute 'write'".
_NULL_STREAMS = []
for _stream_name in ("stdout", "stderr"):
    if getattr(sys, _stream_name) is None:
        _stream = open(os.devnull, "w", encoding="utf-8")
        _NULL_STREAMS.append(_stream)
        setattr(sys, _stream_name, _stream)


def _application_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


APP_DIR = _application_dir()
RESULTS_DIR = APP_DIR / "Результаты"
MODELS_DIR = APP_DIR / "Модели"
WORK_DIR = APP_DIR / "Временные файлы"
for portable_dir in (RESULTS_DIR, MODELS_DIR, WORK_DIR):
    portable_dir.mkdir(parents=True, exist_ok=True)

# Keep every persistent cache owned by the application beside the executable.
os.environ["HF_HOME"] = str(MODELS_DIR / "huggingface")
os.environ["TORCH_HOME"] = str(MODELS_DIR / "torch")
os.environ["XDG_CACHE_HOME"] = str(MODELS_DIR / "cache")
if getattr(sys, "frozen", False):
    bundled = Path(getattr(sys, "_MEIPASS", APP_DIR))
    ffmpeg_dir = bundled / "ffmpeg"
    if ffmpeg_dir.is_dir():
        os.environ["PATH"] = str(ffmpeg_dir) + os.pathsep + os.environ.get("PATH", "")
        packaged_ffmpeg = next(ffmpeg_dir.glob("*.exe"), None)
        if packaged_ffmpeg:
            os.environ["GIGAAM_FFMPEG"] = str(packaged_ffmpeg)
else:
    src = APP_DIR / "src"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from gigaam_transcriber.config.manager import ConfigManager
from gigaam_transcriber.core.pipeline import open_in_explorer, run_pipeline_ex


def _portable_config() -> ConfigManager:
    """Return a config whose writable paths all live beside the executable."""
    cfg = ConfigManager(APP_DIR / "config.yaml")
    cfg.set("output.dir", str(RESULTS_DIR))
    cfg.set("output.segments_dir", str(RESULTS_DIR / "segments"))
    cfg.set("live.output.sessions_dir", str(RESULTS_DIR / "live"))
    cfg.set("model.dir", str(MODELS_DIR / "gigaam"))
    cfg.set("model.onnx_dir", str(MODELS_DIR / "onnx"))
    cfg.set("diarization.model_dir", str(MODELS_DIR / "diarization"))
    # Leave margin below GigaAM's strict 25-second short-form limit.  VAD
    # padding and sample rounding must never turn a valid chunk into 25 s + 1 sample.
    cfg.set("segmenter.max_seconds", 24.0)
    cfg.set("segmenter.target_seconds", 22.0)
    cfg.save()
    return cfg


def _run_headless(source: Path) -> int:
    """Run the packaged pipeline for end-to-end verification and log the result."""
    log_path = RESULTS_DIR / "full-cycle.log"
    cfg = _portable_config()
    cfg.set("diarization.enabled", True)
    cfg.save()

    def write_log(line: str) -> None:
        with log_path.open("a", encoding="utf-8") as stream:
            stream.write(line.rstrip() + "\n")

    log_path.write_text(f"INPUT: {source}\n", encoding="utf-8")
    if not source.is_file():
        write_log("ERROR: input file does not exist")
        return 2
    try:
        def report(event) -> None:
            write_log(f"{event.percent:3d}% | {event.label} | {event.detail}")

        result = run_pipeline_ex(source, cfg=cfg, out_dir=RESULTS_DIR, progress_cb=report)
        write_log(f"TXT: {result.txt_path}")
        write_log(f"JSON: {result.json_path}")
        write_log(f"SRT: {result.srt_path}")
        write_log("SUCCESS")
        return 0
    except Exception:
        details = traceback.format_exc()
        write_log(details)
        (RESULTS_DIR / "error.log").write_text(details, encoding="utf-8")
        return 1


class DesktopApp:
    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title("GigaAM — транскрипция по говорящим")
        self.root.geometry("760x470")
        self.root.minsize(650, 420)
        self.cfg = _portable_config()
        self.events: queue.Queue = queue.Queue()
        self.last_output: Path | None = None

        self.input_var = tk.StringVar()
        self.output_var = tk.StringVar(value=str(RESULTS_DIR))
        self.diarize_var = tk.BooleanVar(value=bool(self.cfg.get("diarization.enabled", True)))
        self.speakers_var = tk.IntVar(value=int(self.cfg.get("diarization.num_speakers", 0)))
        self.status_var = tk.StringVar(value="Выберите аудио или видеофайл")
        self._build()
        self.root.after(100, self._poll)

    def _build(self) -> None:
        pad = {"padx": 14, "pady": 8}
        root = ttk.Frame(self.root)
        root.pack(fill="both", expand=True)

        ttk.Label(root, text="Транскрипция аудио по говорящим", font=("Segoe UI", 17, "bold")).pack(anchor="w", **pad)

        files = ttk.LabelFrame(root, text="Файлы")
        files.pack(fill="x", **pad)
        files.columnconfigure(0, weight=1)
        ttk.Entry(files, textvariable=self.input_var).grid(row=0, column=0, sticky="ew", padx=8, pady=8)
        ttk.Button(files, text="Выбрать аудио / видео…", command=self._choose_input).grid(row=0, column=1, padx=8, pady=8)
        ttk.Entry(files, textvariable=self.output_var, state="readonly").grid(row=1, column=0, sticky="ew", padx=8, pady=8)
        ttk.Button(files, text="Открыть результаты", command=lambda: open_in_explorer(RESULTS_DIR)).grid(row=1, column=1, padx=8, pady=8)

        options = ttk.LabelFrame(root, text="Говорящие")
        options.pack(fill="x", **pad)
        ttk.Checkbutton(options, text="Определять, кто говорит", variable=self.diarize_var).pack(side="left", padx=10, pady=10)
        ttk.Label(options, text="Количество (0 = автоматически):").pack(side="left", padx=(24, 6))
        ttk.Spinbox(options, from_=0, to=20, textvariable=self.speakers_var, width=5).pack(side="left")

        self.progress = ttk.Progressbar(root, mode="determinate", maximum=100)
        self.progress.pack(fill="x", **pad)
        ttk.Label(root, textvariable=self.status_var, wraplength=700).pack(anchor="w", padx=14)

        buttons = ttk.Frame(root)
        buttons.pack(fill="x", padx=14, pady=14)
        self.start_button = ttk.Button(buttons, text="Начать обработку", command=self._start)
        self.start_button.pack(side="left")
        self.open_button = ttk.Button(buttons, text="Открыть результат", command=self._open, state="disabled")
        self.open_button.pack(side="left", padx=10)
        ttk.Button(
            buttons,
            text="Реальное время…",
            command=self._open_live,
        ).pack(side="right")

        ttk.Label(
            root,
            text="При первом запуске будут скачаны модели распознавания и определения голосов. "
                 "После этого обработка работает локально.",
            foreground="#666",
            wraplength=700,
        ).pack(anchor="w", padx=14, pady=(0, 10))

    def _choose_input(self) -> None:
        path = filedialog.askopenfilename(
            title="Выберите запись",
            filetypes=[("Аудио и видео", "*.wav *.mp3 *.m4a *.flac *.ogg *.mp4 *.mkv *.avi *.mov *.webm"), ("Все файлы", "*.*")],
        )
        if path:
            self.input_var.set(path)

    def _choose_output(self) -> None:
        path = filedialog.askdirectory(title="Куда сохранить результат")
        if path:
            self.output_var.set(path)

    def _start(self) -> None:
        source = Path(self.input_var.get().strip())
        if not source.is_file():
            messagebox.showwarning("Нет файла", "Выберите существующий аудио- или видеофайл.")
            return
        output = RESULTS_DIR
        self.cfg.set("output.dir", str(output))
        self.cfg.set("diarization.enabled", bool(self.diarize_var.get()))
        self.cfg.set("diarization.num_speakers", max(0, int(self.speakers_var.get())))
        self.cfg.save()
        self.progress["value"] = 0
        self.start_button["state"] = "disabled"
        self.open_button["state"] = "disabled"
        threading.Thread(target=self._work, args=(source, output), daemon=True).start()

    def _work(self, source: Path, output: Path) -> None:
        try:
            def report(event) -> None:
                self.events.put(("progress", event.percent, event.label, event.detail))
            result = run_pipeline_ex(source, cfg=self.cfg, out_dir=output, progress_cb=report)
            self.events.put(("done", result.txt_path.parent))
        except Exception as exc:
            details = traceback.format_exc()
            try:
                RESULTS_DIR.mkdir(parents=True, exist_ok=True)
                (RESULTS_DIR / "error.log").write_text(details, encoding="utf-8")
            except OSError:
                pass
            self.events.put(("error", f"{exc}\n\nПодробности: {RESULTS_DIR / 'error.log'}"))

    def _poll(self) -> None:
        try:
            while True:
                event = self.events.get_nowait()
                if event[0] == "progress":
                    _, percent, label, detail = event
                    self.progress["value"] = percent
                    self.status_var.set(f"{label}: {detail}" if detail else label)
                elif event[0] == "done":
                    self.last_output = Path(event[1])
                    self.progress["value"] = 100
                    self.status_var.set("Готово. TXT, JSON и SRT сохранены.")
                    self.start_button["state"] = "normal"
                    self.open_button["state"] = "normal"
                    messagebox.showinfo("Готово", "Транскрипция завершена.")
                elif event[0] == "error":
                    self.start_button["state"] = "normal"
                    self.status_var.set("Ошибка")
                    messagebox.showerror("Не удалось обработать файл", event[1])
        except queue.Empty:
            pass
        self.root.after(100, self._poll)

    def _open(self) -> None:
        if self.last_output:
            open_in_explorer(self.last_output)

    def _open_live(self) -> None:
        """Open the existing full live capture UI from the same executable."""
        if sys.platform != "win32":
            messagebox.showerror("Недоступно", "Режим реального времени работает только в Windows.")
            return
        try:
            from gigaam_transcriber.ui.gui import LiveGUI

            self.root.withdraw()
            LiveGUI(config_path=str(self.cfg.path)).run()
        except Exception as exc:
            messagebox.showerror("Live-режим не запущен", str(exc))
        finally:
            self.root.deiconify()

    def run(self) -> None:
        self.root.mainloop()


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--transcribe":
        raise SystemExit(_run_headless(Path(sys.argv[2])))
    DesktopApp().run()
