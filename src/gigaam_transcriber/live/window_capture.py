"""Захват видео конкретного окна через Windows.Graphics.Capture API
(обёртка `windows-capture` от NiiightmareXD).

Frame коллбэк вызывается в отдельном потоке — мы кладём кадр в
ограниченный `deque(maxlen=2)`, откуда забирает VideoEncoder. Если
encoder отстаёт, старые кадры дропаются (намеренно — приоритет реалтайму).
"""

from __future__ import annotations

import logging
import sys
import threading
from collections import deque
from typing import Optional


log = logging.getLogger(__name__)


class WindowCaptureError(RuntimeError):
    pass


class WindowVideoCapture:
    """Обёртка вокруг windows-capture для захвата конкретного окна."""

    def __init__(
        self,
        *,
        hwnd: Optional[int] = None,
        window_name: Optional[str] = None,
        cursor: bool = True,
        draw_border: bool = False,
        frame_queue_max: int = 2,
    ) -> None:
        if sys.platform != "win32":
            raise WindowCaptureError("windows-capture доступен только на Windows.")
        if hwnd is None and not window_name:
            raise WindowCaptureError(
                "Нужен hwnd или window_name для целевого окна."
            )

        self.hwnd = hwnd
        self.window_name = window_name
        self.cursor = bool(cursor)
        self.draw_border = bool(draw_border)

        # bounded deque — frame producer пишет, encoder читает
        self.frames: deque = deque(maxlen=frame_queue_max)
        self._frames_lock = threading.Lock()
        self._frame_event = threading.Event()

        self._capture = None
        self._control = None
        self._closed_evt = threading.Event()

        # размеры станут известны на первом кадре
        self.width: int = 0
        self.height: int = 0

    def start(self) -> None:
        try:
            from windows_capture import WindowsCapture, Frame, InternalCaptureControl
        except ImportError as exc:
            raise WindowCaptureError(
                "windows-capture не установлен. Установите: pip install windows-capture"
            ) from exc

        kwargs = {
            "cursor_capture": self.cursor,
            "draw_border": self.draw_border,
        }
        if self.hwnd is not None:
            kwargs["window_hwnd"] = int(self.hwnd)
        else:
            kwargs["window_name"] = self.window_name

        try:
            self._capture = WindowsCapture(**kwargs)
        except Exception as exc:
            raise WindowCaptureError(
                f"WindowsCapture init failed: {exc}"
            ) from exc

        @self._capture.event
        def on_frame_arrived(frame, control) -> None:    # noqa: ANN001
            try:
                # frame.frame_buffer — numpy ndarray BGRA, shape (H, W, 4)
                buf = frame.frame_buffer
                if self.width == 0:
                    self.height, self.width = int(frame.height), int(frame.width)
                # копия — buffer переиспользуется библиотекой
                with self._frames_lock:
                    self.frames.append((buf.copy(), int(frame.timespan)))
                self._frame_event.set()
            except Exception:
                log.exception("on_frame_arrived failed")

        @self._capture.event
        def on_closed() -> None:
            log.info("WindowVideoCapture: окно закрыто.")
            self._closed_evt.set()

        try:
            self._control = self._capture.start_free_threaded()
        except Exception as exc:
            raise WindowCaptureError(
                f"WindowsCapture.start_free_threaded failed: {exc}"
            ) from exc
        log.info("WindowVideoCapture запущен (hwnd=%s, name=%r)", self.hwnd, self.window_name)

    def stop(self) -> None:
        if self._control is not None:
            try:
                self._control.stop()
            except Exception:
                log.exception("WindowsCapture stop failed")
            self._control = None
        self._capture = None
        self._frame_event.set()        # разбудить ожидающих

    @property
    def closed(self) -> bool:
        return self._closed_evt.is_set()

    def get_frame(self, timeout: float = 0.5):
        """Забрать самый свежий кадр (старые дропаются deque-maxlen).
        Возвращает (numpy_bgra, timespan_100ns) или None при таймауте."""
        deadline_event = self._frame_event
        if not deadline_event.wait(timeout=timeout):
            return None
        with self._frames_lock:
            if not self.frames:
                self._frame_event.clear()
                return None
            buf, ts = self.frames[-1]    # самый свежий
            self.frames.clear()
            self._frame_event.clear()
        return buf, ts
