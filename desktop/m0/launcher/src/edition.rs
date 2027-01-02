use crate::workspace::Selection;
use serde::Deserialize;
use std::{fs, io, path::Path};

#[derive(Clone, Copy, Debug, Default, Deserialize, Eq, PartialEq)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Edition {
    #[default]
    #[serde(skip)]
    Legacy,
    Lite,
    Full,
}

impl Edition {
    pub fn supports_local(self) -> bool {
        self != Self::Lite
    }

    pub fn supports_selection(self, selection: &Selection) -> bool {
        self.supports_local() || selection.remote().is_some()
    }

    pub fn legacy_updates(self) -> bool {
        self == Self::Legacy
    }

    fn matches_build(self, compiled: Option<&str>) -> bool {
        match self {
            Self::Legacy => compiled.is_none(),
            Self::Lite => compiled == Some("lite"),
            Self::Full => compiled == Some("full"),
        }
    }
}

#[derive(Default, Deserialize)]
struct PackagedIdentity {
    #[serde(default)]
    edition: Edition,
    version: Option<String>,
    server_compatibility_version: Option<String>,
}

pub(crate) struct Identity {
    pub edition: Edition,
    pub app_version: String,
    pub server_compatibility_version: String,
}

impl Identity {
    pub fn load(resources: &Path, fallback: &str) -> io::Result<Self> {
        let compiled = option_env!("PANWATCH_DESKTOP_EDITION");
        let packaged = match fs::read(resources.join("identity.json")) {
            Ok(contents) => serde_json::from_slice::<PackagedIdentity>(&contents)?,
            Err(error)
                if error.kind() == io::ErrorKind::NotFound
                    && cfg!(debug_assertions)
                    && compiled.is_none() =>
            {
                PackagedIdentity::default()
            }
            Err(error) => return Err(error),
        };
        Self::from_packaged(packaged, compiled, fallback)
    }

    fn from_packaged(
        packaged: PackagedIdentity,
        compiled: Option<&str>,
        fallback: &str,
    ) -> io::Result<Self> {
        if !packaged.edition.matches_build(compiled) {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "PanWatch installation edition does not match its launcher",
            ));
        }
        let app_version = version(packaged.version).unwrap_or_else(|| fallback.to_owned());
        let server_compatibility_version =
            version(packaged.server_compatibility_version).unwrap_or_else(|| app_version.clone());
        Ok(Self {
            edition: packaged.edition,
            app_version,
            server_compatibility_version,
        })
    }
}

fn version(raw: Option<String>) -> Option<String> {
    raw?.parse::<semver::Version>()
        .ok()
        .map(|version| version.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn resource_edition_must_match_the_compiled_launcher() {
        let identity = |edition, compiled| {
            Identity::from_packaged(
                PackagedIdentity {
                    edition,
                    ..Default::default()
                },
                compiled,
                "0.2.0",
            )
        };
        assert!(identity(Edition::Lite, Some("lite")).is_ok());
        assert!(identity(Edition::Full, Some("full")).is_ok());
        assert!(identity(Edition::Lite, Some("full")).is_err());
        assert!(identity(Edition::Full, Some("lite")).is_err());
        assert!(identity(Edition::Legacy, Some("lite")).is_err());
        assert!(identity(Edition::Lite, None).is_err());
        assert!(identity(Edition::Legacy, None).is_ok());
        assert!(serde_json::from_str::<PackagedIdentity>(r#"{"edition":"other"}"#).is_err());
    }

    #[test]
    fn lite_blocks_local_and_both_new_editions_disable_legacy_updates() {
        let remote = Selection::from_input("remote", "https://panwatch.example.com").unwrap();
        assert!(Edition::Lite.supports_selection(&remote));
        assert!(!Edition::Lite.supports_selection(&Selection::Local));
        assert!(Edition::Full.supports_selection(&Selection::Local));
        assert!(!Edition::Lite.legacy_updates());
        assert!(!Edition::Full.legacy_updates());
        assert!(Edition::Legacy.legacy_updates());
    }
}
