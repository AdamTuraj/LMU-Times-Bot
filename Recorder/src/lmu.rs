//! Static practice-session preset preparation for the LMU recorder.

use reqwest::blocking::{Client, Response};
use serde_json::{Map, Value, json};
use std::time::Duration;

const NODES: [&str; 5] = ["START", "NODE_25", "NODE_50", "NODE_75", "FINISH"];
const REALROAD_WET_LABELS: [&str; 6] = [
    "Dry",
    "Damp",
    "Slightly wet",
    "Wet",
    "Very wet",
    "Extremely wet",
];
const WEATHER_FIELDS: [&str; 6] = [
    "WNV_TEMPERATURE",
    "WNV_SKY",
    "WNV_RAIN_CHANCE",
    "WNV_HUMIDITY",
    "WNV_WINDSPEED",
    "WNV_WINDDIRECTION",
];

#[derive(Debug)]
pub struct LmuClient {
    base_url: String,
    client: Client,
}

#[derive(Debug)]
pub enum LmuGetError {
    Disconnected,
    Transient(String),
}

impl std::fmt::Display for LmuGetError {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Disconnected => write!(formatter, "LMU disconnected"),
            Self::Transient(message) => formatter.write_str(message),
        }
    }
}

impl From<LmuGetError> for String {
    fn from(error: LmuGetError) -> Self {
        error.to_string()
    }
}

impl LmuClient {
    pub fn new(base_url: &str) -> Result<Self, reqwest::Error> {
        Ok(Self {
            base_url: base_url.trim_end_matches('/').to_owned(),
            client: Client::builder().timeout(Duration::from_secs(5)).build()?,
        })
    }

    fn url(&self, endpoint: &str) -> String {
        format!("{}/{}", self.base_url, endpoint.trim_start_matches('/'))
    }

    pub fn get(&self, endpoint: &str) -> Result<Value, LmuGetError> {
        let response = self.client.get(self.url(endpoint)).send().map_err(|e| {
            if e.is_connect() {
                LmuGetError::Disconnected
            } else {
                LmuGetError::Transient(format!("LMU request failed: {e}"))
            }
        })?;
        if response.status() == reqwest::StatusCode::NOT_FOUND {
            return Err(LmuGetError::Disconnected);
        }
        if !response.status().is_success() {
            return Err(LmuGetError::Transient(format!(
                "LMU returned HTTP {}",
                response.status()
            )));
        }
        response
            .json()
            .map_err(|e| LmuGetError::Transient(format!("Invalid LMU response: {e}")))
    }

    fn decode_post(response: Response) -> Result<Value, String> {
        if !response.status().is_success() {
            return Err(format!("LMU returned HTTP {}", response.status()));
        }
        let text = response
            .text()
            .map_err(|e| format!("Invalid LMU response: {e}"))?;
        if text.is_empty() {
            return Ok(json!({}));
        }
        let value: Value = serde_json::from_str(&text).unwrap_or(Value::String(text));
        if value.is_null() || value == Value::Bool(false) {
            return Err("LMU rejected the request".into());
        }
        Ok(value)
    }

    pub fn post_text(
        &self,
        endpoint: &str,
        body: &str,
        timeout: Duration,
    ) -> Result<Value, String> {
        let response = self
            .client
            .post(self.url(endpoint))
            .timeout(timeout)
            .header("Accept", "application/json")
            .header("Content-Type", "text/plain;charset=UTF-8")
            .body(body.to_owned())
            .send()
            .map_err(|e| format!("LMU request failed: {e}"))?;
        Self::decode_post(response)
    }

    fn post_json(&self, endpoint: &str, body: &Value) -> Result<Value, String> {
        let response = self
            .client
            .post(self.url(endpoint))
            .json(body)
            .send()
            .map_err(|e| format!("LMU request failed: {e}"))?;
        Self::decode_post(response)
    }

