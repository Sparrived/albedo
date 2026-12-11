use super::{GpuSprite, PetEngine, RawSprite, GPU_SPRITE_SCALE, HITMASK_DIV};
use crate::manifest::LayerDef;
use crate::math::{smoothstep, Mat2D, ViewTransform};
use std::collections::{HashMap, HashSet};
use std::path::PathBuf;
use windows::core::Interface;
use windows::Win32::Graphics::Direct2D::Common::{
    D2D1_ALPHA_MODE_PREMULTIPLIED, D2D1_PIXEL_FORMAT, D2D_POINT_2F, D2D_RECT_F, D2D_SIZE_U,
};
use windows::Win32::Graphics::Direct2D::{
    ID2D1BitmapBrush1, ID2D1Brush, ID2D1DeviceContext, ID2D1SolidColorBrush,
    D2D1_ANTIALIAS_MODE_PER_PRIMITIVE, D2D1_BITMAP_BRUSH_PROPERTIES1, D2D1_BITMAP_OPTIONS_NONE,
    D2D1_BITMAP_PROPERTIES1, D2D1_ELLIPSE, D2D1_EXTEND_MODE_CLAMP,
    D2D1_INTERPOLATION_MODE_LINEAR, D2D1_LAYER_OPTIONS1_NONE, D2D1_LAYER_PARAMETERS1,
};
use windows::Win32::Graphics::Dxgi::Common::DXGI_FORMAT_B8G8R8A8_UNORM;

impl PetEngine {
    /// On-demand GPU texture loader: ONLY uploads the active skin (~5 MB VRAM/RAM total)
    /// and rebuilds the 63 KB alpha silhouette hitmask for pixel-accurate click-through.
    pub fn sync_gpu_sprites(&mut self, d2d: &ID2D1DeviceContext, force_rebuild_mask: bool) {
        let mut needed_ids: HashSet<String> = HashSet::new();
        let mut to_load: Vec<(LayerDef, PathBuf)> = Vec::new();

        for layer in self
            .manifest
            .layers
            .iter()
            .chain(self.manifest.pro_sprites.values())
        {
            if !self.layer_needed_for_active_skin(layer) {
                continue;
            }
            if layer.id.ends_with("_R45") || layer.id.ends_with("_L45") {
                continue;
            }
            let is_eye_raw = matches!(
                layer.role.as_str(),
                "eye_sclera_L" | "eye_sclera_R" | "eye_iris_L" | "eye_iris_R"
            );
            if is_eye_raw {
                if !self.raw_eyes.contains_key(&layer.role) {
                    to_load.push((layer.clone(), self.resolve_layer_path(&layer.file)));
                }
            } else {
                if !needed_ids.insert(layer.id.clone()) {
                    continue;
                }
                if !self.sprites.contains_key(&layer.id) {
                    to_load.push((layer.clone(), self.resolve_layer_path(&layer.file)));
                }
            }
        }

        let active_shad = format!("__bang_shadow_{}", self.state.hair);
        needed_ids.insert(active_shad);
        let evicted = self.sprites.len();
        self.sprites.retain(|k, _| needed_ids.contains(k));
        let skin_changed = force_rebuild_mask || self.sprites.len() != evicted || !to_load.is_empty();

        if skin_changed && (force_rebuild_mask || self.sprites.len() != evicted) {
            self.hitmask.fill(0);
        }
        if to_load.is_empty() {
            return;
        }

        struct DecodedGpu {
            layer: LayerDef,
            is_eye: bool,
            eye_raw: Option<RawSprite>,
            cw: u32,
            ch: u32,
            crop_ox: f32,
            crop_oy: f32,
            crop_w: f32,
            crop_h: f32,
            bgra: Vec<u8>,
        }

        let decoded: Vec<DecodedGpu> = std::thread::scope(|s| {
            let workers = std::thread::available_parallelism().map(|n| n.get()).unwrap_or(4).min(6);
            let chunk_sz = (to_load.len() + workers - 1) / workers;
            let mut handles = Vec::new();
            for chunk in to_load.chunks(chunk_sz.max(1)) {
                handles.push(s.spawn(move || {
                    let mut out = Vec::with_capacity(chunk.len());
                    for (layer, path) in chunk {
                        let Ok(img) = image::open(path) else { continue; };
                        let rgba = img.to_rgba8();
                        let (ow, oh) = rgba.dimensions();

                        if matches!(
                            layer.role.as_str(),
                            "eye_sclera_L" | "eye_sclera_R" | "eye_iris_L" | "eye_iris_R"
                        ) {
                            let ew = (ow / 2).max(1);
                            let eh = (oh / 2).max(1);
                            let small = image::imageops::resize(&rgba, ew, eh, image::imageops::FilterType::CatmullRom);
                            out.push(DecodedGpu {
                                layer: layer.clone(),
                                is_eye: true,
                                eye_raw: Some(RawSprite { w: ew as usize, h: eh as usize, rgba: small.into_raw() }),
                                cw: 0, ch: 0, crop_ox: 0.0, crop_oy: 0.0, crop_w: 0.0, crop_h: 0.0,
                                bgra: Vec::new(),
                            });
                            continue;
                        }

                        let scale = if ow.max(oh) <= 180 { 0.80 } else { GPU_SPRITE_SCALE };
                        let nw = ((ow as f32 * scale).round() as u32).max(1);
                        let nh = ((oh as f32 * scale).round() as u32).max(1);
                        let resized = if nw != ow || nh != oh {
                            image::imageops::resize(&rgba, nw, nh, image::imageops::FilterType::CatmullRom)
                        } else {
                            rgba
                        };
                        let raw_full = resized.into_raw();
                        let (mut min_x, mut min_y, mut max_x, mut max_y) = (nw, nh, 0u32, 0u32);
                        for py in 0..nh {
                            let row = (py * nw * 4) as usize;
                            for px in 0..nw {
                                if raw_full[row + (px as usize) * 4 + 3] > 2 {
                                    if px < min_x { min_x = px; }
                                    if py < min_y { min_y = py; }
                                    if px > max_x { max_x = px; }
                                    if py > max_y { max_y = py; }
                                }
                            }
                        }
                        if min_x > max_x || min_y > max_y {
                            continue;
                        }
                        min_x = min_x.saturating_sub(1);
                        min_y = min_y.saturating_sub(1);
                        max_x = (max_x + 1).min(nw - 1);
                        max_y = (max_y + 1).min(nh - 1);
                        let cw_raw = max_x - min_x + 1;
                        let ch_raw = max_y - min_y + 1;
                        // 1px guaranteed-transparent border ring so D2D1_EXTEND_MODE_CLAMP masks never streak
                        let cw = cw_raw + 2;
                        let ch = ch_raw + 2;

                        let mut bgra = vec![0u8; (cw * ch * 4) as usize];
                        for py in 0..ch_raw {
                            let src_row = (((min_y + py) * nw + min_x) * 4) as usize;
                            let dst_row = (((py + 1) * cw + 1) * 4) as usize;
                            for px in 0..cw_raw as usize {
                                let si = src_row + px * 4;
                                let di = dst_row + px * 4;
                                let a = raw_full[si + 3] as u32;
                                if a == 0 {
                                    continue;
                                } else if a == 255 {
                                    bgra[di] = raw_full[si + 2];
                                    bgra[di + 1] = raw_full[si + 1];
                                    bgra[di + 2] = raw_full[si];
                                    bgra[di + 3] = 255;
                                } else {
                                    bgra[di] = ((raw_full[si + 2] as u32 * a + 127) / 255) as u8;
                                    bgra[di + 1] = ((raw_full[si + 1] as u32 * a + 127) / 255) as u8;
                                    bgra[di + 2] = ((raw_full[si] as u32 * a + 127) / 255) as u8;
                                    bgra[di + 3] = a as u8;
                                }
                            }
                        }

                        let inv_sx = layer.w / nw as f32;
                        let inv_sy = layer.h / nh as f32;
                        out.push(DecodedGpu {
                            layer: layer.clone(),
                            is_eye: false,
                            eye_raw: None,
                            cw,
                            ch,
                            crop_ox: (min_x as f32 - 1.0) * inv_sx,
                            crop_oy: (min_y as f32 - 1.0) * inv_sy,
                            crop_w: cw as f32 * inv_sx,
                            crop_h: ch as f32 * inv_sy,
                            bgra,
                        });
                    }
                    out
                }));
            }
            handles.into_iter().flat_map(|h| h.join().unwrap_or_default()).collect()
        });

        let props = D2D1_BITMAP_PROPERTIES1 {
            pixelFormat: D2D1_PIXEL_FORMAT {
                format: DXGI_FORMAT_B8G8R8A8_UNORM,
                alphaMode: D2D1_ALPHA_MODE_PREMULTIPLIED,
            },
            dpiX: 96.0,
            dpiY: 96.0,
            bitmapOptions: D2D1_BITMAP_OPTIONS_NONE,
            ..Default::default()
        };

        for item in decoded {
            if item.is_eye {
                if let Some(re) = item.eye_raw {
                    self.raw_eyes.insert(item.layer.role, re);
                }
                continue;
            }
            let x0 = ((item.layer.x + item.crop_ox) / HITMASK_DIV as f32).floor().max(0.0) as usize;
            let y0 = ((item.layer.y + item.crop_oy) / HITMASK_DIV as f32).floor().max(0.0) as usize;
            let mw = ((item.crop_w / HITMASK_DIV as f32).ceil() as usize).max(1);
            let mh = ((item.crop_h / HITMASK_DIV as f32).ceil() as usize).max(1);
            for my in 0..mh {
                let ty = y0 + my;
                if ty >= self.hitmask_h { break; }
                let py = ((my as f32 + 0.5) / mh as f32 * item.ch as f32) as usize;
                let py = py.min(item.ch as usize - 1);
                for mx in 0..mw {
                    let tx = x0 + mx;
                    if tx >= self.hitmask_w { break; }
                    let px = ((mx as f32 + 0.5) / mw as f32 * item.cw as f32) as usize;
                    let px = px.min(item.cw as usize - 1);
                    let a = item.bgra[(py * item.cw as usize + px) * 4 + 3];
                    if a > 24 {
                        let idx = ty * self.hitmask_w + tx;
                        self.hitmask[idx] = self.hitmask[idx].max(a);
                    }
                }
            }

            let bmp_res = unsafe {
                d2d.CreateBitmap(
                    D2D_SIZE_U { width: item.cw, height: item.ch },
                    Some(item.bgra.as_ptr() as _),
                    item.cw * 4,
                    &props,
                )
            };
            if let Ok(bitmap) = bmp_res {
                // Precompute a clean warm skin-shadow sprite for any character's front_bangs
                if item.layer.role == "front_bangs" {
                    let shad_id = format!("__bang_shadow_{}", self.state.hair);
                    let mut shad_bgra = vec![0u8; (item.cw * item.ch * 4) as usize];
                    let start_y = (item.ch as f32 * 0.38) as u32;
                    for py in start_y..item.ch {
                        let fade_v = (((py - start_y) as f32) / (item.ch as f32 * 0.14).max(1.0)).clamp(0.0, 1.0);
                        let row = (py * item.cw * 4) as usize;
                        for px in 0..item.cw as usize {
                            let i = row + px * 4;
                            let a_src = item.bgra[i + 3] as f32 / 255.0;
                            if a_src > 0.02 {
                                let sa = (a_src * fade_v * 0.24).clamp(0.0, 1.0);
                                shad_bgra[i] = (122.0 * sa) as u8;
                                shad_bgra[i + 1] = (92.0 * sa) as u8;
                                shad_bgra[i + 2] = (138.0 * sa) as u8;
                                shad_bgra[i + 3] = (255.0 * sa) as u8;
                            }
                        }
                    }
                    if let Ok(sbmp) = unsafe {
                        d2d.CreateBitmap(
                            D2D_SIZE_U { width: item.cw, height: item.ch },
                            Some(shad_bgra.as_ptr() as _),
                            item.cw * 4,
                            &props,
                        )
                    } {
                        self.sprites.insert(
                            shad_id,
                            GpuSprite {
                                bitmap: sbmp,
                                bmp_w: item.cw as f32,
                                bmp_h: item.ch as f32,
                                crop_ox: item.crop_ox,
                                crop_oy: item.crop_oy,
                                crop_w: item.crop_w,
                                crop_h: item.crop_h,
                            },
                        );
                    }
                }
                self.sprites.insert(
                    item.layer.id,
                    GpuSprite {
                        bitmap,
                        bmp_w: item.cw as f32,
                        bmp_h: item.ch as f32,
                        crop_ox: item.crop_ox,
                        crop_oy: item.crop_oy,
                        crop_w: item.crop_w,
                        crop_h: item.crop_h,
                    },
                );
            }
        }
    }

