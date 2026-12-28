use serde::{Deserialize, Serialize};
use std::path::PathBuf;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ModelFile {
    pub filename: String,
    pub url: String,
    pub bytes: u64,
    pub sha256: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct ModelSpec {
    pub id: String,
    pub name: String,
    pub family: String,
    pub decoder: String,
    pub languages: Vec<String>,
    pub punctuation: bool,
    pub badge: String,
    pub description: String,
    pub files: Vec<ModelFile>,
    #[serde(default)]
    pub downloaded: bool,
    #[serde(default)]
    pub total_size_mb: u64,
}

pub fn models_root_dir() -> PathBuf {
    crate::storage::data_root().join("models")
}

pub fn model_dir(model_id: &str) -> PathBuf {
    models_root_dir().join(model_id)
}

pub fn is_model_downloaded(spec: &ModelSpec) -> bool {
    let dir = model_dir(&spec.id);
    spec.files.iter().all(|f| {
        dir.join(&f.filename)
            .metadata()
            .is_ok_and(|m| m.is_file() && m.len() == f.bytes)
    })
}

// Language codes are the runtime's text_config values (including script
// variants), not merely the components of a model's filename.
fn tinyasr_packs() -> Vec<ModelSpec> {
    #[derive(Deserialize)]
    struct Weight {
        bytes: u64,
        sha256: String,
    }
    #[derive(Deserialize)]
    struct Pack {
        pack: String,
        languages: Vec<String>,
        #[serde(flatten)]
        weight: Weight,
    }
    #[derive(Deserialize)]
    struct Registry {
        revision: String,
        vad: Weight,
        packs: Vec<Pack>,
    }
    let registry: Registry = serde_json::from_str(include_str!("tinyasr.json"))
        .expect("invalid bundled TinyASR catalog");
    let file = |filename: String, weight: &Weight| ModelFile {
        url: format!(
            "https://huggingface.co/TelegramMessenger/TinyASR/resolve/{}/models/{filename}",
            registry.revision
        ),
        filename,
        bytes: weight.bytes,
        sha256: weight.sha256.clone(),
    };
    let vad = file("silero_vad.onnx.gz".into(), &registry.vad);
    registry.packs.into_iter().map(|p| {
        let primary = p.pack == "en-ru-uk";
        let codes = if primary { "RU / EN / UK".into() } else { p.pack.to_uppercase().replace('-', " / ") };
        ModelSpec {
            id: format!("tinyasr-{}", p.pack),
            name: format!("TinyASR · {codes}"),
            family: "TinyASR".into(),
            decoder: "tinyasr".into(),
            languages: p.languages,
            punctuation: true,
            badge: if primary { "Для диктовки на CPU" } else { "Потоковая" }.into(),
            description: if primary {
                "Русский, английский и украинский. Для Live и диктовки без видеокарты. Если говорите на одном языке, выберите его вручную."
            } else {
                "Потоковая диктовка и расшифровка файлов без видеокарты. Детектор речи входит в пакет."
            }.into(),
            files: vec![file(format!("{}.tzf.gz", p.pack), &p.weight), vad.clone()],
            downloaded: false,
            total_size_mb: 0,
        }
    }).collect()
}

pub fn catalog() -> Vec<ModelSpec> {
    let mut models: Vec<ModelSpec> =
        serde_json::from_str(include_str!("catalog.json")).expect("invalid bundled model catalog");
    let first_other = models.iter().take_while(|m| m.family == "GigaAM").count();
    models.splice(first_other..first_other, tinyasr_packs());
    for m in &mut models {
        m.total_size_mb = (m.files.iter().map(|f| f.bytes).sum::<u64>() + 524288) / 1048576;
        m.downloaded = is_model_downloaded(m);
    }
    models
}

pub fn find_model(id: &str) -> Option<ModelSpec> {
    catalog().into_iter().find(|m| m.id == id)
}

#[test]
fn catalog_order_and_files() {
    let models = catalog();
    let mut ids = std::collections::HashSet::new();
    assert_eq!(
        models.iter().take_while(|m| m.family == "GigaAM").count(),
        6
    );
    assert_eq!(models[6].id, "tinyasr-en-ru-uk");
    assert_eq!(models[6].languages, ["en", "ru", "uk"]);
    assert_eq!(models.iter().filter(|m| m.decoder == "tinyasr").count(), 38);
    for m in &models {
        assert!(ids.insert(m.id.as_str()));
        assert!(m.total_size_mb > 0);
        for f in &m.files {
            assert!(f.url.starts_with("https://") && !f.filename.contains(['/', '\\']));
            assert_eq!(f.sha256.len(), 64);
        }
        if m.decoder == "gguf" {
            assert!(m.languages.iter().any(|l| l == "ru"));
            assert!(m.files[0].filename.ends_with(".gguf"));
        }
        if m.decoder == "tinyasr" {
            assert!(!m.languages.is_empty());
            assert_eq!(m.files.len(), 2);
            assert!(m.files[0].filename.ends_with(".tzf.gz"));
            assert_eq!(m.files[1].filename, "silero_vad.onnx.gz");
            for f in &m.files {
                assert!(f.url.contains("/TelegramMessenger/TinyASR/resolve/"));
                assert!(f.sha256.bytes().all(|b| b.is_ascii_hexdigit()));
            }
        }
    }
    for id in [
        "parakeet-ultra",
        "qwen3-asr-1.7b",
        "parakeet-tdt-0.6b-v3",
        "canary-1b-v2",
        "whisper-large-v3",
        "whisper-large-v3-turbo",
    ] {
        assert!(ids.contains(id));
    }
}
