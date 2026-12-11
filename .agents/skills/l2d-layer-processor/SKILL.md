---
name: l2d-layer-processor
description: >-
  Post-process raw white-background nano-banana-3 outputs into halo-free RGBA Live2D
  sprites, master-sliced 3-lock bangs with forehead shadows, Cubism-ready PackBits RLE
  PSDs, and dark/light/checkerboard QC contact sheets. Use after generating raw L2D
  parts or whenever fixing white halos, dirty edges, slicing multi-part sheets, or
  exporting a layered PSD.
---

# Live2D Layer Processor (Matting, Slicing, PSD & QC)

Transforms raw pure-white-background (`#FFFFFF`) AI outputs into production RGBA Live2D
assets with zero green spill, zero white halos, intact interior white highlights/teeth/lace,
and verified Photoshop/Cubism PSD exports.

## Scripts Included

1. [key_and_slice.py](./scripts/key_and_slice.py) — All-in-one matting, defringing, slicing, mirroring, and QC renderer.
2. [export_psd.py](./scripts/export_psd.py) — Cubism-ready PackBits RLE PSD exporter + `psd_tools` verifier.

Both scripts include PEP 723 inline dependencies — run them directly with `uv run <script> ...`
(no virtualenv setup required).

## Standard Post-Processing Workflow

### 1. Choose the Right Keying Mode
- **Solid layers** (`head_base`, hair, clothes, teeth, sparkles, sweat drop, accessories):
  Use `key --mode barrier` (closed-barrier exterior flood-fill + linear white un-premultiplication
  + foreground-pull defringe). This preserves **100% opaque pure-white interiors** (sclera,
  teeth, socks, white lace, star glints) while keeping outer AA edges silky smooth.
  Add `--open-holes` for hair/lace layers that have enclosed background gaps between strands.
- **Fine stroke / translucent layers** (eyelashes, crescent smile eyes, lower lashes, closed lip
  lineart, cheek blush):
  Use `key --mode soft` (linear white un-multiplication against `#FFFFFF`), which captures
  1px delicate lashes and soft airbrushed blush without jagged binary cutoffs.

```bash
# Solid part (preserves white interiors) + tight crop + optional resize
uv run .agents/skills/l2d-layer-processor/scripts/key_and_slice.py key \
  --in work/raw/head_base.png \
  --out work/assets/head_base.png \
  --mode barrier --tol 4.2 --defringe 1 --tight-crop

# Hair part with enclosed white gaps between lower strands (protects bright upper crown highlights!)
uv run .agents/skills/l2d-layer-processor/scripts/key_and_slice.py key \
  --in work/raw/back_hair.png \
  --out work/assets/back_hair.png \
  --mode barrier --tol 4.4 --open-holes --hole-min-px 36 --hole-min-y-frac 0.34 --defringe 1 --tight-crop

# Ultra-thin airy wisps / flyaway strands (clears enclosed background loops without eroding 1px tips)
uv run .agents/skills/l2d-layer-processor/scripts/key_and_slice.py key \
  --in work/raw/wisp_L.png \
  --out work/assets/wisp_L.png \
  --mode barrier --tol 4.5 --open-holes --hole-min-px 15 --defringe 0 --tight-crop

# Pendant gem / charm with a top jump-ring hole (clears upper ring only; keeps white highlights on lower charm solid!)
uv run .agents/skills/l2d-layer-processor/scripts/key_and_slice.py key \
  --in work/raw/choker_gem.png \
  --out work/assets/choker_gem.png \
  --mode barrier --tol 4.4 --open-holes --hole-max-y-frac 0.35 --defringe 1 --tight-crop

# Fine strokes / eyelashes / blush
uv run .agents/skills/l2d-layer-processor/scripts/key_and_slice.py key \
  --in work/raw/mouth_cat.png \
  --out work/assets/mouth_cat_line.png \
  --mode soft --white-thresh 8.0 --full-dist 130.0 --boost 1.2 --tight-crop
```

