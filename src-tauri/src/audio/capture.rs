use crate::audio::decode::TARGET_SAMPLE_RATE;
use anyhow::{bail, Context, Result};
use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use cpal::{Sample, SampleFormat};
use serde::Serialize;
use std::sync::{
    atomic::{AtomicBool, AtomicU32, AtomicUsize, Ordering::SeqCst},
    mpsc::{sync_channel, Receiver, SyncSender},
    Arc,
};

#[derive(Debug, Clone, Serialize)]
pub struct AudioDeviceInfo {
    pub id: String,
    pub name: String,
    pub kind: &'static str,
}

pub fn list_audio_devices() -> Vec<AudioDeviceInfo> {
    let host = cpal::default_host();
    let mut list = Vec::new();
    #[cfg(target_os = "linux")]
    if let Ok(out) = std::process::Command::new("pactl")
        .args(["list", "short", "sources"])
        .output()
    {
        for line in String::from_utf8_lossy(&out.stdout).lines() {
            if let Some(name) = line.split_whitespace().nth(1) {
                let monitor = name.ends_with(".monitor");
                list.push(AudioDeviceInfo {
                    id: format!("pulse:{name}"),
                    name: format!(
                        "{} · {name}",
                        if monitor {
                            "Системный звук"
                        } else {
                            "Микрофон"
                        }
                    ),
                    kind: if monitor { "loopback" } else { "input" },
                });
            }
        }
        if list.iter().any(|d| d.kind == "input") {
            list.insert(
                0,
                AudioDeviceInfo {
                    id: "pulse:@DEFAULT_SOURCE@".into(),
                    name: "Микрофон по умолчанию".into(),
                    kind: "input",
                },
            );
            return list;
        }
    }

    if let Some(dev) = host.default_input_device() {
        list.push(AudioDeviceInfo {
            id: "default".into(),
            name: format!("По умолчанию · {}", dev.name().unwrap_or_default()),
            kind: "input",
        });
    }
    if let Ok(inputs) = host.input_devices() {
        for name in inputs.filter_map(|d| d.name().ok()) {
            list.push(AudioDeviceInfo {
                id: format!("input:{name}"),
                name: format!("Микрофон · {name}"),
                kind: "input",
            });
        }
    }
    #[cfg(windows)]
    if let Ok(outputs) = host.output_devices() {
        for name in outputs.filter_map(|d| d.name().ok()) {
            list.push(AudioDeviceInfo {
                id: format!("loopback:{name}"),
                name: format!("Системный звук · {name}"),
                kind: "loopback",
            });
        }
    }
    list
}

#[derive(Default)]
pub struct Control {
    pub stop: AtomicBool,
    pub cancel: AtomicBool,
    pub pause: AtomicBool,
    pub queued: AtomicUsize,
    pub captured: AtomicUsize,
    pub level: AtomicU32,
    pub speech: AtomicBool,
    pub error: parking_lot::Mutex<Option<String>>,
}

impl Control {
    fn fail(&self, error: String) {
        if !self.stop.swap(true, SeqCst) {
            *self.error.lock() = Some(error);
        }
    }
}

struct Sink {
    tx: SyncSender<Vec<f32>>,
    control: Arc<Control>,
    paused: bool,
    position: f64,
}

impl Sink {
    fn push<T: Sample>(&mut self, data: &[T], channels: usize, rate: u32)
    where
        f32: cpal::FromSample<T>,
    {
        if self.control.stop.load(SeqCst) || data.is_empty() {
            return;
        }
        let pause = self.control.pause.load(SeqCst);
        if pause && self.paused {
            return;
        }
        self.paused = pause;
        let mut pcm = Vec::with_capacity(data.len() / channels);
        // An empty packet marks a pause and commits the phrase before it.
        if !pause {
            let frame_count = data.len() / channels;
            let mono = |index: usize| {
                data[index * channels..(index + 1) * channels]
                    .iter()
                    .map(|&s| s.to_sample::<f32>())
                    .sum::<f32>()
                    / channels as f32
            };
            while self.position < frame_count as f64 {
                let index = self.position as usize;
                let frac = self.position.fract() as f32;
                let a = mono(index);
                pcm.push(if frac == 0.0 || index + 1 == frame_count {
                    a
                } else {
                    a + (mono(index + 1) - a) * frac
                });
                self.position += rate as f64 / TARGET_SAMPLE_RATE as f64;
            }
            self.position -= frame_count as f64;
            if pcm.is_empty() {
                return;
            }
        }
        let len = pcm.len();
        let rms = crate::asr::vad::rms_level(&pcm);
        self.control.queued.fetch_add(len, SeqCst);
        if self.tx.try_send(pcm).is_err() {
            self.control.queued.fetch_sub(len, SeqCst);
            self.control.fail("Распознавание не успевает за записью. Попробуйте меньшую модель или отключите черновики.".into());
        } else {
            self.control
                .level
                .store((8.0 * rms).min(1.0).to_bits(), SeqCst);
            self.control.captured.fetch_add(len, SeqCst);
        }
    }
}

pub enum Source {
    Cpal(cpal::Stream),
    #[cfg(target_os = "linux")]
    Pulse(std::process::Child),
}

