"""Захват аудио конкретного процесса Windows через proc-tap.

proc-tap — нативная обёртка над `ActivateAudioInterfaceAsync` с
`AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS`. Отдаёт 48 kHz stereo float32
в виде `bytes` через колбэк `on_data(pcm, frames)`.

Для системного fallback (если proc-tap недоступен) используем
PyAudioWPatch — но это отдельная зависимость и в плане она опциональная.
Если она не установлена, fallback просто не сработает и будет понятная
ошибка.
"""

from __future__ import annotations

import logging
import sys
import threading
from queue import Queue
from typing import Optional

import numpy as np


log = logging.getLogger(__name__)

NATIVE_SAMPLE_RATE = 48_000
NATIVE_CHANNELS = 2


class AudioCaptureError(RuntimeError):
    """Ошибка инициализации/работы захвата."""


class ProcessAudioCapture:
    """Захват аудио конкретного PID через proc-tap.

    Конструктор не запускает поток — нужно вызвать `start()`. Колбэк
    proc-tap вызывается в нативном потоке; мы кладём сырые bytes в
    Queue, а потребитель (AudioConsumerChain) их забирает.
    """

    def __init__(self, pid: int, *, queue_maxsize: int = 256) -> None:
        if sys.platform != "win32":
            raise AudioCaptureError("proc-tap доступен только на Windows.")
        self.pid = int(pid)
        self.queue: "Queue[Optional[bytes]]" = Queue(maxsize=queue_maxsize)
        self._tap = None
        self._started = False

    def start(self) -> None:
        if self._started:
            return
        try:
            # proc-tap >=1.0 отдаёт `ProcessAudioCapture` (старое `ProcTap` ушло).
            from proctap import ProcessAudioCapture as _ProcTap
        except ImportError as exc:
            raise AudioCaptureError(
                "Модуль proc-tap не установлен. Установите: pip install proc-tap"
            ) from exc

        def on_data(pcm: bytes, frames: int) -> None:
            try:
                self.queue.put_nowait(pcm)
            except Exception:
                # Очередь переполнена — дропаем сэмпл, чтобы не блокировать
                # нативный callback. Это означает что потребитель отстаёт.
                log.warning("audio queue full — dropping %d frames", frames)

        try:
            self._tap = _ProcTap(self.pid, on_data=on_data)
            self._tap.start()
            self._started = True
            log.info("ProcTap запущен для PID=%s", self.pid)
        except Exception as exc:
            raise AudioCaptureError(
                f"Не удалось запустить ProcTap для PID={self.pid}: {exc}"
            ) from exc

    def stop(self) -> None:
        if not self._started:
            return
        try:
            self._tap.stop()
        except Exception:
            log.exception("ProcTap.stop() failed")
        try:
            self._tap.close()
        except Exception:
            log.exception("ProcTap.close() failed")
        self._tap = None
        self._started = False
        # сигнал потребителю «больше данных не будет»
        try:
            self.queue.put_nowait(None)
        except Exception:
            pass


class LoopbackAudioCapture:
    """Fallback: захват системного default render device через PyAudioWPatch.

    Используется если `live.audio.fallback_to_loopback: true` и proc-tap
    недоступен. Захватывает ВСЁ что играет в системе, не только нужный
    процесс. Формат — 48k stereo float32 (приводим к нему сами).
    """

    def __init__(self, *, queue_maxsize: int = 256) -> None:
        if sys.platform != "win32":
            raise AudioCaptureError("WASAPI loopback доступен только на Windows.")
        self.queue: "Queue[Optional[bytes]]" = Queue(maxsize=queue_maxsize)
        self._pa = None
        self._stream = None
        self._started = False
        self._native_rate = NATIVE_SAMPLE_RATE
        self._native_channels = NATIVE_CHANNELS

    def start(self) -> None:
        if self._started:
            return
        try:
            import pyaudiowpatch as pyaudio
        except ImportError as exc:
            raise AudioCaptureError(
                "pyaudiowpatch не установлен. Установите: pip install pyaudiowpatch"
            ) from exc

        self._pa = pyaudio.PyAudio()
        try:
            wasapi = self._pa.get_host_api_info_by_type(pyaudio.paWASAPI)
            default_speakers_idx = wasapi["defaultOutputDevice"]
            speakers = self._pa.get_device_info_by_index(default_speakers_idx)
            if not speakers.get("isLoopbackDevice", False):
                # Найти соответствующий loopback-устройство
                for loop in self._pa.get_loopback_device_info_generator():
                    if speakers["name"] in loop["name"]:
                        speakers = loop
                        break
                else:
                    raise AudioCaptureError("Loopback-устройство не найдено.")

            self._native_rate = int(speakers["defaultSampleRate"])
            self._native_channels = int(speakers["maxInputChannels"])

            def callback(in_data, frame_count, time_info, status):
                try:
                    self.queue.put_nowait(in_data)
                except Exception:
                    log.warning("loopback queue full — dropping frames")
                return (None, pyaudio.paContinue)

            self._stream = self._pa.open(
                format=pyaudio.paFloat32,
                channels=self._native_channels,
                rate=self._native_rate,
                frames_per_buffer=1024,
                input=True,
                input_device_index=speakers["index"],
                stream_callback=callback,
            )
            self._stream.start_stream()
            self._started = True
            log.info(
                "WASAPI loopback запущен: %s (%d Hz, %d ch)",
                speakers["name"], self._native_rate, self._native_channels,
            )
        except Exception as exc:
            try:
                self._pa.terminate()
            except Exception:
                pass
            self._pa = None
            raise AudioCaptureError(f"WASAPI loopback init failed: {exc}") from exc

    @property
    def native_sample_rate(self) -> int:
        return self._native_rate

    @property
    def native_channels(self) -> int:
        return self._native_channels

    def stop(self) -> None:
        if not self._started:
            return
        try:
            self._stream.stop_stream()
            self._stream.close()
        except Exception:
            log.exception("loopback stream close failed")
        try:
            self._pa.terminate()
        except Exception:
            log.exception("PyAudio terminate failed")
        self._stream = None
        self._pa = None
        self._started = False
        try:
            self.queue.put_nowait(None)
        except Exception:
            pass


def make_capture(
    *,
    pid: Optional[int],
    source: str = "process",
    fallback_to_loopback: bool = True,
):
    """Фабрика: вернуть подходящий capture-объект и его native (rate, channels).

    Возвращает (capture, native_rate, native_channels). `capture` — объект с
    методами start()/stop() и атрибутом .queue (Queue[Optional[bytes]]).
    """
    if source == "loopback" or pid is None:
        cap = LoopbackAudioCapture()
        # native rate/channels будут известны после start()
        return cap, NATIVE_SAMPLE_RATE, NATIVE_CHANNELS

    try:
        return ProcessAudioCapture(pid), NATIVE_SAMPLE_RATE, NATIVE_CHANNELS
    except AudioCaptureError:
        if not fallback_to_loopback:
            raise
        log.warning("proc-tap недоступен — fallback на системный loopback.")
        return LoopbackAudioCapture(), NATIVE_SAMPLE_RATE, NATIVE_CHANNELS
