//! Main acquisition server — orchestrates backends, publishers, and control API.

use anyhow::Result;
use std::sync::Arc;
use tokio::sync::mpsc;
use tracing::{error, info, warn};

use crate::backend::{CamStats, CameraBackend};
use crate::config::Config;
use crate::frame::Frame;
use crate::publisher::FramePublisher;

pub struct AcqServer {
    config: Config,
    backend: Arc<dyn CameraBackend>,
    publisher: FramePublisher,
    ctrl_endpoint: String,
    handles: Arc<tokio::sync::Mutex<Vec<Arc<tokio::task::JoinHandle<()>>>>>,
}

impl AcqServer {
    pub async fn new(
        config: Config,
        backend: Arc<dyn CameraBackend>,
        pub_endpoint: String,
        ctrl_endpoint: String,
    ) -> Result<Self> {
        let publisher = FramePublisher::new(&pub_endpoint)?;
        Ok(Self {
            config,
            backend,
            publisher,
            ctrl_endpoint,
            handles: Arc::new(tokio::sync::Mutex::new(Vec::new())),
        })
    }

    pub async fn run(&self) -> Result<()> {
        info!("AcqServer starting...");

        // Discover cameras
        let discovered = self.backend.discover().await?;
        info!("Discovered {} cameras: {:?}", discovered.len(), discovered);

        // Start camera workers for enabled slots
        for slot_cfg in &self.config.slots {
            if !slot_cfg.enabled {
                info!("Slot {} disabled, skipping", slot_cfg.name);
                continue;
            }

            let (tx, mut rx) = mpsc::channel::<Frame>(8);
            let slot_name = slot_cfg.name.clone();
            let serial = if slot_cfg.serial.is_empty() {
                format!("SIM-{}", slot_cfg.name.to_uppercase())
            } else {
                slot_cfg.serial.clone()
            };

            let handle = self
                .backend
                .start_camera(
                    slot_name.clone(),
                    serial,
                    slot_cfg.width,
                    slot_cfg.height,
                    slot_cfg.fps,
                    slot_cfg.exposure_us,
                    slot_cfg.gain_db,
                    slot_cfg.pixfmt.clone(),
                    tx,
                )
                .await?;

            self.handles.lock().await.push(handle);

            // Spawn publisher task for this camera
            let publisher = unsafe {
                // SAFETY: FramePublisher is Sync via Mutex; we share a reference
                // In production, use Arc<FramePublisher>
                &*(&self.publisher as *const FramePublisher)
            };
            let slot_for_pub = slot_name.clone();
            tokio::spawn(async move {
                while let Some(frame) = rx.recv().await {
                    if let Err(e) = publisher.publish(&slot_for_pub, &frame) {
                        warn!("Publish error on {slot_for_pub}: {e}");
                    }
                }
            });
        }

        // Control API (ZeroMQ REP)
        let ctrl_endpoint = self.ctrl_endpoint.clone();
        let backend = self.backend.clone();
        tokio::spawn(async move {
            if let Err(e) = Self::run_control_api(&ctrl_endpoint, backend).await {
                error!("Control API error: {e}");
            }
        });

        // Stats reporting loop
        let backend = self.backend.clone();
        tokio::spawn(async move {
            let mut interval = tokio::time::interval(std::time::Duration::from_secs(2));
            loop {
                interval.tick().await;
                let stats = backend.stats().await;
                for s in &stats {
                    info!(
                        "CAM {} | fps={:.1} | captured={} | dropped={} | online={}",
                        s.slot, s.fps, s.frames_captured, s.frames_dropped, s.online
                    );
                }
            }
        });

        info!("AcqServer running. Press Ctrl+C to stop.");
        tokio::signal::ctrl_c().await?;
        info!("Shutting down...");

        // Stop all cameras
        for slot_cfg in &self.config.slots {
            if slot_cfg.enabled {
                let _ = self.backend.stop_camera(&slot_cfg.name).await;
            }
        }

        Ok(())
    }

    async fn run_control_api(endpoint: &str, backend: Arc<dyn CameraBackend>) -> Result<()> {
        let ctx = zmq::Context::new();
        let sock = ctx.socket(zmq::REP)?;
        sock.bind(endpoint)?;
        info!("Control API listening on {endpoint}");

        loop {
            let msg = sock.recv_bytes(0)?;
            let request = String::from_utf8_lossy(&msg).to_string();
            let response = match serde_json::from_str::<serde_json::Value>(&request) {
                Ok(cmd) => {
                    let op = cmd["op"].as_str().unwrap_or("");
                    match op {
                        "stats" => {
                            let stats = backend.stats().await;
                            serde_json::to_string(&stats).unwrap()
                        }
                        "set_exposure" => {
                            let slot = cmd["slot"].as_str().unwrap_or("");
                            let val = cmd["value"].as_f64().unwrap_or(0.0);
                            match backend.set_exposure(slot, val).await {
                                Ok(_) => r#"{"ok":true}"#.to_string(),
                                Err(e) => format!(r#"{{"ok":false,"error":"{e}"}}"#),
                            }
                        }
                        "set_gain" => {
                            let slot = cmd["slot"].as_str().unwrap_or("");
                            let val = cmd["value"].as_f64().unwrap_or(0.0);
                            match backend.set_gain(slot, val).await {
                                Ok(_) => r#"{"ok":true}"#.to_string(),
                                Err(e) => format!(r#"{{"ok":false,"error":"{e}"}}"#),
                            }
                        }
                        "list" => {
                            let discovered = backend.discover().await.unwrap_or_default();
                            serde_json::to_string(&discovered).unwrap()
                        }
                        _ => r#"{"ok":false,"error":"unknown op"}"#.to_string(),
                    }
                }
                Err(_) => r#"{"ok":false,"error":"invalid json"}"#.to_string(),
            };
            sock.send(response.into_bytes(), 0)?;
        }
    }
}
