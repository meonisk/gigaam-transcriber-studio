"""Поток-потребитель сегментов: вызывает Transcriber.transcribe(path)
последовательно и инкрементально дописывает transcript.{txt,json,srt}.

Один экземпляр Transcriber на весь сеанс — модель GigaAM грузится один раз.

Формат transcript.json совместим с Transcriber.save_results
(ключи segments / start / end / start_fmt / end_fmt / text / file).
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from queue import Queue, Empty
from typing import Callable, Dict, List, Optional


log = logging.getLogger(__name__)


def _fmt_time(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    ms = int((seconds % 1) * 1000)
    if h:
        return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"
    return f"{m:02d}:{s:02d}.{ms:03d}"


@dataclass
class SegmentJob:
    seg_path: Path
    start: float
    end: float


TranscriptCallback = Callable[[Dict], None]   # вызывается после каждого готового сегмента


class TranscribeWorker:
    """Очередь сегментов → транскрипция → инкрементальная запись."""

    def __init__(
        self,
        *,
        session_dir: Path,
        transcriber,                              # gigaam_transcriber.core.transcriber.Transcriber
        original_label: str = "",
        on_segment_done: Optional[TranscriptCallback] = None,
        save_every_segment: bool = True,
    ) -> None:
        self.session_dir = Path(session_dir)
        self.session_dir.mkdir(parents=True, exist_ok=True)
        self.transcriber = transcriber
        self.original_label = original_label
        self.on_segment_done = on_segment_done
        self.save_every_segment = bool(save_every_segment)

        self.queue: "Queue[Optional[SegmentJob]]" = Queue()
        self._results: List[Dict] = []
        self._lock = threading.Lock()

        self._thread: Optional[threading.Thread] = None
        self._stop_evt = threading.Event()

        self.txt_path = self.session_dir / "transcript.txt"
        self.json_path = self.session_dir / "transcript.json"
        self.srt_path = self.session_dir / "transcript.srt"

        # очистим/создадим пустые файлы сразу — чтобы UI мог их открыть
        self.txt_path.write_text("", encoding="utf-8")
        self._write_json([])

    # ── Public API ────────────────────────────────────────────────────────

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop_evt.clear()
        self._thread = threading.Thread(
            target=self._run, name="transcribe-worker", daemon=True
        )
        self._thread.start()

    def submit(self, job: SegmentJob) -> None:
        if not self._stop_evt.is_set():
            self.queue.put(job)

    def stop(self, *, join: bool = True, timeout: float = 60.0) -> None:
        """Грейсфул стоп: ждём пока очередь опустеет, потом прерываем."""
        # поставить sentinel
        self.queue.put(None)
        if join and self._thread is not None:
            self._thread.join(timeout=timeout)
        self._thread = None

    @property
    def queued(self) -> int:
        return self.queue.qsize()

    @property
    def transcribed_count(self) -> int:
        with self._lock:
            return len(self._results)

    # ── Internals ─────────────────────────────────────────────────────────

    def _run(self) -> None:
        log.info("TranscribeWorker старт.")
        # ASR — best-effort, не должен мешать захвату/энкоду.
        try:
            from .thread_priority import set_low_priority_asr
            set_low_priority_asr()
        except Exception:
            pass
        try:
            while True:
                try:
                    job = self.queue.get(timeout=0.5)
                except Empty:
                    if self._stop_evt.is_set():
                        break
                    continue
                if job is None:
                    break
                self._process_job(job)
        except Exception:
            log.exception("TranscribeWorker crashed")
        finally:
            self._final_save()
            log.info("TranscribeWorker остановлен (segments=%d).", len(self._results))

    def _process_job(self, job: SegmentJob) -> None:
        try:
            text = self.transcriber.transcribe(job.seg_path)
        except Exception as exc:
            log.exception("Transcribe failed for %s", job.seg_path)
            text = f"[ошибка распознавания: {exc}]"

        record = {
            "segment": 0,                  # будет переписан ниже
            "start": round(float(job.start), 3),
            "end": round(float(job.end), 3),
            "start_fmt": _fmt_time(float(job.start)),
            "end_fmt": _fmt_time(float(job.end)),
            "text": text,
            "file": str(job.seg_path),
        }

        with self._lock:
            record["segment"] = len(self._results)
            self._results.append(record)
            results_snapshot = list(self._results)

        if self.save_every_segment:
            try:
                self._append_txt(text)
                self._write_json(results_snapshot)
                self._write_srt(results_snapshot)
            except Exception:
                log.exception("Failed to write transcripts incrementally")

        if self.on_segment_done is not None:
            try:
                self.on_segment_done(record)
            except Exception:
                log.exception("on_segment_done callback failed")

    def _final_save(self) -> None:
        with self._lock:
            results_snapshot = list(self._results)
        try:
            self._write_txt(results_snapshot)
            self._write_json(results_snapshot)
            self._write_srt(results_snapshot)
        except Exception:
            log.exception("Final transcripts save failed")

    def _append_txt(self, text: str) -> None:
        with open(self.txt_path, "a", encoding="utf-8") as fh:
            fh.write(text.rstrip("\n") + "\n")

    def _write_txt(self, results: List[Dict]) -> None:
        with open(self.txt_path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(r.get("text", "") for r in results))
            if results:
                fh.write("\n")

    def _write_json(self, results: List[Dict]) -> None:
        duration = results[-1]["end"] if results else 0.0
        payload = {
            "original_file": self.original_label,
            "duration": duration,
            "segments": results,
        }
        with open(self.json_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)

    def _write_srt(self, results: List[Dict]) -> None:
        # переиспользуем существующий save_srt из pipeline.py
        from gigaam_transcriber.core.pipeline import save_srt
        save_srt(results, self.srt_path)
