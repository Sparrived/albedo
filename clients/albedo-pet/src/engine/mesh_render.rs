use super::d2d_render::FramePose;
use super::rig_3d::{Rig3DFrame, RigSurface};
use super::{GpuSprite, PetEngine};
use crate::manifest::LayerDef;
use crate::math::smoothstep;
use crate::platform::d2d_host::D2dHost;
use crate::platform::d3d_mesh::{
    update_dynamic_bgra_tex, D3dMeshRenderer, MaskSource, MaskTarget, MeshVert,
};
use windows::Win32::Graphics::Direct2D::Common::D2D_RECT_F;
use windows::Win32::Graphics::Direct3D11::{
    ID3D11Device, ID3D11DeviceContext, ID3D11RenderTargetView, ID3D11ShaderResourceView,
};

/// 2D local animation applied in rest canvas space BEFORE 9-point perspective warp & 3D projection.
#[derive(Debug, Clone, Copy)]
struct LocalAnim {
    px: f32,
    py: f32,
    dx: f32,
    dy: f32,
    sin_r: f32,
    cos_r: f32,
    sx: f32,
    sy: f32,
}

impl LocalAnim {
    #[inline]
    fn new(px: f32, py: f32, dx: f32, dy: f32, rot: f32, sx: f32, sy: f32) -> Self {
        let (sin_r, cos_r) = rot.sin_cos();
        Self { px, py, dx, dy, sin_r, cos_r, sx, sy }
    }

    #[inline]
    fn identity(px: f32, py: f32) -> Self {
        Self { px, py, dx: 0.0, dy: 0.0, sin_r: 0.0, cos_r: 1.0, sx: 1.0, sy: 1.0 }
    }

    #[inline]
    fn apply(&self, x: f32, y: f32) -> (f32, f32) {
        let lx = (x - self.px) * self.sx;
        let ly = (y - self.py) * self.sy;
        (
            self.px + self.dx + lx * self.cos_r - ly * self.sin_r,
            self.py + self.dy + lx * self.sin_r + ly * self.cos_r,
        )
    }
}

/// Optional vertical bend/wave deformation in rest canvas space (used for ears, tail, hair, skirt).
struct WaveCurve<'a> {
    root_at_top: bool,
    root_y: f32,
    span: f32,
    f: &'a dyn Fn(f32) -> f32,
}

