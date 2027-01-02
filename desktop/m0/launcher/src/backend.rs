use crate::{remote_gateway, workspace::Workspace};
use serde::Deserialize;
use std::fs::{self, File, OpenOptions};
use std::io::{self, BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    mpsc,
};
use std::thread;
use std::time::{Duration, Instant};
use uuid::Uuid;

const STARTUP_TIMEOUT: Duration = Duration::from_secs(120);

#[derive(Clone, Debug, serde::Serialize)]
pub struct Failure {
    pub code: &'static str,
    pub message: Option<String>,
}

impl Failure {
    pub fn new(code: &'static str) -> Self {
        Self {
            code,
            message: None,
        }
    }
}

pub(crate) enum Backend {
    Local(LocalBackend),
    Remote(remote_gateway::Gateway),
}

impl Backend {
    pub fn running(&mut self) -> bool {
        match self {
            Self::Local(backend) => backend.running(),
            Self::Remote(gateway) => gateway.running(),
        }
    }
}

pub(crate) struct LocalBackend {
    child: Child,
    #[cfg(target_os = "windows")]
    job: crate::windows::BackendJob,
}

pub struct Ready {
    pub backend: Backend,
    pub port: u16,
    pub session: Option<String>,
    pub service_version: String,
}

impl LocalBackend {
    fn running(&mut self) -> bool {
        matches!(self.child.try_wait(), Ok(None))
    }

    fn wait_for_exit(&mut self, delay: Duration) -> bool {
        let deadline = Instant::now() + delay;
        while self.running() {
            if Instant::now() >= deadline {
                return false;
            }
            thread::sleep(Duration::from_millis(80));
        }
        true
    }

    #[cfg(unix)]
    fn signal_group(&self, signal: libc::c_int) -> bool {
        // Each packaged backend is the leader of a new process group.
        unsafe { libc::kill(-(self.child.id() as libc::pid_t), signal) == 0 }
    }

    #[cfg(unix)]
    fn terminate_group(&mut self) {
        if !self.signal_group(libc::SIGTERM) {
            return;
        }
        let deadline = Instant::now() + Duration::from_secs(2);
        while self.signal_group(0) {
            let _ = self.child.try_wait();
            if Instant::now() >= deadline {
                self.signal_group(libc::SIGKILL);
                break;
            }
            thread::sleep(Duration::from_millis(80));
        }
    }

    fn stop(&mut self) {
        if let Some(mut pipe) = self.child.stdin.take() {
            let _ = pipe.write_all(b"stop\n");
        }
        self.wait_for_exit(Duration::from_secs(8));
        #[cfg(unix)]
        self.terminate_group();
        #[cfg(target_os = "windows")]
        self.job.terminate_remaining();
        if self.running() {
            let _ = self.child.kill();
            let _ = self.child.wait();
        }
    }
}

impl Drop for LocalBackend {
    fn drop(&mut self) {
        self.stop();
    }
}

pub(crate) fn packaged_command(resources: &Path) -> Command {
    let binary = resources
        .join("backend")
        .join(format!("panwatch-m0{}", std::env::consts::EXE_SUFFIX));
    let mut command = Command::new(binary);
    command
        .env("PYTHONUNBUFFERED", "1")
        .env_remove("PANWATCH_CHART_CACHE")
        .env_remove("PLAYWRIGHT_NODEJS_PATH")
        .env_remove("PYTHONHOME")
        .env_remove("PYTHONPATH");
    #[cfg(target_os = "macos")]
    {
        for (name, _) in std::env::vars_os() {
            if name.to_string_lossy().starts_with("DYLD_") {
                command.env_remove(name);
            }
        }
        command.env(
            "DYLD_FALLBACK_LIBRARY_PATH",
            resources.join("backend/_internal/native"),
        );
    }
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        use windows_sys::Win32::System::Threading::CREATE_NO_WINDOW;
        command.creation_flags(CREATE_NO_WINDOW);
    }
    command
}

pub(crate) fn local_data_dir(profile: &Path) -> PathBuf {
    profile.join("data")
}

fn open_log(profile: &Path, workspace: &Workspace) -> io::Result<File> {
    let folder = profile.join("logs");
    fs::create_dir_all(&folder)?;
    let log = folder.join(format!("{}.log", workspace.id));
    if log.is_file() {
        fs::rename(&log, log.with_extension("previous.log"))?;
    }
    OpenOptions::new().write(true).create_new(true).open(log)
}

