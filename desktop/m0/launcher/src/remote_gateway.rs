//! Serve the installed UI and forward its API requests to a fixed HTTPS origin.
use futures_util::TryStreamExt;
use http_body_util::{combinators::UnsyncBoxBody, BodyExt, Full, StreamBody};
use hyper::{
    body::{Bytes, Frame, Incoming},
    header::{self, HeaderMap, HeaderName, HeaderValue},
    server::conn::http1,
    service::service_fn,
    Method, Request, Response, StatusCode, Uri,
};
use hyper_util::rt::{TokioIo, TokioTimer};
use percent_encoding::percent_decode_str;
use reqwest::{Client, ClientBuilder, Url};
use serde::{de::DeserializeOwned, Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    collections::HashSet,
    convert::Infallible,
    error::Error,
    io,
    net::{Ipv4Addr, TcpListener},
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
    thread::{self, JoinHandle},
    time::Duration,
};
use subtle::ConstantTimeEq;
use tokio::{
    io::AsyncReadExt,
    sync::oneshot,
    task::JoinSet,
    time::{sleep, timeout},
};
use tokio_util::io::ReaderStream;

const HEALTH: &str = "/_desktop/health";
const INBOX: &str = "/_desktop/notifications";
const INBOX_SESSION: &str = "/_desktop/notifications/session";
const SESSION_HEADER: &str = "x-panwatch-desktop-session";
const VERSION_LIMIT: usize = 16 * 1024;
// Two attempts must fit within the launcher's 18-second loopback health request.
const VERSION_PROBE_TIMEOUT: Duration = Duration::from_secs(8);
const INBOX_LIMIT: usize = 2 * 1024 * 1024;
const MAX_CONNECTIONS: usize = 128;

const UI_POLICY: &str = concat!(
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; ",
    "img-src 'self' data: blob: https:; connect-src 'self'; worker-src 'none'; ",
    "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
);
const REQUEST_HEADERS: &[&str] = &[
    "accept",
    "accept-language",
    "authorization",
    "content-type",
    "last-event-id",
    "range",
];
const RESPONSE_HEADERS: &[&str] = &[
    "accept-ranges",
    "content-disposition",
    "content-encoding",
    "content-length",
    "content-range",
    "content-type",
    "retry-after",
    "www-authenticate",
    "x-accel-buffering",
];

type BoxError = Box<dyn Error + Send + Sync>;
type Body = UnsyncBoxBody<Bytes, BoxError>;

struct State {
    origin: Url,
    client: Client,
    events_client: Client,
    static_dir: PathBuf,
    index: PathBuf,
    host: String,
    local_origin: String,
    session: String,
    compatibility: (u64, u64),
    inbox_authorization: Mutex<Option<HeaderValue>>,
}

pub struct Gateway {
    port: u16,
    stop: Option<oneshot::Sender<()>>,
    worker: Option<JoinHandle<()>>,
}

impl Gateway {
    pub fn port(&self) -> u16 {
        self.port
    }

    pub fn running(&self) -> bool {
        self.worker
            .as_ref()
            .is_some_and(|worker| !worker.is_finished())
    }
}

impl Drop for Gateway {
    fn drop(&mut self) {
        if let Some(stop) = self.stop.take() {
            let _ = stop.send(());
        }
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
    }
}

pub fn start(
    static_dir: &Path,
    port: u16,
    origin: &str,
    session: &str,
    app_version: &str,
    server_compatibility_version: &str,
) -> io::Result<Gateway> {
    // Use the same provider as the Tauri updater and platform trust in reqwest.
    // The updater may have installed it before a workspace was selected.
    #[allow(deprecated)]
    let _ = rustls::crypto::ring::default_provider().install_default();
    let builder = || {
        Client::builder()
            .tls_backend_rustls()
            .https_only(true)
            .no_proxy()
            .referer(false)
            .redirect(reqwest::redirect::Policy::none())
            .retry(reqwest::retry::never())
            .no_gzip()
            .no_brotli()
            .no_deflate()
            .no_zstd()
            .connect_timeout(Duration::from_secs(10))
    };
    start_with_clients(
        static_dir,
        port,
        origin,
        session,
        if server_compatibility_version.is_empty() {
            app_version
        } else {
            server_compatibility_version
        },
        builder,
    )
}