    fn pro(&self, id: &str) -> Option<(&LayerDef, &GpuSprite)> {
        let l = self.manifest.pro_sprites.get(id)?;
        let s = self.sprites.get(&l.id)?;
        Some((l, s))
    }

    fn base_by_role(&self, role: &str) -> Option<(&LayerDef, &GpuSprite)> {
        let l = self.manifest.layers.iter().find(|l| l.role == role)?;
        let s = self.sprites.get(&l.id)?;
        Some((l, s))
    }

    #[allow(clippy::too_many_arguments)]
    fn draw_pro_mouth(
        &self,
        d2d: &ID2D1DeviceContext,
        head: Mat2D,
        mdx: f32,
        mdy: f32,
        msx: f32,
        open: f32,
        round: f32,
        cat: bool,
        breath: f32,
    ) {
        let closed_a = 1.0 - smoothstep(0.06, 0.20, open);
        let open_a = smoothstep(0.04, 0.16, open);
        let rsx = msx * (1.0 - round * 0.30);
        if closed_a > 0.01 {
            let line = if cat { self.pro("mouth_cat_line") } else { None }
                .or_else(|| self.base_by_role("mouth_neutral"))
                .or_else(|| self.pro("mouth_cat_line"));
            if let Some((l, s)) = line {
                draw_sprite(d2d, s, l, layer_mat(head, l, mdx, mdy, 0.0, msx, 1.0 + breath * 0.02, 0.0), closed_a * l.opacity);
            }
        }
        if open_a <= 0.01 {
            return;
        }
        let Some((il, is)) = self.pro("mouth_inner") else { return; };
        let isy = (0.24 + open * 0.78).clamp(0.24, 1.06);
        let im = layer_mat(head, il, mdx, mdy, 0.0, rsx, isy, 0.0);
        draw_sprite(d2d, is, il, im, open_a);
        let inner_bottom = il.y + il.h - il.py;
        if let Some(mask) = make_mask(d2d, is, il, im) {
            if push_mask(d2d, &mask) {
                if let Some((tl, ts)) = self.pro("mouth_tongue") {
                    let dy_t = inner_bottom * (isy - 1.0) * 0.85;
                    draw_sprite(d2d, ts, tl, layer_mat(head, tl, mdx, mdy + dy_t, 0.0, rsx * 0.96, isy.clamp(0.55, 1.0), 0.0), open_a * 0.94);
                }
                if let Some((tl, ts)) = self.pro("mouth_teeth") {
                    let teeth_sy = (0.45 + isy * 0.35).clamp(0.45, 0.82);
                    draw_sprite(d2d, ts, tl, layer_mat(head, tl, mdx, mdy - 1.5, 0.0, rsx * 0.94, teeth_sy, 0.0), open_a * 0.84 * (1.0 - round * 0.65));
                }
                unsafe { d2d.PopLayer(); }
            }
        }
    }

