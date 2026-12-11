# `nano-banana-3` Live2D Prompt Engineering Playbook

Proven rules distilled from real production runs. Follow these strictly to avoid dirty edges,
proportion drift, facial distortion, and wasted retries.

## 1. The Five Iron Rules

1. **Always demand a PURE SOLID `#FFFFFF` WHITE background — NEVER chroma green/magenta.**
   - Green screens bleed green spill onto fine translucent hair strands, lace, and skin rims.
   - Pure `#FFFFFF` combined with closed-barrier exterior flood-fill + linear white
     un-premultiplication yields silky anti-aliased alpha on **both** light and dark themes.
2. **Always attach the exact crop of the master reference on `#FFFFFF`.**
   - When generating facial parts (`eye_*`, `mouth_*`, `face_blush`), pass a close-up face crop
     of the master character so line thickness, skin hue, eyelash color, and eye spacing stay locked.
   - When generating outfits or hair variants, pass the full-body master + close-up style reference.
3. **Forbid borders, labels, gridlines, drop shadows, and ambient halos.**
   - Always include: `Pure flat solid #FFFFFF white background, ZERO text, ZERO labels, ZERO boxes, ZERO grid lines, ZERO drop shadows.`
4. **Separate multi-part sheets with wide pure-white margins.**
   - Group related tiny parts into 2x2 or 1x3/1x4 sheets to save API calls and keep stroke weights
     matching across L/R pairs, while leaving generous blank white space so connected-component
     or quadrant slicing never bleeds between parts.
5. **Keep art-style adjectives concrete and consistent across every call.**
   - Extract 3–5 concrete style anchors from the master character (e.g., `"thin delicate lineart, airy matte pastel cel-shading, soft slate-brown eyelashes, warm porcelain skin"`) and repeat them verbatim in every prompt.

## 2. Standard Prompt Templates

Replace bracketed placeholders `[STYLE_ANCHOR]`, `[CHAR_DESC]`, `[HAIR_DESC]`, `[OUTFIT_DESC]`.

### Template A — Clean Base Head & Facial-Free Scalp (`head_base`)
```text
Live2D model isolated head base layer on a PURE SOLID #FFFFFF WHITE background.
Reference shows [CHAR_DESC] in [STYLE_ANCHOR].

TASK: Draw ONLY the character's clean front-facing face and head skin silhouette with neck stub,
matching the EXACT head shape, jawline, cheek blush, skin tone, and canvas alignment of the Reference:
- REMOVE ALL eyes, eyelashes, eyebrows, mouth, front bangs, side hair, back hair, ears, and headwear!
- Fill the removed eye/brow/mouth areas smoothly with natural skin tone and subtle anime nose dot/shadow only.
- Keep the exact head scale, chin position, and clean thin skin contour lineart.
- CRITICAL: Pure flat #FFFFFF white background, zero hair, zero facial features, zero shadow, zero text.
```

### Template B — Pro Eye Parts Sheet (2x2: Smiling Crescent Eyes + Lower Lashes)
```text
Live2D Pro-Model eye parts sheet on a PURE SOLID #FFFFFF WHITE background.
Reference shows the character's exact [STYLE_ANCHOR], eyelash color, and eye proportions.

TASK: Draw a clean 2-row isolated Live2D eye parts sheet on PURE #FFFFFF WHITE with wide empty white margins between all 4 items:
- TOP ROW: Matching pair of happy curved CRESCENT SMILING CLOSED EYES (viewer's left eye on left, right eye on right — graceful thick-to-thin upward arc eyelashes ^_^ matching the reference eyelash color, NO eyeballs, NO skin, NO eyebrows).
- BOTTOM ROW: Matching pair of delicate LOWER EYELASHES + subtle under-eye line arcs (left on left, right on right — dainty thin lower lashes matching reference eye width, NO eyeballs, NO skin, NO upper lashes).
- CRITICAL: Pure flat #FFFFFF white background, zero labels, zero grid lines, zero skin fill, zero drop shadows.
```

