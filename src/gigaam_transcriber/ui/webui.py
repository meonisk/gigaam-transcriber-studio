"""Gradio Web UI for the GigaAM transcription pipeline.

Launched via `python main.py serve`. Reuses run_pipeline() from cli.py so
the web UI and the CLI always stay in sync.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Tuple

import gradio as gr

from gigaam_transcriber.config.manager import ConfigManager
from gigaam_transcriber.core.converter import SUPPORTED_EXTENSIONS
from gigaam_transcriber.core.pipeline import (
    cleanup_converted_recursive,
    cleanup_segments_recursive,
    run_pipeline,
    save_srt,
)
from gigaam_transcriber.config.catalog import (
    DEFAULT_RECOMMENDED,
    MODEL_INFO,
    asr_versions,
    is_cached,
)


# Accepted file extensions for the upload widget. We list them with the leading
# dot because Gradio's `file_types=` parameter expects that form.
ACCEPTED_FILE_TYPES: list[str] = sorted(SUPPORTED_EXTENSIONS)
ACCEPTED_HUMAN: str = ", ".join(e.lstrip(".") for e in ACCEPTED_FILE_TYPES)


# ── Helpers ─────────────────────────────────────────────────────────────────


def _model_choices() -> list[Tuple[str, str]]:
    """[(label, value), ...] — label includes a (cached) marker for clarity."""
    out = []
    for v in asr_versions():
        m = MODEL_INFO[v]
        cache_tag = "  ✓" if is_cached(v) else ""
        out.append((f"{v}{cache_tag} — {m.description}", v))
    return out


def _model_help() -> str:
    """Markdown table of model variants for the UI's info panel."""
    rows = [
        "| Версия | Описание | E2E | Кэш |",
        "|---|---|---|---|",
    ]
    for v in asr_versions():
        m = MODEL_INFO[v]
        rows.append(
            f"| `{v}` | {m.description} | {'✓' if m.e2e else '—'} | "
            f"{'✓' if is_cached(v) else '—'} |"
        )
    return "\n".join(rows)


# ── Pipeline wrapper for Gradio ─────────────────────────────────────────────


_SLUG_RE = re.compile(r"[^A-Za-z0-9_\-]+")


def _slug(name: str) -> str:
    """Make a filesystem-safe slug from a filename stem."""
    return _SLUG_RE.sub("_", name).strip("_") or "input"


def _ui_output_root(cfg: ConfigManager, src_name: str) -> Path:
    """Pick a stable, visible output dir for a single Web UI invocation.

    Layout:  <cfg.output.dir>/ui/<YYYYMMDD-HHMMSS>_<slug>/
    """
    base = Path(cfg.get("output.dir", "./output")).expanduser().resolve() / "ui"
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    return base / f"{stamp}_{_slug(src_name)}"


def _open_in_explorer(path: Path) -> None:
    """Best-effort open the folder in the OS file manager (Windows / mac / Linux)."""
    try:
        if sys.platform == "win32":
            os.startfile(str(path))         # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            os.system(f'open "{path}"')
        else:
            os.system(f'xdg-open "{path}"')
    except Exception:
        pass


def _transcribe_audio(
    file_path: str | None,
    model: str,
    target_seconds: float,
    min_silence_ms: int,
    backend: str,
    device: str,
    open_folder: bool,
    cfg: ConfigManager,
    progress=gr.Progress(),
):
    if not file_path:
        raise gr.Error("Загрузите файл (аудио или видео).")

    src = Path(file_path)

    # Validate extension; the pipeline relies on ffmpeg to convert anything in
    # SUPPORTED_EXTENSIONS to wav 16k mono.
    ext = src.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise gr.Error(
            f"Формат {ext or '(без расширения)'} не поддерживается. "
            f"Попробуйте: {ACCEPTED_HUMAN}."
        )

    # Apply UI-level overrides into a fresh in-memory config snapshot.
    cfg.set("segmenter.target_seconds", float(target_seconds))
    cfg.set("segmenter.min_silence_ms", int(min_silence_ms))

    # Stable output dir under ./output/ui/<timestamp>_<name>/  (visible to user).
    out_root = _ui_output_root(cfg, src.stem)
    out_root.mkdir(parents=True, exist_ok=True)

    def _cb(label: str, cur: float, total: int) -> None:
        progress(min(max(cur / total, 0.0), 1.0), desc=label)

    txt_path, payload = run_pipeline(
        src, cfg=cfg, model_version=model, backend=backend, device=device,
        out_dir=out_root, progress_cb=_cb,
    )

    # Build artefacts
    full_text = "\n".join(s["text"] for s in payload["segments"])
    table = [
        [s["start_fmt"], s["end_fmt"], round(s["end"] - s["start"], 2), s["text"]]
        for s in payload["segments"]
    ]

    json_path = txt_path.with_suffix(".json")
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    srt_path = txt_path.with_suffix(".srt")
    if not srt_path.exists():
        save_srt(payload["segments"], srt_path)

    saved_path_md = (
        f"**Сохранено в:**  `{out_root}`\n\n"
        f"- TXT:  `{txt_path}`\n"
        f"- JSON: `{json_path}`\n"
        f"- SRT:  `{srt_path}`"
    )

    if open_folder:
        _open_in_explorer(out_root)

    return full_text, table, str(txt_path), str(json_path), str(srt_path), saved_path_md


