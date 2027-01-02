//! Best-effort Windows installer maintenance. Never accept a caller-supplied path.
use crate::{Edition, Identity};
use sha2::{Digest, Sha256};
use std::collections::HashSet;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read};
use std::os::windows::fs::{MetadataExt, OpenOptionsExt};
use std::os::windows::io::AsRawHandle;
use std::path::{Component, Path};
use windows_sys::Win32::Storage::FileSystem::{
    FileDispositionInfo, SetFileInformationByHandle, DELETE, FILE_ATTRIBUTE_REPARSE_POINT,
    FILE_DISPOSITION_INFO, FILE_FLAG_BACKUP_SEMANTICS, FILE_FLAG_OPEN_REPARSE_POINT,
    FILE_GENERIC_READ, FILE_SHARE_READ, FILE_SHARE_WRITE,
};

// SHA-256, bytes and path relative to backend/_internal from desktop/0.1.0
// (setup SHA-256 ac00d49f84e60a4eb26b00010b1519f2e9977cf2325e44da1c054e12806f3632).
// The staging step also excludes any path brought back by the current build.
const RETIRED: &str = include_str!("../retired-0.1.0.txt");

// These two releases predate installed inventories. A machine can have leftovers
// from both releases, so checking only the last installed version is insufficient.
const PRE_INVENTORY_UI: [&str; 2] = [
    include_str!("../frontend-0.2.0.sha256"),
    include_str!("../frontend-0.2.1.sha256"),
];

pub fn prune() -> io::Result<()> {
    let executable = std::env::current_exe()?;
    let Some(root) = executable.parent() else {
        return Ok(());
    };
    let _install = pin_directory(root)?;
    let edition = Identity::load(root, env!("CARGO_PKG_VERSION"))?.edition;
    if let Some(name) = option_env!("PANWATCH_UI_MANIFEST") {
        // Neither maintenance task should prevent the other one from running.
        let _ = prune_ui(root, name);
    }
    if edition != Edition::Full {
        return Ok(());
    }

    let _backend = pin_directory(&root.join("backend"))?;
    let internal = root.join("backend/_internal");
    let _internal = pin_directory(&internal)?;
    for line in RETIRED.lines() {
        let mut fields = line.splitn(3, ' ');
        if let (Some(hash), Some(Ok(size)), Some(name)) =
            (fields.next(), fields.next().map(str::parse), fields.next())
        {
            // Missing, modified and in-use files are normal. Retry on the next install.
            let _ = remove_if_unchanged(&internal, Path::new(name), Some(size), hash);
        }
    }
    Ok(())
}

fn read_inventory(dir: &Path, name: &str) -> io::Result<String> {
    let file = OpenOptions::new()
        .read(true)
        .share_mode(FILE_SHARE_READ)
        .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT)
        .open(dir.join(name))?;
    let meta = file.metadata()?;
    if !meta.is_file() || meta.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
        return Err(io::ErrorKind::InvalidData.into());
    }
    let mut contents = String::new();
    file.take(4 * 1024 * 1024).read_to_string(&mut contents)?;
    if contents.len() as u64 != meta.len()
        || name
            != format!(
                "{}.sha256",
                hex::encode(Sha256::digest(contents.as_bytes()))
            )
    {
        return Err(io::ErrorKind::InvalidData.into());
    }
    Ok(contents)
}

fn entries(inventory: &str) -> io::Result<Vec<(&str, &str)>> {
    let mut entries = Vec::new();
    for line in inventory.lines() {
        let (hash, path) = line.split_once("  ").ok_or(io::ErrorKind::InvalidData)?;
        // Use only normal relative names. Reject alternate streams, Windows
        // separators, trailing-dot/space aliases and short-name aliases.
        if hash.len() != 64
            || !hash.bytes().all(|b| b.is_ascii_hexdigit())
            || path.contains(['\\', ':', '~', '<', '>', '"', '|', '?', '*'])
            || path.chars().any(char::is_control)
            || path
                .split('/')
                .any(|part| part.is_empty() || part.ends_with(['.', ' ']))
        {
            return Err(io::ErrorKind::InvalidData.into());
        }
        entries.push((hash, path));
    }
    if !entries.iter().any(|(_, path)| *path == "index.html") {
        return Err(io::ErrorKind::InvalidData.into());
    }
    Ok(entries)
}

