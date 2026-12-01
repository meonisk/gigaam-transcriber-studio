use crate::export::{export_transcript, TranscriptSegment};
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

/// Default output directory: `<exe_dir>/transcripts` in portable mode, else `%LOCALAPPDATA%/GigaAM-Transcriber/transcripts`.
pub fn default_output_dir() -> PathBuf {
    if let Ok(exe) = std::env::current_exe() {
        if let Some(exe_dir) = exe.parent() {
            let portable = exe_dir.join("transcripts");
            if std::fs::create_dir_all(&portable).is_ok() {
                return portable;
            }
        }
    }
    let base = dirs::data_local_dir()
        .or_else(dirs::home_dir)
        .unwrap_or_else(|| PathBuf::from("."));
    let dir = base.join("GigaAM-Transcriber").join("transcripts");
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
    std::fs::write(&tmp, serde_json::to_string_pretty(&item)?)?;
    std::fs::rename(&tmp, &path)?;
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
                    if let Ok(item) = serde_json::from_str::<SavedTranscript>(&raw) {
                        items.push(item);
                    }
                }
            }
        }
    }
    items.sort_by(|a, b| b.updated_at.cmp(&a.updated_at));
    items
}

pub fn delete_library_item(id: &str) -> Result<()> {
    if id.contains("..") || id.contains('/') || id.contains('\\') {
        return Err(anyhow!("Invalid transcript id"));
    }
    let path = library_dir().join(format!("{}.json", id));
    if path.exists() {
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
