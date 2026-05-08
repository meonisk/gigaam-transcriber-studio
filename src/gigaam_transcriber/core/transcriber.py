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

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


class TranscriberError(Exception):
    pass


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

        backend == "onnx"  → require ONNX artifacts; raise if missing.
        backend == "torch" → always load PyTorch.
        backend == "auto"  → try ONNX, fall back to PyTorch with a hint.
        """
        if self.backend in ("onnx", "auto"):
            onnx_files = (
                sorted(self.onnx_dir.glob("*.onnx"))
                if self.onnx_dir.exists()
                else []
            )
            if onnx_files:
                from gigaam.onnx_utils import load_onnx

                print(f"Loading ONNX: version={self.version} dir={self.onnx_dir}")
                self.onnx_sessions, self.onnx_model_cfg = load_onnx(
                    str(self.onnx_dir), self.version
                )
                print(f"  ONNX ready | files={len(onnx_files)}")
                return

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

        device = self._resolve_device()
        print(f"Loading PyTorch GigaAM: version={self.version} device={device}")
        self.model = gigaam.load_model(self.version, device=device)
        print("  PyTorch model ready")

    # --- Transcription ------------------------------------------------------
    def transcribe(self, audio_path: Path | str) -> str:
        """
        Transcribe a single audio file (GigaAM expects <= ~25 seconds depending on version).
        Returns plain string.
        """
        path_str = str(audio_path)

        if self.onnx_sessions is not None:
            from gigaam.onnx_utils import infer_onnx

            return str(infer_onnx(path_str, self.onnx_model_cfg, self.onnx_sessions))

        if self.model is None:
            raise TranscriberError("Model not loaded. Call setup() first.")

        # Official API: model.transcribe(path_str) -> str
        return str(self.model.transcribe(path_str))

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
        output_stem.parent.mkdir(parents=True, exist_ok=True)

        payload = {
            "original_file": original,
            "duration": duration,
            "segments": results,
        }

        if self.save_json:
            jp = output_stem.with_suffix(".json")
            with open(jp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            print(f"  → {jp}")

        if self.save_txt:
            tp = output_stem.with_suffix(".txt")
            full = "\n".join(r.get("text", "") for r in results)
            with open(tp, "w", encoding="utf-8") as f:
                f.write(full)
            print(f"  → {tp}")

    # --- ONNX export --------------------------------------------------------
    def export_onnx(self, onnx_dir: Path | str | None = None) -> Path:
        """
        Export current PyTorch model to ONNX into a per-version directory.
        Returns the directory used.
        """
        if self.model is None:
            # Auto-load PyTorch if caller forgot setup() — convenient for
            # `gigaam-cli export-onnx <version>` standalone usage.
            import gigaam
            device = self._resolve_device()
            print(f"Loading PyTorch GigaAM for export: version={self.version} device={device}")
            self.model = gigaam.load_model(self.version, device=device)

        # Default: <onnx_base_dir>/<version>/
        target = Path(onnx_dir) if onnx_dir is not None else self.onnx_dir
        target = target.expanduser().resolve()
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
        return target


def _fmt_time(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    ms = int((seconds % 1) * 1000)
    if h:
        return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"
    return f"{m:02d}:{s:02d}.{ms:03d}"