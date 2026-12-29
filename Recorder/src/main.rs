#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use eframe::egui::{self, Color32, RichText, Vec2};
use lmu_times_recorder::{
    auth,
    backend::{Backend, Response},
    lmu::{LmuClient, LmuGetError},
    recording::{self, RecordingEvent, RecordingSession},
};
use serde_json::{Value, json};
use std::{
    collections::HashSet,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc::{self, Receiver, Sender},
    },
    thread,
    time::{Duration, Instant},
};
use tray_icon::{
    TrayIcon, TrayIconBuilder, TrayIconEvent,
    menu::{Menu, MenuEvent, MenuId, MenuItem},
};

const VERSION: &str = include_str!("../../VERSION");
pub(crate) const APP_NAME: &str = match option_env!("LMU_RECORDER_NAME") {
    Some(name) if !name.is_empty() => name,
    _ => "LMU Times Recorder",
};
const LMU_URL: &str = match option_env!("LMU_API_URL") {
    Some(url) => url,
    None => "http://localhost:6397",
};
const BACKEND_URL: Option<&str> = option_env!("LMU_BACKEND_URL");

#[cfg(windows)]
fn set_light_title_bar(cc: &eframe::CreationContext<'_>) {
    use raw_window_handle::{HasWindowHandle as _, RawWindowHandle};
    use windows_sys::Win32::Graphics::Dwm::{
        DWMWA_CAPTION_COLOR, DWMWA_TEXT_COLOR, DWMWA_USE_IMMERSIVE_DARK_MODE, DwmSetWindowAttribute,
    };
    use windows_sys::Win32::{
        System::LibraryLoader::GetModuleHandleW,
        UI::WindowsAndMessaging::{
            ICON_BIG, ICON_SMALL, IMAGE_ICON, LR_SHARED, LoadImageW, SendMessageW, WM_SETICON,
        },
    };

    let Ok(handle) = cc.window_handle() else {
        return;
    };
    let RawWindowHandle::Win32(handle) = handle.as_raw() else {
        return;
    };
    let hwnd = handle.hwnd.get() as _;
    let module = unsafe { GetModuleHandleW(std::ptr::null()) };
    if !module.is_null() {
        let big_icon = unsafe {
            LoadImageW(module, 101usize as *const u16, IMAGE_ICON, 32, 32, LR_SHARED)
        };
        let small_icon = unsafe {
            LoadImageW(module, 101usize as *const u16, IMAGE_ICON, 16, 16, LR_SHARED)
        };
        if !big_icon.is_null() {
            unsafe { SendMessageW(hwnd, WM_SETICON, ICON_BIG as usize, big_icon as isize) };
        }
        if !small_icon.is_null() {
            unsafe { SendMessageW(hwnd, WM_SETICON, ICON_SMALL as usize, small_icon as isize) };
        }
    }
    let dark_mode: i32 = 0;
    let caption: u32 = 0x00e9e2d6;
    let text: u32 = 0x0034271e;
    // Caption and text colors are supported on newer Windows versions.
    // Older versions can safely retain their system title bar colors.
    unsafe {
        DwmSetWindowAttribute(
            hwnd,
            DWMWA_USE_IMMERSIVE_DARK_MODE as u32,
            (&dark_mode as *const i32).cast(),
            size_of::<i32>() as u32,
        );
        DwmSetWindowAttribute(
            hwnd,
            DWMWA_CAPTION_COLOR as u32,
            (&caption as *const u32).cast(),
            size_of::<u32>() as u32,
        );
        DwmSetWindowAttribute(
            hwnd,
            DWMWA_TEXT_COLOR as u32,
            (&text as *const u32).cast(),
            size_of::<u32>() as u32,
        );
    }
}

enum Event {
    Startup(Result<(Option<(String, String)>, Value), String>),
    Login(Result<(String, String), String>),
    Logout(Result<Option<String>, String>),
    Refresh(Result<(Vec<Value>, Vec<Value>), String>),
    Poll(u64, Option<bool>, Option<Value>),
    Loaded(Result<RecordingSession, String>),
}

