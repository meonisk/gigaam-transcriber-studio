use crate::export::{export_transcript, TranscriptSegment};
use crate::storage;
use anyhow::{anyhow, Result};
use chrono::Utc;
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SavedTranscript {
    pub id: String,
    pub title: String,
    pub audio_path: Option<String>,
    pub model_id: String,
    pub duration_sec: f64,
    pub created_at: String,
    pub updated_at: String,
    pub exported_formats: Vec<String>,
    pub exported_dir: Option<String>,
    pub segments: Vec<TranscriptSegment>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct BatchExportResult {
    pub output_dir: String,
    pub files: Vec<String>,
}

pub fn default_output_dir() -> PathBuf {
    let dir = storage::data_root().join("transcripts");
    let _ = std::fs::create_dir_all(&dir);
    dir
}

pub fn library_dir() -> PathBuf {
    let dir = default_output_dir().join(".library");
    let _ = std::fs::create_dir_all(&dir);
    dir
}

fn sanitize_filename(name: &str) -> String {
    let cleaned: String = name
        .chars()
        .map(|c| match c {
            '<' | '>' | ':' | '"' | '/' | '\\' | '|' | '?' | '*' => '_',
            _ => c,
        })
        .collect();
    let trimmed = cleaned.trim().trim_matches('.');
    if trimmed.is_empty() {
        "transcript".to_string()
    } else {
        trimmed.to_string()
    }
}

impl SavedTranscript {
    fn map_paths(&mut self, map: impl Fn(&str) -> String) {
        for value in [&mut self.audio_path, &mut self.exported_dir]
            .into_iter()
            .flatten()
        {
            *value = map(value);
        }
    }

    fn resolve_paths(&mut self) {
        if let Some(root) = storage::portable_dir() {
            self.map_paths(|path| storage::unpack_path(path, root));
            // Older versions saved the absolute path of recordings they made.
            if uuid::Uuid::parse_str(&self.id).is_ok() {
                let relative = Path::new("transcripts/.library").join(format!("{}.wav", self.id));
                if self
                    .audio_path
                    .as_deref()
                    .is_some_and(|p| Path::new(p).ends_with(&relative))
                    && root.join(&relative).is_file()
                {
                    self.audio_path = Some(root.join(relative).to_string_lossy().into_owned());
                }
            }
        }
    }
}

pub fn save_library_item(mut item: SavedTranscript) -> Result<SavedTranscript> {
    if item.id.contains("..") || item.id.contains('/') || item.id.contains('\\') {
        return Err(anyhow!("Invalid transcript id"));
    }
    item.updated_at = Utc::now().to_rfc3339();
    if item.created_at.is_empty() {
        item.created_at = item.updated_at.clone();
    }
    let path = library_dir().join(format!("{}.json", item.id));
    let tmp = library_dir().join(format!("{}.json.tmp", item.id));
    if let Some(root) = storage::portable_dir() {
        item.map_paths(|path| storage::pack_path(path, root));
    }
    std::fs::write(&tmp, serde_json::to_string_pretty(&item)?)?;
    std::fs::rename(&tmp, &path)?;
    item.resolve_paths();
    Ok(item)
}

pub fn list_library_items() -> Vec<SavedTranscript> {
    let dir = library_dir();
    let mut items = Vec::new();
    if let Ok(entries) = std::fs::read_dir(&dir) {
        for entry in entries.flatten() {
            let p = entry.path();
            if p.extension().and_then(|e| e.to_str()) == Some("json") {
                if let Ok(raw) = std::fs::read_to_string(&p) {
                    if let Ok(mut item) = serde_json::from_str::<SavedTranscript>(&raw) {
                        item.resolve_paths();
                        items.push(item);
                    }
                }
            }
        }
    }
    items.sort_by(|a, b| b.updated_at.cmp(&a.updated_at));
    items
}

// On WebKitGTK the media element delegates URLs to GStreamer, which cannot
// open Tauri's asset:// scheme. Only return media associated with this entry.
#[cfg(target_os = "linux")]
#[tauri::command]
pub async fn editor_audio(id: String) -> Result<tauri::ipc::Response, String> {
    use tokio::io::AsyncReadExt;
    const LIMIT: u64 = 128 * 1024 * 1024;
    let id = uuid::Uuid::parse_str(&id).map_err(|e| e.to_string())?;
    let dir = library_dir();
    let missing = || "Не найден звуковой файл записи".to_string();
    let json = tokio::fs::read(dir.join(format!("{id}.json")))
        .await
        .map_err(|_| missing())?;
    let mut entry: SavedTranscript = serde_json::from_slice(&json).map_err(|_| missing())?;
    entry.resolve_paths();
    let path = PathBuf::from(entry.audio_path.ok_or_else(missing)?);
    let extension = path
        .extension()
        .and_then(|ext| ext.to_str())
        .unwrap_or_default()
        .to_ascii_lowercase();
    if !matches!(
        extension.as_str(),
        "wav" | "flac" | "ogg" | "mp3" | "m4a" | "aac" | "mp4" | "mkv" | "webm"
    ) {
        return Err(missing());
    }
    let file = tokio::fs::File::open(&path).await.map_err(|_| missing())?;
    let meta = file.metadata().await.map_err(|_| missing())?;
    let too_large = "Для прослушивания файла больше 128 МБ откройте его во внешнем плеере";
    if !meta.is_file() || meta.len() > LIMIT {
        return Err(too_large.into());
    }
    let mut bytes = Vec::with_capacity(meta.len() as usize);
    file.take(LIMIT + 1)
        .read_to_end(&mut bytes)
        .await
        .map_err(|_| missing())?;
    if bytes.len() as u64 > LIMIT {
        return Err(too_large.into());
    }
    Ok(tauri::ipc::Response::new(bytes))
}

pub fn delete_library_item(id: &str) -> Result<()> {
    if id.contains("..") || id.contains('/') || id.contains('\\') {
        return Err(anyhow!("Invalid transcript id"));
    }
    let path = library_dir().join(format!("{}.json", id));
    if path.exists() {
        // Only a UUID-named recording created in this library belongs to us.
        let recording = library_dir().join(format!("{}.wav", id));
        if uuid::Uuid::parse_str(id).is_ok() && recording.is_file() {
            let mut item: SavedTranscript = serde_json::from_slice(&std::fs::read(&path)?)?;
            item.resolve_paths();
            if item.audio_path.as_deref().map(Path::new) == Some(recording.as_path()) {
                std::fs::remove_file(recording)?;
            }
        }
        std::fs::remove_file(&path)?;
    }
    Ok(())
}

/// Export one transcript into multiple formats at once inside `output_dir`.
pub fn export_multi_formats(
    base_name: &str,
    segments: &[TranscriptSegment],
    formats: &[String],
    output_dir: Option<&Path>,
) -> Result<BatchExportResult> {
    let dir = output_dir
        .map(|p| p.to_path_buf())
        .unwrap_or_else(default_output_dir);
    std::fs::create_dir_all(&dir)?;

    let stem = sanitize_filename(
        Path::new(base_name)
            .file_stem()
            .and_then(|s| s.to_str())
            .unwrap_or(base_name),
    );

    let mut written = Vec::new();
    for fmt in formats {
        let ext = fmt.to_lowercase();
        if !matches!(ext.as_str(), "txt" | "srt" | "json" | "docx") {
            continue;
        }
        let target = dir.join(format!("{}.{}", stem, ext));
        export_transcript(segments, &ext, &target)?;
        written.push(target.to_string_lossy().to_string());
    }

    Ok(BatchExportResult {
        output_dir: dir.to_string_lossy().to_string(),
        files: written,
    })
}
