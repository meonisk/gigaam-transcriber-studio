use crate::asr::catalog::{self, ModelSpec};
use crate::asr::gigaam::GigaAmEngine;
use crate::audio::capture::{list_audio_devices, start_live_capture, AudioDeviceInfo};
use crate::audio::decode::stream_decode_chunks;
use crate::export::{export_transcript, TranscriptSegment};
use crate::gpu::{query_gpu_info, GpuInfo};
use crate::library::{
    self, BatchExportResult, SavedTranscript,
};
use crate::models;
use parking_lot::Mutex;
use serde::{Deserialize, Serialize};
use std::path::PathBuf;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};
use std::time::Instant;
use tauri::{AppHandle, Emitter, State};
use uuid::Uuid;

pub struct CachedEngine {
    pub model_id: String,
    pub device_pref: String,
    pub engine: GigaAmEngine,
}

pub struct AppState {
    pub live_stop: Mutex<Option<Arc<AtomicBool>>>,
    pub cancel_job: Mutex<Option<Arc<AtomicBool>>>,
    pub cached_engine: Arc<Mutex<Option<CachedEngine>>>,
}

impl Default for AppState {
    fn default() -> Self {
        Self {
            live_stop: Mutex::new(None),
            cancel_job: Mutex::new(None),
            cached_engine: Arc::new(Mutex::new(None)),
        }
    }
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct StorageInfo {
    pub models_dir: String,
    pub portable: bool,
    pub total_size_mb: f64,
    pub loaded_model_id: Option<String>,
    pub loaded_provider: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct TranscribeRequest {
    pub job_id: String,
    pub file_path: String,
    pub model_id: String,
    pub device: String,
    pub target_sec: Option<f64>,
    pub max_sec: Option<f64>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct TranscribeProgressEvent {
    pub job_id: String,
    pub stage: String,
    pub percent: f32,
    pub current_chunk: usize,
    pub total_chunks: usize,
    pub provider: String,
    pub rtf: f64,
    pub eta_sec: Option<f64>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct TranscribeSegmentEvent {
    pub job_id: String,
    pub segment: TranscriptSegment,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct TranscribeResult {
    pub job_id: String,
    pub file_path: String,
    pub duration_sec: f64,
    pub elapsed_sec: f64,
    pub rtf: f64,
    pub provider: String,
    pub cancelled: bool,
    pub segments: Vec<TranscriptSegment>,
}

#[tauri::command]
pub fn get_gpu_info() -> GpuInfo {
    query_gpu_info()
}

#[tauri::command]
pub fn get_models() -> Vec<ModelSpec> {
    catalog::catalog()
}

#[tauri::command]
pub fn get_storage_info(state: State<AppState>) -> StorageInfo {
    let dir = catalog::models_root_dir();
    let portable = std::env::current_exe()
        .ok()
        .and_then(|e| e.parent().map(|p| dir.starts_with(p)))
        .unwrap_or(false);
    let total_bytes = models::dir_size_bytes(&dir);
    let guard = state.cached_engine.lock();
    let (loaded_model_id, loaded_provider) = match guard.as_ref() {
        Some(c) => (Some(c.model_id.clone()), Some(c.engine.active_provider.clone())),
        None => (None, None),
    };
    StorageInfo {
        models_dir: dir.to_string_lossy().to_string(),
        portable,
        total_size_mb: total_bytes as f64 / (1024.0 * 1024.0),
        loaded_model_id,
        loaded_provider,
    }
}

#[tauri::command]
pub fn unload_model(state: State<AppState>) {
    let mut guard = state.cached_engine.lock();
    *guard = None;
}

#[tauri::command]
pub fn open_models_dir() -> Result<(), String> {
    let dir = catalog::models_root_dir();
    let _ = std::fs::create_dir_all(&dir);
    #[cfg(target_os = "windows")]
    {
        std::process::Command::new("explorer")
            .arg(&dir)
            .spawn()
            .map_err(|e| e.to_string())?;
    }
    Ok(())
}

#[tauri::command]
pub async fn download_model(app: AppHandle, model_id: String) -> Result<String, String> {
    models::download_model(&app, &model_id)
        .await
        .map_err(|e| e.to_string())
}

#[tauri::command]
pub fn delete_model(state: State<AppState>, model_id: String) -> Result<(), String> {
    // Unload from VRAM/RAM if deleting the currently loaded model
    {
        let mut guard = state.cached_engine.lock();
        if guard.as_ref().map(|c| c.model_id.as_str()) == Some(model_id.as_str()) {
            *guard = None;
        }
    }
    models::delete_model(&model_id).map_err(|e| e.to_string())
}

#[tauri::command]
pub fn get_audio_devices() -> Vec<AudioDeviceInfo> {
    list_audio_devices()
}

#[tauri::command]
pub fn cancel_transcribe(state: State<AppState>) {
    if let Some(flag) = state.cancel_job.lock().as_ref() {
        flag.store(true, Ordering::SeqCst);
    }
}

#[tauri::command]
pub async fn transcribe_file(
    app: AppHandle,
    state: State<'_, AppState>,
    req: TranscribeRequest,
) -> Result<TranscribeResult, String> {
    let cancel_flag = Arc::new(AtomicBool::new(false));
    {
        let mut guard = state.cancel_job.lock();
        *guard = Some(cancel_flag.clone());
    }
    let cache = state.cached_engine.clone();

    let res = tokio::task::spawn_blocking(move || run_transcribe(&app, req, cache, cancel_flag))
        .await
        .map_err(|e| e.to_string())?
        .map_err(|e| e.to_string());

    {
        let mut guard = state.cancel_job.lock();
        *guard = None;
    }

    res
}

fn run_transcribe(
    app: &AppHandle,
    req: TranscribeRequest,
    cache: Arc<Mutex<Option<CachedEngine>>>,
    cancel_flag: Arc<AtomicBool>,
) -> anyhow::Result<TranscribeResult> {
    let started = Instant::now();
    let path = PathBuf::from(&req.file_path);

    if !path.is_file() {
        return Err(anyhow::anyhow!("Файл не найден: {}", req.file_path));
    }

    let spec = catalog::find_model(&req.model_id)
        .ok_or_else(|| anyhow::anyhow!("Неизвестная модель: {}", req.model_id))?;
    if !catalog::is_model_downloaded(&spec) {
        return Err(anyhow::anyhow!(
            "Модель «{}» ещё не скачана. Откройте вкладку «Модели и GPU» и нажмите «Скачать ONNX».",
            spec.name
        ));
    }

    // Reuse cached engine if same model & device; otherwise load once and cache
    let mut engine_guard = cache.lock();
    let needs_load = match engine_guard.as_ref() {
        Some(c) => c.model_id != req.model_id || c.device_pref != req.device,
        None => true,
    };

    if needs_load {
        let _ = app.emit(
            "transcribe-progress",
            TranscribeProgressEvent {
                job_id: req.job_id.clone(),
                stage: "Загрузка ONNX-модели в память...".into(),
                percent: 4.0,
                current_chunk: 0,
                total_chunks: 0,
                provider: String::new(),
                rtf: 0.0,
                eta_sec: None,
            },
        );
        // Drop old model before allocating new one to avoid peak VRAM spike
        *engine_guard = None;
        let loaded = GigaAmEngine::load(&req.model_id, &req.device)?;
        *engine_guard = Some(CachedEngine {
            model_id: req.model_id.clone(),
            device_pref: req.device.clone(),
            engine: loaded,
        });
    }

    let cached = engine_guard.as_mut().expect("engine loaded");
    let provider = cached.engine.active_provider.clone();

    let target_sec = req.target_sec.unwrap_or(20.0);
    let max_sec = req.max_sec.unwrap_or(25.0);
    let mut segments = Vec::new();
    let mut chunk_idx = 0usize;
    let mut cancelled = false;

    let duration_sec = stream_decode_chunks(&path, target_sec, max_sec, 300, |start, end, samples, est_dur| {
        if cancel_flag.load(Ordering::SeqCst) {
            cancelled = true;
            return Ok(false);
        }

        chunk_idx += 1;
        let est_total_chunks = est_dur
            .map(|d| ((d / target_sec).ceil() as usize).max(chunk_idx))
            .unwrap_or(chunk_idx);

        let elapsed = started.elapsed().as_secs_f64();
        let rtf = if end > 0.0 { elapsed / end } else { 0.0 };
        let pct = est_dur
            .filter(|&d| d > 0.0)
            .map(|d| (5.0 + (end / d) * 93.0).min(98.0) as f32)
            .unwrap_or(50.0);
        let eta_sec = est_dur
            .filter(|&d| d > end && rtf > 0.0)
            .map(|d| (d - end) * rtf);

        let _ = app.emit(
            "transcribe-progress",
            TranscribeProgressEvent {
                job_id: req.job_id.clone(),
                stage: format!("Потоковое распознавание · сегмент {}", chunk_idx),
                percent: pct,
                current_chunk: chunk_idx,
                total_chunks: est_total_chunks,
                provider: provider.clone(),
                rtf,
                eta_sec,
            },
        );

        let text = cached.engine.transcribe_chunk(samples)?;
        if !text.trim().is_empty() {
            let seg = TranscriptSegment {
                id: Uuid::new_v4().to_string(),
                start,
                end,
                text,
                speaker: Some("Говорящий 1".to_string()),
            };
            let _ = app.emit(
                "transcribe-segment",
                TranscribeSegmentEvent {
                    job_id: req.job_id.clone(),
                    segment: seg.clone(),
                },
            );
            segments.push(seg);
        }

        Ok(true)
    })?;

    let elapsed_sec = started.elapsed().as_secs_f64();
    let rtf = if duration_sec > 0.0 {
        elapsed_sec / duration_sec
    } else {
        0.0
    };

    let _ = app.emit(
        "transcribe-progress",
        TranscribeProgressEvent {
            job_id: req.job_id.clone(),
            stage: if cancelled { "Остановлено пользователем".into() } else { "Готово".into() },
            percent: if cancelled { 0.0 } else { 100.0 },
            current_chunk: chunk_idx,
            total_chunks: chunk_idx,
            provider: provider.clone(),
            rtf,
            eta_sec: Some(0.0),
        },
    );

    Ok(TranscribeResult {
        job_id: req.job_id,
        file_path: req.file_path,
        duration_sec,
        elapsed_sec,
        rtf,
        provider,
        cancelled,
        segments,
    })
}

#[tauri::command]
pub fn start_live(
    app: AppHandle,
    state: State<AppState>,
    device_id: String,
    model_id: String,
    device: String,
) -> Result<(), String> {
    let mut guard = state.live_stop.lock();
    if let Some(prev) = guard.take() {
        prev.store(true, Ordering::SeqCst);
    }
    let stop_flag = Arc::new(AtomicBool::new(false));
    *guard = Some(stop_flag.clone());
    drop(guard);

    start_live_capture(app, device_id, model_id, device, stop_flag).map_err(|e| e.to_string())
}

#[tauri::command]
pub fn stop_live(state: State<AppState>) {
    let mut guard = state.live_stop.lock();
    if let Some(flag) = guard.take() {
        flag.store(true, Ordering::SeqCst);
    }
}

#[tauri::command]
pub fn save_export(
    segments: Vec<TranscriptSegment>,
    format: String,
    output_path: String,
) -> Result<(), String> {
    export_transcript(&segments, &format, &PathBuf::from(output_path)).map_err(|e| e.to_string())
}

#[tauri::command]
pub fn get_default_output_dir() -> String {
    library::default_output_dir().to_string_lossy().to_string()
}

#[tauri::command]
pub fn open_folder(path: String) -> Result<(), String> {
    let p = PathBuf::from(&path);
    let _ = std::fs::create_dir_all(&p);
    #[cfg(target_os = "windows")]
    {
        std::process::Command::new("explorer")
            .arg(&p)
            .spawn()
            .map_err(|e| e.to_string())?;
    }
    Ok(())
}

#[tauri::command]
pub fn export_multi(
    base_name: String,
    segments: Vec<TranscriptSegment>,
    formats: Vec<String>,
    output_dir: Option<String>,
) -> Result<BatchExportResult, String> {
    let dir_pb = output_dir
        .filter(|s| !s.trim().is_empty())
        .map(PathBuf::from);
    library::export_multi_formats(&base_name, &segments, &formats, dir_pb.as_deref())
        .map_err(|e| e.to_string())
}

#[tauri::command]
pub fn list_library() -> Vec<SavedTranscript> {
    library::list_library_items()
}

#[tauri::command]
pub fn save_library_transcript(item: SavedTranscript) -> Result<SavedTranscript, String> {
    library::save_library_item(item).map_err(|e| e.to_string())
}

#[tauri::command]
pub fn delete_library_transcript(id: String) -> Result<(), String> {
    library::delete_library_item(&id).map_err(|e| e.to_string())
}
