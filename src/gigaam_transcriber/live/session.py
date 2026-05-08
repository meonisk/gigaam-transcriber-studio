"""LiveSession — оркестратор всех потоков для live-режима.

Поддерживает два режима:
  • audio-only       — захват аудио процесса + транскрипция.
  • audio + window   — то же + видеозапись окна с финальным mux в .mp4.

Lifecycle:
    sess = LiveSession.create(...)
    sess.start()          # запускает все треды
    ...                    # (UI поллит sess.snapshot())
    sess.stop()           # грейсфул: дожидается транскрипции, муксует видео
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, Optional

from gigaam_transcriber.config.manager import ConfigManager
from gigaam_transcriber.core.transcriber import Transcriber

from .audio_capture import (
    AudioCaptureError,
    LoopbackAudioCapture,
    ProcessAudioCapture,
    NATIVE_SAMPLE_RATE,
    NATIVE_CHANNELS,
)
from .audio_pipeline import AudioConsumerChain
from .stream_segmenter import StreamSegmenter
from .transcribe_worker import SegmentJob, TranscribeWorker
from .wav_writer import IncrementalWavWriter


log = logging.getLogger(__name__)


SAFE_TAG_RE = re.compile(r"[^\w\.\-]+", re.UNICODE)
# Шум в начале window-titles: счётчик уведомлений у браузера/мессенджеров,
# напр. "(437) DOTA 2 - YouTube — Google Chrome" или "[3] Новое сообщение".
# Меняется при каждом обновлении страницы, мусорит имена папок и затрудняет
# различение параллельных сессий → срезаем в самом начале.
TITLE_BADGE_RE = re.compile(r"^\s*[\(\[]\s*\d+\s*[\)\]]\s*")


def _safe_tag(s: str, *, max_len: int = 60) -> str:
    s = SAFE_TAG_RE.sub("_", s).strip("_") or "session"
    return s[:max_len]


def _clean_title(title: Optional[str]) -> str:
    if not title:
        return ""
    return TITLE_BADGE_RE.sub("", title).strip()


@dataclass
class LiveSnapshot:
    state: str                          # "idle" | "running" | "stopping" | "stopped" | "error"
    duration_sec: float = 0.0
    segments_emitted: int = 0
    segments_transcribed: int = 0
    queued: int = 0
    is_speech: bool = False
    rms: float = 0.0
    last_text: str = ""
    error: str = ""
    video_frames_written: int = 0
    video_frames_dropped: int = 0


@dataclass
class _Manifest:
    mode: str                           # "audio" | "window"
    pid: Optional[int]
    hwnd: Optional[int]
    source_label: str
    started_at: str
    ended_at: Optional[str] = None
    with_audio: bool = True
    config: Dict = field(default_factory=dict)


SegmentDoneCb = Callable[[Dict], None]


class LiveSession:
    """Оркестратор. Не наследуется — конструируется через `LiveSession.create*`."""

    def __init__(
        self,
        *,
        mode: str,                       # "audio" | "window"
        session_dir: Path,
        cfg: ConfigManager,
        pid: Optional[int],
        hwnd: Optional[int],
        source_label: str,
        on_segment_done: Optional[SegmentDoneCb] = None,
        transcriber: Optional[Transcriber] = None,
        with_audio: bool = True,
    ) -> None:
        if mode not in ("audio", "window"):
            raise ValueError(f"Invalid mode: {mode!r}")
        if mode == "audio" and not with_audio:
            raise ValueError("audio-режим без аудио бессмыслен")

        self.mode = mode
        self.cfg = cfg
        self.session_dir = Path(session_dir)
        self.session_dir.mkdir(parents=True, exist_ok=True)
        self.pid = pid
        self.hwnd = hwnd
        self.source_label = source_label
        self.on_segment_done = on_segment_done
        # Если передан уже-загруженный Transcriber — переиспользуем его и
        # не выгружаем при stop() (владение остаётся за вызывающим).
        self._preloaded_transcriber = transcriber
        self._owns_transcriber = transcriber is None
        # with_audio=False — поднимаем только видео-цепочку. Используется
        # когда несколько окон делят один аудио-источник (типичный кейс —
        # несколько вкладок одного браузера: per-tab audio в Windows нет,
        # все вкладки рендерятся одним аудиосервисом). В таких случаях
        # звук пишет ОДНА сессия группы, остальные — только видео.
        self.with_audio = bool(with_audio)

        # пути
        self.session_wav_path = self.session_dir / "session.wav"
        self.segments_dir = self.session_dir / "segments"
        self.segments_dir.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.session_dir / "session.json"
        self.tmp_video_path = self.session_dir / "tmp_video.mp4"
        self.final_video_path = self.session_dir / "final.mp4"

        # компоненты
        self._capture = None             # ProcessAudioCapture | LoopbackAudioCapture
        self._consumer: Optional[AudioConsumerChain] = None
        self._segmenter: Optional[StreamSegmenter] = None
        self._wav_writer: Optional[IncrementalWavWriter] = None
        self._transcriber: Optional[Transcriber] = None
        self._worker: Optional[TranscribeWorker] = None
        self._window_capture = None
        self._video_encoder = None
        self._video_thread: Optional[threading.Thread] = None
        self._video_stop_evt = threading.Event()
        # Заполняется в _setup_video_chain. fit_mode ∈ {"contain", "stretch", "cover"}.
        self._video_fit_mode: str = "contain"
        # Переиспользуемый чёрный канвас для contain/cover-режима — чтобы
        # не аллоцировать numpy-массив на каждом кадре (1080p BGRA = ~8 MB).
        self._video_canvas = None

        # состояние для UI
        self._state = "idle"
        self._state_lock = threading.Lock()
        self._t_start: float = 0.0
        # точные моменты старта потоков для A/V-выравнивания при mux
        self._t_audio_start: Optional[float] = None
        self._t_video_start: Optional[float] = None
        self._is_speech = False
        self._rms = 0.0
        self._last_text = ""
        self._error = ""

        self._manifest = _Manifest(
            mode=mode, pid=pid, hwnd=hwnd, source_label=source_label,
            started_at="", with_audio=self.with_audio, config={},
        )

    # ── Factories ────────────────────────────────────────────────────────

    @classmethod
    def create_audio(
        cls,
        *,
        cfg: ConfigManager,
        pid: Optional[int],
        source_label: str,
        on_segment_done: Optional[SegmentDoneCb] = None,
        transcriber: Optional[Transcriber] = None,
    ) -> "LiveSession":
        sessions_root = Path(cfg.get("live.output.sessions_dir", "./output/live")).expanduser()
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        # disc — гарантированно уникальный per-process идентификатор; даже
        # если несколько вкладок имеют одинаковый title, папки сессий сразу
        # различимы по pidN. tag — читаемая часть названия процесса/окна.
        disc = f"pid{pid}" if pid else "loopback"
        cleaned = _clean_title(source_label) or source_label or ""
        tag = _safe_tag(cleaned or disc)
        return cls(
            mode="audio",
            session_dir=sessions_root / f"{ts}_{disc}_{tag}",
            cfg=cfg,
            pid=pid,
            hwnd=None,
            source_label=cleaned or source_label,
            on_segment_done=on_segment_done,
            transcriber=transcriber,
        )

    @classmethod
    def create_window(
        cls,
        *,
        cfg: ConfigManager,
        hwnd: int,
        pid: Optional[int],
        title: str,
        on_segment_done: Optional[SegmentDoneCb] = None,
        transcriber: Optional[Transcriber] = None,
        with_audio: bool = True,
    ) -> "LiveSession":
        sessions_root = Path(cfg.get("live.output.sessions_dir", "./output/live")).expanduser()
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        disc = f"hwnd{hwnd}"
        cleaned = _clean_title(title) or title or ""
        tag = _safe_tag(cleaned or disc)
        return cls(
            mode="window",
            session_dir=sessions_root / f"{ts}_{disc}_{tag}",
            cfg=cfg,
            pid=pid,
            hwnd=hwnd,
            source_label=cleaned or title,
            on_segment_done=on_segment_done,
            transcriber=transcriber,
            with_audio=with_audio,
        )

    # ── Lifecycle ────────────────────────────────────────────────────────

    def start(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError(
                "Live-режим работает только на Windows."
            )
        with self._state_lock:
            if self._state == "running":
                return
            self._state = "running"

        try:
            # Порядок старта важен для A/V-sync. В window-режиме видео-чейн
            # тяжелее: нужно поднять windows-capture, дождаться первого кадра
            # и запустить ffmpeg. Если стартовать его ПОСЛЕ audio — аудио уже
            # пишет, а видео начнётся с задержкой → рассинхрон.
            #
            # Решение: видео-чейн поднимаем первым (асинхронно), затем сразу
            # стартуем аудио, и фиксируем точные моменты t_audio_start /
            # t_video_start — muxer использует их разницу как itsoffset.
            if self.with_audio:
                self._setup_transcriber_and_worker()       # мгновенно если preloaded

            if self.mode == "window":
                self._setup_video_chain()                  # включает ожидание 1-го кадра
            if self.with_audio:
                self._setup_audio_chain()
            self._t_start = time.monotonic()
            self._manifest.started_at = datetime.now().isoformat(timespec="seconds")
            self._save_manifest()
            log.info(
                "LiveSession запущена (mode=%s, video_t0=%.3f, audio_t0=%.3f, "
                "delta=%+.3fs) → %s",
                self.mode,
                self._t_video_start or 0.0,
                self._t_audio_start or 0.0,
                (self._t_audio_start or 0.0) - (self._t_video_start or 0.0)
                    if (self._t_video_start and self._t_audio_start) else 0.0,
                self.session_dir,
            )
        except Exception as exc:
            with self._state_lock:
                self._state = "error"
                self._error = str(exc)
            log.exception("LiveSession start failed")
            self._safe_cleanup()
            raise

    def stop(self) -> Path:
        with self._state_lock:
            if self._state in ("stopped", "idle"):
                return self.session_dir
            self._state = "stopping"

        log.info("LiveSession остановка…")

        # 1. остановить захват аудио (нативные колбэки больше не дёргаются)
        if self._capture is not None:
            try:
                self._capture.stop()
            except Exception:
                log.exception("audio capture stop failed")

        # 2. дождаться, пока consumer-чанк пройдёт остаток очереди
        if self._consumer is not None:
            try:
                self._consumer.stop(join=True, timeout=10.0)
            except Exception:
                log.exception("consumer stop failed")

        # 3. сегментер уже flush()-нут consumer'ом; даём worker'у дотранскрибировать
        if self._worker is not None:
            try:
                self._worker.stop(join=True, timeout=120.0)
            except Exception:
                log.exception("worker stop failed")

        # 4. закрыть session.wav
        if self._wav_writer is not None:
            try:
                self._wav_writer.close()
            except Exception:
                log.exception("wav writer close failed")

        # 5. остановить видео и муксануть
        if self.mode == "window":
            self._video_stop_evt.set()
            if self._window_capture is not None:
                try:
                    self._window_capture.stop()
                except Exception:
                    log.exception("window capture stop failed")
            if self._video_thread is not None:
                self._video_thread.join(timeout=10.0)
            if self._video_encoder is not None:
                try:
                    self._video_encoder.close(timeout=30.0)
                except Exception:
                    log.exception("video encoder close failed")
            self._do_mux()

        self._manifest.ended_at = datetime.now().isoformat(timespec="seconds")
        self._save_manifest()

        with self._state_lock:
            self._state = "stopped"

        log.info("LiveSession готова → %s", self.session_dir)
        return self.session_dir

    # ── UI snapshot ──────────────────────────────────────────────────────

    def snapshot(self) -> LiveSnapshot:
        with self._state_lock:
            state = self._state
            err = self._error
        seg_emit = self._segmenter.segments_emitted if self._segmenter else 0
        seg_done = self._worker.transcribed_count if self._worker else 0
        queued = self._worker.queued if self._worker else 0
        dur = (time.monotonic() - self._t_start) if self._t_start else 0.0
        v_w = self._video_encoder.frames_written if self._video_encoder else 0
        v_d = self._video_encoder.frames_dropped if self._video_encoder else 0
        return LiveSnapshot(
            state=state,
            duration_sec=dur,
            segments_emitted=seg_emit,
            segments_transcribed=seg_done,
            queued=queued,
            is_speech=self._is_speech,
            rms=self._rms,
            last_text=self._last_text,
            error=err,
            video_frames_written=v_w,
            video_frames_dropped=v_d,
        )

    # ── Internal setup ───────────────────────────────────────────────────

    def _setup_audio_chain(self) -> None:
        source = str(self.cfg.get("live.audio.source", "process")).lower()
        fb = bool(self.cfg.get("live.audio.fallback_to_loopback", True))

        capture = None
        if source == "process" and self.pid is not None:
            try:
                capture = ProcessAudioCapture(self.pid)
                capture.start()
                native_rate, native_channels = NATIVE_SAMPLE_RATE, NATIVE_CHANNELS
            except AudioCaptureError as exc:
                if not fb:
                    raise
                log.warning("proc-tap недоступен (%s) — переходим на loopback.", exc)
                capture = None

        if capture is None:
            cap = LoopbackAudioCapture()
            cap.start()
            capture = cap
            native_rate = cap.native_sample_rate
            native_channels = cap.native_channels

        self._capture = capture

        # session.wav — ОРИГИНАЛЬНОЕ качество (нативный rate/channels источника).
        # Сегменты для ASR делаются отдельно (16k mono) — см. AudioConsumerChain.
        if bool(self.cfg.get("live.output.save_session_wav", True)):
            wav_subtype = str(self.cfg.get("live.audio.session_wav_subtype", "PCM_16"))
            self._wav_writer = IncrementalWavWriter(
                self.session_wav_path,
                sample_rate=int(native_rate),
                channels=int(native_channels),
                subtype=wav_subtype,
            )

        # сегментер
        seg_cfg = self.cfg.get("live.segmenter", {}) or {}

        def _on_segment(path: Path, start: float, end: float) -> None:
            if self._worker is not None:
                self._worker.submit(SegmentJob(seg_path=path, start=start, end=end))

        def _on_vad_state(is_speech: bool, rms: float) -> None:
            self._is_speech = bool(is_speech)
            self._rms = float(rms)

        self._segmenter = StreamSegmenter(
            self.segments_dir,
            speech_threshold=float(seg_cfg.get("speech_threshold", 0.5)),
            min_silence_ms=int(seg_cfg.get("min_silence_ms", 400)),
            min_segment_sec=float(seg_cfg.get("min_segment_sec", 3.0)),
            target_segment_sec=float(seg_cfg.get("target_segment_sec", 20.0)),
            long_silence_ms=int(seg_cfg.get("long_silence_ms", 1500)),
            max_segment_sec=float(seg_cfg.get("max_segment_sec", 25.0)),
            soft_max_ratio=float(seg_cfg.get("soft_max_ratio", 0.85)),
            pad_ms=int(seg_cfg.get("pad_ms", 200)),
            on_segment=_on_segment,
            on_vad_state=_on_vad_state,
            wav_subtype=str(seg_cfg.get("wav_subtype", "FLOAT")),
        )

        # consumer
        def _on_first_audio_chunk() -> None:
            # Точная отметка момента первого реального аудио-сэмпла.
            # А чтобы синхронизация с видео была идеальной — запишем в начало
            # session.wav «тишину» длиной (audio_t0 - video_t0). Тогда PTS=0
            # в session.wav будет соответствовать тому же реальному моменту,
            # что и PTS=0 первого видео-кадра. Финальный mux без offset
            # выровнен «в ноль».
            if self._t_audio_start is not None:
                return
            now = time.monotonic()
            self._t_audio_start = now
            if (
                self._t_video_start is not None
                and self._wav_writer is not None
                and self.mode == "window"
            ):
                gap = now - self._t_video_start
                if gap > 0.005:
                    import numpy as np
                    n = int(round(gap * native_rate))
                    if native_channels > 1:
                        silence = np.zeros((n, int(native_channels)), dtype=np.float32)
                    else:
                        silence = np.zeros(n, dtype=np.float32)
                    try:
                        self._wav_writer.append(silence)
                        # PTS=0 в session.wav теперь = моменту первого видео
                        # кадра. Сбрасываем audio_t0 чтобы muxer не добавлял
                        # ещё один itsoffset поверх pre-pad'а.
                        self._t_audio_start = self._t_video_start
                        log.info(
                            "session.wav: pre-padded %d frames (%.3f s) "
                            "тишины для A/V sync (gap audio→video)", n, gap,
                        )
                    except Exception:
                        log.exception("pre-pad silence failed")

        self._consumer = AudioConsumerChain(
            in_queue=capture.queue,
            native_rate=native_rate,
            native_channels=native_channels,
            wav_writer=self._wav_writer,
            segmenter=self._segmenter,
            on_first_chunk=_on_first_audio_chunk,
        )
        self._consumer.start()

    def _setup_transcriber_and_worker(self) -> None:
        if self._preloaded_transcriber is not None:
            # Используем уже-загруженный экземпляр (нет задержки на старте).
            self._transcriber = self._preloaded_transcriber
        else:
            self._transcriber = Transcriber(self.cfg.data)
            self._transcriber.setup()

        def _on_done(rec: Dict) -> None:
            self._last_text = rec.get("text", "")
            if self.on_segment_done is not None:
                try:
                    self.on_segment_done(rec)
                except Exception:
                    log.exception("on_segment_done failed")

        self._worker = TranscribeWorker(
            session_dir=self.session_dir,
            transcriber=self._transcriber,
            original_label=self.source_label,
            on_segment_done=_on_done,
            save_every_segment=bool(self.cfg.get(
                "live.output.incremental_save_every_segment", True
            )),
        )
        self._worker.start()

    def _setup_video_chain(self) -> None:
        if self.hwnd is None:
            raise RuntimeError("window-режим без hwnd")
        from .window_capture import WindowVideoCapture
        from .video_encoder import VideoEncoder

        v_cfg = self.cfg.get("live.video", {}) or {}
        fit_mode = str(v_cfg.get("fit_mode", "contain")).lower()
        if fit_mode not in ("contain", "stretch", "cover"):
            log.warning("Неизвестный live.video.fit_mode=%r — fallback на 'contain'.", fit_mode)
            fit_mode = "contain"
        self._video_fit_mode = fit_mode
        self._window_capture = WindowVideoCapture(
            hwnd=self.hwnd,
            cursor=bool(v_cfg.get("cursor", True)),
            draw_border=bool(v_cfg.get("draw_border", False)),
        )
        self._window_capture.start()

        # ждём первый кадр чтобы узнать размеры
        first = None
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and first is None:
            first = self._window_capture.get_frame(timeout=0.5)
        if first is None:
            self._window_capture.stop()
            raise RuntimeError("Нет кадров от windows-capture за 5s.")
        # Точная отметка t_video_start — момент получения первого кадра.
        # Именно этот кадр будет иметь PTS=0 в финальном видео.
        self._t_video_start = time.monotonic()
        bgra, _ts = first
        h, w = bgra.shape[:2]

        self._video_encoder = VideoEncoder(
            out_path=self.tmp_video_path,
            width=int(w),
            height=int(h),
            fps=int(v_cfg.get("fps", 30)),
            crf=int(v_cfg.get("crf", 23)),
            preset=str(v_cfg.get("preset", "medium")),
            pix_fmt=str(v_cfg.get("pix_fmt", "yuv420p")),
            max_height=int(v_cfg.get("max_height", 1080) or 0),
            encoder=str(v_cfg.get("encoder", "auto")),
            nvenc_preset=str(v_cfg.get("nvenc_preset", "p4")),
            nvenc_cq=int(v_cfg.get("nvenc_cq", 23)),
        )
        self._video_encoder.start()
        # пишем самый первый кадр сразу — иначе start_pts будет неровный
        try:
            self._video_encoder.push(bgra)
        except Exception:
            log.exception("first frame push failed")

        self._video_stop_evt.clear()
        self._video_thread = threading.Thread(
            target=self._video_loop, name="video-encoder-loop", daemon=True,
        )
        self._video_thread.start()

    def _video_loop(self) -> None:
        log.info("video loop старт (fit_mode=%s)", self._video_fit_mode)
        # запись видео — приоритет выше нормального
        try:
            from .thread_priority import set_realtime_capture
            set_realtime_capture()
        except Exception:
            pass
        # энкодер был сконфигурирован на размер первого кадра. Окно при записи
        # пользователь может ресайзить — windows-capture начнёт отдавать кадры
        # другого WxH, и сырые байты в ffmpeg «поплывут» (получим разваленную
        # картинку). Поэтому каждый кадр приводим к фикс. размеру через
        # _fit_to_canvas (contain | stretch | cover).
        target_w = int(self._video_encoder.width)
        target_h = int(self._video_encoder.height)
        cv2 = None  # ленивый import — opencv ставится с windows-capture
        try:
            while not self._video_stop_evt.is_set():
                if self._window_capture.closed:
                    break
                frame = self._window_capture.get_frame(timeout=0.5)
                if frame is None:
                    continue
                bgra, _ts = frame
                h, w = bgra.shape[:2]
                if w != target_w or h != target_h:
                    if cv2 is None:
                        try:
                            import cv2 as _cv2
                            cv2 = _cv2
                        except ImportError:
                            log.warning(
                                "opencv не установлен — кадр %dx%d "
                                "не подогнать под %dx%d, пропускаем.",
                                w, h, target_w, target_h,
                            )
                            continue
                    bgra = self._fit_to_canvas(bgra, target_w, target_h, cv2)
                self._video_encoder.push(bgra)
        except Exception:
            log.exception("video loop crashed")
        finally:
            log.info("video loop стоп")

    def _fit_to_canvas(self, bgra, target_w: int, target_h: int, cv2):
        """Привести произвольный BGRA-кадр к (target_w, target_h) согласно fit_mode.

        ``stretch`` — простой ресайз (искажает аспект; legacy-поведение).
        ``contain`` — масштабируем сохраняя AR, недостающее заполняем чёрным
                     (letterbox/pillarbox). Это поведение по умолчанию: при
                     ресайзе окна картинка не растягивается, по бокам/сверху
                     появляются чёрные поля.
        ``cover``   — масштабируем так чтобы покрыть канвас, излишки кропаем
                     по центру (картинка остаётся в правильных пропорциях,
                     но края могут быть срезаны).
        """
        import numpy as np

        h, w = bgra.shape[:2]
        mode = self._video_fit_mode

        if mode == "stretch":
            interp = (
                cv2.INTER_AREA if (w > target_w or h > target_h)
                else cv2.INTER_LINEAR
            )
            return cv2.resize(bgra, (target_w, target_h), interpolation=interp)

        if mode == "cover":
            scale = max(target_w / w, target_h / h)
            # ceil-через-max защищает от 1px недобора из-за rounding
            new_w = max(target_w, int(round(w * scale)))
            new_h = max(target_h, int(round(h * scale)))
            interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
            resized = cv2.resize(bgra, (new_w, new_h), interpolation=interp)
            x = max(0, (new_w - target_w) // 2)
            y = max(0, (new_h - target_h) // 2)
            return resized[y:y + target_h, x:x + target_w]

        # contain (default): масштабирование «inside» + чёрные поля
        scale = min(target_w / w, target_h / h)
        # min защищает от 1px переполнения канваса из-за rounding
        new_w = min(target_w, max(1, int(round(w * scale))))
        new_h = min(target_h, max(1, int(round(h * scale))))
        interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
        resized = cv2.resize(bgra, (new_w, new_h), interpolation=interp)

        canvas = self._video_canvas
        if canvas is None or canvas.shape[0] != target_h or canvas.shape[1] != target_w:
            canvas = np.zeros((target_h, target_w, 4), dtype=np.uint8)
            self._video_canvas = canvas
        else:
            # форма канваса не меняется, но если в прошлый кадр была другая
            # вписанная область — на полях остались стейл-пиксели. Очищаем.
            canvas.fill(0)

        x = (target_w - new_w) // 2
        y = (target_h - new_h) // 2
        canvas[y:y + new_h, x:x + new_w] = resized
        return canvas

    def _do_mux(self) -> None:
        if not self.tmp_video_path.exists():
            log.warning("tmp_video.mp4 нет — нечего муксовать.")
            return
        from .muxer import finalize_session
        audio_in = self.session_wav_path if self.session_wav_path.exists() else None
        bitrate = str(self.cfg.get("live.video.audio_bitrate", "160k"))
        # Дельта старта аудио относительно видео. >0 — аудио стартовало позже
        # (его пишут со сдвигом вперёд), <0 — раньше. Передаём в muxer как
        # itsoffset чтобы выровнять.
        audio_offset = 0.0
        if self._t_audio_start is not None and self._t_video_start is not None:
            audio_offset = float(self._t_audio_start - self._t_video_start)
        try:
            finalize_session(
                video_in=self.tmp_video_path,
                audio_in=audio_in,
                out_path=self.final_video_path,
                audio_bitrate=bitrate,
                audio_offset_sec=audio_offset,
            )
        except Exception:
            log.exception("mux failed — оставляем tmp_video.mp4 как есть")

    def _save_manifest(self) -> None:
        try:
            with open(self.manifest_path, "w", encoding="utf-8") as fh:
                json.dump(asdict(self._manifest), fh, ensure_ascii=False, indent=2)
        except Exception:
            log.exception("manifest save failed")

    def _safe_cleanup(self) -> None:
        for closer in (
            lambda: self._capture.stop() if self._capture else None,
            lambda: self._consumer.stop(join=False) if self._consumer else None,
            lambda: self._worker.stop(join=False) if self._worker else None,
            lambda: self._wav_writer.close() if self._wav_writer else None,
            lambda: self._window_capture.stop() if self._window_capture else None,
            lambda: self._video_encoder.close(timeout=2.0) if self._video_encoder else None,
        ):
            try:
                closer()
            except Exception:
                pass


def open_in_explorer(path: Path) -> None:
    """Открыть проводник на указанной папке (Windows-only, no-op иначе)."""
    if sys.platform != "win32":
        return
    try:
        os.startfile(str(path))    # type: ignore[attr-defined]
    except Exception:
        log.exception("Не удалось открыть %s", path)
