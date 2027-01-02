use semver::Version;
use serde::Deserialize;
use serde_json::Value;
use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;
use tauri::{AppHandle, Url};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};
use tauri_plugin_updater::{Update, UpdaterExt};

static CHECKING: AtomicBool = AtomicBool::new(false);
const RELEASE_LIST: &str = "https://api.github.com/repos/TNT-Likely/PanWatch/releases?per_page=30";
const DOWNLOAD_BASE: &str = "https://github.com/TNT-Likely/PanWatch/releases/download";
const UPDATE_MANIFEST: &str = "desktop-update.json";
const TARGETS: &[(&str, &str)] = &[
    ("darwin-aarch64", "PanWatch-macOS-arm64.app.tar.gz"),
    ("windows-x86_64", "PanWatch-Windows-x64-setup.exe"),
];
const RELEASE_ASSETS: &[&str] = &[
    "PanWatch-macOS-arm64.dmg",
    TARGETS[0].1,
    "PanWatch-macOS-arm64.app.tar.gz.sig",
    TARGETS[1].1,
    "PanWatch-Windows-x64-setup.exe.sig",
    "desktop-release.json",
    UPDATE_MANIFEST,
    "SHA256SUMS.txt",
];

#[derive(Deserialize)]
struct ReleaseAsset {
    name: String,
    state: String,
    size: u64,
}

#[derive(Deserialize)]
struct PairedManifest {
    version: String,
    platforms: HashMap<String, PlatformUpdate>,
}

#[derive(Deserialize)]
struct PlatformUpdate {
    url: String,
    signature: String,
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
                && RELEASE_ASSETS.iter().all(|name| {
                    let mut assets = release.assets.iter().filter(|asset| asset.name == *name);
                    assets
                        .next()
                        .is_some_and(|asset| asset.state == "uploaded" && asset.size > 0)
                        && assets.next().is_none()
                })
        })
        .filter_map(|release| Version::parse(&release.tag_name).ok())
        .filter(|version| version.pre.is_empty() && version.build.is_empty() && version > installed)
        .max()
}

async fn discover(installed: &Version) -> Result<Option<Version>, reqwest::Error> {
    let releases = reqwest::Client::builder()
        .timeout(Duration::from_secs(10))
        .user_agent("PanWatch desktop updater")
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

pub(crate) fn configured(app: &AppHandle) -> bool {
    app.config()
        .plugins
        .0
        .get("updater")
        .and_then(|config| config.get("pubkey"))
        .and_then(Value::as_str)
        .is_some_and(|key| !key.is_empty())
}

pub(crate) fn manual(app: &AppHandle) {
    let message = crate::localized(
        app,
        "请下载并安装最新版 PanWatch，完成手动更新。\nhttps://panwatch.beejz.com/zh/download/",
        "To update PanWatch manually, download and install the latest version.\nhttps://panwatch.beejz.com/download/",
    );
    app.dialog()
        .message(message)
        .title(crate::localized(app, "更新 PanWatch", "PanWatch updates"))
        .kind(MessageDialogKind::Info)
        .show(|_| {});
}

pub(crate) fn check(
    app: &AppHandle,
    installed_version: &str,
    on_ready: impl FnOnce(Downloaded) + Send + 'static,
) {
    if !configured(app) {
        manual(app);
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
        let endpoint = Url::parse(&format!("{DOWNLOAD_BASE}/{version}/{UPDATE_MANIFEST}"))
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
                    "A verified PanWatch update is currently unavailable. Try again later.",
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
    let target = if cfg!(all(target_os = "macos", target_arch = "aarch64")) {
        TARGETS[0].0
    } else if cfg!(all(target_os = "windows", target_arch = "x86_64")) {
        TARGETS[1].0
    } else {
        return false;
    };
    matches_paired_manifest(
        &update.raw_json,
        &update.version,
        target,
        update.download_url.as_str(),
        &update.signature,
    )
}

fn matches_paired_manifest(
    raw: &Value,
    version: &str,
    target: &str,
    download_url: &str,
    signature: &str,
) -> bool {
    let Ok(manifest) = serde_json::from_value::<PairedManifest>(raw.clone()) else {
        return false;
    };
    manifest.version == version
        && manifest.platforms.len() == TARGETS.len()
        && TARGETS.iter().all(|(name, asset)| {
            manifest.platforms.get(*name).is_some_and(|row| {
                row.url == format!("{DOWNLOAD_BASE}/{version}/{asset}")
                    && !row.signature.trim().is_empty()
            })
        })
        && manifest
            .platforms
            .get(target)
            .is_some_and(|row| row.url == download_url && row.signature == signature)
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
                        state: "uploaded".to_owned(),
                        size: 1,
                    })
                    .collect()
            } else {
                Vec::new()
            },
        };
        let mut mac_only = release("0.31.2", false, false, true);
        mac_only
            .assets
            .retain(|asset| !asset.name.contains("-Windows-"));
        let mut incomplete_upload = release("0.31.1", false, false, true);
        incomplete_upload.assets[0].state = "starter".to_owned();
        let mut empty_upload = release("0.31.0", false, false, true);
        empty_upload.assets[0].size = 0;
        let releases = vec![
            mac_only,
            incomplete_upload,
            empty_upload,
            release("0.30.0", false, false, false),
            release("0.29.1", true, false, true),
            release("0.29.0-rc.1", false, false, true),
            release("0.28.1", false, false, true),
            release("0.28.0", false, false, true),
        ];
        assert_eq!(
            newest_desktop_release(releases, &Version::parse("0.27.1-rc.1").unwrap()),
            Some(Version::parse("0.28.1").unwrap())
        );
    }

    #[test]
    fn accepts_the_same_manifest_for_both_desktop_targets() {
        let version = "0.28.1";
        let mac_url = format!("{DOWNLOAD_BASE}/{version}/{}", TARGETS[0].1);
        let win_url = format!("{DOWNLOAD_BASE}/{version}/{}", TARGETS[1].1);
        let manifest = serde_json::json!({
            "version": version,
            "platforms": {
                "darwin-aarch64": { "url": mac_url, "signature": "mac-sig" },
                "windows-x86_64": { "url": win_url, "signature": "win-sig" },
            }
        });
        assert!(matches_paired_manifest(
            &manifest,
            version,
            TARGETS[0].0,
            &mac_url,
            "mac-sig"
        ));
        assert!(matches_paired_manifest(
            &manifest,
            version,
            TARGETS[1].0,
            &win_url,
            "win-sig"
        ));
        assert!(!matches_paired_manifest(
            &manifest,
            version,
            TARGETS[0].0,
            &win_url,
            "win-sig"
        ));

        let mut bad = manifest.clone();
        bad["platforms"]["windows-x86_64"]["url"] =
            serde_json::json!(win_url.replace(version, "0.28.0"));
        assert!(!matches_paired_manifest(
            &bad,
            version,
            TARGETS[0].0,
            &mac_url,
            "mac-sig"
        ));
        let mut missing = manifest;
        missing["platforms"]
            .as_object_mut()
            .unwrap()
            .remove("windows-x86_64");
        assert!(!matches_paired_manifest(
            &missing,
            version,
            TARGETS[0].0,
            &mac_url,
            "mac-sig"
        ));
    }
}