fn start_with_clients(
    static_dir: &Path,
    port: u16,
    origin: &str,
    session: &str,
    expected: &str,
    builder: impl Fn() -> ClientBuilder,
) -> io::Result<Gateway> {
    let origin = https_origin(origin).ok_or_else(|| {
        io::Error::new(
            io::ErrorKind::InvalidInput,
            "Remote PanWatch must be an HTTPS origin without a path or credentials.",
        )
    })?;
    let compatibility = compatibility(expected).ok_or_else(|| {
        io::Error::new(
            io::ErrorKind::InvalidInput,
            "Desktop server compatibility version is invalid.",
        )
    })?;
    if !(32..=128).contains(&session.len())
        || !session
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'-'))
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "Desktop gateway requires a valid launch session.",
        ));
    }

    let static_dir = static_dir.canonicalize()?;
    let index = static_dir.join("index.html").canonicalize()?;
    if !index.is_file() || !index.starts_with(&static_dir) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "Installed PanWatch UI is missing index.html.",
        ));
    }

    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, port))?;
    let port = listener.local_addr()?.port();
    listener.set_nonblocking(true)?;
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()?;
    let listener = {
        let _entered = runtime.enter();
        tokio::net::TcpListener::from_std(listener)?
    };
    // Default request timeouts should not interrupt an idle SSE connection.
    let events_client = builder().build().map_err(io::Error::other)?;
    let client = builder()
        .read_timeout(Duration::from_secs(60))
        .build()
        .map_err(io::Error::other)?;
    let state = Arc::new(State {
        origin,
        client,
        events_client,
        static_dir,
        index,
        host: format!("127.0.0.1:{port}"),
        local_origin: format!("http://127.0.0.1:{port}"),
        session: session.to_owned(),
        compatibility,
        inbox_authorization: Mutex::new(None),
    });
    let (stop, stopped) = oneshot::channel();
    let worker = thread::Builder::new()
        .name("panwatch-remote-gateway".into())
        .spawn(move || runtime.block_on(serve(listener, state, stopped)))?;
    Ok(Gateway {
        port,
        stop: Some(stop),
        worker: Some(worker),
    })
}

async fn serve(
    listener: tokio::net::TcpListener,
    state: Arc<State>,
    mut stopped: oneshot::Receiver<()>,
) {
    let mut connections = JoinSet::new();
    loop {
        tokio::select! {
            _ = &mut stopped => break,
            _ = connections.join_next(), if !connections.is_empty() => {}
            result = listener.accept() => {
                let stream = match result {
                    Ok((stream, _)) => stream,
                    Err(_) => {
                        sleep(Duration::from_millis(100)).await;
                        continue;
                    }
                };
                if connections.len() == MAX_CONNECTIONS {
                    continue;
                }
                let state = Arc::clone(&state);
                connections.spawn(async move {
                    let service = service_fn(move |request| {
                        let state = Arc::clone(&state);
                        async move { Ok::<_, Infallible>(handle(state, request).await) }
                    });
                    let _ = http1::Builder::new()
                        .timer(TokioTimer::new())
                        .header_read_timeout(Duration::from_secs(10))
                        .max_buf_size(64 * 1024)
                        .serve_connection(TokioIo::new(stream), service)
                        .await;
                });
            }
        }
    }
    connections.shutdown().await;
}

fn https_origin(value: &str) -> Option<Url> {
    if value
        .chars()
        .any(|ch| ch.is_whitespace() || ch.is_control() || "\\?#".contains(ch))
    {
        return None;
    }
    let remainder = value.split_once("://")?.1;
    let (authority, path) = remainder.split_once('/').unwrap_or((remainder, ""));
    let origin = Url::parse(value).ok()?;
    if origin.scheme() != "https"
        || authority.is_empty()
        || !path.is_empty()
        || authority.contains('@')
        || authority.ends_with(':')
        || !origin.has_host()
        || origin.host_str()?.contains('%')
        || origin.port() == Some(0)
        || origin.path() != "/"
    {
        return None;
    }
    Some(origin)
}

fn compatibility(version: &str) -> Option<(u64, u64)> {
    let version = semver::Version::parse(version).ok()?;
    version
        .build
        .is_empty()
        .then_some((version.major, version.minor))
}

fn within_prefix(path: &str, prefix: &str) -> bool {
    path == prefix
        || path
            .strip_prefix(prefix)
            .is_some_and(|suffix| suffix.starts_with('/'))
}

fn one_header<'a>(headers: &'a HeaderMap, name: &str) -> Option<&'a HeaderValue> {
    let all = headers.get_all(name);
    let mut values = all.iter();
    let value = values.next()?;
    values.next().is_none().then_some(value)
}

async fn handle(state: Arc<State>, request: Request<Incoming>) -> Response<Body> {
    let headers = request.headers();
    if request.uri().scheme().is_some()
        || request.uri().authority().is_some()
        || !one_header(headers, "host")
            .is_some_and(|header| header.as_bytes() == state.host.as_bytes())
    {
        return error(
            StatusCode::BAD_REQUEST,
            "Unexpected desktop workspace host.",
        );
    }
    if (headers.contains_key(header::ORIGIN)
        && !one_header(headers, "origin")
            .is_some_and(|header| header.as_bytes() == state.local_origin.as_bytes()))
        || (headers.contains_key("sec-fetch-site")
            && !one_header(headers, "sec-fetch-site")
                .is_some_and(|header| matches!(header.as_bytes(), b"none" | b"same-origin")))
    {
        return error(
            StatusCode::FORBIDDEN,
            "Unexpected desktop workspace origin.",
        );
    }
    let Ok(path) = percent_decode_str(request.uri().path()).decode_utf8() else {
        return error(
            StatusCode::BAD_REQUEST,
            "Unexpected desktop workspace path.",
        );
    };
    if ["/api", "/_desktop", "/docs", "/redoc", "/openapi.json"]
        .iter()
        .any(|prefix| within_prefix(&path, prefix))
        && !one_header(headers, SESSION_HEADER)
            .is_some_and(|header| bool::from(header.as_bytes().ct_eq(state.session.as_bytes())))
    {
        return error(
            StatusCode::FORBIDDEN,
            "Open PanWatch in its desktop window to use this workspace.",
        );
    }

    match path.as_ref() {
        HEALTH if matches!(*request.method(), Method::GET | Method::HEAD) => health(&state).await,
        INBOX_SESSION => inbox_session(&state, &request),
        INBOX => inbox(&state, &request).await,
        _ if within_prefix(&path, "/api") => {
            // The path above borrows the request URI. The proxy validates it
            // again on its own parts when moving the streaming request body.
            proxy(&state, request).await
        }
        _ if matches!(*request.method(), Method::GET | Method::HEAD) => {
            static_asset(&state, &path).await
        }
        _ => empty(StatusCode::METHOD_NOT_ALLOWED),
    }
}

