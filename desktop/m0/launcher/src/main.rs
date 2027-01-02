#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod backend;
mod backup;
mod edition;
#[cfg(target_os = "windows")]
mod legacy_cleanup;
mod notifications;
mod remote_gateway;
#[cfg(target_os = "macos")]
mod single_instance;
mod update;
#[cfg(target_os = "windows")]
mod windows;
mod workspace;

use backend::{Backend, Failure, Ready};
use edition::{Edition, Identity};
use serde::Serialize;
use std::path::{Path, PathBuf};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    mpsc, Arc, Mutex,
};
use std::thread;
use std::time::{Duration, Instant};
use tauri::{
    menu::{Menu, MenuItem, PredefinedMenuItem, Submenu},
    tray::TrayIconBuilder,
    webview::{DownloadEvent, NewWindowResponse},
    AppHandle, Manager, RunEvent, Url, WebviewUrl, WebviewWindow, WebviewWindowBuilder,
    WindowEvent,
};
use tauri_plugin_notification::NotificationExt;
use uuid::Uuid;
use workspace::{Preferences, Selection, Workspace};

const CHOOSER: &str = "workspace-setup";

#[derive(Clone, Default, Serialize)]
#[serde(rename_all = "camelCase")]
struct ViewState {
    revision: u64,
    starting: bool,
    supports_local: bool,
    selection: Option<Selection>,
    failure: Option<Failure>,
    #[serde(skip)]
    main_window: Option<String>,
    #[serde(skip)]
    editing: bool,
}

enum Operation {
    Start {
        selection: Selection,
        new_port: bool,
    },
    Backup(backup::Action),
    InstallUpdate(update::Downloaded),
    Quit,
}

struct Host {
    state: Mutex<ViewState>,
    requests: mpsc::Sender<Operation>,
    quitting: AtomicBool,
    exit_ready: AtomicBool,
    chinese: bool,
    profile: PathBuf,
    resources: PathBuf,
    edition: Edition,
    app_version: String,
    server_compatibility_version: String,
    backup_menu: Mutex<Vec<MenuItem<tauri::Wry>>>,
    #[cfg(target_os = "macos")]
    instance: Mutex<Option<single_instance::Instance>>,
}

impl Host {
    fn request_start(&self, selection: Selection, new_port: bool) -> Result<(), &'static str> {
        if !self.edition.supports_selection(&selection) {
            return Err("full_required");
        }
        if self.quitting.load(Ordering::Acquire) {
            return Err("shutting_down");
        }
        let mut state = self.state.lock().expect("desktop state");
        if state.starting {
            return Err("already_starting");
        }
        if self
            .requests
            .send(Operation::Start {
                selection: selection.clone(),
                new_port,
            })
            .is_err()
        {
            return Err("launch_failed");
        }
        state.starting = true;
        state.failure = None;
        state.selection = Some(selection);
        state.revision += 1;
        Ok(())
    }

    fn request_quit(&self) {
        if !self.quitting.swap(true, Ordering::AcqRel) {
            let _ = self.requests.send(Operation::Quit);
        }
    }

    fn request_backup(&self, action: backup::Action) -> bool {
        let mut state = self.state.lock().expect("desktop state");
        if self.quitting.load(Ordering::Acquire) || !state.local_ready() {
            return false;
        }
        if self.requests.send(Operation::Backup(action)).is_err() {
            return false;
        }
        state.starting = true;
        state.failure = None;
        state.revision += 1;
        true
    }

    fn request_update(&self, release: update::Downloaded) -> bool {
        let mut state = self.state.lock().expect("desktop state");
        if !self.edition.legacy_updates() || self.quitting.load(Ordering::Acquire) || state.starting
        {
            return false;
        }
        if self
            .requests
            .send(Operation::InstallUpdate(release))
            .is_err()
        {
            return false;
        }
        state.starting = true;
        state.failure = None;
        state.revision += 1;
        true
    }

    fn update_backup_menu(&self) {
        let enabled = self.state.lock().expect("desktop state").local_ready();
        let items = self.backup_menu.lock().expect("backup menu").clone();
        for item in items {
            let _ = item.set_enabled(enabled);
        }
    }
}

