use parking_lot::Mutex;
use std::sync::atomic::{AtomicBool, Ordering};
use tauri::{
    menu::{Menu, MenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    AppHandle, Emitter, Manager, State,
};
use tauri_plugin_autostart::ManagerExt;
use tauri_plugin_global_shortcut::{GlobalShortcutExt, Shortcut, ShortcutState};

#[derive(Default)]
pub struct Desktop {
    shortcut: Mutex<Option<Shortcut>>,
    target: Mutex<Option<String>>,
    clipboard: Mutex<Option<arboard::Clipboard>>,
    pub background: AtomicBool,
    pub busy: AtomicBool,
}

pub fn show(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

#[tauri::command]
pub fn show_main(app: AppHandle) {
    show(&app);
}

fn action(args: &[String]) -> Option<&'static str> {
    args.iter().find_map(|s| match s.as_str() {
        "--toggle-transcription" => Some("toggle"),
        "--toggle-post-process" => Some("process"),
        "--cancel" => Some("cancel"),
        _ => None,
    })
}

pub fn remote(app: &AppHandle, args: Vec<String>, _: String) {
    if let Some(command) = action(&args) {
        let _ = app.emit("dictation-action", command);
    } else {
        show(app);
    }
}

pub fn setup(app: &mut tauri::App) -> tauri::Result<()> {
    let args: Vec<_> = std::env::args().collect();
    let hidden = args.iter().any(|a| a == "--start-hidden") || action(&args).is_some();
    if !args.iter().any(|a| a == "--no-tray") {
        let open = MenuItem::with_id(app, "open", "Открыть GigaAM", true, None::<&str>)?;
        let toggle = MenuItem::with_id(
            app,
            "toggle",
            "Начать или завершить диктовку",
            true,
            None::<&str>,
        )?;
        let cancel = MenuItem::with_id(app, "cancel", "Отменить диктовку", true, None::<&str>)?;
        let quit = MenuItem::with_id(app, "quit", "Выход", true, None::<&str>)?;
        let menu = Menu::with_items(app, &[&open, &toggle, &cancel, &quit])?;
        let tray = TrayIconBuilder::with_id("studio")
            .icon(app.default_window_icon().unwrap().clone())
            .menu(&menu)
            .tooltip("GigaAM Studio")
            .show_menu_on_left_click(false)
            .on_menu_event(|app, event| match event.id().as_ref() {
                "open" => show(app),
                "quit" if !app.state::<Desktop>().busy.load(Ordering::SeqCst) => app.exit(0),
                "quit" => show(app),
                cmd => {
                    let _ = app.emit("dictation-action", cmd);
                }
            })
            .on_tray_icon_event(|tray, event| {
                if matches!(
                    event,
                    TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    }
                ) {
                    show(tray.app_handle());
                }
            })
            .build(app);
        if tray.is_err() {
            show(app.handle());
        }
    }
    if !hidden {
        show(app.handle());
    }
    Ok(())
}

#[tauri::command]
pub fn desktop_init(app: AppHandle) -> (Option<&'static str>, bool, bool, bool) {
    (
        action(&std::env::args().collect::<Vec<_>>()),
        crate::storage::portable_dir().is_none() && app.autolaunch().is_enabled().unwrap_or(false),
        app.tray_by_id("studio").is_some(),
        wayland(),
    )
}

#[tauri::command]
pub fn set_autostart(app: AppHandle, enabled: bool) -> Result<(), String> {
    if crate::storage::portable_dir().is_some() {
        return Err("Автозапуск доступен в установленной версии".into());
    }
    let manager = app.autolaunch();
    if enabled {
        manager.enable()
    } else {
        manager.disable()
    }
    .map_err(|e| e.to_string())
}

