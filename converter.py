"""Audio/video → WAV conversion + (optional) fixed-window segmentation via ffmpeg.

Smart pause-aware segmentation lives in `segmenter.py` (silero-vad). This
module deliberately keeps a *fallback* fixed-window splitter for cases where
silero-vad isn't available or the user explicitly opts in via
`segmenter.engine: fixed` in config.yaml.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import List, Optional, Tuple


SUPPORTED_EXTENSIONS: set[str] = {
    # video
    ".mp4", ".mkv", ".avi", ".mov", ".webm", ".flv",
    # audio
    ".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac", ".wma", ".opus",
}


def ffmpeg_available() -> bool:
    """Public so the CLI can pre-check before doing anything else."""
    return shutil.which("ffmpeg") is not None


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
        out_file = output_dir / f"{input_path.stem}.wav"
        if out_file.exists():
            return out_file

        cmd = [
            "ffmpeg", "-y",
            "-i", str(input_path),
            "-vn",                          # drop video stream
            "-acodec", "pcm_s16le",         # 16-bit PCM
            "-ar", str(self.sample_rate),   # target sample rate
            "-ac", str(self.channels),      # mono
            str(out_file),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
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
            "ffmpeg", "-y",
            "-i", str(wav_path),
            "-f", "segment",
            "-segment_time", str(seg_len),
            "-c", "copy",
            pattern,
        ]
        result = subprocess.run(cmd, capture_output=True, text=True)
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