    fn set_setting(&self, name: &str, target: i64) -> Result<(), String> {
        let settings = self.get("rest/sessions")?;
        let current = settings
            .get(name)
            .and_then(|v| v.get("currentValue"))
            .and_then(integer)
            .ok_or_else(|| format!("Current value not found for {name}"))?;
        if current == target {
            return Ok(());
        }
        let response = self.post_json(
            "rest/sessions/settings",
            &json!({"sessionSetting": name, "value": target - current}),
        )?;
        if response.get("currentValue").and_then(integer) != Some(target) {
            return Err(format!("LMU did not accept setting {name}"));
        }
        Ok(())
    }

    fn set_realroad_wet(&self, target: i64) -> Result<(), String> {
        if target < 0 {
            return Err("Invalid real-road wetness setting".into());
        }
        let target_label = REALROAD_WET_LABELS
            .get(target as usize)
            .ok_or("Invalid real-road wetness setting")?;

        for _ in 0..8 {
            let settings = self.get("rest/sessions")?;
            let current_label = settings
                .get("SESSSET_pract1_realroad_wet")
                .and_then(|setting| setting.get("stringValue"))
                .and_then(Value::as_str)
                .ok_or("Current real-road wetness label not found")?;
            if current_label.eq_ignore_ascii_case(target_label) {
                return Ok(());
            }

            let current_position = if current_label.eq_ignore_ascii_case("Default") {
                -1
            } else {
                REALROAD_WET_LABELS
                    .iter()
                    .position(|label| current_label.eq_ignore_ascii_case(label))
                    .map(|position| position as i64)
                    .ok_or_else(|| format!("Unknown LMU real-road wetness label: {current_label}"))?
            };
            let step = if target > current_position { 1 } else { -1 };
            let response = self.post_json(
                "rest/sessions/settings",
                &json!({"sessionSetting": "SESSSET_pract1_realroad_wet", "value": step}),
            )?;
            let updated_label = response
                .get("stringValue")
                .and_then(Value::as_str)
                .ok_or("LMU did not return an updated real-road wetness label")?;
            if updated_label.eq_ignore_ascii_case(current_label) {
                return Err(format!("LMU could not move real-road wetness toward {target_label}"));
            }
        }

        Err(format!("LMU real-road wetness did not reach {target_label}"))
    }

    fn set_weather(&self, weather: &Value) -> Result<(), String> {
        let before = self.get("rest/sessions/weather")?;
        if !before.is_object() {
            return Err("Failed to read weather before generation".into());
        }
        let targets = weather_targets(weather);
        if let Some(practice) = before.get("PRACTICE").filter(|v| v.is_object()) {
            for node in NODES {
                let node_weather = practice
                    .get(node)
                    .and_then(Value::as_object)
                    .ok_or_else(|| format!("Weather node missing: PRACTICE/{node}"))?;
                for field in WEATHER_FIELDS {
                    let current = node_weather
                        .get(field)
                        .and_then(|v| v.get("currentValue"))
                        .and_then(number)
                        .ok_or_else(|| format!("Weather value missing: PRACTICE/{node}/{field}"))?;
                    let target = number(&targets[field])
                        .ok_or_else(|| format!("Invalid weather value: {field}"))?;
                    let delta = target - current;
                    if delta.abs() >= 0.0001 {
                        self.post_text(
                            &format!("rest/sessions/weather/PRACTICE/{node}/{field}"),
                            &delta.to_string(),
                            Duration::from_secs(5),
                        )?;
                    }
                }
            }
        }
        if !self.get("rest/sessions/weather")?.is_object() {
            return Err("Failed to read weather after generation".into());
        }
        Ok(())
    }