impl PetEngine {
    /// Full GPU v3 9-axis perspective subdivided-mesh pass on D3D11 (with dynamic anime cel-shading
    /// and automatic optional anatomy roles: `neck_cylinder`, `head_base_clean`, `nose`,
    /// `*_ear_outer/inner_L/R`, `*_cranium_back`).
    pub fn step_and_render_3d(
        &mut self,
        gpu: &mut D2dHost,
        win_w: f32,
        win_h: f32,
        dt_raw: f32,
        perspective_strength: f32,
    ) -> Option<(f32, f32)> {
        let p = self.step_physics(win_w, win_h, dt_raw);

        let eye_rect_l = self.update_jelly_eye_d3d(&gpu.d3d_device, &gpu.d3d_ctx, "L", &p);
        let eye_rect_r = self.update_jelly_eye_d3d(&gpu.d3d_device, &gpu.d3d_ctx, "R", &p);

        let main_rtv = gpu.main_rtv.clone()?;
        let device = gpu.d3d_device.clone();
        let ctx = gpu.d3d_ctx.clone();
        let mesh = gpu.mesh.as_mut()?;

        let rig = Rig3DFrame::new(
            &self.manifest,
            self.last_view,
            win_w,
            win_h,
            p.hx,
            p.hy,
            p.hz,
            p.bx,
            p.by,
            p.bz,
            p.breath,
            p.breath_delayed,
            perspective_strength,
        )
        .with_groove(p.groove_x, p.groove_y);

        mesh.begin_pass(&ctx, &main_rtv);

        let pro_mouth = self.pro("mouth_inner").is_some()
            && self.pro("mouth_teeth").is_some()
            && self.pro("mouth_tongue").is_some();
        let pro_prefix = self.manifest.pro_prefix_for_hair(&self.state.hair).to_string();
        let bang_shad_id = format!("__bang_shadow_{}", self.state.hair);
        let key_for = |suffix: &str| {
            if pro_prefix.is_empty() { suffix.to_string() } else { format!("{pro_prefix}_{suffix}") }
        };

        let mut drew_eye_l = false;
        let mut drew_eye_r = false;
        let mut drew_mouth = false;
        let mut has_face_mask = false;

        let eye_sock_dx = p.eye_dx * 0.16;
        let eye_sock_dy = p.eye_dy * 0.14;

        for layer in &self.manifest.layers {
            let r = layer.role.as_str();

            if pro_mouth && r.starts_with("mouth_") {
                if !drew_mouth {
                    drew_mouth = true;
                    let fmask = if has_face_mask { MaskSource::FaceMask } else { MaskSource::None };
                    self.draw_pro_mouth_3d(mesh, &device, &ctx, &main_rtv, &rig, &p, fmask);
                }
                continue;
            }

            if !self.is_layer_visible(layer) {
                continue;
            }

            if r == "eye_sclera_L" || r == "eye_sclera_R" {
                let is_l = r == "eye_sclera_L";
                let fmask = if has_face_mask { MaskSource::FaceMask } else { MaskSource::None };
                let jelly_a = 1.0 - p.smile_w;
                let eye_rect = if is_l { eye_rect_l } else { eye_rect_r };
                let eye_srv = if is_l {
                    self.eye_tex_l.as_ref().map(|(_, s, _, _)| s)
                } else {
                    self.eye_tex_r.as_ref().map(|(_, s, _, _)| s)
                };
                let eye_surf = RigSurface::for_role(r, None);
                // Asymmetric 9-axis perspective eye coupling: gentle roll & far-eye vertical openness
                let far_factor = if is_l { (-p.hx).max(0.0) } else { p.hx.max(0.0) };
                let eye_persp_rot = if is_l { -p.hx * 0.032 } else { -p.hx * 0.032 };
                let eye_persp_sx = 1.0 - far_factor * 0.08;
                let eye_persp_sy = 1.0 + p.hy.max(0.0) * 0.03;

                if jelly_a > 0.01 {
                    if let (Some(srv), Some(rc)) = (eye_srv, eye_rect) {
                        let anim = LocalAnim::new(
                            layer.px, layer.py,
                            eye_sock_dx, eye_sock_dy,
                            eye_persp_rot, eye_persp_sx, eye_persp_sy,
                        );
                        draw_rect_mesh(
                            mesh, &device, &ctx, &main_rtv, &rig,
                            rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top,
                            6, 6, anim, None, eye_surf, layer.z_offset,
                            srv, MaskTarget::Main, fmask, jelly_a,
                        );
                    }
                }
                if p.star_a > 0.01 && eye_rect.is_some() {
                    let key = if is_l { "eye_star_fx_L" } else { "eye_star_fx_R" };
                    if let Some((l, s)) = self.pro(key) {
                        if let Some(ref srv) = s.srv {
                            let ph = if is_l { 0.0 } else { 1.3 };
                            let pulse = 0.88 + 0.10 * (p.t * 5.0 + ph).sin();
                            let anim = LocalAnim::new(
                                l.px, l.py,
                                eye_sock_dx + p.eye_dx + p.j_wob_x * 0.8,
                                eye_sock_dy + p.eye_dy + p.j_wob_y * 0.8,
                                (p.t * 1.3 + ph).sin() * 0.14 + eye_persp_rot,
                                pulse * eye_persp_sx, pulse * eye_persp_sy,
                            );
                            draw_layer_mesh(
                                mesh, &device, &ctx, &main_rtv, &rig, l, s, srv,
                                Some(key), anim, None, MaskTarget::Main, fmask, p.star_a,
                            );
                        }
                    }
                }
                let lash_role = if is_l { "eye_lash_L" } else { "eye_lash_R" };
                if let Some(lash) = self.manifest.layers.iter().find(|l| l.role == lash_role) {
                    if let Some(lsp) = self.sprites.get(&lash.id) {
                        if let Some(ref srv) = lsp.srv {
                            let alpha = lash.opacity * (1.0 - p.smile_w);
                            if alpha > 0.005 {
                                let close = self.blink_val.max(p.happy_squint * 0.85);
                                let drop_y = close * 32.0 - p.lash_bounce * 3.8 - p.hy.max(0.0) * 2.5;
                                let sy = (1.0 - close * 0.42 + p.lash_bounce * 0.05) * eye_persp_sy;
                                let sx = (1.0 + self.blink_val * 0.03) * eye_persp_sx;
                                let sign = if is_l { 1.0 } else { -1.0 };
                                let rot = sign * (p.happy_squint * -0.09 + self.blink_val * 0.05 - p.lash_bounce * 0.025)
                                    + eye_persp_rot;
                                let anim = LocalAnim::new(lash.px, lash.py, eye_sock_dx, eye_sock_dy + drop_y, rot, sx, sy);
                                draw_layer_mesh(
                                    mesh, &device, &ctx, &main_rtv, &rig, lash, lsp, srv,
                                    None, anim, None, MaskTarget::Main, fmask, alpha,
                                );
                            }
                        }
                    }
                }
                let lower_a = p.happy_squint * 0.45 * (1.0 - p.smile_w);
                if lower_a > 0.02 {
                    let key = if is_l { "eye_lower_L" } else { "eye_lower_R" };
                    if let Some((l, s)) = self.pro(key) {
                        if let Some(ref srv) = s.srv {
                            let lift = -p.happy_squint * 4.5 - self.blink_val * 2.5;
                            let anim = LocalAnim::new(
                                l.px, l.py,
                                eye_sock_dx + p.eye_dx * 0.2,
                                eye_sock_dy + lift,
                                eye_persp_rot, eye_persp_sx, 1.0 - p.happy_squint * 0.12,
                            );
                            draw_layer_mesh(
                                mesh, &device, &ctx, &main_rtv, &rig, l, s, srv,
                                Some(key), anim, None, MaskTarget::Main, fmask, lower_a * l.opacity,
                            );
                        }
                    }
                }
                if p.smile_w > 0.01 {
                    let key = if is_l { "eye_smile_L" } else { "eye_smile_R" };
                    if let Some((l, s)) = self.pro(key) {
                        if let Some(ref srv) = s.srv {
                            let bounce = 1.0 + (p.t * 7.0).sin() * 0.03;
                            let anim = LocalAnim::new(l.px, l.py, eye_sock_dx, eye_sock_dy, eye_persp_rot, eye_persp_sx, bounce);
                            draw_layer_mesh(
                                mesh, &device, &ctx, &main_rtv, &rig, l, s, srv,
                                Some(key), anim, None, MaskTarget::Main, fmask, p.smile_w * l.opacity,
                            );
                        }
                    }
                }
                if is_l { drew_eye_l = true; } else { drew_eye_r = true; }
                continue;
            }
            if (r == "eye_iris_L" || r == "eye_lash_L") && drew_eye_l { continue; }
            if (r == "eye_iris_R" || r == "eye_lash_R") && drew_eye_r { continue; }

            let Some(sp) = self.sprites.get(&layer.id) else { continue; };
            let Some(ref srv) = sp.srv else { continue; };

            match r {
                "head_base" => {
                    // 1. Optional independent 3D cranium-back hair dome (reveals lush crown volume on look-down!)
                    let k_cranium = key_for("cranium_back");
                    if let Some((cl, cs)) = self.pro(&k_cranium) {
                        if let Some(ref csrv) = cs.srv {
                            // Subtle lift on look-down so top of head fills out naturally
                            let c_dy = -p.hy.max(0.0) * 10.0 + p.hy.min(0.0) * -6.0;
                            let anim = LocalAnim::new(cl.px, cl.py, 0.0, c_dy, p.hair_front_rot * 0.35, 1.0, 1.0);
                            draw_layer_mesh(
                                mesh, &device, &ctx, &main_rtv, &rig, cl, cs, csrv,
                                Some(&k_cranium), anim, None, MaskTarget::Main, MaskSource::None, cl.opacity,
                            );
                        }
                    }

                    // 2. Optional independent 3D neck cylinder (Body-attached, real-time chin-cast shadow!)
                    let has_clean_head = self.pro("neck_cylinder").is_some() && self.pro("head_base_clean").is_some();
                    if has_clean_head {
                        if let Some((nl, ns)) = self.pro("neck_cylinder") {
                            if let Some(ref nsrv) = ns.srv {
                                let anim = LocalAnim::new(nl.px, nl.py, 0.0, p.breath * -1.0, 0.0, 1.0, 1.0);
                                draw_layer_mesh(
                                    mesh, &device, &ctx, &main_rtv, &rig, nl, ns, nsrv,
                                    Some("neck_cylinder"), anim, None, MaskTarget::Main, MaskSource::None, nl.opacity,
                                );
                            }
                        }
                    }

                    // 3. Head base (prefer chin-trimmed `head_base_clean` when paired with `neck_cylinder`)
                    let (hl, hsp, hsrv, hkey) = if has_clean_head {
                        if let Some((cl, cs)) = self.pro("head_base_clean") {
                            if let Some(ref csrv) = cs.srv {
                                (cl, cs, csrv, Some("head_base_clean"))
                            } else {
                                (layer, sp, srv, None)
                            }
                        } else {
                            (layer, sp, srv, None)
                        }
                    } else {
                        (layer, sp, srv, None)
                    };

                    let anim = LocalAnim::identity(hl.px, hl.py);
                    let (cols, rows) = RigSurface::default_grid(hl, hkey);
                    let surf = RigSurface::for_role("head_base", hkey);
                    build_layer_mesh(mesh, &rig, hl, hsp, cols, rows, anim, None, surf);
                    mesh.upload_and_draw(&device, &ctx, &main_rtv, hsrv, MaskTarget::Main, MaskSource::None, hl.opacity);
                    mesh.draw_bound(&ctx, &main_rtv, hsrv, MaskTarget::FaceMask, MaskSource::None, 1.0);
                    has_face_mask = true;

                    // 4. Optional independent 3D nose apex (highest Z point on face dome!)
                    if let Some((nl, ns)) = self.pro("nose") {
                        if let Some(ref nsrv) = ns.srv {
                            let anim = LocalAnim::identity(nl.px, nl.py);
                            draw_layer_mesh(
                                mesh, &device, &ctx, &main_rtv, &rig, nl, ns, nsrv,
                                Some("nose"), anim, None, MaskTarget::Main, MaskSource::FaceMask, nl.opacity,
                            );
                        }
                    }

                    // 5. Face blush clipped to 3D head contour
                    if p.blush_a > 0.01 {
                        if let Some((bl, bs)) = self.pro("face_blush") {
                            if let Some(ref bsrv) = bs.srv {
                                let anim = LocalAnim::identity(bl.px, bl.py);
                                draw_layer_mesh(
                                    mesh, &device, &ctx, &main_rtv, &rig, bl, bs, bsrv,
                                    Some("face_blush"), anim, None, MaskTarget::Main, MaskSource::FaceMask,
                                    p.blush_a * 0.65 * bl.opacity,
                                );
                            }
                        }
                    }

                    // 6. Floating bang shadow on forehead (deepens & lowers gently on look-down!)
                    let front_bangs_def = self.manifest.layers.iter().find(|l| l.role == "front_bangs" && self.is_layer_visible(l));
                    if let (Some(fb), Some(ss)) = (front_bangs_def, self.sprites.get(&bang_shad_id)) {
                        if let Some(ref ssrv) = ss.srv {
                            let shad_dy = 9.0 + p.hy * 4.0;
                            let shad_op = (1.0 + p.hy.max(0.0) * 0.25).clamp(0.75, 1.25).min(1.0);
                            let anim = LocalAnim::new(
                                fb.px, fb.py, 0.0, shad_dy,
                                p.hair_front_rot * 0.85 + p.bang_c * 0.5,
                                1.0, 1.0,
                            );
                            let surf = RigSurface::for_role("bang_shadow", None);
                            build_layer_mesh(mesh, &rig, fb, ss, 8, 8, anim, None, surf);
                            mesh.upload_and_draw(&device, &ctx, &main_rtv, ssrv, MaskTarget::Main, MaskSource::FaceMask, shad_op);
                        }
                    }
                }
                "torso_front" | "torso_base" | "torso_back" => {
                    let bsx = 1.0 + p.breath * 0.004;
                    let bsy = 1.0 + p.breath * 0.008;
                    if layer.id == "g_corset_skirt"
                        && self.pro("g_bodice_core").is_some()
                        && self.pro("g_skirt_front_petti").is_some()
                        && self.pro("g_skirt_flap_L").is_some()
                        && self.pro("g_skirt_flap_R").is_some()
                        && self.pro("g_chest_brooch").is_some()
                    {
                        let lag = (-p.body_vx * 10.0).clamp(-22.0, 22.0);
                        if let Some((pl, ps)) = self.pro("g_skirt_front_petti") {
                            if let Some(ref psrv) = ps.srv {
                                let anim = LocalAnim::new(pl.px, pl.py, 0.0, 0.0, p.skirt_rot * 0.45, bsx, bsy);
                                let span = (pl.y + ps.crop_oy + ps.crop_h - pl.py).max(1.0);
                                let wf = |v: f32| (7.5 * (p.t * 1.65 - v * 2.1).sin() + lag * 0.8) * v.powf(1.4);
                                let wave = WaveCurve { root_at_top: true, root_y: pl.py, span, f: &wf };
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, pl, ps, psrv, Some("g_skirt_front_petti"), anim, Some(&wave), MaskTarget::Main, MaskSource::None, pl.opacity);
                            }
                        }
                        if let Some((bl, bs)) = self.pro("g_bodice_core") {
                            if let Some(ref bsrv) = bs.srv {
                                let anim = LocalAnim::new(bl.px, bl.py, 0.0, 0.0, 0.0, bsx, bsy);
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, bl, bs, bsrv, Some("g_bodice_core"), anim, None, MaskTarget::Main, MaskSource::None, bl.opacity);
                            }
                        }
                        if let Some((fl, fs)) = self.pro("g_skirt_flap_L") {
                            if let Some(ref fsrv) = fs.srv {
                                let anim = LocalAnim::new(fl.px, fl.py, 0.0, 0.0, p.flap_l, bsx, bsy);
                                let span = (fl.y + fs.crop_oy + fs.crop_h - fl.py).max(1.0);
                                let wf = |v: f32| (9.0 * (p.t * 1.8 - v * 2.2).sin() + lag) * v.powf(1.45);
                                let wave = WaveCurve { root_at_top: true, root_y: fl.py, span, f: &wf };
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, fl, fs, fsrv, Some("g_skirt_flap_L"), anim, Some(&wave), MaskTarget::Main, MaskSource::None, fl.opacity);
                            }
                        }
                        if let Some((fr, fs)) = self.pro("g_skirt_flap_R") {
                            if let Some(ref fsrv) = fs.srv {
                                let anim = LocalAnim::new(fr.px, fr.py, 0.0, 0.0, p.flap_r, bsx, bsy);
                                let span = (fr.y + fs.crop_oy + fs.crop_h - fr.py).max(1.0);
                                let wf = |v: f32| (9.0 * (p.t * 1.8 - v * 2.2 + 0.9).sin() + lag) * v.powf(1.45);
                                let wave = WaveCurve { root_at_top: true, root_y: fr.py, span, f: &wf };
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, fr, fs, fsrv, Some("g_skirt_flap_R"), anim, Some(&wave), MaskTarget::Main, MaskSource::None, fr.opacity);
                            }
                        }
                        if let Some((br, bs)) = self.pro("g_chest_brooch") {
                            if let Some(ref bsrv) = bs.srv {
                                let anim = LocalAnim::new(br.px, br.py, 0.0, p.breath * -1.5, p.brooch_rot, bsx, bsy);
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, br, bs, bsrv, Some("g_chest_brooch"), anim, None, MaskTarget::Main, MaskSource::None, br.opacity);
                            }
                        }
                    } else if layer.id == "c_shorts" && self.pro("c_shorts_clean").is_some() {
                        if let Some((sl, ss)) = self.pro("c_shorts_clean") {
                            if let Some(ref ssrv) = ss.srv {
                                let anim = LocalAnim::new(sl.px, sl.py, 0.0, 0.0, 0.0, bsx, bsy);
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, sl, ss, ssrv, Some("c_shorts_clean"), anim, None, MaskTarget::Main, MaskSource::None, sl.opacity);
                            }
                        }
                        if let Some((rl, rs)) = self.pro("c_waist_ribbon") {
                            if let Some(ref rsrv) = rs.srv {
                                let anim = LocalAnim::new(rl.px, rl.py, 0.0, 0.0, p.ribbon_l * 0.85, bsx, bsy);
                                let span = (rl.y + rs.crop_oy + rs.crop_h - rl.py).max(1.0);
                                let wf = |v: f32| (8.0 * (p.t * 1.9 - v * 2.2).sin() - p.body_vx * 10.0) * v.powf(1.45);
                                let wave = WaveCurve { root_at_top: true, root_y: rl.py, span, f: &wf };
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, rl, rs, rsrv, Some("c_waist_ribbon"), anim, Some(&wave), MaskTarget::Main, MaskSource::None, rl.opacity);
                            }
                        }
                        if let Some((fl, fs)) = self.pro("c_shorts_fish") {
                            if let Some(ref fsrv) = fs.srv {
                                let anim = LocalAnim::new(fl.px, fl.py, 0.0, 0.0, p.chain_r * 0.95, bsx, bsy);
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, fl, fs, fsrv, Some("c_shorts_fish"), anim, None, MaskTarget::Main, MaskSource::None, fl.opacity);
                            }
                        }
                    } else {
                        let anim = LocalAnim::new(layer.px, layer.py, 0.0, 0.0, 0.0, bsx, bsy);
                        draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, layer, sp, srv, None, anim, None, MaskTarget::Main, MaskSource::None, layer.opacity);
                    }
                }
                "ear_L" | "ear_R" => {
                    let is_l = r == "ear_L";
                    let side = if is_l { "L" } else { "R" };
                    let (e_rot, e_sq, e_bend) = if is_l {
                        (p.ear_rot_l, p.ear_sq_l, p.ear_bend_l)
                    } else {
                        (p.ear_rot_r, p.ear_sq_r, p.ear_bend_r)
                    };
                    let sx = 1.0 - e_sq * 0.42;
                    let sy = 1.0 + e_sq * 0.52;
                    let bend_fn = |v: f32| -e_bend * 220.0 * v.powf(1.6);

                    // Prefer 2-layer 3D hollow cat ears (`*_ear_outer` + `*_ear_inner`) when available!
                    let k_out = key_for(&format!("ear_outer_{side}"));
                    let k_in = key_for(&format!("ear_inner_{side}"));
                    if let (Some((ol, osp)), Some((il, isp))) = (self.pro(&k_out), self.pro(&k_in)) {
                        if let (Some(ref osrv), Some(ref isrv)) = (&osp.srv, &isp.srv) {
                            let anim_o = LocalAnim::new(ol.px, ol.py, 0.0, 0.0, e_rot, sx, sy);
                            let span_o = (ol.py - (ol.y + osp.crop_oy)).max(1.0);
                            let wave_o = WaveCurve { root_at_top: false, root_y: ol.py, span: span_o, f: &bend_fn };
                            draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, ol, osp, osrv, Some(&k_out), anim_o, Some(&wave_o), MaskTarget::Main, MaskSource::None, ol.opacity);

                            // Inner plush fur slides subtly inside outer shell with 3D Z-separation!
                            let in_dx = p.hx * 4.5;
                            let in_dy = p.hy * 3.0;
                            let anim_i = LocalAnim::new(il.px, il.py, in_dx, in_dy, e_rot, sx, sy);
                            let span_i = (il.py - (il.y + isp.crop_oy)).max(1.0);
                            let wave_i = WaveCurve { root_at_top: false, root_y: il.py, span: span_i, f: &bend_fn };
                            draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, il, isp, isrv, Some(&k_in), anim_i, Some(&wave_i), MaskTarget::Main, MaskSource::None, il.opacity);
                            continue;
                        }
                    }

                    let anim = LocalAnim::new(layer.px, layer.py, 0.0, 0.0, e_rot, sx, sy);
                    let span = (layer.py - (layer.y + sp.crop_oy)).max(1.0);
                    let wave = WaveCurve { root_at_top: false, root_y: layer.py, span, f: &bend_fn };
                    draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, layer, sp, srv, None, anim, Some(&wave), MaskTarget::Main, MaskSource::None, layer.opacity);
                }
                "tail" => {
                    let lag = (-p.body_vx * 24.0).clamp(-36.0, 36.0);
                    let anim = LocalAnim::new(layer.px, layer.py, 0.0, 0.0, p.tail_rot - p.bx * 0.05, 1.0, 1.0);
                    let bot_canvas = layer.y + sp.crop_oy + sp.crop_h;
                    let span = (bot_canvas - layer.py).max(1.0);
                    let wave_fn = |v: f32| p.tail_wave_a * (p.tail_phase - v * 2.6).sin() * v.powf(1.5) + lag * v.powf(1.3);
                    let wave = WaveCurve { root_at_top: true, root_y: layer.py, span, f: &wave_fn };
                    draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, layer, sp, srv, None, anim, Some(&wave), MaskTarget::Main, MaskSource::None, layer.opacity);
                    if layer.id == "c_tail" {
                        if let Some((cl, cs)) = self.pro("c_tail_charm") {
                            if let Some(ref csrv) = cs.srv {
                                let dx_t = wave_fn(0.42);
                                let canim = LocalAnim::new(cl.px, cl.py, dx_t, 0.0, p.tail_rot * 0.8 + p.chain_r * 1.15, 1.0, 1.0);
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, cl, cs, csrv, Some("c_tail_charm"), canim, None, MaskTarget::Main, MaskSource::None, cl.opacity);
                            }
                        }
                    }
                }
                "skirt_back" => {
                    let lag = (-p.body_vx * 11.0).clamp(-22.0, 22.0);
                    let anim = LocalAnim::new(
                        layer.px, layer.py, 0.0, p.breath * 2.0,
                        p.skirt_rot - p.bx * 0.02,
                        1.0 + p.breath * 0.006, 1.0 - p.breath * 0.004,
                    );
                    let top_canvas = layer.y + sp.crop_oy;
                    let span = sp.crop_h.max(1.0);
                    let flow_fn = |v: f32| (10.0 * (p.t * 1.25 - v * 2.0).sin() + lag) * v.powf(1.4);
                    let wave = WaveCurve { root_at_top: true, root_y: top_canvas, span, f: &flow_fn };
                    draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, layer, sp, srv, None, anim, Some(&wave), MaskTarget::Main, MaskSource::None, layer.opacity);
                    if layer.id == "g_train" {
                        if let Some((wl, ws)) = self.pro("g_train_wing_L") {
                            if let Some(ref wsrv) = ws.srv {
                                let wanim = LocalAnim::new(wl.px, wl.py, 0.0, p.breath * 1.5, p.skirt_rot * 0.8 + p.flap_l * 0.35, 1.0, 1.0);
                                let wspan = (wl.y + ws.crop_oy + ws.crop_h - wl.py).max(1.0);
                                let wf = |v: f32| (14.0 * (p.t * 1.45 - v * 2.3 + 0.5).sin() + lag * 1.2) * v.powf(1.45);
                                let wv = WaveCurve { root_at_top: true, root_y: wl.py, span: wspan, f: &wf };
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, wl, ws, wsrv, Some("g_train_wing_L"), wanim, Some(&wv), MaskTarget::Main, MaskSource::None, wl.opacity);
                            }
                        }
                        if let Some((wr, ws)) = self.pro("g_train_wing_R") {
                            if let Some(ref wsrv) = ws.srv {
                                let wanim = LocalAnim::new(wr.px, wr.py, 0.0, p.breath * 1.5, p.skirt_rot * 0.8 + p.flap_r * 0.35, 1.0, 1.0);
                                let wspan = (wr.y + ws.crop_oy + ws.crop_h - wr.py).max(1.0);
                                let wf = |v: f32| (14.0 * (p.t * 1.45 - v * 2.3 + 1.4).sin() + lag * 1.2) * v.powf(1.45);
                                let wv = WaveCurve { root_at_top: true, root_y: wr.py, span: wspan, f: &wf };
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, wr, ws, wsrv, Some("g_train_wing_R"), wanim, Some(&wv), MaskTarget::Main, MaskSource::None, wr.opacity);
                            }
                        }
                    }
                }
                "back_hair_C" | "back_hair_L" | "back_hair_R" => {
                    let lag = (-p.head_vx * 14.0).clamp(-32.0, 32.0);
                    let float_sy = 1.0 - p.hair_float * 0.0018;
                    let float_sx = 1.0 + p.hair_float.max(0.0) * 0.0016;

                    // Starlight 2-depth central back hair (steady inner base + silky flowing luminous veil)
                    if layer.id == "g_back_center" {
                        if let (Some((il, isp)), Some((tl, tsp))) = (self.pro("g_back_inner"), self.pro("g_back_tip_C")) {
                            if let (Some(ref isrv), Some(ref tsrv)) = (&isp.srv, &tsp.srv) {
                                let rot_c = (p.hair_back_rot + p.hair_back_rot_r) * 0.24;
                                let tip_c = (p.hair_back_tip + p.hair_back_tip_r) * 0.28;
                                let end_c = (p.hair_back_end_l + p.hair_back_end_r) * 0.28;
                                let ian = LocalAnim::new(il.px, il.py, 0.0, -p.hair_float * 0.22, rot_c * 0.7, 1.0, float_sy);
                                let ispan = (il.y + isp.crop_oy + isp.crop_h - il.py).max(1.0);
                                let ifn = |v: f32| (6.5 * (p.t * 1.25 - v * 2.2).sin() + lag * 0.65) * v.powf(1.45) + (tip_c - rot_c) * 105.0 * v.powf(2.2);
                                let iwv = WaveCurve { root_at_top: true, root_y: il.py, span: ispan, f: &ifn };
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, il, isp, isrv, Some("g_back_inner"), ian, Some(&iwv), MaskTarget::Main, MaskSource::None, il.opacity);

                                let tan = LocalAnim::new(tl.px, tl.py, 0.0, -p.hair_float * 0.42, rot_c * 1.05, float_sx, float_sy);
                                let tspan = (tl.y + tsp.crop_oy + tsp.crop_h - tl.py).max(1.0);
                                let tfn = |v: f32| (13.5 * (p.t * 1.48 - v * 2.8 + 0.55).sin() + 4.5 * (p.t * 2.8 - v * 4.3).sin() + lag * 1.05) * v.powf(1.4) + (tip_c - rot_c) * 165.0 * v.powf(2.1) + (end_c - tip_c) * 155.0 * v.powf(2.9);
                                let twv = WaveCurve { root_at_top: true, root_y: tl.py, span: tspan, f: &tfn };
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, tl, tsp, tsrv, Some("g_back_tip_C"), tan, Some(&twv), MaskTarget::Main, MaskSource::None, tl.opacity);
                                continue;
                            }
                        }
                    }

                    // Multi-strand L/R back waves (Starlight L1/L2, R1/R2) & Casual split twintails (inner/outer)!
                    if r == "back_hair_L" || r == "back_hair_R" {
                        let is_l = r == "back_hair_L";
                        let is_g = layer.id.starts_with("g_");
                        let (k_in, k_out) = match (is_g, is_l) {
                            (true, true) => ("g_back_strand_L1", "g_back_strand_L2"),
                            (true, false) => ("g_back_strand_R1", "g_back_strand_R2"),
                            (false, true) => ("c_twintail_inner_L", "c_twintail_outer_L"),
                            (false, false) => ("c_twintail_inner_R", "c_twintail_outer_R"),
                        };
                        if let (Some((il, isp)), Some((ol, osp))) = (self.pro(k_in), self.pro(k_out)) {
                            if let (Some(ref isrv), Some(ref osrv)) = (&isp.srv, &osp.srv) {
                                let (rot, tip_r, end_r, ph) = if is_l {
                                    (p.hair_back_rot * 0.82, p.hair_back_tip, p.hair_back_end_l, 0.35)
                                } else {
                                    (p.hair_back_rot_r * 0.82, p.hair_back_tip_r, p.hair_back_end_r, 1.25)
                                };
                                // Inner fuller core: lush weighty silk curve
                                let i_whip = (tip_r - rot) * 150.0;
                                let i_end = (end_r - tip_r) * 135.0;
                                let ian = LocalAnim::new(il.px, il.py, 0.0, -p.hair_float * 0.34, rot * 0.90, float_sx, float_sy);
                                let ispan = (il.y + isp.crop_oy + isp.crop_h - il.py).max(1.0);
                                let ifn = |v: f32| (16.5 * (p.t * 1.38 - v * 2.6 + ph).sin() + 5.2 * (p.t * 2.65 - v * 4.2 + ph).sin() + lag * 0.95) * v.powf(1.42) + i_whip * v.powf(2.15) + i_end * v.powf(2.95);
                                let iwv = WaveCurve { root_at_top: true, root_y: il.py, span: ispan, f: &ifn };
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, il, isp, isrv, Some(k_in), ian, Some(&iwv), MaskTarget::Main, MaskSource::None, il.opacity);

                                // Outer airy ribbon/sub-strand: 1.48x flutter, phase-offset +1.15 rad, peels silkily apart in motion!
                                let o_whip = (tip_r - rot) * 215.0;
                                let o_end = (end_r - tip_r) * 205.0;
                                let o_ph = ph + 1.15;
                                let oan = LocalAnim::new(ol.px, ol.py, 0.0, -p.hair_float * 0.52, rot * 1.12, float_sx, float_sy);
                                let ospan = (ol.y + osp.crop_oy + osp.crop_h - ol.py).max(1.0);
                                let ofn = |v: f32| (24.5 * (p.t * 1.62 - v * 3.0 + o_ph).sin() + 8.5 * (p.t * 3.15 - v * 4.7 + o_ph).sin() + lag * 1.32) * v.powf(1.38) + o_whip * v.powf(2.10) + o_end * v.powf(2.85);
                                let owv = WaveCurve { root_at_top: true, root_y: ol.py, span: ospan, f: &ofn };
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, ol, osp, osrv, Some(k_out), oan, Some(&owv), MaskTarget::Main, MaskSource::None, ol.opacity);
                                continue;
                            }
                        }
                    }

                    let (rot, tip_r, end_r, amp, ph) = match r {
                        "back_hair_C" => ((p.hair_back_rot + p.hair_back_rot_r) * 0.28, (p.hair_back_tip + p.hair_back_tip_r) * 0.30, (p.hair_back_end_l + p.hair_back_end_r) * 0.30, 9.5, 0.0),
                        "back_hair_L" => (p.hair_back_rot * 0.85, p.hair_back_tip, p.hair_back_end_l, 19.5, 0.4),
                        _ => (p.hair_back_rot_r * 0.85, p.hair_back_tip_r, p.hair_back_end_r, 19.5, 1.25),
                    };
                    let tip_whip = (tip_r - rot) * 165.0;
                    let end_whip = (end_r - tip_r) * 155.0;
                    let anim = LocalAnim::new(layer.px, layer.py, 0.0, -p.hair_float * 0.38, rot, float_sx, float_sy);
                    let bot_canvas = layer.y + sp.crop_oy + sp.crop_h;
                    let span = (bot_canvas - layer.py).max(1.0);
                    let flow_fn = |v: f32| {
                        let primary = amp * (p.t * 1.42 - v * 2.7 + ph).sin();
                        let ripple = (amp * 0.34) * (p.t * 2.75 - v * 4.4 + ph * 1.6).sin();
                        (primary + ripple + lag) * v.powf(1.42) + tip_whip * v.powf(2.15) + end_whip * v.powf(2.95)
                    };
                    let wave = WaveCurve { root_at_top: true, root_y: layer.py, span, f: &flow_fn };
                    draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, layer, sp, srv, None, anim, Some(&wave), MaskTarget::Main, MaskSource::None, layer.opacity);
                }
                "leg_L" => {
                    let anim = LocalAnim::new(layer.px, layer.py, p.bx * 3.5, 0.0, 0.0, 1.0 + p.bx * 0.015, 1.0);
                    draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, layer, sp, srv, None, anim, None, MaskTarget::Main, MaskSource::None, layer.opacity);
                }
                "leg_R" => {
                    let anim = LocalAnim::new(layer.px, layer.py, -p.bx * 3.5, 0.0, 0.0, 1.0 - p.bx * 0.015, 1.0);
                    draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, layer, sp, srv, None, anim, None, MaskTarget::Main, MaskSource::None, layer.opacity);
                }
                "neck_acc" => {
                    let (bk, gk) = if layer.id == "g_choker" { ("g_choker_band", "g_choker_gem") } else { ("c_choker_band", "c_choker_charm") };
                    if let (Some((bl, bs)), Some((gl, gs))) = (self.pro(bk), self.pro(gk)) {
                        if let (Some(ref bsrv), Some(ref gsrv)) = (&bs.srv, &gs.srv) {
                            let banim = LocalAnim::new(bl.px, bl.py, p.hx * 1.5, p.hy * 1.0, p.hz * 0.02, 1.0, 1.0 + p.breath * 0.008);
                            draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, bl, bs, bsrv, Some(bk), banim, None, MaskTarget::Main, MaskSource::None, bl.opacity);
                            let ganim = LocalAnim::new(gl.px, gl.py, p.hx * 1.8, p.hy * 1.0, p.hz * 0.02 + p.brooch_rot * 1.45, 1.0, 1.0);
                            draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, gl, gs, gsrv, Some(gk), ganim, None, MaskTarget::Main, MaskSource::None, gl.opacity);
                            continue;
                        }
                    }
                    let anim = LocalAnim::new(layer.px, layer.py, p.hx * 1.5, p.hy * 1.0, p.hz * 0.02, 1.0, 1.0 + p.breath * 0.008);
                    draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, layer, sp, srv, None, anim, None, MaskTarget::Main, MaskSource::None, layer.opacity);
                }
                "arm_L" => {
                    let has_g_arms = self.state.outfit == "starlight" && self.pro("g_arm_upper_L").is_some() && self.pro("g_arm_forearm_L").is_some();
                    let has_c_arms = self.state.outfit != "starlight" && self.pro("c_arm_upper_L").is_some() && self.pro("c_arm_forearm_L").is_some();
                    if has_g_arms || has_c_arms {
                        if layer.id == "doll_arm_L" { continue; }
                        let (uk, fk) = if has_g_arms { ("g_arm_upper_L", "g_arm_forearm_L") } else { ("c_arm_upper_L", "c_arm_forearm_L") };
                        if let (Some((ul, us)), Some((fl, fs))) = (self.pro(uk), self.pro(fk)) {
                            if let (Some(ref usrv), Some(ref fsrv)) = (&us.srv, &fs.srv) {
                                let sh_rot = p.arm_rot_l + p.bx * 0.04;
                                let (s, c) = sh_rot.sin_cos();
                                let rx = fl.px - ul.px;
                                let ry = fl.py - ul.py;
                                let el_dx = ul.px + rx * c - ry * s - fl.px;
                                let el_dy = p.breath * -2.0 + (ul.py + rx * s + ry * c - fl.py);
                                let uanim = LocalAnim::new(ul.px, ul.py, 0.0, p.breath * -2.0, sh_rot, 1.0, 1.0);
                                let fanim = LocalAnim::new(fl.px, fl.py, el_dx, el_dy, sh_rot + p.elbow_l, 1.0, 1.0);
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, ul, us, usrv, Some(uk), uanim, None, MaskTarget::Main, MaskSource::None, ul.opacity);
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, fl, fs, fsrv, Some(fk), fanim, None, MaskTarget::Main, MaskSource::None, fl.opacity);
                                continue;
                            }
                        }
                    }
                    let anim = LocalAnim::new(layer.px, layer.py, 0.0, p.breath * -2.0, p.arm_rot_l + p.bx * 0.04, 1.0, 1.0);
                    draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, layer, sp, srv, None, anim, None, MaskTarget::Main, MaskSource::None, layer.opacity);
                }
                "arm_R" => {
                    let has_g_arms = self.state.outfit == "starlight" && self.pro("g_arm_upper_R").is_some() && self.pro("g_arm_forearm_R").is_some();
                    let has_c_arms = self.state.outfit != "starlight" && self.pro("c_arm_upper_R").is_some() && self.pro("c_arm_forearm_R").is_some();
                    if has_g_arms || has_c_arms {
                        if layer.id == "doll_arm_R" { continue; }
                        let (uk, fk) = if has_g_arms { ("g_arm_upper_R", "g_arm_forearm_R") } else { ("c_arm_upper_R", "c_arm_forearm_R") };
                        if let (Some((ul, us)), Some((fl, fs))) = (self.pro(uk), self.pro(fk)) {
                            if let (Some(ref usrv), Some(ref fsrv)) = (&us.srv, &fs.srv) {
                                let sh_rot = p.arm_upper_r_rot + p.bx * 0.04;
                                let (s, c) = sh_rot.sin_cos();
                                let rx = fl.px - ul.px;
                                let ry = fl.py - ul.py;
                                let el_dx = ul.px + rx * c - ry * s - fl.px;
                                let el_dy = p.breath * -2.0 + (ul.py + rx * s + ry * c - fl.py);
                                let uanim = LocalAnim::new(ul.px, ul.py, 0.0, p.breath * -2.0, sh_rot, 1.0, 1.0);
                                let fanim = LocalAnim::new(fl.px, fl.py, el_dx, el_dy, sh_rot + p.elbow_r, 1.0, 1.0);
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, ul, us, usrv, Some(uk), uanim, None, MaskTarget::Main, MaskSource::None, ul.opacity);
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, fl, fs, fsrv, Some(fk), fanim, None, MaskTarget::Main, MaskSource::None, fl.opacity);
                                continue;
                            }
                        }
                    }
                    let anim = LocalAnim::new(layer.px, layer.py, 0.0, p.breath * -2.0, p.arm_rot_r + p.bx * 0.04, 1.0, 1.0);
                    draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, layer, sp, srv, None, anim, None, MaskTarget::Main, MaskSource::None, layer.opacity);
                }
                "waist_bow" => {
                    if layer.id == "g_waist_bow"
                        && self.pro("g_waist_bow_core").is_some()
                        && self.pro("g_waist_ribbon_L").is_some()
                        && self.pro("g_waist_ribbon_R").is_some()
                        && self.pro("g_waist_chain_L").is_some()
                        && self.pro("g_waist_chain_R").is_some()
                    {
                        let bsx = 1.0 + p.breath * 0.012;
                        let bsy = 1.0 + p.breath * 0.012;
                        let lag = (-p.body_vx * 14.0).clamp(-26.0, 26.0);
                        if let Some((rl, rs)) = self.pro("g_waist_ribbon_L") {
                            if let Some(ref rsrv) = rs.srv {
                                let anim = LocalAnim::new(rl.px, rl.py, 0.0, p.breath * -2.0, p.waist_bow_rot * 0.5 + p.ribbon_l, bsx, bsy);
                                let span = (rl.y + rs.crop_oy + rs.crop_h - rl.py).max(1.0);
                                let wf = |v: f32| (13.0 * (p.t * 1.75 - v * 2.4).sin() + lag) * v.powf(1.45);
                                let wv = WaveCurve { root_at_top: true, root_y: rl.py, span, f: &wf };
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, rl, rs, rsrv, Some("g_waist_ribbon_L"), anim, Some(&wv), MaskTarget::Main, MaskSource::None, rl.opacity);
                            }
                        }
                        if let Some((rr, rs)) = self.pro("g_waist_ribbon_R") {
                            if let Some(ref rsrv) = rs.srv {
                                let anim = LocalAnim::new(rr.px, rr.py, 0.0, p.breath * -2.0, p.waist_bow_rot * 0.5 + p.ribbon_r, bsx, bsy);
                                let span = (rr.y + rs.crop_oy + rs.crop_h - rr.py).max(1.0);
                                let wf = |v: f32| (13.0 * (p.t * 1.75 - v * 2.4 + 1.0).sin() + lag) * v.powf(1.45);
                                let wv = WaveCurve { root_at_top: true, root_y: rr.py, span, f: &wf };
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, rr, rs, rsrv, Some("g_waist_ribbon_R"), anim, Some(&wv), MaskTarget::Main, MaskSource::None, rr.opacity);
                            }
                        }
                        if let Some((cl, cs)) = self.pro("g_waist_chain_L") {
                            if let Some(ref csrv) = cs.srv {
                                let anim = LocalAnim::new(cl.px, cl.py, 0.0, p.breath * -2.0, p.chain_l, bsx, bsy);
                                let span = (cl.y + cs.crop_oy + cs.crop_h - cl.py).max(1.0);
                                let wf = |v: f32| (9.0 * (p.t * 2.4 - v * 2.2).sin() + lag * 0.9) * v.powf(1.4);
                                let wv = WaveCurve { root_at_top: true, root_y: cl.py, span, f: &wf };
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, cl, cs, csrv, Some("g_waist_chain_L"), anim, Some(&wv), MaskTarget::Main, MaskSource::None, cl.opacity);
                            }
                        }
                        if let Some((cr, cs)) = self.pro("g_waist_chain_R") {
                            if let Some(ref csrv) = cs.srv {
                                let anim = LocalAnim::new(cr.px, cr.py, 0.0, p.breath * -2.0, p.chain_r, bsx, bsy);
                                let span = (cr.y + cs.crop_oy + cs.crop_h - cr.py).max(1.0);
                                let wf = |v: f32| (9.0 * (p.t * 2.4 - v * 2.2 + 1.1).sin() + lag * 0.9) * v.powf(1.4);
                                let wv = WaveCurve { root_at_top: true, root_y: cr.py, span, f: &wf };
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, cr, cs, csrv, Some("g_waist_chain_R"), anim, Some(&wv), MaskTarget::Main, MaskSource::None, cr.opacity);
                            }
                        }
                        if let Some((bc, bs)) = self.pro("g_waist_bow_core") {
                            if let Some(ref bsrv) = bs.srv {
                                let anim = LocalAnim::new(bc.px, bc.py, 0.0, p.breath * -2.5, p.waist_bow_rot * 0.65, bsx, bsy);
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, bc, bs, bsrv, Some("g_waist_bow_core"), anim, None, MaskTarget::Main, MaskSource::None, bc.opacity);
                            }
                        }
                    } else {
                        let anim = LocalAnim::new(layer.px, layer.py, 0.0, p.breath * -2.5, p.waist_bow_rot, 1.0 + p.breath * 0.012, 1.0 + p.breath * 0.012);
                        draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, layer, sp, srv, None, anim, None, MaskTarget::Main, MaskSource::None, layer.opacity);
                    }
                }
                m if m.starts_with("mouth_") => {
                    let sy = if p.active_vol > 0.06 { 0.72 + p.jaw_val * 0.58 } else { 1.0 + p.breath * 0.02 };
                    let sx = if p.active_vol > 0.06 { 0.94 + p.jaw_val * 0.12 } else { 1.0 };
                    let fmask = if has_face_mask { MaskSource::FaceMask } else { MaskSource::None };
                    let anim = LocalAnim::new(layer.px, layer.py, 0.0, 0.0, 0.0, sx, sy);
                    draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, layer, sp, srv, None, anim, None, MaskTarget::Main, fmask, layer.opacity);
                }
                "side_hair_L" | "side_hair_R" => {
                    let is_l = r == "side_hair_L";
                    let ph = if is_l { 0.0 } else { 0.95 };
                    let s_rot = if is_l { p.hair_side_rot } else { p.hair_side_rot_r };
                    let s_tip = if is_l { p.hair_side_tip } else { p.hair_side_tip_r };
                    let sy = 1.0 - p.hair_float * 0.0014;
                    let anim = LocalAnim::new(layer.px, layer.py, 0.0, -p.hair_float * 0.25, s_rot * 0.85, 1.0, sy);
                    let bot_canvas = layer.y + sp.crop_oy + sp.crop_h;
                    let span = (bot_canvas - layer.py).max(1.0);
                    let lag = (-p.head_vx * 9.5).clamp(-22.0, 22.0);
                    let tip_whip = (s_tip - s_rot) * 125.0;
                    let flow_fn = |v: f32| {
                        let w1 = 9.0 * (p.t * 1.75 - v * 2.35 + ph).sin();
                        let w2 = 3.2 * (p.t * 3.1 - v * 3.9 + ph * 1.7).sin();
                        (w1 + w2 + lag) * v.powf(1.52) + tip_whip * v.powf(2.22)
                    };
                    let wave = WaveCurve { root_at_top: true, root_y: layer.py, span, f: &flow_fn };
                    draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, layer, sp, srv, None, anim, Some(&wave), MaskTarget::Main, MaskSource::None, layer.opacity);

                    // Outer interleaved side curl / sub-lock with phase-offset & lighter flutter!
                    let sub_k = match (layer.id.starts_with("g_"), is_l) {
                        (true, true) => "g_side_curl_L",
                        (true, false) => "g_side_curl_R",
                        (false, true) => "c_side_sub_L",
                        (false, false) => "c_side_sub_R",
                    };
                    if let Some((sl, ssp)) = self.pro(sub_k) {
                        if let Some(ref ssrv) = ssp.srv {
                            let sp_ph = ph + 0.85;
                            let sanim = LocalAnim::new(sl.px, sl.py, 0.0, -p.hair_float * 0.34, s_rot * 1.05, 1.0, sy);
                            let sspan = (sl.y + ssp.crop_oy + ssp.crop_h - sl.py).max(1.0);
                            let swhip = (s_tip - s_rot) * 165.0;
                            let sfn = |v: f32| (12.5 * (p.t * 2.05 - v * 2.6 + sp_ph).sin() + 4.4 * (p.t * 3.55 - v * 4.2 + sp_ph).sin() + lag * 1.25) * v.powf(1.48) + swhip * v.powf(2.18);
                            let swv = WaveCurve { root_at_top: true, root_y: sl.py, span: sspan, f: &sfn };
                            draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, sl, ssp, ssrv, Some(sub_k), sanim, Some(&swv), MaskTarget::Main, MaskSource::None, sl.opacity);
                        }
                    }
                }
                "front_bangs" => {
                    let k_l = key_for("bang_L");
                    let k_c = key_for("bang_C");
                    let k_r = key_for("bang_R");
                    let locks = (self.pro(&k_l), self.pro(&k_c), self.pro(&k_r));
                    let lag = (-p.head_vx * 7.0).clamp(-18.0, 18.0);
                    let b_sy = 1.0 - p.hair_float * 0.0010;
                    let b_dy = -p.hair_float * 0.14;
                    if let (Some((ll, ls)), Some((cl, cs)), Some((rl, rs))) = locks {
                        if let Some(ref srv_l) = ls.srv {
                            let anim = LocalAnim::new(ll.px, ll.py, 0.0, b_dy, p.hair_front_rot * 0.70 + p.bang_l * 0.55, 1.0, b_sy);
                            let span = (ll.y + ls.crop_oy + ls.crop_h - ll.py).max(1.0);
                            let whip = (p.bang_l_tip - p.bang_l) * 105.0;
                            let wf = |v: f32| (5.5 * (p.t * 1.9 - v * 2.4).sin() + 2.1 * (p.t * 3.4 - v * 3.8).sin() + lag) * v.powf(1.68) + whip * v.powf(2.35);
                            let wv = WaveCurve { root_at_top: true, root_y: ll.py, span, f: &wf };
                            draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, ll, ls, srv_l, Some(&k_l), anim, Some(&wv), MaskTarget::Main, MaskSource::None, ll.opacity);
                        }
                        if let Some(ref srv_r) = rs.srv {
                            let anim = LocalAnim::new(rl.px, rl.py, 0.0, b_dy, p.hair_front_rot * 0.70 + p.bang_r * 0.55, 1.0, b_sy);
                            let span = (rl.y + rs.crop_oy + rs.crop_h - rl.py).max(1.0);
                            let whip = (p.bang_r_tip - p.bang_r) * 105.0;
                            let wf = |v: f32| (5.5 * (p.t * 1.85 - v * 2.4 + 1.05).sin() + 2.1 * (p.t * 3.3 - v * 3.8 + 0.9).sin() + lag) * v.powf(1.68) + whip * v.powf(2.35);
                            let wv = WaveCurve { root_at_top: true, root_y: rl.py, span, f: &wf };
                            draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, rl, rs, srv_r, Some(&k_r), anim, Some(&wv), MaskTarget::Main, MaskSource::None, rl.opacity);
                        }
                        if let Some(ref srv_c) = cs.srv {
                            let anim = LocalAnim::new(cl.px, cl.py, 0.0, b_dy, p.hair_front_rot * 0.60 + p.bang_c * 0.55, 1.0, b_sy);
                            let span = (cl.y + cs.crop_oy + cs.crop_h - cl.py).max(1.0);
                            let whip = (p.bang_c_tip - p.bang_c) * 92.0;
                            let wf = |v: f32| (4.6 * (p.t * 2.05 - v * 2.3 + 0.45).sin() + 1.8 * (p.t * 3.6 - v * 3.6 + 0.4).sin() + lag * 0.8) * v.powf(1.72) + whip * v.powf(2.4);
                            let wv = WaveCurve { root_at_top: true, root_y: cl.py, span, f: &wf };
                            draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, cl, cs, srv_c, Some(&k_c), anim, Some(&wv), MaskTarget::Main, MaskSource::None, cl.opacity);
                        }
                    } else {
                        let anim = LocalAnim::new(layer.px, layer.py, 0.0, b_dy, p.hair_front_rot * 0.72, 1.0, b_sy);
                        let span = (layer.y + sp.crop_oy + sp.crop_h - layer.py).max(1.0);
                        let whip = (p.hair_front_tip - p.hair_front_rot) * 95.0;
                        let wf = |v: f32| (5.2 * (p.t * 1.9 - v * 2.4).sin() + lag) * v.powf(1.68) + whip * v.powf(2.35);
                        let wv = WaveCurve { root_at_top: true, root_y: layer.py, span, f: &wf };
                        draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, layer, sp, srv, None, anim, Some(&wv), MaskTarget::Main, MaskSource::None, layer.opacity);
                    }
                    // Translucent feathery cheek/temple air wisps (ultra-light high-frequency flutter!)
                    for (side_k, b_rot, b_tip, w_ph) in [
                        (key_for("wisp_L"), p.bang_l, p.bang_l_tip, 0.25f32),
                        (key_for("wisp_R"), p.bang_r, p.bang_r_tip, 1.35f32),
                    ] {
                        if let Some((wl, wsp)) = self.pro(&side_k) {
                            if let Some(ref wsrv) = wsp.srv {
                                let wanim = LocalAnim::new(wl.px, wl.py, 0.0, b_dy * 1.25, p.hair_front_rot * 0.85 + b_rot * 0.8, 1.0, b_sy);
                                let wspan = (wl.y + wsp.crop_oy + wsp.crop_h - wl.py).max(1.0);
                                let wwhip = (b_tip - b_rot) * 145.0;
                                let wfn = |v: f32| (7.5 * (p.t * 2.55 - v * 2.8 + w_ph).sin() + 3.0 * (p.t * 4.2 - v * 4.4 + w_ph).sin() + lag * 1.2) * v.powf(1.55) + wwhip * v.powf(2.25);
                                let wv = WaveCurve { root_at_top: true, root_y: wl.py, span: wspan, f: &wfn };
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, wl, wsp, wsrv, Some(&side_k), wanim, Some(&wv), MaskTarget::Main, MaskSource::None, wl.opacity);
                            }
                        }
                    }
                    let k_a = key_for("ahoge");
                    if let Some((al, asp)) = self.pro(&k_a) {
                        if let Some(ref asrv) = asp.srv {
                            let anim = LocalAnim::new(al.px, al.py, 0.0, 0.0, p.ahoge_rot * 0.70, 1.0, 1.0 + p.ahoge_rot.abs() * 0.05);
                            let span = (al.py - (al.y + asp.crop_oy)).max(1.0);
                            let a_whip = (p.ahoge_tip - p.ahoge_rot) * 68.0;
                            let wf = |v: f32| (6.2 * (p.t * 2.45 - v * 2.1).sin() + a_whip) * v.powf(1.75);
                            let wv = WaveCurve { root_at_top: false, root_y: al.py, span, f: &wf };
                            draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, al, asp, asrv, Some(&k_a), anim, Some(&wv), MaskTarget::Main, MaskSource::None, al.opacity);
                        }
                    }
                }
                "eyebrow_L" | "eyebrow_R" => {
                    let lift = (if p.is_surprised { -8.0 } else { 0.0 }) + p.happy_squint * -5.5 + p.ey * 3.5 - p.lash_bounce * 1.2;
                    let anim = LocalAnim::new(layer.px, layer.py, eye_sock_dx + p.ex * 2.0, eye_sock_dy + lift, 0.0, 1.0, 1.0);
                    draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, layer, sp, srv, None, anim, None, MaskTarget::Main, MaskSource::None, layer.opacity);
                }
                "head_crown" => {
                    let anim = LocalAnim::new(layer.px, layer.py, 0.0, 0.0, p.hair_front_rot * 0.45, 1.0, 1.0);
                    draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, layer, sp, srv, None, anim, None, MaskTarget::Main, MaskSource::None, layer.opacity);
                }
                "head_front_acc" => {
                    let anim = LocalAnim::new(layer.px, layer.py, 0.0, 0.0, p.hair_front_rot * 0.85, 1.0, 1.0);
                    draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, layer, sp, srv, None, anim, None, MaskTarget::Main, MaskSource::None, layer.opacity);
                }
                "hair_acc_L" | "hair_orn_L" => {
                    if layer.id == "g_orn_L" {
                        if let (Some((tl, ts)), Some((ol, os))) = (self.pro("g_tassel_L"), self.pro("g_orn_top_L")) {
                            if let (Some(ref tsrv), Some(ref osrv)) = (&ts.srv, &os.srv) {
                                let tanim = LocalAnim::new(tl.px, tl.py, 0.0, 0.0, p.hair_side_rot * 0.9 + p.chain_l * 1.05, 1.0, 1.0);
                                let span = (tl.y + ts.crop_oy + ts.crop_h - tl.py).max(1.0);
                                let wf = |v: f32| (7.0 * (p.t * 2.5 - v * 2.2).sin() - p.head_vx * 8.0) * v.powf(1.4);
                                let wv = WaveCurve { root_at_top: true, root_y: tl.py, span, f: &wf };
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, tl, ts, tsrv, Some("g_tassel_L"), tanim, Some(&wv), MaskTarget::Main, MaskSource::None, tl.opacity);
                                let oanim = LocalAnim::new(ol.px, ol.py, 0.0, 0.0, p.hair_side_rot * 1.15, 1.0, 1.0);
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, ol, os, osrv, Some("g_orn_top_L"), oanim, None, MaskTarget::Main, MaskSource::None, ol.opacity);
                                continue;
                            }
                        }
                    }
                    let anim = LocalAnim::new(layer.px, layer.py, 0.0, 0.0, p.hair_side_rot * 1.15, 1.0, 1.0);
                    draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, layer, sp, srv, None, anim, None, MaskTarget::Main, MaskSource::None, layer.opacity);
                }
                "hair_acc_R" | "hair_orn_R" => {
                    if layer.id == "g_orn_R" {
                        if let (Some((tl, ts)), Some((ol, os))) = (self.pro("g_tassel_R"), self.pro("g_orn_top_R")) {
                            if let (Some(ref tsrv), Some(ref osrv)) = (&ts.srv, &os.srv) {
                                let tanim = LocalAnim::new(tl.px, tl.py, 0.0, 0.0, p.hair_side_rot * 0.9 + p.chain_r * 1.05, 1.0, 1.0);
                                let span = (tl.y + ts.crop_oy + ts.crop_h - tl.py).max(1.0);
                                let wf = |v: f32| (7.0 * (p.t * 2.5 - v * 2.2 + 0.9).sin() - p.head_vx * 8.0) * v.powf(1.4);
                                let wv = WaveCurve { root_at_top: true, root_y: tl.py, span, f: &wf };
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, tl, ts, tsrv, Some("g_tassel_R"), tanim, Some(&wv), MaskTarget::Main, MaskSource::None, tl.opacity);
                                let oanim = LocalAnim::new(ol.px, ol.py, 0.0, 0.0, p.hair_side_rot * 1.15, 1.0, 1.0);
                                draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, ol, os, osrv, Some("g_orn_top_R"), oanim, None, MaskTarget::Main, MaskSource::None, ol.opacity);
                                continue;
                            }
                        }
                    }
                    let anim = LocalAnim::new(layer.px, layer.py, 0.0, 0.0, p.hair_side_rot * 1.15, 1.0, 1.0);
                    draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, layer, sp, srv, None, anim, None, MaskTarget::Main, MaskSource::None, layer.opacity);
                }
                _ => {
                    let anim = LocalAnim::identity(layer.px, layer.py);
                    draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, layer, sp, srv, None, anim, None, MaskTarget::Main, MaskSource::None, layer.opacity);
                }
            }
        }

        if p.sweat_a > 0.01 {
            if let Some((l, s)) = self.pro("face_sweat") {
                if let Some(ref srv) = s.srv {
                    let slide = (p.t * 2.0).sin() * 2.5 + (1.0 - p.sweat_a) * -10.0;
                    let anim = LocalAnim::new(l.px, l.py, 0.0, slide, 0.0, 1.0, 1.0);
                    draw_layer_mesh(mesh, &device, &ctx, &main_rtv, &rig, l, s, srv, Some("face_sweat"), anim, None, MaskTarget::Main, MaskSource::None, p.sweat_a * l.opacity);
                }
            }
        }

        mesh.end_pass(&ctx);
        Some((p.dt, p.base_scale))
    }

    #[allow(clippy::too_many_arguments)]
    fn draw_pro_mouth_3d(
        &self,
        mesh: &mut D3dMeshRenderer,
        device: &ID3D11Device,
        ctx: &ID3D11DeviceContext,
        main_rtv: &ID3D11RenderTargetView,
        rig: &Rig3DFrame,
        p: &FramePose,
        fmask: MaskSource,
    ) {
        let open = p.mouth_open;
        let round = p.mouth_round;
        let closed_a = 1.0 - smoothstep(0.06, 0.20, open);
        let open_a = smoothstep(0.04, 0.16, open);
        let rsx = 1.0 - round * 0.30;

        if closed_a > 0.01 {
            let line = if p.is_cat { self.pro("mouth_cat_line") } else { None }
                .or_else(|| self.base_by_role("mouth_neutral"))
                .or_else(|| self.pro("mouth_cat_line"));
            if let Some((l, s)) = line {
                if let Some(ref srv) = s.srv {
                    let anim = LocalAnim::new(l.px, l.py, 0.0, 0.0, 0.0, 1.0, 1.0 + p.breath * 0.02);
                    draw_layer_mesh(mesh, device, ctx, main_rtv, rig, l, s, srv, Some("mouth_cat_line"), anim, None, MaskTarget::Main, fmask, closed_a * l.opacity);
                }
            }
        }
        if open_a <= 0.01 {
            return;
        }
        let Some((il, is)) = self.pro("mouth_inner") else { return; };
        let Some(ref isrv) = is.srv else { return; };
        let isy = (0.24 + open * 0.78).clamp(0.24, 1.06);
        let im_anim = LocalAnim::new(il.px, il.py, 0.0, 0.0, 0.0, rsx, isy);
        let surf = RigSurface::for_role("mouth_inner", Some("mouth_inner"));
        let (cols, rows) = RigSurface::default_grid(il, Some("mouth_inner"));
        build_layer_mesh(mesh, rig, il, is, cols, rows, im_anim, None, surf);

        mesh.clear_mouth_mask(ctx);
        mesh.upload_and_draw(device, ctx, main_rtv, isrv, MaskTarget::Main, fmask, open_a);
        mesh.draw_bound(ctx, main_rtv, isrv, MaskTarget::MouthMask, fmask, 1.0);

        let inner_bottom = il.y + il.h - il.py;
        if let Some((tl, ts)) = self.pro("mouth_tongue") {
            if let Some(ref tsrv) = ts.srv {
                let dy_t = inner_bottom * (isy - 1.0) * 0.85;
                let anim = LocalAnim::new(tl.px, tl.py, 0.0, dy_t, 0.0, rsx * 0.96, isy.clamp(0.55, 1.0));
                draw_layer_mesh(mesh, device, ctx, main_rtv, rig, tl, ts, tsrv, Some("mouth_tongue"), anim, None, MaskTarget::Main, MaskSource::MouthMask, open_a * 0.94);
            }
        }
        if let Some((tl, ts)) = self.pro("mouth_teeth") {
            if let Some(ref tsrv) = ts.srv {
                let teeth_sy = (0.45 + isy * 0.35).clamp(0.45, 0.82);
                let anim = LocalAnim::new(tl.px, tl.py, 0.0, -1.5, 0.0, rsx * 0.94, teeth_sy);
                draw_layer_mesh(mesh, device, ctx, main_rtv, rig, tl, ts, tsrv, Some("mouth_teeth"), anim, None, MaskTarget::Main, MaskSource::MouthMask, open_a * 0.84 * (1.0 - round * 0.65));
            }
        }
    }

    fn update_jelly_eye_d3d(
        &mut self,
        device: &ID3D11Device,
        ctx: &ID3D11DeviceContext,
        side: &str,
        p: &FramePose,
    ) -> Option<D2D_RECT_F> {
        let (rect, bw, bh) = self.compute_jelly_eye_pixels(
            side,
            p.eye_dx,
            p.eye_dy,
            p.happy_squint,
            p.t,
            p.jelly_sq,
            p.j_wob_x,
            p.j_wob_y,
            p.hi_x,
            p.hi_y,
            p.lash_bounce,
        )?;
        let (buf, slot) = if side == "L" {
            (&self.eye_buf_l, &mut self.eye_tex_l)
        } else {
            (&self.eye_buf_r, &mut self.eye_tex_r)
        };
        if update_dynamic_bgra_tex(device, ctx, slot, bw, bh, buf) {
            Some(rect)
        } else {
            None
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn draw_layer_mesh(
    mesh: &mut D3dMeshRenderer,
    device: &ID3D11Device,
    ctx: &ID3D11DeviceContext,
    main_rtv: &ID3D11RenderTargetView,
    rig: &Rig3DFrame,
    layer: &LayerDef,
    sp: &GpuSprite,
    srv: &ID3D11ShaderResourceView,
    pro_key: Option<&str>,
    anim: LocalAnim,
    wave: Option<&WaveCurve<'_>>,
    target: MaskTarget,
    mask: MaskSource,
    opacity: f32,
) {
    if opacity <= 0.005 {
        return;
    }
    let surf = RigSurface::for_role(&layer.role, pro_key);
    let (cols, rows) = RigSurface::default_grid(layer, pro_key);
    build_layer_mesh(mesh, rig, layer, sp, cols, rows, anim, wave, surf);
    mesh.upload_and_draw(device, ctx, main_rtv, srv, target, mask, opacity);
}

#[allow(clippy::too_many_arguments)]
fn build_layer_mesh(
    mesh: &mut D3dMeshRenderer,
    rig: &Rig3DFrame,
    layer: &LayerDef,
    sp: &GpuSprite,
    cols: u32,
    rows: u32,
    anim: LocalAnim,
    wave: Option<&WaveCurve<'_>>,
    surf: RigSurface,
) {
    build_rect_mesh(
        mesh,
        rig,
        layer.x + sp.crop_ox,
        layer.y + sp.crop_oy,
        sp.crop_w,
        sp.crop_h,
        cols,
        rows,
        anim,
        wave,
        surf,
        layer.z_offset,
    );
}

#[allow(clippy::too_many_arguments)]
fn draw_rect_mesh(
    mesh: &mut D3dMeshRenderer,
    device: &ID3D11Device,
    ctx: &ID3D11DeviceContext,
    main_rtv: &ID3D11RenderTargetView,
    rig: &Rig3DFrame,
    x0: f32,
    y0: f32,
    w: f32,
    h: f32,
    cols: u32,
    rows: u32,
    anim: LocalAnim,
    wave: Option<&WaveCurve<'_>>,
    surf: RigSurface,
    extra_z_norm: f32,
    srv: &ID3D11ShaderResourceView,
    target: MaskTarget,
    mask: MaskSource,
    opacity: f32,
) {
    if opacity <= 0.005 {
        return;
    }
    build_rect_mesh(mesh, rig, x0, y0, w, h, cols, rows, anim, wave, surf, extra_z_norm);
    mesh.upload_and_draw(device, ctx, main_rtv, srv, target, mask, opacity);
}

#[allow(clippy::too_many_arguments)]
fn build_rect_mesh(
    mesh: &mut D3dMeshRenderer,
    rig: &Rig3DFrame,
    x0: f32,
    y0: f32,
    w: f32,
    h: f32,
    cols: u32,
    rows: u32,
    anim: LocalAnim,
    wave: Option<&WaveCurve<'_>>,
    surf: RigSurface,
    extra_z_norm: f32,
) {
    let cols = cols.max(1);
    let rows = rows.max(1);
    mesh.verts.clear();
    mesh.indices.clear();

    for j in 0..=rows {
        let v = j as f32 / rows as f32;
        let cy = y0 + v * h;
        let (wave_dx, wave_dy) = if let Some(wc) = wave {
            let t_norm = if wc.root_at_top {
                ((cy - wc.root_y) / wc.span).clamp(0.0, 1.0)
            } else {
                ((wc.root_y - cy) / wc.span).clamp(0.0, 1.0)
            };
            let dx = (wc.f)(t_norm);
            // Pendulum arc-length conservation: lateral sway lifts hanging strands smoothly in an arc!
            let arc = (dx * dx) / (2.0 * wc.span.max(140.0)) * 0.52;
            let dy = if wc.root_at_top { -arc } else { arc };
            (dx, dy)
        } else {
            (0.0, 0.0)
        };
        for i in 0..=cols {
            let u = i as f32 / cols as f32;
            let cx = x0 + u * w + wave_dx;
            let (ax, ay) = anim.apply(cx, cy + wave_dy);
            let (nx, ny, shade) = rig.project_to_ndc_shaded(ax, ay, surf, extra_z_norm);
            mesh.verts.push(MeshVert { x: nx, y: ny, u, v, shade });
        }
    }

    let stride = (cols + 1) as u16;
    for j in 0..rows as u16 {
        for i in 0..cols as u16 {
            let i00 = j * stride + i;
            let i10 = i00 + 1;
            let i01 = i00 + stride;
            let i11 = i01 + 1;
            mesh.indices.push(i00);
            mesh.indices.push(i10);
            mesh.indices.push(i11);
            mesh.indices.push(i00);
            mesh.indices.push(i11);
            mesh.indices.push(i01);
        }
    }
}