struct Tray {
    _icon: TrayIcon,
    show: MenuId,
    quit: MenuId,
}

fn make_tray() -> Option<Tray> {
    let image = image::load_from_memory_with_format(
        include_bytes!("../resources/app.ico"),
        image::ImageFormat::Ico,
    )
    .ok()?
    .to_rgba8();
    let (width, height) = image.dimensions();
    let icon = tray_icon::Icon::from_rgba(image.into_raw(), width, height).ok()?;
    let menu = Menu::new();
    let show = MenuItem::new("Show recorder", true, None);
    let quit = MenuItem::new("Quit", true, None);
    menu.append(&show).ok()?;
    menu.append(&quit).ok()?;
    let icon = TrayIconBuilder::new()
        .with_tooltip(APP_NAME)
        .with_icon(icon)
        .with_menu(Box::new(menu))
        .with_menu_on_left_click(false)
        .build()
        .ok()?;
    Some(Tray {
        _icon: icon,
        show: show.id().clone(),
        quit: quit.id().clone(),
    })
}

struct RecorderApp {
    backend: Option<Backend>,
    events: Sender<Event>,
    incoming: Receiver<Event>,
    recording_events: Receiver<RecordingEvent>,
    recording_sender: Sender<RecordingEvent>,
    stop: Option<Arc<AtomicBool>>,
    token: Option<String>,
    username: String,
    models: Value,
    leaderboards: Vec<Value>,
    vehicles: Vec<Value>,
    cars: Vec<Value>,
    leaderboard_index: usize,
    car_index: usize,
    loaded: Option<RecordingSession>,
    connected: bool,
    recording: bool,
    busy: bool,
    initialized: bool,
    poll_busy: bool,
    poll_generation: u64,
    hide_on_recording: bool,
    tire_warmers: bool,
    hidden: bool,
    status: String,
    error: bool,
    last_poll: Instant,
    last_refresh: Instant,
    tray: Option<Tray>,
}

fn settings_path() -> Option<std::path::PathBuf> {
    Some(
        std::path::PathBuf::from(std::env::var_os("LOCALAPPDATA")?)
            .join("LMU Times Recorder Rust")
            .join("settings.json"),
    )
}

fn saved_hide_setting() -> bool {
    settings_path()
        .and_then(|path| std::fs::read_to_string(path).ok())
        .and_then(|data| serde_json::from_str::<Value>(&data).ok())
        .and_then(|data| data.get("hide_on_recording").and_then(Value::as_bool))
        .unwrap_or(false)
}

fn save_hide_setting(value: bool) -> Result<(), String> {
    let path = settings_path().ok_or("Windows settings directory is unavailable")?;
    std::fs::create_dir_all(path.parent().ok_or("Invalid settings path")?)
        .map_err(|e| e.to_string())?;
    std::fs::write(path, json!({"hide_on_recording": value}).to_string()).map_err(|e| e.to_string())
}