#[derive(Debug)]
enum VersionProbeError {
    Timeout,
    Rejected(String),
}

async fn health(state: &State) -> Response<Body> {
    match checked_version(state, VERSION_PROBE_TIMEOUT).await {
        Ok(version) => json_reply(
            StatusCode::OK,
            &json!({"status":"ok", "serviceVersion":version}),
        ),
        Err(error) => {
            let message = match error {
                VersionProbeError::Timeout => {
                    "The remote PanWatch service did not respond in time.".to_owned()
                }
                VersionProbeError::Rejected(message) => message,
            };
            json_reply(
                StatusCode::BAD_GATEWAY,
                &json!({"status":"error", "message":message}),
            )
        }
    }
}

async fn checked_version(
    state: &State,
    attempt_timeout: Duration,
) -> Result<String, VersionProbeError> {
    let attempt = || async {
        timeout(attempt_timeout, probe_version(state))
            .await
            .unwrap_or(Err(VersionProbeError::Timeout))
    };
    match attempt().await {
        Err(VersionProbeError::Timeout) => attempt().await,
        result => result,
    }
}

async fn probe_version(state: &State) -> Result<String, VersionProbeError> {
    let invalid = || {
        VersionProbeError::Rejected(
            "The address did not return a PanWatch version. Check the service address.".to_owned(),
        )
    };
    let url = state
        .origin
        .join("/api/version")
        .expect("fixed version path");
    let response = state
        .client
        .get(url)
        .header(header::ACCEPT, "application/json")
        .header(header::ACCEPT_ENCODING, "identity")
        .send()
        .await
        .map_err(|error| {
            if error.is_timeout() {
                VersionProbeError::Timeout
            } else {
                VersionProbeError::Rejected(remote_connection_text(error))
            }
        })?;
    if response.status() != StatusCode::OK
        || (response.headers().contains_key(header::CONTENT_ENCODING)
            && !one_header(response.headers(), "content-encoding")
                .is_some_and(|value| value == "identity"))
    {
        return Err(invalid());
    }

    let contents =
        read_json::<Value>(response, VERSION_LIMIT)
            .await
            .map_err(|error| match error {
                ReadJsonError::Transport(error) if error.is_timeout() => VersionProbeError::Timeout,
                _ => invalid(),
            })?;
    let version = contents
        .get("data")
        .unwrap_or(&contents)
        .get("version")
        .and_then(Value::as_str)
        .ok_or_else(invalid)?;
    let reported = compatibility(version).ok_or_else(invalid)?;
    if reported != state.compatibility {
        return Err(VersionProbeError::Rejected(format!(
            "This desktop version requires PanWatch {}.{}.x on the server.",
            state.compatibility.0, state.compatibility.1
        )));
    }
    Ok(version.to_owned())
}

fn remote_connection_text(error: reqwest::Error) -> String {
    let mut source = error.source();
    while let Some(cause) = source {
        if cause
            .to_string()
            .to_ascii_lowercase()
            .contains("certificate")
        {
            return "The remote PanWatch certificate could not be verified.".to_owned();
        }
        source = cause.source();
    }
    "Could not reach the remote PanWatch service. Check the address and connection.".to_owned()
}

enum ReadJsonError {
    Invalid,
    Transport(reqwest::Error),
}

async fn read_json<T: DeserializeOwned>(
    mut response: reqwest::Response,
    limit: usize,
) -> Result<T, ReadJsonError> {
    if response
        .content_length()
        .is_some_and(|length| length > limit as u64)
    {
        return Err(ReadJsonError::Invalid);
    }
    let mut data = Vec::new();
    while let Some(chunk) = response.chunk().await.map_err(ReadJsonError::Transport)? {
        if chunk.len() > limit - data.len() {
            return Err(ReadJsonError::Invalid);
        }
        data.extend_from_slice(&chunk);
    }
    serde_json::from_slice(&data).map_err(|_| ReadJsonError::Invalid)
}

fn api_target(origin: &Url, uri: &Uri) -> Option<Url> {
    let raw = uri.path();
    let lower = raw.to_ascii_lowercase();
    let path = percent_decode_str(raw).decode_utf8().ok()?;
    if !within_prefix(raw, "/api")
        || ["%2f", "%5c", "%25"]
            .iter()
            .any(|encoding| lower.contains(encoding))
        || path.contains(['\\', '\0'])
        || path.split('/').any(|part| matches!(part, "." | ".."))
    {
        return None;
    }
    let mut target = origin.clone();
    target.set_path(raw);
    target.set_query(uri.query());
    (target.path() == raw).then_some(target)
}