fn prune_ui(root: &Path, current_name: &str) -> io::Result<()> {
    let manifests = root.join("ui-manifests");
    let _manifests = pin_directory(&manifests)?;
    let ui = root.join("static");
    let _ui = pin_directory(&ui)?;
    let inventory = read_inventory(&manifests, current_name)?;
    let current: HashSet<_> = entries(&inventory)?
        .into_iter()
        .map(|(_, path)| path.to_lowercase())
        .collect();
    let retire = |old: &str| -> io::Result<bool> {
        let mut done = true;
        for (hash, path) in entries(old)? {
            if current.contains(&path.to_lowercase()) {
                continue;
            }
            // A locked file must not prevent cleanup of the remaining files.
            if let Err(error) = remove_if_unchanged(&ui, Path::new(path), None, hash) {
                if error.kind() != io::ErrorKind::NotFound {
                    done = false;
                }
            }
        }
        Ok(done)
    };
    for old in PRE_INVENTORY_UI {
        let _ = retire(old);
    }
    for item in fs::read_dir(&manifests)?.flatten() {
        let name = item.file_name();
        let Some(name) = name.to_str() else { continue };
        let Some(hash) = name.strip_suffix(".sha256") else {
            continue;
        };
        if name == current_name || hash.len() != 64 || !hash.bytes().all(|b| b.is_ascii_hexdigit())
        {
            continue;
        }
        let Ok(old) = read_inventory(&manifests, name) else {
            continue;
        };
        if matches!(retire(&old), Ok(true)) {
            // Retain the old inventory for another upgrade if any file was busy.
            let _ = remove_if_unchanged(&manifests, Path::new(name), Some(old.len() as u64), hash);
        }
    }
    Ok(())
}

// Deny rename/delete sharing on every ancestor until the child handle is closed.
// Open the link itself so neither directory junctions nor file links are followed.
fn pin_directory(path: &Path) -> io::Result<File> {
    let dir = OpenOptions::new()
        .read(true)
        .share_mode(FILE_SHARE_READ | FILE_SHARE_WRITE)
        .custom_flags(FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)
        .open(path)?;
    let meta = dir.metadata()?;
    if !meta.is_dir() || meta.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    Ok(dir)
}

