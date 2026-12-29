//! Discord login via the existing backend and loopback callback.

use crate::backend::{Backend, Response};
use std::{
    io::{Read, Write},
    net::TcpListener,
    thread,
    time::{Duration, Instant},
};

const SERVICE: &str = "LMU Times Recorder Rust";
const USER: &str = "user_token";
const CALLBACK_PORT: u16 = 54783;

pub fn saved_token() -> Option<String> {
    keyring::Entry::new(SERVICE, USER).ok()?.get_password().ok()
}

pub fn save_token(token: &str) -> Result<(), String> {
    keyring::Entry::new(SERVICE, USER)
        .map_err(|e| e.to_string())?
        .set_password(token)
        .map_err(|e| e.to_string())
}

pub fn delete_token() -> Result<(), String> {
    let entry = keyring::Entry::new(SERVICE, USER).map_err(|e| e.to_string())?;
    match entry.delete_credential() {
        Ok(()) | Err(keyring::Error::NoEntry) => Ok(()),
        Err(e) => Err(e.to_string()),
    }
}

fn parse_callback(request: &str, expected_state: &str) -> Option<(String, String)> {
    let mut parts = request.lines().next()?.split_whitespace();
    if parts.next()? != "GET" {
        return None;
    }
    let path = parts.next()?;
    let url = reqwest::Url::parse(&format!("http://127.0.0.1{path}")).ok()?;
    if url.path() != "/callback" {
        return None;
    }
    let mut code = None;
    let mut name = String::new();
    let mut state = None;
    for (key, value) in url.query_pairs() {
        match key.as_ref() {
            "code" if code.is_none() => code = Some(value.into_owned()),
            "name" => name = value.into_owned(),
            "state" if state.is_none() => state = Some(value.into_owned()),
            "code" | "state" => return None,
            _ => (),
        }
    }
    match (code, state) {
        (Some(code), Some(state)) if !code.is_empty() && state == expected_state => {
            Some((code, name))
        }
        _ => None,
    }
}

/// Bind before opening the browser; reject callbacks with the wrong state.
pub fn login(backend: &Backend) -> Result<(String, String), String> {
    let listener = TcpListener::bind(("127.0.0.1", CALLBACK_PORT))
        .map_err(|_| "Could not open the local login callback port.".to_owned())?;
    login_with(backend, listener, |url| {
        webbrowser::open(url).map_err(|_| "Could not open the browser.".to_owned())
    })
}

fn login_with(
    backend: &Backend,
    listener: TcpListener,
    open: impl FnOnce(&str) -> Result<(), String>,
) -> Result<(String, String), String> {
    listener.set_nonblocking(true).map_err(|e| e.to_string())?;
    let mut bytes = [0_u8; 24];
    getrandom::getrandom(&mut bytes).map_err(|_| "Could not start a secure login.".to_owned())?;
    let state: String = bytes.iter().map(|b| format!("{b:02x}")).collect();
    let response = backend
        .get(&format!("discord?state={state}"), None)
        .map_err(|_| "Could not contact the backend for login.".to_owned())?;
    let url = match response {
        Response::Json(data) => data.get("url").and_then(|v| v.as_str()).map(str::to_owned),
        _ => None,
    }
    .ok_or("The backend did not return a login URL.")?;
    open(&url)?;
    let deadline = Instant::now() + Duration::from_secs(180);
    while Instant::now() < deadline {
        match listener.accept() {
            Ok((mut stream, _)) => {
                let _ = stream.set_read_timeout(Some(Duration::from_secs(2)));
                let mut request = [0_u8; 8192];
                let size = stream.read(&mut request).unwrap_or(0);
                let request = String::from_utf8_lossy(&request[..size]);
                if let Some((code, name)) = parse_callback(&request, &state) {
                    let body = "Login complete. You can close this tab.";
                    let _ = write!(
                        stream,
                        "HTTP/1.1 200 OK\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                        body.len(),
                        body
                    );
                    return Ok((code, name));
                }
                let body = "Invalid login request.";
                let _ = write!(
                    stream,
                    "HTTP/1.1 400 Bad Request\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                    body.len(),
                    body
                );
            }
            Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {
                thread::sleep(Duration::from_millis(100))
            }
            Err(_) => return Err("The local login callback failed.".into()),
        }
    }
    Err("Login timed out. Try again.".into())
}
