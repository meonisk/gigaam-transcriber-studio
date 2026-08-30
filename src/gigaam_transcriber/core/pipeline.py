"""UI-agnostic pipeline orchestration.

Единственный источник истины для `convert → smart-segment → transcribe → save`.
CLI, TUI и Web UI делают только три вещи:
    1) собирают конфиг + путь от пользователя,
    2) показывают прогресс через ProgressEvent,
    3) показывают результат, который собрал `build_artefacts`.

Никакой бизнес-логики в ui/* быть не должно.

Оптимизации:
    • convert  — пропускается, если выходной WAV уже есть (и его размер > 0).
    • segment  — пропускается по manifest'у в segments_dir/manifest.json,
                 если параметры и WAV совпадают.
    • transcribe — пропускается, если уже есть валидный <stem>_gigaam.json
                 со списком сегментов, совпадающим по именам файлов и
                 (start, end). Частичные кэши учитываются: уже распознанные
                 сегменты не перетранскрибируются.
    • save     — TXT/JSON/SRT всегда обновляются (это копейки).

Для отключения кэша используйте `force=True` (или гранулярные флаги
`force_resegment` / `force_retranscribe`).
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from gigaam_transcriber.config.catalog import (
    MODEL_INFO,
    ORDERED_VERSIONS,
    asr_versions,
)
from gigaam_transcriber.config.manager import ConfigManager
from gigaam_transcriber.core.cache import (
    SegParams,
    artefact_path,
    merge_partial_results,
    read_segments_cache,
    read_transcript_cache,
    transcript_json_path,
    write_segments_cache,
)
from gigaam_transcriber.core.converter import (
    AudioConverter,
    SUPPORTED_EXTENSIONS,
    collect_files,
    converted_wav_name,
    require_ffmpeg,
)
from gigaam_transcriber.core.progress import (
    LegacyCb,
    ProgressCb,
    ProgressEvent,
    STAGE_LABEL,
    adapt_legacy,
    noop,
)
from gigaam_transcriber.core.transcriber import Transcriber

log = logging.getLogger(__name__)


# ── Ошибки ──────────────────────────────────────────────────────────────────


class ModelValidationError(ValueError):
    """Выбранная версия модели не подходит для транскрипции."""


# ── Валидация модели ────────────────────────────────────────────────────────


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


# ── SRT writer ──────────────────────────────────────────────────────────────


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
            speaker = str(seg.get("speaker", "")).strip()
            prefix = f"[{speaker}] " if speaker else ""
            fh.write(f"{i}\n{_ts(seg['start'])} --> {_ts(seg['end'])}\n{prefix}{seg['text']}\n\n")


def transcript_text(segments: List[dict]) -> str:
    """Human-readable transcript, with speaker labels when available."""
    lines: List[str] = []
    previous = None
    for segment in segments:
        text = str(segment.get("text", "")).strip()
        if not text:
            continue
        speaker = str(segment.get("speaker", "")).strip()
        if speaker:
            # Keep every ASR segment on a line, but avoid repeating a label
            # while the same person continues speaking.
            if speaker != previous:
                lines.append(f"{speaker}: {text}")
            elif lines:
                lines[-1] += f" {text}"
            previous = speaker
        else:
            lines.append(text)
            previous = None
    return "\n".join(lines) + ("\n" if lines else "")


# ── Очистка ─────────────────────────────────────────────────────────────────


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

    transcripts/ всегда остаётся нетронутым.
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
    return _cleanup_recursive(output_root, "segments")


def cleanup_converted_recursive(output_root: Path) -> Tuple[int, int, int]:
    return _cleanup_recursive(output_root, "converted")


@dataclass
class CleanupReport:
    kind: str                 # "segments" / "converted"
    dirs: int
    files: int
    bytes: int
    root: Path

    @property
    def mb(self) -> float:
        return self.bytes / 1_048_576

    @property
    def empty(self) -> bool:
        return self.dirs == 0


def cleanup(output_root: Path, kind: str) -> CleanupReport:
    """UI-friendly обёртка над cleanup_*_recursive."""
    output_root = output_root.expanduser().resolve()
    if kind == "segments":
        d, f, b = cleanup_segments_recursive(output_root)
    elif kind == "converted":
        d, f, b = cleanup_converted_recursive(output_root)
    else:
        raise ValueError(f"Unknown cleanup kind: {kind}")
    return CleanupReport(kind=kind, dirs=d, files=f, bytes=b, root=output_root)


def preview_cleanup(output_root: Path, kinds: List[str]) -> Dict[str, List[Path]]:
    """Сухой просмотр — какие директории *будут* удалены, без удаления.

    Возвращает {kind: [path, ...]}. Используется CLI'ем для подтверждения.
    """
    output_root = output_root.expanduser().resolve()
    out: Dict[str, List[Path]] = {}
    if not output_root.exists():
        return {k: [] for k in kinds}
    for k in kinds:
        if k == "transcripts":
            raise ValueError("transcripts/ удалять нельзя.")
        out[k] = [p for p in output_root.rglob(k) if p.is_dir()]
    return out


# ── Сегментация ─────────────────────────────────────────────────────────────


def segment_audio(
    wav: Path,
    segments_dir: Path,
    seg_cfg: dict,
    conv: AudioConverter,
) -> List[Tuple[Path, float, float]]:
    """Нарезать WAV по конфигу. silero (умная VAD) с откатом на fixed-window."""
    engine = str(seg_cfg.get("engine", "silero")).lower()
    # The fixed-window fallback must honour the same hard ceiling as silero:
    # converter.segment_length defaults to 25 s, which is exactly GigaAM's
    # short-form limit and leaves no margin for rounding.
    window = max(1, int(float(seg_cfg.get("max_seconds", 30.0))))
    if engine == "fixed":
        return conv.segment_fixed(wav, segments_dir, segment_length=window)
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
        return conv.segment_fixed(wav, segments_dir, segment_length=window)


# ── Артефакты для UI ────────────────────────────────────────────────────────


@dataclass
class PipelineResult:
    """То, что пайплайн возвращает наружу."""

    txt_path: Path
    json_path: Path
    srt_path: Optional[Path]
    payload: Dict[str, Any]
    cached_segments: bool = False           # True → silero-vad не запускали
    cached_transcripts: bool = False        # True → ASR не запускали (полный кэш)
    transcribed_count: int = 0              # сколько сегментов реально прогнали через ASR
    elapsed_seconds: float = 0.0


@dataclass
class Artefacts:
    """Готовые к отображению данные."""

    full_text: str
    table: List[List[Any]]                  # [[start, end, dur, text], ...]
    txt_path: Path
    json_path: Path
    srt_path: Optional[Path]
    saved_summary_md: str


def build_artefacts(result: PipelineResult, original_dir: Path) -> Artefacts:
    """Собрать данные для UI из PipelineResult.

    Возвращает текст, таблицу сегментов и markdown-сводку «куда сохранили».
    """
    segs = result.payload.get("segments", [])
    full_text = transcript_text(segs).rstrip()
    table = [
        [
            s.get("start_fmt", ""),
            s.get("end_fmt", ""),
            round(float(s.get("end", 0.0)) - float(s.get("start", 0.0)), 2),
            s.get("text", ""),
        ]
        for s in segs
    ]
    lines = [f"**Сохранено в:**  `{original_dir}`", ""]
    lines.append(f"- TXT:  `{result.txt_path}`")
    lines.append(f"- JSON: `{result.json_path}`")
    if result.srt_path:
        lines.append(f"- SRT:  `{result.srt_path}`")
    if result.cached_transcripts:
        lines.append("")
        lines.append("_Кэш: ASR не запускался — все сегменты были взяты из готового JSON._")
    elif result.cached_segments:
        lines.append("")
        lines.append("_Кэш: сегментация взята из manifest, ASR прогнан только по новым/недостающим._")
    return Artefacts(
        full_text=full_text,
        table=table,
        txt_path=result.txt_path,
        json_path=result.json_path,
        srt_path=result.srt_path,
        saved_summary_md="\n".join(lines),
    )


# ── Файловые помощники для UI ───────────────────────────────────────────────


_SLUG_RE = re.compile(r"[^A-Za-z0-9_\-]+")


def slugify(name: str) -> str:
    return _SLUG_RE.sub("_", name).strip("_") or "input"


def make_run_output_dir(cfg: ConfigManager, src_name: str) -> Path:
    """Стабильная видимая папка под один UI-запуск (Web UI / TUI кнопкой).

    `<cfg.output.dir>/ui/<YYYYMMDD-HHMMSS>_<slug>/`
    """
    base = Path(cfg.get("output.dir", "./output")).expanduser().resolve() / "ui"
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    out = base / f"{stamp}_{slugify(src_name)}"
    out.mkdir(parents=True, exist_ok=True)
    return out


def open_in_explorer(path: Path) -> None:
    """Открыть папку в проводнике (Win / mac / Linux). Best-effort."""
    try:
        if sys.platform == "win32":
            os.startfile(str(path))            # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            os.system(f'open "{path}"')
        else:
            os.system(f'xdg-open "{path}"')
    except Exception as exc:
        log.debug("open_in_explorer(%s) failed: %s", path, exc)


def format_duration(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def validate_input_extension(path: Path) -> None:
    """Бросить ValueError, если расширение файла не поддерживается."""
    if path.is_dir():
        return
    ext = path.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(
            f"Формат {ext or '(без расширения)'} не поддерживается. "
            f"Поддерживаются: {', '.join(sorted(SUPPORTED_EXTENSIONS))}."
        )


# ── Главный пайплайн ────────────────────────────────────────────────────────


def run_pipeline(
    input_path: Path,
    *,
    cfg: ConfigManager,
    model_version: Optional[str] = None,
    backend: Optional[str] = None,
    device: Optional[str] = None,
    out_dir: Optional[Path] = None,
    progress_cb: Optional[ProgressCb | LegacyCb] = None,
    force: bool = False,
    force_resegment: bool = False,
    force_retranscribe: bool = False,
) -> Tuple[Path, dict]:
    """Полный пайплайн на одном файле: convert → segment → transcribe → save.

    Возвращает (txt_path, payload) — для совместимости со старым кодом.
    Для UI лучше использовать `run_pipeline_ex`, который возвращает
    PipelineResult со всей метаинформацией (cached / elapsed / counts).
    """
    res = run_pipeline_ex(
        input_path,
        cfg=cfg,
        model_version=model_version,
        backend=backend,
        device=device,
        out_dir=out_dir,
        progress_cb=progress_cb,
        force=force,
        force_resegment=force_resegment,
        force_retranscribe=force_retranscribe,
    )
    return res.txt_path, res.payload


def _resolve_progress_cb(progress_cb) -> ProgressCb:
    if progress_cb is None:
        return noop
    # ProgressCb принимает один аргумент (ProgressEvent), legacy — три.
    try:
        argc = progress_cb.__code__.co_argcount  # type: ignore[attr-defined]
    except AttributeError:
        return progress_cb  # callable без __code__ — считаем новым
    if argc == 1:
        return progress_cb
    return adapt_legacy(progress_cb)


def run_pipeline_ex(
    input_path: Path,
    *,
    cfg: ConfigManager,
    model_version: Optional[str] = None,
    backend: Optional[str] = None,
    device: Optional[str] = None,
    out_dir: Optional[Path] = None,
    progress_cb: Optional[ProgressCb | LegacyCb] = None,
    force: bool = False,
    force_resegment: bool = False,
    force_retranscribe: bool = False,
) -> PipelineResult:
    """Полный пайплайн с подробным результатом и кэшированием."""
    started = time.monotonic()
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

    emit = _resolve_progress_cb(progress_cb)
    emit(ProgressEvent(stage="init", label=STAGE_LABEL["init"], detail=input_path.name))

    # 1) Convert ────────────────────────────────────────────────────────────
    conv = AudioConverter(cfg.data["converter"])
    out_wav = conv_dir / converted_wav_name(input_path)
    convert_cached = out_wav.exists() and out_wav.stat().st_size > 0 and not force
    if convert_cached:
        emit(ProgressEvent(
            stage="convert",
            label=STAGE_LABEL["convert"] + " (кэш)",
            detail=f"{out_wav.name}  ·  {out_wav.stat().st_size / 1_048_576:.1f} MB",
            sub_done=1, sub_total=1, cached=True,
        ))
        wav = out_wav
    else:
        emit(ProgressEvent(
            stage="convert", label=STAGE_LABEL["convert"], detail=input_path.name,
            sub_done=0, sub_total=1,
        ))
        wav = conv.convert_to_wav(input_path, conv_dir)
        emit(ProgressEvent(
            stage="convert", label=STAGE_LABEL["convert"], detail=wav.name,
            sub_done=1, sub_total=1,
        ))

    # 2) Segment ────────────────────────────────────────────────────────────
    seg_cfg = cfg.data["segmenter"]
    segments_dir = seg_root / input_path.stem
    seg_params = SegParams.from_config(seg_cfg)

    cached_segments = (
        None if (force or force_resegment)
        else read_segments_cache(segments_dir, wav, seg_params)
    )
    if cached_segments is not None:
        segments = cached_segments
        seg_cached = True
        emit(ProgressEvent(
            stage="segment",
            label=STAGE_LABEL["segment"] + " (кэш)",
            detail=f"manifest: {len(segments)} сегмент(ов)",
            sub_done=len(segments), sub_total=len(segments), cached=True,
        ))
    else:
        emit(ProgressEvent(
            stage="segment", label=STAGE_LABEL["segment"], detail="silero-vad…",
            sub_done=0, sub_total=1,
        ))
        segments = segment_audio(wav, segments_dir, seg_cfg, conv)
        if not segments:
            raise RuntimeError("Сегменты не созданы — silero-vad не нашёл речи.")
        write_segments_cache(segments_dir, wav, seg_params, segments)
        seg_cached = False
        avg = sum(e - s for _, s, e in segments) / max(len(segments), 1)
        emit(ProgressEvent(
            stage="segment",
            label=STAGE_LABEL["segment"],
            detail=f"{len(segments)} сегмент(ов), avg {avg:.1f}s",
            sub_done=1, sub_total=1,
        ))

    # 3) Transcribe ─────────────────────────────────────────────────────────
    out_stem = trans_dir / f"{input_path.stem}_gigaam"

    cached_full = (
        None if (force or force_retranscribe)
        else read_transcript_cache(out_stem, segments)
    )
    if cached_full is not None:
        results = cached_full
        transcribed = 0
        all_cached = True
        emit(ProgressEvent(
            stage="transcribe",
            label=STAGE_LABEL["transcribe"] + " (кэш)",
            detail=f"{len(results)} сегмент(ов) уже распознаны",
            sub_done=len(results), sub_total=len(results), cached=True,
        ))
    else:
        # Частичный кэш: сверим имена файлов с прошлым JSON и ASR-нем только дыры.
        slots, missing_idx = (
            ([None] * len(segments), list(range(len(segments))))
            if (force or force_retranscribe)
            else merge_partial_results(
                segments,
                read_transcript_cache(out_stem, segments) or _read_json_segments(out_stem),
            )
        )
        all_cached = False

        tr = Transcriber(cfg.data)
        tr.setup()

        total = len(segments)
        cached_count = total - len(missing_idx)
        seg_started = time.monotonic()

        if cached_count:
            emit(ProgressEvent(
                stage="transcribe",
                label=STAGE_LABEL["transcribe"] + f" · {cached_count}/{total} из кэша",
                detail="дораспознавание недостающих сегментов…",
                sub_done=cached_count, sub_total=total, cached=False,
                extra={"cached_segments": cached_count},
            ))

        transcribed = 0
        # Батчевая транскрипция: разбиваем недостающие сегменты на пачки по
        # batch_size и шлём одним вызовом ONNX. Это в разы быстрее, чем
        # одиночные вызовы (encoder прогоняется одной матрицей).
        batch_size = int(cfg.get("transcribe.batch_size", 16))
        n_missing = len(missing_idx)
        for batch_start in range(0, n_missing, batch_size):
            batch_idx = missing_idx[batch_start: batch_start + batch_size]
            batch_paths = [segments[i][0] for i in batch_idx]
            done_before = cached_count + batch_start
            elapsed = time.monotonic() - seg_started
            avg_per = elapsed / max(batch_start, 1) if batch_start > 0 else 0.0
            remaining = n_missing - batch_start
            eta = avg_per * remaining if avg_per else 0.0
            emit(ProgressEvent(
                stage="transcribe",
                label=f"{STAGE_LABEL['transcribe']} · {done_before + 1}–{min(done_before + len(batch_idx), total)}/{total}",
                detail=(f"батч {len(batch_idx)} сегмент(ов)"
                        + (f"  ·  ETA {format_duration(eta)}" if eta else "")),
                sub_done=done_before,
                sub_total=total,
                extra={
                    "batch_size": len(batch_idx),
                    "elapsed_segments": elapsed,
                    "avg_per_segment": avg_per,
                    "eta_seconds": eta,
                },
            ))
            texts = tr.transcribe_batch(batch_paths, batch_size=batch_size)
            for i, idx in enumerate(batch_idx):
                seg_path, start, end = segments[idx]
                slots[idx] = {
                    "segment": idx,
                    "start": round(float(start), 3),
                    "end": round(float(end), 3),
                    "start_fmt": _fmt_time(float(start)),
                    "end_fmt": _fmt_time(float(end)),
                    "text": texts[i] if i < len(texts) else "",
                    "file": str(seg_path),
                }
                transcribed += 1
            emit(ProgressEvent(
                stage="transcribe",
                label=f"{STAGE_LABEL['transcribe']} · {done_before + len(batch_idx)}/{total}",
                detail=f"батч готов ✓",
                sub_done=done_before + len(batch_idx),
                sub_total=total,
                extra={"elapsed_segments": time.monotonic() - seg_started},
            ))

        # Защита от форс-слотов с None.
        results = [s for s in slots if s is not None]

    # 4) Speaker diarization ───────────────────────────────────────────────
    if cfg.get("diarization.enabled", True):
        emit(ProgressEvent(
            stage="diarize", label=STAGE_LABEL["diarize"],
            detail="подготовка локальных ONNX-моделей…", sub_done=0, sub_total=1,
        ))
        from gigaam_transcriber.core.diarizer import SpeakerDiarizer, assign_speakers

        def diarization_progress(detail: str) -> None:
            emit(ProgressEvent(
                stage="diarize", label=STAGE_LABEL["diarize"],
                detail=detail, sub_done=0, sub_total=1,
            ))

        turns = SpeakerDiarizer(cfg.data).process(wav, diarization_progress)
        results = assign_speakers(results, turns)
        # Считаем голоса по транскрипту: кластеры, попавшие только в паузы,
        # пользователь в тексте всё равно не увидит.
        voices = {r.get("speaker_id") for r in results} - {None}
        emit(ProgressEvent(
            stage="diarize", label=STAGE_LABEL["diarize"],
            detail=f"найдено голосов: {len(voices)}",
            sub_done=1, sub_total=1,
        ))
    else:
        emit(ProgressEvent(
            stage="diarize", label=STAGE_LABEL["diarize"], detail="отключено",
            sub_done=1, sub_total=1, cached=True,
        ))

    # 5) Save ──────────────────────────────────────────────────────────────
    emit(ProgressEvent(stage="save", label=STAGE_LABEL["save"],
                       sub_done=0, sub_total=2))
    duration = float(segments[-1][2]) if segments else 0.0
    payload = {
        "original_file": input_path.name,
        "duration": duration,
        "segments": results,
    }

    out_stem.parent.mkdir(parents=True, exist_ok=True)
    if cfg.get("output.save_json", True):
        artefact_path(out_stem, ".json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    if cfg.get("output.save_txt", True):
        txt_body = transcript_text(results)
        artefact_path(out_stem, ".txt").write_text(txt_body, encoding="utf-8")
    emit(ProgressEvent(stage="save", label=STAGE_LABEL["save"],
                       detail="JSON + TXT", sub_done=1, sub_total=2))

    srt_path: Optional[Path] = None
    if cfg.get("output.save_srt", True):
        srt_path = artefact_path(out_stem, ".srt")
        save_srt(results, srt_path)
    emit(ProgressEvent(stage="save", label=STAGE_LABEL["save"],
                       detail="SRT" if srt_path else "TXT/JSON",
                       sub_done=2, sub_total=2))

    if cfg.get("output.cleanup_segments_after_pipeline", False):
        files, size = cleanup_stem_segments(segments_dir)
        if files:
            log.info("Сегменты удалены: %d файлов (%.1f MB) → %s",
                     files, size / 1_048_576, segments_dir)

    elapsed = time.monotonic() - started
    emit(ProgressEvent(
        stage="done",
        label=STAGE_LABEL["done"],
        detail=f"{len(results)} сегмент(ов), {format_duration(duration)}, "
               f"за {format_duration(elapsed)}"
               + ("  ·  кэш" if all_cached else (f"  ·  {transcribed} ASR" if transcribed else "")),
        sub_done=1, sub_total=1,
        extra={"elapsed_seconds": elapsed, "transcribed": transcribed},
    ))

    return PipelineResult(
        txt_path=artefact_path(out_stem, ".txt"),
        json_path=artefact_path(out_stem, ".json"),
        srt_path=srt_path,
        payload=payload,
        cached_segments=seg_cached,
        cached_transcripts=all_cached,
        transcribed_count=transcribed,
        elapsed_seconds=elapsed,
    )


# ── Внутренние утилиты ──────────────────────────────────────────────────────


def _read_json_segments(out_stem: Path) -> Optional[List[Dict]]:
    """Достать `segments` из старого JSON, если он есть. Без проверок совместимости."""
    jp = transcript_json_path(out_stem)
    if not jp.exists():
        return None
    try:
        data = json.loads(jp.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    segs = data.get("segments")
    return segs if isinstance(segs, list) else None


def _fmt_time(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    ms = int((seconds % 1) * 1000)
    if h:
        return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"
    return f"{m:02d}:{s:02d}.{ms:03d}"


# ── Batch helper для папок ──────────────────────────────────────────────────


@dataclass
class BatchItemResult:
    file: Path
    ok: bool
    result: Optional[PipelineResult] = None
    error: Optional[str] = None


@dataclass
class BatchResult:
    items: List[BatchItemResult] = field(default_factory=list)

    @property
    def ok_count(self) -> int:
        return sum(1 for i in self.items if i.ok)

    @property
    def fail_count(self) -> int:
        return sum(1 for i in self.items if not i.ok)


BatchItemCb = Callable[[int, int, Path], None]   # (index_1based, total, file)


def run_pipeline_batch(
    files: List[Path],
    *,
    cfg: ConfigManager,
    model_version: Optional[str] = None,
    backend: Optional[str] = None,
    device: Optional[str] = None,
    out_dir: Optional[Path] = None,
    progress_cb: Optional[ProgressCb | LegacyCb] = None,
    item_cb: Optional[BatchItemCb] = None,
    force: bool = False,
    force_resegment: bool = False,
    force_retranscribe: bool = False,
) -> BatchResult:
    """Прогнать пайплайн по списку файлов.

    `item_cb` зовётся ПЕРЕД обработкой каждого файла — UI использует его,
    чтобы рисовать заголовок «N/M filename».
    Ошибка одного файла не валит остальные — собирается в BatchResult.
    """
    out = BatchResult()
    total = len(files)
    for i, fp in enumerate(files, 1):
        if item_cb:
            try:
                item_cb(i, total, fp)
            except Exception:
                pass
        try:
            res = run_pipeline_ex(
                fp,
                cfg=cfg,
                model_version=model_version,
                backend=backend,
                device=device,
                out_dir=out_dir,
                progress_cb=progress_cb,
                force=force,
                force_resegment=force_resegment,
                force_retranscribe=force_retranscribe,
            )
            out.items.append(BatchItemResult(file=fp, ok=True, result=res))
        except Exception as exc:
            log.exception("pipeline failed for %s", fp)
            out.items.append(BatchItemResult(file=fp, ok=False, error=str(exc)))
    return out
