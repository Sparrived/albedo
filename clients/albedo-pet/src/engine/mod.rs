#[cfg(target_os = "windows")]
mod d2d_render;
#[cfg(target_os = "windows")]
mod mesh_render;
pub mod rig_3d;

use crate::audio::MusicSnapshot;
use crate::manifest::{CharacterManifest, LayerDef};
use crate::math::{Spring, ViewTransform};
use serde_json::Value;
use std::collections::HashMap;
use std::path::{Path, PathBuf};

#[cfg(target_os = "windows")]
use windows::Win32::Graphics::Direct2D::ID2D1Bitmap1;
#[cfg(target_os = "windows")]
use windows::Win32::Graphics::Direct3D11::{ID3D11ShaderResourceView, ID3D11Texture2D};

pub(crate) const GPU_SPRITE_SCALE: f32 = 0.50;
pub(crate) const HITMASK_DIV: usize = 8;

#[cfg(target_os = "windows")]
pub(crate) struct GpuSprite {
    pub bitmap: ID2D1Bitmap1,
    pub srv: Option<ID3D11ShaderResourceView>,
    pub bmp_w: f32,
    pub bmp_h: f32,
    pub crop_ox: f32,
    pub crop_oy: f32,
    pub crop_w: f32,
    pub crop_h: f32,
}

#[derive(Clone)]
pub(crate) struct RawSprite {
    pub w: usize,
    pub h: usize,
    pub rgba: Vec<u8>,
}

impl RawSprite {
    #[inline]
    pub fn sample_bilinear(&self, u: f32, v: f32) -> [f32; 4] {
        if u < 0.0 || v < 0.0 || u > (self.w as f32 - 1.0) || v > (self.h as f32 - 1.0) {
            return [0.0, 0.0, 0.0, 0.0];
        }
        let x0 = u.floor() as usize;
        let y0 = v.floor() as usize;
        let x1 = (x0 + 1).min(self.w - 1);
        let y1 = (y0 + 1).min(self.h - 1);
        let fx = u - x0 as f32;
        let fy = v - y0 as f32;

        let p = |x: usize, y: usize| -> [f32; 4] {
            let i = (y * self.w + x) * 4;
            [
                self.rgba[i] as f32,
                self.rgba[i + 1] as f32,
                self.rgba[i + 2] as f32,
                self.rgba[i + 3] as f32,
            ]
        };
        let c00 = p(x0, y0);
        let c10 = p(x1, y0);
        let c01 = p(x0, y1);
        let c11 = p(x1, y1);
        let mut out = [0.0f32; 4];
        for k in 0..4 {
            let top = c00[k] * (1.0 - fx) + c10[k] * fx;
            let bot = c01[k] * (1.0 - fx) + c11[k] * fx;
            out[k] = top * (1.0 - fy) + bot * fy;
        }
        out
    }
}

#[derive(Debug, Clone)]
pub struct Particle {
    pub x: f32,
    pub y: f32,
    pub vx: f32,
    pub vy: f32,
    pub life: f32,
    pub max_life: f32,
    pub size: f32,
    pub pink: bool,
}

#[derive(Debug, Clone)]
pub struct PetState {
    pub preset: String,
    pub hair: String,
    pub outfit: String,
    pub acc: bool,
    pub ears: bool,
    pub tail: bool,
    pub mood: String,
    pub cam: String,
    pub zoom: f32,
    pub speaking: bool,
    pub mouth_vol: f32,
}

impl PetState {
    pub fn from_manifest(manifest: &CharacterManifest) -> Self {
        let def = manifest.default_preset();
        let preset = def.map(|p| p.id.clone()).unwrap_or_else(|| "default".into());
        let hair = def.map(|p| p.hair.clone()).filter(|s| !s.is_empty()).unwrap_or_else(|| preset.clone());
        let outfit = def.map(|p| p.outfit.clone()).filter(|s| !s.is_empty()).unwrap_or_else(|| preset.clone());
        let mood = manifest.meta.moods.first().map(|m| m.id.clone()).unwrap_or_else(|| "happy".into());
        Self {
            preset,
            hair,
            outfit,
            acc: manifest.meta.features.acc,
            ears: manifest.meta.features.ears,
            tail: manifest.meta.features.tail,
            mood,
            cam: "full".into(),
            zoom: 1.0,
            speaking: false,
            mouth_vol: 0.0,
        }
    }

