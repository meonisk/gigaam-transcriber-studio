use anyhow::{anyhow, Context, Result};
use std::fs::File;
use std::path::Path;
use symphonia::core::audio::SampleBuffer;
use symphonia::core::codecs::{DecoderOptions, CODEC_TYPE_NULL};
use symphonia::core::errors::Error as SymphoniaError;
use symphonia::core::formats::FormatOptions;
use symphonia::core::io::MediaSourceStream;
use symphonia::core::meta::MetadataOptions;
use symphonia::core::probe::Hint;

pub const TARGET_SAMPLE_RATE: u32 = 16_000;

/// Streaming audio decoder that yields pause-aware chunks (<= max_sec) in 16 kHz mono f32
/// without loading the entire audio file into RAM. Keeps RAM usage < 15 MB even for 10-hour files.
pub fn stream_decode_chunks<F>(
    path: &Path,
    target_sec: f64,
    max_sec: f64,
    min_silence_ms: u64,
    mut on_chunk: F,
) -> Result<f64>
where
    F: FnMut(f64, f64, &[f32], Option<f64>) -> Result<bool>,
{
    let file = File::open(path).with_context(|| format!("Cannot open audio file {:?}", path))?;
    let mss = MediaSourceStream::new(Box::new(file), Default::default());

    let mut hint = Hint::new();
    if let Some(ext) = path.extension().and_then(|e| e.to_str()) {
        hint.with_extension(ext);
    }

    let probed = symphonia::default::get_probe()
        .format(
            &hint,
            mss,
            &FormatOptions::default(),
            &MetadataOptions::default(),
        )
        .context("Unsupported audio format")?;

    let mut format = probed.format;
    let track = format
        .tracks()
        .iter()
        .find(|t| t.codec_params.codec != CODEC_TYPE_NULL)
        .ok_or_else(|| anyhow!("No audio track found in {:?}", path))?;

    let track_id = track.id;
    let src_sr = track
        .codec_params
        .sample_rate
        .ok_or_else(|| anyhow!("Unknown sample rate"))?;
    let channels = track.codec_params.channels.map(|c| c.count()).unwrap_or(1);
    let est_duration = track
        .codec_params
        .n_frames
        .map(|n| n as f64 / src_sr as f64);

    let mut decoder = symphonia::default::get_codecs()
        .make(&track.codec_params, &DecoderOptions::default())
        .context("Failed to create audio decoder")?;

    let sr = TARGET_SAMPLE_RATE as usize;
    let target_samples = (target_sec * sr as f64) as usize;
    let max_samples = (max_sec * sr as f64) as usize;
    let win = (sr / 50).max(1); // 20ms RMS window
    let min_silence_wins = ((min_silence_ms as usize) / 20).max(1);

    let mut ring: Vec<f32> = Vec::with_capacity(max_samples + sr * 2);
    let mut processed_samples: u64 = 0;
    let mut sample_buf: Option<SampleBuffer<f32>> = None;
    let mut reset_count = 0u32;

    // Fractional resampler state
    let ratio = src_sr as f64 / TARGET_SAMPLE_RATE as f64;
    let mut resample_pos = 0.0f64;
    let mut mono_pkt: Vec<f32> = Vec::new();

    loop {
        let packet = match format.next_packet() {
            Ok(p) => p,
            Err(SymphoniaError::IoError(e)) if e.kind() == std::io::ErrorKind::UnexpectedEof => {
                break;
            }
            Err(SymphoniaError::ResetRequired) => {
                reset_count += 1;
                if reset_count > 5 {
                    break;
                }
                decoder.reset();
                continue;
            }
            Err(_) => break,
        };

        if packet.track_id() != track_id {
            continue;
        }

        let decoded = match decoder.decode(&packet) {
            Ok(d) => d,
            Err(SymphoniaError::DecodeError(_)) => continue,
            Err(_) => break,
        };

        let spec = *decoded.spec();
        let ch = spec.channels.count().max(channels).max(1);
        let duration = decoded.capacity() as u64;

        let buf = sample_buf.get_or_insert_with(|| SampleBuffer::<f32>::new(duration, spec));
        if buf.capacity() < decoded.frames() * ch {
            *buf = SampleBuffer::<f32>::new(decoded.frames() as u64, spec);
        }
        buf.copy_interleaved_ref(decoded);
        let samples = buf.samples();

        mono_pkt.clear();
        if ch == 1 {
            mono_pkt.extend_from_slice(samples);
        } else {
            mono_pkt.reserve(samples.len() / ch);
            for frame in samples.chunks_exact(ch) {
                let sum: f32 = frame.iter().sum();
                mono_pkt.push(sum / ch as f32);
            }
        }

        // Resample packet into ring buffer
        if src_sr == TARGET_SAMPLE_RATE {
            ring.extend_from_slice(&mono_pkt);
        } else {
            let len = mono_pkt.len() as f64;
            while resample_pos < len {
                let idx = resample_pos as usize;
                let frac = (resample_pos - idx as f64) as f32;
                let s0 = mono_pkt[idx];
                let s1 = mono_pkt.get(idx + 1).copied().unwrap_or(s0);
                ring.push(s0 + (s1 - s0) * frac);
                resample_pos += ratio;
            }
            resample_pos -= len;
        }

        // Whenever ring exceeds max_samples, find lowest-energy pause in [0.75*target .. max]
        while ring.len() >= max_samples {
            let split = find_quiet_split(&ring, target_samples, max_samples, win, min_silence_wins);
            let start_sec = processed_samples as f64 / sr as f64;
            let end_sec = (processed_samples + split as u64) as f64 / sr as f64;
            let keep_going = on_chunk(start_sec, end_sec, &ring[..split], est_duration)?;
            ring.drain(..split);
            processed_samples += split as u64;
            if !keep_going {
                return Ok(processed_samples as f64 / sr as f64);
            }
        }
    }

    // Flush remaining audio
    if !ring.is_empty() {
        let start_sec = processed_samples as f64 / sr as f64;
        let end_sec = (processed_samples + ring.len() as u64) as f64 / sr as f64;
        let _ = on_chunk(start_sec, end_sec, &ring, est_duration)?;
        processed_samples += ring.len() as u64;
    }

    Ok(processed_samples as f64 / sr as f64)
}

