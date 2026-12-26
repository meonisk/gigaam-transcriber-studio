pub mod asr;
pub mod audio;
pub mod commands;
mod desktop;
pub mod export;
pub mod gpu;
pub mod library;
pub mod models;

use commands::AppState;
use tauri::{Emitter, Manager};

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    if std::env::args().any(|a| a == "--help" || a == "-h") {
        println!("gigaam-transcriber [--start-hidden] [--no-tray] [--toggle-transcription | --toggle-post-process | --cancel]");
        return;
    }
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(desktop::remote))
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .plugin(
            tauri_plugin_autostart::Builder::new()
                .arg("--start-hidden")
                .build(),
        )
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_fs::init())
        .plugin(tauri_plugin_opener::init())
        .manage(AppState::default())
        .manage(desktop::Desktop::default())
        .setup(|app| Ok(desktop::setup(app)?))
        .on_window_event(|window, event| {
            use std::sync::atomic::Ordering;
            if window.label() != "main" {
                return;
            }
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                let state = window.state::<desktop::Desktop>();
                if state.background.load(Ordering::SeqCst) {
                    api.prevent_close();
                    let _ = window.hide();
                } else if state.busy.load(Ordering::SeqCst) {
                    api.prevent_close();
                    let _ = window.emit("dictation-action", "close");
                } else {
                    window.app_handle().exit(0);
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            desktop::desktop_init,
            desktop::show_main,
            desktop::set_shortcut,
            desktop::set_autostart,
            desktop::recording_status,
            desktop::deliver_text,
            desktop::format_dictation,
            commands::get_gpu_info,
            commands::get_models,
            commands::get_storage_info,
            commands::unload_model,
            commands::open_models_dir,
            commands::open_folder,
            commands::get_default_output_dir,
            commands::download_model,
            commands::cancel_download,
            commands::delete_model,
            commands::get_audio_devices,
            commands::transcribe_file,
            commands::cancel_transcribe,
            commands::start_live,
            commands::control_live,
            commands::discard_recording,
            commands::save_export,
            commands::export_multi,
            commands::list_library,
            commands::save_library_transcript,
            commands::delete_library_transcript,
        ])
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}
