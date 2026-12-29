use super::*;

const INK: Color32 = Color32::from_rgb(30, 39, 52);
const MUTED: Color32 = Color32::from_rgb(83, 96, 113);
const BLUE: Color32 = Color32::from_rgb(30, 91, 170);
const GREEN: Color32 = Color32::from_rgb(20, 112, 83);
const AMBER: Color32 = Color32::from_rgb(146, 83, 12);
const BORDER: Color32 = Color32::from_rgb(205, 216, 230);
const ERROR: Color32 = Color32::from_rgb(158, 48, 38);

fn ui_font_definitions(regular: Option<Vec<u8>>, bold: Option<Vec<u8>>) -> egui::FontDefinitions {
    let mut fonts = egui::FontDefinitions::default();
    if let Some(bytes) = regular {
        let name = "Arial".to_owned();
        fonts
            .font_data
            .insert(name.clone(), Arc::new(egui::FontData::from_owned(bytes)));
        if let Some(family) = fonts.families.get_mut(&egui::FontFamily::Proportional) {
            family.insert(0, name);
        }
    }
    let mut bold_family = fonts.families[&egui::FontFamily::Proportional].clone();
    if let Some(bytes) = bold {
        let name = "Arial Bold".to_owned();
        fonts
            .font_data
            .insert(name.clone(), Arc::new(egui::FontData::from_owned(bytes)));
        bold_family.insert(0, name);
    }
    fonts
        .families
        .insert(egui::FontFamily::Name("Arial Bold".into()), bold_family);
    fonts
}

pub(super) fn install_fonts(ctx: &egui::Context) {
    // Read installed Windows fonts at runtime without bundling font files.
    let directory = std::env::var_os("WINDIR")
        .map(std::path::PathBuf::from)
        .map(|windows| windows.join("Fonts"));
    let read_font = |name: &str| {
        directory
            .as_ref()
            .and_then(|dir| std::fs::read(dir.join(name)).ok())
            .filter(|bytes| bytes.starts_with(&[0, 1, 0, 0]) || bytes.starts_with(b"OTTO"))
    };
    ctx.set_fonts(ui_font_definitions(
        read_font("arial.ttf"),
        read_font("arialbd.ttf"),
    ));
}

fn bold_text(text: impl Into<String>) -> RichText {
    RichText::new(text).family(egui::FontFamily::Name("Arial Bold".into()))
}

