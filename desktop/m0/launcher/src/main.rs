#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::io::{BufRead, BufReader, Write};
use std::net::TcpStream;
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::sync::{mpsc, Mutex};
use std::time::Duration;
use tauri::{Manager, WebviewUrl, WebviewWindowBuilder};

struct Backend(Mutex<Option<Child>>);

fn backend_is_ready(port: u16, health_path: &str) -> std::io::Result<bool> {
    let timeout = Duration::from_millis(250);
    let mut stream = TcpStream::connect_timeout(&([127, 0, 0, 1], port).into(), timeout)?;
    stream.set_read_timeout(Some(timeout))?;
    stream.set_write_timeout(Some(timeout))?;
    write!(
        stream,
        "GET {health_path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"
    )?;
    let mut status = String::new();
    BufReader::new(stream).read_line(&mut status)?;
    Ok(status.starts_with("HTTP/1.1 200 "))
}

fn start_backend(
    resources: &Path,
    profile: &Path,
    remote_origin: Option<&str>,
) -> std::io::Result<Child> {
    let executable = resources
        .join("backend")
        .join(format!("panwatch-m0{}", std::env::consts::EXE_SUFFIX));
    std::fs::create_dir_all(profile)?;
    let log = std::fs::File::create(profile.join("backend.log"))?;
    let mut command = Command::new(executable);
    command
        .current_dir(profile)
        .arg("--data-dir")
        .arg(profile.join("data"))
        .arg("--port")
        .arg("0")
        .env("PYTHONUNBUFFERED", "1")
        .stdout(Stdio::piped())
        .stderr(Stdio::from(log));
    if let Some(origin) = remote_origin {
        command.arg("--remote-origin").arg(origin);
    }
    #[cfg(target_os = "macos")]
    command.env(
        "DYLD_FALLBACK_LIBRARY_PATH",
        resources.join("backend/_internal/native"),
    );
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000); // CREATE_NO_WINDOW
    }
    command.spawn()
}

fn main() {
    tauri::Builder::default()
        .manage(Backend(Mutex::new(None)))
        .setup(|app| {
            let trusted_port = std::sync::Arc::new(std::sync::OnceLock::<u16>::new());
            let navigation_port = trusted_port.clone();
            let window = WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .title("PanWatch M0")
                .inner_size(1180.0, 800.0)
                .on_navigation(move |url| {
                    match navigation_port.get() {
                        Some(port) => url.scheme() == "http"
                            && url.host_str() == Some("127.0.0.1")
                            && url.port() == Some(*port),
                        None => matches!(
                            (url.scheme(), url.host_str()),
                            ("tauri", Some("localhost")) | ("http", Some("tauri.localhost"))
                        ),
                    }
                })
                .build()?;
            let remote = std::env::var("PANWATCH_M0_REMOTE_ORIGIN").ok();
            let mut profile = app.path().app_local_data_dir()?;
            let health_path = if remote.is_some() {
                profile = profile.join("remote-qa");
                "/_desktop/health"
            } else {
                "/api/health"
            };
            let mut child = start_backend(&app.path().resource_dir()?, &profile, remote.as_deref())?;
            let stdout = child.stdout.take().expect("backend stdout is piped");
            *app.state::<Backend>().0.lock().expect("backend state") = Some(child);

            let (sender, receiver) = mpsc::sync_channel(1);
            std::thread::spawn(move || {
                let mut announced = false;
                for line in BufReader::new(stdout).lines().map_while(Result::ok) {
                    if !announced {
                        if let Some(port) = line
                            .strip_prefix("M0_LISTENER=")
                            .and_then(|value| value.parse::<u16>().ok())
                            .filter(|port| *port != 0)
                        {
                            let _ = sender.send(port);
                            announced = true;
                        }
                    }
                }
            });
            std::thread::spawn(move || {
                if let Ok(port) = receiver.recv_timeout(Duration::from_secs(90)) {
                    let address = format!("http://127.0.0.1:{port}");
                    for _ in 0..180 {
                        if backend_is_ready(port, health_path).unwrap_or(false) {
                            let _ = trusted_port.set(port);
                            let _ = window.navigate(address.parse().expect("loopback URL"));
                            return;
                        }
                        std::thread::sleep(Duration::from_millis(500));
                    }
                }
                let _ = window.eval("document.querySelector('p').textContent = 'PanWatch 启动失败，请查看 backend.log。'");
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("build PanWatch M0 launcher")
        .run(|app, event| {
            if matches!(event, tauri::RunEvent::Exit) {
                if let Some(mut child) = app.state::<Backend>().0.lock().expect("backend state").take() {
                    let _ = child.kill();
                    let _ = child.wait();
                }
            }
        });
}