impl RecorderApp {
    fn new(cc: &eframe::CreationContext<'_>) -> Self {
        #[cfg(windows)]
        set_light_title_bar(cc);
        recorder_ui::install_fonts(&cc.egui_ctx);
        let mut visuals = egui::Visuals::light();
        visuals.panel_fill = Color32::from_rgb(239, 244, 250);
        visuals.window_fill = Color32::WHITE;
        visuals.selection.bg_fill = Color32::from_rgb(211, 230, 255);
        visuals.selection.stroke = egui::Stroke::new(1.0, Color32::from_rgb(30, 91, 170));
        // Keep every interaction state within the same bounds.
        for widget in [
            &mut visuals.widgets.inactive,
            &mut visuals.widgets.hovered,
            &mut visuals.widgets.active,
            &mut visuals.widgets.open,
        ] {
            widget.expansion = 0.0;
        }
        visuals.widgets.hovered.weak_bg_fill = Color32::from_rgb(218, 232, 252);
        visuals.widgets.hovered.bg_fill = Color32::from_rgb(218, 232, 252);
        visuals.widgets.hovered.bg_stroke = egui::Stroke::new(1.0, Color32::from_rgb(87, 135, 195));
        visuals.widgets.hovered.fg_stroke = egui::Stroke::new(1.0, Color32::from_rgb(30, 91, 170));
        visuals.widgets.active.weak_bg_fill = Color32::from_rgb(195, 217, 247);
        visuals.widgets.active.bg_fill = Color32::from_rgb(195, 217, 247);
        cc.egui_ctx.set_theme(egui::Theme::Light);
        cc.egui_ctx.set_visuals_of(egui::Theme::Light, visuals);
        cc.egui_ctx.style_mut_of(egui::Theme::Light, |style| {
            style.spacing.item_spacing = Vec2::new(8.0, 8.0);
            style.spacing.button_padding = Vec2::new(12.0, 7.0);
        });
        let (events, incoming) = mpsc::channel();
        let (recording_sender, recording_events) = mpsc::channel();
        let backend = BACKEND_URL.and_then(|url| Backend::new(url).ok());
        let mut app = Self {
            backend,
            events,
            incoming,
            recording_events,
            recording_sender,
            stop: None,
            token: None,
            username: String::new(),
            models: json!({}),
            leaderboards: vec![],
            vehicles: vec![],
            cars: vec![],
            leaderboard_index: 0,
            car_index: 0,
            loaded: None,
            connected: false,
            recording: false,
            busy: false,
            initialized: false,
            poll_busy: false,
            poll_generation: 0,
            hide_on_recording: saved_hide_setting(),
            tire_warmers: false,
            hidden: false,
            status: "Connecting to the service…".into(),
            error: false,
            last_poll: Instant::now() - Duration::from_secs(10),
            last_refresh: Instant::now(),
            tray: make_tray(),
        };
        app.startup();
        app
    }

    fn set_status(&mut self, status: impl Into<String>, error: bool) {
        self.status = status.into();
        self.error = error;
    }

    fn startup(&mut self) {
        self.initialized = false;
        let Some(backend) = self.backend.clone() else {
            self.set_status(
                "This build has no backend URL. Build it with LMU_BACKEND_URL set.",
                true,
            );
            return;
        };
        self.busy = true;
        self.set_status("Connecting to the service…", false);
        let sender = self.events.clone();
        thread::spawn(move || {
            let result = (|| {
                let version = match backend
                    .get("version", None)
                    .map_err(|_| "Cannot connect to the backend.")?
                {
                    Response::Json(value) => value
                        .get("version")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .trim()
                        .to_owned(),
                    _ => return Err("Cannot read the backend version.".to_owned()),
                };
                if version != VERSION.trim() {
                    return Err(format!(
                        "Version mismatch: recorder {}, server {version}.",
                        VERSION.trim()
                    ));
                }
                let models = match backend
                    .get("car-models", None)
                    .map_err(|_| "Cannot load car models.")?
                {
                    Response::Json(value)
                        if value.is_object()
                            && value.as_object().is_some_and(|m| !m.is_empty()) =>
                    {
                        value
                    }
                    _ => return Err("Cannot load car models from the backend.".to_owned()),
                };
                let user =
                    auth::saved_token().and_then(|token| match backend.get("user", Some(&token)) {
                        Ok(Response::Json(value)) => value
                            .get("name")
                            .and_then(Value::as_str)
                            .map(|name| (token, name.to_owned())),
                        _ => None,
                    });
                Ok((user, models))
            })();
            let _ = sender.send(Event::Startup(result));
        });
    }

    fn login(&mut self) {
        let Some(backend) = self.backend.clone() else {
            return;
        };
        self.busy = true;
        self.set_status("Waiting for Discord sign-in in your browser…", false);
        let sender = self.events.clone();
        thread::spawn(move || {
            let result = auth::login(&backend).and_then(|(token, name)| {
                auth::save_token(&token)
                    .map_err(|_| "Signed in, but Windows could not save your login.".to_owned())?;
                Ok((token, name))
            });
            let _ = sender.send(Event::Login(result));
        });
    }

