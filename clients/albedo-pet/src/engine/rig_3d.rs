use crate::manifest::{CharacterManifest, LayerDef, Pivot};
use crate::math::ViewTransform;

/// Generic 3D surface binding derived purely from layer role / pro-sprite key.
/// Works for ANY Character Pack manifest with zero character hardcoding.
/// Supports optional high-precision anatomy roles (`neck`, `nose`, `ear_inner_L/R`, `cranium_back`)
/// automatically when present, and degrades gracefully when omitted.
#[derive(Debug, Clone, Copy)]
pub enum RigSurface {
    /// Attached to the 3D Head hierarchy (9-point nonlinear perspective warp + bas-relief 3D).
    Head {
        /// Base Z offset in `head_rz` units (+ toward camera, - behind skull).
        depth_bias: f32,
        /// Ellipsoid dome curvature multiplier (0 = flat plane, 1 = full dome).
        dome_scale: f32,
        /// Weight for cohesive 9-point perspective warp & 3/4 cheek/chin sculpting (0..1).
        warp_weight: f32,
        /// When true, smoothly tapers Z toward 0 near `neck_pivot.y` (for unsplit head_base).
        neck_fade: bool,
        /// Subtle dynamic anime cel-shading sensitivity (0 = unshaded, 1 = full directional/AO shade).
        shade_weight: f32,
    },
    /// Attached to the 3D Body hierarchy (rotates around `waist_pivot`).
    Body {
        /// Base Z offset in `body_rz` units.
        depth_bias: f32,
        /// Horizontal cylinder curvature multiplier.
        cyl_scale: f32,
        /// When true, applies real-time chin-cast shadow modulated by head pitch (`neck` role).
        is_neck: bool,
    },
    /// Hanging hair: scalp root follows the head, the rest hangs with gravity (no 9-axis pitch fling).
    Hair {
        depth_bias: f32,
        dome_scale: f32,
        shade_weight: f32,
    },
    /// Grounded near the canvas root (legs/feet) with gentle body follow.
    Root {
        depth_bias: f32,
    },
}

