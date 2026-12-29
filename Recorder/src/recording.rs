//! Lap validation and submission state, independent of the user interface.

use crate::{
    backend::{Backend, Response},
    lmu::{LmuClient, LmuGetError},
};
use serde_json::{Value, json};
use std::{
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc::Sender,
    },
    thread,
    time::Duration,
};

#[derive(Debug, Clone, PartialEq)]
pub struct Lap {
    pub lap: f64,
    pub sector1: f64,
    pub sector2: f64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SubmissionResult {
    Accepted,
    Retry,
    Blacklisted,
    RoundChanged,
}

#[derive(Debug, Default)]
pub struct LapTracker {
    fastest: Option<f64>,
}

impl LapTracker {
    /// Start a fresh recording session without carrying over the previous best.
    pub fn reset(&mut self) {
        self.fastest = None;
    }

    /// Ignore any session best observed while a non-default setup was active.
    pub fn block_existing(&mut self, lap: Option<f64>) -> bool {
        let Some(lap) = lap.filter(|value| value.is_finite()) else {
            return false;
        };
        if lap == 0.0 {
            return true;
        }
        if lap < 10.0 {
            return false;
        }
        if self.fastest.is_none_or(|best| lap < best) {
            self.fastest = Some(lap);
        }
        true
    }

    /// Return a candidate for submission. A failed submission must not update
    /// the fastest lap, so the same lap can be retried on the next poll.
    pub fn candidate(
        &self,
        lap: Option<f64>,
        sector1: Option<f64>,
        sector2: Option<f64>,
    ) -> Option<Lap> {
        let (lap, sector1, sector2) = (lap?, sector1?, sector2?);
        if !lap.is_finite()
            || !sector1.is_finite()
            || !sector2.is_finite()
            || lap < 10.0
            || sector1 == 0.0
            || sector2 == 0.0
            || self.fastest.is_some_and(|fastest| lap >= fastest)
        {
            return None;
        }
        Some(Lap {
            lap,
            sector1,
            sector2,
        })
    }

