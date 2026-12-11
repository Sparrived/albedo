# Matting Parameter Tuning & Defect Troubleshooting

## 1. Matting Mode & Parameter Cheatsheet

| Asset Category | Mode | Recommended Flags | Why |
| :--- | :---: | :--- | :--- |
| `head_base`, torso, clothes, solid hair cores (`strand_1`), white ribbons, ears, tail | `barrier` | `--tol 4.2 --edge-soft 15 --defringe 1` | Exterior flood-fill keeps pure-white interior highlights, socks, lace, hair crown shine, and sclera 100% opaque while eliminating white outer halos. |
| Open multi-strand hair (`back_tip_C`, `strand_2`, twintails, lace/chains/bows) | `barrier` | `--tol 4.4 --open-holes --hole-min-px 36 --hole-min-y-frac 0.34 --defringe 1` | Clears enclosed white background gaps between colored lower strands/chain links while `--hole-min-y-frac` protects bright upper hair crown highlights from getting punched! |
| Delicate cheek/temple air wisps (`wisp_L/R`) | `barrier` | `--tol 4.5 --open-holes --hole-min-px 15 --defringe 0` | Clears enclosed white loops between the main wisp and thin outer flyaway strand, while `--defringe 0` avoids eroding delicate 1–2px tips. |
| Hanging gems / fish charms with top jump rings | `barrier` | `--tol 4.4 --open-holes --hole-max-y-frac 0.35 --defringe 1` | Opens the top jump-ring hole while keeping white specular glints on the lower charm/gem body 100% solid. |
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
3. **White clothes / hair highlights / gems / white ribbons got punched with dark transparent holes**:
   - **Cause**: Ran unrestricted `--open-holes` on solid hair crowns (`strand_L1/R1`, upper `back_tip_C`), white waist ribbons, or bright charm highlights.
   - **Fix**: For solid lush hair cores and white ribbons, omit `--open-holes` completely (exterior flood-fill only). For flowing veils/strands that need lower-gap clearing, add `--hole-min-y-frac 0.34 --hole-min-px 36`; for top-ring charms/gems, add `--hole-max-y-frac 0.35`.
4. **White enclosed sliver trapped inside thin hair wisps, chains, or ribbon loops**:
   - **Cause**: Exterior-only flood-fill cannot reach background pixels completely enclosed by a closed loop (e.g., thin flyaway strand looping back to the main wisp, chain links, bow loops).
   - **Fix**: Enable `--open-holes --hole-min-px 15` (with `--defringe 0` on fine wisps so thin strokes are not eroded).
5. **Protruding outer hair roots or flat cutout seams during wind/breeze motion**:
   - **Cause**: Multi-strand hair top roots sit too far outward/upward or contain a flat horizontal shoulder-cutout edge from the reference.
   - **Fix**: Always verify multi-strand hair in a **Rest + Rotated Breeze** dark-navy QC composite; tuck outer strand roots slightly inward/down behind the head/bows/clips and regenerate any strand with a flat cutout seam.
6. **Visible gap or color mismatch between 3 bang locks (`bang_L`, `bang_C`, `bang_R`)**:
   - **Cause**: AI regenerated each lock independently with slightly different gradient/hue.
   - **Fix**: Discard regenerated bang locks and run `key_and_slice.py slice-bangs` directly on the pristine master `front_bangs.png`.
7. **Neighbor bleed when slicing a multi-part sheet**:
   - **Cause**: Rectangular cell crop cut into an adjacent part.
   - **Fix**: Use `slice-components` instead of `slice-grid` (masks each extracted bounding box by its exact connected component + 2px AA halo).
8. **Dark/muddy `neck_cylinder` or double-fur ghosting inside `ear_outer_L/R` (v3 9-axis anatomy)**:
   - **Cause**: Sampling the chin-shadow rows of `head_base` instead of bright mid-face skin, or leaving original white inner tufts painted inside `ear_outer_L/R`.
   - **Fix**: Use `key_and_slice.py extract-anatomy` — it samples clean mid-face skin with generous top/bottom fades (~20px), cleanly fills the hollow cavity of `ear_outer_L/R` with shaded pastel backing, erodes `ear_inner_L/R` to strip dark outline fringes, and renders band-free radial gradients for `cranium_back`.
