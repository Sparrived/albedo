use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::path::Path;

#[derive(Debug, Clone, Deserialize)]
pub struct CharacterManifest {
    #[serde(default)]
    pub meta: CharacterMeta,
    pub canvas: CanvasSize,
    #[serde(rename = "neckPivot")]
    pub neck_pivot: Pivot,
    #[serde(rename = "waistPivot")]
    pub waist_pivot: Pivot,
    pub layers: Vec<LayerDef>,
    #[serde(rename = "proSprites", default)]
    pub pro_sprites: HashMap<String, LayerDef>,
    #[serde(rename = "rig3d", default)]
    pub rig_3d: Rig3DConfig,
}

/// Optional generic 3D 9-axis perspective calibration in `manifest.json`.
/// Any omitted field is automatically derived from `head_base`, `neckPivot`, `waistPivot`, and `canvas`.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct Rig3DConfig {
    pub enabled: bool,
    #[serde(rename = "yawDeg")]
    pub yaw_deg: f32,
    #[serde(rename = "pitchDownDeg")]
    pub pitch_down_deg: f32,
    #[serde(rename = "pitchUpDeg")]
    pub pitch_up_deg: f32,
    #[serde(rename = "rollDeg")]
    pub roll_deg: f32,
    #[serde(rename = "bodyYawDeg")]
    pub body_yaw_deg: f32,
    #[serde(rename = "bodyPitchDeg")]
    pub body_pitch_deg: f32,
    #[serde(rename = "bodyRollDeg")]
    pub body_roll_deg: f32,
    /// Wide-angle perspective intensity (1.0 = classic Live2D 9-axis ~38° frustum).
    #[serde(rename = "perspectiveFov")]
    pub perspective_fov: f32,
    /// Head ellipsoid Z depth ratio relative to head half-width.
    #[serde(rename = "headDepthRatio")]
    pub head_depth_ratio: f32,
    /// Subtle 3/4 cheek/temple & pitch chin-taper contour sculpting strength (0.0..2.0).
    #[serde(rename = "cheekSculpt")]
    pub cheek_sculpt: f32,
    #[serde(rename = "headCenter")]
    pub head_center: Option<Pivot>,
    #[serde(rename = "headRadius")]
    pub head_radius: Option<Pivot>,
}

