---
name: l2d-manifest-builder
description: >-
  Package keyed Live2D PNG sprites into a portable, engine-ready Character Pack
  (`manifest.json` + `assets/*.png`), auto-calculate pivots/hitboxes/rig3d defaults,
  register Pro Pack sprites, and run strict structural validation. Use whenever
  creating, updating, adding outfits/presets to, or debugging a Character Pack manifest.
---

# Live2D Character Pack & Manifest Builder

Builds and validates the universal `manifest.json` format consumed by `albedo-pet` (and
compatible with `l2d-layer-processor/scripts/export_psd.py` and `qc-sheet`).

## Target Character Pack Layout

```text
<character_dir>/
├── manifest.json
└── assets/
    ├── head_base.png
    ├── eye_sclera_L.png
    ├── eye_iris_L.png
    ├── eye_lash_L.png
    ├── ...
```

## Tool Included: [manifest_tool.py](./scripts/manifest_tool.py)

### 1. Initialize a New `manifest.json` from Keyed Assets or a Layer Spec
```bash
uv run .agents/skills/l2d-manifest-builder/scripts/manifest_tool.py init \
  --char-dir work/character \
  --id my_char \
  --name "My Character" \
  --canvas-w 1512 --canvas-h 2688 \
  --spec work/layers_spec.json
```
- If `--spec` is omitted, `init` scans `<char_dir>/assets/*.png`, reads each PNG's exact
  dimensions, infers standard `role` and `group` names from filenames, computes default
  `neckPivot`, `waistPivot`, `eyeAnchor`, `hitboxes`, `presets`, `moods`, and `rig3d`.
- If `--spec` is provided (a JSON array of `{id, file?, group?, role?, x, y, px?, py?, opacity?, zOffset?, meshDiv?}`),
  `init` automatically fills exact `w`/`h` from the PNG files on disk and auto-infers any omitted
  pivots, hitboxes, or `rig3d` values.

### 2. Register Pro Pack Sprites into `proSprites`
```bash
uv run .agents/skills/l2d-manifest-builder/scripts/manifest_tool.py register-pro \
  --manifest work/character/manifest.json \
  --spec work/pro_sprites_spec.json
```
Supports all Pro Pack keys:
- Facial & expression upgrades: `eye_smile_L/R`, `eye_lower_L/R`, `mouth_inner`, `mouth_teeth`, `mouth_tongue`, `mouth_cat_line`, `face_blush`, `face_sweat`, `eye_star_fx_L/R`
- Bangs, ahoge & v3 9-axis anatomy: `<prefix>_bang_L/C/R`, `<prefix>_ahoge`, `neck_cylinder`, `head_base_clean`, `nose`, `<prefix>_cranium_back`, `<prefix>_ear_outer/inner_L/R`
- Multi-strand silk hair & outfit deep-split: `g_back_inner` / `g_back_tip_C`, `g_back_strand_L1/L2/R1/R2`, `c_twintail_inner/outer_L/R`, `g_side_curl_L/R` / `c_side_sub_L/R`, `<prefix>_wisp_L/R`, articulated arms (`*_arm_upper_L/R`, `*_arm_forearm_L/R`), and independent cloth/ribbon/chain/brooch/charm layers.
- Always set the exact `"group"` (e.g., `starlight_hair`, `casual_hair`, `starlight_outfit`, `casual_outfit`) on outfit-specific `proSprites` so `albedo-pet` loads only active-skin textures into GPU VRAM!

### 3. Strictly Validate a Character Pack Before Display
Always run `validate` before deploying or launching `albedo-pet`:
```bash
uv run .agents/skills/l2d-manifest-builder/scripts/manifest_tool.py validate \
  --manifest work/character/manifest.json
```
Validation checks:
- JSON structure, positive `canvas` dimensions, `neckPivot` / `waistPivot` inside canvas
- Every `layers[]` and `proSprites{}` asset exists on disk, opens as RGBA, and has non-zero alpha
- Stored `w`/`h` matches the actual PNG dimensions on disk (catches stale metadata after rescaling)
- No duplicate layer IDs; required core roles (`head_base`, `eye_sclera_L/R`, `eye_iris_L/R`, `eye_lash_L/R`) present
- Every declared preset matches at least one hair/outfit group
- Sanity warnings for out-of-bounds layers or neck/head pivot misalignment

See [manifest_schema.md](./references/manifest_schema.md) for the complete schema, all recognized
`role` names, `proSprites` keys, `group` conventions, and `rig3d` tuning fields.