fn remove_if_unchanged(
    root: &Path,
    relative: &Path,
    size: Option<u64>,
    hash: &str,
) -> io::Result<()> {
    let mut path = root.to_owned();
    let mut parents = Vec::new();
    let mut parts = relative.components().peekable();
    while let Some(part) = parts.next() {
        let Component::Normal(name) = part else {
            return Err(io::ErrorKind::InvalidInput.into());
        };
        path.push(name);
        if parts.peek().is_some() {
            parents.push(pin_directory(&path)?);
        }
    }
    let mut file = OpenOptions::new()
        .access_mode(FILE_GENERIC_READ | DELETE)
        .share_mode(FILE_SHARE_READ)
        .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT)
        .open(&path)?;
    let meta = file.metadata()?;
    if !meta.is_file()
        || meta.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0
        || size.is_some_and(|expected| meta.len() != expected)
    {
        return Ok(());
    }
    let mut digest = Sha256::new();
    let mut buf = [0u8; 65536];
    loop {
        let count = file.read(&mut buf)?;
        if count == 0 {
            break;
        }
        digest.update(&buf[..count]);
    }
    if hex::encode(digest.finalize()) != hash {
        return Ok(());
    }

    // Delete through the same handle we hashed, never by looking up the path again.
    let info = FILE_DISPOSITION_INFO { DeleteFile: true };
    let ok = unsafe {
        SetFileInformationByHandle(
            file.as_raw_handle(),
            FileDispositionInfo,
            std::ptr::from_ref(&info).cast(),
            std::mem::size_of_val(&info) as u32,
        )
    };
    if ok == 0 {
        return Err(io::Error::last_os_error());
    }
    drop(file);
    // Only attempt empty directories we just used, never the pinned root itself.
    while let Some(parent) = parents.pop() {
        drop(parent);
        path.pop();
        if fs::remove_dir(&path).is_err() {
            break;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn inventory(root: &Path, files: &[&str]) -> String {
        let hash = hex::encode(Sha256::digest(b"old"));
        let data: String = files
            .iter()
            .map(|path| format!("{hash}  {path}\n"))
            .collect();
        let name = format!("{}.sha256", hex::encode(Sha256::digest(data.as_bytes())));
        fs::write(root.join("ui-manifests").join(&name), data).unwrap();
        name
    }

    #[test]
    fn invalid_inventories_do_not_authorize_deletions() {
        let root = std::env::temp_dir().join(format!("panwatch-ui-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(root.join("ui-manifests")).unwrap();
        fs::create_dir(root.join("static")).unwrap();
        let asset = root.join("static/retired.js");
        fs::write(&asset, b"old").unwrap();
        let current = inventory(&root, &["index.html"]);
        let old = inventory(&root, &["index.html", "retired.js"]);
        fs::write(root.join("ui-manifests").join(&current), b"damaged").unwrap();
        assert!(prune_ui(&root, &current).is_err());
        assert!(asset.exists());
        inventory(&root, &["index.html"]);
        fs::write(root.join("ui-manifests").join(old), b"damaged").unwrap();
        for unsafe_path in [
            "../file", "/file", "a\\b", "x/../y", "x:stream", "x.", "x ", "A~1",
        ] {
            inventory(&root, &["index.html", "retired.js", unsafe_path]);
        }
        prune_ui(&root, &current).unwrap();
        assert!(asset.exists());
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn retries_locked_files_without_blocking_other_inventories() {
        let root = std::env::temp_dir().join(format!("panwatch-ui-{}", uuid::Uuid::new_v4()));
        let manifests = root.join("ui-manifests");
        let ui = root.join("static");
        fs::create_dir_all(&manifests).unwrap();
        fs::create_dir(&ui).unwrap();
        let current = inventory(&root, &["index.html", "Keep.js"]);
        let older = inventory(&root, &["index.html", "retired.js", "keep.js"]);
        let last = inventory(&root, &["index.html", "busy.js", "edited.js"]);
        for name in ["Keep.js", "retired.js", "busy.js", "other.js"] {
            fs::write(ui.join(name), b"old").unwrap();
        }
        fs::write(ui.join("edited.js"), b"new").unwrap();
        let busy = OpenOptions::new()
            .read(true)
            .share_mode(0)
            .open(ui.join("busy.js"))
            .unwrap();
        prune_ui(&root, &current).unwrap();
        assert!(!ui.join("retired.js").exists());
        assert!(!manifests.join(older).exists());
        assert!(manifests.join(&last).exists());
        drop(busy);
        assert!(ui.join("busy.js").exists());
        prune_ui(&root, &current).unwrap();
        prune_ui(&root, &current).unwrap();
        assert!(!ui.join("busy.js").exists());
        assert!(!manifests.join(last).exists());
        assert!(manifests.join(current).exists());
        assert_eq!(fs::read(ui.join("Keep.js")).unwrap(), b"old");
        assert_eq!(fs::read(ui.join("edited.js")).unwrap(), b"new");
        assert_eq!(fs::read(ui.join("other.js")).unwrap(), b"old");
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn only_deletes_the_verified_file_and_empty_parents() {
        let root = std::env::temp_dir().join(format!("panwatch-cleanup-{}", uuid::Uuid::new_v4()));
        let relative = Path::new("native/licenses/example");
        let file = root.join(relative);
        let other = root.join("native/other");
        fs::create_dir_all(file.parent().unwrap()).unwrap();
        fs::write(&other, b"keep").unwrap();
        let digest = hex::encode(Sha256::digest(b"old"));
        let prune = || remove_if_unchanged(&root, relative, Some(3), &digest);

        fs::write(&file, b"new").unwrap();
        prune().unwrap();
        assert_eq!(fs::read(&file).unwrap(), b"new");
        fs::write(&file, b"old").unwrap();
        let locked = OpenOptions::new()
            .read(true)
            .share_mode(0)
            .open(&file)
            .unwrap();
        assert!(prune().is_err());
        drop(locked);
        assert_eq!(fs::read(&file).unwrap(), b"old");
        prune().unwrap();
        assert!(!file.parent().unwrap().exists());
        assert_eq!(fs::read(&other).unwrap(), b"keep");
        fs::remove_file(other).unwrap();
        fs::remove_dir(root.join("native")).unwrap();
        fs::remove_dir(root).unwrap();
    }
}
