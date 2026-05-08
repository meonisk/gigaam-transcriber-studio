"""Потоковая запись PCM в WAV-файл (mono/stereo, любой sample_rate).

Используем `soundfile.SoundFile` в режиме записи — он держит дескриптор
открытым и финализирует RIFF-заголовок при `close()`. Это позволяет писать
PCM пофреймно без удержания всей дорожки в памяти.

В live-режиме мы пишем session.wav в оригинальном качестве источника
(обычно 48 kHz stereo от proc-tap), чтобы на финальном mux-е mp4 был
качественный звук. Сегменты для ASR — 16 kHz mono — формируются отдельно.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Optional

import numpy as np
import soundfile as sf


class IncrementalWavWriter:
    """Потоковый writer (mono/stereo, любой sample_rate).

    Использование:
        # HQ-оригинал
        w = IncrementalWavWriter(path, sample_rate=48000, channels=2,
                                 subtype="PCM_16")
        w.append(pcm_float32_interleaved)   # (frames*channels,) или (frames, channels)
        ...
        w.close()
    """

    def __init__(
        self,
        path: Path,
        *,
        sample_rate: int = 16_000,
        channels: int = 1,
        subtype: str = "PCM_16",
    ) -> None:
        self.path = Path(path)
        self.sample_rate = int(sample_rate)
        self.channels = int(channels)
        self.subtype = subtype
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh: Optional[sf.SoundFile] = sf.SoundFile(
            str(self.path),
            mode="w",
            samplerate=self.sample_rate,
            channels=self.channels,
            subtype=self.subtype,
        )
        self._frames: int = 0
        self._lock = threading.Lock()

    def append(self, pcm: np.ndarray) -> None:
        if pcm.size == 0:
            return
        if pcm.dtype != np.float32:
            pcm = pcm.astype(np.float32, copy=False)
        # Принимаем три формы:
        #   1D mono (channels=1): (N,)
        #   1D interleaved (channels>1): (N*ch,) → reshape (N, ch)
        #   2D (N, ch): уже как надо
        if pcm.ndim == 1:
            if self.channels > 1:
                trim = (pcm.size // self.channels) * self.channels
                pcm = pcm[:trim].reshape(-1, self.channels)
        elif pcm.ndim == 2 and pcm.shape[1] != self.channels:
            raise ValueError(
                f"Ожидался {self.channels}ch, получил {pcm.shape[1]}ch"
            )
        with self._lock:
            if self._fh is None:
                raise RuntimeError("WAV-writer уже закрыт.")
            self._fh.write(pcm)
            self._frames += int(pcm.shape[0])

    @property
    def frames_written(self) -> int:
        return self._frames

    @property
    def duration_sec(self) -> float:
        return self._frames / float(self.sample_rate) if self.sample_rate else 0.0

    def close(self) -> None:
        with self._lock:
            if self._fh is not None:
                self._fh.flush()
                self._fh.close()
                self._fh = None

    def __enter__(self) -> "IncrementalWavWriter":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()
