use crate::asr::gigaam::GigaAmEngine;
use crate::asr::vad::rms_level;
use crate::audio::decode::{resample_linear, TARGET_SAMPLE_RATE};
use crate::export::TranscriptSegment;
use anyhow::{anyhow, Result};
use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use serde::Serialize;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};
use tauri::{AppHandle, Emitter};
use uuid::Uuid;

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct AudioDeviceInfo {
    pub id: String,
    pub name: String,
    pub kind: String, // "input" | "loopback"
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct LiveLevelEvent {
    pub rms: f32,
    pub speaking: bool,
    pub elapsed_sec: f64,
}

pub fn list_audio_devices() -> Vec<AudioDeviceInfo> {
    let host = cpal::default_host();
    let mut list = Vec::new();

    if let Ok(outputs) = host.output_devices() {
        for (i, dev) in outputs.enumerate() {
            let name = dev.name().unwrap_or_else(|_| format!("Output {}", i));
            list.push(AudioDeviceInfo {
                id: format!("loopback:{}", name),
                name: format!("Системный звук — {}", name),
                kind: "loopback".to_string(),
            });
        }
    }

    if let Ok(inputs) = host.input_devices() {
        for (i, dev) in inputs.enumerate() {
            let name = dev.name().unwrap_or_else(|_| format!("Microphone {}", i));
            list.push(AudioDeviceInfo {
                id: format!("input:{}", name),
                name: format!("Микрофон — {}", name),
                kind: "input".to_string(),
            });
        }
    }

    list
}

pub fn start_live_capture(
    app: AppHandle,
    device_id: String,
    model_id: String,
    device_pref: String,
    stop_flag: Arc<AtomicBool>,
) -> Result<()> {
    let host = cpal::default_host();

    let (device, config) = if let Some(target_name) = device_id.strip_prefix("loopback:") {
        let dev = host
            .output_devices()?
            .find(|d| d.name().ok().as_deref() == Some(target_name))
            .or_else(|| host.default_output_device())
            .ok_or_else(|| anyhow!("No output device found for loopback capture"))?;
        let cfg = dev.default_output_config()?;
        (dev, cfg)
    } else if let Some(target_name) = device_id.strip_prefix("input:") {
        let dev = host
            .input_devices()?
            .find(|d| d.name().ok().as_deref() == Some(target_name))
            .or_else(|| host.default_input_device())
            .ok_or_else(|| anyhow!("No microphone found"))?;
        let cfg = dev.default_input_config()?;
        (dev, cfg)
    } else {
        let dev = host
            .default_input_device()
            .ok_or_else(|| anyhow!("No default input device found"))?;
        let cfg = dev.default_input_config()?;
        (dev, cfg)
    };

    let src_sr = config.sample_rate().0;
    let channels = config.channels() as usize;

    let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel::<Vec<f32>>();

    // Spawn worker thread that runs ASR on accumulated speech segments
    let stop_worker = stop_flag.clone();
    let app_worker = app.clone();

    std::thread::spawn(move || {
        let mut engine = match GigaAmEngine::load(&model_id, &device_pref) {
            Ok(e) => e,
            Err(err) => {
                let _ = app_worker.emit("live-error", err.to_string());
                stop_worker.store(true, Ordering::SeqCst);
                return;
            }
        };

        let mut speech_buf: Vec<f32> = Vec::new();
        let mut silence_chunks = 0u32;
        let mut elapsed_sec = 0.0f64;
        let mut seg_start = 0.0f64;
        let speech_thresh = 0.012f32;
        let max_seg_samples = TARGET_SAMPLE_RATE as usize * 15;
        let min_seg_samples = TARGET_SAMPLE_RATE as usize * 2;

        while !stop_worker.load(Ordering::SeqCst) {
            match rx.blocking_recv() {
                Some(chunk) => {
                    let resampled = resample_linear(&chunk, src_sr, TARGET_SAMPLE_RATE);
                    let chunk_dur = resampled.len() as f64 / TARGET_SAMPLE_RATE as f64;
                    let rms = rms_level(&resampled);
                    let speaking = rms >= speech_thresh;

                    let _ = app_worker.emit(
                        "live-level",
                        LiveLevelEvent {
                            rms: (rms * 8.0).min(1.0),
                            speaking,
                            elapsed_sec,
                        },
                    );

                    if speaking {
                        if speech_buf.is_empty() {
                            seg_start = elapsed_sec;
                        }
                        speech_buf.extend_from_slice(&resampled);
                        silence_chunks = 0;
                    } else if !speech_buf.is_empty() {
                        speech_buf.extend_from_slice(&resampled);
                        silence_chunks += 1;
                    }

                    elapsed_sec += chunk_dur;

                    let should_flush = speech_buf.len() >= max_seg_samples
                        || (!speech_buf.is_empty()
                            && silence_chunks >= 8
                            && speech_buf.len() >= min_seg_samples);

                    if should_flush {
                        let audio = std::mem::take(&mut speech_buf);
                        silence_chunks = 0;
                        if let Ok(text) = engine.transcribe_chunk(&audio) {
                            let trimmed = text.trim();
                            if !trimmed.is_empty() {
                                let seg = TranscriptSegment {
                                    id: Uuid::new_v4().to_string(),
                                    start: seg_start,
                                    end: elapsed_sec,
                                    text: trimmed.to_string(),
                                    speaker: Some("Live".to_string()),
                                };
                                let _ = app_worker.emit("live-segment", seg);
                            }
                        }
                    }
                }
                None => break,
            }
        }
    });

    // Spawn audio stream thread
    let stop_stream = stop_flag.clone();
    std::thread::spawn(move || {
        let tx_cb = tx.clone();
        let err_fn = |err| eprintln!("Audio stream error: {}", err);
        let stream_cfg: cpal::StreamConfig = config.into();

        let stream = device.build_input_stream(
            &stream_cfg,
            move |data: &[f32], _| {
                if data.is_empty() {
                    return;
                }
                let mut mono = Vec::with_capacity(data.len() / channels.max(1));
                if channels <= 1 {
                    mono.extend_from_slice(data);
                } else {
                    for frame in data.chunks_exact(channels) {
                        let sum: f32 = frame.iter().sum();
                        mono.push(sum / channels as f32);
                    }
                }
                let _ = tx_cb.send(mono);
            },
            err_fn,
            None,
        );

        if let Ok(s) = stream {
            let _ = s.play();
            while !stop_stream.load(Ordering::SeqCst) {
                std::thread::sleep(std::time::Duration::from_millis(50));
            }
        } else {
            let _ = app.emit(
                "live-error",
                "Не удалось открыть аудиопоток выбранного устройства",
            );
            stop_stream.store(true, Ordering::SeqCst);
        }
    });

    Ok(())
}