fn fixed_dropdown_icon(ui: &egui::Ui, rect: egui::Rect, visuals: &egui::style::WidgetVisuals, _: bool) {
    let center = rect.center();
    ui.painter().add(egui::Shape::convex_polygon(
        vec![center + egui::vec2(-5.0, -2.5), center + egui::vec2(5.0, -2.5), center + egui::vec2(0.0, 3.0)],
        visuals.fg_stroke.color,
        egui::Stroke::NONE,
    ));
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum ViewState {
    Attention,
    Working,
    SignedOut,
    Disconnected,
    NoLeaderboards,
    NoCars,
    Ready,
    Waiting,
    Recording,
}

fn state_color(state: ViewState) -> Color32 {
    match state {
        ViewState::Attention => ERROR,
        ViewState::Disconnected | ViewState::NoLeaderboards | ViewState::NoCars => AMBER,
        ViewState::Ready | ViewState::Recording => GREEN,
        ViewState::Working | ViewState::Waiting => BLUE,
        ViewState::SignedOut => MUTED,
    }
}

impl RecorderApp {
    fn view_state(&self) -> ViewState {
        if self.recording {
            ViewState::Recording
        } else if self.loaded.is_some() {
            ViewState::Waiting
        } else if self.error {
            ViewState::Attention
        } else if self.busy {
            ViewState::Working
        } else if self.token.is_none() {
            ViewState::SignedOut
        } else if !self.connected {
            ViewState::Disconnected
        } else if self.leaderboards.get(self.leaderboard_index).is_none() {
            ViewState::NoLeaderboards
        } else if !self
            .cars
            .get(self.car_index)
            .is_some_and(|car| self.car_model(car).is_some())
        {
            ViewState::NoCars
        } else {
            ViewState::Ready
        }
    }

    fn can_load(&self) -> bool {
        self.token.is_some()
            && self.connected
            && !self.busy
            && !self.recording
            && self.loaded.is_none()
            && self.leaderboards.get(self.leaderboard_index).is_some()
            && self
                .cars
                .get(self.car_index)
                .is_some_and(|car| self.car_model(car).is_some())
    }

    fn state_copy(&self, state: ViewState) -> (&'static str, &str) {
        match state {
            ViewState::Attention => ("Attention needed", &self.status),
            ViewState::Working => ("Working", &self.status),
            ViewState::SignedOut => ("Signed out", "Sign in to see your events."),
            ViewState::Disconnected => (
                "LMU not connected",
                "Open Le Mans Ultimate to load a practice session.",
            ),
            ViewState::NoLeaderboards => (
                "No active events",
                "Refresh to check for available events.",
            ),
            ViewState::NoCars => (
                "No matching cars",
                "Check your available cars in LMU, then refresh.",
            ),
            ViewState::Ready => (
                "Ready to load",
                if self.status.starts_with("Session ended")
                    || self.status.starts_with("Session monitoring canceled")
                {
                    &self.status
                } else {
                    "Select an event and car, then load practice."
                },
            ),
            ViewState::Waiting => (
                "Waiting for driver",
                "Recording starts when you take control of the car in LMU.",
            ),
            ViewState::Recording => (
                "Recording",
                if self.error {
                    "Recording is active."
                } else {
                    &self.status
                },
            ),
        }
    }

    fn draw_recorder(&mut self, ui: &mut egui::Ui) {
        ui.add_space(6.0);
        let width = (ui.available_width() - 24.0).clamp(1.0, 520.0);
        let inset = ((ui.available_width() - width) / 2.0).max(0.0);
        ui.horizontal(|ui| {
            ui.add_space(inset);
            ui.vertical(|ui| {
                ui.set_width(width);
                if self.token.is_none() {
                    ui.add_space(34.0);
                    ui.vertical_centered(|ui| {
                        ui.label(
                            bold_text("LMU Times Recorder")
                                .size(20.0)
                                .strong()
                                .color(INK),
                        );
                        ui.add_space(8.0);
                        ui.label(
                            RichText::new("Sign in to access your events.").color(MUTED),
                        );
                        ui.add_space(12.0);
                        if primary_button(
                            ui,
                            "Sign in with Discord",
                            self.initialized && !self.busy,
                            220.0,
                            BLUE,
                        )
                        .clicked()
                        {
                            self.login();
                        }
                        if self.error || self.busy {
                            ui.add_space(6.0);
                            ui.label(RichText::new(&self.status).color(if self.error {
                                ERROR
                            } else {
                                MUTED
                            }));
                        }
                        if self.error
                            && !self.initialized
                            && !self.busy
                            && ui.button("Retry connection").clicked()
                        {
                            self.startup();
                        }
                    });
                    return;
                }

                let state = self.view_state();
                let (title, detail) = self.state_copy(state);
                ui.vertical_centered(|ui| {
                    ui.label(RichText::new(format!("Signed in as {}", self.username)).color(INK));
                    ui.label(bold_text(title).size(16.0).color(state_color(state)));
                    ui.label(RichText::new(detail).color(MUTED));
                });
                if self.error && matches!(state, ViewState::Recording | ViewState::Waiting) {
                    ui.label(RichText::new(&self.status).color(ERROR));
                }
                ui.add_space(8.0);
                let editable = !self.busy && !self.recording && self.loaded.is_none();
                ui.label(bold_text("Event").color(BLUE));
                let selected = self
                    .leaderboards
                    .get(self.leaderboard_index)
                    .map(leaderboard_label)
                    .unwrap_or_else(|| "No active events".into());
                let mut index = self.leaderboard_index;
                ui.add_enabled_ui(editable && !self.leaderboards.is_empty(), |ui| {
                    egui::ComboBox::from_id_salt("leaderboard")
                        .selected_text(selected)
                        .icon(fixed_dropdown_icon)
                        .width((ui.available_width() - 24.0).max(1.0))
                        .show_ui(ui, |ui| {
                            for (i, item) in self.leaderboards.iter().enumerate() {
                                ui.selectable_value(&mut index, i, leaderboard_label(item));
                            }
                        });
                });
                if index != self.leaderboard_index {
                    self.leaderboard_index = index;
                    self.update_cars();
                }
                if color_button(
                    ui, RichText::new("Refresh events").color(BLUE), editable, Vec2::new(ui.available_width(), 26.0),
                    Color32::from_rgb(230, 239, 253), Color32::from_rgb(207, 225, 251),
                    Color32::from_rgb(190, 213, 245),
                ).clicked()
                {
                    self.refresh();
                }
                if self.leaderboards.get(self.leaderboard_index).is_some() {
                    ui.label(bold_text("Car").color(BLUE));
                    let selected = self
                        .cars
                        .get(self.car_index)
                        .and_then(|car| self.car_model(car))
                        .unwrap_or("No available cars")
                        .to_owned();
                    let mut index = self.car_index;
                    ui.add_enabled_ui(editable && !self.cars.is_empty(), |ui| {
                        egui::ComboBox::from_id_salt("car")
                            .selected_text(selected)
                            .icon(fixed_dropdown_icon)
                            .width((ui.available_width() - 24.0).max(1.0))
                            .show_ui(ui, |ui| {
                                for (i, car) in self.cars.iter().enumerate() {
                                    ui.selectable_value(
                                        &mut index,
                                        i,
                                        self.car_model(car).unwrap_or("Unidentified car"),
                                    );
                                }
                            });
                    });
                    self.car_index = index;
                    ui.add_enabled(
                        editable,
                        egui::Checkbox::new(&mut self.tire_warmers, "Enable tire warmers"),
                    );
                }
                ui.add_space(3.0);
                if self.loaded.is_some() && !self.recording {
                    if ui
                        .add_sized(
                            [ui.available_width(), 30.0],
                            egui::Button::new("Cancel waiting"),
                        )
                        .clicked()
                    {
                        self.loaded = None;
                        self.poll_generation += 1;
                        self.set_status("Session monitoring canceled.", false);
                    }
                } else if !self.recording
                    && primary_button(ui, "Load session", self.can_load(), ui.available_width(), GREEN)
                        .clicked()
                {
                    self.load();
                }
                ui.add_space(6.0);
                if color_button(
                    ui, RichText::new("Sign out").color(MUTED), !self.busy && !self.recording,
                    Vec2::new(ui.available_width(), 28.0),
                    Color32::from_rgb(237, 241, 246), Color32::from_rgb(219, 228, 240),
                    Color32::from_rgb(202, 215, 232),
                ).clicked()
                {
                    self.logout();
                }
                ui.horizontal(|ui| {
                    if ui
                        .add_enabled(
                            self.tray.is_some(),
                            egui::Checkbox::new(
                                &mut self.hide_on_recording,
                                "Hide when recording starts",
                            ),
                        )
                        .changed()
                    {
                        if let Err(error) = save_hide_setting(self.hide_on_recording) {
                            self.set_status(format!("Could not save preference: {error}"), true);
                        }
                    }
                });
                if self.tray.is_none() {
                    ui.label(RichText::new("System tray is unavailable.").color(MUTED));
                }
                ui.add_space(6.0);
            });
        });
    }
}

fn color_button(
    ui: &mut egui::Ui,
    text: RichText,
    enabled: bool,
    size: Vec2,
    fill: Color32,
    hover: Color32,
    pressed: Color32,
) -> egui::Response {
    ui.scope(|ui| {
        let widgets = &mut ui.visuals_mut().widgets;
        widgets.inactive.weak_bg_fill = fill;
        widgets.hovered.weak_bg_fill = hover;
        widgets.active.weak_bg_fill = pressed;
        let stroke = egui::Stroke::new(1.0, BORDER);
        widgets.inactive.bg_stroke = stroke;
        widgets.hovered.bg_stroke = stroke;
        widgets.active.bg_stroke = stroke;
        ui.add_enabled(enabled, egui::Button::new(text).min_size(size))
    }).inner
}

fn primary_button(
    ui: &mut egui::Ui,
    text: &str,
    enabled: bool,
    width: f32,
    accent: Color32,
) -> egui::Response {
    let fill = if enabled { accent } else { Color32::from_rgb(220, 220, 220) };
    let text_color = if enabled { Color32::WHITE } else { MUTED };
    color_button(
        ui, bold_text(text).color(text_color), enabled, Vec2::new(width, 30.0), fill,
        fill.gamma_multiply(0.88), fill.gamma_multiply(0.76),
    )
}
impl eframe::App for RecorderApp {
    fn ui(&mut self, ui: &mut egui::Ui, _frame: &mut eframe::Frame) {
        let ctx = ui.ctx().clone();
        self.process(&ctx);
        if self.tray.is_some()
            && !self.hidden
            && ctx.input(|input| input.viewport().minimized == Some(true))
        {
            ctx.send_viewport_cmd(egui::ViewportCommand::Minimized(false));
            ctx.send_viewport_cmd(egui::ViewportCommand::Visible(false));
            self.hidden = true;
        }
        egui::CentralPanel::default().show(ui, |ui| {
            egui::ScrollArea::vertical().show(ui, |ui| self.draw_recorder(ui));
        });
    }
}
