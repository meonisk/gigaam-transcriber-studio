"""Простое Tkinter-окно для live-режима.

Возможности:
  • Переключатель Audio process / Window
  • Список процессов / окон с обновлением
  • Start / Stop запись (LiveSession под капотом)
  • Live-транскрипт (дописывается по мере распознавания)
  • RMS-bar + индикатор речь/тишина
  • Счётчики сегментов / транскрипций / очереди
  • Кнопка «Открыть папку сессии»

Только Windows: ловит pycaw/pywin32 при старте и показывает понятную ошибку
если их нет.
"""

from __future__ import annotations

import logging
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Callable, Dict, List, Optional


log = logging.getLogger(__name__)


# ── App ─────────────────────────────────────────────────────────────────────


class LiveGUI:
    """Простое окно: выбираешь источник → Start → видишь транскрипт."""

    POLL_MS = 250            # интервал обновления snapshot
    REFRESH_MS = 3000        # автообновление списка процессов/окон

    def __init__(self, config_path: str = "config.yaml") -> None:
        from gigaam_transcriber.config.manager import ConfigManager

        self.cfg = ConfigManager(config_path)
        # Активные сессии. Список пустой — записи нет; иначе содержит 1+ сессий
        # (multi-source — Ctrl/Shift-клик в Treeview даёт несколько строк).
        self._sessions: List = []
        self._sessions_lock = threading.Lock()

        # Преподгруженный Transcriber. Грузится в фоне сразу после открытия
        # окна — чтобы при первом Start не было паузы на инициализацию ONNX.
        self._transcriber = None
        self._transcriber_lock = threading.Lock()
        self._transcriber_error: Optional[str] = None

        # очередь обновлений из worker-потоков → main loop tk
        self._tx_queue: "queue.Queue[Dict]" = queue.Queue()

        self.root = tk.Tk()
        self.root.title("GigaAM Live")
        self.root.geometry("780x620")
        self.root.minsize(640, 540)

        self._build_ui()
        self._refresh_list()
        # автообновление списка пока не идёт запись
        self.root.after(self.REFRESH_MS, self._auto_refresh_tick)
        # poll snapshot
        self.root.after(self.POLL_MS, self._snapshot_tick)
        # обработка close
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        # фоновая преподгрузка модели
        self._start_model_preload()

    # ── UI build ─────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        pad = {"padx": 8, "pady": 4}

        # Top row 1: model picker
        from gigaam_transcriber.config.catalog import (
            asr_versions, MODEL_INFO, is_cached,
        )

        model_row = ttk.Frame(self.root)
        model_row.pack(fill="x", **pad)
        ttk.Label(model_row, text="Модель:").pack(side="left", padx=(0, 6))

        current_version = str(self.cfg.get("model.version", "v3_e2e_rnnt"))
        versions = asr_versions()
        if current_version not in versions:
            current_version = versions[0] if versions else "v3_e2e_rnnt"

        def _label(v: str) -> str:
            m = MODEL_INFO.get(v)
            badge = " [✓ кэш]" if is_cached(v) else ""
            desc = m.description if m else ""
            return f"{v} — {desc}{badge}"

        self._model_label_to_version: Dict[str, str] = {
            _label(v): v for v in versions
        }
        self._model_version_to_label: Dict[str, str] = {
            v: lbl for lbl, v in self._model_label_to_version.items()
        }
        self.model_var = tk.StringVar(value=self._model_version_to_label[current_version])
        self.model_combo = ttk.Combobox(
            model_row,
            textvariable=self.model_var,
            values=list(self._model_label_to_version.keys()),
            state="readonly",
            width=60,
        )
        self.model_combo.pack(side="left", fill="x", expand=True, padx=4)
        self.model_combo.bind("<<ComboboxSelected>>", self._on_model_changed)

        # Top row 2: source toggle
        top = ttk.Frame(self.root)
        top.pack(fill="x", **pad)

        ttk.Label(top, text="Источник:").pack(side="left", padx=(0, 6))
        self.source_var = tk.StringVar(value="audio")
        ttk.Radiobutton(
            top, text="🎙 Аудио процесса", variable=self.source_var,
            value="audio", command=self._on_source_changed,
        ).pack(side="left", padx=4)
        ttk.Radiobutton(
            top, text="🖼 Окно (видео+аудио)", variable=self.source_var,
            value="window", command=self._on_source_changed,
        ).pack(side="left", padx=4)

        ttk.Button(top, text="↻ Обновить", command=self._refresh_list).pack(
            side="right"
        )

        # Middle: list (Treeview)
        list_frame = ttk.LabelFrame(
            self.root,
            text="Выберите источник (Ctrl/Shift — выбрать несколько для параллельной записи)",
        )
        list_frame.pack(fill="both", expand=True, **pad)

        cols = ("col1", "col2", "col3")
        self.tree = ttk.Treeview(
            list_frame, columns=cols, show="headings", height=8, selectmode="extended",
        )
        self.tree.pack(side="left", fill="both", expand=True, padx=4, pady=4)
        scroll = ttk.Scrollbar(list_frame, orient="vertical", command=self.tree.yview)
        scroll.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.bind("<Double-1>", lambda _e: self._on_start())
        self._setup_columns_for_audio()

        # Status row
        status = ttk.Frame(self.root)
        status.pack(fill="x", **pad)
        self.status_var = tk.StringVar(value="idle")
        self.time_var = tk.StringVar(value="00:00.0")
        self.counts_var = tk.StringVar(value="сегменты: 0   ASR: 0   очередь: 0")
        ttk.Label(status, textvariable=self.status_var, foreground="#0a7").pack(side="left")
        ttk.Label(status, text="   время:").pack(side="left")
        ttk.Label(status, textvariable=self.time_var, font=("Consolas", 10)).pack(side="left")
        ttk.Label(status, textvariable=self.counts_var).pack(side="right")

        # RMS bar
        rms = ttk.Frame(self.root)
        rms.pack(fill="x", **pad)
        ttk.Label(rms, text="Уровень:").pack(side="left", padx=(0, 6))
        self.rms_canvas = tk.Canvas(rms, height=14, background="#1a1a1a", bd=0,
                                    highlightthickness=1, highlightbackground="#444")
        self.rms_canvas.pack(side="left", fill="x", expand=True)
        self._rms_rect_id: Optional[int] = None
        self.vad_var = tk.StringVar(value="◌ тишина")
        ttk.Label(rms, textvariable=self.vad_var, width=12).pack(side="right")

        # Transcript
        tr_frame = ttk.LabelFrame(self.root, text="Транскрипт")
        tr_frame.pack(fill="both", expand=True, **pad)
        self.tx_text = tk.Text(tr_frame, height=10, wrap="word", font=("Segoe UI", 10))
        self.tx_text.pack(side="left", fill="both", expand=True, padx=4, pady=4)
        self.tx_text.configure(state="disabled")
        tr_scroll = ttk.Scrollbar(tr_frame, orient="vertical", command=self.tx_text.yview)
        tr_scroll.pack(side="right", fill="y")
        self.tx_text.configure(yscrollcommand=tr_scroll.set)

        # Bottom: buttons
        bottom = ttk.Frame(self.root)
        bottom.pack(fill="x", **pad)
        self.btn_start = ttk.Button(bottom, text="▶ Старт", command=self._on_start)
        self.btn_start.pack(side="left", padx=4)
        self.btn_stop = ttk.Button(bottom, text="■ Стоп", command=self._on_stop, state="disabled")
        self.btn_stop.pack(side="left", padx=4)
        self.btn_open = ttk.Button(bottom, text="📁 Открыть папку", command=self._on_open_folder, state="disabled")
        self.btn_open.pack(side="right", padx=4)
        self.session_var = tk.StringVar(value="")
        ttk.Label(bottom, textvariable=self.session_var, foreground="#888").pack(side="right", padx=8)

        # Persist last session dirs for «Открыть папку» (при multi — открываем первую).
        self._last_session_dirs: List[Path] = []

    def _setup_columns_for_audio(self) -> None:
        self.tree.heading("col1", text="PID", anchor="e")
        self.tree.heading("col2", text="Процесс")
        self.tree.heading("col3", text="Активна")
        self.tree.column("col1", width=80, anchor="e")
        self.tree.column("col2", width=300, anchor="w")
        self.tree.column("col3", width=80, anchor="center")

    def _setup_columns_for_window(self) -> None:
        self.tree.heading("col1", text="HWND", anchor="e")
        self.tree.heading("col2", text="Заголовок")
        self.tree.heading("col3", text="Размер")
        self.tree.column("col1", width=100, anchor="e")
        self.tree.column("col2", width=380, anchor="w")
        self.tree.column("col3", width=100, anchor="center")

    # ── List refresh ─────────────────────────────────────────────────────

    def _on_source_changed(self) -> None:
        if self.source_var.get() == "audio":
            self._setup_columns_for_audio()
        else:
            self._setup_columns_for_window()
        self._refresh_list()

    def _refresh_list(self) -> None:
        self.tree.delete(*self.tree.get_children())
        if self.source_var.get() == "audio":
            try:
                from gigaam_transcriber.live.pickers import list_audio_processes
                procs = list_audio_processes()
            except Exception as exc:
                self._set_status(f"Ошибка списка: {exc}", error=True)
                return
            for p in procs:
                marker = "▶" if p.is_active else "◌"
                self.tree.insert(
                    "", "end",
                    values=(p.pid, f"{p.name}", marker),
                    tags=("active" if p.is_active else "idle",),
                )
        else:
            try:
                from gigaam_transcriber.live.pickers import list_capture_windows
                wins = list_capture_windows()
            except Exception as exc:
                self._set_status(f"Ошибка списка: {exc}", error=True)
                return
            for w in wins:
                self.tree.insert(
                    "", "end",
                    values=(w.hwnd, w.title, f"{w.width}×{w.height}"),
                )
        # подсветим первую активную, если она есть
        children = self.tree.get_children()
        if children:
            for c in children:
                if "active" in self.tree.item(c, "tags"):
                    self.tree.selection_set(c)
                    self.tree.see(c)
                    return
            self.tree.selection_set(children[0])
            self.tree.see(children[0])

    def _auto_refresh_tick(self) -> None:
        # обновляем список только если запись не идёт
        if not self._sessions:
            self._refresh_list()
        self.root.after(self.REFRESH_MS, self._auto_refresh_tick)

    # ── Model preload ────────────────────────────────────────────────────

    def _start_model_preload(self) -> None:
        version = self.cfg.get("model.version", "v3_e2e_rnnt")
        self._set_status(f"загружаю модель {version}…")
        self.btn_start.configure(state="disabled")
        # На время преподгрузки блокируем смену модели — иначе словим гонку
        # на двух одновременных загрузках ONNX/PyTorch.
        if hasattr(self, "model_combo"):
            self.model_combo.configure(state="disabled")
        # снимем «старого» преподгруженного, чтобы _on_start не подсунул в
        # сессию модель прошлой версии.
        with self._transcriber_lock:
            self._transcriber = None
            self._transcriber_error = None

        target_version = version

        def _worker() -> None:
            from gigaam_transcriber.ui._helpers import preload_transcriber
            try:
                tr = preload_transcriber(self.cfg)
            except Exception as exc:
                log.exception("preload failed")
                err_msg = str(exc)
                tr = None
            else:
                err_msg = None

            def _finish() -> None:
                # Пользователь мог переключить модель пока мы грузили — тогда
                # этот результат уже неактуален, отбрасываем.
                if str(self.cfg.get("model.version", "")) != target_version:
                    log.info(
                        "preload устарел: загружали %s, текущая %s — скип",
                        target_version, self.cfg.get("model.version"),
                    )
                    return
                with self._transcriber_lock:
                    self._transcriber = tr
                    self._transcriber_error = err_msg
                if hasattr(self, "model_combo"):
                    self.model_combo.configure(state="readonly")
                if err_msg:
                    self._set_status(f"модель не загрузилась: {err_msg}", error=True)
                    # Старт всё равно разрешаем — сессия попробует загрузить сама
                    self.btn_start.configure(state="normal")
                else:
                    self._set_status(f"модель {target_version} готова — можно записывать")
                    self.btn_start.configure(state="normal")

            self.root.after(0, _finish)

        threading.Thread(target=_worker, name="model-preload", daemon=True).start()

    def _on_model_changed(self, _evt=None) -> None:
        """Пользователь выбрал другую модель в Combobox."""
        if self._sessions:
            messagebox.showinfo(
                "Live", "Идёт запись — сменить модель можно после остановки.",
            )
            # откат UI к фактически активной модели
            cur = str(self.cfg.get("model.version", ""))
            if cur in self._model_version_to_label:
                self.model_var.set(self._model_version_to_label[cur])
            return
        label = self.model_var.get()
        new_version = self._model_label_to_version.get(label)
        if not new_version:
            return
        cur_version = str(self.cfg.get("model.version", ""))
        if new_version == cur_version and self._transcriber is not None:
            return
        log.info("Смена модели: %s → %s", cur_version, new_version)
        self.cfg.set("model.version", new_version)
        # снимем ссылку на старую модель — gc освободит ONNX-сессии до того
        # как новый загрузчик займёт VRAM (важно для CUDA).
        self._unload_transcriber()
        self._start_model_preload()

    def _unload_transcriber(self) -> None:
        """Освободить ресурсы модели (вызывается при выходе из GUI)."""
        with self._transcriber_lock:
            tr = self._transcriber
            self._transcriber = None
        if tr is None:
            return
        # Transcriber сам не имеет close(); рассчитываем что drop ссылки
        # освободит ONNX session / torch tensors. Дополнительно — gc.
        try:
            import gc
            del tr
            gc.collect()
        except Exception:
            pass

    # ── Start / Stop ─────────────────────────────────────────────────────

    def _selected_rows(self) -> List[tuple]:
        return [self.tree.item(s, "values") for s in self.tree.selection()]

    def _on_start(self) -> None:
        if self._sessions:
            return
        rows = self._selected_rows()
        if not rows:
            messagebox.showwarning("Live", "Сначала выбери строку в списке.")
            return
        try:
            from gigaam_transcriber.live.session import LiveSession
        except Exception as exc:
            messagebox.showerror("Live", f"Live-модуль не подгружается: {exc}")
            return

        with self._transcriber_lock:
            preloaded = self._transcriber

        # При multi-source оборачиваем модель в потокобезопасный прокси —
        # PyTorch-инференс/наш ONNX-вызов не предполагают конкурентного
        # дёргания, и параллельные TranscribeWorker'ы запросто порушат
        # внутреннее состояние.
        shared_transcriber = preloaded
        if preloaded is not None and len(rows) > 1:
            from gigaam_transcriber.live.multi_runner import ThreadSafeTranscriber
            shared_transcriber = ThreadSafeTranscriber(preloaded)

        # Подготовим источники → (label, factory) ─ резолвим окна один раз,
        # чтобы не дёргать EnumWindows в цикле и не споткнуться на исчезнувшем
        # окне посреди старта.
        windows_lookup = None
        is_window = self.source_var.get() == "window"
        if is_window:
            from gigaam_transcriber.live.pickers import list_capture_windows
            windows_lookup = {w.hwnd: w for w in list_capture_windows()}

        # Для multi-window: окна одного браузера/мессенджера делят один
        # аудиосервис → нельзя поднимать ProcessAudioCapture несколько раз
        # на тот же PID (либо краш, либо одинаковый звук в обеих записях).
        # Помечаем with_audio=True только первой сессии каждого PID.
        with_audio_flags: List[bool] = [True] * len(rows)
        muted_count = 0
        if is_window and len(rows) > 1:
            seen_pids = set()
            for i, row in enumerate(rows):
                hwnd = int(row[0])
                w = windows_lookup.get(hwnd) if windows_lookup else None
                pid = w.pid if w else None
                if pid is None:
                    continue
                if pid in seen_pids:
                    with_audio_flags[i] = False
                    muted_count += 1
                else:
                    seen_pids.add(pid)
            if muted_count:
                messagebox.showinfo(
                    "Live",
                    f"Выбрано {len(rows)} окон, но {muted_count} из них "
                    "разделяют один аудио-источник (общий процесс — например, "
                    "вкладки одного браузера). Эти сессии запишутся БЕЗ "
                    "аудио (только видео), чтобы не дублировать звук и не "
                    "словить краш захвата.",
                )

        sessions: List = []
        try:
            for row, with_audio in zip(rows, with_audio_flags):
                if self.source_var.get() == "audio":
                    pid = int(row[0])
                    label = str(row[1])
                    sess = LiveSession.create_audio(
                        cfg=self.cfg, pid=pid, source_label=label,
                        on_segment_done=self._make_segment_callback(label),
                        transcriber=shared_transcriber,
                    )
                else:
                    hwnd = int(row[0])
                    win = windows_lookup.get(hwnd) if windows_lookup else None
                    if win is None:
                        messagebox.showwarning(
                            "Live", f"Окно HWND={hwnd} исчезло — обнови список.",
                        )
                        # откатим уже стартовавшие
                        for s in sessions:
                            try:
                                s.stop()
                            except Exception:
                                pass
                        return
                    label = win.title
                    sess = LiveSession.create_window(
                        cfg=self.cfg, hwnd=win.hwnd, pid=win.pid, title=win.title,
                        on_segment_done=self._make_segment_callback(label),
                        transcriber=shared_transcriber,
                        with_audio=with_audio,
                    )
                sess.start()
                sessions.append(sess)
        except Exception as exc:
            log.exception("LiveSession start failed")
            # откат: всё что успели поднять — стопаем
            for s in sessions:
                try:
                    s.stop()
                except Exception:
                    pass
            messagebox.showerror("Live", f"Старт не удался:\n{exc}")
            return

        with self._sessions_lock:
            self._sessions = sessions
        self._last_session_dirs = [Path(s.session_dir) for s in sessions]
        if len(sessions) == 1:
            self.session_var.set(str(sessions[0].session_dir.name))
        else:
            self.session_var.set(f"{len(sessions)} сессий")
        self._clear_transcript()
        self.btn_start.configure(state="disabled")
        self.btn_stop.configure(state="normal")
        self.btn_open.configure(state="disabled")
        self._set_status(
            "recording" if len(sessions) == 1
            else f"recording ×{len(sessions)} (модель общая)"
        )

    def _on_stop(self) -> None:
        with self._sessions_lock:
            sessions = list(self._sessions)
            self._sessions = []
        if not sessions:
            return
        self.btn_stop.configure(state="disabled")
        self._set_status("stopping…")

        # stop в фоне — может занять секунды (дотранскрибирует, муксует видео).
        # Сессии стопаем параллельно: каждая в своём треде ждёт окончания
        # своих consumer/worker; финальный join — главным тредом-«стопером».
        def _worker():
            errors: List[str] = []
            outs: List[Optional[Path]] = [None] * len(sessions)

            def _stop_one(idx: int, s) -> None:
                try:
                    outs[idx] = Path(s.stop())
                except Exception as exc:
                    log.exception("LiveSession stop failed")
                    errors.append(str(exc))

            threads = [
                threading.Thread(
                    target=_stop_one, args=(i, s), name=f"live-stop-{i}", daemon=False,
                )
                for i, s in enumerate(sessions)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            def _finish():
                self.btn_start.configure(state="normal")
                self.btn_open.configure(state="normal")
                if errors:
                    self._set_status(
                        f"остановлено с ошибками: {'; '.join(errors[:2])}",
                        error=True,
                    )
                else:
                    self._set_status("готово")
                non_none = [p for p in outs if p is not None]
                if non_none:
                    self._last_session_dirs = non_none
                    if len(non_none) == 1:
                        self.session_var.set(str(non_none[0].name))
                    else:
                        self.session_var.set(f"{len(non_none)} сессий")

            self.root.after(0, _finish)

        threading.Thread(target=_worker, name="live-stop-coord", daemon=True).start()

    def _on_open_folder(self) -> None:
        from gigaam_transcriber.live.session import open_in_explorer
        # Открываем первую существующую папку — иначе при multi-source
        # система выплюнет несколько окон Проводника одновременно.
        for d in self._last_session_dirs:
            if d.exists():
                open_in_explorer(d)
                return

    def _on_close(self) -> None:
        if self._sessions:
            if not messagebox.askyesno(
                "Live", "Идёт запись. Остановить и выйти?"
            ):
                return
            self._on_stop()
            # подождём в неблокирующем режиме — закроем когда все сессии завершатся
            self.root.after(500, self._wait_close)
            return
        self._unload_transcriber()
        self.root.destroy()

    def _wait_close(self) -> None:
        if not self._sessions:
            self._unload_transcriber()
            self.root.destroy()
        else:
            self.root.after(500, self._wait_close)

    # ── Segment callback (worker thread) ─────────────────────────────────

    def _make_segment_callback(self, source_label: str) -> Callable[[Dict], None]:
        """Создать per-source callback: вешает label на запись и кладёт в queue."""
        def _cb(record: Dict) -> None:
            try:
                tagged = dict(record)
                tagged["_source_label"] = source_label
                self._tx_queue.put_nowait(tagged)
            except Exception:
                pass
        return _cb

    # ── Periodic ticks ───────────────────────────────────────────────────

    def _snapshot_tick(self) -> None:
        # 1. обновляем UI из snapshot
        with self._sessions_lock:
            sessions = list(self._sessions)
        snaps = []
        for s in sessions:
            try:
                snaps.append(s.snapshot())
            except Exception:
                pass
        if snaps:
            self._apply_snapshot_aggregate(snaps)

        # 2. дописываем готовые сегменты
        try:
            while True:
                rec = self._tx_queue.get_nowait()
                self._append_transcript(rec)
        except queue.Empty:
            pass

        self.root.after(self.POLL_MS, self._snapshot_tick)

    def _apply_snapshot_aggregate(self, snaps: List) -> None:
        # длительность: max — у параллельных сессий стартовали ~одновременно;
        # сегменты/ASR/очередь: суммы; RMS — max; speech — OR.
        duration = max((s.duration_sec for s in snaps), default=0.0)
        seg_emit = sum(s.segments_emitted for s in snaps)
        seg_done = sum(s.segments_transcribed for s in snaps)
        queued = sum(s.queued for s in snaps)
        rms = max((s.rms for s in snaps), default=0.0)
        speech = any(s.is_speech for s in snaps)

        self.time_var.set(_fmt_duration(duration))
        if len(snaps) == 1:
            self.counts_var.set(
                f"сегменты: {seg_emit}   ASR: {seg_done}   очередь: {queued}"
            )
        else:
            self.counts_var.set(
                f"сегм. Σ: {seg_emit}   ASR Σ: {seg_done}   очередь Σ: {queued}   "
                f"({len(snaps)} сессий)"
            )
        self._draw_rms(float(rms))
        self.vad_var.set("▶ речь" if speech else "◌ тишина")

        first_err = next((s.error for s in snaps if s.error), "")
        if first_err:
            self._set_status(f"ошибка: {first_err}", error=True)
            return
        states = {s.state for s in snaps}
        if len(states) == 1:
            self._set_status(next(iter(states)))
        else:
            self._set_status(", ".join(sorted(states)))

    def _draw_rms(self, rms: float) -> None:
        c = self.rms_canvas
        w = max(1, int(c.winfo_width()))
        h = max(1, int(c.winfo_height()))
        rms = max(0.0, min(1.0, rms))
        fill_w = int(w * rms)
        c.delete("rms")
        if fill_w > 0:
            color = "#0a7" if rms < 0.7 else "#fa5"
            c.create_rectangle(0, 0, fill_w, h, fill=color, width=0, tags="rms")

    def _set_status(self, text: str, *, error: bool = False) -> None:
        self.status_var.set(text)

    # ── Transcript helpers ───────────────────────────────────────────────

    def _clear_transcript(self) -> None:
        self.tx_text.configure(state="normal")
        self.tx_text.delete("1.0", "end")
        self.tx_text.configure(state="disabled")

    def _append_transcript(self, record: Dict) -> None:
        text = record.get("text", "")
        if not text:
            return
        ts = record.get("start_fmt", "")
        src = str(record.get("_source_label", ""))
        # При multi-source префикс источника — иначе невозможно понять
        # из какого окна/процесса пришёл сегмент. При single-source метку
        # не печатаем чтобы не засорять.
        if src and len(self._last_session_dirs) > 1:
            short = src if len(src) <= 24 else src[:23] + "…"
            line = f"[{short} {ts}] {text}\n"
        else:
            line = f"[{ts}] {text}\n"
        self.tx_text.configure(state="normal")
        self.tx_text.insert("end", line)
        self.tx_text.see("end")
        self.tx_text.configure(state="disabled")

    # ── Run ──────────────────────────────────────────────────────────────

    def run(self) -> None:
        self.root.mainloop()


def _fmt_duration(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    m, s = divmod(seconds, 60)
    return f"{int(m):02d}:{s:04.1f}"


def main(config_path: str = "config.yaml") -> None:
    if sys.platform != "win32":
        print("Live GUI работает только на Windows.", file=sys.stderr)
        raise SystemExit(1)
    LiveGUI(config_path=config_path).run()


if __name__ == "__main__":
    main()