fn connection_fields(headers: &HeaderMap) -> HashSet<HeaderName> {
    headers
        .get_all(header::CONNECTION)
        .iter()
        .filter_map(|value| value.to_str().ok())
        .flat_map(|value| value.split(','))
        .filter_map(|name| HeaderName::from_bytes(name.trim().as_bytes()).ok())
        .collect()
}

fn allowed_headers(
    headers: &HeaderMap,
    allowlist: &[&str],
    excluded: &HashSet<HeaderName>,
) -> HeaderMap {
    headers
        .iter()
        .filter(|(name, _)| allowlist.contains(&name.as_str()) && !excluded.contains(*name))
        .map(|(name, value)| (name.clone(), value.clone()))
        .collect()
}

async fn proxy(state: &State, request: Request<Incoming>) -> Response<Body> {
    let (parts, body) = request.into_parts();
    if !matches!(
        parts.method,
        Method::GET | Method::HEAD | Method::POST | Method::PUT | Method::PATCH | Method::DELETE
    ) {
        return empty(StatusCode::METHOD_NOT_ALLOWED);
    }
    if parts
        .headers
        .get("sec-fetch-mode")
        .is_some_and(|mode| mode == "navigate")
    {
        return error(
            StatusCode::FORBIDDEN,
            "Open the installed PanWatch UI to use the desktop gateway.",
        );
    }
    let Some(target) = api_target(&state.origin, &parts.uri) else {
        return error(StatusCode::BAD_REQUEST, "Unexpected desktop API path.");
    };

    let mut headers = allowed_headers(
        &parts.headers,
        REQUEST_HEADERS,
        &connection_fields(&parts.headers),
    );
    headers.insert(
        header::ACCEPT_ENCODING,
        HeaderValue::from_static("identity"),
    );
    let events = headers
        .get(header::ACCEPT)
        .and_then(|value| value.to_str().ok())
        .is_some_and(|accept| accept.contains("text/event-stream"));
    let client = if events {
        &state.events_client
    } else {
        &state.client
    };
    let mut outbound = client
        .request(parts.method.clone(), target)
        .headers(headers);
    if !matches!(parts.method, Method::GET | Method::HEAD) {
        outbound = outbound.body(reqwest::Body::wrap_stream(body.into_data_stream()));
    }
    let upstream = match outbound.send().await {
        Ok(result) => result,
        Err(err) if err.is_timeout() => {
            return error(
                StatusCode::GATEWAY_TIMEOUT,
                "The remote PanWatch API timed out.",
            )
        }
        Err(_) => {
            return error(
                StatusCode::BAD_GATEWAY,
                "Could not reach the remote PanWatch API.",
            )
        }
    };
    proxy_response(parts.method, upstream)
}

fn media_type_allowed(media_type: &str) -> bool {
    media_type.ends_with("+json")
        || matches!(
            media_type,
            "application/json"
                | "application/octet-stream"
                | "application/pdf"
                | "application/zip"
                | "image/gif"
                | "image/jpeg"
                | "image/png"
                | "image/webp"
                | "text/csv"
                | "text/event-stream"
                | "text/markdown"
                | "text/plain"
        )
}

fn proxy_response(method: Method, upstream: reqwest::Response) -> Response<Body> {
    let status = upstream.status();
    if status.is_redirection() {
        return error(
            StatusCode::BAD_GATEWAY,
            "The remote PanWatch API returned a redirect.",
        );
    }
    let excluded = connection_fields(upstream.headers());
    if upstream
        .headers()
        .get_all(header::CONTENT_TYPE)
        .iter()
        .count()
        > 1
        || [header::CONTENT_TYPE, header::CONTENT_ENCODING]
            .iter()
            .any(|name| excluded.contains(name) && upstream.headers().contains_key(name))
    {
        return error(
            StatusCode::BAD_GATEWAY,
            "The remote PanWatch API returned inconsistent content headers.",
        );
    }
    let mut headers = allowed_headers(upstream.headers(), RESPONSE_HEADERS, &excluded);
    let non_content = method == Method::HEAD
        || matches!(status, StatusCode::NO_CONTENT | StatusCode::RESET_CONTENT);
    let media_type = headers
        .get(header::CONTENT_TYPE)
        .and_then(|header| header.to_str().ok())
        .unwrap_or("")
        .split(';')
        .next()
        .unwrap_or("")
        .trim()
        .to_ascii_lowercase();
    if !(media_type_allowed(&media_type) || non_content && media_type.is_empty()) {
        return error(
            StatusCode::BAD_GATEWAY,
            "The remote PanWatch API returned an unsupported content type.",
        );
    }

    headers.insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    headers.insert(
        header::CONTENT_SECURITY_POLICY,
        HeaderValue::from_static("default-src 'none'; sandbox"),
    );
    headers.insert(
        header::X_CONTENT_TYPE_OPTIONS,
        HeaderValue::from_static("nosniff"),
    );
    let body = if non_content {
        fixed_body(Bytes::new())
    } else {
        stream_body(upstream.bytes_stream().map_ok(Frame::data))
    };
    let mut reply = Response::new(body);
    *reply.status_mut() = status;
    *reply.headers_mut() = headers;
    reply
}

