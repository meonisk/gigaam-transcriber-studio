"""Чтение аудио для GigaAM без вызова ffmpeg на каждый сегмент.

GigaAM `preprocess.load_audio` запускает ffmpeg отдельным процессом для
каждого файла. В windowed-сборке у приложения нет консоли, поэтому Windows
создаёт её для каждого такого дочернего процесса — на записи из 133 сегментов
пользователь видит 133 моргания чёрным окном. Плюс это лишний процесс на
каждый сегмент там, где данные уже лежат в нужном формате.

Наши сегменты — mono WAV 16 кГц, их читает soundfile прямо в память.
Для всего остального остаётся ffmpeg, но уже с CREATE_NO_WINDOW.

`install()` идемпотентен и подменяет имя и в `gigaam.preprocess`, и в
`gigaam.model` (тот импортирует функцию к себе в модуль).
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from typing import Any

from gigaam_transcriber.core.proc import no_window_kwargs

log = logging.getLogger(__name__)

_INSTALLED = False


def _ffmpeg_executable() -> str:
    packaged = os.environ.get("GIGAAM_FFMPEG", "")
    if packaged and os.path.isfile(packaged):
        return packaged
    found = shutil.which("ffmpeg")
    if not found:
        raise RuntimeError("Встроенный ffmpeg не найден")
    return found


def _decode_with_ffmpeg(audio_path: str, sample_rate: int) -> Any:
    import torch

    cmd = [
        _ffmpeg_executable(),
        "-nostdin", "-threads", "0",
        "-i", audio_path,
        "-f", "s16le", "-ac", "1", "-acodec", "pcm_s16le",
        "-ar", str(sample_rate),
        "-",
    ]
    try:
        raw = subprocess.run(
            cmd, capture_output=True, check=True, **no_window_kwargs()
        ).stdout
    except subprocess.CalledProcessError as exc:
        raise RuntimeError("Failed to load audio") from exc
    return torch.frombuffer(raw, dtype=torch.int16).float() / 32768.0


def load_audio(audio_path: str, sample_rate: int = 16000) -> Any:
    """Вернуть mono float32-тензор с частотой *sample_rate*."""
    import numpy as np
    import torch

    try:
        import soundfile as sf

        data, source_rate = sf.read(audio_path, dtype="float32", always_2d=False)
    except Exception:                                   # не WAV/FLAC/OGG — к ffmpeg
        return _decode_with_ffmpeg(audio_path, sample_rate)

    if source_rate != sample_rate:
        return _decode_with_ffmpeg(audio_path, sample_rate)
    if data.ndim > 1:
        data = data.mean(axis=1)
    return torch.from_numpy(np.ascontiguousarray(data, dtype=np.float32))


def install() -> None:
    """Подменить `load_audio` в уже импортированных модулях GigaAM."""
    global _INSTALLED
    if _INSTALLED:
        return
    try:
        from gigaam import model as gigaam_model
        from gigaam import preprocess as gigaam_preprocess
    except ImportError:                                 # GigaAM ещё не установлен
        return
    gigaam_preprocess.load_audio = load_audio
    gigaam_model.load_audio = load_audio
    _INSTALLED = True
    log.debug("gigaam.load_audio заменён на soundfile-версию")