impl RigSurface {
    /// Classify ANY generic layer role (and optional pro-sprite key) into a v3 9-axis surface profile.
    pub fn for_role(role: &str, pro_key: Option<&str>) -> Self {
        if let Some(pk) = pro_key {
            if pk == "neck_cylinder" {
                return Self::Body { depth_bias: -0.04, cyl_scale: 0.30, is_neck: true };
            }
            if pk == "head_base_clean" {
                return Self::Head {
                    depth_bias: 0.12,
                    dome_scale: 0.54,
                    warp_weight: 1.0,
                    neck_fade: false,
                    shade_weight: 0.85,
                };
            }
            if pk == "nose" {
                return Self::Head {
                    depth_bias: 0.34,
                    dome_scale: 0.68,
                    warp_weight: 0.85,
                    neck_fade: false,
                    shade_weight: 0.25,
                };
            }
            if pk.ends_with("cranium_back") {
                return Self::Head {
                    depth_bias: -0.34,
                    dome_scale: 0.38,
                    warp_weight: 0.80,
                    neck_fade: false,
                    shade_weight: 0.45,
                };
            }
            if pk.ends_with("ear_inner_L") || pk.ends_with("ear_inner_R") {
                return Self::Head {
                    depth_bias: 0.08,
                    dome_scale: 0.26,
                    warp_weight: 0.72,
                    neck_fade: false,
                    shade_weight: 0.35,
                };
            }
            if pk.ends_with("ear_outer_L") || pk.ends_with("ear_outer_R") {
                return Self::Head {
                    depth_bias: -0.14,
                    dome_scale: 0.20,
                    warp_weight: 0.72,
                    neck_fade: false,
                    shade_weight: 0.55,
                };
            }
            if pk.ends_with("bang_C") {
                return Self::Head {
                    depth_bias: 0.36,
                    dome_scale: 0.58,
                    warp_weight: 0.82,
                    neck_fade: false,
                    shade_weight: 0.30,
                };
            }
            if pk.ends_with("bang_L") || pk.ends_with("bang_R") {
                return Self::Head {
                    depth_bias: 0.28,
                    dome_scale: 0.56,
                    warp_weight: 0.82,
                    neck_fade: false,
                    shade_weight: 0.35,
                };
            }
            if pk.ends_with("ahoge") {
                return Self::Head {
                    depth_bias: 0.22,
                    dome_scale: 0.34,
                    warp_weight: 0.65,
                    neck_fade: false,
                    shade_weight: 0.20,
                };
            }
            match pk {
                "face_blush" => {
                    return Self::Head {
                        depth_bias: 0.16,
                        dome_scale: 0.55,
                        warp_weight: 0.92,
                        neck_fade: false,
                        shade_weight: 0.20,
                    };
                }
                "face_sweat" => {
                    return Self::Head {
                        depth_bias: 0.26,
                        dome_scale: 0.54,
                        warp_weight: 0.82,
                        neck_fade: false,
                        shade_weight: 0.0,
                    };
                }
                "mouth_inner" | "mouth_cat_line" | "mouth_tongue" | "mouth_teeth" => {
                    return Self::Head {
                        depth_bias: 0.21,
                        dome_scale: 0.58,
                        warp_weight: 0.88,
                        neck_fade: false,
                        shade_weight: 0.15,
                    };
                }
                "eye_star_fx_L" | "eye_star_fx_R" | "eye_lower_L" | "eye_lower_R" | "eye_smile_L" | "eye_smile_R" => {
                    return Self::Head {
                        depth_bias: 0.20,
                        dome_scale: 0.57,
                        warp_weight: 0.88,
                        neck_fade: false,
                        shade_weight: 0.10,
                    };
                }
                // Pack B: Luxury Starlight Gown + Casual Charms + Segmented Arms 3D Z-layering
                "g_train_wing_L" | "g_train_wing_R" => return Self::Body { depth_bias: -0.26, cyl_scale: 0.20, is_neck: false },
                "g_skirt_front_petti" => return Self::Body { depth_bias: 0.16, cyl_scale: 0.36, is_neck: false },
                "g_bodice_core" | "c_shorts_clean" => return Self::Body { depth_bias: 0.15, cyl_scale: 0.36, is_neck: false },
                "g_chest_brooch" => return Self::Body { depth_bias: 0.28, cyl_scale: 0.36, is_neck: false },
                "g_skirt_flap_L" | "g_skirt_flap_R" => return Self::Body { depth_bias: 0.24, cyl_scale: 0.38, is_neck: false },
                "g_waist_ribbon_L" | "g_waist_ribbon_R" => return Self::Body { depth_bias: 0.38, cyl_scale: 0.40, is_neck: false },
                "g_waist_chain_L" | "g_waist_chain_R" => return Self::Body { depth_bias: 0.42, cyl_scale: 0.40, is_neck: false },
                "g_waist_bow_core" => return Self::Body { depth_bias: 0.48, cyl_scale: 0.40, is_neck: false },
                "g_choker_band" | "c_choker_band" => return Self::Body { depth_bias: 0.12, cyl_scale: 0.30, is_neck: false },
                "g_choker_gem" | "c_choker_charm" => return Self::Body { depth_bias: 0.19, cyl_scale: 0.32, is_neck: false },
                "g_orn_top_L" | "g_orn_top_R" => {
                    return Self::Head { depth_bias: 0.05, dome_scale: 0.32, warp_weight: 0.65, neck_fade: false, shade_weight: 0.32 };
                }
                "g_tassel_L" | "g_tassel_R" => {
                    return Self::Head { depth_bias: 0.08, dome_scale: 0.28, warp_weight: 0.60, neck_fade: false, shade_weight: 0.22 };
                }
                "g_arm_upper_L" | "g_arm_upper_R" | "c_arm_upper_L" | "c_arm_upper_R" => {
                    return Self::Body { depth_bias: 0.05, cyl_scale: 0.25, is_neck: false };
                }
                "g_arm_forearm_L" | "g_arm_forearm_R" | "c_arm_forearm_L" | "c_arm_forearm_R" => {
                    return Self::Body { depth_bias: 0.09, cyl_scale: 0.26, is_neck: false };
                }
                "c_waist_ribbon" => return Self::Body { depth_bias: 0.30, cyl_scale: 0.38, is_neck: false },
                "c_shorts_fish" => return Self::Body { depth_bias: 0.26, cyl_scale: 0.36, is_neck: false },
                "c_tail_charm" => return Self::Body { depth_bias: -0.44, cyl_scale: 0.14, is_neck: false },
                // Flagship Multi-Strand Silk Hair 3D stepped Z depths
                "g_back_inner" => return Self::Hair { depth_bias: -0.76, dome_scale: 0.12, shade_weight: 0.55 },
                "g_back_tip_C" => return Self::Hair { depth_bias: -0.66, dome_scale: 0.14, shade_weight: 0.42 },
                "g_back_strand_L1" | "g_back_strand_R1" | "c_twintail_inner_L" | "c_twintail_inner_R" => {
                    return Self::Hair { depth_bias: -0.58, dome_scale: 0.15, shade_weight: 0.44 };
                }
                "g_back_strand_L2" | "g_back_strand_R2" | "c_twintail_outer_L" | "c_twintail_outer_R" => {
                    return Self::Hair { depth_bias: -0.44, dome_scale: 0.18, shade_weight: 0.32 };
                }
                "g_side_curl_L" | "g_side_curl_R" | "c_side_sub_L" | "c_side_sub_R" => {
                    return Self::Hair { depth_bias: 0.12, dome_scale: 0.38, shade_weight: 0.26 };
                }
                "g_wisp_L" | "g_wisp_R" | "c_wisp_L" | "c_wisp_R" => {
                    return Self::Head { depth_bias: 0.36, dome_scale: 0.58, warp_weight: 0.84, neck_fade: false, shade_weight: 0.16 };
                }
                _ => {}
            }
        }

        match role {
            "neck" => Self::Body { depth_bias: -0.04, cyl_scale: 0.30, is_neck: true },
            "head_base" => Self::Head {
                depth_bias: 0.11,
                dome_scale: 0.52,
                warp_weight: 1.0,
                neck_fade: true,
                shade_weight: 0.85,
            },
            "nose" => Self::Head {
                depth_bias: 0.34,
                dome_scale: 0.68,
                warp_weight: 0.85,
                neck_fade: false,
                shade_weight: 0.25,
            },
            "cranium_back" => Self::Head {
                depth_bias: -0.34,
                dome_scale: 0.38,
                warp_weight: 0.80,
                neck_fade: false,
                shade_weight: 0.45,
            },
            "bang_shadow" => Self::Head {
                depth_bias: 0.16,
                dome_scale: 0.54,
                warp_weight: 0.90,
                neck_fade: false,
                shade_weight: 0.0,
            },
            "eye_sclera_L" | "eye_sclera_R" | "eye_iris_L" | "eye_iris_R" => Self::Head {
                depth_bias: 0.19,
                dome_scale: 0.56,
                warp_weight: 0.88,
                neck_fade: false,
                shade_weight: 0.12,
            },
            "eye_lash_L" | "eye_lash_R" => Self::Head {
                depth_bias: 0.23,
                dome_scale: 0.58,
                warp_weight: 0.88,
                neck_fade: false,
                shade_weight: 0.10,
            },
            "eyebrow_L" | "eyebrow_R" => Self::Head {
                depth_bias: 0.26,
                dome_scale: 0.58,
                warp_weight: 0.85,
                neck_fade: false,
                shade_weight: 0.10,
            },
            r if r.starts_with("mouth_") => Self::Head {
                depth_bias: 0.21,
                dome_scale: 0.58,
                warp_weight: 0.88,
                neck_fade: false,
                shade_weight: 0.15,
            },
            "front_bangs" => Self::Head {
                depth_bias: 0.32,
                dome_scale: 0.58,
                warp_weight: 0.82,
                neck_fade: false,
                shade_weight: 0.32,
            },
            "head_front_acc" => Self::Head {
                depth_bias: 0.36,
                dome_scale: 0.56,
                warp_weight: 0.80,
                neck_fade: false,
                shade_weight: 0.20,
            },
            "head_crown" => Self::Head {
                depth_bias: 0.12,
                dome_scale: 0.48,
                warp_weight: 0.78,
                neck_fade: false,
                shade_weight: 0.25,
            },
            "side_hair_L" | "side_hair_R" => Self::Hair { depth_bias: 0.05, dome_scale: 0.32, shade_weight: 0.35 },
            "hair_acc_L" | "hair_acc_R" | "hair_orn_L" | "hair_orn_R" => {
                Self::Head {
                    depth_bias: 0.05,
                    dome_scale: 0.32,
                    warp_weight: 0.65,
                    neck_fade: false,
                    shade_weight: 0.35,
                }
            }
            "ear_inner_L" | "ear_inner_R" => Self::Head {
                depth_bias: 0.08,
                dome_scale: 0.26,
                warp_weight: 0.72,
                neck_fade: false,
                shade_weight: 0.35,
            },
            "ear_L" | "ear_R" => Self::Head {
                depth_bias: -0.12,
                dome_scale: 0.20,
                warp_weight: 0.72,
                neck_fade: false,
                shade_weight: 0.55,
            },
            "back_hair_L" | "back_hair_R" => Self::Hair { depth_bias: -0.58, dome_scale: 0.14, shade_weight: 0.45 },
            "back_hair_C" => Self::Hair { depth_bias: -0.72, dome_scale: 0.12, shade_weight: 0.50 },

            "waist_bow" => Self::Body { depth_bias: 0.46, cyl_scale: 0.40, is_neck: false },
            "torso_front" => Self::Body { depth_bias: 0.14, cyl_scale: 0.36, is_neck: false },
            "torso_base" => Self::Body { depth_bias: 0.10, cyl_scale: 0.34, is_neck: false },
            "neck_acc" => Self::Body { depth_bias: 0.12, cyl_scale: 0.30, is_neck: false },
            "arm_L" | "arm_R" => Self::Body { depth_bias: 0.04, cyl_scale: 0.25, is_neck: false },
            "torso_back" => Self::Body { depth_bias: -0.26, cyl_scale: 0.16, is_neck: false },
            "skirt_back" => Self::Body { depth_bias: -0.34, cyl_scale: 0.18, is_neck: false },
            "tail" => Self::Body { depth_bias: -0.48, cyl_scale: 0.12, is_neck: false },

            "leg_L" | "leg_R" => Self::Root { depth_bias: 0.0 },
            _ => Self::Body { depth_bias: 0.06, cyl_scale: 0.24, is_neck: false },
        }
    }

