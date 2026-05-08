"""Потоковая VAD-сегментация на silero-vad v5.

Принимает на вход float32 PCM 16 kHz mono кусками произвольного размера,
прогоняет фреймами по 512 семплов через silero, ведёт конечный автомат
IDLE / SPEECH / TRAILING_SILENCE и вызывает `on_segment(path, start, end)`
для каждого закрытого сегмента (WAV пишется на диск синхронно внутри `feed`).

silero v5 требует ровно 512 семплов на 16k → 32 ms на фрейм. Это требование
библиотеки, не наше — менять нельзя.

Загрузчик модели переиспользует существующий `_load_silero` из
`core/segmenter.py`, чтобы silero не грузилась дважды на процесс.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Callable, Deque, Optional

import numpy as np
import soundfile as sf


log = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
FRAME_SAMPLES = 512                  # silero v5 fixed for 16k
FRAME_SEC = FRAME_SAMPLES / SAMPLE_RATE     # ~32 ms


class _State(Enum):
    IDLE = "idle"
    SPEECH = "speech"
    TRAILING_SILENCE = "trailing_silence"


@dataclass
class _ActiveSegment:
    start_sec: float                 # глобальный таймстемп начала сегмента
    samples: list                    # list of np.ndarray (будет concat при закрытии)
    samples_count: int = 0           # суммарное число сэмплов в samples (running)
    trailing_silence_samples: int = 0
    # Точка для «мягкого» закрытия: позиция в samples и глобальное время
    # последнего перехода TRAILING_SILENCE → SPEECH (т.е. конец внутренней паузы).
    # Если задана — при подходе к max режем здесь, а не посередине фразы.
    pause_split_idx: Optional[int] = None
    pause_split_sec: Optional[float] = None


SegmentCallback = Callable[[Path, float, float], None]
VadStateCallback = Callable[[bool, float], None]   # (is_speech, rms_level_0_1)


class StreamSegmenter:
    """Потоковый сегментер на silero-vad. Не thread-safe — feed() ожидается
    с одного потока (потребителя аудио)."""

    def __init__(
        self,
        out_dir: Path,
        *,
        speech_threshold: float = 0.5,
        min_silence_ms: int = 400,
        min_segment_sec: float = 3.0,
        target_segment_sec: float = 20.0,    # «целевая» длина — копим до неё, как offline greedy_pack
        long_silence_ms: int = 1500,         # если тишина длиннее — закрываем даже если меньше target
        max_segment_sec: float = 25.0,
        pad_ms: int = 200,
        soft_max_ratio: float = 0.85,    # доля от max, после которой ищем паузу для «мягкого» среза
        on_segment: Optional[SegmentCallback] = None,
        on_vad_state: Optional[VadStateCallback] = None,
        wav_subtype: str = "FLOAT",      # PCM_16 / PCM_24 / FLOAT — качество ASR-сегментов
    ) -> None:
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)

        self.speech_threshold = float(speech_threshold)
        self.min_silence_samples = int(min_silence_ms / 1000 * SAMPLE_RATE)
        self.min_segment_samples = int(min_segment_sec * SAMPLE_RATE)
        self.target_segment_samples = max(
            self.min_segment_samples,
            int(target_segment_sec * SAMPLE_RATE),
        )
        self.long_silence_samples = int(long_silence_ms / 1000 * SAMPLE_RATE)
        self.max_segment_samples = int(max_segment_sec * SAMPLE_RATE)
        self.pad_samples = int(pad_ms / 1000 * SAMPLE_RATE)
        self.soft_max_samples = max(
            self.min_segment_samples,
            int(self.max_segment_samples * float(soft_max_ratio)),
        )

        self.on_segment = on_segment
        self.on_vad_state = on_vad_state
        self.wav_subtype = str(wav_subtype)

        # silero модель + torch — лениво
        self._model = None
        self._torch = None

        # буфер «недоел до фрейма»
        self._tail = np.zeros(0, dtype=np.float32)

        # глобальный счётчик семплов (для абсолютных таймкодов)
        self._global_samples = 0

        # pre-roll кольцевой буфер на pad_samples (хранит хвост последних
        # IDLE-семплов чтобы вкладывать в начало сегмента)
        self._preroll: Deque[np.ndarray] = deque()
        self._preroll_total = 0

        self._state = _State.IDLE
        self._active: Optional[_ActiveSegment] = None
        self._seg_idx = 0

        # для on_vad_state — простой EMA RMS
        self._rms_ema = 0.0

        # сериализуем feed() и flush()
        self._lock = threading.Lock()

    # ── Публичный API ────────────────────────────────────────────────────

    def feed(self, pcm: np.ndarray) -> None:
        """Скормить произвольный кусок 16k mono float32. Может выдать 0..N
        событий on_segment / on_vad_state."""
        if pcm.size == 0:
            return
        if pcm.dtype != np.float32:
            pcm = pcm.astype(np.float32, copy=False)
        if pcm.ndim != 1:
            pcm = pcm.reshape(-1)

        with self._lock:
            self._ensure_model()
            buf = np.concatenate([self._tail, pcm]) if self._tail.size else pcm
            n_full = (buf.size // FRAME_SAMPLES) * FRAME_SAMPLES
            for i in range(0, n_full, FRAME_SAMPLES):
                frame = buf[i : i + FRAME_SAMPLES]
                self._process_frame(frame)
            self._tail = buf[n_full:].copy() if n_full < buf.size else np.zeros(0, dtype=np.float32)

    def flush(self) -> None:
        """Закрыть открытый сегмент (на остановке записи). Хвостовые семплы
        короче 512 теряются — это допустимая для VAD потеря (~32 ms)."""
        with self._lock:
            if self._active is not None:
                self._close_segment(forced=True)
            self._state = _State.IDLE

    def close(self) -> None:
        self.flush()

    @property
    def segments_emitted(self) -> int:
        return self._seg_idx

    # ── Внутреннее ────────────────────────────────────────────────────────

    def _ensure_model(self) -> None:
        if self._model is not None:
            return
        # переиспользуем загрузчик из core/segmenter.py — silero грузится
        # один раз на процесс, делится с батч-пайплайном.
        from gigaam_transcriber.core.segmenter import _load_silero
        import torch

        self._model = _load_silero()
        self._torch = torch

    def _process_frame(self, frame: np.ndarray) -> None:
        # silero хочет 1-D float32 tensor + sampling_rate
        tensor = self._torch.from_numpy(frame)
        with self._torch.no_grad():
            prob = float(self._model(tensor, SAMPLE_RATE).item())
        is_speech = prob >= self.speech_threshold

        # RMS для UI-индикатора
        rms = float(np.sqrt(np.mean(frame * frame))) if frame.size else 0.0
        self._rms_ema = 0.7 * self._rms_ema + 0.3 * rms
        if self.on_vad_state:
            try:
                self.on_vad_state(is_speech, min(1.0, self._rms_ema * 5.0))
            except Exception:
                log.exception("on_vad_state callback failed")

        # глобальные таймстемпы — отметим время *начала* фрейма
        frame_start_sec = self._global_samples / SAMPLE_RATE
        self._global_samples += FRAME_SAMPLES

        if self._state is _State.IDLE:
            self._tick_idle(frame, frame_start_sec, is_speech)
        elif self._state is _State.SPEECH:
            self._tick_speech(frame, is_speech)
        else:  # TRAILING_SILENCE
            self._tick_trailing(frame, is_speech)

        if self._active is None:
            return

        cur_len = self._active.samples_count

        # 1. «Мягкий» срез: если приближаемся к max И есть запомненная пауза —
        #    закрываемся ровно там, чтобы не рвать фразу.
        if (
            cur_len >= self.soft_max_samples
            and self._active.pause_split_idx is not None
        ):
            self._soft_close_at_pause()
            return

        # 2. Жёсткий форс-кат — только если за весь сегмент паузы не нашлось
        #    (непрерывная речь длиннее max). Иначе сюда не дойдём из-за п.1.
        if cur_len >= self.max_segment_samples:
            self._close_segment(forced=True)
            if is_speech:
                self._open_segment(frame_start_sec + FRAME_SEC, frame, include_preroll=False)
                self._state = _State.SPEECH

    def _tick_idle(self, frame: np.ndarray, frame_start_sec: float, is_speech: bool) -> None:
        if is_speech:
            self._open_segment(frame_start_sec, frame, include_preroll=True)
            self._state = _State.SPEECH
        else:
            # копим pre-roll
            self._preroll.append(frame)
            self._preroll_total += frame.size
            while self._preroll_total > self.pad_samples and self._preroll:
                drop = self._preroll.popleft()
                self._preroll_total -= drop.size

    def _tick_speech(self, frame: np.ndarray, is_speech: bool) -> None:
        assert self._active is not None
        self._active.samples.append(frame)
        self._active.samples_count += frame.size
        if not is_speech:
            self._state = _State.TRAILING_SILENCE
            self._active.trailing_silence_samples = frame.size

    def _tick_trailing(self, frame: np.ndarray, is_speech: bool) -> None:
        assert self._active is not None
        self._active.samples.append(frame)
        self._active.samples_count += frame.size
        if is_speech:
            # Возврат к речи — внутренняя пауза закончилась. Запомним точку:
            # это идеальное место для «мягкого» среза если потом упрёмся в max.
            self._active.pause_split_idx = len(self._active.samples)
            self._active.pause_split_sec = self._global_samples / SAMPLE_RATE
            self._active.trailing_silence_samples = 0
            self._state = _State.SPEECH
            return

        self._active.trailing_silence_samples += frame.size
        if self._active.samples_count < self.min_segment_samples:
            return
        if self._active.trailing_silence_samples < self.min_silence_samples:
            return
        # Greedy pack как в core/segmenter.smart_segments: копим до target,
        # закрываемся в первой же паузе ПОСЛЕ target. Если пауза очень длинная
        # (long_silence) — закрываем раньше, чтобы транскрипт не отставал.
        reached_target = (
            self._active.samples_count >= self.target_segment_samples
        )
        long_silence = (
            self._active.trailing_silence_samples >= self.long_silence_samples
        )
        if reached_target or long_silence:
            self._close_segment(forced=False)

    def _open_segment(
        self,
        start_sec: float,
        first_frame: np.ndarray,
        *,
        include_preroll: bool,
    ) -> None:
        samples: list = []
        if include_preroll and self._preroll:
            samples.extend(self._preroll)
            preroll_sec = self._preroll_total / SAMPLE_RATE
            seg_start = max(0.0, start_sec - preroll_sec)
        else:
            seg_start = start_sec
        samples.append(first_frame)
        self._preroll.clear()
        self._preroll_total = 0
        self._active = _ActiveSegment(
            start_sec=seg_start,
            samples=samples,
            samples_count=sum(s.size for s in samples),
        )

    def _soft_close_at_pause(self) -> None:
        """Закрыть сегмент в точке последней внутренней паузы и продолжить
        текущий поток в новый сегмент (без потерь)."""
        if self._active is None or self._active.pause_split_idx is None:
            return
        seg = self._active
        split_idx = int(seg.pause_split_idx)
        split_sec = float(seg.pause_split_sec or seg.start_sec)

        head = seg.samples[:split_idx]
        tail = seg.samples[split_idx:]

        # 1. Записать закрытую часть на диск
        if head:
            head_pcm = np.concatenate(head)
            if head_pcm.size > self.max_segment_samples:
                head_pcm = head_pcm[: self.max_segment_samples]
            if head_pcm.size >= int(0.5 * SAMPLE_RATE):
                seg_path = self.out_dir / f"seg_{self._seg_idx:04d}.wav"
                sf.write(str(seg_path), head_pcm, SAMPLE_RATE, subtype=self.wav_subtype)
                end_sec = seg.start_sec + (head_pcm.size / SAMPLE_RATE)
                self._seg_idx += 1
                if self.on_segment:
                    try:
                        self.on_segment(seg_path, seg.start_sec, end_sec)
                    except Exception:
                        log.exception("on_segment callback failed")
            else:
                log.debug("soft-close: head < 0.5s — пропущен")

        # 2. Создать новый активный сегмент с продолжением
        tail_count = sum(s.size for s in tail)
        self._active = _ActiveSegment(
            start_sec=split_sec,
            samples=list(tail),
            samples_count=tail_count,
        )
        self._state = _State.SPEECH

    def _close_segment(self, *, forced: bool) -> None:
        if self._active is None:
            return
        seg = self._active
        # Хвост в TRAILING_SILENCE: оставляем только pad_samples из тишины
        pcm = np.concatenate(seg.samples) if seg.samples else np.zeros(0, dtype=np.float32)
        if not forced and seg.trailing_silence_samples > self.pad_samples:
            trim = seg.trailing_silence_samples - self.pad_samples
            if trim > 0 and trim < pcm.size:
                pcm = pcm[: -trim]

        # Жёсткий потолок: длина WAV ≤ max_segment_samples
        if pcm.size > self.max_segment_samples:
            pcm = pcm[: self.max_segment_samples]

        end_sec = seg.start_sec + (pcm.size / SAMPLE_RATE)

        # отбрасываем слишком короткий мусор (< 0.5s)
        if pcm.size >= int(0.5 * SAMPLE_RATE):
            seg_path = self.out_dir / f"seg_{self._seg_idx:04d}.wav"
            sf.write(str(seg_path), pcm, SAMPLE_RATE, subtype=self.wav_subtype)
            self._seg_idx += 1
            if self.on_segment:
                try:
                    self.on_segment(seg_path, seg.start_sec, end_sec)
                except Exception:
                    log.exception("on_segment callback failed")
        else:
            log.debug("Сегмент короче 0.5s — пропущен (%.2fs)", pcm.size / SAMPLE_RATE)

        self._active = None
        self._state = _State.IDLE
