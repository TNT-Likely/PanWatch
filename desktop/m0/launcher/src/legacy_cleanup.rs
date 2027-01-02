//! Best-effort Full installer maintenance. Never accept a caller-supplied path.
use crate::{Edition, Identity};
use sha2::{Digest, Sha256};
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

pub fn prune() -> io::Result<()> {
    let executable = std::env::current_exe()?;
    let Some(root) = executable.parent() else {
        return Ok(());
    };
    if Identity::load(root, env!("CARGO_PKG_VERSION"))?.edition != Edition::Full {
        return Ok(());
    }

    let _install = pin_directory(root)?;
    let _backend = pin_directory(&root.join("backend"))?;
    let internal = root.join("backend/_internal");
    let _internal = pin_directory(&internal)?;
    for line in RETIRED.lines() {
        let mut fields = line.splitn(3, ' ');
        if let (Some(hash), Some(Ok(size)), Some(name)) =
            (fields.next(), fields.next().map(str::parse), fields.next())
        {
            // Missing, modified and in-use files are normal. Retry on the next install.
            let _ = remove_if_unchanged(&internal, Path::new(name), size, hash);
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

fn remove_if_unchanged(root: &Path, relative: &Path, size: u64, hash: &str) -> io::Result<()> {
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
        || meta.len() != size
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
    // Only attempt empty directories we just used, never backend/_internal itself.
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

    #[test]
    fn only_deletes_the_verified_file_and_empty_parents() {
        let root = std::env::temp_dir().join(format!("panwatch-cleanup-{}", uuid::Uuid::new_v4()));
        let relative = Path::new("native/licenses/example");
        let file = root.join(relative);
        let other = root.join("native/other");
        fs::create_dir_all(file.parent().unwrap()).unwrap();
        fs::write(&other, b"keep").unwrap();
        let digest = hex::encode(Sha256::digest(b"old"));
        let prune = || remove_if_unchanged(&root, relative, 3, &digest);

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