    /// Generate and load one six-hour solo practice session.
    pub fn load_session(&self, leaderboard: &Value, car: &Value, tire_warmers: bool) -> Result<(), String> {
        let track = leaderboard
            .get("track")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .ok_or("Missing track")?;
        let car_id = car
            .get("id")
            .filter(|v| truthy(v))
            .ok_or("Selected car is missing LMU id")?;
        let description = ["desc", "vehicle", "id"]
            .iter()
            .find_map(|key| car.get(key).filter(|v| truthy(v)))
            .ok_or("Selected car is missing a vehicle description")?;
        let _ = (car_id, description);
        let tod = match leaderboard.get("tod") {
            None | Some(Value::Null) => 720,
            Some(value) => integer(value).ok_or("Invalid practice start time")?,
        };
        let weather = leaderboard
            .get("weather")
            .filter(|v| v.is_object())
            .cloned()
            .unwrap_or_else(|| json!({}));
        let tracks = self
            .get("rest/sessions/getTracksAll")
            .unwrap_or_else(|_| json!([]));
        let matched_track = tracks.as_array().and_then(|tracks| {
            tracks.iter().find(|row| {
                ["sceneDesc", "id", "sceneSig"].iter().any(|key| {
                    row.get(key).is_some_and(|v| {
                        let value = v
                            .as_str()
                            .map(str::to_owned)
                            .unwrap_or_else(|| v.to_string());
                        value.eq_ignore_ascii_case(track)
                    })
                })
            })
        });
        let track_id = match matched_track {
            Some(row) => {
                let id = row
                    .get("id")
                    .filter(|id| truthy(id))
                    .ok_or("Resolved LMU track has no id")?;
                id.as_str()
                    .map(str::to_owned)
                    .unwrap_or_else(|| id.to_string())
            }
            None => track.to_owned(),
        };
        self.post_text("rest/race/track", &track_id, Duration::from_secs(5))?;
        self.set_setting("SESSSET_practice1_starting_time", tod)?;
        let grip = first(&weather, &["grip_level", "GripLevel"], Value::Null);
        if !grip.is_null() {
            self.set_setting(
                "SESSSET_pract1_realroad_init",
                integer(&grip).ok_or("Invalid grip level")?,
            )?;
        }
        let realroad_wet = integer(&first(
            &weather,
            &["realroad_wet", "water_depth", "RealRoadWet"],
            json!(0),
        ))
        .ok_or("Invalid real-road wetness setting")?;
        self.set_realroad_wet(realroad_wet)?;
        self.set_weather(&weather)?;
        let mut preset: Value = serde_json::from_str(include_str!(
            "../templates/session_preset_generation_template.json"
        ))
        .map_err(|_| "Invalid embedded session preset")?;
        patch_preset(&mut preset, leaderboard, car, false, tire_warmers)?;
        let raw = self.post_text(
            "rest/sessions/SaveLoad/generateSaveFileFromSessionPreset",
            &preset.to_string(),
            Duration::from_secs(30),
        )?;
        let mut save = raw
            .get("save")
            .filter(|v| v.is_object())
            .cloned()
            .unwrap_or(raw);
        patch_save(&mut save, leaderboard, car, tire_warmers)?;
        self.post_text(
            "rest/sessions/SaveLoad/loadGame",
            &json!({"save": save}).to_string(),
            Duration::from_secs(30),
        )?;
        Ok(())
    }
}

fn object<'a>(parent: &'a mut Value, key: &str) -> &'a mut Map<String, Value> {
    let parent = parent.as_object_mut().expect("parent must be an object");
    let value = parent.entry(key).or_insert_with(|| json!({}));
    if !value.is_object() {
        *value = json!({});
    }
    value.as_object_mut().unwrap()
}

fn first(weather: &Value, names: &[&str], default: Value) -> Value {
    names
        .iter()
        .find_map(|name| weather.get(name).filter(|value| !value.is_null()).cloned())
        .unwrap_or(default)
}

fn integer(value: &Value) -> Option<i64> {
    value
        .as_i64()
        .or_else(|| {
            value
                .as_f64()
                .filter(|n| n.is_finite())
                .map(|n| n.trunc() as i64)
        })
        .or_else(|| value.as_str().and_then(|s| s.trim().parse().ok()))
}

fn number(value: &Value) -> Option<f64> {
    value
        .as_f64()
        .or_else(|| value.as_str().and_then(|s| s.trim().parse().ok()))
        .filter(|n| n.is_finite())
}

fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(v) => *v,
        Value::Number(v) => v.as_f64().is_some_and(|n| n != 0.0),
        Value::String(v) => !v.is_empty(),
        Value::Array(v) => !v.is_empty(),
        Value::Object(v) => !v.is_empty(),
    }
}

/// Convert a leaderboard's single weather object to LMU weather values.
pub fn weather_targets(weather: &Value) -> Value {
    let rain = first(weather, &["rain", "RainChance"], json!(0));
    let rainy = truthy(&rain);
    json!({
        "WNV_TEMPERATURE": first(weather, &["temperature", "Temperature"], json!(25)),
        "WNV_SKY": first(weather, &["condition", "Sky"], json!(0)),
        "WNV_RAIN_CHANCE": rain,
        "WNV_HUMIDITY": first(weather, &["humidity", "Humidity"], json!(if rainy {80} else {60})),
        "WNV_WINDSPEED": first(weather, &["wind_speed", "WindSpeed"], json!(0)),
        "WNV_WINDDIRECTION": first(weather, &["wind_direction", "WindDirection"], json!(0)),
    })
}

fn apply_weather(preset: &mut Value, weather: &Value, tod: i64) -> Result<(), &'static str> {
    let targets = weather_targets(weather);
    let grip_value = first(weather, &["grip_level", "GripLevel"], Value::Null);
    let grip = if grip_value.is_null() {
        None
    } else {
        Some(integer(&grip_value).ok_or("Invalid grip level")?)
    };
    integer(&first(
        weather,
        &["realroad_wet", "water_depth", "RealRoadWet"],
        json!(0),
    ))
    .filter(|level| (0..REALROAD_WET_LABELS.len() as i64).contains(level))
    .ok_or("Invalid real-road wetness setting")?;
    let realroad = match grip {
        Some(0) => Some("green"),
        Some(1) => Some("natural"),
        Some(2) => Some("preset:Heavy.rrbin"),
        Some(3) => Some("preset:Light.rrbin"),
        Some(4) => Some("preset:Medium.rrbin"),
        Some(5) => Some("preset:Saturated.rrbin"),
        _ => None,
    };
    let Some(practice) = preset
        .get_mut("Weather")
        .and_then(|v| v.get_mut("Practice"))
    else {
        return Ok(());
    };
    if let Some(road) = practice.get_mut("Road").and_then(Value::as_object_mut) {
        road.insert("LoadTemperaturesFromRealRoadFile".into(), json!(false));
        if let Some(realroad) = realroad {
            road.insert("RealRoad".into(), json!(realroad));
        }
    }
    let Some(nodes) = practice.get_mut("Weather").and_then(Value::as_array_mut) else {
        return Ok(());
    };
    for (index, node) in nodes.iter_mut().enumerate() {
        let Some(node) = node.as_object_mut() else {
            continue;
        };
        let duration = match node.get("Duration") {
            None | Some(Value::Null) => 30,
            Some(value) => integer(value).ok_or("Invalid weather node duration")?,
        };
        let duration = if duration == 0 { 30 } else { duration };
        node.insert("StartTime".into(), json!(tod + index as i64 * duration));
        for (key, source) in [
            ("Temperature", "WNV_TEMPERATURE"),
            ("Sky", "WNV_SKY"),
            ("RainChance", "WNV_RAIN_CHANCE"),
            ("Humidity", "WNV_HUMIDITY"),
            ("WindSpeed", "WNV_WINDSPEED"),
            ("WindDirection", "WNV_WINDDIRECTION"),
        ] {
            node.insert(key.into(), targets[source].clone());
        }
    }
    Ok(())
}