    /// Recommended (cols, rows) mesh subdivision grid for smooth 9-point perspective & curves.
    pub fn default_grid(layer: &LayerDef, pro_key: Option<&str>) -> (u32, u32) {
        if layer.mesh_div > 0 {
            let d = layer.mesh_div.clamp(2, 24);
            return (d, d);
        }
        if let Some(pk) = pro_key {
            if pk == "head_base_clean" {
                return (14, 14);
            }
            if pk == "neck_cylinder" {
                return (6, 8);
            }
            if pk == "nose" {
                return (4, 4);
            }
            if pk.ends_with("cranium_back") {
                return (10, 8);
            }
            if pk.ends_with("ear_inner_L") || pk.ends_with("ear_inner_R") || pk.ends_with("ear_outer_L") || pk.ends_with("ear_outer_R") {
                return (8, 8);
            }
            if pk.ends_with("bang_L") || pk.ends_with("bang_C") || pk.ends_with("bang_R") || pk.contains("_wisp_") {
                return (6, 12);
            }
            if pk.ends_with("ahoge") {
                return (6, 10);
            }
            if pk.starts_with("g_back_strand_") || pk.starts_with("c_twintail_") {
                return (10, 22);
            }
            if pk == "g_back_inner" || pk == "g_back_tip_C" {
                return (10, 18);
            }
            if pk.starts_with("g_side_curl_") || pk.starts_with("c_side_sub_") {
                return (8, 16);
            }
            if pk.starts_with("g_train_wing_") || pk.starts_with("g_waist_ribbon_") {
                return (6, 12);
            }
            if pk.starts_with("g_waist_chain_") || pk.starts_with("g_skirt_") || pk.starts_with("g_tassel_") || pk == "c_waist_ribbon" {
                return (6, 10);
            }
            if pk.contains("_arm_") {
                return (6, 8);
            }
            return (6, 6);
        }
        match layer.role.as_str() {
            "head_base" => (14, 14),
            "neck" => (6, 8),
            "cranium_back" => (10, 8),
            "back_hair_C" => (10, 18),
            "back_hair_L" | "back_hair_R" => (10, 22),
            "side_hair_L" | "side_hair_R" => (8, 16),
            "skirt_back" => (8, 12),
            "tail" => (6, 14),
            "ear_L" | "ear_R" | "ear_inner_L" | "ear_inner_R" => (8, 8),
            "front_bangs" => (8, 12),
            "torso_front" | "torso_base" => (8, 10),
            "leg_L" | "leg_R" => (4, 6),
            _ => (6, 6),
        }
    }
}

