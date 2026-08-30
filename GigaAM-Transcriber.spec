# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
import shutil
import imageio_ffmpeg
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

project = Path(SPECPATH)
datas = [(str(project / "config.yaml"), ".")]
# silero-vad ships its .jit/.onnx weights inside the silero_vad.data
# package.  Without them the frozen build falls back to fixed 25 s
# windows, which is exactly GigaAM's hard short-form limit.
datas += collect_data_files("silero_vad")
binaries = []
ffmpeg = shutil.which("ffmpeg")
if not ffmpeg:
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
ffprobe = shutil.which("ffprobe")
if ffmpeg:
    binaries.append((ffmpeg, "ffmpeg"))
if ffprobe:
    binaries.append((ffprobe, "ffmpeg"))

a = Analysis(
    [str(project / "run_desktop.py")],
    pathex=[str(project / "src"), str(project / "GigaAM")],
    binaries=binaries,
    datas=datas,
    hiddenimports=collect_submodules("gigaam") + [
        "gigaam", "sherpa_onnx", "silero_vad", "silero_vad.data", "soundfile",
        "onnxruntime", "yaml", "torch", "torchaudio", "proctap",
        "windows_capture", "pycaw", "win32gui", "win32process", "win32api", "comtypes",
    ],
    hookspath=[],
    excludes=["gradio", "textual", "questionary", "matplotlib", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True,
    name="GigaAM Transcriber", debug=False, bootloader_ignore_signals=False,
    strip=False, upx=True, console=False,
)
coll = COLLECT(
    exe, a.binaries, a.datas, strip=False, upx=True,
    name="GigaAM Transcriber",
)