    pub fn submitted(&mut self, lap: &Lap, result: SubmissionResult) {
        if result == SubmissionResult::Accepted && self.fastest.is_none_or(|best| lap.lap < best) {
            self.fastest = Some(lap.lap);
        }
    }
}

/// Normalize aliases used by the existing recorder when checking car classes.
pub fn normalize_class(name: &str) -> String {
    let trimmed = name.trim();
    match trimmed.to_ascii_uppercase().as_str() {
        "HYPER" | "HYPERCAR" => "Hypercar".to_owned(),
        "LMGT3" => "GT3".to_owned(),
        "LMP2_UNRESTRICTED" => "LMP2_ELMS".to_owned(),
        "INNOVATIVE" => "Innovative".to_owned(),
        _ => trimmed.to_owned(),
    }
}

#[derive(Debug, Clone)]
pub struct RecordingSession {
    pub track: String,
    pub car: String,
    pub classes: Vec<String>,
    pub fixed_setup: bool,
    pub event_id: Option<i64>,
    pub race_id: Option<i64>,
}

#[derive(Debug, Clone)]
pub enum RecordingEvent {
    Status(String),
    Error(String),
    SessionEnded,
    Disconnected,
}

fn pause(stop: &AtomicBool, duration: Duration) {
    let deadline = std::time::Instant::now() + duration;
    while !stop.load(Ordering::Relaxed) && std::time::Instant::now() < deadline {
        thread::sleep(
            deadline
                .saturating_duration_since(std::time::Instant::now())
                .min(Duration::from_millis(100)),
        );
    }
}

/// Run the recording worker. Call on a background thread, never the UI thread.
pub fn run_session(
    lmu: LmuClient,
    backend: Backend,
    token: String,
    session: RecordingSession,
    stop: Arc<AtomicBool>,
    events: Sender<RecordingEvent>,
) {
    run_session_with_timing(
        lmu,
        backend,
        token,
        session,
        stop,
        events,
        Duration::from_secs(1),
        Duration::from_secs(5),
    );
}

/// Like `run_session`, with explicit poll and retry intervals.
pub fn run_session_with_timing(
    lmu: LmuClient,
    backend: Backend,
    token: String,
    session: RecordingSession,
    stop: Arc<AtomicBool>,
    events: Sender<RecordingEvent>,
    poll: Duration,
    retry: Duration,
) {
    let expected: Vec<String> = session
        .classes
        .iter()
        .map(|value| normalize_class(value))
        .collect();
    let mut tracker = LapTracker::default();
    let mut on_fixed = true;
    while !stop.load(Ordering::Relaxed) {
        let standings = lmu.get("rest/watch/standings");
        let state = lmu.get("rest/sessions/GetGameState");
        let state = match state {
            Ok(value) => value,
            Err(LmuGetError::Disconnected) => {
                let _ = events.send(RecordingEvent::Disconnected);
                return;
            }
            Err(LmuGetError::Transient(_)) => {
                pause(&stop, poll);
                continue;
            }
        };
        if state == Value::Bool(false) {
            let _ = events.send(RecordingEvent::Disconnected);
            return;
        }
        if !state.is_object() {
            pause(&stop, poll);
            continue;
        }
        if !state
            .get("inControlOfVehicle")
            .and_then(Value::as_bool)
            .unwrap_or(false)
        {
            let _ = events.send(RecordingEvent::SessionEnded);
            return;
        }
        let standings = match standings {
            Ok(value) => value,
            Err(LmuGetError::Disconnected) => {
                let _ = events.send(RecordingEvent::Disconnected);
                return;
            }
            Err(LmuGetError::Transient(_)) => {
                pause(&stop, poll);
                continue;
            }
        };
        if standings == Value::Bool(false) {
            let _ = events.send(RecordingEvent::Disconnected);
            return;
        }
        let Some(rows) = standings.as_array() else {
            pause(&stop, poll);
            continue;
        };
        if rows.is_empty() {
            let _ = events.send(RecordingEvent::Disconnected);
            return;
        }
        if rows.len() != 1 {
            let _ = events.send(RecordingEvent::Error(
                "Recording stopped because the active session changed.".into(),
            ));
            let _ = events.send(RecordingEvent::SessionEnded);
            return;
        }
        let row = &rows[0];
        if !row.is_object() {
            pause(&stop, poll);
            continue;
        }
        let class = row.get("carClass").and_then(Value::as_str).unwrap_or("");
        if !expected.is_empty() && class.is_empty() {
            pause(&stop, poll);
            continue;
        }
        if !expected.is_empty() && !expected.contains(&normalize_class(class)) {
            let _ = events.send(RecordingEvent::Error(
                "Recording stopped because the active car class changed.".into(),
            ));
            let _ = events.send(RecordingEvent::SessionEnded);
            return;
        }
        if session.fixed_setup {
            let setup = lmu.get("rest/garage/summary");
            let setup = match setup {
                Ok(value) if value.get("activeSetup").and_then(Value::as_str).is_some() => value,
                _ => {
                    tracker.block_existing(row.get("bestLapTime").and_then(Value::as_f64));
                    on_fixed = false;
                    let _ = events.send(RecordingEvent::Error(
                        "Error reading setup. Trying again...".into(),
                    ));
                    pause(&stop, poll);
                    continue;
                }
            };
            if !setup
                .get("activeSetup")
                .and_then(Value::as_str)
                .unwrap_or("")
                .contains("Balanced")
            {
                tracker.block_existing(row.get("bestLapTime").and_then(Value::as_f64));
                if on_fixed {
                    let _ = events.send(RecordingEvent::Error(
                        "Fixed setup required. Switch to the default LMU setup to record.".into(),
                    ));
                }
                on_fixed = false;
                pause(&stop, poll);
                continue;
            }
            if !on_fixed {
                if !tracker.block_existing(row.get("bestLapTime").and_then(Value::as_f64)) {
                    let _ = events.send(RecordingEvent::Error(
                        "Waiting for a valid best-lap reading before resuming.".into(),
                    ));
                    pause(&stop, poll);
                    continue;
                }
                let _ = events.send(RecordingEvent::Status(
                    "Default setup restored. Recording resumed.".into(),
                ));
                on_fixed = true;
            }
        }
        let candidate = tracker.candidate(
            row.get("bestLapTime").and_then(Value::as_f64),
            row.get("bestLapSectorTime1").and_then(Value::as_f64),
            row.get("bestLapSectorTime2").and_then(Value::as_f64),
        );
        let Some(lap) = candidate else {
            pause(&stop, poll);
            continue;
        };
        if stop.load(Ordering::Relaxed) {
            return;
        }
        let time_data = json!({"lap": lap.lap, "sector1": lap.sector1, "sector2": lap.sector2});
        let driver = row
            .get("driverName")
            .and_then(Value::as_str)
            .unwrap_or("Unknown");
        match backend.submit_time(
            &token,
            &time_data,
            &session.track,
            &session.car,
            class,
            driver,
            session.event_id,
            session.race_id,
        ) {
            Ok(Response::Forbidden) => {
                let _ = events.send(RecordingEvent::Error(
                    "Submission failed. Blacklisted.".into(),
                ));
                let _ = events.send(RecordingEvent::SessionEnded);
                return;
            }
            Ok(Response::RoundChanged) => {
                let _ = events.send(RecordingEvent::Error(
                    "The championship round changed. Load the current session to continue.".into(),
                ));
                let _ = events.send(RecordingEvent::SessionEnded);
                return;
            }
            Ok(Response::Json(body))
                if body
                    .get("message")
                    .and_then(Value::as_str)
                    .is_some_and(|message| !message.is_empty()) =>
            {
                tracker.submitted(&lap, SubmissionResult::Accepted);
                let _ = events.send(RecordingEvent::Status(format!(
                    "Recorded: {:.3}s. Waiting for the next lap.",
                    lap.lap
                )));
            }
            _ => {
                let _ = events.send(RecordingEvent::Status(
                    "Lap submission failed; retrying...".into(),
                ));
            }
        }
        pause(&stop, retry);
    }
}
