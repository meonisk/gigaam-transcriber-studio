use crate::asr::catalog::{find_model, model_dir};
use anyhow::{anyhow, Context, Result};
use futures_util::StreamExt;
use serde::Serialize;
use tauri::{AppHandle, Emitter};
use tokio::io::AsyncWriteExt;

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DownloadProgressEvent {
    pub model_id: String,
    pub filename: String,
    pub downloaded_bytes: u64,
    pub total_bytes: u64,
    pub percent: f32,
    pub done: bool,
}

pub async fn download_model(app: &AppHandle, model_id: &str) -> Result<String> {
    // Strict allowlist lookup prevents path traversal
    let spec = find_model(model_id).ok_or_else(|| anyhow!("Model not found: {}", model_id))?;
    let dir = model_dir(&spec.id);
    tokio::fs::create_dir_all(&dir)
        .await
        .with_context(|| format!("Failed to create model directory {:?}", dir))?;

    let client = reqwest::Client::builder()
        .user_agent("GigaAM-Transcriber/2.0")
        .connect_timeout(std::time::Duration::from_secs(20))
        .build()?;

    let total_files = spec.files.len();
    for (idx, file) in spec.files.iter().enumerate() {
        if !file.url.starts_with("https://") {
            return Err(anyhow!("Refusing insecure download URL for {}", file.filename));
        }

        let dest = dir.join(&file.filename);
        let tmp = dir.join(format!("{}.part", file.filename));

        let resp = client
            .get(&file.url)
            .send()
            .await
            .with_context(|| format!("Failed to request {}", file.url))?;

        if !resp.status().is_success() {
            return Err(anyhow!(
                "HTTP {} while downloading {}",
                resp.status(),
                file.filename
            ));
        }

        let total_bytes = resp.content_length().unwrap_or(file.size_mb * 1024 * 1024);
        let mut out = tokio::fs::File::create(&tmp).await?;
        let mut stream = resp.bytes_stream();
        let mut downloaded: u64 = 0;
        let mut last_emit: u64 = 0;

        let write_res: Result<()> = async {
            while let Some(chunk) = stream.next().await {
                let chunk = chunk?;
                out.write_all(&chunk).await?;
                downloaded += chunk.len() as u64;

                if downloaded - last_emit >= 256 * 1024 || downloaded == total_bytes {
                    last_emit = downloaded;
                    let file_pct = if total_bytes > 0 {
                        (downloaded as f32 / total_bytes as f32).min(1.0)
                    } else {
                        0.0
                    };
                    let overall_pct = ((idx as f32 + file_pct) / total_files as f32) * 100.0;
                    let _ = app.emit(
                        "model-download-progress",
                        DownloadProgressEvent {
                            model_id: spec.id.clone(),
                            filename: file.filename.clone(),
                            downloaded_bytes: downloaded,
                            total_bytes,
                            percent: overall_pct,
                            done: false,
                        },
                    );
                }
            }
            out.flush().await?;
            Ok(())
        }
        .await;

        drop(out);
        if let Err(e) = write_res {
            let _ = tokio::fs::remove_file(&tmp).await;
            return Err(e);
        }

        tokio::fs::rename(&tmp, &dest).await?;
    }

    let _ = app.emit(
        "model-download-progress",
        DownloadProgressEvent {
            model_id: spec.id.clone(),
            filename: String::new(),
            downloaded_bytes: 0,
            total_bytes: 0,
            percent: 100.0,
            done: true,
        },
    );

    Ok(dir.to_string_lossy().to_string())
}

pub fn delete_model(model_id: &str) -> Result<()> {
    // Strict allowlist check: never delete arbitrary filesystem paths
    let spec = find_model(model_id).ok_or_else(|| anyhow!("Unknown model id: {}", model_id))?;
    let dir = model_dir(&spec.id);
    if dir.exists() {
        std::fs::remove_dir_all(&dir)?;
    }
    Ok(())
}

pub fn dir_size_bytes(path: &std::path::Path) -> u64 {
    if !path.exists() {
        return 0;
    }
    let mut total = 0u64;
    if let Ok(entries) = std::fs::read_dir(path) {
        for entry in entries.flatten() {
            let p = entry.path();
            if p.is_dir() {
                total += dir_size_bytes(&p);
            } else if let Ok(meta) = entry.metadata() {
                total += meta.len();
            }
        }
    }
    total
}