fn inbox_session(state: &State, request: &Request<Incoming>) -> Response<Body> {
    let authorization = match *request.method() {
        Method::DELETE => None,
        Method::POST => {
            let token = one_header(request.headers(), "authorization").filter(|value| {
                value
                    .as_bytes()
                    .strip_prefix(b"Bearer ")
                    .is_some_and(|token| {
                        (1..=4096).contains(&token.len())
                            && token.iter().all(|byte| {
                                byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'-')
                            })
                    })
            });
            let Some(token) = token else {
                return empty(StatusCode::BAD_REQUEST);
            };
            Some(token.clone())
        }
        _ => return empty(StatusCode::METHOD_NOT_ALLOWED),
    };
    *state
        .inbox_authorization
        .lock()
        .expect("inbox authorization") = authorization;
    empty(StatusCode::NO_CONTENT)
}

#[derive(Deserialize)]
struct Envelope<T> {
    data: T,
}

#[derive(Deserialize)]
struct InboxSummary {
    observed_id: u64,
    unread_count: u64,
}

#[derive(Deserialize)]
struct InboxPage {
    items: Vec<InboxEvent>,
    next_cursor: Option<String>,
}

#[derive(Deserialize)]
struct InboxEvent {
    id: u64,
    title: Option<String>,
    #[serde(default)]
    toast_eligible: bool,
}

#[derive(Serialize)]
struct InboxItem {
    id: u64,
    title: String,
}

#[derive(Default, Serialize)]
#[serde(rename_all = "camelCase")]
struct Inbox {
    active: bool,
    observed_id: u64,
    items: Vec<InboxItem>,
}

async fn inbox(state: &State, request: &Request<Incoming>) -> Response<Body> {
    if request.method() != Method::GET {
        return empty(StatusCode::METHOD_NOT_ALLOWED);
    }
    let auth = state
        .inbox_authorization
        .lock()
        .expect("inbox authorization")
        .clone();
    let Some(auth) = auth else {
        return json_reply(StatusCode::OK, &Inbox::default());
    };
    let after = form_urlencoded::parse(request.uri().query().unwrap_or("").as_bytes())
        .find(|(name, _)| name == "after")
        .map(|(_, value)| {
            if !(1..=19).contains(&value.len()) || !value.bytes().all(|byte| byte.is_ascii_digit())
            {
                return Err(());
            }
            value.parse::<u64>().map_err(|_| ())
        })
        .transpose();
    let Ok(after) = after else {
        return empty(StatusCode::BAD_REQUEST);
    };
    let result = timeout(Duration::from_secs(4), load_inbox(state, &auth, after))
        .await
        .unwrap_or(Err(StatusCode::SERVICE_UNAVAILABLE));
    let mut current = state
        .inbox_authorization
        .lock()
        .expect("inbox authorization");
    if current.as_ref() != Some(&auth) {
        return json_reply(StatusCode::OK, &Inbox::default());
    }
    match result {
        Ok(result) => json_reply(StatusCode::OK, &result),
        Err(StatusCode::UNAUTHORIZED) => {
            *current = None;
            json_reply(StatusCode::OK, &Inbox::default())
        }
        Err(_) => empty(StatusCode::SERVICE_UNAVAILABLE),
    }
}

async fn get_inbox<T: DeserializeOwned>(
    state: &State,
    url: Url,
    auth: &HeaderValue,
) -> Result<T, StatusCode> {
    let response = state
        .client
        .get(url)
        .header(header::AUTHORIZATION, auth.clone())
        .header(header::ACCEPT, "application/json")
        .header(header::ACCEPT_ENCODING, "identity")
        .send()
        .await
        .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
    if !response.status().is_success() {
        return Err(response.status());
    }
    read_json::<Envelope<T>>(response, INBOX_LIMIT)
        .await
        .map(|result| result.data)
        .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)
}

async fn load_inbox(
    state: &State,
    auth: &HeaderValue,
    after: Option<u64>,
) -> Result<Inbox, StatusCode> {
    let url = state
        .origin
        .join("/api/notifications/summary")
        .expect("fixed inbox path");
    let summary: InboxSummary = get_inbox(state, url, auth).await?;
    let mut items = Vec::new();
    if let Some(after) =
        after.filter(|after| summary.observed_id > *after && summary.unread_count > 0)
    {
        let mut cursor: Option<String> = None;
        for _ in 0..5 {
            let mut url = state
                .origin
                .join("/api/notifications")
                .expect("fixed inbox path");
            {
                let mut query = url.query_pairs_mut();
                query
                    .append_pair("view", "unread")
                    .append_pair("limit", "100");
                if let Some(cursor) = &cursor {
                    query.append_pair("cursor", cursor);
                }
            }
            let page: InboxPage = get_inbox(state, url, auth).await?;
            items.extend(page.items.into_iter().filter_map(|item| {
                if item.toast_eligible && after < item.id && item.id <= summary.observed_id {
                    item.title.map(|title| InboxItem {
                        id: item.id,
                        title: title.chars().take(180).collect(),
                    })
                } else {
                    None
                }
            }));
            cursor = page.next_cursor;
            if cursor.as_ref().is_none_or(String::is_empty) || items.len() >= 20 {
                break;
            }
        }
        items.sort_by_key(|item| item.id);
        items.drain(..items.len().saturating_sub(20));
    }
    Ok(Inbox {
        active: true,
        observed_id: summary.observed_id,
        items,
    })
}