#[tauri::command]
pub async fn set_shortcut(
    app: AppHandle,
    state: State<'_, Desktop>,
    shortcut: String,
    background: bool,
) -> Result<(), String> {
    state.background.store(
        background && app.tray_by_id("studio").is_some(),
        Ordering::SeqCst,
    );
    let next = if shortcut.is_empty() || wayland() {
        None
    } else {
        let key = shortcut
            .parse::<Shortcut>()
            .map_err(|_| "Укажите сочетание, например Ctrl+Shift+Space")?;
        if key.mods.is_empty() {
            return Err("Добавьте Ctrl, Alt, Shift или Super".into());
        }
        Some(key)
    };
    let mut current = state.shortcut.lock();
    if *current == next {
        return Ok(());
    }
    let global = app.global_shortcut();
    if let Some(key) = next {
        global
            .on_shortcut(key, |app, _, event| {
                let cmd = if event.state == ShortcutState::Pressed {
                    "press"
                } else {
                    "release"
                };
                let _ = app.emit("dictation-action", cmd);
            })
            .map_err(|e| format!("Сочетание недоступно: {e}"))?;
    }
    if let Some(old) = current.take() {
        let _ = global.unregister(old);
    }
    *current = next;
    Ok(())
}

#[tauri::command]
pub async fn recording_status(
    app: AppHandle,
    state: State<'_, Desktop>,
    active: bool,
    dictation: bool,
    overlay: String,
) -> Result<(), String> {
    state.busy.store(active, Ordering::SeqCst);
    if let Some(tray) = app.tray_by_id("studio") {
        let _ = tray.set_tooltip(Some(if active {
            "GigaAM · Идёт запись"
        } else {
            "GigaAM Studio"
        }));
    }
    if !dictation {
        return Ok(());
    }
    if active {
        *state.target.lock() = focused_window();
        if !wayland() {
            let _ = app
                .global_shortcut()
                .on_shortcut("Escape", |app, _, event| {
                    if event.state == ShortcutState::Pressed {
                        let _ = app.emit("dictation-action", "cancel");
                    }
                });
        }
        if overlay != "off" {
            if let Some(window) = app.get_webview_window("indicator") {
                let monitor = app
                    .cursor_position()
                    .ok()
                    .and_then(|p| app.monitor_from_point(p.x, p.y).ok().flatten())
                    .or_else(|| app.primary_monitor().ok().flatten());
                if let Some(monitor) = monitor {
                    let area = monitor.work_area();
                    let scale = monitor.scale_factor();
                    let x = area.position.x + (area.size.width as i32 - (440. * scale) as i32) / 2;
                    let height = window
                        .inner_size()
                        .map(|size| size.height as i32)
                        .unwrap_or((120. * scale) as i32);
                    let y = if overlay == "top" {
                        area.position.y + (18. * scale) as i32
                    } else {
                        area.position.y + area.size.height as i32 - height - (18. * scale) as i32
                    };
                    let _ = window.set_position(tauri::PhysicalPosition::new(x, y));
                }
                let _ = window.show();
            }
        }
    } else {
        if let Some(window) = app.get_webview_window("indicator") {
            let _ = window.hide();
        }
        if !wayland() {
            let _ = app.global_shortcut().unregister("Escape");
        }
        state.target.lock().take();
    }
    Ok(())
}

fn wayland() -> bool {
    cfg!(target_os = "linux")
        && (std::env::var("XDG_SESSION_TYPE").is_ok_and(|s| s == "wayland")
            || (std::env::var_os("WAYLAND_DISPLAY").is_some()
                && std::env::var_os("DISPLAY").is_none()))
}

fn focused_window() -> Option<String> {
    #[cfg(windows)]
    {
        let handle = unsafe { windows_sys::Win32::UI::WindowsAndMessaging::GetForegroundWindow() };
        (!handle.is_null()).then(|| format!("{handle:p}"))
    }
    #[cfg(not(windows))]
    {
        if wayland() {
            return None;
        }
        let output = std::process::Command::new("xdotool")
            .arg("getwindowfocus")
            .output()
            .ok()?;
        output
            .status
            .success()
            .then(|| String::from_utf8_lossy(&output.stdout).trim().to_owned())
    }
}

