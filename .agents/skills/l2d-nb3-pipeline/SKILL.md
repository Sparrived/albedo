---
name: l2d-nb3-pipeline
description: >-
  End-to-end Live2D character asset generation workflow using nano-banana-3 (or any
  OpenAI-compatible image-generation chat endpoint). Use when the user asks to
  generate, split, restyle, or expand a 2D character into Live2D layers, outfit
  variants, or Pro facial/hair parts with nano-banana-3.
---

# Live2D Generation Pipeline (`nano-banana-3`)

This skill guides an agent from a character concept or reference sheet to a complete,
consistent set of raw white-background Live2D part sheets generated via `nano-banana-3`.
Pair it with:
- [`l2d-layer-processor`](../l2d-layer-processor/SKILL.md) for matting, slicing, defringing, PSD export, and QC sheets
- [`l2d-manifest-builder`](../l2d-manifest-builder/SKILL.md) for packaging `manifest.json` and validating coordinates
- [`l2d-display-guide`](../l2d-display-guide/SKILL.md) for live rendering in `albedo-pet`, OBS capture, and `pet-mcp` integration

## Prerequisites & Configuration

Never hardcode API keys or endpoints in scripts or manifests. Read them from environment
variables (or pass explicit CLI flags):

| Variable | Required | Default | Purpose |
| :--- | :---: | :--- | :--- |
| `NB3_API_KEY` | Yes | — | Bearer token for the OpenAI-compatible image endpoint |
| `NB3_BASE_URL` | No | `https://api.openai.com` | Base URL without trailing `/v1/chat/completions` |
| `NB3_MODEL` | No | `nano-banana-3` | Model name sent in `chat/completions` |

Verify connectivity with a single dry-run or small probe before running a multi-part batch.

## Recommended Pipeline Stages

### Stage 1: Lock the Master Character Reference
1. Start from a clean, symmetrical, front-facing full-body (or half-body) master sheet on a
   **pure solid `#FFFFFF` white background**.
2. If designing a new outfit or hairstyle first, iterate on the full character illustration
   and get explicit user sign-off **before** generating split layers (prevents wasting calls).
3. Lock canonical canvas proportions (recommended `1512x2688` vertical 9:16 for full-body,
   or `1536x1536` / `1512x1890` for half-body).

### Stage 2: Plan the Layer Architecture
Choose the granularity that fits the user's goal:

- **Core Base Pack (~10–14 calls)** — minimum viable rigged character:
  1. `head_base` (clean face + ears-free/hair-free scalp contour, optional separate `neck` cylinder)
  2. Facial parts sheet: `eye_sclera_L/R`, `eye_iris_L/R`, `eye_lash_L/R`, `eyebrow_L/R`, `mouth_happy/cat/o/neutral`
  3. Hair layers: `back_hair_C` (plus optional `back_hair_L`, `back_hair_R` for twintails/waves — avoid bare `back_hair` so `albedo-pet` activates gravity-drape & 2-segment S-curve physics), `front_bangs`, `side_hair_L`, `side_hair_R`
  4. Animal/extra features (if applicable): `ear_L`, `ear_R`, `tail`
  5. Body / Outfit: `torso_front` (plus optional `torso_base`, `torso_back`, `skirt_back`, `waist_bow`), `arm_L/R`, `leg_L/R`, `neck_acc`, `head_crown` / `head_front_acc`, `hair_acc_L/R`
- **Pro Pack A (+3–5 calls)** — studio-grade Live2D liveliness (supported natively by `albedo-pet`):
  1. `raw_eye_smile_and_lower.png`: 2x2 sheet -> `eye_smile_L/R` (crescent closed happy eyes) + `eye_lower_L/R` (dainty lower lashes)
  2. `raw_mouth_anatomy.png`: 2x2 sheet -> `mouth_inner`, `mouth_teeth`, `mouth_tongue`, `mouth_cat_line` (5-part continuous lip-sync)
  3. `raw_face_fx_sheet.png`: 1x3 row -> `face_blush`, `eye_star_fx_L/R`, `face_sweat`
  4. Optional `ahoge` + split bangs (note: for 100% seamless color/line match, prefer slicing `front_bangs` deterministically with `l2d-layer-processor/scripts/key_and_slice.py slice-bangs` rather than regenerating bangs from scratch!).
