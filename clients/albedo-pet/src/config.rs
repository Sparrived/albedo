use serde::{Deserialize, Serialize};
use std::fs;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct AppConfig {
    pub character_dir: String,
    pub server_ws_url: String,
    pub token: String,
    pub user_name: String,
    pub width: u32,
    pub height: u32,
    pub always_on_top: bool,
    pub dnd: bool,
    /// When true, omits WS_EX_TOOLWINDOW so OBS Window Capture (WGC) discovers this transparent window directly.
    pub obs_window_mode: bool,
    /// When true, hides the floating speech bubble (clean OBS capture mode).
    pub hide_bubble: bool,
    /// When true, renders the character via the GPU D3D11 3D 9-axis perspective subdivided mesh engine.
    pub perspective_9axis: bool,
    /// Multiplier for 9-axis perspective & 3D rotation amplitude (0.2..2.0, default 1.0).
    pub perspective_strength: f32,
    /// When true, listens to Windows system playback audio (WASAPI loopback) and grooves to the beat.
    pub music_rhythm: bool,
    /// Multiplier for music groove intensity (0.2..2.0, default 1.0).
    pub music_sensitivity: f32,
    /// Legacy alias kept for seamless migration from older `yuebai-pet` config.toml files.
    #[serde(default, skip_serializing)]
    pub web_dir: String,
}

impl Default for AppConfig {
    fn default() -> Self {
        Self {
            character_dir: String::new(),
            server_ws_url: String::new(),
            token: String::new(),
            user_name: String::new(),
            width: 260,
            height: 462,
            always_on_top: true,
            dnd: false,
            obs_window_mode: true,
            hide_bubble: false,
            perspective_9axis: true,
            perspective_strength: 1.0,
            music_rhythm: true,
            music_sensitivity: 1.0,
            web_dir: String::new(),
        }
    }
}

impl AppConfig {
    pub fn exe_dir() -> PathBuf {
        std::env::current_exe()
            .ok()
            .and_then(|p| p.parent().map(|d| d.to_path_buf()))
            .unwrap_or_else(|| PathBuf::from("."))
    }

    pub fn config_path() -> PathBuf {
        Self::exe_dir().join("config.toml")
    }

    pub fn load_or_create() -> Self {
        let path = Self::config_path();
        if !path.exists() {
            let sample = include_str!("../config.example.toml");
            let _ = fs::write(&path, sample);
        }
        let mut cfg = fs::read_to_string(&path)
            .ok()
            .and_then(|s| toml::from_str::<AppConfig>(&s).ok())
            .unwrap_or_default();

        if cfg.character_dir.trim().is_empty() && !cfg.web_dir.trim().is_empty() {
            cfg.character_dir = cfg.web_dir.clone();
        }

        // Generic env overrides (with legacy YUEBAI_* fallback for backward compatibility)
        for key in ["ALBEDO_PET_WS_URL", "YUEBAI_SERVER_WS_URL"] {
            if let Ok(v) = std::env::var(key) {
                if !v.trim().is_empty() {
                    cfg.server_ws_url = v.trim().to_string();
                    break;
                }
            }
        }
        for key in ["ALBEDO_PET_TOKEN", "YUEBAI_PET_TOKEN"] {
            if let Ok(v) = std::env::var(key) {
                if !v.trim().is_empty() {
                    cfg.token = v.trim().to_string();
                    break;
                }
            }
        }
        if let Ok(v) = std::env::var("ALBEDO_PET_CHARACTER_DIR") {
            if !v.trim().is_empty() {
                cfg.character_dir = v.trim().to_string();
            }
        }

        cfg.width = cfg.width.clamp(160, 1080);
        cfg.height = cfg.height.clamp(240, 1920);
        cfg.perspective_strength = cfg.perspective_strength.clamp(0.2, 2.0);
        cfg.music_sensitivity = cfg.music_sensitivity.clamp(0.2, 2.0);
        cfg
    }

    pub fn save(&self) {
        if let Ok(text) = toml::to_string_pretty(self) {
            let _ = fs::write(Self::config_path(), text);
        }
    }

    pub fn user_display_name(&self) -> &str {
        let t = self.user_name.trim();
        if t.is_empty() { "我" } else { t }
    }

    /// Resolve the active Character Pack directory containing `manifest.json` + `assets/`.
    pub fn resolve_character_dir(&self) -> PathBuf {
        let mut candidates: Vec<PathBuf> = Vec::new();
        let exe_dir = Self::exe_dir();

        if !self.character_dir.trim().is_empty() {
            let p = PathBuf::from(self.character_dir.trim());
            if p.is_absolute() {
                candidates.push(p);
            } else {
                candidates.push(exe_dir.join(&p));
                candidates.push(p);
            }
        }

        // Standard generic pack locations
        candidates.push(exe_dir.join("character"));
        if let Ok(entries) = fs::read_dir(exe_dir.join("characters")) {
            let mut dirs: Vec<PathBuf> = entries
                .flatten()
                .map(|e| e.path())
                .filter(|p| p.is_dir())
                .collect();
            dirs.sort();
            candidates.extend(dirs);
        }
        // Seamless backward compatibility with existing `./web` pack layout
        candidates.push(exe_dir.join("web"));
        candidates.push(exe_dir.join("../character"));
        candidates.push(exe_dir.join("../web"));
        candidates.push(PathBuf::from("character"));
        candidates.push(PathBuf::from("web"));

        for c in &candidates {
            if c.join("manifest.json").is_file() && c.join("assets").is_dir() {
                return c.clone();
            }
        }
        for c in &candidates {
            if c.join("manifest.json").is_file() {
                return c.clone();
            }
        }
        exe_dir.join("character")
    }

    pub fn resolve_assets_fallback(char_dir: &Path) -> Option<PathBuf> {
        if char_dir.join("assets").is_dir() {
            return None;
        }
        let sibling = Self::exe_dir().join("assets");
        if sibling.is_dir() {
            return Some(sibling);
        }
        None
    }
}