async fn static_asset(state: &State, path: &str) -> Response<Body> {
    let path = path.strip_prefix('/').unwrap_or(path);
    let first = path.split('/').next().unwrap_or("");
    let missing = || {
        error(
            StatusCode::NOT_FOUND,
            "Installed PanWatch resource not found.",
        )
    };
    if matches!(first, "_desktop" | ".well-known" | "mcp")
        || path.starts_with('/')
        || path.contains(['\\', '\0', ':'])
        || path.split('/').any(|part| matches!(part, "." | ".."))
    {
        return missing();
    }

    let requested = state.static_dir.join(path);
    let file_path = match tokio::fs::canonicalize(&requested).await {
        Ok(resolved) if resolved.starts_with(&state.static_dir) => {
            if tokio::fs::metadata(&resolved)
                .await
                .is_ok_and(|info| info.is_file())
            {
                resolved
            } else if first == "assets" || requested.extension().is_some() {
                return missing();
            } else {
                state.index.clone()
            }
        }
        Ok(_) => return missing(),
        Err(_) if first == "assets" || requested.extension().is_some() => return missing(),
        Err(_) => state.index.clone(),
    };
    let Ok(file) = tokio::fs::File::open(&file_path).await else {
        return missing();
    };
    let Ok(metadata) = file.metadata().await else {
        return missing();
    };
    let media_type = mime_guess::from_path(&file_path).first_or_octet_stream();
    let is_html = media_type.essence_str() == "text/html";
    let body = stream_body(ReaderStream::new(file.take(metadata.len())).map_ok(Frame::data));
    let mut reply = Response::new(body);
    reply.headers_mut().insert(
        header::CONTENT_TYPE,
        HeaderValue::from_str(media_type.essence_str()).expect("static MIME type"),
    );
    reply
        .headers_mut()
        .insert(header::CONTENT_LENGTH, HeaderValue::from(metadata.len()));
    if is_html {
        reply.headers_mut().insert(
            header::CONTENT_SECURITY_POLICY,
            HeaderValue::from_static(UI_POLICY),
        );
        reply.headers_mut().insert(
            header::X_CONTENT_TYPE_OPTIONS,
            HeaderValue::from_static("nosniff"),
        );
        reply
            .headers_mut()
            .insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    }
    reply
}

fn fixed_body(bytes: Bytes) -> Body {
    Full::new(bytes)
        .map_err(|never| match never {})
        .boxed_unsync()
}

fn stream_body<S, E>(stream: S) -> Body
where
    S: futures_util::Stream<Item = Result<Frame<Bytes>, E>> + Send + 'static,
    E: Into<BoxError> + 'static,
{
    BodyExt::map_err(StreamBody::new(stream), Into::into).boxed_unsync()
}

fn empty(status: StatusCode) -> Response<Body> {
    let mut reply = Response::new(fixed_body(Bytes::new()));
    *reply.status_mut() = status;
    reply
}

fn json_reply<T: Serialize>(status: StatusCode, value: &T) -> Response<Body> {
    let body = serde_json::to_vec(value).expect("desktop response is serializable");
    let mut reply = Response::new(fixed_body(Bytes::from(body)));
    *reply.status_mut() = status;
    reply.headers_mut().insert(
        header::CONTENT_TYPE,
        HeaderValue::from_static("application/json"),
    );
    reply
        .headers_mut()
        .insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    reply
}