/// Prepare either the session template or LMU's generated session preset.
pub fn patch_preset(
    preset: &mut Value,
    leaderboard: &Value,
    car: &Value,
    generated: bool,
    tire_warmers: bool,
) -> Result<(), &'static str> {
    if !preset.is_object() {
        return Err("Invalid session preset");
    }
    let tod = match leaderboard.get("tod") {
        None | Some(Value::Null) => 720,
        Some(value) => integer(value).ok_or("Invalid practice start time")?,
    };
    let weather = leaderboard
        .get("weather")
        .filter(|w| w.is_object())
        .cloned()
        .unwrap_or_else(|| json!({}));
    let classes = car.get("classes").and_then(Value::as_array);
    let allowed = classes
        .and_then(|c| c.get(if c.len() > 1 { 1 } else { 0 }))
        .and_then(Value::as_str)
        .unwrap_or("");
    let description = ["desc", "vehicle", "id"]
        .iter()
        .find_map(|key| car.get(key).filter(|v| truthy(v)).cloned())
        .unwrap_or_else(|| json!(""));
    if generated {
        preset["Grid"] = json!([]);
    }
    let player = object(preset, "Player");
    let driver = player.entry("DRIVER").or_insert_with(|| json!({}));
    if !driver.is_object() {
        *driver = json!({});
    }
    driver["Vehicle"] = description;
    let player = object(preset, "Player");
    let options = player.entry("Game Options").or_insert_with(|| json!({}));
    if !options.is_object() {
        *options = json!({});
    }
    let allowed_vehicles = object(options, "Allowed Vehicles");
    allowed_vehicles.insert(
        "Optional".into(),
        if allowed.is_empty() {
            json!([])
        } else {
            json!([allowed])
        },
    );
    allowed_vehicles.insert("Required".into(), json!([]));
    let options = object(preset.get_mut("Player").unwrap(), "Game Options");
    for (key, value) in [
        ("Opponents", json!(0)),
        ("Drivers Per Vehicle AI", json!(1)),
        ("Drivers Per Vehicle Player", json!(1)),
        ("Tire Warmers", json!(tire_warmers)),
        ("Limited Tire Rules Tires Available In Garage", json!(100)),
        ("practice length", json!(2880)),
        ("qualifying length", json!(20)),
        ("warmup length", json!(0)),
        ("Race Time", json!(2)),
        ("Race Length", json!(0)),
        ("Race Laps", json!(0)),
        ("Multi-session Results", json!(false)),
        ("Starting Pos", json!(0)),
    ] {
        options.insert(key.into(), value);
    }
    let race = object(preset.get_mut("Player").unwrap(), "Race Conditions");
    for (key, value) in [
        ("Practice1StartingTime", json!(tod)),
        ("Run Practice1", json!(true)),
        ("Run Practice2", json!(false)),
        ("Run Practice3", json!(false)),
        ("Run Practice4", json!(false)),
        ("Run Warmup", json!(false)),
        ("Num Qual Sessions", json!(0)),
        ("Num Race Sessions", json!(0)),
        ("PrivatePractice", json!(true)),
        ("Race Timer", json!(0)),
        ("QualifyingStartingTime", json!(-1)),
        ("RaceStartingTime", json!(-1)),
        ("WarmupStartingTime", json!(-1)),
        ("Weather", json!(4)),
        ("TimeScaledWeather", json!(true)),
        ("RealRoadTimeScalePractice", json!(1.0)),
        ("RealRoadTimeScaleQualifying", json!(1.0)),
        ("RealRoadTimeScaleRace", json!(1.0)),
    ] {
        race.insert(key.into(), value);
    }
    apply_weather(preset, &weather, tod)?;
    Ok(())
}

pub fn patch_save(save: &mut Value, leaderboard: &Value, car: &Value, tire_warmers: bool) -> Result<(), &'static str> {
    if !save.is_object() {
        return Err("Invalid generated save");
    }
    if let Some(preset) = save
        .get_mut("SessionPreset")
        .filter(|value| value.is_object())
    {
        patch_preset(preset, leaderboard, car, true, tire_warmers)?;
    }
    let start = match save.get("startET") {
        None | Some(Value::Null) => 0.0,
        Some(value) => number(value).ok_or("Invalid session start time")?,
    };
    save["aiVehicles"] = json!([]);
    save["maxLaps"] = json!(2147483647);
    save["endET"] = json!(start + 21600.0);
    save["allowedVehiclesFilter"] = json!({"Optional": ["*"], "Required": []});
    Ok(())
}