# ── UI builder ──────────────────────────────────────────────────────────────


def build_ui(cfg: ConfigManager) -> gr.Blocks:
    with gr.Blocks(title="GigaAM Transcriber") as demo:
        gr.Markdown(
            "# GigaAM Transcriber\n"
            "Загрузите **любой** аудио- или видео-файл — будет автоматически "
            "сконвертирован в WAV 16 kHz моно, нарезан по паузам (silero-vad) "
            "и распознан с пунктуацией."
        )

        with gr.Row():
            with gr.Column(scale=2):
                audio = gr.File(
                    label=f"Файл (поддерживается: {ACCEPTED_HUMAN})",
                    file_count="single",
                    file_types=ACCEPTED_FILE_TYPES,
                    type="filepath",
                    height=180,
                )
                with gr.Accordion("Модель", open=True):
                    model = gr.Dropdown(
                        choices=_model_choices(),
                        value=str(cfg.get("model.version", DEFAULT_RECOMMENDED)),
                        label="Версия GigaAM",
                    )
                    gr.Markdown(_model_help())
                with gr.Accordion("Сегментация", open=False):
                    target = gr.Slider(
                        5.0, 30.0,
                        value=float(cfg.get("segmenter.target_seconds", 25.0)),
                        step=0.5, label="Целевая длина чанка, сек",
                    )
                    silence = gr.Slider(
                        100, 1000,
                        value=int(cfg.get("segmenter.min_silence_ms", 300)),
                        step=50, label="Минимальная пауза, мс",
                    )
                with gr.Accordion("Производительность", open=False):
                    backend = gr.Radio(
                        ["auto", "torch", "onnx"],
                        value=str(cfg.get("model.backend", "auto")),
                        label="Backend",
                    )
                    device = gr.Radio(
                        ["auto", "cpu", "cuda"],
                        value=str(cfg.get("model.device", "auto")),
                        label="Device",
                    )
                with gr.Accordion("Куда сохранять", open=False):
                    default_out = str(
                        Path(cfg.get("output.dir", "./output")).expanduser().resolve() / "ui"
                    )
                    gr.Markdown(
                        f"Каждый запуск пишет в подпапку  \n"
                        f"`{default_out}` / `<дата-время>_<имя_файла>` / "
                        f"{{converted, segments, transcripts}}\n\n"
                        f"Измените `output.dir` в `config.yaml`, чтобы перенести базу."
                    )
                    open_folder = gr.Checkbox(
                        value=False,
                        label="Открыть папку в проводнике после завершения",
                    )
                with gr.Accordion("Очистка диска", open=False):
                    gr.Markdown(
                        "Промежуточные данные можно удалить — `transcripts/` "
                        "(.txt/.json/.srt) останется."
                    )
                    cleanup_status = gr.Markdown("")
                    with gr.Row():
                        clean_seg_btn = gr.Button("Очистить segments/", size="sm")
                        clean_conv_btn = gr.Button("Очистить converted/", size="sm")
                go = gr.Button("Транскрибировать", variant="primary", size="lg")

            with gr.Column(scale=3):
                text_out = gr.Textbox(label="Текст", lines=14)
                table_out = gr.Dataframe(
                    label="Сегменты",
                    headers=["start", "end", "dur", "text"],
                    wrap=True,
                    row_count=(0, "dynamic"),
                )
                saved_md = gr.Markdown("", visible=True)
                with gr.Row():
                    txt_file = gr.File(label="TXT", interactive=False)
                    json_file = gr.File(label="JSON", interactive=False)
                    srt_file = gr.File(label="SRT", interactive=False)

        go.click(
            fn=lambda *args: _transcribe_audio(*args, cfg=cfg),
            inputs=[audio, model, target, silence, backend, device, open_folder],
            outputs=[text_out, table_out, txt_file, json_file, srt_file, saved_md],
        )

        clean_seg_btn.click(
            fn=lambda: _cleanup_action(cfg, "segments"),
            inputs=None,
            outputs=cleanup_status,
        )
        clean_conv_btn.click(
            fn=lambda: _cleanup_action(cfg, "converted"),
            inputs=None,
            outputs=cleanup_status,
        )

    return demo


def _cleanup_action(cfg: ConfigManager, kind: str) -> str:
    output_root = Path(cfg.get("output.dir", "./output")).expanduser().resolve()
    if kind == "segments":
        dirs, files, size = cleanup_segments_recursive(output_root)
    elif kind == "converted":
        dirs, files, size = cleanup_converted_recursive(output_root)
    else:
        return f"Неизвестный тип: {kind}"
    if dirs == 0:
        return f"Нет `{kind}/` директорий под `{output_root}`."
    return (
        f"✓ Удалено `{kind}/`: **{dirs}** директор(ий), **{files}** файл(ов), "
        f"освобождено **{size / 1_048_576:.1f} MB**."
    )


if __name__ == "__main__":
    cfg = ConfigManager("config.yaml")
    build_ui(cfg).launch()
