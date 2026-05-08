"""YAML configuration manager with dotted-key access."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


# ── Defaults (must mirror config.yaml structure exactly) ────────────────────

DEFAULTS: dict = {
    "model": {
        "version": "v3_e2e_rnnt",
        "dir": "./models",
        "device": "auto",
        "backend": "auto",          # auto | torch | onnx
        "use_onnx": False,          # legacy mirror of backend
        "onnx_dir": "./models/onnx",
    },
    "converter": {
        "segment_length": 25,       # only used when segmenter.engine == "fixed"
        "sample_rate": 16000,
        "channels": 1,
    },
    "segmenter": {
        "engine": "silero",         # silero | fixed
        "target_seconds": 25.0,
        "min_seconds": 5.0,
        "max_seconds": 30.0,
        "min_silence_ms": 300,
        "pad_ms": 200,
    },
    "output": {
        "dir": "./output",
        "segments_dir": "./output/segments",
        "save_json": True,
        "save_txt": True,
        "save_srt": True,
        "cleanup_segments_after_pipeline": False,
    },
}


class ConfigManager:
    """Load, merge, access, and persist a YAML configuration file."""

    def __init__(self, path: str | Path = "config.yaml") -> None:
        self.path = Path(path)
        self.data: dict = {}
        self._load()

    # ── I/O ─────────────────────────────────────────────────────────────────

    def _load(self) -> None:
        if self.path.exists():
            with open(self.path, "r", encoding="utf-8") as fh:
                loaded = yaml.safe_load(fh) or {}
            self.data = self._merge(DEFAULTS, loaded)
            self._migrate_legacy()
        else:
            self.data = self._deep_copy(DEFAULTS)
            self.save()

    def _migrate_legacy(self) -> None:
        """Carry forward old config keys to their new homes (no destructive ops)."""
        # Old: converter.segment_length controlled chunk length.
        # New: segmenter.target_seconds. Migrate only if user hadn't set the new key.
        legacy_len = self.data.get("converter", {}).get("segment_length")
        seg = self.data.setdefault("segmenter", {})
        if legacy_len and "target_seconds" not in seg:
            try:
                seg["target_seconds"] = float(legacy_len)
            except (TypeError, ValueError):
                pass

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as fh:
            yaml.dump(
                self.data,
                fh,
                default_flow_style=False,
                allow_unicode=True,
                sort_keys=False,
            )

    # ── Dotted-key access ───────────────────────────────────────────────────

    def get(self, key: str, default: Any = None) -> Any:
        """Retrieve a value by dotted key, e.g. 'model.version'."""
        parts = key.split(".")
        node = self.data
        for part in parts:
            if isinstance(node, dict) and part in node:
                node = node[part]
            else:
                return default
        return node

    def set(self, key: str, value: Any) -> None:
        """Set a value by dotted key, creating intermediate dicts as needed."""
        parts = key.split(".")
        node = self.data
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value

    # ── Display ─────────────────────────────────────────────────────────────

    def formatted(self) -> str:
        return yaml.dump(
            self.data,
            default_flow_style=False,
            allow_unicode=True,
            sort_keys=False,
        )

    # ── Helpers ─────────────────────────────────────────────────────────────

    @staticmethod
    def _merge(defaults: dict, override: dict) -> dict:
        """Recursively merge *override* into a copy of *defaults*."""
        result = dict(defaults)
        for key, val in override.items():
            if (
                key in result
                and isinstance(result[key], dict)
                and isinstance(val, dict)
            ):
                result[key] = ConfigManager._merge(result[key], val)
            else:
                result[key] = val
        return result

    @staticmethod
    def _deep_copy(d: dict) -> dict:
        """Simple recursive dict copy (no non-dict mutable values expected)."""
        out: dict = {}
        for k, v in d.items():
            out[k] = ConfigManager._deep_copy(v) if isinstance(v, dict) else v
        return out