    fn logout(&mut self) {
        let (Some(backend), Some(token)) = (self.backend.clone(), self.token.clone()) else {
            return;
        };
        self.busy = true;
        self.set_status("Signing out…", false);
        let sender = self.events.clone();
        thread::spawn(move || {
            let result = match backend.post("user/logout", &json!({}), Some(&token)) {
                Ok(Response::Json(value)) if value.get("message").is_some() => {
                    Ok(auth::delete_token().err())
                }
                _ => Err("Sign-out failed. Please try again.".into()),
            };
            let _ = sender.send(Event::Logout(result));
        });
    }

    fn refresh(&mut self) {
        let (Some(backend), Some(token)) = (self.backend.clone(), self.token.clone()) else {
            return;
        };
        if self.busy || self.recording || self.loaded.is_some() {
            return;
        }
        self.busy = true;
        self.last_refresh = Instant::now();
        self.set_status("Refreshing events and cars…", false);
        let sender = self.events.clone();
        thread::spawn(move || {
            let result = (|| {
                let mut leaderboards = match backend.get("leaderboards", None) {
                    Ok(Response::Json(Value::Array(rows))) => rows,
                    _ => return Err("Could not load events.".to_owned()),
                };
                match backend.get("simgrid/leaderboards", Some(&token)) {
                    Ok(Response::Json(Value::Array(rows))) => leaderboards.extend(rows),
                    Ok(Response::NotFound) => (),
                    _ => return Err("Could not load championship events.".to_owned()),
                }
                let vehicles = LmuClient::new(LMU_URL)
                    .ok()
                    .and_then(|lmu| lmu.get("rest/sessions/getAllVehicles").ok())
                    .and_then(|v| v.as_array().cloned())
                    .unwrap_or_default();
                Ok((leaderboards, vehicles))
            })();
            let _ = sender.send(Event::Refresh(result));
        });
    }

    fn poll(&mut self) {
        if self.poll_busy || self.token.is_none() || self.busy || self.recording {
            return;
        }
        self.poll_busy = true;
        self.last_poll = Instant::now();
        let sender = self.events.clone();
        let generation = self.poll_generation;
        thread::spawn(move || {
            let lmu = match LmuClient::new(LMU_URL) {
                Ok(client) => client,
                Err(_) => {
                    let _ = sender.send(Event::Poll(generation, None, None));
                    return;
                }
            };
            let connected = match lmu.get("swagger-schema.json") {
                Ok(_) => Some(true),
                Err(LmuGetError::Disconnected) => Some(false),
                Err(LmuGetError::Transient(_)) => None,
            };
            let state = if connected == Some(true) {
                lmu.get("rest/sessions/GetGameState").ok()
            } else {
                None
            };
            let _ = sender.send(Event::Poll(generation, connected, state));
        });
    }

    fn update_cars(&mut self) {
        let Some(lb) = self.leaderboards.get(self.leaderboard_index) else {
            self.cars.clear();
            return;
        };
        let allowed = lb
            .get("classes")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        let names = [
            "GT3",
            "GTE",
            "LMP3",
            "LMP2",
            "LMP2_ELMS",
            "Hypercar",
            "Innovative",
        ];
        let allowed: Vec<String> = allowed
            .iter()
            .filter_map(|value| {
                value
                    .as_i64()
                    .map(|i| {
                        names
                            .get(i as usize)
                            .map(|name| name.to_string())
                            .unwrap_or_else(|| format!("unknown-class-id:{i}"))
                    })
                    .or_else(|| value.as_str().map(str::to_owned))
            })
            .collect();
        let mut seen = HashSet::new();
        self.cars = self
            .vehicles
            .iter()
            .filter(|car| {
                if car.get("isOwned").and_then(Value::as_bool) == Some(false) {
                    return false;
                }
                let classes = car.get("classes").and_then(Value::as_array);
                if !allowed.is_empty()
                    && !classes.is_some_and(|items| {
                        items.iter().any(|v| {
                            v.as_str()
                                .is_some_and(|s| allowed.iter().any(|name| name == s))
                        })
                    })
                {
                    return false;
                }
                let key = ["sig", "vehicle", "id"]
                    .iter()
                    .find_map(|key| car.get(key).filter(|v| !v.is_null()))
                    .map(Value::to_string)
                    .unwrap_or_default();
                seen.insert(key)
            })
            .cloned()
            .collect();
        self.car_index = 0;
        if let Some(preferred) = lb
            .get("preferred_car")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
        {
            let normalize = |s: &str| {
                s.chars()
                    .filter(|c| c.is_alphanumeric())
                    .flat_map(char::to_lowercase)
                    .collect::<String>()
            };
            let wanted = normalize(preferred);
            if let Some(index) = self.cars.iter().position(|car| {
                let file = car.get("vehFile").and_then(Value::as_str).unwrap_or("");
                normalize(file).contains(&wanted)
                    || self
                        .car_model(car)
                        .is_some_and(|name| normalize(name) == wanted)
            }) {
                self.car_index = index;
            }
        }
    }

