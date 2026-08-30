"""ffmpeg-кодировщик: BGRA-кадры → H.264 .mp4 через subprocess.stdin.

Размеры окна узнаём по первому кадру (windows-capture отдаёт width/height
в Frame). FFmpeg запускаем с `-f rawvideo -pix_fmt bgra -s WxH -r FPS -i -`
и пишем PCM-байты кадра в stdin.

FPS-троттлинг внутри потока работает по «целевому PTS»: каждый принимаемый
кадр сравнивается с расписанием `frame_idx / fps`. Это даёт ровно `fps`
кадров в секунду в среднем без накопления дрейфа — даже если источник
отдаёт кадры на vsync 60–144 Hz.

Encoder выбирается параметром `encoder`:
    auto       — пробуем NVENC → QSV → AMF → libx264 (по доступности)
    libx264    — программный x264 (всегда работает, но грузит CPU)
    h264_nvenc — NVIDIA GPU
    h264_qsv   — Intel Quick Sync
    h264_amf   — AMD VCE/VCN

Если `max_height > 0` и кадр выше — добавляем `-vf scale=-2:H` чтобы
ffmpeg даунскейлил на лету.
"""

from __future__ import annotations

import logging
import shutil
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import List, Optional

from gigaam_transcriber.core.proc import no_window_kwargs


log = logging.getLogger(__name__)


class VideoEncoderError(RuntimeError):
    pass


def _ensure_ffmpeg() -> str:
    packaged = os.environ.get("GIGAAM_FFMPEG", "")
    exe = packaged if packaged and Path(packaged).is_file() else shutil.which("ffmpeg")
    if exe is None:
        raise VideoEncoderError("ffmpeg не найден в PATH.")
    return exe


_AVAILABLE_ENCODERS_CACHE: Optional[set] = None


def _list_available_encoders() -> set:
    """Спросить у ffmpeg список доступных видео-энкодеров (кэшируется)."""
    global _AVAILABLE_ENCODERS_CACHE
    if _AVAILABLE_ENCODERS_CACHE is not None:
        return _AVAILABLE_ENCODERS_CACHE
    try:
        ffmpeg = _ensure_ffmpeg()
        res = subprocess.run(
            [ffmpeg, "-hide_banner", "-encoders"],
            capture_output=True, text=True, timeout=5.0, **no_window_kwargs(),
        )
        names: set = set()
        for line in res.stdout.splitlines():
            # формат строк: " V..... libx264              libx264 H.264 / AVC ..."
            parts = line.split()
            if len(parts) >= 2 and parts[0].startswith("V"):
                names.add(parts[1])
        _AVAILABLE_ENCODERS_CACHE = names
    except Exception as exc:
        log.warning("Не удалось получить список ffmpeg-энкодеров: %s", exc)
        _AVAILABLE_ENCODERS_CACHE = set()
    return _AVAILABLE_ENCODERS_CACHE


def _resolve_encoder(requested: str) -> str:
    """`requested` ∈ {auto, libx264, h264_nvenc, h264_qsv, h264_amf}."""
    requested = (requested or "auto").lower()
    available = _list_available_encoders()
    if requested == "auto":
        for cand in ("h264_nvenc", "h264_qsv", "h264_amf", "libx264"):
            if cand in available:
                log.info("video encoder: auto → %s", cand)
                return cand
        return "libx264"
    if available and requested not in available:
        log.warning(
            "video encoder %s недоступен (есть: %s); fallback на libx264",
            requested, sorted(available)[:8],
        )
        return "libx264"
    return requested


