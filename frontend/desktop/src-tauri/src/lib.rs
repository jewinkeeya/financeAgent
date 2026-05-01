use tauri::{LogicalSize, Manager};

const MAX_WINDOW_WIDTH: u32 = 1920;
const MAX_WINDOW_HEIGHT: u32 = 1080;
const MIN_WINDOW_WIDTH: u32 = 1024;
const MIN_WINDOW_HEIGHT: u32 = 720;

#[derive(Debug, PartialEq, Eq)]
struct WindowDimensions {
  width: u32,
  height: u32,
}

fn desktop_window_size_for_monitor(logical_width: f64, logical_height: f64) -> WindowDimensions {
  WindowDimensions {
    width: capped_window_dimension(logical_width, MAX_WINDOW_WIDTH),
    height: capped_window_dimension(logical_height, MAX_WINDOW_HEIGHT),
  }
}

fn desktop_min_window_size_for_monitor(logical_width: f64, logical_height: f64) -> WindowDimensions {
  WindowDimensions {
    width: (MIN_WINDOW_WIDTH as f64)
      .min(normalize_dimension(logical_width, MIN_WINDOW_WIDTH))
      .round() as u32,
    height: (MIN_WINDOW_HEIGHT as f64)
      .min(normalize_dimension(logical_height, MIN_WINDOW_HEIGHT))
      .round() as u32,
  }
}

fn capped_window_dimension(available: f64, cap: u32) -> u32 {
  normalize_dimension(available, cap).min(cap as f64).round() as u32
}

fn normalize_dimension(value: f64, fallback: u32) -> f64 {
  if value.is_finite() && value > 0.0 {
    value
  } else {
    fallback as f64
  }
}

fn configure_main_window(app: &tauri::App) -> tauri::Result<()> {
  if let Some(window) = app.get_webview_window("main") {
    if let Some(monitor) = window.primary_monitor()? {
      let scale_factor = monitor.scale_factor().max(1.0);
      let work_area = monitor.work_area();
      let logical_width = work_area.size.width as f64 / scale_factor;
      let logical_height = work_area.size.height as f64 / scale_factor;
      let min_size = desktop_min_window_size_for_monitor(logical_width, logical_height);
      let size = desktop_window_size_for_monitor(logical_width, logical_height);

      window.set_min_size(Some(LogicalSize::new(
        min_size.width as f64,
        min_size.height as f64,
      )))?;
      window.set_size(LogicalSize::new(size.width as f64, size.height as f64))?;
    }

    window.center()?;
  }

  Ok(())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
  tauri::Builder::default()
    .setup(|app| {
      if cfg!(debug_assertions) {
        app.handle().plugin(
          tauri_plugin_log::Builder::default()
            .level(log::LevelFilter::Info)
            .build(),
        )?;
      }
      configure_main_window(app)?;
      Ok(())
    })
    .run(tauri::generate_context!())
    .expect("error while running tauri application");
}

#[cfg(test)]
mod tests {
  use super::*;

  #[test]
  fn uses_screen_size_when_it_is_below_desktop_cap() {
    let size = desktop_window_size_for_monitor(1512.0, 945.0);

    assert_eq!(size.width, 1512);
    assert_eq!(size.height, 945);
  }

  #[test]
  fn caps_large_displays_to_1920_by_1080() {
    let size = desktop_window_size_for_monitor(3840.0, 2160.0);

    assert_eq!(size.width, 1920);
    assert_eq!(size.height, 1080);
  }

  #[test]
  fn caps_only_the_dimension_that_exceeds_the_limit() {
    let size = desktop_window_size_for_monitor(1920.0, 1280.0);

    assert_eq!(size.width, 1920);
    assert_eq!(size.height, 1080);
  }
}