    pub fn apply_preset(&mut self, manifest: &CharacterManifest, preset_id: &str) {
        if let Some(p) = manifest.find_preset(preset_id) {
            self.preset = p.id.clone();
            self.hair = if p.hair.is_empty() { p.id.clone() } else { p.hair.clone() };
            self.outfit = if p.outfit.is_empty() { p.id.clone() } else { p.outfit.clone() };
        } else {
            self.preset = preset_id.into();
            self.hair = preset_id.into();
            self.outfit = preset_id.into();
        }
        self.acc = manifest.meta.features.acc;
        self.ears = manifest.meta.features.ears;
        self.tail = manifest.meta.features.tail;
    }

    pub fn apply_json(&mut self, manifest: &CharacterManifest, v: &Value) -> (bool, bool, bool) {
        let mut trig_pet = false;
        let mut trig_ear = false;
        let mut trig_blink = false;
        if let Some(p) = v.get("preset").and_then(|x| x.as_str()) {
            self.apply_preset(manifest, p);
        }
        if let Some(s) = v.get("hair").and_then(|x| x.as_str()) { self.hair = s.into(); }
        if let Some(s) = v.get("outfit").and_then(|x| x.as_str()) { self.outfit = s.into(); }
        if let Some(b) = v.get("acc").and_then(|x| x.as_bool()) { self.acc = b; }
        if let Some(b) = v.get("ears").and_then(|x| x.as_bool()) { self.ears = b; }
        if let Some(b) = v.get("tail").and_then(|x| x.as_bool()) { self.tail = b; }
        if let Some(s) = v.get("mood").and_then(|x| x.as_str()) { self.mood = s.into(); }
        if let Some(s) = v.get("cam").and_then(|x| x.as_str()) { self.cam = s.into(); }
        if let Some(z) = v.get("zoom").and_then(|x| x.as_f64()) { self.zoom = (z as f32).clamp(0.5, 2.6); }
        if let Some(b) = v.get("speaking").and_then(|x| x.as_bool()) { self.speaking = b; }
        if let Some(m) = v.get("mouthVol").and_then(|x| x.as_f64()) { self.mouth_vol = (m as f32).clamp(0.0, 1.0); }
        if v.get("petPulse").and_then(|x| x.as_u64()).unwrap_or(0) > 0 { trig_pet = true; }
        if v.get("earPulse").and_then(|x| x.as_u64()).unwrap_or(0) > 0 { trig_ear = true; }
        if v.get("blinkPulse").and_then(|x| x.as_u64()).unwrap_or(0) > 0 { trig_blink = true; }
        (trig_pet, trig_ear, trig_blink)
    }
}

pub struct PetEngine {
    pub manifest: CharacterManifest,
    pub state: PetState,
    pub(crate) char_dir: PathBuf,
    pub(crate) assets_fallback: Option<PathBuf>,

    #[cfg(target_os = "windows")]
    pub(crate) sprites: HashMap<String, GpuSprite>,
    pub(crate) raw_eyes: HashMap<String, RawSprite>,
    #[cfg(target_os = "windows")]
    pub(crate) eye_bmp_l: Option<(ID2D1Bitmap1, u32, u32)>,
    #[cfg(target_os = "windows")]
    pub(crate) eye_bmp_r: Option<(ID2D1Bitmap1, u32, u32)>,
    #[cfg(target_os = "windows")]
    pub(crate) eye_tex_l: Option<(ID3D11Texture2D, ID3D11ShaderResourceView, u32, u32)>,
    #[cfg(target_os = "windows")]
    pub(crate) eye_tex_r: Option<(ID3D11Texture2D, ID3D11ShaderResourceView, u32, u32)>,
    pub(crate) eye_buf_l: Vec<u8>,
    pub(crate) eye_buf_r: Vec<u8>,

