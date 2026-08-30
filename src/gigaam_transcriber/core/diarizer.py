"""Offline speaker diarization based on sherpa-onnx.

The two small ONNX models are downloaded on first use.  No Hugging Face
account or access token is required, which makes this suitable for a desktop
application distributed with PyInstaller.
"""

from __future__ import annotations

import os
import tarfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence

import numpy as np
import soundfile as sf


SEGMENTATION_ARCHIVE = "sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"
SEGMENTATION_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
    f"speaker-segmentation-models/{SEGMENTATION_ARCHIVE}"
)
EMBEDDING_NAME = "3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx"
EMBEDDING_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
    f"speaker-recongition-models/{EMBEDDING_NAME}"
)


@dataclass(frozen=True)
class SpeakerTurn:
    start: float
    end: float
    speaker: int


def default_model_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / "GigaAM Transcriber" / "models" / "diarization"
    return Path.home() / ".cache" / "gigaam-transcriber" / "diarization"


def _download(url: str, destination: Path, progress: Callable[[str], None]) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".part")
    progress(f"Скачивание {destination.name}…")
    try:
        urllib.request.urlretrieve(url, temporary)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def ensure_models(model_dir: Path, progress: Callable[[str], None] = lambda _s: None) -> tuple[Path, Path]:
    """Return segmentation and embedding model paths, downloading if needed."""
    model_dir.mkdir(parents=True, exist_ok=True)
    segmentation = model_dir / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx"
    embedding = model_dir / EMBEDDING_NAME

    if not segmentation.is_file():
        archive = model_dir / SEGMENTATION_ARCHIVE
        if not archive.is_file():
            _download(SEGMENTATION_URL, archive, progress)
        progress("Распаковка модели определения говорящих…")
        with tarfile.open(archive, "r:bz2") as bundle:
            root = model_dir.resolve()
            for member in bundle.getmembers():
                target = (model_dir / member.name).resolve()
                if root != target and root not in target.parents:
                    raise RuntimeError("Небезопасный путь в архиве модели")
            bundle.extractall(model_dir, filter="data")
        archive.unlink(missing_ok=True)
    if not embedding.is_file():
        _download(EMBEDDING_URL, embedding, progress)
    if not segmentation.is_file() or not embedding.is_file():
        raise RuntimeError("Не удалось подготовить ONNX-модели диаризации")
    return segmentation, embedding


def renumber_speakers(turns: Iterable[SpeakerTurn]) -> list[SpeakerTurn]:
    """Renumber clusters to a dense 0..N-1 range ordered by first appearance.

    sherpa-onnx returns raw cluster identifiers, which are neither dense nor
    ordered: three voices can come back as 3, 9 and 0.  Users then see
    "Говорящий 4" and "Говорящий 10" while the app reports three speakers.
    """
    ordered = sorted(turns, key=lambda turn: (turn.start, turn.end))
    mapping: dict[int, int] = {}
    for turn in ordered:
        if turn.speaker not in mapping:
            mapping[turn.speaker] = len(mapping)
    return [SpeakerTurn(t.start, t.end, mapping[t.speaker]) for t in ordered]


def assign_speakers(transcript_segments: Sequence[dict], turns: Iterable[SpeakerTurn]) -> list[dict]:
    """Attach the maximum-overlap speaker to every ASR segment.

    Numbering is derived from the transcript, not from the diarization: a voice
    that only speaks where the ASR found no words (intro music, a cough in a
    pause) must not consume «Говорящий 1» and shift everyone else up.
    """
    diarization = renumber_speakers(turns)
    raw: list[tuple[dict, int | None]] = []
    for original in transcript_segments:
        item = dict(original)
        start, end = float(item.get("start", 0)), float(item.get("end", 0))
        overlap: dict[int, float] = {}
        for turn in diarization:
            seconds = max(0.0, min(end, turn.end) - max(start, turn.start))
            if seconds:
                overlap[turn.speaker] = overlap.get(turn.speaker, 0.0) + seconds
        raw.append((item, max(overlap, key=overlap.get) if overlap else None))

    numbering: dict[int, int] = {}
    for _item, speaker in raw:
        if speaker is not None and speaker not in numbering:
            numbering[speaker] = len(numbering)

    output: list[dict] = []
    for item, speaker in raw:
        if speaker is None:
            item["speaker_id"] = None
            item["speaker"] = "Говорящий не определён"
        else:
            item["speaker_id"] = numbering[speaker]
            item["speaker"] = f"Говорящий {numbering[speaker] + 1}"
        output.append(item)
    return output


class SpeakerDiarizer:
    def __init__(self, config: dict) -> None:
        cfg = config.get("diarization", {})
        configured = str(cfg.get("model_dir", "")).strip()
        self.model_dir = Path(configured).expanduser() if configured else default_model_dir()
        self.num_speakers = int(cfg.get("num_speakers", 0) or 0)
        self.threshold = float(cfg.get("threshold", 0.5))
        self.num_threads = int(cfg.get("num_threads", 4))

    def process(self, wav_path: Path, progress: Callable[[str], None] = lambda _s: None) -> list[SpeakerTurn]:
        try:
            import sherpa_onnx
        except ImportError as exc:
            raise RuntimeError(
                "Для определения говорящих не установлен sherpa-onnx. "
                "Установите зависимости приложения заново."
            ) from exc

        segmentation, embedding = ensure_models(self.model_dir, progress)
        config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
            segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
                pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                    model=str(segmentation)
                ),
                num_threads=self.num_threads,
            ),
            embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=str(embedding), num_threads=self.num_threads
            ),
            clustering=sherpa_onnx.FastClusteringConfig(
                num_clusters=self.num_speakers if self.num_speakers > 0 else -1,
                threshold=self.threshold,
            ),
            min_duration_on=0.3,
            min_duration_off=0.5,
        )
        if not config.validate():
            raise RuntimeError("Некорректная конфигурация моделей диаризации")
        diarizer = sherpa_onnx.OfflineSpeakerDiarization(config)
        audio, sample_rate = sf.read(wav_path, dtype="float32", always_2d=True)
        samples = np.asarray(audio[:, 0], dtype=np.float32)
        if sample_rate != diarizer.sample_rate:
            raise RuntimeError(
                f"Диаризации нужен WAV {diarizer.sample_rate} Гц, получен {sample_rate} Гц"
            )
        progress("Анализ голосов…")
        result = diarizer.process(samples).sort_by_start_time()
        return [SpeakerTurn(float(x.start), float(x.end), int(x.speaker)) for x in result]