#[cfg(windows)]
fn paste_key() -> bool {
    use windows_sys::Win32::UI::Input::KeyboardAndMouse::*;
    let keys = [
        (VK_CONTROL, 0),
        (VK_V, 0),
        (VK_V, KEYEVENTF_KEYUP),
        (VK_CONTROL, KEYEVENTF_KEYUP),
    ]
    .map(|(key, flags)| INPUT {
        r#type: INPUT_KEYBOARD,
        Anonymous: INPUT_0 {
            ki: KEYBDINPUT {
                wVk: key,
                dwFlags: flags,
                ..Default::default()
            },
        },
    });
    unsafe { SendInput(4, keys.as_ptr(), std::mem::size_of::<INPUT>() as i32) == 4 }
}

#[cfg(not(windows))]
fn paste_key() -> bool {
    let mut cmd = if wayland() {
        let mut cmd = std::process::Command::new("wtype");
        cmd.args(["-M", "ctrl", "-k", "v", "-m", "ctrl"]);
        cmd
    } else {
        let mut cmd = std::process::Command::new("xdotool");
        cmd.args(["key", "--clearmodifiers", "ctrl+v"]);
        cmd
    };
    cmd.status().is_ok_and(|s| s.success())
}

#[tauri::command]
pub async fn deliver_text(
    state: State<'_, Desktop>,
    text: String,
    paste: bool,
    restore: bool,
) -> Result<(), String> {
    if text.trim().is_empty() {
        return Ok(());
    }
    let mut clip = state.clipboard.lock();
    if clip.is_none() {
        *clip = Some(arboard::Clipboard::new().map_err(|e| e.to_string())?);
    }
    let clipboard = clip.as_mut().unwrap();
    let old = if restore && paste {
        clipboard.get_text().ok()
    } else {
        None
    };
    clipboard
        .set_text(text.clone())
        .map_err(|e| e.to_string())?;
    if !paste {
        return Ok(());
    }
    std::thread::sleep(std::time::Duration::from_millis(100));
    let target = state.target.lock().take();
    if !wayland() && (target.is_none() || target != focused_window()) {
        return Err("Активное окно изменилось или недоступно. Текст в буфере обмена.".into());
    }
    if !paste_key() {
        return Err("Не удалось вставить текст. Он остался в буфере обмена.".into());
    }
    if let Some(previous) = old {
        std::thread::sleep(std::time::Duration::from_millis(600));
        if clipboard.get_text().as_deref().ok() == Some(&text) {
            clipboard.set_text(previous).map_err(|e| e.to_string())?;
        }
    }
    Ok(())
}

#[tauri::command]
pub async fn format_dictation(
    text: String,
    port: u16,
    model: String,
    prompt: String,
) -> Result<String, String> {
    let client = reqwest::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(std::time::Duration::from_secs(30))
        .build()
        .map_err(|e| e.to_string())?;
    let result: serde_json::Value = client
        .post(format!("http://127.0.0.1:{port}/v1/chat/completions"))
        .json(&serde_json::json!({ "model": model, "stream": false,
            "messages": [{"role":"system","content":prompt},{"role":"user","content":text}] }))
        .send()
        .await
        .and_then(|r| r.error_for_status())
        .map_err(|e| e.to_string())?
        .json()
        .await
        .map_err(|e| e.to_string())?;
    result["choices"][0]["message"]["content"]
        .as_str()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(String::from)
        .ok_or("Локальная модель вернула пустой ответ".into())
}

#[test]
fn cli_commands_are_explicit() {
    assert_eq!(action(&["--start-hidden".into()]), None);
    assert_eq!(
        action(&["--start-hidden".into(), "--toggle-transcription".into()]),
        Some("toggle")
    );
    assert_eq!(action(&["--cancel".into()]), Some("cancel"));
}