/// Precomputed per-frame v3 Live2D 9-point perspective warp + bas-relief 3D rig state.
#[derive(Debug, Clone, Copy)]
pub struct Rig3DFrame {
    pub neck: Pivot,
    pub waist: Pivot,
    pub head_cx: f32,
    pub head_cy: f32,
    pub head_rx: f32,
    pub head_ry: f32,
    pub head_rz: f32,
    pub body_rx: f32,
    pub body_rz: f32,

    pub hx: f32,
    pub hy: f32,
    pub cheek_sculpt: f32,

    // Precomputed sin/cos for Head 3D (pitch, yaw, roll)
    h_sp: f32,
    h_cp: f32,
    h_sy: f32,
    h_cy: f32,
    h_sr: f32,
    h_cr: f32,

    // Precomputed sin/cos for Body 3D (pitch, yaw, roll)
    b_sp: f32,
    b_cp: f32,
    b_sy: f32,
    b_cy: f32,
    b_sr: f32,
    b_cr: f32,

    pub space_x: f32,
    pub space_y: f32,

    // Dual-zone perspective parameters (guarantees zero neck-seam drift)
    pub head_pivot_y: f32,
    pub head_cam_dist: f32,
    pub body_cam_dist: f32,
    pub neck_2d_x: f32,
    pub neck_2d_y: f32,
    pub neck_proj_ox: f32,
    pub neck_proj_oy: f32,

    pub view: ViewTransform,
    pub depth_z: f32,
    pub inv_win_w: f32,
    pub inv_win_h: f32,
}