    pub(crate) hitmask_w: usize,
    pub(crate) hitmask_h: usize,
    pub(crate) hitmask: Vec<u8>,

    // Springs (9-axis head/body + eyes + jelly + ears + hair + Pro Pack A)
    pub(crate) sp_head_x: Spring,
    pub(crate) sp_head_y: Spring,
    pub(crate) sp_head_z: Spring,
    pub(crate) sp_body_x: Spring,
    pub(crate) sp_body_y: Spring,
    pub(crate) sp_body_z: Spring,
    pub(crate) sp_eye_x: Spring,
    pub(crate) sp_eye_y: Spring,

    pub(crate) sp_jelly_sq: Spring,
    pub(crate) sp_jelly_wx: Spring,
    pub(crate) sp_jelly_wy: Spring,
    pub(crate) sp_hi_x: Spring,
    pub(crate) sp_hi_y: Spring,
    pub(crate) sp_lash_bounce: Spring,

    pub(crate) sp_ear_rot_l: Spring,
    pub(crate) sp_ear_rot_r: Spring,
    pub(crate) sp_ear_sq_l: Spring,
    pub(crate) sp_ear_sq_r: Spring,
    pub(crate) sp_ear_bend_l: Spring,
    pub(crate) sp_ear_bend_r: Spring,

    pub(crate) sp_hair_front: Spring,
    pub(crate) sp_hair_front_tip: Spring,
    pub(crate) sp_hair_side: Spring,
    pub(crate) sp_hair_side_r: Spring,
    pub(crate) sp_hair_side_tip: Spring,
    pub(crate) sp_hair_side_tip_r: Spring,
    pub(crate) sp_hair_back: Spring,
    pub(crate) sp_hair_back_r: Spring,
    pub(crate) sp_hair_back_tip: Spring,
    pub(crate) sp_hair_back_tip_r: Spring,
    pub(crate) sp_hair_back_end_l: Spring,
    pub(crate) sp_hair_back_end_r: Spring,
    pub(crate) sp_hair_float: Spring,
    pub(crate) sp_bang_l: Spring,
    pub(crate) sp_bang_c: Spring,
    pub(crate) sp_bang_r: Spring,
    pub(crate) sp_bang_l_tip: Spring,
    pub(crate) sp_bang_c_tip: Spring,
    pub(crate) sp_bang_r_tip: Spring,
    pub(crate) sp_ahoge: Spring,
    pub(crate) sp_ahoge_tip: Spring,
    pub(crate) sp_waist_bow: Spring,
    pub(crate) sp_skirt: Spring,
    pub(crate) sp_arm_l: Spring,
    pub(crate) sp_arm_r: Spring,
    // Pack B: Luxury gown ribbons/chains/flaps/brooch + articulated elbow/wave springs
    pub(crate) sp_ribbon_l: Spring,
    pub(crate) sp_ribbon_r: Spring,
    pub(crate) sp_chain_l: Spring,
    pub(crate) sp_chain_r: Spring,
    pub(crate) sp_flap_l: Spring,
    pub(crate) sp_flap_r: Spring,
    pub(crate) sp_brooch: Spring,
    pub(crate) sp_wave: Spring,
    pub(crate) sp_elbow_l: Spring,
    pub(crate) sp_elbow_r: Spring,
    pub(crate) sp_jaw: Spring,
    pub(crate) sp_mouth_open: Spring,
    pub(crate) sp_mouth_round: Spring,
    pub(crate) sp_blush: Spring,
    pub(crate) sp_sweat: Spring,
    pub(crate) sp_pupil: Spring,

    pub(crate) sp_cam_zoom: Spring,
    pub(crate) sp_cam_y: Spring,
    pub(crate) sp_music_bounce: Spring,
    pub(crate) sp_groove_sway: Spring,
    pub(crate) sp_groove_nod: Spring,

