use crate::backend::request_json;
use serde::Deserialize;
use std::fs::{self, OpenOptions};
use std::io::{self, Write};
use std::path::PathBuf;
use std::sync::atomic::AtomicBool;
use std::time::Duration;
use tauri::AppHandle;
use tauri_plugin_notification::NotificationExt;

#[derive(Deserialize)]
struct Inbox {
    active: bool,
    #[serde(rename = "observedId")]
    observed_id: u64,
    items: Vec<InboxItem>,
}

#[derive(Deserialize)]
struct InboxItem {
    id: u64,
    title: String,
}

pub(crate) struct Cursor {
    path: PathBuf,
    observed: Option<u64>,
}

impl Cursor {
    pub(crate) fn new(path: PathBuf) -> Self {
        let observed = fs::read_to_string(&path)
            .ok()
            .and_then(|data| data.trim().parse().ok());
        Self { path, observed }
    }

    fn save(&mut self, observed: u64) -> io::Result<()> {
        let temporary = self.path.with_extension("pending");
        let mut file = OpenOptions::new()
            .create(true)
            .truncate(true)
            .write(true)
            .open(&temporary)?;
        writeln!(file, "{observed}")?;
        file.sync_all()?;
        fs::rename(temporary, &self.path)?;
        self.observed = Some(observed);
        Ok(())
    }

    pub(crate) fn poll(
        &mut self,
        app: &AppHandle,
        port: u16,
        session: &str,
        foreground_visible: bool,
        quitting: &AtomicBool,
    ) {
        let path = self.observed.map_or_else(
            || "/_desktop/notifications".to_owned(),
            |after| format!("/_desktop/notifications?after={after}"),
        );
        let Ok((200, json)) = request_json(
            port,
            session,
            "GET",
            &path,
            None,
            Duration::from_secs(5),
            quitting,
        ) else {
            return;
        };
        let Ok(inbox) = serde_json::from_value::<Inbox>(json) else {
            return;
        };
        if !inbox.active || self.observed == Some(inbox.observed_id) {
            return;
        }
        let last = self.observed.unwrap_or(inbox.observed_id);
        if self.save(inbox.observed_id).is_err() || foreground_visible {
            return;
        }
        let mut recent = inbox.items.into_iter().filter(|entry| entry.id > last);
        let Some(entry) = recent.next_back() else {
            return;
        };
        let count = recent.count();
        let body = if count == 0 {
            entry.title
        } else {
            format!("{} (+{count})", entry.title)
        };
        let _ = app
            .notification()
            .builder()
            .title("PanWatch")
            .body(body)
            .show();
    }
}