impl ViewState {
    fn local_ready(&self) -> bool {
        self.supports_local
            && !self.starting
            && self.selection == Some(Selection::Local)
            && self.main_window.is_some()
    }
}

fn localized(app: &AppHandle, chinese: &'static str, english: &'static str) -> &'static str {
    if app.state::<Arc<Host>>().chinese {
        chinese
    } else {
        english
    }
}

#[cfg(target_os = "windows")]
fn detect_chinese() -> bool {
    windows::chinese_ui()
}

#[cfg(not(target_os = "windows"))]
fn detect_chinese() -> bool {
    #[cfg(target_os = "macos")]
    if let Ok(output) = std::process::Command::new("/usr/bin/defaults")
        .args(["read", "-g", "AppleLanguages"])
        .output()
    {
        if output.status.success() {
            let languages = String::from_utf8_lossy(&output.stdout);
            if let Some(preferred) = languages.lines().nth(1) {
                return preferred.trim().trim_start_matches('"').starts_with("zh");
            }
        }
    }
    std::env::var("LANG").is_ok_and(|lang| lang.starts_with("zh"))
}

fn setup_origin(url: &Url) -> bool {
    matches!(
        (url.scheme(), url.host_str()),
        ("tauri", Some("localhost")) | ("http", Some("tauri.localhost"))
    ) && url.port().is_none()
        && url.username().is_empty()
        && url.password().is_none()
        && matches!(url.path(), "/" | "/index.html")
        && url.query().is_none()
        && url.fragment().is_none()
}

fn require_chooser(window: &WebviewWindow) -> Result<(), &'static str> {
    if window.label() == CHOOSER && window.url().is_ok_and(|url| setup_origin(&url)) {
        Ok(())
    } else {
        Err("invalid_window")
    }
}

#[tauri::command]
fn workspace_status(window: WebviewWindow, app: AppHandle) -> Result<ViewState, &'static str> {
    require_chooser(&window)?;
    let host = app.state::<Arc<Host>>();
    let view = host.state.lock().expect("desktop state").clone();
    Ok(view)
}

#[tauri::command]
fn choose_workspace(
    window: WebviewWindow,
    app: AppHandle,
    mode: String,
    remote: Option<String>,
    new_port: bool,
) -> Result<(), &'static str> {
    require_chooser(&window)?;
    let selection = Selection::from_input(&mode, remote.as_deref().unwrap_or_default())?;
    app.state::<Arc<Host>>().request_start(selection, new_port)
}

#[tauri::command]
fn open_full_download(window: WebviewWindow, app: AppHandle) -> Result<(), &'static str> {
    require_chooser(&window)?;
    let host = app.state::<Arc<Host>>();
    if host.edition != Edition::Lite {
        return Err("invalid_window");
    }
    let url = Url::parse(&format!(
        "https://github.com/TNT-Likely/PanWatch/releases/tag/desktop/{}",
        host.app_version
    ))
    .expect("validated desktop release URL");
    open_externally(&url);
    Ok(())
}

fn focus(window: &WebviewWindow) {
    let _ = window.show();
    let _ = window.unminimize();
    let _ = window.set_focus();
}

fn hide_on_close(window: &WebviewWindow) {
    let window_handle = window.clone();
    window.on_window_event(move |event| {
        if let WindowEvent::CloseRequested { api, .. } = event {
            api.prevent_close();
            if window_handle.label() == CHOOSER {
                let host = window_handle.state::<Arc<Host>>();
                host.state.lock().expect("desktop state").editing = false;
            }
            let _ = window_handle.hide();
        }
    });
}

fn show_chooser(app: &AppHandle) -> tauri::Result<()> {
    if let Some(window) = app.get_webview_window(CHOOSER) {
        focus(&window);
        return Ok(());
    }
    let builder = WebviewWindowBuilder::new(app, CHOOSER, WebviewUrl::App("index.html".into()))
        .title(localized(app, "PanWatch 工作区", "PanWatch Workspace"))
        .inner_size(480.0, 416.0)
        .min_inner_size(360.0, 320.0)
        .center()
        .on_navigation(setup_origin)
        .on_new_window(|_, _| NewWindowResponse::Deny);
    #[cfg(target_os = "windows")]
    let builder = builder
        .data_directory(app.state::<Arc<Host>>().profile.clone())
        .prevent_overflow_with_margin(tauri::LogicalSize::new(24.0, 48.0));
    let window = builder.build()?;
    hide_on_close(&window);
    Ok(())
}