    pub music: MusicSnapshot,
    pub music_sensitivity: f32,
    pub(crate) music_phase: f32,
    pub(crate) last_beat_count: u32,
    pub(crate) music_sparkle_cd: f32,
    pub(crate) tail_phase: f32,
    pub(crate) tail_amp_sm: f32,
    pub(crate) tail_wave_a_sm: f32,

    pub elapsed: f32,
    pub gaze_nx: f32,
    pub gaze_ny: f32,
    pub idle_sec: f32,
    pub pet_timer: f32,
    pub remote_speak_timer: f32,
    pub wave_timer: f32,

    pub(crate) blink_val: f32,
    pub(crate) blink_phase: u8,
    pub(crate) blink_timer: f32,
    pub(crate) blink_progress: f32,
    pub(crate) double_blink: bool,
    pub(crate) next_ear_twitch: f32,

    pub(crate) prev_eye_x: f32,
    pub(crate) prev_eye_y: f32,
    pub(crate) prev_head_vx: f32,
    pub(crate) prev_head_vy: f32,
    pub(crate) rng_state: u64,

    pub particles: Vec<Particle>,
    pub last_view: ViewTransform,
}

impl PetEngine {
    pub fn new(
        manifest: CharacterManifest,
        char_dir: &Path,
        assets_fallback: Option<&Path>,
    ) -> Self {
        let state = PetState::from_manifest(&manifest);
        let hitmask_w = (manifest.canvas.width as usize / HITMASK_DIV).max(1);
        let hitmask_h = (manifest.canvas.height as usize / HITMASK_DIV).max(1);
        let w = manifest.canvas.width;
        let h = manifest.canvas.height;

        Self {
            manifest,
            state,
            char_dir: char_dir.to_path_buf(),
            assets_fallback: assets_fallback.map(|p| p.to_path_buf()),
            #[cfg(target_os = "windows")]
            sprites: HashMap::new(),
            raw_eyes: HashMap::new(),
            #[cfg(target_os = "windows")]
            eye_bmp_l: None,
            #[cfg(target_os = "windows")]
            eye_bmp_r: None,
            #[cfg(target_os = "windows")]
            eye_tex_l: None,
            #[cfg(target_os = "windows")]
            eye_tex_r: None,
            eye_buf_l: Vec::new(),
            eye_buf_r: Vec::new(),
            hitmask_w,
            hitmask_h,
            hitmask: vec![0u8; hitmask_w * hitmask_h],

            sp_head_x: Spring::new(34.0, 10.5, 0.0),
            sp_head_y: Spring::new(34.0, 10.5, 0.0),
            sp_head_z: Spring::new(30.0, 9.2, 0.0),
            sp_body_x: Spring::new(18.0, 7.6, 0.0),
            sp_body_y: Spring::new(18.0, 7.6, 0.0),
            sp_body_z: Spring::new(16.0, 7.2, 0.0),
            sp_eye_x: Spring::new(90.0, 13.5, 0.0),
            sp_eye_y: Spring::new(90.0, 13.5, 0.0),

            sp_jelly_sq: Spring::new(240.0, 9.5, 0.0),
            sp_jelly_wx: Spring::new(210.0, 8.2, 0.0),
            sp_jelly_wy: Spring::new(220.0, 8.2, 0.0),
            sp_hi_x: Spring::new(135.0, 6.2, 0.0),
            sp_hi_y: Spring::new(145.0, 6.0, 0.0),
            sp_lash_bounce: Spring::new(260.0, 11.0, 0.0),

            sp_ear_rot_l: Spring::new(105.0, 11.2, 0.0),
            sp_ear_rot_r: Spring::new(105.0, 11.2, 0.0),
            sp_ear_sq_l: Spring::new(125.0, 11.8, 0.0),
            sp_ear_sq_r: Spring::new(125.0, 11.8, 0.0),
            sp_ear_bend_l: Spring::new(95.0, 10.5, 0.0),
            sp_ear_bend_r: Spring::new(95.0, 10.5, 0.0),

            // Silky 3-stage cascaded hair springs (asymmetric L/R frequencies + airy vertical float)
            sp_hair_front: Spring::new(44.0, 5.6, 0.0),
            sp_hair_front_tip: Spring::new(28.0, 4.0, 0.0),
            sp_hair_side: Spring::new(32.0, 4.4, 0.0),
            sp_hair_side_r: Spring::new(29.5, 4.2, 0.0),
            sp_hair_side_tip: Spring::new(20.0, 3.2, 0.0),
            sp_hair_side_tip_r: Spring::new(18.5, 3.0, 0.0),
            sp_hair_back: Spring::new(22.0, 3.4, 0.0),
            sp_hair_back_r: Spring::new(20.5, 3.2, 0.0),
            sp_hair_back_tip: Spring::new(13.5, 2.5, 0.0),
            sp_hair_back_tip_r: Spring::new(12.6, 2.4, 0.0),
            sp_hair_back_end_l: Spring::new(9.2, 2.0, 0.0),
            sp_hair_back_end_r: Spring::new(8.6, 1.9, 0.0),
            sp_hair_float: Spring::new(24.0, 4.4, 0.0),
            sp_bang_l: Spring::new(40.0, 5.2, 0.0),
            sp_bang_c: Spring::new(50.0, 6.0, 0.0),
            sp_bang_r: Spring::new(38.0, 5.0, 0.0),
            sp_bang_l_tip: Spring::new(24.0, 3.8, 0.0),
            sp_bang_c_tip: Spring::new(28.0, 4.2, 0.0),
            sp_bang_r_tip: Spring::new(23.0, 3.7, 0.0),
            sp_ahoge: Spring::new(78.0, 4.8, 0.0),
            sp_ahoge_tip: Spring::new(48.0, 3.6, 0.0),
            sp_waist_bow: Spring::new(48.0, 6.8, 0.0),
            sp_skirt: Spring::new(24.0, 5.0, 0.0),
            sp_arm_l: Spring::new(32.0, 7.5, 0.0),
            sp_arm_r: Spring::new(32.0, 7.5, 0.0),
            sp_ribbon_l: Spring::new(26.0, 4.4, 0.0),
            sp_ribbon_r: Spring::new(26.0, 4.4, 0.0),
            sp_chain_l: Spring::new(44.0, 4.0, 0.0),
            sp_chain_r: Spring::new(44.0, 4.0, 0.0),
            sp_flap_l: Spring::new(34.0, 5.2, 0.0),
            sp_flap_r: Spring::new(34.0, 5.2, 0.0),
            sp_brooch: Spring::new(58.0, 6.0, 0.0),
            sp_wave: Spring::new(42.0, 9.2, 0.0),
            sp_elbow_l: Spring::new(38.0, 7.2, 0.0),
            sp_elbow_r: Spring::new(46.0, 7.8, 0.0),
            sp_jaw: Spring::new(180.0, 18.0, 0.0),
            sp_mouth_open: Spring::new(150.0, 18.0, 0.74),
            sp_mouth_round: Spring::new(95.0, 15.0, 0.0),
            sp_blush: Spring::new(36.0, 10.0, 0.44),
            sp_sweat: Spring::new(42.0, 11.0, 0.0),
            sp_pupil: Spring::new(75.0, 13.0, 1.0),

            sp_cam_zoom: Spring::new(55.0, 12.0, 0.96),
            sp_cam_y: Spring::new(55.0, 12.0, 0.50),
            sp_music_bounce: Spring::new(125.0, 9.5, 0.0),
            sp_groove_sway: Spring::new(95.0, 11.5, 0.0),
            sp_groove_nod: Spring::new(145.0, 12.5, 0.0),

            music: MusicSnapshot {
                beat_period: 0.50,
                ..Default::default()
            },
            music_sensitivity: 1.0,
            music_phase: 0.0,
            last_beat_count: 0,
            music_sparkle_cd: 0.0,
            tail_phase: 0.0,
            tail_amp_sm: 0.075,
            tail_wave_a_sm: 30.0,

            elapsed: 0.0,
            gaze_nx: 0.0,
            gaze_ny: 0.0,
            idle_sec: 0.0,
            pet_timer: 0.0,
            remote_speak_timer: 0.0,
            wave_timer: 0.0,

            blink_val: 0.0,
            blink_phase: 0,
            blink_timer: 2.2,
            blink_progress: 0.0,
            double_blink: false,
            next_ear_twitch: 4.2,

            prev_eye_x: 0.0,
            prev_eye_y: 0.0,
            prev_head_vx: 0.0,
            prev_head_vy: 0.0,
            rng_state: 0x5EED_CAFE_1234_5678,

            particles: Vec::new(),
            last_view: ViewTransform {
                origin_x: 130.0,
                origin_y: 240.0,
                scale: 0.17,
                w,
                h,
                focus_y: 0.50,
            },
        }
    }

