use crate::asr::catalog::{find_model, model_dir};
use anyhow::{anyhow, Context, Result};
use futures_util::StreamExt;
use serde::Serialize;
use sha2::{Digest, Sha256};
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
        .user_agent(concat!("GigaAM-Transcriber/", env!("CARGO_PKG_VERSION")))
        .connect_timeout(std::time::Duration::from_secs(20))
        .build()?;

    let total: u64 = spec.files.iter().map(|f| f.bytes).sum();
    let mut completed = 0;
    for file in &spec.files {
        if !file.url.starts_with("https://") {
            return Err(anyhow!(
                "Refusing insecure download URL for {}",
                file.filename
            ));
        }

        let dest = dir.join(&file.filename);
        if dest.metadata().is_ok_and(|m| m.len() == file.bytes) {
            completed += file.bytes;
            continue;
        }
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

        let total_bytes = file.bytes;
        let mut hash = Sha256::new();
        let mut out = tokio::fs::File::create(&tmp).await?;
        let mut stream = resp.bytes_stream();
        let mut downloaded: u64 = 0;
        let mut last_emit: u64 = 0;

        let write_res: Result<()> = async {
            while let Some(chunk) = stream.next().await {
                let chunk = chunk?;
                if downloaded + chunk.len() as u64 > total_bytes {
                    return Err(anyhow!(
                        "Размер {} превышает указанный в каталоге",
                        file.filename
                    ));
                }
                hash.update(&chunk);
                out.write_all(&chunk).await?;
                downloaded += chunk.len() as u64;

                if downloaded - last_emit >= 256 * 1024 || downloaded == total_bytes {
                    last_emit = downloaded;
                    let overall_pct = ((completed + downloaded) as f32 / total as f32) * 100.0;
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
            if downloaded != total_bytes || file.sha256 != format!("{:x}", hash.finalize()) {
                return Err(anyhow!(
                    "Файл {} повреждён. Повторите загрузку.",
                    file.filename
                ));
            }
            Ok(())
        }
        .await;

        drop(out);
        if let Err(e) = write_res {
            let _ = tokio::fs::remove_file(&tmp).await;
            return Err(e);
        }

        tokio::fs::rename(&tmp, &dest).await?;
        completed += downloaded;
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
    if dir.is_dir() {
        for file in spec.files {
            for name in [file.filename.clone(), format!("{}.part", file.filename)] {
                let path = dir.join(name);
                if path.is_file() {
                    std::fs::remove_file(path)?;
                }
            }
        }
        if dir.read_dir()?.next().is_none() {
            std::fs::remove_dir(dir)?;
        }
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