fn error(status: StatusCode, message: &str) -> Response<Body> {
    json_reply(
        status,
        &json!({
            "code": status.as_u16(),
            "success": false,
            "error_code": format!("http_{}", status.as_u16()),
            "message": message,
            "data": null,
        }),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};
    use std::net::TcpStream;
    use std::sync::atomic::{AtomicUsize, Ordering};

    const TEST_SESSION: &str = "synthetic-launch-capability-for-the-desktop-test";

    #[test]
    fn origin_validation_checks_the_input_before_url_normalization() {
        assert!(https_origin("https://panwatch.example:8443").is_some());
        assert!(https_origin("https://[::1]:8443/").is_some());
        for origin in [
            "http://panwatch.example",
            "https://panwatch.example/%2e",
            "https://panwatch.example/path/..",
            "https:///panwatch.example",
            "https://@panwatch.example",
            "https://panwatch.example:",
            "https://panwatch.example:0",
            "https://panwatch.example/?q=1",
            "https://panwatch.example/#section",
        ] {
            assert!(https_origin(origin).is_none(), "{origin}");
        }
    }

    #[test]
    fn api_keeps_safe_exact_escapes_and_rejects_ambiguous_paths() {
        let origin = https_origin("https://panwatch.example:8443").unwrap();
        let uri = "/api/import/%E6%8A%A5?source=csv%2Bfixture&blank="
            .parse::<Uri>()
            .unwrap();
        assert_eq!(
            api_target(&origin, &uri).unwrap().as_str(),
            "https://panwatch.example:8443/api/import/%E6%8A%A5?source=csv%2Bfixture&blank="
        );
        for path in [
            "/api/%2e%2e/redirect",
            "/api/%252e%252e/redirect",
            "/api/%2fredirect",
            "/api/%5Credirect",
            "/api/%00name",
            "/%61pi/name",
        ] {
            assert!(
                api_target(&origin, &path.parse().unwrap()).is_none(),
                "{path}"
            );
        }
    }

    #[tokio::test]
    async fn version_probe_retries_once_after_the_first_attempt_deadline() {
        let fixture = VersionFixture::start([None, Some(r#"{"data":{"version":"0.27.0"}}"#)]).await;
        let version = checked_version(&fixture.state, Duration::from_millis(400))
            .await
            .unwrap();
        assert_eq!(version, "0.27.0");
        assert_eq!(fixture.requests.load(Ordering::Relaxed), 2);
    }

    #[tokio::test]
    async fn version_probe_reports_persistent_timeout_after_two_attempts() {
        let fixture = VersionFixture::start([None, None]).await;
        let result = checked_version(&fixture.state, Duration::from_millis(400)).await;
        assert!(matches!(result, Err(VersionProbeError::Timeout)));
        assert_eq!(fixture.requests.load(Ordering::Relaxed), 2);
    }

    #[tokio::test]
    async fn version_probe_does_not_retry_rejected_responses() {
        for body in ["not-json", r#"{"data":{"version":"1.0.0"}}"#] {
            let fixture =
                VersionFixture::start([Some(body), Some(r#"{"version":"0.27.0"}"#)]).await;
            let result = checked_version(&fixture.state, Duration::from_millis(400)).await;
            assert!(matches!(result, Err(VersionProbeError::Rejected(_))));
            assert_eq!(fixture.requests.load(Ordering::Relaxed), 1);
        }
    }

    struct VersionFixture {
        state: State,
        requests: Arc<AtomicUsize>,
        server: tokio::task::JoinHandle<()>,
    }

    impl VersionFixture {
        async fn start(replies: [Option<&'static str>; 2]) -> Self {
            let listener = tokio::net::TcpListener::bind((Ipv4Addr::LOCALHOST, 0))
                .await
                .unwrap();
            let origin = format!("http://{}", listener.local_addr().unwrap())
                .parse()
                .unwrap();
            let requests = Arc::new(AtomicUsize::new(0));
            let request_counter = Arc::clone(&requests);
            let server = tokio::spawn(async move {
                let mut connections = JoinSet::new();
                while let Ok((stream, _)) = listener.accept().await {
                    let request_counter = Arc::clone(&request_counter);
                    connections.spawn(async move {
                        let service = service_fn(move |request: Request<Incoming>| {
                            let request_number = request_counter.fetch_add(1, Ordering::Relaxed);
                            async move {
                                assert_eq!(request.method(), Method::GET);
                                assert_eq!(request.uri().path(), "/api/version");
                                let body = match replies[request_number] {
                                    Some(json) => Full::new(Bytes::from_static(json.as_bytes())),
                                    None => std::future::pending().await,
                                };
                                Ok::<_, Infallible>(Response::new(body))
                            }
                        });
                        let _ = http1::Builder::new()
                            .serve_connection(TokioIo::new(stream), service)
                            .await;
                    });
                }
            });
            #[allow(deprecated)]
            let _ = rustls::crypto::ring::default_provider().install_default();
            let client = Client::builder()
                .no_proxy()
                .retry(reqwest::retry::never())
                .build()
                .unwrap();
            // Only this test state uses a plain HTTP loopback fixture.
            let state = State {
                origin,
                events_client: client.clone(),
                client,
                static_dir: PathBuf::new(),
                index: PathBuf::new(),
                host: String::new(),
                local_origin: String::new(),
                session: String::new(),
                compatibility: (0, 27),
                inbox_authorization: Mutex::new(None),
            };
            Self {
                state,
                requests,
                server,
            }
        }
    }

    impl Drop for VersionFixture {
        fn drop(&mut self) {
            self.server.abort();
        }
    }

    #[test]
    fn forwarding_only_uses_allowed_non_hop_headers() {
        let mut incoming = HeaderMap::new();
        incoming.insert("authorization", HeaderValue::from_static("Bearer fixture"));
        incoming.insert("origin", HeaderValue::from_static("http://127.0.0.1:4321"));
        incoming.insert("cookie", HeaderValue::from_static("local=fixture"));
        incoming.insert("accept-language", HeaderValue::from_static("zh-CN"));
        incoming.insert("last-event-id", HeaderValue::from_static("2"));
        incoming.insert("connection", HeaderValue::from_static("Accept-Language"));
        let forwarded = allowed_headers(&incoming, REQUEST_HEADERS, &connection_fields(&incoming));
        assert_eq!(forwarded.len(), 2);
        assert_eq!(forwarded["authorization"], "Bearer fixture");
        assert_eq!(forwarded["last-event-id"], "2");
    }

    #[test]
    fn response_validation_preserves_pdf_and_refuses_redirect_and_untrusted_html() {
        let upstream = |status: u16, headers: &[(&str, &str)], body: &'static [u8]| {
            let builder = headers.iter().fold(
                Response::builder().status(status),
                |builder, (name, value)| builder.header(*name, *value),
            );
            reqwest::Response::from(builder.body(body).unwrap())
        };
        let pdf = proxy_response(
            Method::GET,
            upstream(
                200,
                &[
                    ("Content-Type", "application/pdf"),
                    (
                        "Content-Disposition",
                        "attachment; filename*=UTF-8''%E6%8A%A5%E5%91%8A.pdf",
                    ),
                    ("Set-Cookie", "upstream=fixture"),
                ],
                b"%PDF-1.7\n",
            ),
        );
        assert_eq!(pdf.status(), StatusCode::OK);
        assert_eq!(pdf.headers()["content-type"], "application/pdf");
        assert_eq!(
            pdf.headers()["content-disposition"],
            "attachment; filename*=UTF-8''%E6%8A%A5%E5%91%8A.pdf"
        );
        assert!(!pdf.headers().contains_key("set-cookie"));
        assert_eq!(pdf.headers()["x-content-type-options"], "nosniff");

        for (status, headers) in [
            (307, vec![("Location", "https://different.example/")]),
            (200, vec![("Content-Type", "text/html")]),
            (200, vec![("Content-Type", "image/svg+xml")]),
            (
                200,
                vec![
                    ("Content-Type", "application/json"),
                    ("Content-Type", "text/html"),
                ],
            ),
            (
                200,
                vec![
                    ("Content-Type", "application/json"),
                    ("Connection", "Content-Type"),
                ],
            ),
        ] {
            let reply = proxy_response(Method::GET, upstream(status, &headers, b"invalid"));
            assert_eq!(reply.status(), StatusCode::BAD_GATEWAY);
            assert!(!reply.headers().contains_key("location"));
        }
    }

    #[test]
    fn gateway_serves_local_files_and_enforces_the_session_before_requesting_upstream() {
        let directory =
            std::env::temp_dir().join(format!("panwatch-gateway-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(directory.join("assets")).unwrap();
        let cleanup = FixtureDirectory(&directory);
        std::fs::write(directory.join("index.html"), "<main>Packaged UI</main>").unwrap();
        std::fs::write(directory.join("assets/app.js"), "/* packaged script */").unwrap();
        let gateway = start(
            &directory,
            0,
            "https://127.0.0.1:1",
            TEST_SESSION,
            "0.2.0",
            "0.27.0",
        )
        .unwrap();
        assert!(gateway.running());
        let port = gateway.port();
        let host = format!("Host: 127.0.0.1:{port}\r\n");
        let capability = format!("{host}X-PanWatch-Desktop-Session: {TEST_SESSION}\r\n");
        let html = local_request(port, "GET", "/login", &host);
        assert!(html.starts_with("HTTP/1.1 200") && html.ends_with("<main>Packaged UI</main>"));
        assert!(html.contains("content-security-policy:") && html.contains("script-src 'self'"));
        let asset = local_request(port, "GET", "/assets/app.js", &host);
        assert!(asset.starts_with("HTTP/1.1 200") && asset.ends_with("/* packaged script */"));
        assert!(local_request(port, "GET", "/assets/missing.js", &host).starts_with("HTTP/1.1 404"));
        assert!(local_request(port, "GET", "/mcp", &host).starts_with("HTTP/1.1 404"));
        assert!(local_request(port, "GET", HEALTH, &host).starts_with("HTTP/1.1 403"));
        assert!(local_request(port, "GET", "/api/positions", &host).starts_with("HTTP/1.1 403"));
        assert!(local_request(
            port,
            "GET",
            "/api/positions",
            &format!("{capability}Origin: https://foreign.example\r\n")
        )
        .starts_with("HTTP/1.1 403"));
        assert!(
            local_request(port, "GET", "/api/positions", "Host: foreign.example\r\n")
                .starts_with("HTTP/1.1 400")
        );
        assert!(
            local_request(port, "GET", "/api/%2e%2e/positions", &capability)
                .starts_with("HTTP/1.1 400")
        );
        let inactive = local_request(port, "GET", INBOX, &capability);
        assert!(
            inactive.starts_with("HTTP/1.1 200")
                && inactive.ends_with(r#"{"active":false,"observedId":0,"items":[]}"#)
        );
        assert!(local_request(port, "POST", INBOX_SESSION, &capability).starts_with("HTTP/1.1 400"));
        let authorized = format!("{capability}Authorization: Bearer fixture\r\n");
        assert!(local_request(port, "POST", INBOX_SESSION, &authorized).starts_with("HTTP/1.1 204"));
        assert!(
            local_request(port, "GET", &format!("{INBOX}?after=invalid"), &capability)
                .starts_with("HTTP/1.1 400")
        );
        assert!(
            local_request(port, "DELETE", INBOX_SESSION, &capability).starts_with("HTTP/1.1 204")
        );
        drop(gateway);
        assert!(TcpStream::connect((Ipv4Addr::LOCALHOST, port)).is_err());
        drop(cleanup);
    }

    struct FixtureDirectory<'a>(&'a Path);

    impl Drop for FixtureDirectory<'_> {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(self.0);
        }
    }

    fn local_request(port: u16, method: &str, path: &str, headers: &str) -> String {
        let mut stream = TcpStream::connect((Ipv4Addr::LOCALHOST, port)).unwrap();
        stream
            .set_read_timeout(Some(Duration::from_secs(3)))
            .unwrap();
        write!(
            stream,
            "{method} {path} HTTP/1.1\r\n{headers}Connection: close\r\n\r\n"
        )
        .unwrap();
        let mut response = String::new();
        stream.read_to_string(&mut response).unwrap();
        response
    }
}
