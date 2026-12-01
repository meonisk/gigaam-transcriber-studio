use ndarray::Array2;
use rustfft::{num_complex::Complex, Fft, FftPlanner};
use std::f32::consts::PI;
use std::sync::{Arc, OnceLock};

pub const SAMPLE_RATE: f32 = 16000.0;
pub const N_FFT: usize = 400;
pub const WIN_LENGTH: usize = 400;
pub const HOP_LENGTH: usize = 160;
pub const N_MELS: usize = 64;

struct MelCache {
    window: Vec<f32>,
    mel_fb: Vec<f32>,
    fft: Arc<dyn Fft<f32>>,
}

static MEL_CACHE: OnceLock<MelCache> = OnceLock::new();

fn cache() -> &'static MelCache {
    MEL_CACHE.get_or_init(|| {
        let window: Vec<f32> = (0..WIN_LENGTH)
            .map(|i| 0.5 * (1.0 - (2.0 * PI * i as f32 / WIN_LENGTH as f32).cos()))
            .collect();
        let mel_fb = mel_filterbank(SAMPLE_RATE, N_FFT, N_MELS, 0.0, SAMPLE_RATE / 2.0);
        let mut planner = FftPlanner::<f32>::new();
        let fft = planner.plan_fft_forward(N_FFT);
        MelCache {
            window,
            mel_fb,
            fft,
        }
    })
}

/// Compute Log-Mel spectrogram `[N_MELS, T]` matching GigaAM preprocessing (64 mel bins, 16kHz, hop 160, win 400).
pub fn compute_log_mel(samples: &[f32]) -> Array2<f32> {
    if samples.is_empty() {
        return Array2::zeros((N_MELS, 1));
    }

    let c = cache();
    let pad = N_FFT / 2;
    let mut padded = vec![0.0f32; samples.len() + 2 * pad];
    padded[pad..pad + samples.len()].copy_from_slice(samples);

    let num_frames = 1 + (padded.len().saturating_sub(N_FFT)) / HOP_LENGTH;
    let n_freqs = N_FFT / 2 + 1;

    let mut buf = vec![Complex::new(0.0f32, 0.0f32); N_FFT];
    let mut power = vec![0.0f32; n_freqs];
    let mut out = Array2::<f32>::zeros((N_MELS, num_frames));

    for frame_idx in 0..num_frames {
        let start = frame_idx * HOP_LENGTH;
        for i in 0..N_FFT {
            let s = padded.get(start + i).copied().unwrap_or(0.0);
            buf[i] = Complex::new(s * c.window[i], 0.0);
        }
        c.fft.process(&mut buf);

        for k in 0..n_freqs {
            let v = buf[k];
            power[k] = v.re * v.re + v.im * v.im;
        }

        for m in 0..N_MELS {
            let mut acc = 0.0f32;
            let row = &c.mel_fb[m * n_freqs..(m + 1) * n_freqs];
            for k in 0..n_freqs {
                acc += row[k] * power[k];
            }
            out[[m, frame_idx]] = acc.max(1e-9).ln();
        }
    }

    out
}

fn hz_to_mel(hz: f32) -> f32 {
    2595.0 * (1.0 + hz / 700.0).log10()
}

fn mel_to_hz(mel: f32) -> f32 {
    700.0 * (10.0f32.powf(mel / 2595.0) - 1.0)
}

fn mel_filterbank(sr: f32, n_fft: usize, n_mels: usize, fmin: f32, fmax: f32) -> Vec<f32> {
    let n_freqs = n_fft / 2 + 1;
    let mel_min = hz_to_mel(fmin);
    let mel_max = hz_to_mel(fmax);

    let mut mel_points = Vec::with_capacity(n_mels + 2);
    for i in 0..(n_mels + 2) {
        let m = mel_min + (mel_max - mel_min) * (i as f32 / (n_mels + 1) as f32);
        mel_points.push(mel_to_hz(m));
    }

    let freqs: Vec<f32> = (0..n_freqs)
        .map(|k| k as f32 * sr / n_fft as f32)
        .collect();

    let mut fb = vec![0.0f32; n_mels * n_freqs];
    for m in 0..n_mels {
        let f_left = mel_points[m];
        let f_center = mel_points[m + 1];
        let f_right = mel_points[m + 2];
        for k in 0..n_freqs {
            let f = freqs[k];
            if f >= f_left && f <= f_center && f_center > f_left {
                fb[m * n_freqs + k] = (f - f_left) / (f_center - f_left);
            } else if f > f_center && f <= f_right && f_right > f_center {
                fb[m * n_freqs + k] = (f_right - f) / (f_right - f_center);
            }
        }
    }
    fb
}