    fn car_model<'a>(&'a self, car: &Value) -> Option<&'a str> {
        car.get("sig")
            .and_then(Value::as_str)
            .and_then(|sig| self.models.get(sig))
            .and_then(Value::as_str)
    }

    fn load(&mut self) {
        let (Some(lb), Some(car)) = (
            self.leaderboards.get(self.leaderboard_index).cloned(),
            self.cars.get(self.car_index).cloned(),
        ) else {
            return;
        };
        let Some(model) = self.car_model(&car).map(str::to_owned) else {
            self.set_status("The selected car is not in the backend car list.", true);
            return;
        };
        let Some(track) = lb.get("track").and_then(Value::as_str).map(str::to_owned) else {
            return;
        };
        let classes = car
            .get("classes")
            .and_then(Value::as_array)
            .map(|items| {
                items
                    .iter()
                    .filter_map(|v| v.as_str().map(str::to_owned))
                    .collect()
            })
            .unwrap_or_default();
        let fixed_setup = fixed_setup_required(&lb);
        let session = RecordingSession {
            track,
            car: model,
            classes,
            fixed_setup,
            event_id: lb.get("event_id").and_then(Value::as_i64),
            race_id: lb.get("race_id").and_then(Value::as_i64),
        };
        self.busy = true;
        self.loaded = None;
        self.poll_generation += 1;
        self.set_status("Loading practice session in LMU…", false);
        let sender = self.events.clone();
        let tire_warmers = self.tire_warmers;
        thread::spawn(move || {
            let result = LmuClient::new(LMU_URL)
                .map_err(|e| e.to_string())
                .and_then(|client| client.load_session(&lb, &car, tire_warmers))
                .map(|_| session);
            let _ = sender.send(Event::Loaded(result));
        });
    }

    fn start_recording(&mut self, ctx: &egui::Context) {
        let (Some(session), Some(backend), Some(token)) = (
            self.loaded.clone(),
            self.backend.clone(),
            self.token.clone(),
        ) else {
            return;
        };
        let Ok(lmu) = LmuClient::new(LMU_URL) else {
            return;
        };
        let stop = Arc::new(AtomicBool::new(false));
        let worker_stop = stop.clone();
        let sender = self.recording_sender.clone();
        self.stop = Some(stop);
        self.recording = true;
        self.set_status("Recording. Waiting for a valid lap…", false);
        if self.hide_on_recording && self.tray.is_some() {
            ctx.send_viewport_cmd(egui::ViewportCommand::Visible(false));
            self.hidden = true;
        }
        thread::spawn(move || {
            recording::run_session(lmu, backend, token, session, worker_stop, sender)
        });
    }

    fn process(&mut self, ctx: &egui::Context) {
        while let Ok(event) = self.incoming.try_recv() {
            match event {
                Event::Startup(result) => {
                    self.busy = false;
                    match result {
                        Ok((user, models)) => {
                            self.initialized = true;
                            self.models = models;
                            if let Some((token, name)) = user {
                                self.token = Some(token);
                                self.username = name;
                                self.refresh();
                            } else {
                                self.set_status("Sign in with Discord to continue.", false);
                            }
                        }
                        Err(error) => self.set_status(error, true),
                    }
                }
                Event::Login(result) => {
                    self.busy = false;
                    match result {
                        Ok((token, name)) => {
                            self.token = Some(token);
                            self.username = name;
                            self.set_status("Signed in.", false);
                            self.refresh();
                        }
                        Err(error) => self.set_status(error, true),
                    }
                }
                Event::Logout(result) => {
                    self.busy = false;
                    match result {
                        Ok(warning) => {
                            if let Some(stop) = self.stop.take() {
                                stop.store(true, Ordering::Relaxed);
                            }
                            self.token = None;
                            self.loaded = None;
                            self.recording = false;
                            self.leaderboards.clear();
                            self.cars.clear();
                            if warning.is_some() {
                                self.set_status(
                                    "Signed out, but Windows could not remove the saved login.",
                                    true,
                                );
                            } else {
                                self.set_status("Signed out.", false);
                            }
                        }
                        Err(error) => self.set_status(error, true),
                    }
                }
                Event::Refresh(result) => {
                    self.busy = false;
                    match result {
                        Ok((leaderboards, vehicles)) => {
                            let previous_lb =
                                self.leaderboards.get(self.leaderboard_index).map(|item| {
                                    (item.get("event_id").cloned(), item.get("track").cloned())
                                });
                            let previous_car = self
                                .cars
                                .get(self.car_index)
                                .and_then(|car| car.get("sig"))
                                .cloned();
                            self.leaderboards = leaderboards;
                            self.vehicles = vehicles;
                            self.leaderboard_index = previous_lb
                                .as_ref()
                                .and_then(|key| {
                                    self.leaderboards.iter().position(|item| {
                                        (item.get("event_id").cloned(), item.get("track").cloned())
                                            == *key
                                    })
                                })
                                .unwrap_or(0);
                            self.update_cars();
                            if let Some(sig) = previous_car {
                                if let Some(index) = self
                                    .cars
                                    .iter()
                                    .position(|car| car.get("sig") == Some(&sig))
                                {
                                    self.car_index = index;
                                }
                            }
                            if self.leaderboards.is_empty() {
                                self.set_status("No active events are available.", false);
                            } else if !self.connected {
                                self.set_status(
                                    "Waiting for LMU. Open the game to load a session.",
                                    false,
                                );
                            } else {
                                self.set_status(
                                    "Choose an event and car, then load a session.",
                                    false,
                                );
                            }
                        }
                        Err(error) => self.set_status(error, true),
                    }
                }
                Event::Poll(generation, connected, state) => {
                    self.poll_busy = false;
                    if generation != self.poll_generation {
                        continue;
                    }
                    let Some(connected) = connected else {
                        continue;
                    };
                    let changed = self.connected != connected;
                    self.connected = connected;
                    if changed && connected && !self.busy && !self.recording {
                        self.refresh();
                    }
                    if changed && !connected {
                        self.loaded = None;
                        self.set_status(
                            "LMU disconnected. Load the session again after reconnecting.",
                            false,
                        );
                    }
                    if connected
                        && self.loaded.is_some()
                        && !self.recording
                        && state
                            .as_ref()
                            .and_then(|v| v.get("inControlOfVehicle"))
                            .and_then(Value::as_bool)
                            == Some(true)
                    {
                        self.start_recording(ctx);
                    }
                }
                Event::Loaded(result) => {
                    self.busy = false;
                    match result {
                        Ok(session) => {
                            self.poll_generation += 1;
                            self.loaded = Some(session);
                            self.set_status("Session loaded. Waiting for LMU…", false);
                        }
                        Err(error) => {
                            self.set_status(format!("Could not load the session: {error}"), true)
                        }
                    }
                }
            }
        }
        while let Ok(event) = self.recording_events.try_recv() {
            match event {
                RecordingEvent::Status(message) => self.set_status(message, false),
                RecordingEvent::Error(message) => {
                    self.set_status(message, true);
                    if self.hidden {
                        ctx.send_viewport_cmd(egui::ViewportCommand::Visible(true));
                        self.hidden = false;
                    }
                    ctx.send_viewport_cmd(egui::ViewportCommand::RequestUserAttention(
                        egui::UserAttentionType::Critical,
                    ));
                    #[cfg(all(windows, not(test)))]
                    unsafe {
                        windows_sys::Win32::System::Diagnostics::Debug::MessageBeep(0x10);
                    }
                }
                RecordingEvent::SessionEnded => {
                    self.recording = false;
                    self.stop = None;
                    self.loaded = None;
                    if !self.error {
                        self.set_status("Session ended. Load a session to record again.", false);
                    }
                }
                RecordingEvent::Disconnected => {
                    self.recording = false;
                    self.stop = None;
                    self.connected = false;
                    self.loaded = None;
                    self.set_status(
                        "LMU disconnected. Load the session again after reconnecting.",
                        false,
                    );
                }
            }
        }
        if let Some(tray) = &self.tray {
            let mut show = false;
            let mut quit = false;
            for event in MenuEvent::receiver().try_iter() {
                if event.id == tray.show {
                    show = true;
                } else if event.id == tray.quit {
                    quit = true;
                }
            }
            for event in TrayIconEvent::receiver().try_iter() {
                if matches!(event, TrayIconEvent::Click { .. }) {
                    show = true;
                }
            }
            if show {
                ctx.send_viewport_cmd(egui::ViewportCommand::Visible(true));
                ctx.send_viewport_cmd(egui::ViewportCommand::Focus);
                self.hidden = false;
            }
            if quit {
                ctx.send_viewport_cmd(egui::ViewportCommand::Close);
            }
        }
        if self.token.is_some() && self.last_poll.elapsed() >= Duration::from_secs(2) {
            self.poll();
        }
        if self.token.is_some()
            && self.last_refresh.elapsed() >= Duration::from_secs(60)
            && !self.recording
            && !self.busy
            && self.loaded.is_none()
        {
            self.refresh();
        }
        ctx.request_repaint_after(Duration::from_millis(300));
    }
}