### Template C — 5-Part Continuous Mouth Anatomy Sheet (2x2)
```text
Live2D Pro-Model continuous mouth anatomy sheet on a PURE SOLID #FFFFFF WHITE background.
Reference shows the character's exact mouth style and [STYLE_ANCHOR].

TASK: Draw ONLY 4 cleanly separated, widely spaced isolated mouth anatomy parts arranged in a neat 2x2 grid on PURE #FFFFFF WHITE (wide pure-white margins, ZERO boxes/borders/labels/text):
- TOP-LEFT: Open mouth interior shape (soft warm coral-pink/rose inner mouth cavity with subtle darker upper-mouth shadow gradient and thin mouth outline, NO teeth, NO tongue, NO skin).
- TOP-RIGHT: Delicate white upper teeth bar (clean soft thin lineart, pure white tooth fill; optional tiny anime fang if matching character design, isolated on white).
- BOTTOM-LEFT: Cute soft pastel pink tongue mound shape with subtle lighter highlight, isolated on white.
- BOTTOM-RIGHT: Delicate closed smiling/cat lip lineart (ultra-thin soft lineart matching reference mouth width, isolated on white).
- CRITICAL: Pure flat #FFFFFF white background, NO face, NO skin, NO boxes, NO text.
```

### Template D — Facial Expression FX Sheet (1x3 Horizontal Row)
```text
Live2D Pro-Model facial expression FX parts sheet on a PURE SOLID #FFFFFF WHITE background.
Reference shows the character's [STYLE_ANCHOR].

TASK: Draw 3 cleanly separated, widely spaced cute anime expression FX pieces arranged in one horizontal row on PURE #FFFFFF WHITE (wide empty white gaps, NO boxes/text/faces):
1. Left: Soft rosy-pink cheek BLUSH STICKER pair (airbrushed oval cheek blushes with tiny delicate diagonal blush hash marks on each side).
2. Center: Pair of sparkling 4-point STARLIGHT EYE GLINT clusters for excited starry eyes.
3. Right: Glossy translucent anime SWEAT DROP mark with crisp white highlight.
- CRITICAL: Pure flat #FFFFFF white background, NO face, NO skin, NO eyes, NO text, NO borders.
```

### Template E — Isolated Hair / Outfit / Accessory Part
```text
Live2D model isolated [PART_NAME] layer on a PURE SOLID #FFFFFF WHITE background.
Reference 1 shows the full character in [STYLE_ANCHOR].
Reference 2 (if provided) shows the body/head silhouette for exact scale and alignment.

TASK: Draw ONLY [PART_DESC] completely isolated on PURE #FFFFFF WHITE:
- Match the EXACT silhouette, palette, shading, and line weight of Reference 1.
- Complete any occluded edges cleanly (e.g., upper hair root behind headwear, collar behind hair, sleeve cuff behind hand) so the layer can move freely during animation without exposing gaps.
- CRITICAL: ISOLATED [PART_NAME] ONLY — NO face, NO skin, NO other body parts, NO text, NO drop shadows.
```

## 3. Concurrency & Reliability Tips

- **Safe concurrency**: 2–4 concurrent requests via `nb3_client.py batch --workers 3 --delay 1.0`. Higher concurrency can trigger upstream rate-limits or intermittent 502/524 responses.
- **Avoid regenerating cohesive bangs into 3 locks via AI**: AI-generated 3-lock bang sheets frequently shift hair color or crown alignment slightly compared to the master `front_bangs`. Instead, generate ONE pristine `front_bangs` (plus optionally a standalone `ahoge`), then deterministically slice it into `bang_L`, `bang_C`, `bang_R` + `bang_shadow` using `l2d-layer-processor/scripts/key_and_slice.py slice-bangs`.
- **Keep base sclera/iris/lash aligned**: For symmetric characters, generate the left/right eye pair together on one face crop, or key one pristine eye and mirror around canvas center X if exact symmetry is desired.
