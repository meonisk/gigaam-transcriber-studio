"""UI-agnostic pipeline orchestration.

Single source of truth for `convert → smart-segment → transcribe → save`,
shared by CLI, TUI и Web UI. Прогресс репортится через callback —
любой UI оборачивает его в свой прогресс-бар.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from gigaam_transcriber.config.catalog import (
    MODEL_INFO,
    ORDERED_VERSIONS,
    asr_versions,
)
from gigaam_transcriber.config.manager import ConfigManager
from gigaam_transcriber.core.converter import AudioConverter, require_ffmpeg
from gigaam_transcriber.core.transcriber import Transcriber

log = logging.getLogger(__name__)

ProgressCb = Callable[[str, float, int], None]


class ModelValidationError(ValueError):
    """Выбранная версия модели не подходит для транскрипции."""


def validate_model(version: str) -> str:
    """Проверить версию модели. Возвращает её обратно либо кидает ModelValidationError."""
    if version not in MODEL_INFO:
        raise ModelValidationError(
            f"Неизвестная модель: {version!r}. "
            f"Доступно: {', '.join(ORDERED_VERSIONS)}"
        )
    if not MODEL_INFO[version].asr_ready:
        raise ModelValidationError(
            f"{version} — это SSL foundation-модель, она не возвращает текст. "
            f"Выберите ASR-модель: {', '.join(asr_versions())}"
        )
    return version


def save_srt(segments: List[dict], srt_path: Path) -> None:
    """Записать SRT-файл из списка сегментов с ключами start/end/text."""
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


def _dir_stats(path: Path) -> Tuple[int, int]:
    """(files, bytes) для path, рекурсивно. (0, 0) если path отсутствует."""
    if not path.exists():
        return (0, 0)
    files = 0
    total = 0
    for p in path.rglob("*"):
        if p.is_file():
            files += 1
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return files, total


def cleanup_stem_segments(segments_dir: Path) -> Tuple[int, int]:
    """Удалить per-stem папку сегментов. Возвращает (файлов, байт) до удаления."""
    files, size = _dir_stats(segments_dir)
    if files:
        shutil.rmtree(segments_dir, ignore_errors=True)
    return files, size


def _cleanup_recursive(output_root: Path, dir_name: str) -> Tuple[int, int, int]:
    """Рекурсивно удалить все поддиректории с именем `dir_name` под output_root.

    transcripts/ всегда остаётся нетронутым (вызовом передают только
    промежуточные имена: segments / converted).
    Возвращает (директорий_удалено, файлов, байт).
    """
    if dir_name == "transcripts":
        raise ValueError("transcripts/ удалять нельзя — это финальные результаты.")
    output_root = output_root.expanduser().resolve()
    if not output_root.exists():
        return (0, 0, 0)
    dirs_removed = 0
    total_files = 0
    total_size = 0
    for p in list(output_root.rglob(dir_name)):
        if p.is_dir():
            files, size = _dir_stats(p)
            total_files += files
            total_size += size
            shutil.rmtree(p, ignore_errors=True)
            dirs_removed += 1
    return dirs_removed, total_files, total_size


def cleanup_segments_recursive(output_root: Path) -> Tuple[int, int, int]:
    """Удалить все output/**/segments/ под output_root."""
    return _cleanup_recursive(output_root, "segments")


def cleanup_converted_recursive(output_root: Path) -> Tuple[int, int, int]:
    """Удалить все output/**/converted/ (промежуточные WAV 16 kHz mono) под output_root."""
    return _cleanup_recursive(output_root, "converted")


def segment_audio(
    wav: Path,
    segments_dir: Path,
    seg_cfg: dict,
    conv: AudioConverter,
) -> List[Tuple[Path, float, float]]:
    """Нарезать WAV по конфигу. silero (умная VAD) с откатом на fixed-window."""
    engine = str(seg_cfg.get("engine", "silero")).lower()
    if engine == "fixed":
        return conv.segment_fixed(wav, segments_dir)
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
        log.warning("silero-vad недоступен (%s); fallback на fixed-window.", exc)
        return conv.segment_fixed(wav, segments_dir)


def run_pipeline(
    input_path: Path,
    *,
    cfg: ConfigManager,
    model_version: Optional[str] = None,
    backend: Optional[str] = None,
    device: Optional[str] = None,
    out_dir: Optional[Path] = None,
    progress_cb: Optional[ProgressCb] = None,
) -> Tuple[Path, dict]:
    """Полный пайплайн на одном файле: convert → segment → transcribe → save.

    Возвращает (txt_path, payload). payload — это dict, который пишется в JSON.
    Кидает FileNotFoundError, RuntimeError или ModelValidationError.
    """
    require_ffmpeg()

    if model_version:
        cfg.set("model.version", validate_model(model_version))
    if backend:
        cfg.set("model.backend", backend)
        cfg.set("model.use_onnx", backend == "onnx")
    if device:
        cfg.set("model.device", device)

    output_root = (out_dir or Path(cfg.get("output.dir", "./output"))).expanduser().resolve()
    conv_dir = output_root / "converted"
    seg_root = output_root / "segments"
    trans_dir = output_root / "transcripts"

    TOTAL = 4

    def emit(label: str, cur: float) -> None:
        if progress_cb:
            progress_cb(label, cur, TOTAL)

    emit("Конвертация в WAV", 0)
    conv = AudioConverter(cfg.data["converter"])
    wav = conv.convert_to_wav(input_path, conv_dir)
    emit("Конвертация в WAV", 1)

    emit("Поиск пауз и сегментация", 1)
    seg_cfg = cfg.data["segmenter"]
    segments_dir = seg_root / input_path.stem
    segments = segment_audio(wav, segments_dir, seg_cfg, conv)
    if not segments:
        raise RuntimeError("Сегменты не созданы — silero-vad не нашёл речи.")
    emit(f"Сегментов найдено: {len(segments)}", 2)

    tr = Transcriber(cfg.data)
    tr.setup()

    def _segment_cb(done: int, total: int, label: str) -> None:
        emit(label, 2 + (done / max(total, 1)))

    results = tr.transcribe_segments(segments, progress_cb=_segment_cb)
    emit(f"Транскрипция готова ({len(results)} сегмент.)", 3)

    emit("Сохранение результатов", 3)
    out_stem = trans_dir / f"{input_path.stem}_gigaam"
    duration = segments[-1][2]
    tr.save_results(results, out_stem, original=input_path.name, duration=duration)

    if cfg.get("output.save_srt", True):
        save_srt(results, out_stem.with_suffix(".srt"))

    if cfg.get("output.cleanup_segments_after_pipeline", False):
        files, size = cleanup_stem_segments(segments_dir)
        if files:
            log.info(
                "Сегменты удалены: %d файлов (%.1f MB) → %s",
                files, size / 1_048_576, segments_dir,
            )

    emit("Готово", 4)
    payload = {
        "original_file": input_path.name,
        "duration": duration,
        "segments": results,
    }
    return out_stem.with_suffix(".txt"), payload
