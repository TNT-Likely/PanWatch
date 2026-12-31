use semver::Version;
use serde::Deserialize;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;
use tauri::{AppHandle, Url};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};
use tauri_plugin_updater::{Update, UpdaterExt};

static CHECKING: AtomicBool = AtomicBool::new(false);
const RELEASE_LIST: &str = "https://api.github.com/repos/TNT-Likely/PanWatch/releases?per_page=30";
const DOWNLOAD_BASE: &str = "https://github.com/TNT-Likely/PanWatch/releases/download";
const RELEASE_ASSETS: &[&str] = &[
    "PanWatch-macOS-arm64.dmg",
    "PanWatch-macOS-arm64.app.tar.gz",
    "PanWatch-macOS-arm64.app.tar.gz.sig",
    "macos-update.json",
];

#[derive(Deserialize)]
struct ReleaseAsset {
    name: String,
}

#[derive(Deserialize)]
struct GitHubRelease {
    tag_name: String,
    draft: bool,
    prerelease: bool,
    assets: Vec<ReleaseAsset>,
}

fn newest_desktop_release(releases: Vec<GitHubRelease>, installed: &Version) -> Option<Version> {
    releases
        .into_iter()
        .filter(|release| {
            !release.draft
                && !release.prerelease
                && RELEASE_ASSETS
                    .iter()
                    .all(|name| release.assets.iter().any(|asset| asset.name == *name))
        })
        .filter_map(|release| Version::parse(&release.tag_name).ok())
        .filter(|version| version.pre.is_empty() && version.build.is_empty() && version > installed)
        .max()
}

async fn discover(installed: &Version) -> Result<Option<Version>, reqwest::Error> {
    let releases = reqwest::Client::builder()
        .timeout(Duration::from_secs(10))
        .user_agent("PanWatch macOS updater")
        .build()?
        .get(RELEASE_LIST)
        .header("Accept", "application/vnd.github+json")
        .send()
        .await?
        .error_for_status()?
        .json()
        .await?;
    Ok(newest_desktop_release(releases, installed))
}

pub(crate) struct Downloaded {
    update: Update,
    bytes: Vec<u8>,
}

struct UpdateGuard;

impl Drop for UpdateGuard {
    fn drop(&mut self) {
        CHECKING.store(false, Ordering::Release);
    }
}

fn show(app: &AppHandle, message: &str, kind: MessageDialogKind) {
    app.dialog()
        .message(message)
        .title("PanWatch updates")
        .kind(kind)
        .show(|_| {});
}

pub(crate) fn check(
    app: &AppHandle,
    installed_version: &str,
    on_ready: impl FnOnce(Downloaded) + Send + 'static,
) {
    let Some(config) = app.config().plugins.0.get("updater") else {
        show(
            app,
            "This candidate uses manual updates.",
            MessageDialogKind::Info,
        );
        return;
    };
    if config
        .get("pubkey")
        .and_then(serde_json::Value::as_str)
        .is_none_or(str::is_empty)
    {
        show(
            app,
            "This candidate uses manual updates.",
            MessageDialogKind::Info,
        );
        return;
    }
    let Ok(installed) = Version::parse(installed_version) else {
        show(
            app,
            "The installed version could not be verified.",
            MessageDialogKind::Error,
        );
        return;
    };
    if CHECKING.swap(true, Ordering::AcqRel) {
        show(
            app,
            "An update check or download is already running.",
            MessageDialogKind::Info,
        );
        return;
    }
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        let guard = UpdateGuard;
        let version = match discover(&installed).await {
            Ok(Some(version)) => version,
            Ok(None) => {
                show(&app, "PanWatch is up to date.", MessageDialogKind::Info);
                return;
            }
            Err(_) => {
                show(
                    &app,
                    "PanWatch could not check for updates. Try again later.",
                    MessageDialogKind::Warning,
                );
                return;
            }
        };
        let endpoint = Url::parse(&format!("{DOWNLOAD_BASE}/{version}/macos-update.json"))
            .expect("validated release version in GitHub URL");
        let expected = version.clone();
        let updater = app
            .updater_builder()
            .timeout(Duration::from_secs(180))
            .version_comparator(move |_, release| {
                release.version == expected && release.version > installed
            })
            .endpoints(vec![endpoint])
            .and_then(|builder| builder.build());
        let update = match updater {
            Ok(updater) => updater.check().await,
            Err(error) => Err(error),
        };
        let update = match update {
            Ok(Some(update)) if trusted_release(&update) => update,
            Ok(None) => {
                show(&app, "PanWatch is up to date.", MessageDialogKind::Info);
                return;
            }
            _ => {
                show(
                    &app,
                    "A verified macOS update is currently unavailable. Try again later.",
                    MessageDialogKind::Warning,
                );
                return;
            }
        };
        let app_for_download = app.clone();
        app.dialog()
            .message(format!("Download and install PanWatch {}? PanWatch will restart after installation. An open remote service continues running.", update.version))
            .title("PanWatch update available")
            .buttons(MessageDialogButtons::OkCancelCustom("Download and install".to_owned(), "Cancel".to_owned()))
            .show(move |confirmed| {
                if !confirmed {
                    return;
                }
                tauri::async_runtime::spawn(async move {
                    let _guard = guard;
                    match update.download(|_, _| {}, || {}).await {
                        Ok(bytes) => on_ready(Downloaded { update, bytes }),
                        Err(_) => show(&app_for_download, "The download could not be verified. Try again later.", MessageDialogKind::Error),
                    }
                });
            });
    });
}

fn trusted_release(update: &Update) -> bool {
    let url = &update.download_url;
    let path = format!(
        "/TNT-Likely/PanWatch/releases/download/{}/PanWatch-macOS-arm64.app.tar.gz",
        update.version
    );
    url.scheme() == "https"
        && url.host_str() == Some("github.com")
        && url.port().is_none()
        && url.path() == path
        && url.username().is_empty()
        && url.password().is_none()
        && url.query().is_none()
        && url.fragment().is_none()
}

pub(crate) fn install(update: Downloaded) -> Result<(), String> {
    update.update.install(update.bytes)
        .map_err(|_| "The verified update could not be installed. PanWatch will reopen the current workspace.".to_owned())
}

pub(crate) fn failure(app: &AppHandle, message: &str) {
    show(app, message, MessageDialogKind::Error);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn discovers_a_complete_stable_desktop_release_among_server_releases() {
        let release = |tag: &str, draft, prerelease, complete| GitHubRelease {
            tag_name: tag.to_owned(),
            draft,
            prerelease,
            assets: if complete {
                RELEASE_ASSETS
                    .iter()
                    .map(|name| ReleaseAsset {
                        name: (*name).to_owned(),
                    })
                    .collect()
            } else {
                Vec::new()
            },
        };
        let releases = vec![
            release("0.31.0", false, false, false),
            release("0.29.1", true, false, true),
            release("0.29.0-rc.1", false, true, true),
            release("0.28.1", false, false, true),
            release("0.28.0", false, false, true),
        ];
        assert_eq!(
            newest_desktop_release(releases, &Version::parse("0.27.1-rc.1").unwrap()),
            Some(Version::parse("0.28.1").unwrap())
        );
    }
}
