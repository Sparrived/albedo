# Character Pack `manifest.json` Schema Reference

Matches `clients/albedo-pet/src/manifest.rs` (`CharacterManifest`). Any omitted optional
fields (`meta.eyeAnchor`, `meta.hitboxes`, `meta.moods`, `meta.presets`, `rig3d.headCenter`,
`rig3d.headRadius`) are auto-inferred at load time from layer geometry.

## Top-Level Structure

```json
{
  "meta": {
    "id": "my_char",
    "name": "Character Name",
    "eyeAnchor": { "x": 756, "y": 463 },
    "hitboxes": {
      "head": { "x0": 560, "y0": 150, "x1": 952, "y1": 540, "particleX": 756, "particleY": 250 },
      "earL": { "x0": 520, "y0": 75, "x1": 695, "y1": 310, "particleX": 610, "particleY": 180 },
      "earR": { "x0": 817, "y0": 75, "x1": 992, "y1": 310, "particleX": 900, "particleY": 180 }
    },
    "presets": [
      { "id": "default", "label": "Default Outfit", "hair": "default", "outfit": "default", "proPrefix": "" },
      { "id": "casual", "label": "Casual", "hair": "casual", "outfit": "casual", "proPrefix": "c" }
    ],
    "moods": [
      { "id": "happy", "label": "开心" },
      { "id": "cat", "label": "猫猫嘴" },
      { "id": "surprised", "label": "惊讶" },
      { "id": "neutral", "label": "平静" }
    ],
    "features": { "ears": true, "tail": true, "acc": true }
  },
  "canvas": { "width": 1512, "height": 2688 },
  "neckPivot": { "x": 756, "y": 600 },
  "waistPivot": { "x": 756, "y": 1080 },
  "rig3d": {
    "enabled": true,
    "yawDeg": 17.5,
    "pitchDownDeg": 15.5,
    "pitchUpDeg": 13.0,
    "rollDeg": 9.5,
    "bodyYawDeg": 7.5,
    "bodyPitchDeg": 5.5,
    "bodyRollDeg": 3.8,
    "perspectiveFov": 1.0,
    "headDepthRatio": 0.42,
    "cheekSculpt": 0.92
  },
  "layers": [
    {
      "id": "head_base",
      "file": "assets/head_base.png",
      "group": "shared",
      "role": "head_base",
      "x": 576, "y": 240, "w": 360, "h": 370,
      "px": 756.0, "py": 580.0,
      "opacity": 1.0
    }
  ],
  "proSprites": {}
}
```

## Layer `group` Naming Conventions

- `shared` / `common`: always active across all presets (face, eyes, mouth, base body).
- `<hair>_hair` / `<hair>_ear` / `<hair>_acc`: active when `state.hair == <hair>` (ears/acc also respect feature toggles).
- `<outfit>_outfit` / `<outfit>_tail` / `<outfit>_doll`: active when `state.outfit == <outfit>` (tail respects feature toggle).
- Alternatively, set `"groups": ["shared", "custom_a", ...]` on a preset to override naming conventions explicitly.

## Recognized Base Layer `role` Values

| Category | Role Values | Behavior |
| :--- | :--- | :--- |
| Head & Neck | `head_base`, `neck` (optional), `nose` (optional), `cranium_back` (optional) | Head 9-axis pivot locked to neck; `head_base` provides face clipping mask. |
| Eyes (Jelly Rig) | `eye_sclera_L`, `eye_sclera_R`, `eye_iris_L`, `eye_iris_R`, `eye_lash_L`, `eye_lash_R`, `eyebrow_L`, `eyebrow_R` | 7-layer jelly eye deformation, blink spring, mouse gaze tracking, and brow follow. |
| Mouth (Base) | `mouth_happy`, `mouth_cat`, `mouth_o`, `mouth_neutral` | Mood switching + lip-sync fallback when `proSprites` continuous mouth is absent. |
| Hair | `back_hair`, `side_hair_L`, `side_hair_R`, `front_bangs`, `bang_shadow` | Secondary spring inertia + curve mesh sway. |
| Features & Acc | `ear_L`, `ear_R`, `tail`, `head_crown`, `head_front_acc`, `neck_acc` | Interactive ear-flick springs, tail sway, and head/neck parallax. |
| Body | `torso_front`, `arm_L`, `arm_R`, `leg_L`, `leg_R` | Breathing + waist-pivot body 3-axis sway. |

## Recognized `proSprites` Keys (Optional Upgrades)

When present in `manifest.json["proSprites"]`, `albedo-pet` upgrades rendering automatically:

- **Pro Eyes**: `eye_smile_L`, `eye_smile_R` (crescent happy eyes on head-pat), `eye_lower_L`, `eye_lower_R` (lower eyelashes), `eye_star_fx_L`, `eye_star_fx_R` (starry eye glints).
- **5-Part Continuous Mouth**: `mouth_inner`, `mouth_teeth`, `mouth_tongue`, `mouth_cat_line` (replaces discrete base mouth layers with smooth jaw-open animation + interior clipping).
- **Expression FX**: `face_blush` (head-pat / shy cheek blush), `face_sweat` (surprised sweat drop).
- **3-Lock Independent Bangs + Ahoge**: `<proPrefix>_bang_L`, `<proPrefix>_bang_C`, `<proPrefix>_bang_R`, `<proPrefix>_ahoge` (or `bang_L/C/R`, `ahoge` when `proPrefix` is empty).
- **Optional 3D Anatomy**: `neck_cylinder`, `head_base_clean`, `nose`, `cranium_back`, `ear_inner_L/R`, `ear_outer_L/R`.

Optional per-layer 3D overrides: `"zOffset"` (additive depth in head-radius units, `+` toward camera) and `"meshDiv"` (explicit mesh subdivision count, `0` = auto).