fn show_existing(app: &AppHandle) {
    let Some(host) = app.try_state::<Arc<Host>>() else {
        return;
    };
    if host.quitting.load(Ordering::Acquire) {
        return;
    }
    let label = {
        let state = host.state.lock().expect("desktop state");
        if state.editing {
            None
        } else {
            state.main_window.clone()
        }
    };
    if let Some(window) = label.and_then(|label| app.get_webview_window(&label)) {
        focus(&window);
    } else {
        let _ = show_chooser(app);
    }
}

fn loopback_origin(url: &Url, authorized_port: u16) -> bool {
    url.scheme() == "http"
        && url.host_str() == Some("127.0.0.1")
        && url.port_or_known_default() == Some(authorized_port)
        && url.username().is_empty()
        && url.password().is_none()
}

fn download_origin(url: &Url, port: u16) -> bool {
    loopback_origin(url, port)
        || (url.scheme() == "blob"
            && url.origin().ascii_serialization() == format!("http://127.0.0.1:{port}"))
}

fn download_path(downloads: &Path, destination: &Path) -> bool {
    destination.is_absolute()
        && destination.parent() == Some(downloads)
        && destination
            .file_name()
            .and_then(|name| name.to_str())
            .is_some_and(|name| !name.is_empty() && !name.chars().any(char::is_control))
        && matches!(std::fs::symlink_metadata(destination), Err(error) if error.kind() == std::io::ErrorKind::NotFound)
}

fn open_externally(url: &Url) {
    if !matches!(url.scheme(), "http" | "https")
        || url.host().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
    {
        return;
    }
    #[cfg(target_os = "macos")]
    {
        let url = url.to_string();
        thread::spawn(move || {
            let _ = std::process::Command::new("/usr/bin/open")
                .arg(url)
                .status();
        });
    }
    #[cfg(target_os = "windows")]
    {
        let url = url.to_string();
        thread::spawn(move || windows::open_url(&url));
    }
}

struct WindowSession {
    port: u16,
    session: Option<String>,
    service_version: String,
}

struct RunningWorkspace {
    backend: Backend,
    port: u16,
    session: Option<String>,
    notices: notifications::Cursor,
    next_check: Instant,
}

impl RunningWorkspace {
    fn poll_notifications(&mut self, app: &AppHandle, host: &Host) {
        let Some(session) = self.session.as_deref() else {
            return;
        };
        if Instant::now() < self.next_check {
            return;
        }
        self.next_check = Instant::now() + Duration::from_secs(4);
        let label = host
            .state
            .lock()
            .expect("desktop state")
            .main_window
            .clone();
        let visible = label
            .and_then(|label| app.get_webview_window(&label))
            .is_some_and(|window| {
                window.is_visible().unwrap_or(true) && !window.is_minimized().unwrap_or(false)
            });
        self.notices
            .poll(app, self.port, session, visible, &host.quitting);
    }
}

