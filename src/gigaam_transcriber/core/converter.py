"""Audio/video → WAV conversion + (optional) fixed-window segmentation via ffmpeg.

Smart pause-aware segmentation lives in `segmenter.py` (silero-vad). This
module deliberately keeps a *fallback* fixed-window splitter for cases where
silero-vad isn't available or the user explicitly opts in via
`segmenter.engine: fixed` in config.yaml.
"""

from __future__ import annotations

import shutil
import subprocess
import os
import hashlib
from pathlib import Path
from typing import List, Optional, Tuple

from gigaam_transcriber.core.proc import no_window_kwargs


SUPPORTED_EXTENSIONS: set[str] = {
    # video
    ".mp4", ".mkv", ".avi", ".mov", ".webm", ".flv",
    # audio
    ".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac", ".wma", ".opus",
}


def converted_wav_name(input_path: Path) -> str:
    """Stable ASCII-only intermediate name (ffmpeg Windows-safe)."""
    identity = str(input_path.expanduser().resolve()).encode("utf-8")
    return f"audio_{hashlib.sha1(identity).hexdigest()[:12]}.wav"


def ffmpeg_available() -> bool:
    """Public so the CLI can pre-check before doing anything else."""
    return _ffmpeg_executable() is not None


def _ffmpeg_executable() -> Optional[str]:
    packaged = os.environ.get("GIGAAM_FFMPEG", "")
    if packaged and Path(packaged).is_file():
        return packaged
    return shutil.which("ffmpeg")


def require_ffmpeg() -> None:
    if not ffmpeg_available():
        raise RuntimeError(
            "ffmpeg not found on PATH. Install it first:\n"
            "  Ubuntu/Debian: sudo apt install ffmpeg\n"
            "  Windows:       winget install ffmpeg / choco install ffmpeg"
        )


class AudioConverter:
    """Convert any media file to mono 16 kHz WAV. Optional fixed-window split."""

    def __init__(self, config: dict) -> None:
        self.sample_rate: int = int(config.get("sample_rate", 16000))
        self.channels: int = int(config.get("channels", 1))
        # Legacy key for fixed-window fallback only:
        self.segment_length: int = int(config.get("segment_length", 25))
        require_ffmpeg()

    # ── Convert to WAV ──────────────────────────────────────────────────────

    def convert_to_wav(self, input_path: Path, output_dir: Path) -> Path:
        """Convert *input_path* to a mono 16 kHz PCM WAV inside *output_dir*.

        Skips conversion if the output file already exists.
        """
        output_dir.mkdir(parents=True, exist_ok=True)
        out_file = output_dir / converted_wav_name(input_path)
        if out_file.exists():
            return out_file

        cmd = [
            _ffmpeg_executable() or "ffmpeg", "-y",
            "-i", str(input_path),
            "-vn",                          # drop video stream
            "-acodec", "pcm_s16le",         # 16-bit PCM
            "-ar", str(self.sample_rate),   # target sample rate
            "-ac", str(self.channels),      # mono
            out_file.name,
        ]
        result = subprocess.run(
            cmd, capture_output=True, text=True, cwd=output_dir, **no_window_kwargs()
        )
        if result.returncode != 0:
            if (
                "does not contain any stream" in result.stderr
                or "matches no streams" in result.stderr
            ):
                raise RuntimeError(
                    f"В файле {input_path.name} нет звуковой дорожки. "
                    "Выберите видео со звуком или отдельный аудиофайл."
                )
            raise RuntimeError(
                f"ffmpeg conversion failed for {input_path.name}:\n{result.stderr}"
            )
        return out_file

    # ── Fallback: fixed-window segmentation ─────────────────────────────────

    def segment_fixed(
        self, wav_path: Path, segments_dir: Path, segment_length: Optional[int] = None
    ) -> List[Tuple[Path, float, float]]:
        """Split *wav_path* into fixed *segment_length*-second chunks.

        Used only when silero-vad is unavailable or `segmenter.engine: fixed`.
        """
        seg_len = int(segment_length or self.segment_length)
        segments_dir.mkdir(parents=True, exist_ok=True)

        pattern = str(segments_dir / f"{wav_path.stem}_%04d.wav")
        cmd = [
            _ffmpeg_executable() or "ffmpeg", "-y",
            "-i", str(wav_path),
            "-f", "segment",
            "-segment_time", str(seg_len),
            "-c", "copy",
            pattern,
        ]
        # The output pattern is ASCII because converted WAV names are ASCII.
        # Running from the destination also avoids passing a Unicode output
        # directory to Windows ffmpeg builds with incomplete wide-path support.
        cmd[-1] = Path(pattern).name
        result = subprocess.run(
            cmd, capture_output=True, text=True, cwd=segments_dir, **no_window_kwargs()
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"ffmpeg segmentation failed for {wav_path.name}:\n{result.stderr}"
            )

        files = sorted(segments_dir.glob(f"{wav_path.stem}_*.wav"))
        segments: List[Tuple[Path, float, float]] = []
        for idx, seg_file in enumerate(files):
            start = idx * seg_len
            end = start + seg_len  # approximate; last may be shorter
            segments.append((seg_file, float(start), float(end)))
        return segments


# ── File collector ──────────────────────────────────────────────────────────


def collect_files(root: Path, recursive: bool = False) -> List[Path]:
    """Collect supported audio/video files from *root*.

    If *root* is a single file with a supported extension it is returned
    in a one-element list.
    """
    if root.is_file():
        if root.suffix.lower() in SUPPORTED_EXTENSIONS:
            return [root]
        return []

    glob_fn = root.rglob if recursive else root.glob
    files: List[Path] = []
    for ext in SUPPORTED_EXTENSIONS:
        files.extend(glob_fn(f"*{ext}"))
    return sorted(set(files))