impl Default for Rig3DConfig {
    fn default() -> Self {
        Self {
            enabled: true,
            yaw_deg: 28.0,
            pitch_down_deg: 25.0,
            pitch_up_deg: 21.0,
            roll_deg: 13.0,
            body_yaw_deg: 14.0,
            body_pitch_deg: 10.0,
            body_roll_deg: 5.0,
            perspective_fov: 1.0,
            head_depth_ratio: 0.96,
            cheek_sculpt: 1.0,
            head_center: None,
            head_radius: None,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct CharacterMeta {
    pub id: String,
    pub name: String,
    #[serde(rename = "eyeAnchor")]
    pub eye_anchor: Option<Pivot>,
    pub hitboxes: CharacterHitboxes,
    pub presets: Vec<PresetDef>,
    pub moods: Vec<MoodDef>,
    pub features: CharacterFeatures,
}

impl Default for CharacterMeta {
    fn default() -> Self {
        Self {
            id: "pet".into(),
            name: "桌宠".into(),
            eye_anchor: None,
            hitboxes: CharacterHitboxes::default(),
            presets: Vec::new(),
            moods: default_moods(),
            features: CharacterFeatures::default(),
        }
    }
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct CharacterHitboxes {
    #[serde(rename = "earL")]
    pub ear_l: Option<HitBox>,
    #[serde(rename = "earR")]
    pub ear_r: Option<HitBox>,
    pub head: Option<HitBox>,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize)]
pub struct HitBox {
    pub x0: f32,
    pub y0: f32,
    pub x1: f32,
    pub y1: f32,
    #[serde(rename = "particleX", default)]
    pub particle_x: f32,
    #[serde(rename = "particleY", default)]
    pub particle_y: f32,
}

impl HitBox {
    #[inline]
    pub fn contains(&self, x: f32, y: f32) -> bool {
        x >= self.x0 && x <= self.x1 && y >= self.y0 && y <= self.y1
    }

    #[inline]
    pub fn effect_pos(&self) -> (f32, f32) {
        let px = if self.particle_x > 0.0 { self.particle_x } else { (self.x0 + self.x1) * 0.5 };
        let py = if self.particle_y > 0.0 { self.particle_y } else { (self.y0 + self.y1) * 0.45 };
        (px, py)
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PresetDef {
    pub id: String,
    pub label: String,
    #[serde(default)]
    pub hair: String,
    #[serde(default)]
    pub outfit: String,
    /// Optional prefix for proSprites bang/ahoge assets (e.g. "g" -> g_bang_L/C/R, g_ahoge).
    #[serde(rename = "proPrefix", default)]
    pub pro_prefix: String,
    /// Explicit layer groups active in this preset. If empty, falls back to `<hair>_*` / `<outfit>_*` convention.
    #[serde(default)]
    pub groups: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MoodDef {
    pub id: String,
    pub label: String,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize)]
#[serde(default)]
pub struct CharacterFeatures {
    pub ears: bool,
    pub tail: bool,
    pub acc: bool,
}

impl Default for CharacterFeatures {
    fn default() -> Self {
        Self { ears: true, tail: true, acc: true }
    }
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize)]
pub struct CanvasSize {
    pub width: f32,
    pub height: f32,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize)]
pub struct Pivot {
    pub x: f32,
    pub y: f32,
}

#[derive(Debug, Clone, Deserialize)]
pub struct LayerDef {
    pub id: String,
    pub file: String,
    pub group: String,
    pub role: String,
    pub x: f32,
    pub y: f32,
    pub w: f32,
    pub h: f32,
    pub px: f32,
    pub py: f32,
    #[serde(default = "default_opacity")]
    pub opacity: f32,
    /// Optional additive 3D depth offset in head-radius units (+ toward camera, - behind).
    #[serde(rename = "zOffset", default)]
    pub z_offset: f32,
    /// Optional 3D mesh subdivision override (0 = auto by layer role).
    #[serde(rename = "meshDiv", default)]
    pub mesh_div: u32,
}

fn default_opacity() -> f32 {
    1.0
}

fn default_moods() -> Vec<MoodDef> {
    vec![
        MoodDef { id: "happy".into(), label: "开心".into() },
        MoodDef { id: "cat".into(), label: "猫猫嘴".into() },
        MoodDef { id: "surprised".into(), label: "惊讶".into() },
        MoodDef { id: "neutral".into(), label: "平静".into() },
    ]
}

impl CharacterManifest {
    pub fn load_from_dir(char_dir: &Path) -> Result<Self, String> {
        let path = char_dir.join("manifest.json");
        let raw = std::fs::read_to_string(&path)
            .map_err(|e| format!("无法读取角色配置 {}: {}", path.display(), e))?;
        let mut manifest: Self = serde_json::from_str(&raw)
            .map_err(|e| format!("manifest.json 解析失败: {}", e))?;
        manifest.normalize();
        Ok(manifest)
    }

    /// Populate missing optional metadata directly from layer geometry so ANY manifest.json works out of the box!
    pub fn normalize(&mut self) {
        if self.meta.moods.is_empty() {
            self.meta.moods = default_moods();
        }

        // Auto-infer eye anchor from eye_sclera_L & eye_sclera_R if omitted
        if self.meta.eye_anchor.is_none() {
            let l = self.layers.iter().find(|l| l.role == "eye_sclera_L");
            let r = self.layers.iter().find(|l| l.role == "eye_sclera_R");
            self.meta.eye_anchor = match (l, r) {
                (Some(a), Some(b)) => Some(Pivot { x: (a.px + b.px) * 0.5, y: (a.py + b.py) * 0.5 }),
                (Some(a), None) | (None, Some(a)) => Some(Pivot { x: a.px, y: a.py }),
                _ => Some(Pivot { x: self.canvas.width * 0.5, y: self.canvas.height * 0.2 }),
            };
        }

        // Auto-infer head & ear hitboxes from layer bounds if omitted
        if self.meta.hitboxes.head.is_none() {
            if let Some(hb) = self.layers.iter().find(|l| l.role == "head_base") {
                self.meta.hitboxes.head = Some(HitBox {
                    x0: hb.x - 36.0,
                    y0: hb.y - 80.0,
                    x1: hb.x + hb.w + 36.0,
                    y1: hb.y + hb.h * 0.80,
                    particle_x: hb.x + hb.w * 0.5,
                    particle_y: hb.y + 20.0,
                });
            }
        }
        if self.meta.hitboxes.ear_l.is_none() {
            if let Some(el) = self.layers.iter().find(|l| l.role == "ear_L") {
                self.meta.hitboxes.ear_l = Some(HitBox {
                    x0: el.x - 20.0,
                    y0: el.y,
                    x1: el.x + el.w + 10.0,
                    y1: el.y + el.h,
                    particle_x: el.x + el.w * 0.5,
                    particle_y: el.y + el.h * 0.45,
                });
            }
        }
        if self.meta.hitboxes.ear_r.is_none() {
            if let Some(er) = self.layers.iter().find(|l| l.role == "ear_R") {
                self.meta.hitboxes.ear_r = Some(HitBox {
                    x0: er.x - 10.0,
                    y0: er.y,
                    x1: er.x + er.w + 20.0,
                    y1: er.y + er.h,
                    particle_x: er.x + er.w * 0.5,
                    particle_y: er.y + er.h * 0.45,
                });
            }
        }

        // Auto-detect presets if omitted
        if self.meta.presets.is_empty() {
            let has_starlight = self.layers.iter().any(|l| l.group.starts_with("starlight_"));
            let has_casual = self.layers.iter().any(|l| l.group.starts_with("casual_"));
            if has_starlight {
                self.meta.presets.push(PresetDef {
                    id: "starlight".into(),
                    label: "星穹礼服".into(),
                    hair: "starlight".into(),
                    outfit: "starlight".into(),
                    pro_prefix: "g".into(),
                    groups: Vec::new(),
                });
            }
            if has_casual {
                self.meta.presets.push(PresetDef {
                    id: "casual".into(),
                    label: "日常常服".into(),
                    hair: "casual".into(),
                    outfit: "casual".into(),
                    pro_prefix: "c".into(),
                    groups: Vec::new(),
                });
            }
            if self.meta.presets.is_empty() {
                self.meta.presets.push(PresetDef {
                    id: "default".into(),
                    label: "默认外观".into(),
                    hair: "default".into(),
                    outfit: "default".into(),
                    pro_prefix: String::new(),
                    groups: Vec::new(),
                });
            }
        }
        if self.rig_3d.head_center.is_none() || self.rig_3d.head_radius.is_none() {
            let (auto_c, auto_r) = if let Some(hb) = self.layers.iter().find(|l| l.role == "head_base") {
                (
                    Pivot { x: hb.x + hb.w * 0.5, y: hb.y + hb.h * 0.46 },
                    Pivot { x: (hb.w * 0.50).max(40.0), y: (hb.h * 0.52).max(40.0) },
                )
            } else {
                let ea = self.eye_anchor();
                (
                    Pivot { x: ea.x, y: ea.y - self.canvas.height * 0.01 },
                    Pivot {
                        x: (self.canvas.width * 0.13).max(40.0),
                        y: (self.canvas.height * 0.085).max(40.0),
                    },
                )
            };
            if self.rig_3d.head_center.is_none() {
                self.rig_3d.head_center = Some(auto_c);
            }
            if self.rig_3d.head_radius.is_none() {
                self.rig_3d.head_radius = Some(auto_r);
            }
        }
    }

    pub fn eye_anchor(&self) -> Pivot {
        self.meta.eye_anchor.unwrap_or(Pivot {
            x: self.canvas.width * 0.5,
            y: self.canvas.height * 0.18,
        })
    }

    pub fn default_preset(&self) -> Option<&PresetDef> {
        self.meta.presets.first()
    }

    pub fn find_preset(&self, id: &str) -> Option<&PresetDef> {
        self.meta.presets.iter().find(|p| p.id == id)
    }

    pub fn pro_prefix_for_hair(&self, hair: &str) -> &str {
        if let Some(p) = self.meta.presets.iter().find(|p| p.hair == hair || p.id == hair) {
            return p.pro_prefix.as_str();
        }
        if hair == "starlight" { "g" } else if hair == "casual" { "c" } else { "" }
    }

    pub fn aspect_ratio(&self) -> f32 {
        (self.canvas.height / self.canvas.width.max(1.0)).clamp(0.5, 3.0)
    }
}
