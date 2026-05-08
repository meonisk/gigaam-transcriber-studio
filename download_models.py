"""Download GigaAM (legacy + current) and other ASR models into a flat
on-disk catalog at:

    F:\\AI\\Acoustic models\\Speech processing\\
        GigaAM\\<version>\\<version>_state_dict.pt
        GigaAM\\<version>\\onnx\\<files>           # produced by export_onnx
        Whisper\\<variant>\\<HF snapshot files>
        Vosk\\<variant>\\<extracted files>
        NeMo\\<model_name>\\<HF snapshot files>

Designed to be re-runnable: each step skips work when the destination is
already populated. Run via:

    python download_models.py             # all selected sources
    python download_models.py gigaam-v1   # subset (see CLI at the bottom)
"""

from __future__ import annotations

import shutil
import sys
import zipfile
from pathlib import Path
from typing import Iterable, List, Optional

# UTF-8 stdout for Windows console.
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

import requests
from huggingface_hub import snapshot_download

ROOT = Path(r"F:\AI\Acoustic models\Speech processing")
GIGAAM_ROOT = ROOT / "GigaAM"
WHISPER_ROOT = ROOT / "Whisper"
VOSK_ROOT = ROOT / "Vosk"
NEMO_ROOT = ROOT / "NeMo"


def _log(msg: str) -> None:
    print(f"[download] {msg}", flush=True)


# ── GigaAM ──────────────────────────────────────────────────────────────────


GIGAAM_LEGACY = ["v1_ssl", "v1_ctc", "v1_rnnt", "v2_ssl", "v2_ctc", "v2_rnnt"]
GIGAAM_V3 = ["v3_ssl", "v3_ctc", "v3_rnnt", "v3_e2e_ctc", "v3_e2e_rnnt"]
GIGAAM_ALL = GIGAAM_LEGACY + GIGAAM_V3 + ["emo"]


def gigaam_target_dir(version: str) -> Path:
    return GIGAAM_ROOT / version


def gigaam_state_dict_path(version: str) -> Path:
    return gigaam_target_dir(version) / f"{version}_state_dict.pt"


def gigaam_is_state_dict_present(version: str) -> bool:
    p = gigaam_state_dict_path(version)
    return p.exists() and p.stat().st_size > 1024 * 1024  # > 1 MB sanity


def gigaam_is_onnx_present(version: str) -> bool:
    onnx_dir = gigaam_target_dir(version) / "onnx"
    if not onnx_dir.exists():
        return False
    return any(onnx_dir.glob("*.onnx"))


def download_gigaam(version: str, *, with_onnx: bool = True) -> None:
    """Download a single GigaAM version via gigaam.load_model + extract state_dict."""
    import torch
    import gigaam

    target = gigaam_target_dir(version)
    target.mkdir(parents=True, exist_ok=True)

    state_dict_done = gigaam_is_state_dict_present(version)
    onnx_done = gigaam_is_onnx_present(version)

    if state_dict_done and (onnx_done or not with_onnx):
        _log(f"GigaAM {version}: already complete — skipping")
        return

    _log(f"GigaAM {version}: loading PyTorch model...")
    model = gigaam.load_model(version, device="cpu")

    if not state_dict_done:
        _log(f"GigaAM {version}: saving state_dict → {gigaam_state_dict_path(version).name}")
        torch.save(model.state_dict(), str(gigaam_state_dict_path(version)))

    # Skip ONNX export for SSL (no transcribe head) and emo (different API).
    # v1_* models also fail under torch.export with newer torch versions.
    onnx_eligible = (
        version not in ("emo",)
        and not version.endswith("_ssl")
        and not version.startswith("v1_")
    )
    if with_onnx and not onnx_done and onnx_eligible:
        try:
            onnx_dir = target / "onnx"
            onnx_dir.mkdir(parents=True, exist_ok=True)
            _log(f"GigaAM {version}: exporting ONNX → {onnx_dir}")
            model.to_onnx(dir_path=str(onnx_dir))
        except Exception as exc:
            _log(f"GigaAM {version}: ONNX export failed: {exc}")
    elif with_onnx and not onnx_eligible:
        _log(f"GigaAM {version}: ONNX export skipped (SSL/emo/v1 don't support it)")

    _log(f"GigaAM {version}: done")


def download_gigaam_all(versions: Iterable[str], *, with_onnx: bool = True) -> None:
    for v in versions:
        try:
            download_gigaam(v, with_onnx=with_onnx)
        except Exception as exc:
            _log(f"GigaAM {v}: FAILED — {exc}")


# ── Whisper (HF snapshot) ───────────────────────────────────────────────────


WHISPER_VARIANTS: dict[str, str] = {
    "large-v3": "openai/whisper-large-v3",
    "turbo": "openai/whisper-large-v3-turbo",
    "medium": "openai/whisper-medium",
    "base": "openai/whisper-base",
}


