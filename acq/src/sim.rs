//! Synthetic camera backend — generates test patterns without hardware.

use anyhow::Result;
use async_trait::async_trait;
use parking_lot::Mutex;
use std::collections::HashMap;
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::sync::mpsc::Sender;
use tracing::{debug, info};

use crate::backend::{CamStats, CameraBackend};
use crate::frame::{Frame, FrameMeta, PixelFormat};

struct SimCamState {
    running: bool,
    exposure_us: f64,
    gain_db: f64,
    frames_captured: u64,
    frames_dropped: u64,
    start_time: Instant,
}

pub struct SimBackend {
    cams: Mutex<HashMap<String, Arc<Mutex<SimCamState>>>>,
}

impl SimBackend {
    pub fn new(_num_cameras: usize) -> Self {
        Self {
            cams: Mutex::new(HashMap::new()),
        }
    }

    /// Generate a synthetic BayerRG8 test pattern frame.
    fn generate_frame(
        slot: &str,
        serial: &str,
        width: u32,
        height: u32,
        seq: u64,
        exposure_us: f64,
        gain_db: f64,
    ) -> Frame {
        let mut data = vec![0u8; (width * height) as usize];
        let t = seq as f64 * 0.1; // animated pattern

        for y in 0..height {
            for x in 0..width {
                let idx = (y * width + x) as usize;
                // Moving gradient + checkerboard + slot-specific color tint
                let base = ((x as f64 * 0.5 + y as f64 * 0.3 + t * 50.0) % 256.0) as u8;
                let checker = if (x / 32 + y / 32) % 2 == 0 { 30 } else { 0 };
                let slot_hash = slot.bytes().map(|b| b as u32).sum::<u32>() % 64;
                data[idx] = base.wrapping_add(checker).wrapping_add(slot_hash as u8);
            }
        }

        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap();
        let meta = FrameMeta {
            monotonic_ns: now.as_nanos() as u64, // simplified
            wallclock_ns: now.as_nanos() as u64,
            serial: serial.to_string(),
            slot: slot.to_string(),
            roi: [0, 0, width, height],
            pixfmt: PixelFormat::BayerRG8,
            exposure_us,
            gain_db,
            seq,
        };
        Frame { meta, data }
    }
}

#[async_trait]
impl CameraBackend for SimBackend {
    async fn discover(&self) -> Result<Vec<(String, String)>> {
        Ok(vec![
            ("SIM001".into(), "FL".into()),
            ("SIM002".into(), "FM".into()),
            ("SIM003".into(), "FR".into()),
        ])
    }

    async fn start_camera(
        &self,
        slot: String,
        serial: String,
        width: u32,
        height: u32,
        fps: f64,
        exposure_us: f64,
        gain_db: f64,
        _pixfmt: String,
        frame_tx: Sender<Frame>,
    ) -> Result<Arc<tokio::task::JoinHandle<()>>> {
        let state = Arc::new(Mutex::new(SimCamState {
            running: true,
            exposure_us,
            gain_db,
            frames_captured: 0,
            frames_dropped: 0,
            start_time: Instant::now(),
        }));
        self.cams.lock().insert(slot.clone(), state.clone());

        info!("Sim camera started: slot={slot} serial={serial} {width}x{height}@{fps}fps");

        let handle = tokio::spawn(async move {
            let frame_duration = Duration::from_secs_f64(1.0 / fps);
            let mut seq: u64 = 0;
            let mut last = Instant::now();

            loop {
                let now = Instant::now();
                let elapsed = now.duration_since(last);
                if elapsed < frame_duration {
                    tokio::time::sleep(frame_duration - elapsed).await;
                    last = Instant::now();
                } else {
                    last = now;
                }

                {
                    let s = state.lock();
                    if !s.running {
                        debug!("Sim camera {slot} stopped");
                        break;
                    }
                }

                let frame = Self::generate_frame(&slot, &serial, width, height, seq, exposure_us, gain_db);

                if frame_tx.send(frame).await.is_err() {
                    // Receiver dropped — count as dropped frame
                    let mut s = state.lock();
                    s.frames_dropped += 1;
                    continue;
                }

                {
                    let mut s = state.lock();
                    s.frames_captured += 1;
                }
                seq += 1;
            }
        });

        Ok(Arc::new(handle))
    }

    async fn stop_camera(&self, slot: &str) -> Result<()> {
        if let Some(state) = self.cams.lock().get(slot) {
            state.lock().running = false;
            info!("Sim camera stopped: {slot}");
        }
        Ok(())
    }

    async fn stats(&self) -> Vec<CamStats> {
        let cams = self.cams.lock();
        cams.iter()
            .map(|(slot, state)| {
                let s = state.lock();
                let elapsed = s.start_time.elapsed().as_secs_f64();
                let fps = if elapsed > 0.0 {
                    s.frames_captured as f64 / elapsed
                } else {
                    0.0
                };
                CamStats {
                    slot: slot.clone(),
                    serial: format!("SIM-{slot}"),
                    fps,
                    frames_captured: s.frames_captured,
                    frames_dropped: s.frames_dropped,
                    cpu_pct: 0.0, // sim uses minimal CPU
                    online: s.running,
                }
            })
            .collect()
    }

    async fn set_exposure(&self, slot: &str, exposure_us: f64) -> Result<()> {
        if let Some(state) = self.cams.lock().get(slot) {
            state.lock().exposure_us = exposure_us;
        }
        Ok(())
    }

    async fn set_gain(&self, slot: &str, gain_db: f64) -> Result<()> {
        if let Some(state) = self.cams.lock().get(slot) {
            state.lock().gain_db = gain_db;
        }
        Ok(())
    }
}
