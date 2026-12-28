use super::capture::{self, Control};
use super::decode::TARGET_SAMPLE_RATE;
use crate::asr::{catalog, gigaam::get_ort_env, vad::rms_level, CachedEngine, Recognition};
use crate::export::TranscriptSegment;
use anyhow::{Context, Result};
use ndarray::{arr0, Array3};
use ort::{session::Session, value::Tensor};
use serde::{Deserialize, Serialize};
use std::sync::{atomic::Ordering::SeqCst, mpsc::RecvTimeoutError, Arc};
use std::time::Duration;
use tauri::{AppHandle, Emitter};
use uuid::Uuid;

const RATE: usize = TARGET_SAMPLE_RATE as usize;
const FRAME: usize = 512;

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct LiveRequest {
    pub device_id: String,
    pub model_id: String,
    pub device: String,
    pub recognition: Recognition,
    pub silence_ms: usize,
    pub threshold: f32,
    pub drafts: bool,
    pub save_audio: bool,
    pub dictation: bool,
}

#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct LiveResult {
    duration_sec: f64,
    segments: Vec<TranscriptSegment>,
    audio_path: Option<String>,
    error: Option<String>,
}

#[derive(Clone, Serialize)]
#[serde(tag = "type", rename_all = "camelCase")]
pub enum Event {
    Ready {
        silero: bool,
    },
    Provider {
        name: String,
    },
    Level {
        rms: f32,
        speaking: bool,
        elapsed: f64,
    },
    Text {
        segment: TranscriptSegment,
        draft: bool,
    },
}

struct Silero {
    session: Session,
    state: Array3<f32>,
    context: [f32; 64],
}

impl Silero {
    fn load() -> Result<Option<Self>> {
        let Some(model) = catalog::find_model("silero-vad-v5").filter(|m| m.downloaded) else {
            return Ok(None);
        };
        let path = catalog::model_dir(&model.id).join(&model.files[0].filename);
        let session = Session::builder(get_ort_env()?)?
            .with_intra_threads(1)
            .map_err(|e| anyhow::anyhow!("{e}"))?
            .commit_from_file(path)?;
        Ok(Some(Self {
            session,
            state: Array3::zeros((2, 1, 128)),
            context: [0.; 64],
        }))
    }

    fn speech(&mut self, pcm: &[f32]) -> Result<bool> {
        let mut frame = vec![0.0; 64 + FRAME];
        frame[..64].copy_from_slice(&self.context);
        frame[64..64 + pcm.len()].copy_from_slice(pcm);
        self.context.copy_from_slice(&frame[FRAME..]);
        let out = self.session.run(ort::inputs![
            "input" => Tensor::from_array(([1usize, 64 + FRAME], frame))?,
            "state" => Tensor::from_array(self.state.clone())?,
            "sr" => Tensor::from_array(arr0(RATE as i64))?
        ])?;
        self.state.assign(
            &out[1]
                .try_extract_array::<f32>()?
                .into_dimensionality::<ndarray::Ix3>()?,
        );
        Ok(out[0].try_extract_tensor::<f32>()?.1[0] >= 0.45)
    }
}

#[derive(Default)]
struct Phrase {
    samples: Vec<f32>,
    voiced: usize,
    quiet: usize,
    last_draft: usize,
    cursor: usize,
}

impl Phrase {
    fn push(&mut self, pcm: &[f32], speech: bool, pause: usize) -> bool {
        self.cursor += pcm.len();
        self.samples.extend_from_slice(pcm);
        if speech {
            self.voiced += pcm.len();
            self.quiet = 0;
        } else if self.voiced == 0 {
            // Keep the onset of a word even when VAD fires a few frames late.
            let drop = self.samples.len().saturating_sub(8 * FRAME);
            self.samples.drain(..drop);
        } else {
            self.quiet += pcm.len();
        }
        self.quiet >= pause
            || self.samples.len() >= 15 * RATE
            || (self.samples.len() >= 10 * RATE && self.quiet >= RATE / 6)
    }

    fn due(&self) -> bool {
        self.voiced >= FRAME * 2 && self.samples.len() - self.last_draft >= RATE
    }

    fn decode(
        &mut self,
        draft: bool,
        engine: &mut CachedEngine,
        options: &Recognition,
    ) -> Result<Option<TranscriptSegment>> {
        if self.voiced < FRAME * 2 {
            if !draft {
                self.reset();
            }
            return Ok(None);
        }
        let text = engine.transcribe(&self.samples, options)?;
        let segment = TranscriptSegment {
            id: (self.cursor - self.samples.len()).to_string(),
            start: (self.cursor - self.samples.len()) as f64 / RATE as f64,
            end: self.cursor as f64 / RATE as f64,
            text: text.trim().into(),
            speaker: None,
        };
        if draft {
            self.last_draft = self.samples.len();
        } else {
            self.reset();
        }
        Ok(Some(segment))
    }

