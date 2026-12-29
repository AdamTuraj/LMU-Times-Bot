//! HTTP client for the existing Python backend.

use std::time::Duration;

use reqwest::{StatusCode, blocking::Client};
use serde_json::{Value, json};

#[derive(Debug, PartialEq)]
pub enum Response {
    Json(Value),
    NotFound,
    Forbidden,
    RoundChanged,
    UnexpectedStatus(u16),
}

#[derive(Debug, Clone)]
pub struct Backend {
    base_url: String,
    client: Client,
}

impl Backend {
    pub fn new(base_url: &str) -> Result<Self, reqwest::Error> {
        Ok(Self {
            base_url: base_url.trim_end_matches('/').to_owned(),
            client: Client::builder().timeout(Duration::from_secs(5)).build()?,
        })
    }

    fn url(&self, path: &str) -> String {
        format!("{}/{}", self.base_url, path.trim_start_matches('/'))
    }

    /// Preserve status distinctions required by the recording loop.
    fn decode(response: reqwest::blocking::Response) -> Result<Response, reqwest::Error> {
        match response.status() {
            StatusCode::NOT_FOUND => Ok(Response::NotFound),
            StatusCode::FORBIDDEN => Ok(Response::Forbidden),
            StatusCode::CONFLICT => Ok(Response::RoundChanged),
            StatusCode::OK => Ok(Response::Json(response.json()?)),
            status => Ok(Response::UnexpectedStatus(status.as_u16())),
        }
    }

    pub fn get(&self, path: &str, token: Option<&str>) -> Result<Response, reqwest::Error> {
        let mut request = self.client.get(self.url(path));
        if let Some(token) = token {
            request = request.bearer_auth(token);
        }
        Self::decode(request.send()?)
    }

    pub fn post(
        &self,
        path: &str,
        data: &Value,
        token: Option<&str>,
    ) -> Result<Response, reqwest::Error> {
        let mut request = self.client.post(self.url(path)).json(data);
        if let Some(token) = token {
            request = request.bearer_auth(token);
        }
        Self::decode(request.send()?)
    }

    pub fn submit_time(
        &self,
        token: &str,
        time_data: &Value,
        track: &str,
        car: &str,
        class: &str,
        driver_name: &str,
        event_id: Option<i64>,
        race_id: Option<i64>,
    ) -> Result<Response, reqwest::Error> {
        let endpoint = match event_id {
            Some(id) => format!("simgrid/{id}/submit"),
            None => format!("leaderboard/{track}/submit"),
        };
        self.post(
            &endpoint,
            &json!({"time_data": time_data, "car": car, "class": class,
                                    "driver_name": driver_name, "race_id": race_id}),
            Some(token),
        )
    }
}
