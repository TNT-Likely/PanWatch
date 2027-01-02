use serde_json::Value;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use tauri::AppHandle;
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};

pub(crate) enum Action {
    Export(PathBuf),
    Restore(PathBuf),
}

fn invoke(
    resources: &Path,
    data_dir: &Path,
    operation: &str,
    path: Option<&Path>,
) -> Result<Value, String> {
    let executable = resources
        .join("backend")
        .join(format!("panwatch-m0{}", std::env::consts::EXE_SUFFIX));
    let output = Command::new(executable)
        .arg("--data-dir")
        .arg(data_dir)
        .arg(operation)
        .args(path)
        .env_remove("PANWATCH_DESKTOP_SESSION")
        .env_remove("PANWATCH_DESKTOP_RUNTIME")
        .stdin(Stdio::null())
        .output()
        .map_err(|_| "Could not start the backup utility.".to_owned())?;
    let data: Value = serde_json::from_slice(&output.stdout)
        .map_err(|_| "The backup utility did not return a result.".to_owned())?;
    if !output.status.success() {
        return Err(data
            .get("message")
            .and_then(Value::as_str)
            .unwrap_or("The backup operation could not be completed.")
            .to_owned());
    }
    Ok(data)
}

pub(crate) fn checkpoint(resources: &Path, data_dir: &Path) -> Result<Value, String> {
    invoke(resources, data_dir, "--checkpoint", None)
}

pub(crate) fn run(resources: &Path, data_dir: &Path, action: Action) -> Result<Value, String> {
    match action {
        Action::Export(path) => invoke(resources, data_dir, "--export-backup", Some(&path)),
        Action::Restore(path) => invoke(resources, data_dir, "--restore-backup", Some(&path)),
    }
}

pub(crate) fn choose_export(app: &AppHandle, on_confirm: impl FnOnce(Action) + Send + 'static) {
    app.dialog()
        .file()
        .set_title("Export PanWatch backup")
        .set_file_name("PanWatch-backup.zip")
        .add_filter("PanWatch backup", &["zip"])
        .save_file(move |selected| {
            if let Some(path) = selected.and_then(|file| file.into_path().ok()) {
                on_confirm(Action::Export(path));
            }
        });
}

pub(crate) fn choose_restore(
    app: &AppHandle,
    resources: PathBuf,
    data_dir: PathBuf,
    on_confirm: impl FnOnce(Action) + Send + 'static,
) {
    let app_for_picker = app.clone();
    app.dialog()
        .file()
        .set_title("Restore PanWatch backup")
        .add_filter("PanWatch backup", &["zip"])
        .pick_file(move |selected| {
            let Some(path) = selected.and_then(|file| file.into_path().ok()) else {
                return;
            };
            std::thread::spawn(move || {
                match invoke(&resources, &data_dir, "--inspect-backup", Some(&path)) {
                    Ok(_) => app_for_picker
                        .dialog()
                        .message("Restore this backup into the local workspace? PanWatch saves the current data as a recovery point and pauses imported schedules.")
                        .title("Restore PanWatch backup")
                        .kind(MessageDialogKind::Warning)
                        .buttons(MessageDialogButtons::OkCancelCustom("Restore backup".to_owned(), "Cancel".to_owned()))
                        .show(move |confirmed| {
                            if confirmed {
                                on_confirm(Action::Restore(path));
                            }
                        }),
                    Err(message) => show_result(&app_for_picker, Err(message)),
                }
            });
        });
}

pub(crate) fn show_result(app: &AppHandle, result: Result<Value, String>) {
    let (message, kind) = match result {
        Ok(data) => {
            let recovery = data.get("recovery_directory").and_then(Value::as_str);
            let message = match recovery {
                Some(path) => format!("Backup restored. Previous data is retained at:\n{path}"),
                None => "Backup operation completed.".to_owned(),
            };
            (message, MessageDialogKind::Info)
        }
        Err(message) => (message, MessageDialogKind::Error),
    };
    app.dialog()
        .message(message)
        .title("PanWatch backup")
        .kind(kind)
        .show(|_| {});
}
