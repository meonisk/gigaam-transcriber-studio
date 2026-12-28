pub mod catalog;
pub mod gigaam;
pub mod mel;
pub mod tiny;
pub mod vad;

use anyhow::{bail, Context, Result};
use serde::Deserialize;
use transcribe_cpp::{Backend, Model, ModelOptions, RunOptions, Task, TimestampKind};

#[derive(Clone, Debug, Default, Deserialize, serde::Serialize)]
#[serde(rename_all = "camelCase", default)]
pub struct Recognition {
    pub language: String,
    pub translate: bool,
}

enum Engine {
    Onnx(Box<gigaam::GigaAmEngine>),
    Gguf(transcribe_cpp::Session),
    Tiny(tiny::Tiny),
}

pub struct CachedEngine {
    pub model_id: String,
    pub device_pref: String,
    pub provider: String,
    engine: Engine,
}

impl CachedEngine {
    pub fn get<'a>(cache: &'a mut Option<Self>, id: &str, device: &str) -> Result<&'a mut Self> {
        let restart = cache
            .as_mut()
            .and_then(Self::tiny)
            .is_some_and(|cli| !cli.alive());
        if restart
            || cache
                .as_ref()
                .is_none_or(|c| c.model_id != id || c.device_pref != device)
        {
            let spec = catalog::find_model(id).context("Неизвестная модель")?;
            if !spec.downloaded || spec.decoder == "vad" {
                bail!("Выберите скачанную модель распознавания в разделе «Модели и GPU»");
            }
            *cache = None;
            let (engine, provider) = if spec.decoder == "tinyasr" {
                (
                    Engine::Tiny(tiny::Tiny::load(&spec)?),
                    "TinyASR INT4 · CPU".to_string(),
                )
            } else if spec.decoder == "gguf" {
                let path = catalog::model_dir(id).join(&spec.files[0].filename);
                let backend = match device {
                    "cpu" => Backend::Cpu,
                    "vulkan" => Backend::Vulkan,
                    _ => Backend::Auto,
                };
                let load = |backend| -> Result<_> {
                    let model = Model::load_with(
                        &path,
                        &ModelOptions {
                            backend,
                            ..Default::default()
                        },
                    )?;
                    Ok((
                        Engine::Gguf(model.session()?),
                        format!("GGUF · {}", model.backend()),
                    ))
                };
                match load(backend) {
                    Err(_) if backend != Backend::Cpu => load(Backend::Cpu)?,
                    result => result?,
                }
            } else {
                let model = gigaam::GigaAmEngine::load(id, device)?;
                let provider = model.active_provider.clone();
                (Engine::Onnx(Box::new(model)), provider)
            };
            *cache = Some(Self {
                model_id: id.into(),
                device_pref: device.into(),
                provider,
                engine,
            });
        }
        Ok(cache.as_mut().unwrap())
    }

    pub fn tiny(&mut self) -> Option<&mut tiny::Tiny> {
        match &mut self.engine {
            Engine::Tiny(cli) => Some(cli),
            _ => None,
        }
    }

    pub fn transcribe(&mut self, pcm: &[f32], options: &Recognition) -> Result<String> {
        if pcm.len() < 320 {
            return Ok(String::new());
        }
        match &mut self.engine {
            Engine::Tiny(cli) => Ok(cli
                .file(pcm, options, 0.0, pcm.len() as f64 / 16000.0)?
                .into_iter()
                .map(|s| s.text)
                .collect::<Vec<_>>()
                .join(" ")),
            Engine::Onnx(model) => model.transcribe_chunk(pcm),
            Engine::Gguf(session) => {
                let language = if self.model_id.starts_with("parakeet") {
                    None
                } else if options.language.is_empty() && self.model_id.starts_with("canary") {
                    Some("ru".to_owned())
                } else {
                    (!options.language.is_empty()).then(|| options.language.clone())
                };
                let mut opts = RunOptions {
                    language,
                    timestamps: TimestampKind::None,
                    ..Default::default()
                };
                if options.translate {
                    opts.task = Task::Translate;
                    opts.target_language = Some("en".to_owned());
                }
                Ok(session.run(pcm, &opts)?.text.trim().to_owned())
            }
        }
    }
}