impl Drop for Source {
    fn drop(&mut self) {
        match self {
            Self::Cpal(stream) => {
                let _ = stream.pause();
            }
            #[cfg(target_os = "linux")]
            Self::Pulse(child) => {
                let _ = child.kill();
                let _ = child.wait();
            }
        }
    }
}

pub fn open(id: &str, control: Arc<Control>) -> Result<(Source, Receiver<Vec<f32>>)> {
    let (tx, rx) = sync_channel(1024);
    let mut sink = Sink {
        tx,
        control: control.clone(),
        paused: false,
        position: 0.0,
    };
    #[cfg(target_os = "linux")]
    if let Some(name) = id.strip_prefix("pulse:") {
        use std::{
            io::Read,
            process::{Command, Stdio},
        };
        let mut child = Command::new("parec")
            .args([
                "--raw",
                "--rate=16000",
                "--channels=1",
                "--format=float32le",
                "--latency-msec=32",
            ])
            .arg(format!("--device={name}"))
            .stdout(Stdio::piped())
            .spawn()
            .context("Установите pulseaudio-utils для записи")?;
        let mut pipe = child.stdout.take().unwrap();
        std::thread::spawn(move || {
            let mut buf = [0; 2048];
            while pipe.read_exact(&mut buf).is_ok() {
                let samples: [f32; 512] = std::array::from_fn(|i| {
                    f32::from_le_bytes(buf[4 * i..4 * i + 4].try_into().unwrap())
                });
                sink.push(&samples, 1, TARGET_SAMPLE_RATE);
                if control.stop.load(SeqCst) {
                    return;
                }
            }
            control.fail("Прерван поток PulseAudio. Проверьте источник звука.".into());
        });
        return Ok((Source::Pulse(child), rx));
    }

    let host = cpal::default_host();
    let (device, config) = if id == "default" {
        let dev = host.default_input_device().context("Микрофон не найден")?;
        let config = dev.default_input_config()?;
        (dev, config)
    } else if let Some(name) = id.strip_prefix("input:") {
        let dev = host
            .input_devices()?
            .find(|d| d.name().as_deref().ok() == Some(name))
            .context("Выбранный микрофон недоступен")?;
        let config = dev.default_input_config()?;
        (dev, config)
    } else if cfg!(windows) && id.starts_with("loopback:") {
        let dev = host
            .output_devices()?
            .find(|d| d.name().as_deref().ok() == Some(&id[9..]))
            .context("Устройство вывода недоступно")?;
        let config = dev.default_output_config()?;
        (dev, config)
    } else {
        bail!("Выберите источник звука");
    };
    let channels = config.channels() as usize;
    let rate = config.sample_rate().0;
    let err = move |e: cpal::StreamError| control.fail(e.to_string());
    macro_rules! build {
        ($t:ty) => {
            device.build_input_stream(
                &config.config(),
                move |data: &[$t], _| sink.push(data, channels, rate),
                err,
                None,
            )?
        };
    }
    let stream = match config.sample_format() {
        SampleFormat::F32 => build!(f32),
        SampleFormat::I16 => build!(i16),
        SampleFormat::U16 => build!(u16),
        SampleFormat::I32 => build!(i32),
        SampleFormat::U32 => build!(u32),
        SampleFormat::F64 => build!(f64),
        SampleFormat::I8 => build!(i8),
        SampleFormat::U8 => build!(u8),
        fmt => bail!("Формат звука {fmt} не поддерживается"),
    };
    stream.play()?;
    Ok((Source::Cpal(stream), rx))
}

#[test]
fn stereo_i16_and_fractional_clock() {
    let (tx, rx) = sync_channel(100);
    let mut sink = Sink {
        tx,
        control: Arc::default(),
        paused: false,
        position: 0.0,
    };
    for _ in 0..100 {
        sink.push(&[16384_i16; 882], 2, 44100);
    }
    let audio: Vec<_> = rx.try_iter().flatten().collect();
    assert!(audio.len().abs_diff(16000) <= 1);
    assert!(audio.iter().all(|&s| s == 0.5));
}

#[test]
fn clock_tracks_accepted_audio_before_inference_and_skips_pauses() {
    let (tx, rx) = sync_channel(3);
    let control = Arc::new(Control::default());
    let mut sink = Sink {
        tx,
        control: control.clone(),
        paused: false,
        position: 0.0,
    };
    sink.push(&[0.0625f32; 512], 1, TARGET_SAMPLE_RATE);
    assert_eq!(f32::from_bits(control.level.load(SeqCst)), 0.5);
    control.pause.store(true, SeqCst);
    for _ in 0..10 {
        sink.push(&[0.5f32; 512], 1, TARGET_SAMPLE_RATE);
    }
    assert_eq!(control.captured.load(SeqCst), 512);
    control.pause.store(false, SeqCst);
    sink.push(&[0.1f32; 512], 1, TARGET_SAMPLE_RATE);
    sink.push(&[0.1f32; 512], 1, TARGET_SAMPLE_RATE);
    assert!(control.stop.load(SeqCst));
    assert_eq!(control.captured.load(SeqCst), 1024);
    assert_eq!(control.queued.load(SeqCst), 1024);
    assert_eq!(
        rx.try_iter().map(|p| p.len()).collect::<Vec<_>>(),
        [512, 0, 512]
    );
}