fn open_main(
    app: &AppHandle,
    workspace: &Workspace,
    ready: &WindowSession,
) -> Result<String, Failure> {
    let origin = format!("http://127.0.0.1:{}", ready.port);
    let address = Url::parse(&origin).expect("validated loopback URL");
    let port = ready.port;
    let label = format!("workspace-{}", Uuid::new_v4().simple());
    let builder = WebviewWindowBuilder::new(app, &label, WebviewUrl::External(address))
        .title("PanWatch")
        .inner_size(1180.0, 800.0)
        .min_inner_size(400.0, 360.0)
        .prevent_overflow_with_margin(tauri::LogicalSize::new(24.0, 48.0))
        .center()
        .profile_identifier(*workspace.id.as_bytes())
        .disable_drag_drop_handler()
        .on_navigation(move |url| loopback_origin(url, port))
        .on_download(move |webview, event| match event {
            DownloadEvent::Requested { url, destination } => {
                download_origin(&url, port)
                    && webview
                        .app_handle()
                        .path()
                        .download_dir()
                        .is_ok_and(|downloads| download_path(&downloads, destination))
            }
            _ => true,
        })
        .on_new_window(move |url, _| {
            if !loopback_origin(&url, port) {
                open_externally(&url);
            }
            NewWindowResponse::Deny
        });
    // Tauri already defaults to this directory in production. A test or
    // smoke profile must also isolate its WebView2 files from that default.
    #[cfg(target_os = "windows")]
    let builder = builder.data_directory(app.state::<Arc<Host>>().profile.clone());
    let builder = if let Some(session) = ready.session.as_ref() {
        let info = serde_json::json!({
            "mode": workspace.selection.mode(),
            "serviceOrigin": workspace.selection.remote().unwrap_or(origin.as_str()),
            "appVersion": app.state::<Arc<Host>>().app_version,
            "serviceVersion": ready.service_version,
            "session": session,
        });
        let exact_origin = serde_json::to_string(&origin).expect("JSON string");
        builder.initialization_script(format!(
            "if (location.origin === {exact_origin} && window === window.top) {{\
             Object.defineProperty(window, '__PANWATCH_DESKTOP__', {{value:Object.freeze({info})}}); }}"
        ))
    } else {
        builder
    };
    let window = builder
        .build()
        .map_err(|_| Failure::new("webview_failed"))?;
    hide_on_close(&window);
    Ok(label)
}

fn destroy_window(window: &WebviewWindow) {
    // Win32 destroys an attached menu with its window. Detach the app-wide
    // menu first so it survives the transition to the next workspace window.
    #[cfg(target_os = "windows")]
    let _ = window.remove_menu();
    let _ = window.destroy();
}

fn close_main(app: &AppHandle, host: &Host) {
    let label = host.state.lock().expect("desktop state").main_window.take();
    if let Some(label) = label {
        let handle = app.clone();
        let _ = app.run_on_main_thread(move || {
            if !handle.state::<Arc<Host>>().quitting.load(Ordering::Acquire) {
                let _ = show_chooser(&handle);
            }
            if let Some(window) = handle.get_webview_window(&label) {
                destroy_window(&window);
            }
        });
    }
}

fn show_failure(app: &AppHandle, host: &Host, failure: Failure) {
    {
        let mut state = host.state.lock().expect("desktop state");
        state.starting = false;
        state.revision += 1;
        state.failure = Some(failure);
    }
    if !host.quitting.load(Ordering::Acquire) {
        let handle = app.clone();
        let _ = app.run_on_main_thread(move || {
            let _ = show_chooser(&handle);
        });
    }
}

fn display_ready(
    app: &AppHandle,
    workspace: Workspace,
    session: WindowSession,
    host: &Host,
) -> Result<(), Failure> {
    let (result_tx, result_rx) = mpsc::sync_channel(1);
    let handle = app.clone();
    app.run_on_main_thread(move || {
        let result = if handle.state::<Arc<Host>>().quitting.load(Ordering::Acquire) {
            Err(Failure::new("shutting_down"))
        } else {
            open_main(&handle, &workspace, &session)
        };
        let _ = result_tx.send(result);
    })
    .map_err(|_| Failure::new("webview_failed"))?;
    let label = result_rx
        .recv()
        .map_err(|_| Failure::new("webview_failed"))??;
    {
        let mut state = host.state.lock().expect("desktop state");
        state.main_window = Some(label);
        state.editing = false;
        state.starting = false;
        state.revision += 1;
    }
    let handle = app.clone();
    let _ = app.run_on_main_thread(move || {
        if let Some(chooser) = handle.get_webview_window(CHOOSER) {
            destroy_window(&chooser);
        }
    });
    Ok(())
}

fn install_update(host: &Host, downloaded: update::Downloaded) -> Result<(), String> {
    let data = backend::local_data_dir(&host.profile);
    if data.join("panwatch.db").is_file() {
        backup::checkpoint(&host.resources, &data)?;
    }
    update::install(downloaded)
}

fn relaunch_after_update(app: &AppHandle, host: &Host) {
    host.quitting.store(true, Ordering::Release);
    #[cfg(target_os = "macos")]
    drop(host.instance.lock().expect("instance lock").take());
    host.exit_ready.store(true, Ordering::Release);
    app.request_restart();
}

