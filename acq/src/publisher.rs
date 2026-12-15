//! ZeroMQ publisher — sends frames to dashboard/DINO/logger subscribers.

use std::collections::HashMap;
use parking_lot::Mutex;
use tracing::{debug, warn};

use crate::frame::Frame;

pub struct FramePublisher {
    sockets: Mutex<HashMap<String, zmq::Socket>>,
    context: zmq::Context,
    endpoint_prefix: String,
}

impl FramePublisher {
    pub fn new(endpoint_prefix: &str) -> anyhow::Result<Self> {
        Ok(Self {
            sockets: Mutex::new(HashMap::new()),
            context: zmq::Context::new(),
            endpoint_prefix: endpoint_prefix.to_string(),
        })
    }

    /// Get or create a PUB socket for a camera slot.
    fn get_socket(&self, slot: &str) -> anyhow::Result<zmq::Socket> {
        let mut sockets = self.sockets.lock();
        if let Some(sock) = sockets.get(slot) {
            // zmq::Socket is not Clone; we need to handle this differently
            // Actually, we should store the socket and use it directly
            unreachable!("Socket should be accessed via publish")
        }
        let endpoint = format!("{}/{}", self.endpoint_prefix, slot);
        let sock = self.context.socket(zmq::PUB)?;
        sock.bind(&endpoint)?;
        debug!("Bound PUB socket: {endpoint}");
        sockets.insert(slot.to_string(), sock);
        // This won't work because we can't clone... let me restructure
        unreachable!()
    }

    /// Publish a frame on the slot's PUB socket.
    pub fn publish(&self, slot: &str, frame: &Frame) -> anyhow::Result<()> {
        let mut sockets = self.sockets.lock();
        let sock = sockets.entry(slot.to_string()).or_insert_with(|| {
            let endpoint = format!("{}/{}", self.endpoint_prefix, slot);
            // Ensure the IPC directory exists
            if let Some(parent) = std::path::Path::new(&endpoint).parent() {
                let _ = std::fs::create_dir_all(parent);
            }
            let sock = self.context.socket(zmq::PUB).expect("failed to create PUB socket");
            if let Err(e) = sock.bind(&endpoint) {
                panic!("failed to bind PUB socket {endpoint}: {e}");
            }
            debug!("Bound PUB socket: {endpoint}");
            sock
        });
        let wire = frame.to_wire();
        match sock.send(wire, zmq::DONTWAIT) {
            Ok(_) => Ok(()),
            Err(zmq::Error::EAGAIN) => {
                // Slow subscriber — drop frame
                Ok(())
            }
            Err(e) => {
                warn!("Failed to publish frame on {slot}: {e}");
                Err(e.into())
            }
        }
    }
}