impl Drop for RecorderApp {
    fn drop(&mut self) {
        if let Some(stop) = self.stop.take() {
            stop.store(true, Ordering::Relaxed);
        }
    }
}

mod recorder_ui;

fn leaderboard_label(item: &Value) -> String {
    let track = item
        .get("track")
        .and_then(Value::as_str)
        .unwrap_or("Unknown track");
    static TRACKS: std::sync::OnceLock<Value> = std::sync::OnceLock::new();
    let names = TRACKS.get_or_init(|| {
        serde_json::from_str(include_str!("../resources/tracks.json")).unwrap_or_else(|_| json!({}))
    });
    let track = names.get(track).and_then(Value::as_str).unwrap_or(track);
    match item.get("event_name").and_then(Value::as_str) {
        Some(name) if !name.is_empty() => format!("{name} — {track}"),
        _ => track.to_owned(),
    }
}

fn fixed_setup_required(leaderboard: &Value) -> bool {
    leaderboard.get("fixed_setup").is_some_and(|value| {
        value
            .as_bool()
            .unwrap_or_else(|| value.as_i64().is_some_and(|n| n != 0))
    })
}

fn main() -> eframe::Result {
    let mut viewport = egui::ViewportBuilder::default()
        .with_inner_size([480.0, 400.0])
        .with_min_inner_size([420.0, 320.0]);
    if let Ok(image) = image::load_from_memory_with_format(
        include_bytes!("../resources/app.ico"),
        image::ImageFormat::Ico,
    ) {
        let rgba = image.to_rgba8();
        let (width, height) = rgba.dimensions();
        viewport = viewport.with_icon(egui::IconData {
            rgba: rgba.into_raw(),
            width,
            height,
        });
    }
    let options = eframe::NativeOptions {
        viewport,
        ..Default::default()
    };
    eframe::run_native(
        APP_NAME,
        options,
        Box::new(|cc| Ok(Box::new(RecorderApp::new(cc)))),
    )
}
