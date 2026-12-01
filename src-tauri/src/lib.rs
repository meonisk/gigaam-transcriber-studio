pub mod asr;
pub mod audio;
pub mod commands;
pub mod export;
pub mod gpu;
pub mod library;
pub mod models;

use commands::AppState;

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_fs::init())
        .plugin(tauri_plugin_opener::init())
        .manage(AppState::default())
        .invoke_handler(tauri::generate_handler![
            commands::get_gpu_info,
            commands::get_models,
            commands::get_storage_info,
            commands::unload_model,
            commands::open_models_dir,
            commands::open_folder,
            commands::get_default_output_dir,
            commands::download_model,
            commands::delete_model,
            commands::get_audio_devices,
            commands::transcribe_file,
            commands::cancel_transcribe,
            commands::start_live,
            commands::stop_live,
            commands::save_export,
            commands::export_multi,
            commands::list_library,
            commands::save_library_transcript,
            commands::delete_library_transcript,
        ])
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}
