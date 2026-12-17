//! Camera configuration: logical slots mapped to physical devices.

use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::path::Path;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CameraSlot {
    /// Logical name, e.g. "front_left", "front_mid", "front_right"
    pub name: String,
    /// GigE Vision serial number (empty for sim)
    #[serde(default)]
    pub serial: String,
    /// User-configurable DeviceUserID
    #[serde(default)]
    pub user_id: String,
    /// Width of ROI
    #[serde(default = "default_width")]
    pub width: u32,
    /// Height of ROI
    #[serde(default = "default_height")]
    pub height: u32,
    /// Target FPS
    #[serde(default = "default_fps")]
    pub fps: f64,
    /// Exposure in microseconds
    #[serde(default = "default_exposure")]
    pub exposure_us: f64,
    /// Gain in dB
    #[serde(default = "default_gain")]
    pub gain_db: f64,
    /// Pixel format
    #[serde(default = "default_pixfmt")]
    pub pixfmt: String,
    /// Horizontal binning factor
    #[serde(default = "default_binning")]
    pub binning_h: u32,
    /// Vertical binning factor
    #[serde(default = "default_binning")]
    pub binning_v: u32,
    /// Skip manual device settings (use camera defaults)
    #[serde(default)]
    pub use_default_device_settings: bool,
    /// Auto exposure mode
    #[serde(default)]
    pub exposure_auto: bool,
    /// Auto exposure target (microseconds)
    #[serde(default = "default_exposure_target")]
    pub exposure_target: f64,
    /// Auto gain mode
    #[serde(default)]
    pub gain_auto: bool,
    /// Auto gain target (dB)
    #[serde(default = "default_gain_target")]
    pub gain_target: f64,
    /// Gamma correction value
    #[serde(default = "default_gamma")]
    pub gamma: f64,
    /// Whether this slot is enabled
    #[serde(default = "default_true")]
    pub enabled: bool,
}

fn default_width() -> u32 { 0 }  // 0 = camera default
fn default_height() -> u32 { 0 }  // 0 = camera default
fn default_fps() -> f64 { 10.0 }
fn default_exposure() -> f64 { 80_000.0 } // 80 ms
fn default_gain() -> f64 { 0.0 }
fn default_pixfmt() -> String { "BGR8".to_string() }
fn default_true() -> bool { true }
fn default_binning() -> u32 { 1 }
fn default_exposure_target() -> f64 { 187.0 }
fn default_gain_target() -> f64 { 1.0 }
fn default_gamma() -> f64 { 1.0 }

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Config {
    pub slots: Vec<CameraSlot>,
    /// NIC interface name for GigE (e.g. "enp4s0")
    #[serde(default)]
    pub nic: String,
    /// GigE packet size (jumbo frames)
    #[serde(default = "default_packet_size")]
    pub packet_size: u32,
    /// Ring buffer depth per camera
    #[serde(default = "default_ring_depth")]
    pub ring_depth: usize,
}

fn default_packet_size() -> u32 { 9014 }
fn default_ring_depth() -> usize { 8 }

impl Config {
    pub fn load(path: &str) -> anyhow::Result<Self> {
        let path = Path::new(path);
        if !path.exists() {
            // Return default config if file doesn't exist
            return Ok(Self::default());
        }
        let content = std::fs::read_to_string(path)?;
        let config: Config = toml::from_str(&content)?;
        Ok(config)
    }

    pub fn slot_map(&self) -> HashMap<String, &CameraSlot> {
        self.slots.iter().map(|s| (s.name.clone(), s)).collect()
    }
}

impl Default for Config {
    fn default() -> Self {
        Self {
            slots: vec![
                CameraSlot {
                    name: "front_left".into(), serial: String::new(), user_id: "FL".into(),
                    width: 0, height: 0, fps: 10.0, exposure_us: 80_000.0, gain_db: 0.0,
                    pixfmt: "BGR8".into(), binning_h: 1, binning_v: 1,
                    use_default_device_settings: false, exposure_auto: true, exposure_target: 187.0,
                    gain_auto: true, gain_target: 1.0, gamma: 1.0, enabled: true,
                },
                CameraSlot {
                    name: "front_mid".into(), serial: String::new(), user_id: "FM".into(),
                    width: 0, height: 0, fps: 10.0, exposure_us: 80_000.0, gain_db: 0.0,
                    pixfmt: "BGR8".into(), binning_h: 1, binning_v: 1,
                    use_default_device_settings: false, exposure_auto: true, exposure_target: 187.0,
                    gain_auto: true, gain_target: 1.0, gamma: 1.0, enabled: true,
                },
                CameraSlot {
                    name: "front_right".into(), serial: String::new(), user_id: "FR".into(),
                    width: 0, height: 0, fps: 10.0, exposure_us: 80_000.0, gain_db: 0.0,
                    pixfmt: "BGR8".into(), binning_h: 1, binning_v: 1,
                    use_default_device_settings: false, exposure_auto: true, exposure_target: 187.0,
                    gain_auto: true, gain_target: 1.0, gamma: 1.0, enabled: true,
                },
                CameraSlot {
                    name: "rear_left".into(), serial: String::new(), user_id: "RL".into(),
                    width: 0, height: 0, fps: 10.0, exposure_us: 80_000.0, gain_db: 0.0,
                    pixfmt: "BGR8".into(), binning_h: 1, binning_v: 1,
                    use_default_device_settings: false, exposure_auto: true, exposure_target: 187.0,
                    gain_auto: true, gain_target: 1.0, gamma: 1.0, enabled: false,
                },
                CameraSlot {
                    name: "rear_mid".into(), serial: String::new(), user_id: "RM".into(),
                    width: 0, height: 0, fps: 10.0, exposure_us: 80_000.0, gain_db: 0.0,
                    pixfmt: "BGR8".into(), binning_h: 1, binning_v: 1,
                    use_default_device_settings: false, exposure_auto: true, exposure_target: 187.0,
                    gain_auto: true, gain_target: 1.0, gamma: 1.0, enabled: false,
                },
                CameraSlot {
                    name: "rear_right".into(), serial: String::new(), user_id: "RR".into(),
                    width: 0, height: 0, fps: 10.0, exposure_us: 80_000.0, gain_db: 0.0,
                    pixfmt: "BGR8".into(), binning_h: 1, binning_v: 1,
                    use_default_device_settings: false, exposure_auto: true, exposure_target: 187.0,
                    gain_auto: true, gain_target: 1.0, gamma: 1.0, enabled: false,
                },
            ],
            nic: "enp4s0".into(),
            packet_size: 9014,
            ring_depth: 8,
        }
    }
}