    pub(crate) fn resolve_layer_path(&self, file: &str) -> PathBuf {
        let rel = file.split('?').next().unwrap_or(file);
        let mut p = self.char_dir.join(rel);
        if !p.is_file() {
            if let Some(ref fb) = self.assets_fallback {
                if let Some(stripped) = rel.strip_prefix("assets/") {
                    p = fb.join(stripped);
                }
            }
        }
        p
    }

    /// Generic group visibility for ANY character pack:
    /// - `"shared"` or `"common"` is always needed.
    /// - `<prefix>_hair`, `<prefix>_ear`, `<prefix>_acc` follow `state.hair`.
    /// - `<prefix>_outfit`, `<prefix>_tail`, `<prefix>_doll` follow `state.outfit`.
    /// - Legacy aliases `doll_gown_torso` / `doll_base_torso` remain supported.
    pub(crate) fn layer_needed_for_active_skin(&self, layer: &LayerDef) -> bool {
        let g = layer.group.as_str();
        if g.is_empty() || g == "shared" || g == "common" {
            return true;
        }
        if g == "doll_gown_torso" {
            return self.state.outfit == "starlight";
        }
        if g == "doll_base_torso" {
            return self.state.outfit != "starlight";
        }
        if let Some(prefix) = g.strip_suffix("_hair").or_else(|| g.strip_suffix("_ear")).or_else(|| g.strip_suffix("_acc")) {
            return self.state.hair == prefix;
        }
        if let Some(prefix) = g.strip_suffix("_outfit").or_else(|| g.strip_suffix("_tail")).or_else(|| g.strip_suffix("_doll")) {
            return self.state.outfit == prefix;
        }
        if let Some(p) = self.manifest.find_preset(&self.state.preset) {
            if !p.groups.is_empty() {
                return p.groups.iter().any(|x| x == g);
            }
        }
        true
    }

