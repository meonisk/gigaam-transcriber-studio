"""Gradio Web UI — тонкий слой над core.pipeline.

Никакой бизнес-логики: формирование артефактов, путей и cleanup делегируется
в core. UI собирает значения виджетов, вызывает run_pipeline_ex, рендерит
результат через build_artefacts.
"""

from __future__ import annotations

from pathlib import Path

import gradio as gr

from gigaam_transcriber.config.catalog import (
    DEFAULT_RECOMMENDED,
    MODEL_INFO,
    asr_versions,
    is_cached,
)
from gigaam_transcriber.config.manager import ConfigManager
from gigaam_transcriber.core.converter import SUPPORTED_EXTENSIONS
from gigaam_transcriber.core.pipeline import (
    build_artefacts,
    cleanup,
    make_run_output_dir,
    open_in_explorer,
    run_pipeline_ex,
    validate_input_extension,
)
from gigaam_transcriber.core.progress import ProgressEvent, STAGE_LABEL


ACCEPTED_FILE_TYPES: list[str] = sorted(SUPPORTED_EXTENSIONS)
ACCEPTED_HUMAN: str = ", ".join(e.lstrip(".") for e in ACCEPTED_FILE_TYPES)


# ── UI helpers (только форматирование, без логики) ──────────────────────────


def _model_choices() -> list[tuple[str, str]]:
    out = []
    for v in asr_versions():
        m = MODEL_INFO[v]
        cache_tag = "  ✓" if is_cached(v) else ""
        out.append((f"{v}{cache_tag} — {m.description}", v))
    return out


def _model_help() -> str:
    rows = ["| Версия | Описание | E2E | Кэш |", "|---|---|---|---|"]
    for v in asr_versions():
        m = MODEL_INFO[v]
        rows.append(
            f"| `{v}` | {m.description} | {'✓' if m.e2e else '—'} | "
            f"{'✓' if is_cached(v) else '—'} |"
        )
    return "\n".join(rows)


def _format_progress_label(ev: ProgressEvent) -> str:
    """Что показать в gr.Progress(desc=…)."""
    head = STAGE_LABEL.get(ev.stage, ev.stage)
    if ev.cached:
        head += " (кэш)"
    if ev.sub_total > 1 and ev.stage == "transcribe":
        head += f"  {ev.sub_done}/{ev.sub_total}"
    if ev.detail:
        head += f"  ·  {ev.detail}"
    return head


# ── Gradio handlers ─────────────────────────────────────────────────────────


def _transcribe_audio(
    file_path: str | None,
    model: str,
    target_seconds: float,
    min_silence_ms: int,
    backend: str,
    device: str,
    open_folder: bool,
    force: bool,
    cfg: ConfigManager,
    progress=gr.Progress(),
):
    if not file_path:
        raise gr.Error("Загрузите файл (аудио или видео).")
    src = Path(file_path)
    try:
        validate_input_extension(src)
    except ValueError as exc:
        raise gr.Error(str(exc))

    cfg.set("segmenter.target_seconds", float(target_seconds))
    cfg.set("segmenter.min_silence_ms", int(min_silence_ms))

    out_root = make_run_output_dir(cfg, src.stem)

    def _cb(ev: ProgressEvent) -> None:
        progress(min(max(ev.fraction, 0.0), 1.0), desc=_format_progress_label(ev))

    try:
        result = run_pipeline_ex(
            src, cfg=cfg, model_version=model, backend=backend, device=device,
            out_dir=out_root, progress_cb=_cb, force=force,
        )
    except Exception as exc:
        raise gr.Error(str(exc))

    art = build_artefacts(result, out_root)

    if open_folder:
        open_in_explorer(out_root)

    return (
        art.full_text,
        art.table,
        str(art.txt_path),
        str(art.json_path),
        str(art.srt_path) if art.srt_path else None,
        art.saved_summary_md,
    )


def _cleanup_action(cfg: ConfigManager, kind: str) -> str:
    output_root = Path(cfg.get("output.dir", "./output")).expanduser().resolve()
    rep = cleanup(output_root, kind)
    if rep.empty:
        return f"Нет `{kind}/` директорий под `{rep.root}`."
    return (
        f"✓ Удалено `{kind}/`: **{rep.dirs}** директор(ий), **{rep.files}** файл(ов), "
        f"освобождено **{rep.mb:.1f} MB**."
    )


# ── UI builder ──────────────────────────────────────────────────────────────


def build_ui(cfg: ConfigManager) -> gr.Blocks:
    with gr.Blocks(title="GigaAM Transcriber") as demo:
        gr.Markdown(
            "# GigaAM Transcriber\n"
            "Загрузите **любой** аудио- или видео-файл — будет автоматически "
            "сконвертирован в WAV 16 kHz моно, нарезан по паузам (silero-vad) "
            "и распознан с пунктуацией.\n\n"
            "_Повторный запуск использует кэш: уже сконвертированный WAV, "
            "сегменты по manifest и готовый JSON не пересчитываются._"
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
                with gr.Accordion("Кэш", open=False):
                    gr.Markdown(
                        "По умолчанию пайплайн **не пересчитывает** уже готовое: "
                        "WAV (если есть), сегменты (по manifest), JSON-транскрипт. "
                        "Поставьте галку — и всё сделается заново."
                    )
                    force = gr.Checkbox(
                        value=False,
                        label="Игнорировать кэш (всё пересчитать)",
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
            inputs=[audio, model, target, silence, backend, device, open_folder, force],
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


if __name__ == "__main__":
    cfg = ConfigManager("config.yaml")
    build_ui(cfg).launch()