fn find_quiet_split(
    samples: &[f32],
    target_samples: usize,
    max_samples: usize,
    win: usize,
    min_silence_wins: usize,
) -> usize {
    let search_start = (target_samples * 3 / 4).min(max_samples / 2);
    let search_end = max_samples.min(samples.len());
    let span = win * min_silence_wins;

    let mut best_split = target_samples.min(search_end);
    let mut best_energy = f32::MAX;

    let mut pos = search_start;
    while pos + span <= search_end {
        let slice = &samples[pos..pos + span];
        let energy: f32 = slice.iter().map(|s| s * s).sum();
        if energy < best_energy {
            best_energy = energy;
            best_split = pos + span / 2;
        }
        pos += win;
    }

    best_split.max(1).min(samples.len())
}

/// Decode any audio file to mono 16 kHz f32 samples (used for short tests/tools).
#[allow(dead_code)]
pub fn decode_to_mono_16k(path: &Path) -> Result<(Vec<f32>, f64)> {
    let mut out = Vec::new();
    let dur = stream_decode_chunks(path, 20.0, 25.0, 300, |_s, _e, chunk, _est| {
        out.extend_from_slice(chunk);
        Ok(true)
    })?;
    Ok((out, dur))
}

pub fn resample_linear(input: &[f32], src_sr: u32, dst_sr: u32) -> Vec<f32> {
    if src_sr == dst_sr || input.is_empty() {
        return input.to_vec();
    }
    let ratio = src_sr as f64 / dst_sr as f64;
    let out_len = ((input.len() as f64) / ratio).ceil() as usize;
    let mut out = Vec::with_capacity(out_len);
    for i in 0..out_len {
        let pos = i as f64 * ratio;
        let idx = pos as usize;
        let frac = (pos - idx as f64) as f32;
        let s0 = input.get(idx).copied().unwrap_or(0.0);
        let s1 = input.get(idx + 1).copied().unwrap_or(s0);
        out.push(s0 + (s1 - s0) * frac);
    }
    out
}
