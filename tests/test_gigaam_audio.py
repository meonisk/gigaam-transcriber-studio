"""Замена GigaAM-ридера: те же сэмплы, но без ffmpeg-процесса на файл."""

import numpy as np
import soundfile as sf

from gigaam_transcriber.core.gigaam_audio import load_audio
from gigaam_transcriber.core.proc import no_window_kwargs


def test_reads_16k_mono_wav_without_spawning_ffmpeg(tmp_path, monkeypatch):
    def fail(*_args, **_kwargs):
        raise AssertionError("ffmpeg не должен запускаться для 16 кГц mono WAV")

    monkeypatch.setattr("subprocess.run", fail)

    signal = (np.sin(np.arange(4000) / 40.0) * 0.5).astype(np.float32)
    path = tmp_path / "segment.wav"
    sf.write(str(path), signal, 16000, subtype="PCM_16")

    loaded = load_audio(str(path)).numpy()

    assert loaded.shape == (4000,)
    # Допуск — один шаг квантования PCM_16 (1/32768).
    assert np.abs(loaded - signal).max() < 1 / 32768


def test_stereo_is_downmixed_to_mono(tmp_path):
    left = np.linspace(-0.5, 0.5, 2000, dtype=np.float32)
    stereo = np.stack([left, -left], axis=1)
    path = tmp_path / "stereo.wav"
    sf.write(str(path), stereo, 16000, subtype="FLOAT")

    loaded = load_audio(str(path)).numpy()

    assert loaded.shape == (2000,)
    assert np.abs(loaded).max() < 1e-6


def test_no_window_flag_is_windows_only():
    import sys

    if sys.platform == "win32":
        assert no_window_kwargs()["creationflags"] == 0x08000000
    else:
        assert no_window_kwargs() == {}
