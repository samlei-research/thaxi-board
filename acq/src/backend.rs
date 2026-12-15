//! Camera backend trait — abstracts sim vs Aravis hardware.

use anyhow::Result;
use async_trait::async_trait;
use std::sync::Arc;

use crate::frame::Frame;

/// Statistics reported by each camera worker.
#[derive(Debug, Clone, serde::Serialize)]
pub struct CamStats {
    pub slot: String,
    pub serial: String,
    pub fps: f64,
    pub frames_captured: u64,
    pub frames_dropped: u64,
    pub cpu_pct: f64,
    pub online: bool,
}

/// A camera backend discovers cameras and produces frames.
#[async_trait]
pub trait CameraBackend: Send + Sync {
    /// Discover available cameras. Returns list of (serial, user_id) pairs.
    async fn discover(&self) -> Result<Vec<(String, String)>>;

    /// Start a worker for a given slot. Frames are sent via the callback.
    async fn start_camera(
        &self,
        slot: String,
        serial: String,
        width: u32,
        height: u32,
        fps: f64,
        exposure_us: f64,
        gain_db: f64,
        pixfmt: String,
        frame_tx: tokio::sync::mpsc::Sender<Frame>,
    ) -> Result<Arc<tokio::task::JoinHandle<()>>>;

    /// Stop a camera worker.
    async fn stop_camera(&self, slot: &str) -> Result<()>;

    /// Get stats for all running cameras.
    async fn stats(&self) -> Vec<CamStats>;

    /// Set exposure for a running camera.
    async fn set_exposure(&self, slot: &str, exposure_us: f64) -> Result<()>;

    /// Set gain for a running camera.
    async fn set_gain(&self, slot: &str, gain_db: f64) -> Result<()>;
}