- **Pro Pack B — Deterministic 9-Axis 3D Anatomy (0 extra AI calls)**:
  - For maximum `albedo-pet` v3 9-axis depth (independent chin/neck lift & dynamic chin shadow, 3D nose apex, hollow 2-layer cat-ear parallax, and full crown volume on look-down), run `l2d-layer-processor/scripts/key_and_slice.py extract-anatomy --manifest <manifest.json>` directly on your keyed master layers! Only generate custom AI parts via Template E if the character has non-standard ear geometry or bold stylized nose/neck accessories.
- **Pro Pack C — Outfit Deep-Split & Articulated Waving Arms (+6–10 calls, optional luxury upgrade)**:
  - Split complex outfits into independently swinging cloth, ribbon, chain, charm, and brooch layers (`bodice_core` + `chest_brooch`, `skirt_front_petti` + `skirt_flap_L/R`, `waist_bow_core` + `waist_ribbon_L/R` + `waist_chain_L/R`, `train_wing_L/R`, `choker_band` + `choker_gem`/`choker_charm`, `orn_top_L/R` + `tassel_L/R`, `tail_charm`), plus 2-segment articulated arms (`arm_upper_L/R` + `arm_forearm_L/R`) for elbow waving on head-pat and speech.
  - Whenever extracting a dangling charm/ribbon/brooch from a parent outfit layer, generate or inpaint a **clean base layer** (e.g., `shorts_clean`, `bodice_core`, trimmed `choker_band`) with the static charm removed so it never double-renders underneath when the dynamic part swings!
- **Pro Pack D — Flagship Multi-Strand Silk Hair (+4–6 calls, optional ultra-silky hair)**:
  - Split `back_hair_C` into a steady shaded inner base (`back_inner`) + a flowing luminous veil (`back_tip_C`), split `back_hair_L/R` (or twintails) into a weighty lush inner strand (`strand_1`/`inner`) + an airy phase-offset outer strand (`strand_2`/`outer`) that separates silkily in motion, and add face-framing `side_curl_L/R` / `side_sub_L/R` + translucent cheek `wisp_L/R`.
  - Pair with `albedo-pet`'s `RigSurface::Hair` gravity-hang projection + 3-stage cascaded S-curve physics so long hair flows fluidly without flinging upward on head pitch.

> **Important Anti-Ghosting Rule**: Do **NOT** generate 45° alternate-angle sprites intended for
> naive alpha cross-fading over front layers — cross-fading front + 45° sprites causes double
> chin/ears/corset ghosting. Use clean front layers driven by 9-axis mesh perspective (`rig3d`)
> and spherical parallax instead.

### Stage 3: Execute Generation via `scripts/nb3_client.py`

Use [nb3_client.py](./scripts/nb3_client.py) — it uses **streaming SSE** (`stream: true`) to avoid
Cloudflare/proxy 524 timeouts on long image generations, supports automatic retries, and enforces
safe bounded concurrency (`--workers 1..4`).

Single image call:
```bash
uv run .agents/skills/l2d-nb3-pipeline/scripts/nb3_client.py single \
  --out work/raw/raw_mouth_anatomy.png \
  --prompt-file work/prompts/mouth.txt \
  --ref work/refs/face_closeup.png
```

Batch execution from a JSON job list (recommended: start with `--workers 2`, max `--workers 4`):
```bash
uv run .agents/skills/l2d-nb3-pipeline/scripts/nb3_client.py batch \
  --jobs work/jobs_batch1.json \
  --workers 3 \
  --delay 1.5
```

Example `jobs_batch1.json`:
```json
[
  {
    "id": "mouth_anatomy",
    "out": "work/raw/raw_mouth_anatomy.png",
    "refs": ["work/refs/face_closeup.png"],
    "prompt": "Live2D Pro-Model 5-part continuous mouth anatomy sheet on a PURE SOLID #FFFFFF WHITE background..."
  }
]
```

See [prompt_playbook.md](./references/prompt_playbook.md) for battle-tested prompt templates,
anchor rules, and style-lock wording.

### Stage 4: Mandatory Visual QC Gate
1. After each batch completes, pass raw outputs to `l2d-layer-processor` to key, slice, and
   render a **dark-navy + light-gray QC composite**.
2. Inspect the QC composite before moving to the next batch:
   - Check facial proportion consistency (eye spacing, eye size, skin tone vs master reference).
   - Check isolation margins (no touching parts on multi-part sheets, no text/boxes/gridlines).
   - Check background purity (flat `#FFFFFF`, zero green cast, zero baked drop shadows).
3. **Context Hygiene Tip**: In long coding/generation sessions, delegate visual inspection of QC
   PNGs to a lightweight subagent returning a structured text-only checklist of defects and fixes.
4. Only regenerate failed individual parts — never throw away passing layers.
