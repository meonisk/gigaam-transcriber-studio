"""Smart audio segmentation using silero-vad.

GigaAM short-form is limited to ~25 seconds per chunk. Splitting on a fixed
window (the original behaviour) frequently cuts mid-word. This module finds
real pauses with silero-vad and packs speech regions greedily so that each
chunk is close to *target_seconds* but always ends in silence.

Public API:
    smart_segments(wav_path, segments_dir, target_seconds=25.0, ...)
        → List[(segment_path, start_sec, end_sec)]

Returned tuples are compatible with `Transcriber.transcribe_segments`.

Fallback:
    If silero-vad fails to load (no torch hub access, etc.), callers can
    switch to fixed-window segmentation in converter.py — but typically
    silero-vad ships fully via pip and works offline after first download.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

import numpy as np
import soundfile as sf

logger = logging.getLogger(__name__)


SAMPLE_RATE = 16_000  # silero-vad expects 8k or 16k; we match GigaAM input


# ── Silero loader (cached) ──────────────────────────────────────────────────


_SILERO_MODEL = None


def _load_silero():
    """Lazy-load silero-vad. Cached for the process lifetime."""
    global _SILERO_MODEL
    if _SILERO_MODEL is None:
        try:
            from silero_vad import load_silero_vad
        except ImportError as exc:
            raise RuntimeError(
                "silero-vad is not installed. Run: pip install silero-vad"
            ) from exc
        _SILERO_MODEL = load_silero_vad()
    return _SILERO_MODEL


# ── Segmentation ────────────────────────────────────────────────────────────


@dataclass
class Chunk:
    start: float        # seconds
    end: float          # seconds
    path: Path

    def as_tuple(self) -> Tuple[Path, float, float]:
        return (self.path, self.start, self.end)


def smart_segments(
    wav_path: Path,
    segments_dir: Path,
    *,
    target_seconds: float = 25.0,
    min_seconds: float = 5.0,
    max_seconds: float = 30.0,
    min_silence_ms: int = 300,
    pad_ms: int = 200,
) -> List[Tuple[Path, float, float]]:
    """Split *wav_path* into chunks aligned with speech pauses.

    Algorithm:
      1. Read mono 16 kHz WAV.
      2. Run silero-vad → list of (speech_start, speech_end) timestamps.
      3. Greedy-pack speech regions:
           accumulate until total duration ≥ target_seconds, then close
           the chunk at the *last* end-of-speech we saw. If a single speech
           region exceeds max_seconds, force-cut it at max_seconds.
      4. Apply ±pad_ms padding to each chunk (clamped to file bounds).
      5. Write each chunk as a separate WAV in *segments_dir*.

    Returns a list of (segment_path, start_sec, end_sec). Empty list means
    silero-vad found no speech — caller should treat the whole file as one
    chunk via the fixed-window fallback.
    """
    audio, sr = sf.read(str(wav_path), dtype="float32", always_2d=False)
    if audio.ndim > 1:
        audio = np.mean(audio, axis=1)
    if sr != SAMPLE_RATE:
        raise ValueError(
            f"Expected {SAMPLE_RATE} Hz WAV, got {sr} Hz. Run convert first."
        )
    total_dur = len(audio) / SAMPLE_RATE

    speech = _vad_timestamps(audio, min_silence_ms=min_silence_ms)
    if not speech:
        logger.warning("silero-vad found no speech in %s", wav_path.name)
        return []

    chunks_t: List[Tuple[float, float]] = _greedy_pack(
        speech,
        target=target_seconds,
        max_dur=max_seconds,
        min_dur=min_seconds,
    )

    pad = pad_ms / 1000.0
    segments_dir.mkdir(parents=True, exist_ok=True)
    out: List[Chunk] = []
    for idx, (start, end) in enumerate(chunks_t):
        s_pad = max(0.0, start - pad)
        e_pad = min(total_dur, end + pad)
        # жёсткий потолок: padded-длина не должна превышать max_seconds
        # (GigaAM v3 не принимает > 25 sec)
        if (e_pad - s_pad) > max_seconds:
            e_pad = s_pad + max_seconds
        s_idx = int(s_pad * SAMPLE_RATE)
        e_idx = int(e_pad * SAMPLE_RATE)
        if e_idx - s_idx < int(0.1 * SAMPLE_RATE):  # < 0.1s — skip noise
            continue
        seg_path = segments_dir / f"{wav_path.stem}_{idx:04d}.wav"
        sf.write(str(seg_path), audio[s_idx:e_idx], SAMPLE_RATE, subtype="PCM_16")
        out.append(Chunk(start=s_pad, end=e_pad, path=seg_path))

    logger.info(
        "Smart-segmented %s: %d chunk(s), avg %.1fs",
        wav_path.name,
        len(out),
        sum(c.end - c.start for c in out) / max(len(out), 1),
    )
    return [c.as_tuple() for c in out]


# ── Internals ───────────────────────────────────────────────────────────────


def _vad_timestamps(audio: np.ndarray, min_silence_ms: int) -> List[Tuple[float, float]]:
    """Run silero-vad on raw float32 audio, return (start_sec, end_sec) pairs."""
    import torch
    from silero_vad import get_speech_timestamps

    model = _load_silero()
    tensor = torch.from_numpy(audio)
    raw = get_speech_timestamps(
        tensor,
        model,
        sampling_rate=SAMPLE_RATE,
        min_silence_duration_ms=min_silence_ms,
        min_speech_duration_ms=250,
        return_seconds=True,
    )
    return [(float(s["start"]), float(s["end"])) for s in raw]


def _greedy_pack(
    speech: List[Tuple[float, float]],
    *,
    target: float,
    max_dur: float,
    min_dur: float,
) -> List[Tuple[float, float]]:
    """Greedy-pack speech regions into chunks ≈ *target* seconds long.

    Strategy: walk regions left-to-right; open a chunk at the first speech
    start; close it on the next speech-end whose total duration ≥ target.
    If a single region exceeds *max_dur* without internal pauses, split it
    at *max_dur* boundaries (rare, but bounded).
    """
    chunks: List[Tuple[float, float]] = []
    if not speech:
        return chunks

    chunk_start: Optional[float] = None
    last_end: Optional[float] = None

    for region_start, region_end in speech:
        # 1. Long region with no internal pauses: hard-split it.
        if (region_end - region_start) > max_dur:
            cur = region_start
            # If a chunk is already open, close it at last_end (or at cur).
            if chunk_start is not None:
                chunks.append((chunk_start, last_end if last_end else cur))
                chunk_start = None
                last_end = None
            while cur < region_end:
                slice_end = min(cur + max_dur, region_end)
                chunks.append((cur, slice_end))
                cur = slice_end
            continue

        # 2. Adding this region would push current chunk past *max_dur* —
        #    close the current chunk first, then start a new one with this region.
        if chunk_start is not None and (region_end - chunk_start) > max_dur:
            chunks.append((chunk_start, last_end))
            chunk_start = None
            last_end = None

        if chunk_start is None:
            chunk_start = region_start
        last_end = region_end

        # 3. Close chunk if accumulated speech reached target.
        if (region_end - chunk_start) >= target:
            chunks.append((chunk_start, region_end))
            chunk_start = None
            last_end = None

    # Flush trailing region.
    if chunk_start is not None and last_end is not None:
        # If the trailing chunk is too short, merge with previous.
        dur = last_end - chunk_start
        if dur < min_dur and chunks:
            prev_s, _ = chunks[-1]
            if (last_end - prev_s) <= max_dur:
                chunks[-1] = (prev_s, last_end)
            else:
                chunks.append((chunk_start, last_end))
        else:
            chunks.append((chunk_start, last_end))

    return chunks