fn launch_child(
    resources: &Path,
    shared_ui: Option<&Path>,
    profile: &Path,
    workspace: &Workspace,
    app_version: &str,
    session: Option<&str>,
) -> io::Result<Child> {
    let working_path = profile.join("workspaces").join(workspace.id.to_string());
    fs::create_dir_all(&working_path)?;
    let mut command = packaged_command(resources);
    command
        .current_dir(working_path)
        .arg("--data-dir")
        .arg(local_data_dir(profile))
        .arg("--port")
        .arg(workspace.port.to_string())
        .arg("--controlled-shutdown")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::from(open_log(profile, workspace)?));
    if let Some(shared_ui) = shared_ui {
        command.arg("--static-dir").arg(shared_ui);
    }
    if let Some(session) = session {
        command
            .env("PANWATCH_DESKTOP_RUNTIME", "1")
            .env("PANWATCH_DESKTOP_SESSION", session)
            .env("APP_VERSION", app_version);
    } else {
        command
            .env_remove("PANWATCH_DESKTOP_RUNTIME")
            .env_remove("PANWATCH_DESKTOP_SESSION");
    }
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        command.process_group(0);
    }
    command.spawn()
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct HealthBody {
    status: String,
    service_version: Option<String>,
    message: Option<String>,
}

fn request_http(
    port: u16,
    session: Option<&str>,
    method: &str,
    path: &str,
    body: Option<&[u8]>,
    timeout: Duration,
    quitting: &AtomicBool,
) -> io::Result<(u16, Vec<u8>)> {
    let mut stream =
        TcpStream::connect_timeout(&([127, 0, 0, 1], port).into(), Duration::from_millis(250))?;
    stream.set_read_timeout(Some(Duration::from_millis(250)))?;
    stream.set_write_timeout(Some(Duration::from_millis(250)))?;
    write!(
        stream,
        "{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n"
    )?;
    if let Some(session) = session {
        write!(stream, "X-PanWatch-Desktop-Session: {session}\r\n")?;
    }
    if let Some(body) = body {
        write!(
            stream,
            "Content-Type: application/json\r\nContent-Length: {}\r\n",
            body.len()
        )?;
    }
    stream.write_all(b"\r\n")?;
    if let Some(body) = body {
        stream.write_all(body)?;
    }

    let mut bytes = Vec::new();
    let mut chunk = [0; 2048];
    let deadline = Instant::now() + timeout;
    while Instant::now() < deadline && !quitting.load(Ordering::Acquire) {
        match stream.read(&mut chunk) {
            Ok(0) => break,
            Ok(size) => bytes.extend_from_slice(&chunk[..size]),
            Err(error)
                if matches!(
                    error.kind(),
                    io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut
                ) =>
            {
                continue
            }
            Err(error) => return Err(error),
        }
        if bytes.len() > 65_536 {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "desktop response too large",
            ));
        }
    }
    let response = std::str::from_utf8(&bytes)
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "invalid desktop response"))?;
    let (headers, body) = response
        .split_once("\r\n\r\n")
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "incomplete desktop response"))?;
    let status = headers
        .lines()
        .next()
        .and_then(|line| line.split_whitespace().nth(1))
        .and_then(|code| code.parse().ok())
        .unwrap_or(0);
    Ok((status, body.as_bytes().to_vec()))
}

pub(crate) fn request_json(
    port: u16,
    session: &str,
    method: &str,
    path: &str,
    body: Option<&[u8]>,
    timeout: Duration,
    quitting: &AtomicBool,
) -> io::Result<(u16, serde_json::Value)> {
    let (status, bytes) = request_http(port, Some(session), method, path, body, timeout, quitting)?;
    let json = if bytes.is_empty() {
        serde_json::Value::Null
    } else {
        serde_json::from_slice(&bytes)?
    };
    Ok((status, json))
}

fn health_response(
    port: u16,
    session: Option<&str>,
    quitting: &AtomicBool,
) -> io::Result<(u16, Option<HealthBody>)> {
    let path = if session.is_some() {
        "/_desktop/health"
    } else {
        "/api/health"
    };
    let (status, response) = request_http(
        port,
        session,
        "GET",
        path,
        None,
        Duration::from_secs(18),
        quitting,
    )?;
    Ok((status, serde_json::from_slice(&response).ok()))
}