def download_whisper(variant: str) -> None:
    if variant not in WHISPER_VARIANTS:
        raise ValueError(f"Unknown Whisper variant: {variant}")
    repo_id = WHISPER_VARIANTS[variant]
    target = WHISPER_ROOT / variant
    if target.exists() and any(target.glob("*.safetensors")):
        _log(f"Whisper {variant}: already present in {target}")
        return
    target.mkdir(parents=True, exist_ok=True)
    _log(f"Whisper {variant}: snapshot_download {repo_id}")
    snapshot_download(
        repo_id=repo_id,
        local_dir=str(target),
        # Skip alternate weight formats to save space — we only want safetensors.
        ignore_patterns=[
            "*.h5", "*.msgpack",
            "tf_model*", "flax_model*",
            "pytorch_model*.bin", "pytorch_model*.bin.index*",
            "model.safetensors",  # full single-file dup; we keep the sharded version
        ],
    )
    _log(f"Whisper {variant}: done → {target}")


# ── Vosk (zip download) ─────────────────────────────────────────────────────


VOSK_VARIANTS: dict[str, str] = {
    "ru-0.42": "https://alphacephei.com/vosk/models/vosk-model-ru-0.42.zip",
    "ru-small-0.22": "https://alphacephei.com/vosk/models/vosk-model-small-ru-0.22.zip",
}


def download_vosk(variant: str = "ru-0.42") -> None:
    url = VOSK_VARIANTS[variant]
    target = VOSK_ROOT / variant
    if target.exists() and (target / "conf").exists():
        _log(f"Vosk {variant}: already extracted in {target}")
        return

    VOSK_ROOT.mkdir(parents=True, exist_ok=True)
    zip_path = VOSK_ROOT / f"vosk-{variant}.zip"

    if not zip_path.exists():
        _log(f"Vosk {variant}: downloading {url}")
        with requests.get(url, stream=True, timeout=300) as r:
            r.raise_for_status()
            total = int(r.headers.get("content-length", 0))
            with open(zip_path, "wb") as fh:
                done = 0
                for chunk in r.iter_content(chunk_size=1024 * 1024):
                    fh.write(chunk)
                    done += len(chunk)
                    if total:
                        pct = done * 100 / total
                        print(f"\r  {pct:5.1f}%  {done/1e6:.0f}/{total/1e6:.0f} MB",
                              end="", flush=True)
        print()

    _log(f"Vosk {variant}: extracting...")
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(VOSK_ROOT)

    # The archive extracts to vosk-model-ru-0.42/. Rename if needed.
    extracted = VOSK_ROOT / f"vosk-model-{variant.replace('ru-', 'ru-')}"
    if not extracted.exists():
        # try generic name
        candidates = [d for d in VOSK_ROOT.iterdir() if d.is_dir() and d.name.startswith("vosk-model-")]
        if candidates:
            extracted = candidates[0]

    if extracted.exists() and extracted != target:
        _log(f"Vosk {variant}: renaming {extracted.name} → {target.name}")
        if target.exists():
            shutil.rmtree(target)
        extracted.rename(target)

    zip_path.unlink(missing_ok=True)
    _log(f"Vosk {variant}: done → {target}")


# ── NeMo (HF snapshot) ──────────────────────────────────────────────────────


NEMO_VARIANTS: dict[str, str] = {
    "fastconformer_hybrid_pc": "nvidia/stt_ru_fastconformer_hybrid_large_pc",
    "conformer_ctc_large": "nvidia/stt_ru_conformer_ctc_large",
}


def download_nemo(variant: str = "fastconformer_hybrid_pc") -> None:
    repo_id = NEMO_VARIANTS[variant]
    folder_name = repo_id.split("/")[-1]
    target = NEMO_ROOT / folder_name
    if target.exists() and any(target.glob("*.nemo")):
        _log(f"NeMo {variant}: already present in {target}")
        return
    target.mkdir(parents=True, exist_ok=True)
    _log(f"NeMo {variant}: snapshot_download {repo_id}")
    snapshot_download(
        repo_id=repo_id,
        local_dir=str(target),
    )
    _log(f"NeMo {variant}: done → {target}")


# ── Orchestration ──────────────────────────────────────────────────────────


def run(targets: List[str]) -> None:
    for tgt in targets:
        _log(f"\n=== {tgt} ===")
        if tgt == "gigaam-v1":
            download_gigaam_all([v for v in GIGAAM_LEGACY if v.startswith("v1")])
        elif tgt == "gigaam-v2":
            download_gigaam_all([v for v in GIGAAM_LEGACY if v.startswith("v2")])
        elif tgt == "gigaam-legacy":
            download_gigaam_all(GIGAAM_LEGACY)
        elif tgt == "gigaam-v3":
            download_gigaam_all(GIGAAM_V3)
        elif tgt == "gigaam-emo":
            download_gigaam_all(["emo"], with_onnx=False)
        elif tgt == "gigaam-all":
            download_gigaam_all(GIGAAM_ALL)
        elif tgt == "whisper-large":
            download_whisper("large-v3")
        elif tgt == "whisper-turbo":
            download_whisper("turbo")
        elif tgt == "vosk-ru":
            download_vosk("ru-0.42")
        elif tgt == "nemo-ru":
            download_nemo("fastconformer_hybrid_pc")
        else:
            _log(f"Unknown target: {tgt}")


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args:
        # Default = everything the user asked for in this session.
        args = [
            "gigaam-legacy",
            "whisper-large",
            "whisper-turbo",
            "vosk-ru",
            "nemo-ru",
        ]
    run(args)
    _log("\nAll done.")
