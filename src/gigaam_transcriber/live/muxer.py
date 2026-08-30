"""Финальный mux видео + аудио в один mp4 без перекодирования видео.

Видео мы уже закодировали в `tmp_video.mp4` (немой H.264).
Аудио лежит в `session.wav` (16 kHz mono PCM_16). Кодируем его в AAC и
муксуем с копированием видео-потока — занимает секунды даже для часовой
записи.
"""

from __future__ import annotations

import logging
import shutil
import os
import subprocess
from pathlib import Path
from typing import Optional

from gigaam_transcriber.core.proc import no_window_kwargs


log = logging.getLogger(__name__)


class MuxError(RuntimeError):
    pass


def finalize_session(
    *,
    video_in: Path,
    audio_in: Optional[Path],
    out_path: Path,
    audio_bitrate: str = "160k",
    audio_offset_sec: float = 0.0,
) -> Path:
    """Замуксовать tmp_video.mp4 + session.wav в final.mp4.

    `audio_offset_sec` — на сколько аудио стартовало позже видео (>0 — позже,
    <0 — раньше). Используется как `-itsoffset` чтобы выровнять дорожки.

    Если `audio_in` отсутствует или пустой — оставляем mp4 без аудио
    (просто переименование tmp_video.mp4 → final.mp4).
    """
    video_in = Path(video_in)
    out_path = Path(out_path)
    if not video_in.exists():
        raise MuxError(f"Видео не найдено: {video_in}")

    out_path.parent.mkdir(parents=True, exist_ok=True)

    if audio_in is None or not Path(audio_in).exists() or Path(audio_in).stat().st_size < 1024:
        log.info("Аудио отсутствует — переименовываем без mux.")
        if out_path.exists():
            out_path.unlink()
        video_in.rename(out_path)
        return out_path

    packaged = os.environ.get("GIGAAM_FFMPEG", "")
    ffmpeg = packaged if packaged and Path(packaged).is_file() else shutil.which("ffmpeg")
    if ffmpeg is None:
        raise MuxError("ffmpeg не найден в PATH.")

    # `-itsoffset N -i X` сдвигает все PTS входа X на +N (то есть его поток
    # начнётся в момент N на общей таймлайн-шкале вывода).
    #
    # audio_offset_sec > 0 — аудио стартовало ПОЗЖЕ видео на эту дельту.
    #   В файлах оба начинаются с PTS=0, но «реальное t=0» у аудио на дельту
    #   позднее. Чтобы выровнять — задерживаем АУДИО (его PTS+delta).
    # audio_offset_sec < 0 — аудио стартовало РАНЬШЕ → задерживаем ВИДЕО.
    args: list[str] = [ffmpeg, "-y", "-loglevel", "warning"]
    if audio_offset_sec > 0.001:
        args += ["-i", str(video_in)]
        args += ["-itsoffset", f"{audio_offset_sec:.3f}", "-i", str(audio_in)]
    elif audio_offset_sec < -0.001:
        args += ["-itsoffset", f"{-audio_offset_sec:.3f}", "-i", str(video_in)]
        args += ["-i", str(audio_in)]
    else:
        args += ["-i", str(video_in), "-i", str(audio_in)]
    args += [
        "-map", "0:v:0",
        "-map", "1:a:0",
        "-c:v", "copy",
        "-c:a", "aac",
        "-b:a", audio_bitrate,
        "-shortest",
        "-movflags", "+faststart",
        str(out_path),
    ]
    log.info("ffmpeg mux: %s", " ".join(args))
    res = subprocess.run(args, capture_output=True, text=True, **no_window_kwargs())
    if res.returncode != 0:
        raise MuxError(
            f"ffmpeg mux failed (code={res.returncode}):\n{res.stderr}"
        )
    # удаляем tmp_video.mp4 после успешного mux
    try:
        video_in.unlink()
    except OSError:
        log.warning("не удалось удалить tmp_video.mp4: %s", video_in)
    return out_path