fn run_workspaces(
    app: AppHandle,
    host: Arc<Host>,
    inbox: mpsc::Receiver<Operation>,
    initial_preferences: Option<Preferences>,
    smoke: bool,
) {
    let prefs_path = host.profile.join("state/workspaces.json");
    let mut preferences = initial_preferences;
    let mut running: Option<RunningWorkspace> = None;
    while !host.quitting.load(Ordering::Acquire) {
        let operation = match inbox.recv_timeout(Duration::from_secs(1)) {
            Ok(operation) => operation,
            Err(mpsc::RecvTimeoutError::Timeout) => {
                if let Some(active) = running.as_mut() {
                    if active.backend.running() {
                        active.poll_notifications(&app, &host);
                    } else {
                        close_main(&app, &host);
                        drop(running.take());
                        show_failure(&app, &host, Failure::new("backend_stopped"));
                        host.update_backup_menu();
                    }
                }
                continue;
            }
            Err(mpsc::RecvTimeoutError::Disconnected) => break,
        };
        if matches!(operation, Operation::Quit) {
            break;
        }
        if running.is_some() {
            host.update_backup_menu();
        }
        let Some(saved) = preferences.as_mut() else {
            show_failure(&app, &host, Failure::new("settings_invalid"));
            continue;
        };
        let (selection, new_port, backup_result, update_error) = match operation {
            Operation::Start {
                selection,
                new_port,
            } => {
                // Opening the current local workspace from the menu must not
                // tear down the WebView, unsaved edits or the running service.
                if !new_port
                    && selection == Selection::Local
                    && saved.active().is_some_and(|w| w.selection == selection)
                    && running
                        .as_mut()
                        .is_some_and(|active| active.backend.running())
                {
                    let handle = app.clone();
                    let _ = app.run_on_main_thread(move || {
                        let host = handle.state::<Arc<Host>>();
                        {
                            let mut state = host.state.lock().expect("desktop state");
                            state.editing = false;
                            state.starting = false;
                            state.revision += 1;
                        }
                        show_existing(&handle);
                        if let Some(chooser) = handle.get_webview_window(CHOOSER) {
                            destroy_window(&chooser);
                        }
                        host.update_backup_menu();
                    });
                    continue;
                }
                (selection, new_port, None, None)
            }
            Operation::Backup(action) => {
                let Some(active) = saved
                    .active()
                    .filter(|space| space.selection == Selection::Local)
                else {
                    show_failure(&app, &host, Failure::new("launch_failed"));
                    continue;
                };
                close_main(&app, &host);
                drop(running.take());
                let result = backup::run(
                    &host.resources,
                    &backend::local_data_dir(&host.profile),
                    action,
                );
                (active.selection, false, Some(result), None)
            }
            Operation::InstallUpdate(downloaded) => {
                close_main(&app, &host);
                drop(running.take());
                match install_update(&host, downloaded) {
                    Ok(()) => {
                        relaunch_after_update(&app, &host);
                        return;
                    }
                    Err(message) => match saved.active() {
                        Some(workspace) => (workspace.selection, false, None, Some(message)),
                        None => {
                            {
                                let mut state = host.state.lock().expect("desktop state");
                                state.starting = false;
                                state.revision += 1;
                            }
                            update::failure(&app, &message);
                            continue;
                        }
                    },
                }
            }
            Operation::Quit => break,
        };
        let mut workspace = saved.workspace(selection, new_port);
        close_main(&app, &host);
        drop(running.take());
        let result = (|| {
            let Ready {
                backend,
                port,
                session,
                service_version,
            } = backend::start(
                &host.resources,
                &host.profile,
                &workspace,
                &host.app_version,
                &host.server_compatibility_version,
                smoke,
                &host.quitting,
            )?;
            workspace.port = port;
            let workspace_folder = host
                .profile
                .join("workspaces")
                .join(workspace.id.to_string());
            std::fs::create_dir_all(&workspace_folder)
                .map_err(|_| Failure::new("settings_write_failed"))?;
            let mut next_preferences = saved.clone();
            next_preferences.select(workspace.clone());
            if !smoke && saved.active().as_ref() != Some(&workspace) {
                next_preferences
                    .save(&prefs_path)
                    .map_err(|_| Failure::new("settings_write_failed"))?;
            }
            *saved = next_preferences;
            display_ready(
                &app,
                workspace,
                WindowSession {
                    port,
                    session: session.clone(),
                    service_version,
                },
                &host,
            )?;
            Ok(RunningWorkspace {
                backend,
                port,
                session,
                notices: notifications::Cursor::new(workspace_folder.join("notifications.cursor")),
                next_check: Instant::now(),
            })
        })();
        match result {
            Ok(backend) => running = Some(backend),
            Err(failure) => show_failure(&app, &host, failure),
        }
        host.update_backup_menu();
        if let Some(result) = backup_result {
            backup::show_result(&app, result);
        }
        if let Some(message) = update_error {
            update::failure(&app, &message);
        }
    }
    close_main(&app, &host);
    drop(running);
    host.exit_ready.store(true, Ordering::Release);
    app.exit(0);
}

