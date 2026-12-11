# Matting Parameter Tuning & Defect Troubleshooting

## 1. Matting Mode & Parameter Cheatsheet

| Asset Category | Mode | Recommended Flags | Why |
| :--- | :---: | :--- | :--- |
| `head_base`, torso, clothes, accessories, ears, tail | `barrier` | `--tol 4.2 --edge-soft 15 --defringe 1` | Exterior flood-fill keeps pure-white interior highlights, socks, lace, and sclera 100% opaque while eliminating white outer halos. |
| Hair (`back_hair`, `front_bangs`, `side_hair_*`) | `barrier` | `--tol 4.0 --open-holes --defringe 1` | `--open-holes` clears enclosed white background triangles trapped between colored strands. |
| Teeth, sclera, sparkling starlight FX, sweat drop | `barrier` | `--tol 4.0 --defringe 0` | Preserves bright pure-white solid centers (`erode_px=0` avoids thinning tiny sparkles). |
| Eyelashes, `eye_smile_*`, `eye_lower_*`, `mouth_cat_line` | `soft` | `--white-thresh 8 --full-dist 135 --boost 1.18` | Linear white un-premultiplication preserves delicate 1–2px anti-aliased strokes cleanly. |
| `face_blush` (airbrushed soft cheek glow) | `soft` | `--white-thresh 10 --full-dist 78 --boost 1.10` | Captures smooth pastel alpha ramp without hard circular edges. |

## 2. Common Defects & Proven Fixes

1. **White milky halo visible on dark backgrounds (`#121628`)**:
   - **Cause**: Semi-transparent outer pixels still retain blended `#FFFFFF` RGB.
   - **Fix**: Ensure `--defringe 1` (or `2` for thicker edges) is enabled in `barrier` mode so interior foreground RGB is pulled into the semi-transparent rim.
2. **Green or dark muddy fringe around thin lines**:
   - **Cause**: Source was generated on a green screen or gray background instead of pure `#FFFFFF`.
   - **Fix**: Always regenerate on pure `#FFFFFF` white background; never use chroma-key green for thin-line anime L2D assets.
3. **White clothes / teeth / eye whites became transparent holes**:
   - **Cause**: Used global brightness thresholding or `--open-holes` on an outfit/eye layer.
   - **Fix**: Switch to `--mode barrier` **without** `--open-holes`, and tighten `--tol` to `3.5–4.0`.
4. **Visible gap or color mismatch between 3 bang locks (`bang_L`, `bang_C`, `bang_R`)**:
   - **Cause**: AI regenerated each lock independently with slightly different gradient/hue.
   - **Fix**: Discard regenerated bang locks and run `key_and_slice.py slice-bangs` directly on the pristine master `front_bangs.png`.
5. **Neighbor bleed when slicing a multi-part sheet**:
   - **Cause**: Rectangular cell crop cut into an adjacent part.
   - **Fix**: Use `slice-components` instead of `slice-grid` (masks each extracted bounding box by its exact connected component + 2px AA halo).
6. **Dark/muddy `neck_cylinder` or double-fur ghosting inside `ear_outer_L/R` (v3 9-axis anatomy)**:
   - **Cause**: Sampling the chin-shadow rows of `head_base` instead of bright mid-face skin, or leaving original white inner tufts painted inside `ear_outer_L/R`.
   - **Fix**: Use `key_and_slice.py extract-anatomy` — it samples clean mid-face skin with generous top/bottom fades (~20px), cleanly fills the hollow cavity of `ear_outer_L/R` with shaded pastel backing, erodes `ear_inner_L/R` to strip dark outline fringes, and renders band-free radial gradients for `cranium_back`.