### 2. Slice Multi-Part Sheets
- **Regular grids** (e.g., 2x2 eye sheet or 2x2 mouth sheet):
  ```bash
  uv run .agents/skills/l2d-layer-processor/scripts/key_and_slice.py slice-grid \
    --in work/raw/raw_mouth_anatomy.png \
    --out-dir work/parts/mouth \
    --rows 2 --cols 2 \
    --names mouth_inner mouth_teeth mouth_tongue mouth_cat_line \
    --modes barrier barrier barrier soft
  ```
- **Irregular horizontal/vertical sheets** (e.g., 1x3 FX row or 1x4 isolated hair locks):
  ```bash
  uv run .agents/skills/l2d-layer-processor/scripts/key_and_slice.py slice-components \
    --in work/raw/raw_fx.png \
    --out-dir work/parts/fx \
    --count 3 --sort x \
    --names face_blush eye_star_fx face_sweat \
    --mode barrier
  ```

### 3. Deterministically Split Front Bangs into 3 Independent Locks + Forehead Shadow
Rather than regenerating bangs with AI (which risks color/shape drift), slice the master
`front_bangs.png` directly into overlapping feathered `bang_L`, `bang_C`, `bang_R` plus a
warm monochrome `bang_shadow.png`:

```bash
uv run .agents/skills/l2d-layer-processor/scripts/key_and_slice.py slice-bangs \
  --in work/assets/front_bangs.png \
  --out-dir work/assets \
  --prefix "" \
  --offset-x 488 --offset-y 148
```
Outputs `bang_L.png`, `bang_C.png`, `bang_R.png`, `bang_shadow.png` and prints exact canvas
coordinates + root pivots ready for `l2d-manifest-builder`.

### 4. Deterministically Extract v3 9-Axis 3D Anatomy Layers (Zero AI Drift)
To unlock `albedo-pet` v3's full 9-axis depth (independent neck lift + dynamic chin-cast shadow,
3D nose apex, hollow 2-layer animal-ear parallax, and smooth back-of-crown hair dome on look-down)
without risking AI color/line drift, run `extract-anatomy` on a validated `manifest.json`:

```bash
uv run .agents/skills/l2d-layer-processor/scripts/key_and_slice.py extract-anatomy \
  --manifest work/character/manifest.json
```
Generates non-destructive `assets/pro_*.png` files (`head_base_clean`, `neck_cylinder`, `nose`,
`<proPrefix>_ear_outer/inner_L/R`, `<proPrefix>_cranium_back`) and registers them automatically
in `manifest.json["proSprites"]` (original `head_base.png` and `ear_L/R.png` remain intact for
classic 2D fallback). Always visually inspect the extracted sprites on a dark QC grid!

### 5. Mirror Symmetric L/R Assets
```bash
uv run .agents/skills/l2d-layer-processor/scripts/key_and_slice.py mirror \
  --in work/assets/ear_L.png --out work/assets/ear_R.png \
  --canvas-w 1512 --x 520 --y 80 --px 610 --py 240
```

### 6. Render Mandatory Multi-Background QC Composite
Always verify keyed parts on **dark navy (`#121628`)**, **light neutral**, and **checkerboard**
before shipping — white halos invisible on light backgrounds jump out immediately on dark navy:

```bash
# From a manifest.json (composes full character + optional head close-up)
uv run .agents/skills/l2d-layer-processor/scripts/key_and_slice.py qc-sheet \
  --manifest work/character/manifest.json \
  --out work/qc/character_qc.png \
  --head-crop

# Or contact sheet of all PNGs in a parts folder
uv run .agents/skills/l2d-layer-processor/scripts/key_and_slice.py qc-sheet \
  --parts-dir work/assets \
  --out work/qc/parts_grid_qc.png
```

### 7. Export Cubism-Ready PSD (Optional — for Live2D Cubism Editor)
```bash
uv run .agents/skills/l2d-layer-processor/scripts/export_psd.py \
  --manifest work/character/manifest.json \
  --out work/character.psd \
  --verify
```

See [matting_and_qc.md](./references/matting_and_qc.md) for parameter tuning tables and
defect troubleshooting.
