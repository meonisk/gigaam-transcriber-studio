use crate::asr::catalog::{self, ModelSpec};
use crate::asr::{CachedEngine, Recognition};
use crate::audio::capture::{list_audio_devices, AudioDeviceInfo, Control};
use crate::audio::decode::stream_decode_chunks;
use crate::audio::live::{self, LiveRequest};
use crate::export::{export_transcript, TranscriptSegment};
use crate::gpu::{query_gpu_info, GpuInfo};
use crate::library::{self, BatchExportResult, SavedTranscript};
use crate::models;
use parking_lot::Mutex;
use serde::{Deserialize, Serialize};
use std::path::PathBuf;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};
use std::time::Instant;
use tauri::{AppHandle, Emitter, Manager, State};
use tauri_plugin_opener::OpenerExt;
use uuid::Uuid;

#[derive(Default)]
pub struct AppState {
    pub live: Mutex<Option<(Uuid, Arc<Control>)>>,
    pub downloads: Mutex<std::collections::HashMap<String, Arc<tokio::sync::Notify>>>,
    pub cancel_job: Mutex<Option<Arc<AtomicBool>>>,
    pub cached_engine: Arc<Mutex<Option<CachedEngine>>>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct StorageInfo {
    pub data_dir: String,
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
    #[serde(default)]
    pub recognition: Recognition,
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
    let portable = crate::storage::portable_dir().is_some();
    let total_bytes = models::dir_size_bytes(&dir);
    let guard = state.cached_engine.try_lock();
    let (loaded_model_id, loaded_provider) = match guard.as_deref().and_then(|v| v.as_ref()) {
        Some(c) => (Some(c.model_id.clone()), Some(c.provider.clone())),
        None => (None, None),
    };
    StorageInfo {
        data_dir: crate::storage::data_root().to_string_lossy().into_owned(),
        models_dir: dir.to_string_lossy().to_string(),
        portable,
        total_size_mb: total_bytes as f64 / (1024.0 * 1024.0),
        loaded_model_id,
        loaded_provider,
    }
}

#[tauri::command]
pub fn unload_model(state: State<AppState>) -> Result<(), String> {
    *state
        .cached_engine
        .try_lock()
        .ok_or("Модель сейчас работает")? = None;
    Ok(())
}

#[tauri::command]
pub fn open_models_dir(app: AppHandle) -> Result<(), String> {
    open_folder(
        app,
        catalog::models_root_dir().to_string_lossy().into_owned(),
    )
}

#[tauri::command]
pub async fn download_model(
    app: AppHandle,
    state: State<'_, AppState>,
    model_id: String,
) -> Result<String, String> {
    let cancel = Arc::new(tokio::sync::Notify::new());
    {
        let mut jobs = state.downloads.lock();
        if jobs.contains_key(&model_id) {
            return Err("Модель уже скачивается".into());
        }
        jobs.insert(model_id.clone(), cancel.clone());
    }
    let result = tokio::select! {
        result = models::download_model(&app, &model_id) => result.map_err(|e| format!("{e:#}")),
        _ = cancel.notified() => Err("cancelled".into()),
    };
    if result.is_err() {
        if let Some(spec) = catalog::find_model(&model_id) {
            for f in spec.files {
                let part = catalog::model_dir(&spec.id).join(format!("{}.part", f.filename));
                let _ = tokio::fs::remove_file(part).await;
            }
        }
    }
    state.downloads.lock().remove(&model_id);
    result
}

#[tauri::command]
pub fn cancel_download(state: State<AppState>, model_id: String) {
    if let Some(cancel) = state.downloads.lock().get(&model_id) {
        cancel.notify_one();
    }
}

#[tauri::command]
pub fn delete_model(state: State<AppState>, model_id: String) -> Result<(), String> {
    if state.downloads.lock().contains_key(&model_id) {
        return Err("Сначала дождитесь загрузки".into());
    }
    {
        let mut guard = state.cached_engine.try_lock().ok_or("Идёт распознавание")?;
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
        if guard.is_some() || state.live.lock().is_some() {
            return Err("Уже идёт распознавание".into());
        }
        *guard = Some(cancel_flag.clone());
    }
    let cache = state.cached_engine.clone();

    let res = tokio::task::spawn_blocking(move || run_transcribe(&app, req, cache, cancel_flag))
        .await
        .map_err(|e| e.to_string())
        .and_then(|r| r.map_err(|e| format!("{e:#}")));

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
            "Модель «{}» ещё не скачана. Откройте вкладку «Модели и GPU» и нажмите «Скачать».",
            spec.name
        ));
    }

    // Reuse cached engine if same model & device; otherwise load once and cache
    let mut engine_guard = cache
        .try_lock()
        .ok_or_else(|| anyhow::anyhow!("Модель занята"))?;
    let needs_load = match engine_guard.as_ref() {
        Some(c) => c.model_id != req.model_id || c.device_pref != req.device,
        None => true,
    };

    if needs_load {
        let _ = app.emit(
            "transcribe-progress",
            TranscribeProgressEvent {
                job_id: req.job_id.clone(),
                stage: format!("Загрузка модели «{}»", spec.name),
                percent: 4.0,
                current_chunk: 0,
                total_chunks: 0,
                provider: String::new(),
                rtf: 0.0,
                eta_sec: None,
            },
        );
    }
    let cached = CachedEngine::get(&mut engine_guard, &req.model_id, &req.device)?;
    let provider = cached.provider.clone();

    let target_sec = req.target_sec.unwrap_or(20.0);
    let max_sec = req.max_sec.unwrap_or(25.0);
    let mut segments = Vec::new();
    let mut chunk_idx = 0usize;
    let mut cancelled = false;

    let duration_sec = stream_decode_chunks(
        &path,
        target_sec,
        max_sec,
        300,
        |start, end, samples, est_dur| {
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

            let pieces = if let Some(cli) = cached.tiny() {
                cli.file(samples, &req.recognition, start, end)?
            } else {
                vec![TranscriptSegment {
                    id: Uuid::new_v4().to_string(),
                    start,
                    end,
                    text: cached.transcribe(samples, &req.recognition)?,
                    speaker: Some("Говорящий 1".to_string()),
                }]
            };
            for seg in pieces.into_iter().filter(|s| !s.text.trim().is_empty()) {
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
        },
    )?;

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
            stage: if cancelled {
                "Остановлено пользователем".into()
            } else {
                "Готово".into()
            },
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
    id: String,
    req: LiveRequest,
) -> Result<(), String> {
    let id = Uuid::parse_str(&id).map_err(|e| e.to_string())?;
    let file_job = state.cancel_job.lock();
    if file_job.is_some() {
        return Err("Сначала завершите обработку файла".into());
    }
    let mut slot = state.live.lock();
    if slot.is_some() {
        return Err("Запись уже идёт".into());
    }
    let control = Arc::new(Control::default());
    *slot = Some((id, control.clone()));
    drop(slot);
    drop(file_job);
    tauri::async_runtime::spawn(async move {
        let handle = app.clone();
        let worker_control = control.clone();
        let mut worker = tauri::async_runtime::spawn_blocking(move || {
            live::run(&handle, &id, req, worker_control)
        });
        // Meter the microphone independently of slow model loading and decoding.
        // The audio callback never waits for a WebView.
        let mut tick = tokio::time::interval(std::time::Duration::from_millis(80));
        tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        let mut last = 0;
        let result = loop {
            tokio::select! {
                result = &mut worker => break result,
                _ = tick.tick() => {
                    let samples = control.captured.load(Ordering::SeqCst);
                    if samples != last && !control.stop.load(Ordering::SeqCst) {
                        last = samples;
                        let event = live::Event::Level {
                            rms: f32::from_bits(control.level.load(Ordering::SeqCst)),
                            speaking: control.speech.load(Ordering::SeqCst),
                            elapsed: samples as f64 / crate::audio::decode::TARGET_SAMPLE_RATE as f64,
                        };
                        let _ = app.emit("live-update", (id.to_string(), event));
                    }
                }
            }
        }
        .map_err(|e| e.to_string())
        .and_then(|r| r.map_err(|e| format!("{e:#}")));
        app.state::<AppState>().live.lock().take();
        let cancelled = control.cancel.load(Ordering::SeqCst);
        let _ = app.emit("live-finished", (id.to_string(), cancelled, result));
    });
    Ok(())
}