class VideoEncoder:
    """ffmpeg pipe-encoder. Не thread-safe — ожидается один писатель."""

    def __init__(
        self,
        *,
        out_path: Path,
        width: int,
        height: int,
        fps: int = 30,
        crf: int = 23,
        preset: str = "medium",
        pix_fmt: str = "yuv420p",
        max_height: int = 1080,
        encoder: str = "auto",
        nvenc_preset: str = "p4",
        nvenc_cq: int = 23,
    ) -> None:
        self.out_path = Path(out_path)
        self.width = int(width)
        self.height = int(height)
        self.fps = int(fps)
        self.crf = int(crf)
        self.preset = preset
        self.pix_fmt = pix_fmt
        self.max_height = int(max_height) if max_height else 0
        self.encoder = _resolve_encoder(encoder)
        self.nvenc_preset = str(nvenc_preset)
        self.nvenc_cq = int(nvenc_cq)

        self._proc: Optional[subprocess.Popen] = None
        self._stderr_thread: Optional[threading.Thread] = None
        self._t_start: float = 0.0
        self._frames_written = 0
        self._frames_dropped = 0

    def _build_codec_args(self) -> List[str]:
        """Параметры энкодера в зависимости от выбранного кодека."""
        enc = self.encoder
        if enc == "h264_nvenc":
            return [
                "-c:v", "h264_nvenc",
                "-preset", self.nvenc_preset,
                "-rc", "vbr",
                "-cq", str(self.nvenc_cq),
                "-b:v", "0",            # CQ-mode, даём NVENC выбрать битрейт
                "-pix_fmt", self.pix_fmt,
            ]
        if enc == "h264_qsv":
            return [
                "-c:v", "h264_qsv",
                "-preset", "medium",
                "-global_quality", str(self.nvenc_cq),
                "-pix_fmt", "nv12",     # QSV любит nv12
            ]
        if enc == "h264_amf":
            return [
                "-c:v", "h264_amf",
                "-quality", "balanced",
                "-rc", "cqp",
                "-qp_i", str(self.crf),
                "-qp_p", str(self.crf),
                "-pix_fmt", self.pix_fmt,
            ]
        # default: libx264
        return [
            "-c:v", "libx264",
            "-preset", self.preset,
            "-crf", str(self.crf),
            "-pix_fmt", self.pix_fmt,
        ]

    def start(self) -> None:
        ffmpeg = _ensure_ffmpeg()
        # libx264 + 4:2:0 требует чётных размеров — паддим если надо
        target_w = self.width if self.width % 2 == 0 else self.width + 1
        target_h = self.height if self.height % 2 == 0 else self.height + 1

        args = [
            ffmpeg, "-y",
            "-loglevel", "warning",
            "-thread_queue_size", "256",
            "-f", "rawvideo",
            "-pix_fmt", "bgra",
            "-s", f"{self.width}x{self.height}",
            "-framerate", str(self.fps),
            "-i", "-",
        ]
        # scale + (нечётные размеры) единым vf
        vf_parts: List[str] = []
        if self.max_height > 0 and target_h > self.max_height:
            vf_parts.append(f"scale=-2:{self.max_height}")
        elif target_w != self.width or target_h != self.height:
            vf_parts.append(f"scale={target_w}:{target_h}")
        if vf_parts:
            args += ["-vf", ",".join(vf_parts)]

        args += self._build_codec_args()
        args += [
            "-r", str(self.fps),         # constant output FPS
            "-vsync", "cfr",
            "-movflags", "+faststart",
            str(self.out_path),
        ]

        self.out_path.parent.mkdir(parents=True, exist_ok=True)
        log.info("ffmpeg (%s): %s", self.encoder, " ".join(args))
        try:
            self._proc = subprocess.Popen(
                args,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                bufsize=0,
                **no_window_kwargs(),
            )
        except Exception as exc:
            raise VideoEncoderError(f"ffmpeg launch failed: {exc}") from exc

        self._stderr_thread = threading.Thread(
            target=self._drain_stderr, name="ffmpeg-stderr", daemon=True,
        )
        self._stderr_thread.start()
        self._t_start = time.monotonic()

    def push(self, bgra_frame) -> None:
        """Записать BGRA-кадр в ffmpeg.stdin (троттлинг по «целевому PTS»).

        Алгоритм: вместо «не раньше last + 1/fps» (накапливает дрейф)
        считаем сколько кадров уже должно было быть отправлено по абсолютному
        расписанию `elapsed * fps`. Если отстаём — пушим, иначе дропаем.
        Это гарантирует ровно fps кадров в секунду без аккумуляции ошибки
        и без «пузырей» когда поток на секунду отстаёт.
        """
        if self._proc is None or self._proc.stdin is None:
            return
        elapsed = time.monotonic() - self._t_start
        expected = int(elapsed * self.fps) + 1   # +1: первый кадр на старте
        if self._frames_written >= expected:
            self._frames_dropped += 1
            return
        try:
            self._proc.stdin.write(bgra_frame.tobytes())
            self._frames_written += 1
        except (BrokenPipeError, ValueError):
            log.warning("ffmpeg stdin закрыт; кадр пропущен.")

    def close(self, *, timeout: float = 30.0) -> None:
        if self._proc is None:
            return
        try:
            if self._proc.stdin is not None:
                self._proc.stdin.close()
        except Exception:
            pass
        try:
            self._proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            log.warning("ffmpeg не завершился за %ss — kill.", timeout)
            self._proc.kill()
            self._proc.wait()
        log.info(
            "ffmpeg done (%s): written=%d dropped=%d → %s",
            self.encoder, self._frames_written, self._frames_dropped, self.out_path,
        )
        self._proc = None
        if self._stderr_thread is not None:
            self._stderr_thread.join(timeout=2.0)

    @property
    def frames_written(self) -> int:
        return self._frames_written

    @property
    def frames_dropped(self) -> int:
        return self._frames_dropped

    def _drain_stderr(self) -> None:
        if self._proc is None or self._proc.stderr is None:
            return
        for line in iter(self._proc.stderr.readline, b""):
            try:
                msg = line.decode("utf-8", errors="replace").rstrip()
                if msg:
                    log.debug("ffmpeg: %s", msg)
            except Exception:
                pass
