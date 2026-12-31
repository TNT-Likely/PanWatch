use serde::{Deserialize, Serialize};
use std::fs::{self, File, OpenOptions};
use std::io::{self, Write};
use std::path::Path;
use tauri::Url;
use uuid::Uuid;

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(tag = "mode", rename_all = "lowercase")]
pub enum Selection {
    Local,
    Remote { origin: String },
}

impl Selection {
    pub fn from_input(mode: &str, remote: &str) -> Result<Self, &'static str> {
        if mode == "local" {
            return Ok(Self::Local);
        }
        if mode != "remote" {
            return Err("invalid_mode");
        }
        let remote = remote.trim();
        let authority = remote
            .strip_prefix("https://")
            .and_then(|suffix| suffix.split('/').next())
            .ok_or("invalid_https")?;
        if authority.contains(['@', '%'])
            || authority.ends_with(':')
            || remote
                .chars()
                .any(|c| c.is_whitespace() || c.is_control() || c == '\\')
        {
            return Err("invalid_https");
        }
        let url = Url::parse(remote).map_err(|_| "invalid_https")?;
        if url.host().is_none()
            || url.port() == Some(0)
            || !url.username().is_empty()
            || url.password().is_some()
            || url.path() != "/"
            || url.query().is_some()
            || url.fragment().is_some()
        {
            return Err("invalid_https");
        }
        Ok(Self::Remote {
            origin: url.origin().ascii_serialization(),
        })
    }

    pub fn remote(&self) -> Option<&str> {
        match self {
            Self::Remote { origin } => Some(origin),
            Self::Local => None,
        }
    }

    pub fn mode(&self) -> &'static str {
        match self {
            Self::Local => "local",
            Self::Remote { .. } => "remote",
        }
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
pub struct Workspace {
    pub id: Uuid,
    pub selection: Selection,
    pub port: u16,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct Preferences {
    version: u32,
    active: Option<Uuid>,
    workspaces: Vec<Workspace>,
}

impl Default for Preferences {
    fn default() -> Self {
        Self {
            version: 1,
            active: None,
            workspaces: Vec::new(),
        }
    }
}

impl Preferences {
    pub fn load(path: &Path) -> io::Result<Self> {
        let prefs: Self = match fs::read(path) {
            Ok(bytes) => serde_json::from_slice(&bytes)?,
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(Self::default()),
            Err(error) => return Err(error),
        };
        if prefs.version != 1
            || (prefs.active.is_some() && prefs.active().is_none())
            || prefs.workspaces.iter().any(|space| {
                space.port == 0
                    || Selection::from_input(
                        space.selection.mode(),
                        space.selection.remote().unwrap_or_default(),
                    ) != Ok(space.selection.clone())
            })
        {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "invalid workspace settings",
            ));
        }
        Ok(prefs)
    }

    pub fn active(&self) -> Option<Workspace> {
        self.workspaces
            .iter()
            .find(|space| Some(space.id) == self.active)
            .cloned()
    }

    pub fn workspace(&self, selection: Selection, reset_port: bool) -> Workspace {
        let mut space = self
            .workspaces
            .iter()
            .find(|space| space.selection == selection)
            .cloned()
            .unwrap_or_else(|| Workspace {
                id: Uuid::new_v4(),
                selection,
                port: 0,
            });
        if reset_port {
            space.port = 0;
        }
        space
    }

    pub fn select(&mut self, workspace: Workspace) {
        self.active = Some(workspace.id);
        self.workspaces.retain(|saved| saved.id != workspace.id);
        self.workspaces.push(workspace);
    }

    pub fn save(&self, path: &Path) -> io::Result<()> {
        let directory = path.parent().ok_or_else(|| {
            io::Error::new(io::ErrorKind::InvalidInput, "missing settings directory")
        })?;
        fs::create_dir_all(directory)?;
        let temporary = directory.join(format!("workspaces-{}.tmp", Uuid::new_v4()));
        let result = (|| {
            let mut file = OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(&temporary)?;
            serde_json::to_writer(&mut file, self)?;
            file.write_all(b"\n")?;
            file.sync_all()?;
            fs::rename(&temporary, path)?;
            #[cfg(unix)]
            File::open(directory)?.sync_all()?;
            Ok(())
        })();
        if result.is_err() {
            let _ = fs::remove_file(&temporary);
        }
        result
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalizes_only_https_origins() {
        assert_eq!(
            Selection::from_input("remote", " https://Example.TEST:443/ ")
                .unwrap()
                .remote(),
            Some("https://example.test")
        );
        assert_eq!(
            Selection::from_input("remote", "https://[::1]:4433")
                .unwrap()
                .remote(),
            Some("https://[::1]:4433")
        );
        for invalid in [
            "https:example.test",
            "http://example.test",
            "https://test:0",
            "https://test:",
            "https://bad@host",
            "https://@host",
            "https://test/path",
            "https://test/?",
            "https://test/#",
            "https://test\\@host",
            "https://t%65st",
            "https://test\n/",
        ] {
            assert!(
                Selection::from_input("remote", invalid).is_err(),
                "{invalid:?}"
            );
        }
    }

    #[test]
    fn switching_preserves_distinct_stored_profiles_and_ports() {
        let mut prefs = Preferences::default();
        let mut local = prefs.workspace(Selection::Local, false);
        let remote_selection = Selection::from_input("remote", "https://example.test").unwrap();
        let mut remote = prefs.workspace(remote_selection.clone(), false);
        local.port = 1234;
        remote.port = 1235;
        assert_ne!(local.id, remote.id);
        prefs.select(local.clone());
        prefs.select(remote.clone());
        let switch_back = prefs.workspace(Selection::Local, false);
        let recover_port = prefs.workspace(remote_selection, true);
        assert_eq!(prefs.active(), Some(remote.clone()));
        assert_eq!(switch_back, local);
        assert_eq!(recover_port.id, remote.id);
        assert_eq!(recover_port.port, 0);
    }

    #[test]
    fn saved_profiles_survive_restarts_and_can_be_replaced() {
        let folder =
            std::env::temp_dir().join(format!("panwatch-settings-test-{}", Uuid::new_v4()));
        let path = folder.join("workspaces.json");
        let mut prefs = Preferences::load(&path).unwrap();
        let mut workspace = prefs.workspace(Selection::Local, false);
        workspace.port = 44444;
        prefs.select(workspace.clone());
        prefs.save(&path).unwrap();
        assert_eq!(
            Preferences::load(&path).unwrap().active(),
            Some(workspace.clone())
        );
        workspace.port = 44445;
        prefs.select(workspace.clone());
        prefs.save(&path).unwrap();
        assert_eq!(Preferences::load(&path).unwrap().active(), Some(workspace));
        fs::remove_dir_all(folder).unwrap();
    }
}
