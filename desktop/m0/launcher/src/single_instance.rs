use std::ffi::OsString;
use std::fs::{self, DirBuilder, File, OpenOptions};
use std::io::{self, Read, Write};
use std::os::fd::AsRawFd;
use std::os::unix::ffi::{OsStrExt, OsStringExt};
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::{Path, PathBuf};
use std::thread;
use std::time::{Duration, Instant};

const SHOW: &[u8; 5] = b"show\n";

pub(crate) struct Instance {
    socket: PathBuf,
    _lock: File,
}

impl Drop for Instance {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.socket);
    }
}

fn private_directory() -> io::Result<PathBuf> {
    let setting = libc::_CS_DARWIN_USER_TEMP_DIR;
    let length = unsafe { libc::confstr(setting, std::ptr::null_mut(), 0) };
    if length == 0 {
        return Err(io::Error::last_os_error());
    }
    let mut bytes = vec![0; length];
    let actual = unsafe { libc::confstr(setting, bytes.as_mut_ptr().cast(), length) };
    if actual == 0 || actual > length {
        return Err(io::Error::other(
            "could not resolve the private per-user temporary folder",
        ));
    }
    bytes.truncate(actual - 1);
    let directory = PathBuf::from(OsString::from_vec(bytes)).join("panwatch");
    match DirBuilder::new().mode(0o700).create(&directory) {
        Ok(()) => {}
        Err(error) if error.kind() == io::ErrorKind::AlreadyExists => {}
        Err(error) => return Err(error),
    }
    let meta = fs::symlink_metadata(&directory)?;
    let uid = unsafe { libc::geteuid() };
    if !meta.is_dir() || meta.uid() != uid || meta.mode() & 0o077 != 0 {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "instance folder is not private",
        ));
    }
    Ok(directory)
}

fn paths(profile: &Path) -> io::Result<(PathBuf, PathBuf)> {
    fs::create_dir_all(profile)?;
    let profile = profile.canonicalize()?;
    // Stable FNV-1a digest keeps the socket name inside sockaddr_un's limit.
    let identity = profile
        .as_os_str()
        .as_bytes()
        .iter()
        .fold(0xcbf29ce484222325u64, |hash, byte| {
            (hash ^ u64::from(*byte)).wrapping_mul(0x100000001b3)
        });
    let directory = private_directory()?;
    Ok((
        directory.join(format!("{identity:016x}.lock")),
        directory.join(format!("{identity:016x}.sock")),
    ))
}

pub(crate) fn claim(
    profile: &Path,
    on_show: impl Fn() + Send + 'static,
) -> io::Result<Option<Instance>> {
    let (lock_path, socket) = paths(profile)?;
    let lock = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW)
        .open(lock_path)?;
    let deadline = Instant::now() + Duration::from_secs(3);
    loop {
        let acquired = unsafe { libc::flock(lock.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) };
        if acquired == 0 {
            break;
        }
        let error = io::Error::last_os_error();
        if error.kind() != io::ErrorKind::WouldBlock {
            return Err(error);
        }
        if let Ok(mut existing) = UnixStream::connect(&socket) {
            existing.set_write_timeout(Some(Duration::from_millis(250)))?;
            existing.write_all(SHOW)?;
            return Ok(None);
        }
        if Instant::now() >= deadline {
            return Err(error);
        }
        thread::sleep(Duration::from_millis(40));
    }

    match fs::remove_file(&socket) {
        Ok(()) => {}
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(error) => return Err(error),
    }
    let listener = UnixListener::bind(&socket)?;
    thread::spawn(move || {
        for mut client in listener.incoming().map_while(Result::ok) {
            let _ = client.set_read_timeout(Some(Duration::from_millis(250)));
            let mut operation = [0; SHOW.len()];
            if client.read_exact(&mut operation).is_ok() && &operation == SHOW {
                on_show();
            }
        }
    });
    Ok(Some(Instance {
        socket,
        _lock: lock,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::mpsc;
    use uuid::Uuid;

    #[test]
    fn duplicate_focuses_existing_workspace_and_other_profiles_can_run() {
        let folder =
            std::env::temp_dir().join(format!("panwatch-instance-test-{}", Uuid::new_v4()));
        let (tx, rx) = mpsc::channel();
        let first = claim(&folder.join("main"), move || {
            let _ = tx.send(());
        })
        .unwrap()
        .unwrap();
        let other = claim(&folder.join("qa"), || {}).unwrap().unwrap();
        assert!(claim(&folder.join("main"), || {}).unwrap().is_none());
        rx.recv_timeout(Duration::from_secs(1)).unwrap();
        drop((other, first));
        fs::remove_dir_all(folder).unwrap();
    }
}
