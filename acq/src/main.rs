//! Lucid Triton camera acquisition service.
//!
//! Supports two backends:
//! - `sim`: synthetic frame generator (no hardware required)
//! - `aravis`: GigE Vision via Aravis (requires libaravis + hardware)
//!
//! Frames are published on ZeroMQ PUB sockets (one per camera slot)
//! and a control API is exposed on a REP socket.

use anyhow::Result;
use clap::Parser;
use std::sync::Arc;
use tracing::{info, warn};

mod backend;
mod config;
mod frame;
mod publisher;
mod server;
mod sim;

use config::Config;

#[derive(Parser, Debug)]
#[command(name = "acq", about = "Lucid Triton acquisition service")]
struct Cli {
    /// Path to cameras.toml config
    #[arg(short, long, default_value = "config/cameras.toml")]
    config: String,

    /// Run in simulation mode (no hardware)
    #[arg(long, default_value_t = false)]
    sim: bool,

    /// Number of simulated cameras (sim mode)
    #[arg(long, default_value_t = 3)]
    sim_cameras: usize,

    /// ZeroMQ endpoint prefix for PUB sockets
    #[arg(long, default_value = "ipc:///tmp/cam")]
    pub_endpoint: String,

    /// ZeroMQ endpoint for control REP socket
    #[arg(long, default_value = "tcp://127.0.0.1:5555")]
    ctrl_endpoint: String,
}

#[tokio::main]
async fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "acq=info".into()),
        )
        .init();

    let cli = Cli::parse();
    info!("Starting acq service (sim={})", cli.sim);

    let config = Config::load(&cli.config)?;
    info!("Loaded config: {} camera slots defined", config.slots.len());

    let backend: Arc<dyn backend::CameraBackend> = if cli.sim {
        info!("Using SIM backend with {} cameras", cli.sim_cameras);
        Arc::new(sim::SimBackend::new(cli.sim_cameras))
    } else {
        #[cfg(feature = "aravis")]
        {
            Arc::new(backend::aravis::AravisBackend::new())
        }
        #[cfg(not(feature = "aravis"))]
        {
            warn!("Aravis feature not enabled; falling back to SIM mode");
            Arc::new(sim::SimBackend::new(cli.sim_cameras))
        }
    };

    let server = server::AcqServer::new(config, backend, cli.pub_endpoint, cli.ctrl_endpoint).await?;
    server.run().await
}