impl Rig3DFrame {
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        manifest: &CharacterManifest,
        view: ViewTransform,
        win_w: f32,
        win_h: f32,
        hx: f32,
        hy: f32,
        hz: f32,
        bx: f32,
        by: f32,
        bz: f32,
        breath: f32,
        breath_delayed: f32,
        strength: f32,
    ) -> Self {
        let cfg = &manifest.rig_3d;
        let s = strength.clamp(0.2, 2.0);
        let head_c = cfg.head_center.unwrap_or_else(|| manifest.eye_anchor());
        let head_r = cfg.head_radius.unwrap_or(Pivot {
            x: (manifest.canvas.width * 0.13).max(40.0),
            y: (manifest.canvas.height * 0.085).max(40.0),
        });
        let head_rx = head_r.x.max(40.0);
        let head_ry = head_r.y.max(40.0);
        let head_rz = head_rx * cfg.head_depth_ratio.clamp(0.20, 1.20);

        let body_rx = manifest
            .layers
            .iter()
            .find(|l| l.role == "torso_front" || l.role == "torso_base")
            .map(|t| (t.w * 0.48).max(head_rx * 1.1))
            .unwrap_or(head_rx * 1.45);
        let body_rz = body_rx * 0.26;

        // World-space 3D angles (no double-stacking of body yaw/pitch onto head)
        let head_yaw = (hx * cfg.yaw_deg).to_radians() * s;
        let head_pitch = (if hy >= 0.0 {
            hy * cfg.pitch_down_deg
        } else {
            hy * cfg.pitch_up_deg
        })
        .to_radians()
            * s;
        let head_roll = (hz * cfg.roll_deg + bz * cfg.body_roll_deg * 0.35).to_radians() * s;

        let body_yaw = (bx * cfg.body_yaw_deg).to_radians() * s;
        let body_pitch = (by * cfg.body_pitch_deg).to_radians() * s;
        let body_roll = (bz * cfg.body_roll_deg).to_radians() * s;

        let (h_sp, h_cp) = head_pitch.sin_cos();
        let (h_sy, h_cy) = head_yaw.sin_cos();
        let (h_sr, h_cr) = head_roll.sin_cos();

        let (b_sp, b_cp) = body_pitch.sin_cos();
        let (b_sy, b_cy) = body_yaw.sin_cos();
        let (b_sr, b_cr) = body_roll.sin_cos();

        let fov = (cfg.perspective_fov * (0.72 + 0.28 * s)).clamp(0.25, 2.2);
        let head_cam_dist = (head_rx * 5.0 / fov).max(head_rx * 2.5);
        let body_cam_dist = head_cam_dist * 2.6;

        let space_x = bx * 18.0 + hx * 5.0;
        let space_y = breath * -6.0 + by * 10.0;
        let depth_z = 1.0 - by * 0.022 + breath * 0.007;
        let head_tx = bx * 3.5 + hx * 3.5;
        // Subtle pitch vertical shift (look-up lifts head cleanly exposing neck_cylinder; look-down tucks chin!)
        let head_ty = by * 2.0 + hy * 6.5 + breath_delayed * -3.5;

        let neck = manifest.neck_pivot;
        let waist = manifest.waist_pivot;
        let head_pivot_y = neck.y * 0.48 + head_c.y * 0.52;

        // Project `neck_pivot` through Body 3D transform so Head anchors seamlessly to torso
        let (nx3, ny3, nz3) = rot_pyr(
            neck.x - waist.x,
            neck.y - waist.y,
            0.0,
            b_sp,
            b_cp,
            b_sy,
            b_cy,
            b_sr,
            b_cr,
        );
        let nb_x = waist.x + nx3 + space_x;
        let nb_y = waist.y + ny3 + space_y;
        let nb_persp = body_cam_dist / (body_cam_dist - nz3).max(body_cam_dist * 0.40);
        let neck_2d_x = waist.x + (nb_x - waist.x) * nb_persp + head_tx;
        let neck_2d_y = waist.y + (nb_y - waist.y) * nb_persp + head_ty;

        // Pin rotated neck bottom strictly onto `(neck_2d_x, neck_2d_y)`
        let (nrx, nry, nrz) = rot_pyr(0.0, neck.y - head_pivot_y, 0.0, h_sp, h_cp, h_sy, h_cy, h_sr, h_cr);
        let oc_x = head_c.x - neck.x;
        let oc_y = head_c.y - head_pivot_y;
        let n_persp = head_cam_dist / (head_cam_dist - nrz).max(head_cam_dist * 0.40);
        let neck_proj_ox = oc_x + (nrx - oc_x) * n_persp;
        let neck_proj_oy = oc_y + (nry - oc_y) * n_persp;

        Self {
            neck,
            waist,
            head_cx: head_c.x,
            head_cy: head_c.y,
            head_rx,
            head_ry,
            head_rz,
            body_rx,
            body_rz,
            hx: (hx * s).clamp(-1.25, 1.25),
            hy: (hy * s).clamp(-1.25, 1.25),
            cheek_sculpt: (cfg.cheek_sculpt * s).clamp(0.0, 1.6),
            h_sp,
            h_cp,
            h_sy,
            h_cy,
            h_sr,
            h_cr,
            b_sp,
            b_cp,
            b_sy,
            b_cy,
            b_sr,
            b_cr,
            space_x,
            space_y,
            head_pivot_y,
            head_cam_dist,
            body_cam_dist,
            neck_2d_x,
            neck_2d_y,
            neck_proj_ox,
            neck_proj_oy,
            view,
            depth_z,
            inv_win_w: 1.0 / win_w.max(1.0),
            inv_win_h: 1.0 / win_h.max(1.0),
        }
    }

    /// Apply cohesive musical waist/knee bounce & lateral groove offset (keeps head locked to neck).
    #[inline]
    pub fn with_groove(mut self, gx: f32, gy: f32) -> Self {
        self.space_x += gx;
        self.space_y += gy;
        self.neck_2d_x += gx;
        self.neck_2d_y += gy;
        self
    }

    #[allow(clippy::too_many_arguments)]
    #[inline]
    fn head_point(
        &self,
        x: f32,
        y: f32,
        depth_bias: f32,
        dome_scale: f32,
        warp_weight: f32,
        neck_fade: bool,
        shade_weight: f32,
        extra_z_norm: f32,
    ) -> (f32, f32, f32) {
        let mut shade = 1.0f32;
        let nx = ((x - self.head_cx) / self.head_rx).clamp(-1.8, 1.8);
        let ny = ((y - self.head_cy) / self.head_ry).clamp(-1.8, 1.8);
        let r2 = (nx * nx * 0.72 + ny * ny * 0.68).min(0.96);
        let dome = (1.0 - r2).max(0.0).sqrt();

        let mut lx = x;
        let mut ly = y;
        let mut lz = self.head_rz * (depth_bias + dome_scale * dome + extra_z_norm);

        if neck_fade {
            let neck_t = ((self.neck.y - y) / (self.head_ry * 0.45)).clamp(0.0, 1.0);
            lz *= neck_t;
        }

        // === v3 Live2D 9-Point Nonlinear Perspective Warp Deformer ===
        // Creates authentic wide-angle Cubism 9-axis silhouette & facial perspective
        // while keeping crown, ears, bangs, eyes, nose, and chin 100% cohesive!
        let ww = warp_weight * self.cheek_sculpt;
        if ww > 0.005 {
            let brow_w = ((-ny + 0.05) / 1.15).clamp(0.0, 1.25);
            let chin_w = ((ny - 0.12) / 0.88).clamp(0.0, 1.15);
            let cheek_band = (1.0 - ((ny - 0.14) / 0.86).powi(2)).max(0.0);

            // 1. Pitch wide-angle trapezoidal keystone (forehead bloom + chin taper on look-down;
            //    inverse on look-up!)
            if self.hy > 0.0 {
                let down = self.hy;
                let keystone_sx = 1.0 + (brow_w * 0.125 - chin_w * 0.115 + cheek_band * 0.025) * down * ww;
                lx = self.head_cx + (lx - self.head_cx) * keystone_sx;
                // Chin compresses subtly upward toward eyes while forehead advances down-forward
                ly -= chin_w * 0.052 * down * self.head_ry * ww;
                ly -= brow_w * 0.022 * down * self.head_ry * ww;
            } else {
                let up = -self.hy;
                let keystone_sx = 1.0 + (-brow_w * 0.098 + chin_w * 0.085) * up * ww;
                lx = self.head_cx + (lx - self.head_cx) * keystone_sx;
                // Forehead drops/compresses back while chin lifts forward cleanly over neck
                ly += brow_w * 0.062 * up * self.head_ry * ww;
                ly -= chin_w * 0.034 * up * self.head_ry * ww;
            }

            // 2. Yaw asymmetric 3/4 perspective foreshortening + chin-tip turn shift!
            let far_side = (nx * self.hx).max(0.0).min(1.25);
            let near_side = (-nx * self.hx).max(0.0).min(1.25);
            // Far side compresses progressively in X, near side blooms gently
            let yaw_dx = (-far_side * far_side * 0.052 + near_side * 0.024)
                * self.hx.signum()
                * self.head_rx
                * (0.45 + 0.55 * cheek_band)
                * ww;
            lx += yaw_dx;

            // Authentic anime 3/4 chin-tip shift toward the turning direction
            let chin_tip = ((ny - 0.45) / 0.55).clamp(0.0, 1.0);
            lx += self.hx * 0.072 * self.head_rx * (chin_tip * chin_tip) * ww;

            // Diagonal corner perspective synergy (near-top lifts slightly, far-bottom tucks)
            let corner_y = (near_side * 0.020 - far_side * 0.022) * (ny - 0.1) * self.head_ry * self.hx.abs() * ww;
            ly += corner_y;
        }

        // World-space 3D Head rotation around anatomical skull-base pivot
        let (mut dx, mut dy, mut dz) = rot_pyr(
            lx - self.neck.x,
            ly - self.head_pivot_y,
            lz,
            self.h_sp,
            self.h_cp,
            self.h_sy,
            self.h_cy,
            self.h_sr,
            self.h_cr,
        );

        // Gravity drape for long hair hanging below the neck
        if ly > self.neck.y && depth_bias < -0.15 {
            let drop = ((ly - self.neck.y) / (self.head_ry * 1.6)).clamp(0.0, 2.5);
            let drape = (drop / (1.0 + drop)) * 0.72;
            let raw_dx = lx - self.neck.x;
            let raw_dy = ly - self.head_pivot_y;
            dx = dx * (1.0 - drape) + (raw_dx + lz * self.h_sy * 0.65) * drape;
            dy = dy * (1.0 - drape) + raw_dy * drape;
            dz *= 1.0 - drape * 0.45;
        }

        // Dynamic 9-axis anime cel-shading: subtle far-side cool shade + near-side soft luminance
        // + forehead bang AO on look-down!
        if shade_weight > 0.01 {
            let far_turn = (nx * self.hx).max(0.0).min(1.2);
            let near_turn = (-nx * self.hx).max(0.0).min(1.2);
            let brow_ao = ((-ny - 0.15) / 0.85).clamp(0.0, 1.0) * self.hy.max(0.0) * 0.14;
            let chin_ao = ((ny - 0.55) / 0.45).clamp(0.0, 1.0) * self.hy.max(0.0) * 0.12;
            let back_ao = if depth_bias < -0.25 { 0.12 } else { 0.0 };
            let s_delta = (-far_turn * 0.22 + near_turn * 0.03 - brow_ao - chin_ao - back_ao) * shade_weight;
            shade = (1.0 + s_delta).clamp(0.68, 1.04);
        }

        // Neck-anchored wide-angle perspective around head optical center
        let oc_x = self.head_cx - self.neck.x;
        let oc_y = self.head_cy - self.head_pivot_y;
        let persp = self.head_cam_dist / (self.head_cam_dist - dz).max(self.head_cam_dist * 0.40);
        (
            self.neck_2d_x + (oc_x + (dx - oc_x) * persp - self.neck_proj_ox),
            self.neck_2d_y + (oc_y + (dy - oc_y) * persp - self.neck_proj_oy),
            shade,
        )
    }

    /// Project a character-canvas point `(x, y)` through v3 9-point perspective warp + bas-relief 3D,
    /// returning `(ndc_x, ndc_y, shade)` where `shade` drives D3D11 dynamic anime cel-shading!
    #[inline]
    pub fn project_to_ndc_shaded(
        &self,
        x: f32,
        y: f32,
        surface: RigSurface,
        extra_z_norm: f32,
    ) -> (f32, f32, f32) {
        let mut shade = 1.0f32;
        let (sx, sy) = match surface {
            RigSurface::Head {
                depth_bias,
                dome_scale,
                warp_weight,
                neck_fade,
                shade_weight,
            } => {
                let (hx2, hy2, sh) = self.head_point(x, y, depth_bias, dome_scale, warp_weight, neck_fade, shade_weight, extra_z_norm);
                shade = sh;
                (hx2, hy2)
            }
            RigSurface::Hair { depth_bias, dome_scale, shade_weight } => {
                // Hair is NOT a rigid 9-axis surface: only the scalp root rides the head rotation,
                // everything below hangs straight down under gravity (no pitch swing / perspective fling).
                let attach_y = self.head_cy - self.head_ry * 0.10;
                let ww = 0.0f32;
                let (fx, fy, fsh) = self.head_point(x, y.min(attach_y), depth_bias, dome_scale, ww, false, shade_weight, extra_z_norm);
                shade = fsh;
                if y <= attach_y {
                    (fx, fy)
                } else {
                    let hang = y - attach_y;
                    let t = (hang / (self.head_ry * 0.55)).clamp(0.0, 1.0);
                    let t = t * t * (3.0 - 2.0 * t);
                    let (rx, ry, _) = self.head_point(x, y, depth_bias, dome_scale, ww, false, shade_weight, extra_z_norm);
                    let hx3 = fx;
                    let hy3 = fy + hang;
                    (rx + (hx3 - rx) * t, ry + (hy3 - ry) * t)
                }
            }
            RigSurface::Body { depth_bias, cyl_scale, is_neck } => {
                let bnx = ((x - self.waist.x) / self.body_rx).clamp(-1.4, 1.4);
                let cyl = (1.0 - (bnx * bnx * 0.65).min(0.92)).max(0.0).sqrt();
                let lz = self.body_rz * (depth_bias + cyl_scale * cyl) + extra_z_norm * self.head_rz;
                let (bx3, by3, bz3) = rot_pyr(
                    x - self.waist.x,
                    y - self.waist.y,
                    lz,
                    self.b_sp,
                    self.b_cp,
                    self.b_sy,
                    self.b_cy,
                    self.b_sr,
                    self.b_cr,
                );
                let px = self.waist.x + bx3 + self.space_x;
                let py = self.waist.y + by3 + self.space_y;
                let persp = self.body_cam_dist / (self.body_cam_dist - bz3).max(self.body_cam_dist * 0.40);

                // Dynamic real-time chin-cast shadow on the independent neck cylinder!
                if is_neck {
                    let chin_y = self.neck.y + self.hy * 14.0;
                    let dist_below = (y - (chin_y - 26.0)) / 42.0;
                    let cast = (1.0 - dist_below.clamp(0.0, 1.0)).powf(1.3);
                    let pitch_mul = (0.55 + self.hy * 0.35).clamp(0.22, 0.95);
                    shade = (1.0 - cast * pitch_mul * 0.42).clamp(0.56, 1.0);
                }
                (
                    self.waist.x + (px - self.waist.x) * persp,
                    self.waist.y + (py - self.waist.y) * persp,
                )
            }
            RigSurface::Root { depth_bias } => {
                let px = x + self.space_x * 0.35;
                let py = y + self.space_y * 0.15;
                let pz = depth_bias * self.body_rz + extra_z_norm * self.head_rz;
                let persp = self.body_cam_dist / (self.body_cam_dist - pz).max(self.body_cam_dist * 0.40);
                (
                    self.waist.x + (px - self.waist.x) * persp,
                    self.waist.y + (py - self.waist.y) * persp,
                )
            }
        };

        let sc = self.view.scale * self.depth_z;
        let cx = (sx - self.view.w * 0.5) * sc + self.view.origin_x;
        let cy = (sy - self.view.h * self.view.focus_y) * sc + self.view.origin_y;
        (cx * self.inv_win_w * 2.0 - 1.0, 1.0 - cy * self.inv_win_h * 2.0, shade)
    }

    #[cfg(test)]
    #[inline]
    pub fn project_to_ndc(&self, x: f32, y: f32, surface: RigSurface, extra_z_norm: f32) -> (f32, f32) {
        let (nx, ny, _) = self.project_to_ndc_shaded(x, y, surface, extra_z_norm);
        (nx, ny)
    }
}

