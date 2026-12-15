//! Frame metadata and payload types shared across the pipeline.

use serde::{Deserialize, Serialize};

/// Pixel format of the raw frame payload.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum PixelFormat {
    BayerRG8,
    Mono8,
    RGB8,
    BGR8,
}

impl PixelFormat {
    pub fn bytes_per_pixel(&self) -> usize {
        match self {
            PixelFormat::BayerRG8 | PixelFormat::Mono8 => 1,
            PixelFormat::RGB8 | PixelFormat::BGR8 => 3,
        }
    }

    pub fn as_str(&self) -> &'static str {
        match self {
            PixelFormat::BayerRG8 => "BayerRG8",
            PixelFormat::Mono8 => "Mono8",
            PixelFormat::RGB8 => "RGB8",
            PixelFormat::BGR8 => "BGR8",
        }
    }
}

/// Frame metadata sent alongside every frame.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FrameMeta {
    /// Monotonic timestamp (nanoseconds since boot)
    pub monotonic_ns: u64,
    /// Wall-clock timestamp (nanoseconds since Unix epoch)
    pub wallclock_ns: u64,
    /// Camera serial number
    pub serial: String,
    /// Logical slot name (e.g. "front_mid")
    pub slot: String,
    /// Region of interest
    pub roi: [u32; 4], // x, y, width, height
    pub pixfmt: PixelFormat,
    pub exposure_us: f64,
    pub gain_db: f64,
    /// Frame sequence number (per camera)
    pub seq: u64,
}

/// A complete frame: metadata + raw payload.
#[derive(Debug, Clone)]
pub struct Frame {
    pub meta: FrameMeta,
    pub data: Vec<u8>,
}

impl Frame {
    pub fn new(meta: FrameMeta, data: Vec<u8>) -> Self {
        Self { meta, data }
    }

    /// Serialize for ZeroMQ transport: JSON header + raw payload.
    /// Wire format: [4-byte header length][JSON header][raw payload]
    pub fn to_wire(&self) -> Vec<u8> {
        let header = serde_json::to_vec(&self.meta).unwrap();
        let header_len = (header.len() as u32).to_le_bytes();
        let mut out = Vec::with_capacity(4 + header.len() + self.data.len());
        out.extend_from_slice(&header_len);
        out.extend_from_slice(&header);
        out.extend_from_slice(&self.data);
        out
    }

    /// Deserialize from ZeroMQ wire format.
    pub fn from_wire(buf: &[u8]) -> Result<Self, String> {
        if buf.len() < 4 {
            return Err("buffer too short for header length".into());
        }
        let header_len = u32::from_le_bytes([buf[0], buf[1], buf[2], buf[3]]) as usize;
        if buf.len() < 4 + header_len {
            return Err("buffer too short for header".into());
        }
        let meta: FrameMeta = serde_json::from_slice(&buf[4..4 + header_len])
            .map_err(|e| format!("header parse error: {e}"))?;
        let data = buf[4 + header_len..].to_vec();
        Ok(Self { meta, data })
    }
}