#[tauri::command]
pub fn control_live(state: State<AppState>, id: String, action: String) -> Result<(), String> {
    let slot = state.live.lock();
    let Some((_, control)) = slot.as_ref().filter(|(key, _)| key.to_string() == id) else {
        return Ok(());
    };
    match action.as_str() {
        "cancel" => {
            control.cancel.store(true, Ordering::SeqCst);
            control.stop.store(true, Ordering::SeqCst);
        }
        "stop" => control.stop.store(true, Ordering::SeqCst),
        "pause" => control.pause.store(true, Ordering::SeqCst),
        "resume" => control.pause.store(false, Ordering::SeqCst),
        _ => return Err("Неизвестная команда записи".into()),
    }
    Ok(())
}

#[tauri::command]
pub fn discard_recording(state: State<AppState>, id: String) -> Result<(), String> {
    // Esc may arrive after capture finished, while local text formatting is still pending.
    let id = Uuid::parse_str(&id).map_err(|e| e.to_string())?;
    let live = state.live.lock();
    if live.as_ref().is_some_and(|(key, _)| *key == id) {
        return Ok(());
    }
    let path = library::library_dir().join(format!("{id}.wav"));
    if !path.with_extension("json").exists() && path.is_file() {
        std::fs::remove_file(path).map_err(|e| e.to_string())?;
    }
    Ok(())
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
pub fn open_folder(app: AppHandle, path: String) -> Result<(), String> {
    let absolute = std::fs::canonicalize(&path)
        .or_else(|_| {
            std::fs::create_dir_all(&path)?;
            std::fs::canonicalize(&path)
        })
        .map_err(|e| e.to_string())?;
    if !absolute.is_dir() {
        return Err("Выберите папку".into());
    }
    app.opener()
        .open_path(absolute.to_string_lossy(), None::<&str>)
        .map_err(|e| e.to_string())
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