    fn reset(&mut self) {
        *self = Self {
            cursor: self.cursor,
            ..Default::default()
        };
    }
}

pub fn run(
    app: &AppHandle,
    id: &Uuid,
    req: LiveRequest,
    control: Arc<Control>,
) -> Result<LiveResult> {
    use tauri::Manager;
    if req.dictation
        && (req.device_id.starts_with("loopback:") || req.device_id.ends_with(".monitor"))
    {
        anyhow::bail!("Для диктовки выберите микрофон");
    }
    let state = app.state::<crate::commands::AppState>();
    let mut cache = state
        .cached_engine
        .try_lock()
        .context("Уже идёт распознавание файла")?;
    let emit = |event: Event| {
        let _ = app.emit("live-update", (id.to_string(), event));
    };
    let native = catalog::find_model(&req.model_id).is_some_and(|m| m.decoder == "tinyasr");
    let mut vad = if native { None } else { Silero::load()? };
    let (source, rx) = capture::open(&req.device_id, control.clone())?;
    let mut source = Some(source);
    emit(Event::Ready {
        silero: native || vad.is_some(),
    });
    // Start collecting audio before the cold model load, including short hotkey presses.
    let engine = CachedEngine::get(&mut cache, &req.model_id, &req.device)?;
    emit(Event::Provider {
        name: engine.provider.clone(),
    });
    let wav_path = crate::library::library_dir().join(format!("{id}.wav"));
    let mut writer = if req.save_audio {
        Some(hound::WavWriter::create(
            &wav_path,
            hound::WavSpec {
                channels: 1,
                sample_rate: TARGET_SAMPLE_RATE,
                bits_per_sample: 16,
                sample_format: hound::SampleFormat::Int,
            },
        )?)
    } else {
        None
    };
    let mut phrase = Phrase::default();
    let mut segments = Vec::new();
    let pause = req.silence_ms.clamp(200, 2000) * RATE / 1000;
    let mut pending = Vec::new();
    let mut stream = crate::asr::tiny::Stream::default();
    let mut publish = |segment: TranscriptSegment, draft: bool| {
        if draft && !req.drafts {
            return;
        }
        emit(Event::Text {
            segment: segment.clone(),
            draft,
        });
        if !draft && !segment.text.is_empty() {
            segments.push(segment);
        }
    };
    let mut process = |phrase: &mut Phrase, frame: &[f32]| -> Result<bool> {
        let speaking = match &mut vad {
            Some(model) => model.speech(frame)?,
            None => rms_level(frame) >= req.threshold.clamp(0.001, 0.1),
        };
        control.speech.store(speaking, SeqCst);
        Ok(phrase.push(frame, speaking, pause))
    };

    let result = (|| -> Result<()> {
        while !control.cancel.load(SeqCst) {
            if control.stop.load(SeqCst) {
                source.take();
            }
            let incoming = rx.recv_timeout(Duration::from_millis(32));
            let disconnected = matches!(incoming, Err(RecvTimeoutError::Disconnected));
            match incoming {
                Ok(packet) if !packet.is_empty() => {
                    control.queued.fetch_sub(packet.len(), SeqCst);
                    if let Some(wav) = writer.as_mut() {
                        for s in &packet {
                            wav.write_sample((s.clamp(-1., 1.) * 32767.) as i16)?;
                        }
                    }
                    if let Some(cli) = engine.tiny() {
                        // This flag drives the meter only. TinyASR runs its own
                        // Silero and end-of-turn detection on the original PCM.
                        control.speech.store(rms_level(&packet) >= 0.008, SeqCst);
                        phrase.cursor += packet.len();
                        pending.extend(packet);
                        if pending.len() >= RATE / 10 {
                            stream.feed(
                                cli,
                                &pending,
                                &req.recognition,
                                phrase.cursor,
                                false,
                                &mut publish,
                            )?;
                            pending.clear();
                        }
                        continue;
                    }
                    pending.extend(packet);
                    let n = pending.len() / FRAME * FRAME;
                    for frame in pending[..n].chunks_exact(FRAME) {
                        if process(&mut phrase, frame)? {
                            if let Some(segment) = phrase.decode(false, engine, &req.recognition)? {
                                publish(segment, false);
                            }
                        }
                    }
                    pending.drain(..n);
                }
                Ok(_) | Err(RecvTimeoutError::Disconnected) => {
                    if let Some(cli) = engine.tiny() {
                        stream.feed(
                            cli,
                            &pending,
                            &req.recognition,
                            phrase.cursor,
                            true,
                            &mut publish,
                        )?;
                    } else {
                        if !pending.is_empty() {
                            process(&mut phrase, &pending)?;
                        }
                        if let Some(segment) = phrase.decode(false, engine, &req.recognition)? {
                            publish(segment, false);
                        }
                    }
                    pending.clear();
                    if disconnected {
                        break;
                    }
                    continue;
                }
                Err(RecvTimeoutError::Timeout) => (),
            }
            // Catch up after a slow inference before requesting another preview.
            if req.drafts
                && !control.stop.load(SeqCst)
                && control.queued.load(SeqCst) < RATE / 5
                && phrase.due()
            {
                if let Some(segment) = phrase.decode(true, engine, &req.recognition)? {
                    publish(segment, true);
                }
            }
        }
        if let Some(wav) = writer.take() {
            wav.finalize()?;
        }
        Ok(())
    })();
    if let Some(cli) = engine.tiny() {
        stream.cancel(cli);
    }
    control.stop.store(true, SeqCst);
    drop(source);
    drop(writer);
    let mut audio_path = None;
    if req.save_audio {
        if control.cancel.load(SeqCst) || phrase.cursor == 0 {
            std::fs::remove_file(wav_path)?;
        } else {
            audio_path = Some(wav_path.to_string_lossy().into_owned());
        }
    }
    let error = result
        .err()
        .map(|e| format!("{e:#}"))
        .or_else(|| control.error.lock().take());
    Ok(LiveResult {
        duration_sec: phrase.cursor as f64 / RATE as f64,
        segments,
        audio_path,
        error,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    #[ignore = "Needs GIGAAM_SMOKE_WAV and local model weights"]
    fn speech_smoke() -> Result<()> {
        let path = std::env::var("GIGAAM_SMOKE_WAV")?;
        let (pcm, _) = crate::audio::decode::decode_to_mono_16k(std::path::Path::new(&path))?;
        let mut vad = Silero::load()?.context("Download Silero first")?;
        let mut phrase = Phrase::default();
        let mut cache = None;
        let id = std::env::var("GIGAAM_SMOKE_MODEL")?;
        let device = std::env::var("GIGAAM_SMOKE_DEVICE").unwrap_or("cpu".into());
        let engine = CachedEngine::get(&mut cache, &id, &device)?;
        println!("{}: {}", id, engine.provider);
        let options = Recognition {
            language: "ru".into(),
            translate: false,
        };
        let mut partial = false;
        for frame in pcm.chunks(FRAME) {
            phrase.push(frame, vad.speech(frame)?, RATE * 2);
            if !partial && phrase.due() {
                let draft = phrase.decode(true, engine, &options)?.unwrap();
                println!("draft: {}", draft.text);
                partial = true;
            }
        }
        assert!(partial);
        let end = phrase
            .decode(false, engine, &options)?
            .context("missing tail")?;
        println!("final: {}", end.text);
        assert!(!end.text.is_empty());
        assert_eq!(end.end, pcm.len() as f64 / RATE as f64);
        assert!(phrase.decode(false, engine, &options)?.is_none());
        Ok(())
    }

    #[test]
    fn pre_roll_pause_and_short_tail() {
        let mut p = Phrase::default();
        for _ in 0..50 {
            assert!(!p.push(&[0.; FRAME], false, 8000));
        }
        assert_eq!(p.samples.len(), FRAME * 8);
        for _ in 0..5 {
            assert!(!p.push(&[0.1; FRAME], true, 8000));
        }
        for _ in 0..15 {
            assert!(!p.push(&[0.; FRAME], false, 8000));
        }
        assert!(p.push(&[0.; FRAME], false, 8000));
        p.reset();
        assert_eq!(p.cursor, 71 * FRAME);
        assert!(p.samples.is_empty());
    }
    #[test]
    fn drafts_do_not_reset_time_and_long_speech_is_bounded() {
        let mut p = Phrase::default();
        for _ in 0..32 {
            assert!(!p.push(&[0.1; FRAME], true, 8000));
        }
        assert!(p.due());
        p.last_draft = p.samples.len();
        assert!(!p.due());
        while !p.push(&[0.1; FRAME], true, 8000) {}
        assert!(p.samples.len() < RATE * 15 + FRAME);
    }
}
