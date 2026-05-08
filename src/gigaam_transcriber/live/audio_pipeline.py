"""Поток-потребитель аудио из ProcessAudioCapture / LoopbackAudioCapture.

Берёт сырые `bytes` из Queue, декодирует в float32 numpy, downmix-ит
до моно, ресемплит до 16 kHz и tee-ит:
  1) в IncrementalWavWriter (полная сессионная WAV).
  2) в StreamSegmenter (потоковая VAD-сегментация).

Resample делаем через `torchaudio.functional.resample` — torch уже
есть в зависимостях проекта.
"""

from __future__ import annotations

import logging
import threading
from queue import Queue, Empty
from typing import Optional

import numpy as np


log = logging.getLogger(__name__)


TARGET_SAMPLE_RATE = 16_000


class AudioConsumerChain:
    """Потребитель сырого PCM из capture-очереди.

    Запускает свой поток, который крутится на `queue.get()` пока не
    получит None (sentinel) или не позовут stop().
    """

    def __init__(
        self,
        *,
        in_queue: "Queue[Optional[bytes]]",
        native_rate: int,
        native_channels: int,
        wav_writer,                    # IncrementalWavWriter or None
        segmenter,                     # StreamSegmenter or None
        on_first_chunk=None,           # callable() — момент первого реального audio
    ) -> None:
        self.in_queue = in_queue
        self.native_rate = int(native_rate)
        self.native_channels = int(native_channels)
        self.wav_writer = wav_writer
        self.segmenter = segmenter
        self.on_first_chunk = on_first_chunk
        self._first_seen = False

        self._thread: Optional[threading.Thread] = None
        self._stop_evt = threading.Event()

        # ленивые
        self._torch = None
        self._resample_kernel = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop_evt.clear()
        self._thread = threading.Thread(
            target=self._run, name="audio-consumer", daemon=True
        )
        self._thread.start()

    def stop(self, *, join: bool = True, timeout: float = 5.0) -> None:
        self._stop_evt.set()
        # разбудить get() — кладём sentinel
        try:
            self.in_queue.put_nowait(None)
        except Exception:
            pass
        if join and self._thread is not None:
            self._thread.join(timeout=timeout)
        self._thread = None

    # ── Внутренности ─────────────────────────────────────────────────────

    def _run(self) -> None:
        log.info(
            "AudioConsumerChain старт: native=%d Hz x %d ch → %d Hz mono",
            self.native_rate, self.native_channels, TARGET_SAMPLE_RATE,
        )
        # запись аудио — приоритет выше нормального
        try:
            from .thread_priority import set_realtime_capture
            set_realtime_capture()
        except Exception:
            pass
        try:
            while not self._stop_evt.is_set():
                try:
                    chunk = self.in_queue.get(timeout=0.5)
                except Empty:
                    continue
                if chunk is None:
                    break
                self._process(chunk)
        except Exception:
            log.exception("AudioConsumerChain crashed")
        finally:
            # finalize segmenter (он закроет открытый сегмент)
            try:
                if self.segmenter is not None:
                    self.segmenter.flush()
            except Exception:
                log.exception("segmenter.flush failed")
            log.info("AudioConsumerChain остановлен.")

    def _process(self, raw: bytes) -> None:
        # bytes → float32 → (frames, channels)
        arr = np.frombuffer(raw, dtype=np.float32)
        if arr.size == 0:
            return
        # уведомляем сессию о моменте первого ненулевого чанка — это и есть
        # точный t_audio_start (а не момент возврата capture.start()).
        if not self._first_seen:
            self._first_seen = True
            if self.on_first_chunk is not None:
                try:
                    self.on_first_chunk()
                except Exception:
                    log.exception("on_first_chunk failed")
        if self.native_channels > 1:
            try:
                native = arr.reshape(-1, self.native_channels)
            except ValueError:
                trim = (arr.size // self.native_channels) * self.native_channels
                native = arr[:trim].reshape(-1, self.native_channels)
            mono = native.mean(axis=1).astype(np.float32, copy=False)
        else:
            native = arr
            mono = arr

        # 1) HQ-tee: пишем ОРИГИНАЛЬНЫЙ поток (до downmix/resample) в session.wav.
        #    Это даёт качественное аудио для финального mux в mp4.
        if self.wav_writer is not None:
            try:
                self.wav_writer.append(native)
            except Exception:
                log.exception("wav_writer.append failed")

        # 2) ASR-цепочка: downmix к моно + resample к 16k → segmenter.
        if self.native_rate != TARGET_SAMPLE_RATE:
            mono = self._resample(mono)

        if self.segmenter is not None:
            try:
                self.segmenter.feed(mono)
            except Exception:
                log.exception("segmenter.feed failed")

    def _resample(self, mono: np.ndarray) -> np.ndarray:
        if self._torch is None:
            import torch
            import torchaudio.functional as F
            self._torch = torch
            self._resample_fn = F.resample

        t = self._torch.from_numpy(mono).unsqueeze(0)   # (1, N)
        with self._torch.no_grad():
            out = self._resample_fn(t, self.native_rate, TARGET_SAMPLE_RATE)
        return out.squeeze(0).cpu().numpy().astype(np.float32, copy=False)