    pub(crate) fn is_layer_visible(&self, layer: &LayerDef) -> bool {
        if !self.layer_needed_for_active_skin(layer) {
            return false;
        }
        let g = layer.group.as_str();
        let r = layer.role.as_str();
        if g.ends_with("_acc") { return self.state.acc; }
        if g.ends_with("_tail") || r == "tail" { return self.state.tail; }
        if g.ends_with("_ear") || r == "ear_L" || r == "ear_R" { return self.state.ears; }

        if r.starts_with("mouth_") {
            let speaking = self.state.speaking || self.remote_speak_timer > 0.0 || self.state.mouth_vol > 0.06;
            if speaking {
                let vol = self.sp_jaw.x;
                if vol > 0.42 { return r == "mouth_happy"; }
                if vol > 0.14 { return r == "mouth_o"; }
                return r == "mouth_cat";
            }
            if self.pet_timer > 0.0 {
                return r == "mouth_happy";
            }
            return match self.state.mood.as_str() {
                "happy" => r == "mouth_happy",
                "cat" => r == "mouth_cat",
                "surprised" => r == "mouth_o",
                "neutral" => r == "mouth_neutral",
                _ => r == "mouth_happy",
            };
        }
        true
    }

    pub fn is_opaque_at_client(&self, x: f32, y: f32) -> bool {
        let (cx, cy) = self.last_view.client_to_char(x, y);
        if cx < 0.0 || cy < 0.0 || cx >= self.manifest.canvas.width || cy >= self.manifest.canvas.height {
            return false;
        }
        let hx = (cx as usize / HITMASK_DIV).min(self.hitmask_w - 1);
        let hy = (cy as usize / HITMASK_DIV).min(self.hitmask_h - 1);
        for dy in -1i32..=1 {
            let yy = (hy as i32 + dy).clamp(0, self.hitmask_h as i32 - 1) as usize;
            for dx in -1i32..=1 {
                let xx = (hx as i32 + dx).clamp(0, self.hitmask_w as i32 - 1) as usize;
                if self.hitmask[yy * self.hitmask_w + xx] > 24 {
                    return true;
                }
            }
        }
        false
    }

