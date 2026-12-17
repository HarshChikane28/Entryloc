use std::net::{SocketAddr, TcpStream};
use std::process::{Child, Command};
use std::sync::Mutex;
use std::time::Duration;

use tauri::path::BaseDirectory;
use tauri::{Manager, RunEvent};

/// The engine started by this window, so it can be stopped when the app closes.
struct Engine(Mutex<Option<Child>>);

const ENGINE_PORT: u16 = 8765;

/// True if something already answers on the engine's port (an engine started by hand, or by another window).
fn engine_running() -> bool {
  let addr = SocketAddr::from(([127, 0, 0, 1], ENGINE_PORT));
  TcpStream::connect_timeout(&addr, Duration::from_millis(300)).is_ok()
}

/// Starts the bundled engine (entryloc-engine.exe) unless one is already running. Its data lives in
/// %LOCALAPPDATA%\Entryloc\data (or CA_AI_DATA_DIR if set); it only listens on 127.0.0.1.
fn start_engine(app: &tauri::App) -> Option<Child> {
  if engine_running() {
    log::info!("an engine is already running on port {ENGINE_PORT}; using it");
    return None;
  }
  let exe = app.path().resolve("engine/entryloc-engine/entryloc-engine.exe", BaseDirectory::Resource).ok()?;
  if !exe.exists() {
    log::warn!("bundled engine not found at {}; start it by hand", exe.display());
    return None;
  }
  let mut cmd = Command::new(&exe);
  // The engine stops by itself when this app goes away, even if the app is killed.
  cmd.env("ENTRYLOC_APP_PID", std::process::id().to_string());
  #[cfg(windows)]
  {
    use std::os::windows::process::CommandExt;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    cmd.creation_flags(CREATE_NO_WINDOW);
  }
  match cmd.spawn() {
    Ok(child) => Some(child),
    Err(e) => {
      log::error!("couldn't start the engine: {e}");
      None
    }
  }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
  let app = tauri::Builder::default()
    .plugin(tauri_plugin_notification::init())
    .setup(|app| {
      if cfg!(debug_assertions) {
        app.handle().plugin(
          tauri_plugin_log::Builder::default()
            .level(log::LevelFilter::Info)
            .build(),
        )?;
      }
      let child = start_engine(app);
      app.manage(Engine(Mutex::new(child)));
      Ok(())
    })
    .build(tauri::generate_context!())
    .expect("error while building tauri application");

  app.run(|handle, event| {
    if let RunEvent::Exit = event {
      if let Some(engine) = handle.try_state::<Engine>() {
        if let Some(mut child) = engine.0.lock().ok().and_then(|mut c| c.take()) {
          let _ = child.kill();
          let _ = child.wait();
        }
      }
    }
  });
}