    pub fn step_and_render_d2d(
        &mut self,
        d2d: &ID2D1DeviceContext,
        pink_brush: &ID2D1SolidColorBrush,
        blue_brush: &ID2D1SolidColorBrush,
        win_w: f32,
        win_h: f32,
        dt_raw: f32,
    ) {
        let dt = dt_raw.clamp(0.001, 0.05);
        self.elapsed += dt;
        self.idle_sec += dt;
        let t = self.elapsed;

        if self.pet_timer > 0.0 {
            self.pet_timer = (self.pet_timer - dt).max(0.0);
        }
        if self.remote_speak_timer > 0.0 {
            self.remote_speak_timer = (self.remote_speak_timer - dt).max(0.0);
        }

        let (cam_z, cam_fy) = match self.state.cam.as_str() {
            "half" => (1.72, 0.30),
            "bust" => (2.55, 0.195),
            _ => (0.96, 0.50),
        };
        self.sp_cam_zoom.target = cam_z * self.state.zoom;
        self.sp_cam_y.target = cam_fy;

        let breath = (t * 1.75).sin();
        let breath_delayed = (t * 1.75 - 0.55).sin();
        let idle_sway = (t * 0.72).sin() * 0.05 + (t * 1.3).sin() * 0.025;

        match self.blink_phase {
            0 => {
                self.blink_timer -= dt;
                if self.blink_timer <= 0.0 {
                    self.blink_phase = 1;
                    self.blink_progress = 0.0;
                    self.double_blink = self.rand_f32() < 0.25;
                }
            }
            1 => {
                self.blink_progress += dt / 0.082;
                self.blink_val = (self.blink_progress * self.blink_progress).min(1.0);
                if self.blink_progress >= 1.0 {
                    self.blink_phase = 2;
                    self.blink_progress = 0.0;
                    self.sp_jelly_sq.impulse(3.2);
                    self.sp_jelly_wy.impulse(-24.0);
                    self.sp_hi_y.impulse(-42.0);
                    self.sp_lash_bounce.impulse(4.8);
                }
            }
            _ => {
                self.blink_progress += dt / 0.13;
                self.blink_val = (1.0 - self.blink_progress).max(0.0);
                if self.blink_progress >= 1.0 {
                    self.blink_val = 0.0;
                    self.blink_phase = 0;
                    if self.double_blink {
                        self.double_blink = false;
                        self.blink_timer = 0.14;
                    } else {
                        self.blink_timer = 2.4 + self.rand_f32() * 3.2;
                    }
                }
            }
        }

        self.next_ear_twitch -= dt;
        if self.next_ear_twitch <= 0.0 {
            self.next_ear_twitch = 4.6 + self.rand_f32() * 5.2;
            let r = self.rand_f32();
            if r < 0.42 {
                self.trigger_ear_boing("L", 0.58);
            } else if r < 0.84 {
                self.trigger_ear_boing("R", 0.58);
            } else {
                self.trigger_ear_boing("both", 0.48);
            }
        }

        let idle_relax = if self.idle_sec > 5.0 {
            (1.0 - (self.idle_sec - 5.0) * 0.08).max(0.68)
        } else {
            1.0
        };
        let target_nx = (self.gaze_nx * idle_relax + idle_sway).clamp(-1.0, 1.0);
        let target_ny = (self.gaze_ny * idle_relax + breath * 0.035).clamp(-1.0, 1.0);

        self.sp_head_x.target = target_nx * 0.92;
        self.sp_head_y.target = target_ny * 0.88;
        self.sp_head_z.target = (target_nx * 0.70 - target_nx * target_ny * 0.18 + (t * 0.6).sin() * 0.05).clamp(-1.1, 1.1);
        self.sp_body_x.target = target_nx * 0.80;
        self.sp_body_y.target = target_ny * 0.70;
        self.sp_body_z.target = target_nx * 0.52 + idle_sway * 0.6;
        self.sp_eye_x.target = target_nx;
        self.sp_eye_y.target = target_ny;

        let hx = self.sp_head_x.step(dt);
        let hy = self.sp_head_y.step(dt);
        let hz = self.sp_head_z.step(dt);
        let bx = self.sp_body_x.step(dt).clamp(-1.0, 1.0);
        let by = self.sp_body_y.step(dt).clamp(-1.0, 1.0);
        let bz = self.sp_body_z.step(dt).clamp(-1.0, 1.0);
        let ex = self.sp_eye_x.step(dt);
        let ey = self.sp_eye_y.step(dt);

        let inv_dt = 1.0 / dt.max(0.008);
        let eye_vx = (ex - self.prev_eye_x) * inv_dt;
        let eye_vy = (ey - self.prev_eye_y) * inv_dt;
        self.prev_eye_x = ex;
        self.prev_eye_y = ey;
        let eye_speed = eye_vx.hypot(eye_vy);
        if eye_speed > 1.2 {
            self.sp_jelly_wx.impulse(eye_vx * 1.15);
            self.sp_jelly_wy.impulse(eye_vy * 1.15);
            self.sp_hi_x.impulse(-eye_vx * 1.8);
            self.sp_hi_y.impulse(-eye_vy * 1.8);
            self.sp_jelly_sq.impulse(-(eye_speed * 0.14).min(1.8));
        }

        let head_ax = (self.sp_head_x.v - self.prev_head_vx) * inv_dt;
        let head_ay = (self.sp_head_y.v - self.prev_head_vy) * inv_dt;
        self.prev_head_vx = self.sp_head_x.v;
        self.prev_head_vy = self.sp_head_y.v;
        let head_vx = self.sp_head_x.v;
        let body_vx = self.sp_body_x.v;

        let petting = self.pet_timer > 0.0;
        let happy_squint = if petting { (self.pet_timer / 0.35).min(1.0) * 0.92 } else { 0.0 };
        let breeze = (t * 1.35).sin() * 0.015 + (t * 2.4).sin() * 0.008;
        let ear_breath = (t * 1.75 - 0.35).sin();

        self.sp_ear_rot_l.target = -hz * 0.055 + ear_breath * 0.016 - happy_squint * 0.14;
        self.sp_ear_rot_r.target = -hz * 0.055 - ear_breath * 0.016 + happy_squint * 0.14;
        let ay_clamp = (head_ay * 0.004).clamp(-0.07, 0.07);
        let ax_clamp = (head_ax * 0.003).clamp(-0.08, 0.08);
        self.sp_ear_sq_l.target = -hy * 0.028 + ear_breath * 0.012 - happy_squint * 0.06 - ay_clamp;
        self.sp_ear_sq_r.target = -hy * 0.028 + ear_breath * 0.012 - happy_squint * 0.06 - ay_clamp;
        self.sp_ear_bend_l.target = -head_vx * 0.030 - ax_clamp + breeze * 0.65;
        self.sp_ear_bend_r.target = -head_vx * 0.030 - ax_clamp + breeze * 0.65;

        let ear_rot_l = self.sp_ear_rot_l.step(dt).clamp(-0.22, 0.22);
        let ear_rot_r = self.sp_ear_rot_r.step(dt).clamp(-0.22, 0.22);
        let ear_sq_l = self.sp_ear_sq_l.step(dt).clamp(-0.14, 0.14);
        let ear_sq_r = self.sp_ear_sq_r.step(dt).clamp(-0.14, 0.14);
        let ear_bend_l = self.sp_ear_bend_l.step(dt).clamp(-0.14, 0.14);
        let ear_bend_r = self.sp_ear_bend_r.step(dt).clamp(-0.14, 0.14);

        let jelly_sq = self.sp_jelly_sq.step(dt).clamp(-0.65, 0.65);
        let j_wob_x = self.sp_jelly_wx.step(dt).clamp(-6.0, 6.0);
        let j_wob_y = self.sp_jelly_wy.step(dt).clamp(-6.0, 6.0);
        let hi_x = self.sp_hi_x.step(dt).clamp(-7.0, 7.0);
        let hi_y = self.sp_hi_y.step(dt).clamp(-7.0, 7.0);
        let lash_bounce = self.sp_lash_bounce.step(dt).clamp(-1.0, 1.5);

        self.sp_hair_front.target = -hz * 0.052 - head_vx * 0.022 + breeze * 0.7;
        self.sp_hair_side.target = -hz * 0.105 - head_vx * 0.036 + breeze * 1.2;
        self.sp_hair_back.target = -hz * 0.145 - head_vx * 0.048 + breeze * 1.7;
        self.sp_waist_bow.target = -hz * 0.065 + breath * 0.02;
        self.sp_skirt.target = -hz * 0.048 + breeze * 0.95;
        self.sp_arm_l.target = 0.024 * breath + hz * 0.022;
        self.sp_arm_r.target = -0.024 * breath + hz * 0.022;

        let hair_front_rot = self.sp_hair_front.step(dt);
        let hair_side_rot = self.sp_hair_side.step(dt);
        let hair_back_rot = self.sp_hair_back.step(dt);
        let waist_bow_rot = self.sp_waist_bow.step(dt);
        let skirt_rot = self.sp_skirt.step(dt);
        let arm_rot_l = self.sp_arm_l.step(dt);
        let arm_rot_r = self.sp_arm_r.step(dt);

        let is_happy = self.state.mood == "happy";
        let is_cat = self.state.mood == "cat";
        let is_surprised = self.state.mood == "surprised";
        let is_neutral = self.state.mood == "neutral";

        self.sp_bang_l.target = -hz * 0.020 - head_vx * 0.034 + breeze * 0.9 + (t * 1.9).sin() * 0.006;
        self.sp_bang_c.target = -hz * 0.012 - head_vx * 0.022 + breeze * 0.6;
        self.sp_bang_r.target = -hz * 0.020 - head_vx * 0.034 + breeze * 0.9 - (t * 1.9 + 0.8).sin() * 0.006;
        self.sp_ahoge.target = -hz * 0.10 - head_vx * 0.075 + (t * 2.3).sin() * 0.035
            + if petting { (t * 9.0).sin() * 0.12 } else { 0.0 };
        let bang_l = self.sp_bang_l.step(dt).clamp(-0.12, 0.12);
        let bang_c = self.sp_bang_c.step(dt).clamp(-0.10, 0.10);
        let bang_r = self.sp_bang_r.step(dt).clamp(-0.12, 0.12);
        let ahoge_rot = self.sp_ahoge.step(dt).clamp(-0.55, 0.55);

        self.sp_blush.target = if petting { 0.88 } else if is_happy { 0.44 } else if is_cat { 0.36 } else if is_surprised { 0.22 } else { 0.0 };
        let blush_a = self.sp_blush.step(dt).clamp(0.0, 1.0);
        self.sp_sweat.target = if is_surprised && !petting { 1.0 } else { 0.0 };
        let sweat_a = self.sp_sweat.step(dt).clamp(0.0, 1.0);
        self.sp_pupil.target = 1.0 + if petting { 0.06 } else { 0.0 } + if is_happy { 0.02 } else { 0.0 } - if is_surprised { 0.08 } else { 0.0 };
        self.sp_pupil.step(dt);

        let synth_voice = if self.state.speaking || self.remote_speak_timer > 0.0 {
            0.35 + 0.45 * (t * 11.5).sin().abs() * (0.65 + 0.35 * (t * 4.3).sin())
        } else {
            0.0
        };
        let active_vol = self.state.mouth_vol.max(synth_voice);
        self.sp_jaw.target = active_vol;
        let jaw_val = self.sp_jaw.step(dt);
        let speaking = self.state.speaking || self.remote_speak_timer > 0.0 || self.state.mouth_vol > 0.06;

        self.sp_mouth_open.target = if speaking {
            (0.16 + jaw_val * 0.86).clamp(0.0, 1.0)
        } else if petting {
            0.86
        } else if is_surprised {
            0.88
        } else if is_cat || is_neutral {
            0.0
        } else {
            0.74
        };
        let mouth_open = self.sp_mouth_open.step(dt).clamp(0.0, 1.08);
        self.sp_mouth_round.target = if is_surprised && !petting { 1.0 } else if speaking { 0.22 } else { 0.0 };
        let mouth_round = self.sp_mouth_round.step(dt).clamp(0.0, 1.0);

        let tail_freq = if petting { 7.5 } else { 2.1 };
        let tail_amp = if petting { 0.16 } else { 0.075 };
        let tail_rot = (t * tail_freq).sin() * tail_amp * 0.55 + (t * tail_freq * 0.5).sin() * 0.02;
        let tail_wave_a = if petting { 58.0 } else { 30.0 };
        let tail_wave_w = if petting { 6.2 } else { 2.0 };

        let cam_zoom = self.sp_cam_zoom.step(dt);
        let cam_focus_y = self.sp_cam_y.step(dt);
        let w = self.manifest.canvas.width;
        let h = self.manifest.canvas.height;
        let base_scale = (win_w / w).min(win_h / h) * cam_zoom;
        let origin_x = win_w * 0.5;
        let origin_y = win_h * 0.52;

        self.last_view = ViewTransform {
            origin_x,
            origin_y,
            scale: base_scale,
            w,
            h,
            focus_y: cam_focus_y,
        };

        let depth_z = 1.0 - by * 0.026 + breath * 0.007;
        let space_x = bx * 22.0 + hx * 6.0;
        let space_y = breath * -6.5 + by * 12.0;

        let root = Mat2D::identity()
            .pre_translate(origin_x, origin_y)
            .pre_scale(base_scale * depth_z, base_scale * depth_z)
            .pre_translate(-w * 0.5, -h * cam_focus_y);

        let wp = self.manifest.waist_pivot;
        let body = root
            .pre_translate(wp.x + space_x, wp.y + space_y)
            .pre_rotate(bz * 0.038)
            .pre_skew_x(-bx * by * 0.025)
            .pre_scale(1.0 - bx * bx * 0.038, 1.0 - by * 0.022)
            .pre_translate(-wp.x, -wp.y);

        let np = self.manifest.neck_pivot;
        let head = body
            .pre_translate(np.x + bx * 6.0 + hx * 4.0, np.y + by * 3.0 + hy * 5.5 + breath_delayed * -3.5)
            .pre_rotate(hz * 0.088)
            .pre_skew_x(-hx * hy * 0.022)
            .pre_scale(1.0 - hx * hx * 0.022, 1.0 - hy.abs() * 0.014)
            .pre_translate(-np.x, -np.y);

        let face_arc_y = hy * 10.5 + hx * hx * 2.0;
        let eye_sx_l = (1.0 + if hx > 0.0 { hx * 0.03 } else { hx * 0.11 }).clamp(0.87, 1.04);
        let eye_sx_r = (1.0 + if hx < 0.0 { -hx * 0.03 } else { -hx * 0.11 }).clamp(0.87, 1.04);
        let eye_sy_pitch = 1.0 - hy.abs() * 0.04;
        let eye_shift_xl = hx * if hx > 0.0 { 16.0 } else { 12.5 };
        let eye_shift_xr = hx * if hx < 0.0 { 16.0 } else { 12.5 };
        let eye_shift_yl = face_arc_y + hx * 1.4;
        let eye_shift_yr = face_arc_y - hx * 1.4;

        let eye_dx = ex * 7.8;
        let eye_dy = ey * 5.0;
        let eye_rect_l = self.update_jelly_eye_gpu(d2d, "L", eye_dx, eye_dy, happy_squint, t, jelly_sq, j_wob_x, j_wob_y, hi_x, hi_y, lash_bounce);
        let eye_rect_r = self.update_jelly_eye_gpu(d2d, "R", eye_dx, eye_dy, happy_squint, t, jelly_sq, j_wob_x, j_wob_y, hi_x, hi_y, lash_bounce);

        let eye_frame = |role: &str, shx: f32, shy: f32, psx: f32| -> Mat2D {
            match self.manifest.layers.iter().find(|l| l.role == role) {
                Some(s) => head
                    .pre_translate(s.px + shx + eye_dx * 0.16, s.py + shy + eye_dy * 0.14)
                    .pre_scale(psx, eye_sy_pitch)
                    .pre_translate(-s.px, -s.py),
                None => head,
            }
        };
        let frame_l = eye_frame("eye_sclera_L", eye_shift_xl, eye_shift_yl, eye_sx_l);
        let frame_r = eye_frame("eye_sclera_R", eye_shift_xr, eye_shift_yr, eye_sx_r);

        let smile_w = smoothstep(0.30, 0.62, happy_squint);
        let star_a = (if petting { 0.90 } else if is_happy { 0.55 } else if is_surprised { 0.45 } else { 0.0 })
            * (1.0 - smile_w)
            * (1.0 - self.blink_val)
            * (0.72 + 0.28 * (t * 6.5).sin());

        let head_layer = self.manifest.layers.iter().find(|l| l.role == "head_base");
        let head_front_m = head_layer.map(|l| layer_mat(head, l, 0.0, 0.0, 0.0, 1.0 - hx * hx * 0.025, 1.0 - hy * 0.015, 0.0));
        let face_mask: Option<MaskBrush> = match (head_layer, head_front_m) {
            (Some(hl), Some(hm)) => self.sprites.get(&hl.id).and_then(|hs| make_mask(d2d, hs, hl, hm)),
            _ => None,
        };
        let push_face = || face_mask.as_ref().map(|m| push_mask(d2d, m)).unwrap_or(false);
        let pop_face = |pushed: bool| {
            if pushed {
                unsafe { d2d.PopLayer(); }
            }
        };

        let pro_mouth = self.pro("mouth_inner").is_some() && self.pro("mouth_teeth").is_some() && self.pro("mouth_tongue").is_some();
        let pro_prefix = self.manifest.pro_prefix_for_hair(&self.state.hair).to_string();
        let bang_shad_id = format!("__bang_shadow_{}", self.state.hair);

        let mut drew_eye_l = false;
        let mut drew_eye_r = false;
        let mut drew_mouth = false;

        for layer in &self.manifest.layers {
            let r = layer.role.as_str();

            if pro_mouth && r.starts_with("mouth_") {
                if !drew_mouth {
                    drew_mouth = true;
                    let pushed = push_face();
                    self.draw_pro_mouth(
                        d2d,
                        head,
                        hx * 15.0,
                        hy * 10.5 + hx * hx * 2.0,
                        1.0 - hx.abs() * 0.08,
                        mouth_open,
                        mouth_round,
                        is_cat,
                        breath,
                    );
                    pop_face(pushed);
                }
                continue;
            }

            if !self.is_layer_visible(layer) {
                continue;
            }

            if r == "eye_sclera_L" || r == "eye_sclera_R" {
                let is_l = r == "eye_sclera_L";
                let frame = if is_l { frame_l } else { frame_r };
                let pushed = push_face();
                let jelly_a = 1.0 - smile_w;
                let bmp_slot = if is_l { &self.eye_bmp_l } else { &self.eye_bmp_r };
                let rect = if is_l { eye_rect_l } else { eye_rect_r };
                if jelly_a > 0.01 {
                    if let (Some((bmp, _, _)), Some(rc)) = (bmp_slot, rect) {
                        unsafe {
                            d2d.SetTransform(&frame.to_d2d());
                            d2d.DrawBitmap(bmp, Some(&rc), jelly_a, D2D1_INTERPOLATION_MODE_LINEAR, None, None);
                        }
                    }
                }
                if star_a > 0.01 && rect.is_some() {
                    if let Some((l, s)) = self.pro(if is_l { "eye_star_fx_L" } else { "eye_star_fx_R" }) {
                        let ph = if is_l { 0.0 } else { 1.3 };
                        let pulse = 0.88 + 0.10 * (t * 5.0 + ph).sin();
                        draw_sprite(d2d, s, l, layer_mat(frame, l, eye_dx + j_wob_x * 0.8, eye_dy + j_wob_y * 0.8, (t * 1.3 + ph).sin() * 0.14, pulse, pulse, 0.0), star_a);
                    }
                }
                let lash_role = if is_l { "eye_lash_L" } else { "eye_lash_R" };
                if let Some(lash) = self.manifest.layers.iter().find(|l| l.role == lash_role) {
                    draw_lash_d2d(d2d, &self.sprites, lash, frame, is_l, self.blink_val, happy_squint, lash_bounce, 1.0 - smile_w);
                }
                let lower_a = happy_squint * 0.45 * (1.0 - smile_w);
                if lower_a > 0.02 {
                    if let Some((l, s)) = self.pro(if is_l { "eye_lower_L" } else { "eye_lower_R" }) {
                        let lift = -happy_squint * 4.5 - self.blink_val * 2.5;
                        draw_sprite(d2d, s, l, layer_mat(frame, l, eye_dx * 0.2, lift, 0.0, 1.0, 1.0 - happy_squint * 0.12, 0.0), lower_a * l.opacity);
                    }
                }
                if smile_w > 0.01 {
                    if let Some((l, s)) = self.pro(if is_l { "eye_smile_L" } else { "eye_smile_R" }) {
                        let bounce = 1.0 + (t * 7.0).sin() * 0.03;
                        draw_sprite(d2d, s, l, layer_mat(frame, l, 0.0, 0.0, 0.0, 1.0, bounce, 0.0), smile_w * l.opacity);
                    }
                }
                pop_face(pushed);
                if is_l { drew_eye_l = true; } else { drew_eye_r = true; }
                continue;
            }
            if (r == "eye_iris_L" || r == "eye_lash_L") && drew_eye_l { continue; }
            if (r == "eye_iris_R" || r == "eye_lash_R") && drew_eye_r { continue; }

            let Some(sp) = self.sprites.get(&layer.id) else {
                continue;
            };

            match r {
                "head_base" => {
                    if let Some(m) = head_front_m {
                        draw_sprite(d2d, sp, layer, m, layer.opacity);
                    }
                    let pushed = push_face();
                    if blush_a > 0.01 {
                        if let Some((bl, bs)) = self.pro("face_blush") {
                            draw_sprite(d2d, bs, bl, layer_mat(head, bl, hx * 14.0, face_arc_y * 0.85, 0.0, 1.0 - hx.abs() * 0.07, 1.0, 0.0), blush_a * 0.65 * bl.opacity);
                        }
                    }
                    let front_bangs_def = self.manifest.layers.iter().find(|l| l.role == "front_bangs" && self.is_layer_visible(l));
                    if let (Some(fb), Some(ss)) = (front_bangs_def, self.sprites.get(&bang_shad_id)) {
                        draw_sprite(d2d, ss, fb, layer_mat(head, fb, hx * 13.0, hy * 8.0 + 9.0, hair_front_rot * 0.85 + bang_c * 0.5, 1.0 - hx.abs() * 0.04, 1.0, 0.0), 1.0);
                    }
                    pop_face(pushed);
                }
                "torso_front" => {
                    let m = layer_mat(body, layer, bx * 6.5, by * 3.0, 0.0, 1.0 + breath * 0.004 - bx * bx * 0.035, 1.0 + breath * 0.008, 0.0);
                    draw_sprite(d2d, sp, layer, m, layer.opacity);
                }
                "ear_L" | "ear_R" => {
                    let is_l = r == "ear_L";
                    let (e_rot, e_sq, e_bend) = if is_l { (ear_rot_l, ear_sq_l, ear_bend_l) } else { (ear_rot_r, ear_sq_r, ear_bend_r) };
                    let ear_dx = hx * if is_l { 8.0 } else { 6.0 };
                    let ear_dy = -hy * 10.0 + if is_l { -hx * 2.5 } else { hx * 2.5 };
                    let persp_sx = (if is_l { 1.0 + hx * 0.06 } else { 1.0 - hx * 0.06 }).clamp(0.88, 1.06);
                    let persp_sy = (1.0 + hy * 0.05).clamp(0.92, 1.06);
                    let sx = (1.0 - e_sq * 0.42) * persp_sx;
                    let sy = (1.0 + e_sq * 0.52) * persp_sy;
                    let curve = |v: f32| -e_bend * 220.0 * v.powf(1.6);
                    draw_warped(d2d, sp, layer, layer_mat(head, layer, ear_dx, ear_dy, e_rot, sx, sy, 0.0), layer.opacity, 8, false, layer.py, &curve);
                }
                "tail" => {
                    let lag = (-body_vx * 24.0).clamp(-36.0, 36.0);
                    let wave = |v: f32| tail_wave_a * (t * tail_wave_w - v * 2.6).sin() * v.powf(1.5) + lag * v.powf(1.3);
                    draw_warped(d2d, sp, layer, layer_mat(body, layer, -bx * 24.0, -by * 10.0, tail_rot - bx * 0.06, 1.0, 1.0, 0.0), layer.opacity, 14, true, layer.py, &wave);
                }
                "skirt_back" => {
                    let lag = (-body_vx * 11.0).clamp(-22.0, 22.0);
                    let flow = |v: f32| (10.0 * (t * 1.25 - v * 2.0).sin() + lag) * v.powf(1.4);
                    let top = layer.y + sp.crop_oy;
                    draw_warped(d2d, sp, layer, layer_mat(body, layer, -bx * 26.0, -by * 10.0 + breath * 2.0, skirt_rot - bx * 0.025, 1.0 + breath * 0.006, 1.0 - breath * 0.004, 0.0), layer.opacity, 10, true, top, &flow);
                }
                "back_hair_C" | "back_hair_L" | "back_hair_R" => {
                    let (dxk, dyk, rot, sxx, syy, amp, ph) = match r {
                        "back_hair_C" => (24.0, 16.0, hair_back_rot * 0.55, 1.0 + hx * hx * 0.03, 1.0 - hy * 0.025, 6.0, 0.0),
                        "back_hair_L" => (26.0, 14.0, hair_back_rot + 0.015 * (t * 1.9).sin(), 1.0 + hx * 0.035, 1.0, 14.0, 0.4),
                        _ => (26.0, 14.0, hair_back_rot - 0.015 * (t * 1.9 + 0.7).sin(), 1.0 - hx * 0.035, 1.0, 14.0, 1.1),
                    };
                    let lag = (-head_vx * 12.0).clamp(-26.0, 26.0);
                    let flow = |v: f32| (amp * (t * 1.6 - v * 2.4 + ph).sin() + lag) * v.powf(1.35);
                    draw_warped(d2d, sp, layer, layer_mat(head, layer, -hx * dxk, -hy * dyk, rot, sxx, syy, 0.0), layer.opacity, 12, true, layer.py, &flow);
                }
                "leg_L" => draw_sprite(d2d, sp, layer, layer_mat(root.pre_translate(space_x * 0.35 + bx * 4.0, space_y * 0.15), layer, 0.0, 0.0, 0.0, 1.0 + bx * 0.02, 1.0, 0.0), layer.opacity),
                "leg_R" => draw_sprite(d2d, sp, layer, layer_mat(root.pre_translate(space_x * 0.35 - bx * 4.0, space_y * 0.15), layer, 0.0, 0.0, 0.0, 1.0 - bx * 0.02, 1.0, 0.0), layer.opacity),
                "neck_acc" => draw_sprite(d2d, sp, layer, layer_mat(body, layer, bx * 6.0 + hx * 2.0, by * 3.0 + hy * 1.5, hz * 0.02, 1.0 - bx * bx * 0.035, 1.0 + breath * 0.008, 0.0), layer.opacity),
                "torso_base" | "torso_back" => {
                    draw_sprite(d2d, sp, layer, layer_mat(body, layer, bx * 6.0, by * 3.0, 0.0, 1.0 + breath * 0.004 - bx * bx * 0.035, 1.0 + breath * 0.008, 0.0), layer.opacity)
                }
                "arm_L" => {
                    let sc = (1.0 + bx * 0.05).clamp(0.90, 1.06);
                    let dx = if bx > 0.0 { bx * 16.0 } else { bx * 13.0 };
                    draw_sprite(d2d, sp, layer, layer_mat(body, layer, dx, by * 6.0 + breath * -2.0, arm_rot_l + bx * 0.05, sc, 1.0, 0.0), layer.opacity);
                }
                "arm_R" => {
                    let sc = (1.0 - bx * 0.05).clamp(0.90, 1.06);
                    let dx = if bx < 0.0 { bx * 16.0 } else { bx * 13.0 };
                    draw_sprite(d2d, sp, layer, layer_mat(body, layer, dx, by * 6.0 + breath * -2.0, arm_rot_r + bx * 0.05, sc, 1.0, 0.0), layer.opacity);
                }
                "waist_bow" => draw_sprite(d2d, sp, layer, layer_mat(body, layer, bx * 20.0, by * 7.0 + breath * -2.5, waist_bow_rot, 1.0 + breath * 0.012 - bx.abs() * 0.06, 1.0 + breath * 0.012, 0.0), layer.opacity),
                m if m.starts_with("mouth_") => {
                    let sy = if active_vol > 0.06 { 0.72 + jaw_val * 0.58 } else { 1.0 + breath * 0.02 };
                    let sx = (if active_vol > 0.06 { 0.94 + jaw_val * 0.12 } else { 1.0 }) * (1.0 - hx.abs() * 0.08);
                    let pushed = push_face();
                    draw_sprite(d2d, sp, layer, layer_mat(head, layer, hx * 15.0, hy * 10.5 + hx * hx * 2.0, 0.0, sx, sy, 0.0), layer.opacity);
                    pop_face(pushed);
                }
                "side_hair_L" => draw_sprite(d2d, sp, layer, layer_mat(head, layer, hx * 11.0, hy * 6.0, hair_side_rot + 0.012 * (t * 2.2).sin(), 1.0 + hx * 0.04, 1.0, 0.0), layer.opacity),
                "side_hair_R" => draw_sprite(d2d, sp, layer, layer_mat(head, layer, hx * 11.0, hy * 6.0, hair_side_rot - 0.012 * (t * 2.2 + 0.8).sin(), 1.0 - hx * 0.04, 1.0, 0.0), layer.opacity),
                "front_bangs" => {
                    let base_dx = hx * 15.0;
                    let base_dy = hy * 9.0;
                    let bsx = 1.0 - hx.abs() * 0.045;
                    let bsy = 1.0 + hy * 0.025;
                    let key_for = |suffix: &str| {
                        if pro_prefix.is_empty() {
                            suffix.to_string()
                        } else {
                            format!("{pro_prefix}_{suffix}")
                        }
                    };
                    let locks = (
                        self.pro(&key_for("bang_L")),
                        self.pro(&key_for("bang_C")),
                        self.pro(&key_for("bang_R")),
                    );
                    if let (Some((ll, ls)), Some((cl, cs)), Some((rl, rs))) = locks {
                        draw_sprite(d2d, ls, ll, layer_mat(head, ll, base_dx - hx * 1.5, base_dy, hair_front_rot * 1.05 + bang_l * 0.7, bsx * (1.0 + hx * 0.03), bsy, 0.0), ll.opacity);
                        draw_sprite(d2d, rs, rl, layer_mat(head, rl, base_dx - hx * 1.5, base_dy, hair_front_rot * 1.05 + bang_r * 0.7, bsx * (1.0 - hx * 0.03), bsy, 0.0), rl.opacity);
                        draw_sprite(d2d, cs, cl, layer_mat(head, cl, base_dx + hx * 2.5, base_dy, hair_front_rot * 0.85 + bang_c * 0.7, bsx, bsy, 0.0), cl.opacity);
                    } else {
                        draw_sprite(d2d, sp, layer, layer_mat(head, layer, base_dx, base_dy, hair_front_rot, bsx, bsy, 0.0), layer.opacity);
                    }
                    if let Some((al, asp)) = self.pro(&key_for("ahoge")) {
                        draw_sprite(d2d, asp, al, layer_mat(head, al, hx * 14.0, hy * 10.0, ahoge_rot, 1.0, 1.0 + ahoge_rot.abs() * 0.05, 0.0), al.opacity);
                    }
                }
                "eyebrow_L" | "eyebrow_R" => {
                    let lift = (if is_surprised { -8.0 } else { 0.0 }) + happy_squint * -5.5 + ey * 3.5 - lash_bounce * 1.2;
                    let (shx, shy, esx) = if r == "eyebrow_L" { (eye_shift_xl, eye_shift_yl, eye_sx_l) } else { (eye_shift_xr, eye_shift_yr, eye_sx_r) };
                    draw_sprite(d2d, sp, layer, layer_mat(head, layer, shx + ex * 2.0, shy + lift, 0.0, esx, eye_sy_pitch, 0.0), layer.opacity);
                }
                "head_crown" => draw_sprite(d2d, sp, layer, layer_mat(head, layer, hx * 13.0, hy * 11.0, hair_front_rot * 0.45, 1.0 - hx.abs() * 0.05, 1.0 + hy * 0.04, 0.0), layer.opacity),
                "head_front_acc" => draw_sprite(d2d, sp, layer, layer_mat(head, layer, hx * 16.0, hy * 9.0, hair_front_rot * 0.85, 1.0 - hx.abs() * 0.05, 1.0, 0.0), layer.opacity),
                "hair_acc_L" | "hair_orn_L" => draw_sprite(d2d, sp, layer, layer_mat(head, layer, hx * 11.0, hy * 6.0, hair_side_rot * 1.15, 1.0 + hx * 0.045, 1.0, 0.0), layer.opacity),
                "hair_acc_R" | "hair_orn_R" => draw_sprite(d2d, sp, layer, layer_mat(head, layer, hx * 11.0, hy * 6.0, hair_side_rot * 1.15, 1.0 - hx * 0.045, 1.0, 0.0), layer.opacity),
                _ => draw_sprite(d2d, sp, layer, layer_mat(body, layer, bx * 5.0, by * 3.0, 0.0, 1.0, 1.0, 0.0), layer.opacity),
            }
        }

        if sweat_a > 0.01 {
            if let Some((l, s)) = self.pro("face_sweat") {
                let slide = (t * 2.0).sin() * 2.5 + (1.0 - sweat_a) * -10.0;
                draw_sprite(d2d, s, l, layer_mat(head, l, hx * 15.0, hy * 9.0 + slide, 0.0, 1.0, 1.0, 0.0), sweat_a * l.opacity);
            }
        }
        drop(face_mask);

        let id_mat = Mat2D::identity().to_d2d();
        unsafe { d2d.SetTransform(&id_mat); }
        let mut i = self.particles.len();
        while i > 0 {
            i -= 1;
            let p = &mut self.particles[i];
            p.life += dt;
            if p.life >= p.max_life {
                self.particles.swap_remove(i);
                continue;
            }
            p.x += p.vx * dt;
            p.y += p.vy * dt;
            p.vy += 45.0 * dt;
            let a = (1.0 - p.life / p.max_life).clamp(0.0, 1.0);
            let (sx, sy) = self.last_view.char_to_client(p.x, p.y);
            let rad = (p.size * base_scale * 0.85).max(3.0);
            let brush = if p.pink { pink_brush } else { blue_brush };
            unsafe {
                brush.SetOpacity(a * 0.92);
                d2d.FillEllipse(
                    &D2D1_ELLIPSE {
                        point: D2D_POINT_2F { x: sx, y: sy },
                        radiusX: rad,
                        radiusY: rad * 0.42,
                    },
                    brush,
                );
                d2d.FillEllipse(
                    &D2D1_ELLIPSE {
                        point: D2D_POINT_2F { x: sx, y: sy },
                        radiusX: rad * 0.42,
                        radiusY: rad,
                    },
                    brush,
                );
            }
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn update_jelly_eye_gpu(
        &mut self,
        d2d: &ID2D1DeviceContext,
        side: &str,
        eye_dx: f32,
        eye_dy: f32,
        happy_squint: f32,
        t: f32,
        jelly_sq: f32,
        j_wob_x: f32,
        j_wob_y: f32,
        hi_x: f32,
        hi_y: f32,
        lash_bounce: f32,
    ) -> Option<D2D_RECT_F> {
        let sclera_role = if side == "L" { "eye_sclera_L" } else { "eye_sclera_R" };
        let iris_role = if side == "L" { "eye_iris_L" } else { "eye_iris_R" };
        let sclera = self.manifest.layers.iter().find(|l| l.role == sclera_role)?;
        let iris = self.manifest.layers.iter().find(|l| l.role == iris_role)?;
        let s_raw = self.raw_eyes.get(sclera_role)?;
        let i_raw = self.raw_eyes.get(iris_role)?;

        let close_amt = self.blink_val.max(happy_squint * 0.88);
        let open_ratio = ((1.0 - close_amt) + if close_amt < 0.08 { lash_bounce * 0.06 } else { 0.0 }).max(0.05);
        if open_ratio <= 0.08 {
            return None;
        }

        let sx_ratio = s_raw.w as f32 / sclera.w.max(1.0);
        let sy_ratio = s_raw.h as f32 / sclera.h.max(1.0);
        let ix_ratio = i_raw.w as f32 / iris.w.max(1.0);
        let iy_ratio = i_raw.h as f32 / iris.h.max(1.0);
        let pad_px = 6usize;
        let bw = s_raw.w + pad_px * 2;
        let bh = s_raw.h + pad_px * 2;

        let buf = if side == "L" { &mut self.eye_buf_l } else { &mut self.eye_buf_r };
        if buf.len() != bw * bh * 4 {
            buf.resize(bw * bh * 4, 0);
        } else {
            buf.fill(0);
        }

        let cx = sclera.px;
        let cy = sclera.py + if happy_squint > 0.1 { 6.0 } else { 12.0 };
        let sclera_sx = (1.0 - jelly_sq * 0.03).max(0.5);
        let sclera_sy = open_ratio;

        let iris_cx = iris.px - cx + eye_dx + j_wob_x;
        let iris_cy = iris.py - cy + eye_dy + j_wob_y;
        let micro = (t * 4.2 + if side == "L" { 0.0 } else { 0.4 }).sin() * 0.018;
        let excited = self.sp_pupil.x.clamp(0.85, 1.15);
        let j_sy = excited * (1.0 + jelly_sq * 0.14 + micro) / open_ratio.min(1.0).sqrt().max(0.48);
        let j_sx = excited * (1.0 - jelly_sq * 0.11 - micro * 0.7);
        let j_skew = j_wob_x * 0.016;

        let hx = iris_cx + hi_x;
        let hy = iris_cy + hi_y;
        let sparkle = 0.78 + 0.22 * (t * 5.6 + if side == "L" { 0.2 } else { 1.5 }).sin();
        let drop_x = hx - 11.0;
        let drop_y = hy - 13.0;
        let drop_rx = (6.2 * (1.0 - jelly_sq * 0.16)).max(2.0);
        let drop_ry = (4.4 * (1.0 + jelly_sq * 0.20)).max(2.0);
        let bead_x = hx + 10.0 + hi_x * 0.35;
        let bead_y = hy + 11.0 + hi_y * 0.35;
        let show_star = self.pet_timer > 0.0 || self.state.mood == "happy" || self.state.mood == "surprised";
        let star_alpha = if show_star {
            (if self.pet_timer > 0.0 { 0.85 } else { 0.40 }) * (0.65 + 0.35 * (t * 8.0).sin())
        } else {
            0.0
        };
        let star_x = hx + 12.0;
        let star_y = hy - 8.0;
        let star_r = if self.pet_timer > 0.0 { 4.8 } else { 3.2 };

        let pad_world_x = pad_px as f32 / sx_ratio;
        let pad_world_y = pad_px as f32 / sy_ratio;
        let ox = pad_world_x + (cx - sclera.x);
        let oy = pad_world_y + (cy - sclera.y);

        for py in 0..bh {
            let world_y = py as f32 / sy_ratio;
            let local_y = (world_y - oy) / sclera_sy;
            let sy_s = (local_y + (cy - sclera.y)) * sy_ratio;
            if sy_s < -1.0 || sy_s > s_raw.h as f32 {
                continue;
            }
            for px in 0..bw {
                let world_x = px as f32 / sx_ratio;
                let local_x = (world_x - ox) / sclera_sx;
                let sx_s = (local_x + (cx - sclera.x)) * sx_ratio;
                let sc = s_raw.sample_bilinear(sx_s, sy_s);
                if sc[3] < 2.0 {
                    continue;
                }
                let sa = sc[3] / 255.0;
                let mut r = sc[0];
                let mut g = sc[1];
                let mut b = sc[2];

                let dx_i = local_x - iris_cx;
                let dy_i = local_y - iris_cy;
                let unsheared_x = dx_i - j_skew * dy_i;
                let ix = (unsheared_x / j_sx + (iris.px - iris.x)) * ix_ratio;
                let iy = (dy_i / j_sy + (iris.py - iris.y)) * iy_ratio;
                let ic = i_raw.sample_bilinear(ix, iy);
                if ic[3] > 1.0 {
                    let ia = ic[3] / 255.0;
                    r = ic[0] * ia + r * (1.0 - ia);
                    g = ic[1] * ia + g * (1.0 - ia);
                    b = ic[2] * ia + b * (1.0 - ia);
                }

                // Soft upper-eyelid top shadow inside sclera
                let top_v = (sy_s / (s_raw.h as f32).max(1.0)).clamp(0.0, 1.0);
                let shad_band = (0.30 + close_amt * 0.22).clamp(0.18, 0.52);
                if top_v < shad_band {
                    let sf = (1.0 - top_v / shad_band).powf(1.45) * (0.26 + close_amt * 0.20);
                    r = r * (1.0 - sf) + 52.0 * sf;
                    g = g * (1.0 - sf) + 58.0 * sf;
                    b = b * (1.0 - sf) + 108.0 * sf;
                }

                let ddx = (local_x - drop_x) / drop_rx;
                let ddy = (local_y - drop_y) / drop_ry;
                let dd = ddx * ddx + ddy * ddy;
                if dd < 1.25 {
                    let cov = ((1.25 - dd) / 0.45).clamp(0.0, 1.0);
                    let ha = 0.72 * sparkle * cov;
                    r = 255.0 * ha + r * (1.0 - ha);
                    g = 255.0 * ha + g * (1.0 - ha);
                    b = 255.0 * ha + b * (1.0 - ha);
                }

                let bdx = local_x - bead_x;
                let bdy = local_y - bead_y;
                let bd = (bdx * bdx + bdy * bdy).sqrt();
                if bd < 3.4 {
                    let cov = ((3.4 - bd) / 1.1).clamp(0.0, 1.0);
                    let ha = 0.62 * sparkle * cov;
                    r = 235.0 * ha + r * (1.0 - ha);
                    g = 248.0 * ha + g * (1.0 - ha);
                    b = 255.0 * ha + b * (1.0 - ha);
                }

                if star_alpha > 0.01 {
                    let sdx = (local_x - star_x).abs();
                    let sdy = (local_y - star_y).abs();
                    let diamond = (sdx + sdy) / star_r;
                    let cross = (sdx.min(sdy) * 2.8 + sdx.max(sdy)) / star_r;
                    let d = diamond.min(cross);
                    if d < 1.0 {
                        let ha = star_alpha * (1.0 - d).clamp(0.0, 1.0);
                        r = 255.0 * ha + r * (1.0 - ha);
                        g = 255.0 * ha + g * (1.0 - ha);
                        b = 255.0 * ha + b * (1.0 - ha);
                    }
                }

                let idx = (py * bw + px) * 4;
                buf[idx] = (b * sa).clamp(0.0, 255.0) as u8;
                buf[idx + 1] = (g * sa).clamp(0.0, 255.0) as u8;
                buf[idx + 2] = (r * sa).clamp(0.0, 255.0) as u8;
                buf[idx + 3] = (sa * 255.0).clamp(0.0, 255.0) as u8;
            }
        }

        let slot = if side == "L" { &mut self.eye_bmp_l } else { &mut self.eye_bmp_r };
        let pitch = (bw * 4) as u32;
        if slot.as_ref().map(|(_, w, h)| (*w, *h)) != Some((bw as u32, bh as u32)) {
            let props = D2D1_BITMAP_PROPERTIES1 {
                pixelFormat: D2D1_PIXEL_FORMAT {
                    format: DXGI_FORMAT_B8G8R8A8_UNORM,
                    alphaMode: D2D1_ALPHA_MODE_PREMULTIPLIED,
                },
                dpiX: 96.0,
                dpiY: 96.0,
                bitmapOptions: D2D1_BITMAP_OPTIONS_NONE,
                ..Default::default()
            };
            let bmp = unsafe {
                d2d.CreateBitmap(
                    D2D_SIZE_U { width: bw as u32, height: bh as u32 },
                    Some(buf.as_ptr() as _),
                    pitch,
                    &props,
                )
            }
            .ok()?;
            *slot = Some((bmp, bw as u32, bh as u32));
        } else if let Some((bmp, _, _)) = slot.as_ref() {
            let _ = unsafe { bmp.CopyFromMemory(None, buf.as_ptr() as _, pitch) };
        }

        let left = sclera.x - pad_world_x;
        let top = sclera.y - pad_world_y;
        Some(D2D_RECT_F {
            left,
            top,
            right: left + bw as f32 / sx_ratio,
            bottom: top + bh as f32 / sy_ratio,
        })
    }
}

struct MaskBrush {
    brush: ID2D1Brush,
}

fn make_mask(d2d: &ID2D1DeviceContext, sp: &GpuSprite, layer: &LayerDef, mat: Mat2D) -> Option<MaskBrush> {
    let props = D2D1_BITMAP_BRUSH_PROPERTIES1 {
        extendModeX: D2D1_EXTEND_MODE_CLAMP,
        extendModeY: D2D1_EXTEND_MODE_CLAMP,
        interpolationMode: D2D1_INTERPOLATION_MODE_LINEAR,
    };
    let bb: ID2D1BitmapBrush1 = unsafe { d2d.CreateBitmapBrush(&sp.bitmap, Some(&props), None).ok()? };
    let x0 = layer.x - layer.px + sp.crop_ox;
    let y0 = layer.y - layer.py + sp.crop_oy;
    let sx = sp.crop_w / sp.bmp_w.max(1.0);
    let sy = sp.crop_h / sp.bmp_h.max(1.0);
    let bmat = mat.pre_translate(x0, y0).pre_scale(sx, sy).to_d2d();
    unsafe { bb.SetTransform(&bmat); }
    let brush: ID2D1Brush = bb.cast().ok()?;
    Some(MaskBrush { brush })
}

fn push_mask(d2d: &ID2D1DeviceContext, mask: &MaskBrush) -> bool {
    let id_m = Mat2D::identity().to_d2d();
    let mut params = D2D1_LAYER_PARAMETERS1 {
        contentBounds: D2D_RECT_F {
            left: f32::NEG_INFINITY,
            top: f32::NEG_INFINITY,
            right: f32::INFINITY,
            bottom: f32::INFINITY,
        },
        geometricMask: std::mem::ManuallyDrop::new(None),
        maskAntialiasMode: D2D1_ANTIALIAS_MODE_PER_PRIMITIVE,
        maskTransform: id_m,
        opacity: 1.0,
        opacityBrush: std::mem::ManuallyDrop::new(Some(mask.brush.clone())),
        layerOptions: D2D1_LAYER_OPTIONS1_NONE,
    };
    unsafe {
        d2d.SetTransform(&id_m);
        d2d.PushLayer(&params, None);
        std::mem::ManuallyDrop::drop(&mut params.opacityBrush);
        std::mem::ManuallyDrop::drop(&mut params.geometricMask);
    }
    true
}

#[inline]
fn draw_sprite(
    d2d: &ID2D1DeviceContext,
    sp: &GpuSprite,
    layer: &LayerDef,
    xform: Mat2D,
    opacity: f32,
) {
    if opacity <= 0.005 {
        return;
    }
    let x0 = layer.x - layer.px + sp.crop_ox;
    let y0 = layer.y - layer.py + sp.crop_oy;
    let dst_rc = D2D_RECT_F {
        left: x0,
        top: y0,
        right: x0 + sp.crop_w,
        bottom: y0 + sp.crop_h,
    };
    let m = xform.to_d2d();
    unsafe {
        d2d.SetTransform(&m);
        d2d.DrawBitmap(&sp.bitmap, Some(&dst_rc), opacity, D2D1_INTERPOLATION_MODE_LINEAR, None, None);
    }
}

#[allow(clippy::too_many_arguments)]
fn draw_warped<F: Fn(f32) -> f32>(
    d2d: &ID2D1DeviceContext,
    sp: &GpuSprite,
    layer: &LayerDef,
    base_mat: Mat2D,
    opacity: f32,
    strips: usize,
    root_at_top: bool,
    root_y: f32,
    curve: &F,
) {
    if opacity <= 0.005 {
        return;
    }
    let n = strips.max(1);
    let x0 = layer.x - layer.px + sp.crop_ox;
    let y0 = layer.y - layer.py + sp.crop_oy;
    let w = sp.crop_w;
    let h = sp.crop_h;
    let top_canvas = layer.y + sp.crop_oy;
    let bot_canvas = top_canvas + h;
    let span = if root_at_top {
        (bot_canvas - root_y).max(1.0)
    } else {
        (root_y - top_canvas).max(1.0)
    };
    let overlap_dst = 4.5f32;
    let overlap_src = overlap_dst * (sp.bmp_h / h.max(1.0));

    for k in 0..n {
        let t0 = k as f32 / n as f32;
        let t1 = (k + 1) as f32 / n as f32;
        let dy0 = y0 + t0 * h;
        let dy1 = y0 + t1 * h;
        let ym = 0.5 * (dy0 + dy1);
        let cy0 = layer.py + dy0;
        let cy1 = layer.py + dy1;
        let v0 = if root_at_top {
            ((cy0 - root_y) / span).clamp(0.0, 1.0)
        } else {
            ((root_y - cy0) / span).clamp(0.0, 1.0)
        };
        let v1 = if root_at_top {
            ((cy1 - root_y) / span).clamp(0.0, 1.0)
        } else {
            ((root_y - cy1) / span).clamp(0.0, 1.0)
        };
        let dx0 = curve(v0);
        let dx1 = curve(v1);
        let dx_mid = 0.5 * (dx0 + dx1);
        let kx = ((dx1 - dx0) / (dy1 - dy0).max(1.0)).clamp(-0.36, 0.36);

        let dst_rc = D2D_RECT_F {
            left: x0,
            top: dy0,
            right: x0 + w,
            bottom: if k + 1 < n { dy1 + overlap_dst } else { dy1 },
        };
        let src_rc = D2D_RECT_F {
            left: 0.0,
            top: t0 * sp.bmp_h,
            right: sp.bmp_w,
            bottom: if k + 1 < n {
                (t1 * sp.bmp_h + overlap_src).min(sp.bmp_h)
            } else {
                sp.bmp_h
            },
        };
        let m = base_mat
            .pre_translate(dx_mid, ym)
            .pre_skew_x(kx)
            .pre_translate(0.0, -ym)
            .to_d2d();
        unsafe {
            d2d.SetTransform(&m);
            d2d.DrawBitmap(
                &sp.bitmap,
                Some(&dst_rc),
                opacity,
                D2D1_INTERPOLATION_MODE_LINEAR,
                Some(&src_rc),
                None,
            );
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn draw_lash_d2d(
    d2d: &ID2D1DeviceContext,
    sprites: &HashMap<String, GpuSprite>,
    lash: &LayerDef,
    frame: Mat2D,
    is_l: bool,
    blink_val: f32,
    happy_squint: f32,
    lash_bounce: f32,
    alpha_mul: f32,
) {
    if alpha_mul <= 0.005 {
        return;
    }
    let Some(sp) = sprites.get(&lash.id) else { return; };
    let close = blink_val.max(happy_squint * 0.85);
    let drop_y = close * 32.0 - lash_bounce * 3.8;
    let sy = 1.0 - close * 0.42 + lash_bounce * 0.05;
    let sx = 1.0 + blink_val * 0.03;
    let sign = if is_l { 1.0 } else { -1.0 };
    let rot = sign * (happy_squint * -0.09 + blink_val * 0.05 - lash_bounce * 0.025);
    let m = layer_mat(frame, lash, 0.0, drop_y, rot, sx, sy, 0.0);
    draw_sprite(d2d, sp, lash, m, lash.opacity * alpha_mul);
}

#[inline]
fn layer_mat(
    parent: Mat2D,
    layer: &LayerDef,
    dx: f32,
    dy: f32,
    rot_rad: f32,
    sx: f32,
    sy: f32,
    skew_x: f32,
) -> Mat2D {
    let mut m = parent.pre_translate(layer.px + dx, layer.py + dy);
    if rot_rad.abs() > 1e-5 {
        m = m.pre_rotate(rot_rad);
    }
    if skew_x.abs() > 1e-5 {
        m = m.pre_skew_x(skew_x);
    }
    if (sx - 1.0).abs() > 1e-5 || (sy - 1.0).abs() > 1e-5 {
        m = m.pre_scale(sx, sy);
    }
    m
}