    pub(crate) fn rand_f32(&mut self) -> f32 {
        let mut x = self.rng_state;
        x ^= x >> 12;
        x ^= x << 25;
        x ^= x >> 27;
        self.rng_state = x;
        let v = (x.wrapping_mul(0x2545_F491_4F6C_DD1D) >> 40) as u32;
        (v as f32) / ((1u32 << 24) as f32)
    }

    pub fn set_gaze(&mut self, nx: f32, ny: f32) {
        self.gaze_nx = nx.clamp(-1.0, 1.0);
        self.gaze_ny = ny.clamp(-1.0, 1.0);
        self.idle_sec = 0.0;
    }

    pub fn set_music(&mut self, snap: MusicSnapshot, sensitivity: f32) {
        self.music = snap;
        self.music_sensitivity = sensitivity.clamp(0.2, 2.0);
    }

    pub fn trigger_jelly_blink(&mut self) {
        self.blink_phase = 1;
        self.blink_progress = 0.0;
        self.sp_jelly_sq.impulse(-1.4);
    }

    pub fn trigger_ear_boing(&mut self, side: &str, strength: f32) {
        if side == "L" || side == "both" {
            self.sp_ear_rot_l.impulse(-1.45 * strength);
            self.sp_ear_sq_l.impulse(-0.95 * strength);
            self.sp_ear_bend_l.impulse(-1.05 * strength);
        }
        if side == "R" || side == "both" {
            self.sp_ear_rot_r.impulse(1.45 * strength);
            self.sp_ear_sq_r.impulse(-0.95 * strength);
            self.sp_ear_bend_r.impulse(1.05 * strength);
        }
        self.sp_jelly_sq.impulse(0.75 * strength);
        self.sp_hi_y.impulse(-10.0 * strength);
        let sign = if side == "L" { -1.0 } else { 1.0 };
        self.sp_ahoge.impulse(sign * 1.6 * strength);
        self.sp_blush.impulse(0.8 * strength);
    }

    pub fn trigger_pet(&mut self) {
        self.pet_timer = 1.7;
        self.wave_timer = self.wave_timer.max(1.45);
        self.trigger_ear_boing("both", 1.15);
        self.sp_head_y.impulse(0.7);
        self.sp_hair_side.impulse(0.95);
        self.sp_hair_side_r.impulse(-0.85);
        self.sp_hair_back.impulse(0.75);
        self.sp_hair_back_r.impulse(-0.70);
        self.sp_hair_float.impulse(12.0);
        self.sp_ahoge.impulse(2.6);
        self.sp_bang_c.impulse(0.45);
        self.sp_bang_l.impulse(-0.35);
        self.sp_bang_r.impulse(0.35);
        self.sp_jelly_sq.impulse(2.4);
        self.sp_hi_y.impulse(-28.0);
        self.sp_ribbon_l.impulse(0.75);
        self.sp_ribbon_r.impulse(-0.75);
        self.sp_chain_l.impulse(1.15);
        self.sp_chain_r.impulse(-1.15);
        self.sp_flap_l.impulse(0.42);
        self.sp_flap_r.impulse(-0.42);
        self.sp_brooch.impulse(0.55);
        let (px, py) = self
            .manifest
            .meta
            .hitboxes
            .head
            .map(|h| h.effect_pos())
            .unwrap_or((self.manifest.canvas.width * 0.5, self.manifest.canvas.height * 0.10));
        self.spawn_particles(8, px, py);
    }