/// Apply Pitch (X), then Yaw (Y), then Roll (Z) in screen coordinates (+X right, +Y down, +Z toward viewer).
#[inline]
fn rot_pyr(
    x: f32,
    y: f32,
    z: f32,
    sp: f32,
    cp: f32,
    sy: f32,
    cy: f32,
    sr: f32,
    cr: f32,
) -> (f32, f32, f32) {
    let y1 = y * cp + z * sp;
    let z1 = -y * sp + z * cp;
    let x2 = x * cy + z1 * sy;
    let z2 = -x * sy + z1 * cy;
    let x3 = x2 * cr - y1 * sr;
    let y3 = x2 * sr + y1 * cr;
    (x3, y3, z2)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::manifest::{CanvasSize, CharacterMeta, Rig3DConfig};
    use std::collections::HashMap;

    fn sample_manifest() -> CharacterManifest {
        let mut m = CharacterManifest {
            meta: CharacterMeta::default(),
            canvas: CanvasSize { width: 1512.0, height: 2688.0 },
            neck_pivot: Pivot { x: 756.0, y: 605.0 },
            waist_pivot: Pivot { x: 756.0, y: 1150.0 },
            layers: vec![],
            pro_sprites: HashMap::new(),
            rig_3d: Rig3DConfig::default(),
        };
        m.normalize();
        m
    }

    #[test]
    fn yaw_and_pitch_perspective_invariants() {
        let m = sample_manifest();
        let view = ViewTransform {
            origin_x: 150.0,
            origin_y: 260.0,
            scale: 0.2,
            w: 1512.0,
            h: 2688.0,
            focus_y: 0.5,
        };

        // 1. Yaw right (+1.0): nose/bangs move right, back hair moves left with clear volumetric separation
        let r_right = Rig3DFrame::new(&m, view, 300.0, 520.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0);
        let r_rest = Rig3DFrame::new(&m, view, 300.0, 520.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0);
        let nose_surf = RigSurface::for_role("nose", Some("nose"));
        let back_surf = RigSurface::for_role("back_hair_C", None);
        let (nx0, _) = r_rest.project_to_ndc(756.0, 498.0, nose_surf, 0.0);
        let (nx1, _) = r_right.project_to_ndc(756.0, 498.0, nose_surf, 0.0);
        let (bx0, _) = r_rest.project_to_ndc(756.0, 440.0, back_surf, 0.0);
        let (bx1, _) = r_right.project_to_ndc(756.0, 440.0, back_surf, 0.0);
        assert!(nx1 > nx0 + 0.015, "nose must shift right on +yaw: {nx0} -> {nx1}");
        assert!(bx1 < bx0, "back hair must shift left on +yaw: {bx0} -> {bx1}");
        assert!(nx1 - bx1 > 0.025, "front-to-back volumetric parallax must be clear: front={nx1}, back={bx1}");

        // 2. Pitch down (+1.0): forehead widens markedly relative to chin (v3 9-point wide-angle keystone!)
        let r_down = Rig3DFrame::new(&m, view, 300.0, 520.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0);
        let face_surf = RigSurface::for_role("head_base", Some("head_base_clean"));
        let (fl_x, _) = r_down.project_to_ndc(640.0, 290.0, face_surf, 0.0);
        let (fr_x, _) = r_down.project_to_ndc(872.0, 290.0, face_surf, 0.0);
        let (cl_x, _) = r_down.project_to_ndc(640.0, 585.0, face_surf, 0.0);
        let (cr_x, _) = r_down.project_to_ndc(872.0, 585.0, face_surf, 0.0);
        let forehead_w = fr_x - fl_x;
        let chin_w = cr_x - cl_x;
        assert!(
            forehead_w > chin_w * 1.15,
            "v3 look-down forehead ({forehead_w}) must be vividly wider than chin ({chin_w})"
        );

        // 3. Anti-cyclops safety: at extreme left+down turn, BOTH eyes stay comfortably inside face cheeks!
        let r_ext = Rig3DFrame::new(&m, view, 300.0, 520.0, -1.0, 1.0, -1.0, -0.8, 0.7, -0.5, 0.0, 0.0, 1.0);
        let eye_surf = RigSurface::for_role("eye_sclera_L", None);
        let (cheek_l_x, _) = r_ext.project_to_ndc(580.0, 463.0, face_surf, 0.0);
        let (cheek_r_x, _) = r_ext.project_to_ndc(932.0, 463.0, face_surf, 0.0);
        let (eye_l_x, _) = r_ext.project_to_ndc(688.0, 463.0, eye_surf, 0.0);
        let (eye_r_x, _) = r_ext.project_to_ndc(824.0, 463.0, eye_surf, 0.0);
        assert!(eye_l_x > cheek_l_x + 0.035, "far left eye ({eye_l_x}) must stay well inside left cheek ({cheek_l_x})");
        assert!(eye_r_x < cheek_r_x - 0.035, "near right eye ({eye_r_x}) must stay well inside right cheek ({cheek_r_x})");

        // 4. Dynamic neck shadow deepens on look-down vs look-up!
        let neck_surf = RigSurface::for_role("neck", Some("neck_cylinder"));
        let r_up = Rig3DFrame::new(&m, view, 300.0, 520.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0);
        let (_, _, sh_down) = r_down.project_to_ndc_shaded(756.0, 595.0, neck_surf, 0.0);
        let (_, _, sh_up) = r_up.project_to_ndc_shaded(756.0, 595.0, neck_surf, 0.0);
        assert!(sh_down < sh_up - 0.08, "neck under chin must shade darker on look-down ({sh_down}) than look-up ({sh_up})");
    }
}