pub fn start(
    resources: &Path,
    profile: &Path,
    workspace: &Workspace,
    app_version: &str,
    server_compatibility_version: &str,
    smoke: bool,
    quitting: &AtomicBool,
) -> Result<Ready, Failure> {
    let shared_ui = option_env!("PANWATCH_DESKTOP_EDITION").map(|_| resources.join("static"));
    if shared_ui
        .as_ref()
        .is_some_and(|directory| !directory.join("index.html").is_file())
    {
        return Err(Failure::new("launch_failed"));
    }
    if let Some(origin) = workspace.selection.remote() {
        let static_dir = shared_ui.unwrap_or_else(|| resources.join("backend/_internal/static"));
        let session = Uuid::new_v4().simple().to_string();
        let gateway = remote_gateway::start(
            &static_dir,
            workspace.port,
            origin,
            &session,
            app_version,
            server_compatibility_version,
        )
        .map_err(|error| {
            if error.kind() == io::ErrorKind::AddrInUse {
                Failure::new("port_busy")
            } else {
                Failure::new("launch_failed")
            }
        })?;
        return wait_until_ready(
            Backend::Remote(gateway),
            Some(session),
            None,
            workspace.port,
            quitting,
        );
    }
    if workspace.port != 0 {
        // A saved port determines the WebView origin and MCP address. Never
        // silently choose a new one if it is unavailable.
        let address = std::net::SocketAddr::from(([127, 0, 0, 1], workspace.port));
        let check = TcpListener::bind(address);
        if check.is_err() {
            return Err(Failure::new("port_busy"));
        }
    }
    let session = (!smoke).then(|| Uuid::new_v4().simple().to_string());
    #[cfg(target_os = "windows")]
    let job = crate::windows::BackendJob::new().map_err(|_| Failure::new("launch_failed"))?;
    let mut child = launch_child(
        resources,
        shared_ui.as_deref(),
        profile,
        workspace,
        app_version,
        session.as_deref(),
    )
    .map_err(|_| Failure::new("launch_failed"))?;
    #[cfg(target_os = "windows")]
    if job.assign(&child).is_err() {
        drop(child.stdin.take());
        let _ = child.kill();
        let _ = child.wait();
        return Err(Failure::new("launch_failed"));
    }
    let stdout = child.stdout.take().expect("backend stdout is piped");
    let backend = Backend::Local(LocalBackend {
        child,
        #[cfg(target_os = "windows")]
        job,
    });

    let (port_sender, port_receiver) = mpsc::sync_channel(1);
    thread::spawn(move || {
        let mut sender = Some(port_sender);
        for line in BufReader::new(stdout).split(b'\n').map_while(Result::ok) {
            if sender.is_none() {
                continue;
            }
            let port = std::str::from_utf8(&line)
                .ok()
                .map(str::trim)
                .and_then(|line| line.strip_prefix("M0_LISTENER="))
                .and_then(|port| port.parse::<u16>().ok())
                .filter(|port| *port != 0);
            if let Some(port) = port {
                if let Some(sender) = sender.take() {
                    let _ = sender.send(port);
                }
            }
        }
    });

    wait_until_ready(
        backend,
        session,
        Some(port_receiver),
        workspace.port,
        quitting,
    )
}

fn wait_until_ready(
    mut backend: Backend,
    session: Option<String>,
    port_receiver: Option<mpsc::Receiver<u16>>,
    saved_port: u16,
    quitting: &AtomicBool,
) -> Result<Ready, Failure> {
    let deadline = Instant::now() + STARTUP_TIMEOUT;
    let mut port = match &backend {
        Backend::Local(_) => None,
        Backend::Remote(gateway) => Some(gateway.port()),
    };
    while Instant::now() < deadline && !quitting.load(Ordering::Acquire) {
        if !backend.running() {
            return Err(Failure::new("backend_stopped"));
        }
        if let (None, Some(receiver)) = (port, port_receiver.as_ref()) {
            // Wake as soon as the child binds. Bound the wait so Quit still works.
            match receiver.recv_timeout(Duration::from_millis(100)) {
                Ok(announced) if saved_port != 0 && announced != saved_port => {
                    return Err(Failure::new("wrong_port"));
                }
                Ok(announced) => port = Some(announced),
                Err(mpsc::RecvTimeoutError::Timeout) => continue,
                Err(mpsc::RecvTimeoutError::Disconnected) => {
                    return Err(Failure::new("backend_stopped"));
                }
            }
        }
        if let Some(port) = port {
            if let Ok((status, body)) = health_response(port, session.as_deref(), quitting) {
                let service_version = body
                    .as_ref()
                    .filter(|body| body.status == "ok")
                    .and_then(|body| body.service_version.clone());
                if status == 200 && (session.is_none() || service_version.is_some()) {
                    return Ok(Ready {
                        backend,
                        port,
                        session,
                        service_version: service_version.unwrap_or_default(),
                    });
                }
                if status == 502 {
                    return Err(Failure {
                        code: "remote_unavailable",
                        message: body.and_then(|body| body.message),
                    });
                }
                if status == 403 {
                    return Err(Failure::new("invalid_session"));
                }
            }
        }
        thread::sleep(Duration::from_millis(100));
    }
    Err(Failure::new("start_timeout"))
}
