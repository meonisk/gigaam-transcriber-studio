"""
GigaAM model wrapper: load / transcribe / save results / ONNX export.

Key points:
- GigaAM PyTorch weights are cached internally by the library (HF Hub). We don't torch.save/torch.load models.
- model.transcribe(audio_path: str) returns a string (not a list).
- ONNX models are stored per-version to avoid mixing files:
    <onnx_base_dir>/<version>/*.onnx
  Example: ./models/onnx/v3_ctc/...

Config expected (dict):
  config["model"]:
    version: str (e.g. "v3_ctc")
    dir: str (kept for symmetry; mostly unused for PyTorch caching)
    device: "auto" | "cpu" | "cuda"
    use_onnx: bool
    onnx_dir: str (base dir, e.g. "./models/onnx")
  config["output"]:
    save_json: bool
    save_txt: bool
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


class TranscriberError(Exception):
    pass


@contextlib.contextmanager
def _suppress_stdio():
    """Временно перенаправить stdout/stderr в /dev/null.

    gigaam.onnx_utils печатает «filtered by duration», tqdm, и т.п. через
    обычный print — без logger'а. Чтобы не флудить наш аккуратный progress
    bar/лог, оборачиваем вызовы в этот контекст.
    """
    devnull = open(os.devnull, "w", encoding="utf-8")
    old_out, old_err = sys.stdout, sys.stderr
    try:
        sys.stdout = devnull
        sys.stderr = devnull
        yield
    finally:
        sys.stdout = old_out
        sys.stderr = old_err
        devnull.close()


class Transcriber:
    def __init__(self, config: dict) -> None:
        if "model" not in config:
            raise TranscriberError("Missing config section: model")
        if "output" not in config:
            raise TranscriberError("Missing config section: output")

        model_cfg = config["model"]
        out_cfg = config["output"]

        self.version: str = str(model_cfg.get("version", "v3_ctc"))
        self.model_dir: Path = Path(model_cfg.get("dir", "./models")).expanduser().resolve()

        self.device_cfg: str = str(model_cfg.get("device", "auto"))
        # Backend selection: "auto" | "torch" | "onnx".
        # Legacy `use_onnx: true|false` still honoured if backend not set.
        backend = str(model_cfg.get("backend", "")).lower()
        if not backend:
            backend = "onnx" if bool(model_cfg.get("use_onnx", False)) else "torch"
        if backend not in ("auto", "torch", "onnx"):
            raise TranscriberError(
                f"Invalid backend: {backend!r} (use 'auto' | 'torch' | 'onnx')"
            )
        self.backend: str = backend
        self.use_onnx: bool = backend in ("onnx", "auto")

        # Base directory, actual per-version directory is onnx_dir = base/version
        self.onnx_base_dir: Path = Path(model_cfg.get("onnx_dir", "./models/onnx")).expanduser().resolve()

        self.save_json: bool = bool(out_cfg.get("save_json", True))
        self.save_txt: bool = bool(out_cfg.get("save_txt", True))

        # Runtime state
        self.model: Any = None
        self.onnx_sessions: Any = None
        self.onnx_model_cfg: Any = None

    @property
    def onnx_dir(self) -> Path:
        """Directory containing ONNX files for the current model version."""
        return (self.onnx_base_dir / self.version).expanduser().resolve()

    # --- Device resolution --------------------------------------------------
    def _resolve_device(self) -> str:
        if self.device_cfg == "auto":
            try:
                import torch  # optional
                return "cuda" if torch.cuda.is_available() else "cpu"
            except Exception:
                return "cpu"
        return self.device_cfg

    # --- Setup / load -------------------------------------------------------
    def setup(self) -> None:
        """Load ONNX or PyTorch model according to *self.backend*.

        backend == "onnx"  → require valid ONNX artifacts; raise if missing/broken.
        backend == "torch" → always load PyTorch.
        backend == "auto"  → try ONNX, fall back to PyTorch on missing OR invalid.
        """
        if self.backend in ("onnx", "auto"):
            onnx_files = (
                sorted(self.onnx_dir.glob("*.onnx"))
                if self.onnx_dir.exists()
                else []
            )
            if onnx_files:
                load_err = self._try_load_onnx(onnx_files)
                if load_err is None:
                    return  # ONNX loaded successfully
                # ONNX present but broken
                if self.backend == "onnx":
                    raise TranscriberError(
                        f"ONNX-файлы для {self.version} битые: {load_err}\n"
                        f"Папка: {self.onnx_dir}\n"
                        f"Что делать:\n"
                        f"  1) удалить старый экспорт: rmdir/s {self.onnx_dir}\n"
                        f"  2) переэкспортировать:    python main.py export-onnx {self.version}\n"
                        f"  3) либо перейти на PyTorch: --backend torch"
                    )
                # backend == "auto" → fallback на PyTorch с понятным предупреждением
                print(
                    f"  ⚠ ONNX в {self.onnx_dir} битые ({load_err}). "
                    f"Откатываюсь на PyTorch. "
                    f"Удалите эту папку и сделайте `export-onnx {self.version}`, "
                    f"чтобы вернуть ускорение."
                )
            else:
                if self.backend == "onnx":
                    raise TranscriberError(
                        f"backend=onnx but no .onnx files found in {self.onnx_dir}.\n"
                        f"Run:  python main.py export-onnx {self.version}"
                    )
                # backend == "auto" — silent fallback with a tip
                print(
                    f"  (no ONNX in {self.onnx_dir} — using PyTorch. "
                    f"Tip: `export-onnx {self.version}` for faster inference.)"
                )

        # PyTorch path (library caches weights internally)
        import gigaam

        # Убирает ffmpeg-процесс (и мигающее консольное окно) на каждый сегмент.
        from gigaam_transcriber.core.gigaam_audio import install as install_audio_reader

        install_audio_reader()

        device = self._resolve_device()
        print(f"Loading PyTorch GigaAM: version={self.version} device={device}")
        self.model_dir.mkdir(parents=True, exist_ok=True)
        try:
            self.model = gigaam.load_model(
                self.version, device=device, download_root=str(self.model_dir)
            )
        except AssertionError as exc:
            # GigaAM writes directly to the final .ckpt path.  If the first
            # download is interrupted, the partial file remains there and all
            # following launches fail its checksum without retrying.  Remove
            # only that verified-corrupt checkpoint and download it once more.
            if "Model checksum failed" not in str(exc):
                raise
            corrupt_checkpoint = self.model_dir / f"{self.version}.ckpt"
            try:
                corrupt_checkpoint.unlink(missing_ok=True)
            except OSError as remove_exc:
                raise TranscriberError(
                    f"Повреждена модель {corrupt_checkpoint}, но удалить её "
                    f"автоматически не удалось: {remove_exc}"
                ) from exc
            self.model = gigaam.load_model(
                self.version, device=device, download_root=str(self.model_dir)
            )
        print("  PyTorch model ready")

    def _try_load_onnx(self, onnx_files) -> Optional[str]:
        """Попытаться загрузить ONNX-сессии. Возвращает строку ошибки или None при успехе.

        Битый decoder.onnx (например, "Duplicate definition of name (h)")
        ловится здесь и возвращает текст ошибки наружу — `setup` решает,
        падать или откатиться на PyTorch.
        """
        from gigaam.onnx_utils import load_onnx

        try:
            print(f"Loading ONNX: version={self.version} dir={self.onnx_dir}")
            self.onnx_sessions, self.onnx_model_cfg = load_onnx(
                str(self.onnx_dir), self.version
            )
            print(f"  ONNX ready | files={len(onnx_files)}")
            return None
        except Exception as exc:                                            # pragma: no cover
            self.onnx_sessions = None
            self.onnx_model_cfg = None
            return str(exc).splitlines()[0][:200]

    # --- Transcription ------------------------------------------------------
    @staticmethod
    def _read_wav_as_array(path: Path | str):
        """Прочитать WAV в float32 numpy (mono, 16 kHz). Через soundfile, без torchaudio."""
        import numpy as np
        import soundfile as sf

        wav, sr = sf.read(str(path), dtype="float32", always_2d=False)
        if wav.ndim > 1:
            wav = np.mean(wav, axis=1)
        if sr != 16000:
            from scipy.signal import resample_poly                          # type: ignore
            wav = resample_poly(wav, 16000, sr).astype(np.float32)
        return wav

    def transcribe(self, audio_path: Path | str) -> str:
        """Транскрибировать один файл (для совместимости со старым кодом)."""
        return self.transcribe_batch([audio_path])[0]

    def transcribe_batch(
        self,
        audio_paths: List[Path | str],
        *,
        batch_size: int = 16,
    ) -> List[str]:
        """Транскрибировать список файлов одним вызовом ONNX (или поштучно для PyTorch).

        ONNX-путь: читаем все WAV в numpy через soundfile (минуя torchaudio →
        torchcodec, который на Windows ломается без FFmpeg full-shared DLL),
        и шлём батчем в `gigaam.onnx_utils.infer_onnx`. На батче из 16
        сегментов это в ~10-20 раз быстрее, чем 16 одиночных вызовов:
        ORT прогоняет encoder одной матрицей, RNN-T декодер тоже батчится.

        PyTorch-путь: модель GigaAM API per-file, поэтому здесь честно
        итерируемся, но сообщения gigaam'а глушим, чтобы не флудить лог.
        """
        if not audio_paths:
            return []

        if self.onnx_sessions is not None:
            from gigaam.onnx_utils import infer_onnx

            wavs = [self._read_wav_as_array(p) for p in audio_paths]
            # gigaam внутри AudioDataset.__init__ печатает "filtered by duration"
            # — заглушаем stdout/stderr на время вызова.
            with _suppress_stdio():
                result = infer_onnx(
                    wavs,
                    self.onnx_model_cfg,
                    self.onnx_sessions,
                    batch_size=batch_size,
                    progress=False,
                )
            if isinstance(result, list):
                return [str(t) for t in result]
            return [str(result)]

        if self.model is None:
            raise TranscriberError("Model not loaded. Call setup() first.")

        out: List[str] = []
        for p in audio_paths:
            try:
                with _suppress_stdio():
                    tr_out = self.model.transcribe(str(p))
                text = getattr(tr_out, "text", tr_out) if not isinstance(tr_out, str) else tr_out
            except ValueError as exc:
                # GigaAM short-form rejects even a tiny amount above 25 s.
                # Padding/rounding can push an otherwise valid VAD segment over
                # that boundary, so transparently use its built-in long-form
                # splitter instead of failing the whole input file.
                if "Too long wav file" not in str(exc):
                    raise
                # Do not call GigaAM.transcribe_longform here: it imports the
                # heavyweight optional pyannote stack.  A portable build can
                # safely split this already-small WAV into <= 24 s pieces.
                import soundfile as sf

                wav, sample_rate = sf.read(str(p), dtype="float32", always_2d=False)
                max_samples = 24 * int(sample_rate)
                part_texts: List[str] = []
                with tempfile.TemporaryDirectory(dir=str(Path(p).parent)) as tmp_dir:
                    for part_no, start in enumerate(range(0, len(wav), max_samples)):
                        part_path = Path(tmp_dir) / f"part_{part_no:03d}.wav"
                        sf.write(str(part_path), wav[start:start + max_samples], sample_rate, subtype="PCM_16")
                        with _suppress_stdio():
                            part_out = self.model.transcribe(str(part_path))
                        part_text = (
                            getattr(part_out, "text", part_out)
                            if not isinstance(part_out, str)
                            else part_out
                        )
                        if str(part_text).strip():
                            part_texts.append(str(part_text).strip())
                text = " ".join(part_texts)
            out.append(str(text))
        return out

    def transcribe_segments(
        self,
        segments: List[Tuple[Path, float, float]],
        *,
        progress_cb=None,                    # callable(done: int, total: int, label: str)
    ) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        total = len(segments)

        for idx, (seg_path, start, end) in enumerate(segments):
            print(f"    Segment {idx + 1}/{total}: {seg_path.name} …", end=" ")
            if progress_cb:
                progress_cb(idx, total, f"Сегмент {idx + 1}/{total}: {seg_path.name}")
            text = self.transcribe(seg_path)
            print("OK")
            if progress_cb:
                progress_cb(idx + 1, total, f"Сегмент {idx + 1}/{total} готов")

            results.append(
                {
                    "segment": idx,
                    "start": round(float(start), 3),
                    "end": round(float(end), 3),
                    "start_fmt": _fmt_time(float(start)),
                    "end_fmt": _fmt_time(float(end)),
                    "text": text,
                    "file": str(seg_path),
                }
            )

        return results

    # --- Save ---------------------------------------------------------------
    def save_results(
        self,
        results: List[Dict[str, Any]],
        output_stem: Path,
        *,
        original: str = "",
        duration: Optional[float] = None,
    ) -> None:
        from gigaam_transcriber.core.cache import artefact_path

        output_stem.parent.mkdir(parents=True, exist_ok=True)

        payload = {
            "original_file": original,
            "duration": duration,
            "segments": results,
        }

        if self.save_json:
            jp = artefact_path(output_stem, ".json")
            with open(jp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            print(f"  → {jp}")

        if self.save_txt:
            tp = artefact_path(output_stem, ".txt")
            full = "\n".join(r.get("text", "") for r in results)
            with open(tp, "w", encoding="utf-8") as f:
                f.write(full)
            print(f"  → {tp}")

    # --- ONNX export --------------------------------------------------------
    def export_onnx(self, onnx_dir: Path | str | None = None, *, force: bool = False) -> Path:
        """
        Export current PyTorch model to ONNX into a per-version directory.
        Returns the directory used.

        force=True wipes the target directory first — нужно после битого
        экспорта (см. `Duplicate definition of name (h)` для v3_e2e_rnnt).
        """
        if self.model is None:
            # Auto-load PyTorch if caller forgot setup() — convenient for
            # `gigaam-cli export-onnx <version>` standalone usage.
            import gigaam
            device = self._resolve_device()
            print(f"Loading PyTorch GigaAM for export: version={self.version} device={device}")
            self.model_dir.mkdir(parents=True, exist_ok=True)
            self.model = gigaam.load_model(
                self.version, device=device, download_root=str(self.model_dir)
            )

        # Default: <onnx_base_dir>/<version>/
        target = Path(onnx_dir) if onnx_dir is not None else self.onnx_dir
        target = target.expanduser().resolve()
        if force and target.exists():
            import shutil as _sh
            print(f"  --force: wiping {target}")
            _sh.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True, exist_ok=True)

        print(f"Exporting to ONNX → {target}")
        # Official API: model.to_onnx(dir_path="...") in GigaAM
        try:
            self.model.to_onnx(dir_path=str(target))
        except ModuleNotFoundError as exc:
            if "onnxscript" in str(exc):
                raise TranscriberError(
                    "ONNX-экспорт требует пакет `onnxscript`. Установите:\n"
                    "  pip install onnxscript"
                ) from exc
            raise
        print("ONNX export complete.")

        # Post-validate: пробуем загрузить через ORT. Если падает на
        # `Duplicate definition of name` (известный баг torch.onnx для RNN-T) —
        # запускаем SSA-фикс и валидируем повторно.
        from gigaam_transcriber.core.onnx_fix import (
            fix_onnx_dir,
            validate_onnx_loadable,
        )

        ok, err = validate_onnx_loadable(target)
        if not ok:
            print(f"  ⚠ ORT не открыл экспорт: {err}")
            print("    Запускаю SSA-фикс (уникализация имён в графах)…")
            fixed = fix_onnx_dir(target)
            renames = sum(n for _, n in fixed if n > 0)
            for p, n in fixed:
                if n > 0:
                    print(f"      • {p.name}: {n} переименовани(й)")
            print(f"    Всего переименований: {renames}")
            ok2, err2 = validate_onnx_loadable(target)
            if ok2:
                print("  ✓ После фикса ORT грузит экспорт.")
            else:
                print(f"  ✗ Фикс не помог: {err2}")
                print(
                    "    Используйте PyTorch-бэкенд: `--backend torch` "
                    "или `model.backend: torch` в config.yaml."
                )
        return target


def _fmt_time(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    ms = int((seconds % 1) * 1000)
    if h:
        return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"
    return f"{m:02d}:{s:02d}.{ms:03d}"
