use crate::audio::decode::TARGET_SAMPLE_RATE;

#[derive(Debug, Clone)]
pub struct AudioChunk {
    pub start_sec: f64,
    pub end_sec: f64,
    pub samples: Vec<f32>,
}

/// Smart pause-aware segmenter that splits long audio into <= max_seconds chunks
/// by locating low-energy pauses near target_seconds (never cutting mid-word when possible).
pub fn smart_segment(
    samples: &[f32],
    target_sec: f64,
    max_sec: f64,
    min_silence_ms: u64,
) -> Vec<AudioChunk> {
    let sr = TARGET_SAMPLE_RATE as usize;
    if samples.is_empty() {
        return Vec::new();
    }

    let max_samples = (max_sec * sr as f64) as usize;
    let target_samples = (target_sec * sr as f64) as usize;
    if samples.len() <= max_samples {
        return vec![AudioChunk {
            start_sec: 0.0,
            end_sec: samples.len() as f64 / sr as f64,
            samples: samples.to_vec(),
        }];
    }

    let win = (sr / 50).max(1); // 20ms RMS window
    let min_silence_wins = ((min_silence_ms as usize) / 20).max(1);

    let mut chunks = Vec::new();
    let mut cursor = 0usize;

    while cursor < samples.len() {
        let remaining = samples.len() - cursor;
        if remaining <= max_samples {
            chunks.push(AudioChunk {
                start_sec: cursor as f64 / sr as f64,
                end_sec: samples.len() as f64 / sr as f64,
                samples: samples[cursor..].to_vec(),
            });
            break;
        }

        let search_start = cursor + (target_samples * 3 / 4).min(max_samples / 2);
        let search_end = (cursor + max_samples).min(samples.len());

        // Compute RMS energy per 20ms window in [search_start..search_end]
        let mut best_split = cursor + target_samples.min(remaining);
        let mut best_energy = f32::MAX;

        let mut pos = search_start;
        while pos + win * min_silence_wins <= search_end {
            let slice = &samples[pos..pos + win * min_silence_wins];
            let rms = (slice.iter().map(|s| s * s).sum::<f32>() / slice.len() as f32).sqrt();
            if rms < best_energy {
                best_energy = rms;
                best_split = pos + (win * min_silence_wins) / 2;
            }
            pos += win;
        }

        if best_split <= cursor {
            best_split = (cursor + max_samples).min(samples.len());
        }

        chunks.push(AudioChunk {
            start_sec: cursor as f64 / sr as f64,
            end_sec: best_split as f64 / sr as f64,
            samples: samples[cursor..best_split].to_vec(),
        });
        cursor = best_split;
    }

    chunks
}

pub fn rms_level(samples: &[f32]) -> f32 {
    if samples.is_empty() {
        return 0.0;
    }
    let sum: f32 = samples.iter().map(|s| s * s).sum();
    (sum / samples.len() as f32).sqrt()
}
