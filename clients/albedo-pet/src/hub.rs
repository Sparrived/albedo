use crate::config::AppConfig;
use crate::manifest::CharacterManifest;
use serde_json::{json, Value};
use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use tokio::sync::mpsc;

/// Lean in-process event hub between the outbound Albedo WebSocket client and the Win32 UI thread.
/// (No local HTTP/Web server needed — zero port binding, zero extra RAM!)
pub struct PetHub {
    pub config: Mutex<AppConfig>,
    pub ws_connected: AtomicBool,
    pub dnd: AtomicBool,
    pub character_hello: Value,
    state: Mutex<Value>,
    history: Mutex<VecDeque<Value>>,
    ws_out_tx: mpsc::UnboundedSender<Value>,
    ui_events: Mutex<VecDeque<Value>>,
}

impl PetHub {
    pub fn new(
        config: AppConfig,
        manifest: &CharacterManifest,
        ws_out_tx: mpsc::UnboundedSender<Value>,
    ) -> Arc<Self> {
        let init_dnd = config.dnd;
        let def = manifest.default_preset();
        let def_hair = def.map(|p| p.hair.clone()).filter(|s| !s.is_empty()).unwrap_or_else(|| "default".into());
        let def_outfit = def.map(|p| p.outfit.clone()).filter(|s| !s.is_empty()).unwrap_or_else(|| "default".into());
        let def_mood = manifest.meta.moods.first().map(|m| m.id.clone()).unwrap_or_else(|| "happy".into());

        let presets: Vec<Value> = manifest
            .meta
            .presets
            .iter()
            .map(|p| json!({ "id": p.id, "label": p.label, "hair": p.hair, "outfit": p.outfit }))
            .collect();
        let moods: Vec<String> = manifest.meta.moods.iter().map(|m| m.id.clone()).collect();

        let character_hello = json!({
            "id": manifest.meta.id,
            "name": manifest.meta.name,
            "presets": presets,
            "moods": moods,
            "features": {
                "ears": manifest.meta.features.ears,
                "tail": manifest.meta.features.tail,
                "acc": manifest.meta.features.acc,
            }
        });

        let init_state = json!({
            "preset": def.map(|p| p.id.as_str()).unwrap_or("default"),
            "hair": def_hair,
            "outfit": def_outfit,
            "acc": manifest.meta.features.acc,
            "ears": manifest.meta.features.ears,
            "tail": manifest.meta.features.tail,
            "mood": def_mood,
            "cam": "full",
            "zoom": 1.0,
        });

        Arc::new(Self {
            config: Mutex::new(config),
            ws_connected: AtomicBool::new(false),
            dnd: AtomicBool::new(init_dnd),
            character_hello,
            state: Mutex::new(init_state),
            history: Mutex::new(VecDeque::with_capacity(40)),
            ws_out_tx,
            ui_events: Mutex::new(VecDeque::with_capacity(64)),
        })
    }

    pub fn server_ws_url(&self) -> String {
        self.config.lock().map(|c| c.server_ws_url.trim().to_string()).unwrap_or_default()
    }

    pub fn token(&self) -> String {
        self.config.lock().map(|c| c.token.trim().to_string()).unwrap_or_default()
    }

    pub fn user_display_name(&self) -> String {
        self.config.lock().map(|c| c.user_display_name().to_string()).unwrap_or_else(|_| "我".into())
    }

    pub fn push_ui_event(&self, payload: &Value) {
        if let Ok(mut q) = self.ui_events.lock() {
            if q.len() >= 128 {
                q.pop_front();
            }
            q.push_back(payload.clone());
        }
    }

    pub fn drain_ui_events(&self) -> Vec<Value> {
        if let Ok(mut q) = self.ui_events.lock() {
            q.drain(..).collect()
        } else {
            Vec::new()
        }
    }

    pub fn current_state(&self) -> Value {
        self.state.lock().map(|g| g.clone()).unwrap_or_else(|_| json!({}))
    }

    pub fn merge_state_patch(&self, patch: &Value) -> Value {
        let mut guard = self.state.lock().unwrap();
        if let (Some(dst), Some(src)) = (guard.as_object_mut(), patch.as_object()) {
            for (k, v) in src {
                dst.insert(k.clone(), v.clone());
            }
        }
        guard.clone()
    }

    pub fn push_history(&self, entry: Value) {
        let mut h = self.history.lock().unwrap();
        if let Some(id) = entry.get("id").and_then(|v| v.as_str()) {
            if h.iter().any(|x| x.get("id").and_then(|v| v.as_str()) == Some(id)) {
                return;
            }
        }
        if h.len() >= 40 {
            h.pop_front();
        }
        h.push_back(entry);
    }

    pub fn set_history(&self, items: Vec<Value>) {
        let mut h = self.history.lock().unwrap();
        h.clear();
        for item in items.into_iter().rev().take(40).collect::<Vec<_>>().into_iter().rev() {
            h.push_back(item);
        }
    }

    pub fn snapshot_history(&self) -> Vec<Value> {
        self.history.lock().map(|g| g.iter().cloned().collect()).unwrap_or_default()
    }

    pub fn send_to_server(&self, msg: Value) {
        let _ = self.ws_out_tx.send(msg);
    }

    pub fn apply_local_state_patch(&self, patch: Value) -> Value {
        let merged = self.merge_state_patch(&patch);
        self.send_to_server(json!({
            "type": "state_update",
            "dnd": self.dnd.load(Ordering::Relaxed),
            "state": merged,
        }));
        merged
    }

    pub fn send_user_chat_local(&self, text: &str) -> Result<(), String> {
        let trimmed = text.trim();
        if trimmed.is_empty() {
            return Err("消息不能为空".into());
        }
        if !self.ws_connected.load(Ordering::Relaxed) {
            return Err("未连接到 Albedo 服务器，请在 config.toml 配置 server_ws_url 与 token".into());
        }
        let now_ms = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_millis() as u64)
            .unwrap_or(0);
        let id = format!("local_{}", now_ms);
        let entry = json!({
            "id": id,
            "role": "user",
            "text": trimmed,
            "ts": now_ms,
        });
        self.push_history(entry);
        self.send_to_server(json!({
            "type": "user_chat",
            "id": id,
            "text": trimmed,
            "user_name": self.user_display_name(),
        }));
        Ok(())
    }

    pub fn send_interact_local(&self, action: &str) {
        if self.ws_connected.load(Ordering::Relaxed) {
            self.send_to_server(json!({
                "type": "user_interact",
                "action": action,
                "notify_ai": true,
            }));
        }
    }

    pub fn toggle_dnd(&self) -> bool {
        let next = !self.dnd.load(Ordering::Relaxed);
        self.dnd.store(next, Ordering::Relaxed);
        if let Ok(mut cfg) = self.config.lock() {
            cfg.dnd = next;
            cfg.save();
        }
        self.send_to_server(json!({
            "type": "state_update",
            "dnd": next,
            "state": self.current_state(),
        }));
        next
    }

    pub fn save_ui_prefs(
        &self,
        always_on_top: bool,
        obs_window_mode: bool,
        hide_bubble: bool,
        perspective_9axis: bool,
        music_rhythm: bool,
    ) {
        if let Ok(mut cfg) = self.config.lock() {
            cfg.always_on_top = always_on_top;
            cfg.obs_window_mode = obs_window_mode;
            cfg.hide_bubble = hide_bubble;
            cfg.perspective_9axis = perspective_9axis;
            cfg.music_rhythm = music_rhythm;
            cfg.save();
        }
    }
}