    pub fn trigger_remote_say(
        &mut self,
        text: &str,
        mood: Option<&str>,
        ear_bounce: bool,
        jelly_blink: bool,
        sparkle: bool,
        dur: f32,
    ) {
        if let Some(m) = mood {
            self.state.mood = m.into();
        }
        if ear_bounce {
            self.trigger_ear_boing("both", 0.95);
        }
        if jelly_blink {
            self.trigger_jelly_blink();
        }
        if sparkle {
            let (px, py) = self
                .manifest
                .meta
                .hitboxes
                .head
                .map(|h| h.effect_pos())
                .unwrap_or((self.manifest.canvas.width * 0.5, self.manifest.canvas.height * 0.10));
            self.spawn_particles(7, px, py);
        }
        // Gracefully raise right forearm to wave hello when Yuebai initiates a chat!
        self.wave_timer = self.wave_timer.max(2.1);
        self.sp_ribbon_l.impulse(0.48);
        self.sp_ribbon_r.impulse(-0.48);
        self.sp_chain_l.impulse(0.85);
        self.sp_chain_r.impulse(-0.85);
        self.sp_brooch.impulse(0.35);
        let char_count = text.chars().count() as f32;
        self.remote_speak_timer = dur.min((char_count * 0.13).max(1.8));
    }

    pub fn spawn_particles(&mut self, count: usize, cx: f32, cy: f32) {
        for _ in 0..count {
            let rx = (self.rand_f32() - 0.5) * 340.0;
            let ry = (self.rand_f32() - 0.5) * 180.0;
            let vx = (self.rand_f32() - 0.5) * 65.0;
            let vy = -80.0 - self.rand_f32() * 90.0;
            let max_life = 0.95 + self.rand_f32() * 0.65;
            let size = 16.0 + self.rand_f32() * 14.0;
            let pink = self.rand_f32() < 0.5;
            self.particles.push(Particle {
                x: cx + rx,
                y: cy + ry,
                vx,
                vy,
                life: 0.0,
                max_life,
                size,
                pink,
            });
        }
    }

    pub fn eye_anchor_rel(&self, win_w: f32, win_h: f32) -> (f32, f32) {
        let anc = self.manifest.eye_anchor();
        let (px, py) = self.last_view.char_to_client(anc.x, anc.y);
        ((px / win_w.max(1.0)).clamp(0.05, 0.95), (py / win_h.max(1.0)).clamp(0.05, 0.95))
    }

    /// Cycle to the next preset defined in `manifest.meta.presets` and return its `(id, label)`.
    pub fn cycle_preset(&mut self) -> Option<(String, String)> {
        let presets = &self.manifest.meta.presets;
        if presets.len() <= 1 {
            return None;
        }
        let idx = presets
            .iter()
            .position(|p| p.id == self.state.preset || p.outfit == self.state.outfit)
            .unwrap_or(0);
        let next = presets[(idx + 1) % presets.len()].clone();
        self.state.apply_preset(&self.manifest, &next.id);
        Some((next.id, next.label))
    }

    /// Cycle to the next mood defined in `manifest.meta.moods` and return its `(id, label)`.
    pub fn cycle_mood(&mut self) -> (String, String) {
        let moods = &self.manifest.meta.moods;
        let idx = moods.iter().position(|m| m.id == self.state.mood).unwrap_or(0);
        let next = &moods[(idx + 1) % moods.len()];
        self.state.mood = next.id.clone();
        (next.id.clone(), next.label.clone())
    }
}