fn tray_image() -> tauri::image::Image<'static> {
    let size = 20;
    let mut rgba = vec![0; size * size * 4];
    for (start, height) in [(3, 6), (8, 10), (13, 14)] {
        for xx in start..start + 3 {
            for yy in (17 - height)..17 {
                rgba[(yy * size + xx) * 4 + 3] = 255;
            }
        }
    }
    tauri::image::Image::new_owned(rgba, size as u32, size as u32)
}

fn menus(app: &AppHandle) -> tauri::Result<()> {
    let show_label = localized(app, "显示 PanWatch", "Show PanWatch");
    let workspace_label = localized(app, "工作区…", "Workspace…");
    let quit_label = localized(app, "退出 PanWatch", "Quit PanWatch");

    let show = MenuItem::with_id(app, "show", show_label, true, None::<&str>)?;
    let workspace =
        MenuItem::with_id(app, "workspace", workspace_label, true, Some("CmdOrCtrl+,"))?;
    let quit = MenuItem::with_id(app, "quit", quit_label, true, Some("CmdOrCtrl+Q"))?;
    let check_updates = MenuItem::with_id(
        app,
        "check-updates",
        localized(app, "检查更新…", "Check for Updates…"),
        true,
        None::<&str>,
    )?;
    let app_menu = Submenu::with_items(app, "PanWatch", true, &[&show, &workspace])?;
    if app.state::<Arc<Host>>().edition.supports_local() {
        let export = MenuItem::with_id(
            app,
            "backup-export",
            localized(app, "导出备份…", "Export Backup…"),
            false,
            None::<&str>,
        )?;
        let restore = MenuItem::with_id(
            app,
            "backup-restore",
            localized(app, "恢复备份…", "Restore Backup…"),
            false,
            None::<&str>,
        )?;
        app_menu.append_items(&[&PredefinedMenuItem::separator(app)?, &export, &restore])?;
        *app.state::<Arc<Host>>()
            .backup_menu
            .lock()
            .expect("backup menu") = vec![export, restore];
    }
    app_menu.append_items(&[&PredefinedMenuItem::separator(app)?, &check_updates, &quit])?;
    let edit_menu = Submenu::with_items(
        app,
        localized(app, "编辑", "Edit"),
        true,
        &[
            &PredefinedMenuItem::undo(app, None)?,
            &PredefinedMenuItem::redo(app, None)?,
            &PredefinedMenuItem::separator(app)?,
            &PredefinedMenuItem::cut(app, None)?,
            &PredefinedMenuItem::copy(app, None)?,
            &PredefinedMenuItem::paste(app, None)?,
            &PredefinedMenuItem::select_all(app, None)?,
        ],
    )?;
    let window_menu = Submenu::with_items(
        app,
        localized(app, "窗口", "Window"),
        true,
        &[
            &PredefinedMenuItem::minimize(app, None)?,
            &PredefinedMenuItem::close_window(app, None)?,
        ],
    )?;
    let menu = Menu::with_items(app, &[&app_menu, &edit_menu, &window_menu])?;
    app.set_menu(menu)?;

    let show = MenuItem::with_id(app, "show", show_label, true, None::<&str>)?;
    let workspace = MenuItem::with_id(app, "workspace", workspace_label, true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", quit_label, true, None::<&str>)?;
    let tray_menu = Menu::with_items(app, &[&show, &workspace, &quit])?;
    let tray = TrayIconBuilder::with_id("panwatch");
    #[cfg(target_os = "macos")]
    let tray = tray.icon_templated(tray_image());
    #[cfg(not(target_os = "macos"))]
    let tray = tray.icon(tray_image());
    let tray = tray.tooltip("PanWatch").menu(&tray_menu);
    #[cfg(target_os = "windows")]
    let tray = tray
        .show_menu_on_left_click(false)
        .on_tray_icon_event(|tray, event| {
            use tauri::tray::{MouseButton, MouseButtonState, TrayIconEvent};
            if matches!(
                event,
                TrayIconEvent::Click {
                    button: MouseButton::Left,
                    button_state: MouseButtonState::Up,
                    ..
                }
            ) {
                let app = tray.app_handle();
                let handle = app.clone();
                let _ = app.run_on_main_thread(move || show_existing(&handle));
            }
        });
    #[cfg(not(target_os = "windows"))]
    let tray = tray.show_menu_on_left_click(true);
    tray.build(app)?;
    Ok(())
}

fn main() {
    #[cfg(target_os = "windows")]
    if std::env::args_os().nth(1).as_deref() == Some(std::ffi::OsStr::new("--prune-legacy-files")) {
        if option_env!("PANWATCH_DESKTOP_EDITION") == Some("full") {
            let _ = legacy_cleanup::prune();
        }
        return;
    }

    let builder = tauri::Builder::default();
    #[cfg(not(target_os = "macos"))]
    let builder = builder.plugin(tauri_plugin_single_instance::init(
        |app, _args, _working_dir| {
            let handle = app.clone();
            let _ = app.run_on_main_thread(move || show_existing(&handle));
        },
    ));
    builder
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_notification::init())
        .invoke_handler(tauri::generate_handler![
            workspace_status,
            choose_workspace,
            open_full_download
        ])
        .on_menu_event(|app, event| {
            let host = app.state::<Arc<Host>>();
            match event.id().as_ref() {
                "show" => show_existing(app),
                "workspace" => {
                    host.state.lock().expect("desktop state").editing = true;
                    let _ = show_chooser(app);
                }
                "quit" => host.request_quit(),
                "check-updates" => {
                    if !host.edition.legacy_updates() {
                        update::manual(app);
                        return;
                    }
                    let callback_host = Arc::clone(&host);
                    let callback_app = app.clone();
                    update::check(app, &host.app_version, move |downloaded| {
                        if !callback_host.request_update(downloaded) {
                            update::failure(&callback_app, "PanWatch is busy. Try the update again after the workspace is ready.");
                        }
                    });
                }
                "backup-export" | "backup-restore" => {
                    if !host.state.lock().expect("desktop state").local_ready() {
                        return;
                    }
                    let callback_host = Arc::clone(&host);
                    let callback = move |action| {
                        callback_host.request_backup(action);
                    };
                    if event.id().as_ref() == "backup-export" {
                        backup::choose_export(app, callback);
                    } else {
                        backup::choose_restore(
                            app,
                            host.resources.clone(),
                            backend::local_data_dir(&host.profile),
                            callback,
                        );
                    }
                }
                _ => {}
            }
        })
        .setup(|app| {
            let resources = app.path().resource_dir()?;
            let Identity { edition, app_version, server_compatibility_version } =
                Identity::load(&resources, &app.package_info().version.to_string())?;
            if edition.legacy_updates() && update::configured(app.handle()) {
                app.handle().plugin(tauri_plugin_updater::Builder::new().build())?;
            }
            let mut profile = app.path().app_local_data_dir()?;
            let smoke = std::env::var("PANWATCH_M0_SMOKE").as_deref() == Ok("1");
            if smoke {
                profile = profile.join("internal-smoke");
            }
            if let Some(qa_profile) =
                std::env::var_os("PANWATCH_DESKTOP_TEST_PROFILE").or_else(|| {
                    let mut args = std::env::args_os();
                    args.find(|arg| arg == "--desktop-test-profile").and_then(|_| args.next())
                }).map(PathBuf::from)
            {
                if !qa_profile.is_absolute() {
                    return Err("PANWATCH_DESKTOP_TEST_PROFILE requires an absolute path".into());
                }
                profile = qa_profile;
            }
            #[cfg(target_os = "macos")]
            let instance = {
                let app = app.handle().clone();
                let Some(instance) = single_instance::claim(&profile, move || {
                    let handle = app.clone();
                    let _ = app.run_on_main_thread(move || show_existing(&handle));
                })? else {
                    std::process::exit(0);
                };
                instance
            };
            let preferences = Preferences::load(&profile.join("state/workspaces.json"));
            let selection = if smoke {
                match std::env::var("PANWATCH_M0_REMOTE_ORIGIN") {
                    Ok(origin) => Selection::from_input("remote", &origin).ok(),
                    Err(_) => edition.supports_local().then_some(Selection::Local),
                }
            } else {
                preferences
                    .as_ref()
                    .ok()
                    .and_then(Preferences::active)
                    .map(|workspace| workspace.selection)
            };
            let (sender, receiver) = mpsc::channel();
            let state = ViewState {
                supports_local: edition.supports_local(),
                failure: preferences
                    .is_err()
                    .then(|| Failure::new("settings_invalid")),
                ..Default::default()
            };
            let host = Arc::new(Host {
                state: Mutex::new(state),
                requests: sender,
                quitting: AtomicBool::new(false),
                exit_ready: AtomicBool::new(false),
                chinese: detect_chinese(),
                profile,
                resources,
                edition,
                app_version,
                server_compatibility_version,
                backup_menu: Mutex::new(Vec::new()),
                #[cfg(target_os = "macos")]
                instance: Mutex::new(Some(instance)),
            });
            app.manage(host.clone());
            let app_for_notification = app.handle().clone();
            app.notification().on_action(move |action| {
                if action.action_id() == "tap" {
                    let handle = app_for_notification.clone();
                    let _ = app_for_notification.run_on_main_thread(move || show_existing(&handle));
                }
            })?;
            // Resolve a saved choice before the chooser's first paint. Start
            // the service in parallel with native menu and WebView creation.
            if let Some(selection) = selection {
                if let Err(code) = host.request_start(selection, false) {
                    show_failure(app.handle(), &host, Failure::new(code));
                }
            }
            let handle = app.handle().clone();
            thread::spawn(move || {
                run_workspaces(handle, host, receiver, preferences.ok(), smoke);
            });
            menus(app.handle())?;
            show_chooser(app.handle())?;
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("build PanWatch launcher")
        .run(|app, event| match event {
            RunEvent::ExitRequested { api, .. } => {
                if let Some(host) = app.try_state::<Arc<Host>>() {
                    if !host.exit_ready.load(Ordering::Acquire) {
                        api.prevent_exit();
                        host.request_quit();
                    }
                }
            }
            #[cfg(target_os = "macos")]
            RunEvent::Reopen {
                has_visible_windows: false,
                ..
            } => show_existing(app),
            _ => {}
        });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lite_cannot_back_up_a_retained_local_workspace() {
        let mut state = ViewState {
            supports_local: false,
            selection: Some(Selection::Local),
            main_window: Some("saved-workspace".into()),
            ..Default::default()
        };
        assert!(!state.local_ready());
        state.supports_local = true;
        assert!(state.local_ready());
    }

    #[test]
    fn downloads_only_use_the_authorized_webview_origin() {
        let port = 45321;
        for allowed in [
            "http://127.0.0.1:45321/api/report.pdf",
            "blob:http://127.0.0.1:45321/generated-csv",
        ] {
            assert!(download_origin(&Url::parse(allowed).unwrap(), port));
        }
        for denied in [
            "http://127.0.0.1:45322/file.pdf",
            "http://localhost:45321/file.csv",
            "blob:http://127.0.0.1:45322/generated-file",
            "blob:https://example.test/id",
            "file:///tmp/report.pdf",
        ] {
            assert!(!download_origin(&Url::parse(denied).unwrap(), port));
        }
    }
}
