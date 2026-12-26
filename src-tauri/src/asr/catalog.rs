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

pub fn data_root() -> PathBuf {
    #[cfg(windows)]
    if let Some(dir) = std::env::current_exe()
        .ok()
        .and_then(|e| e.parent().map(PathBuf::from))
    {
        if std::fs::create_dir_all(dir.join("models")).is_ok() {
            return dir;
        }
    }
    dirs::data_local_dir()
        .or_else(dirs::home_dir)
        .unwrap_or_else(|| PathBuf::from("."))
        .join("GigaAM-Transcriber")
}

pub fn models_root_dir() -> PathBuf {
    data_root().join("models")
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

pub fn catalog() -> Vec<ModelSpec> {
    let mut models: Vec<ModelSpec> =
        serde_json::from_str(include_str!("catalog.json")).expect("invalid bundled model catalog");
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
