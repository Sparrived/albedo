# Display, Rendering Tuning, OBS & Ecosystem Reference

## 1. `albedo-pet` Runtime Architecture

Located in `clients/albedo-pet/`:
- **Rendering**: Pure Windows GPU pipeline (`Direct3D11` v3 9-point perspective subdivided mesh + per-vertex dynamic anime cel-shading + `RigSurface::Hair` gravity-hang hair projection + 3-stage cascaded silk hair physics with vertical buoyancy & arc-conserving `WaveCurve` + articulated elbow waving & independent cloth/jewelry springs + `FaceMask`/`MouthMask` offscreen alpha clipping + `Direct2D` particle overlay + `DirectComposition` premultiplied alpha swapchain + `DirectWrite` speech bubbles). Zero WebView, zero OpenGL, zero local HTTP port (replaces legacy WebOBS browser sources).
- **Footprint**: ~1.05 MB native binary, ~20–25 MB RAM, <1% CPU at 60 FPS (loads only active-skin sprites into GPU VRAM).
- **Character Auto-Discovery Order**:
  1. `ALBEDO_PET_CHARACTER_DIR` environment variable
  2. `character_dir` in `config.toml`
  3. `./character`, `./characters/<first>`, `./web`, `../character`, `../web` next to `albedo-pet.exe`

## 2. Tuning 9-Axis Perspective (`rig3d` in `manifest.json`)

`albedo-pet` drives smooth 9-axis head & body motion from front-facing layers via `rig3d`:

| Field | Default | Tuning Guidance |
| :--- | :---: | :--- |
| `enabled` | `true` | Enables 3D mesh perspective + bas-relief shading; set `false` for pure 2D affine mode. |
| `yawDeg` | `17.5` | Max left/right head turn angle. Reduce to `12–14` for wide ornaments/horns that clip easily. |
| `pitchDownDeg` / `pitchUpDeg` | `15.5` / `13.0` | Head nod range. Keep `pitchUpDeg` slightly smaller to avoid exposing underside of chin. |
| `rollDeg` | `9.5` | Cute head tilt angle. |
| `bodyYawDeg` / `bodyPitchDeg` / `bodyRollDeg` | `7.5` / `5.5` / `3.8` | Secondary upper-body rotation around `waistPivot`. |
| `perspectiveFov` | `1.0` | Perspective intensity (`0.7` = flatter traditional 2D, `1.0` = Live2D ~38° frustum). |
| `headDepthRatio` | `0.42` | Ellipsoid Z depth ratio; lower to `0.30–0.35` for flatter chibi faces. |
| `cheekSculpt` | `0.92` | 3/4 cheek/chin contour sculpting (`0.0` disables contour sculpting). |

## 3. Hard-Won Visual Pitfalls & Fixes

| Symptom | Root Cause | Solution |
| :--- | :--- | :--- |
| **Vertical hairline stripes across face** | Slicing `head_base` or `torso_front` into thin vertical strips under Direct2D per-primitive AA at low zoom | Render `head_base` and `torso_front` as cohesive meshes/single bitmaps; keep any strip-mesh overlap >= `4.5px`. |
| **Double-chin / double-ear ghosting at side angles** | Alpha cross-fading front layers with 45° alternate PNGs | Never alpha-blend 45° sprites over front layers; drive turns with `rig3d` mesh deformation + parallax. |
| **Head shifts off the neck when turning** | `neckPivot` misplaced or `head` horizontal shift much larger than `torso`/`neck_acc` | Place `neckPivot` at `(head_base.x + w/2, head_base.y + h * 0.92)` and lock head translation to neck anchor. |
| **Dark or milky outline around hair on dark wallpaper** | Incomplete white un-premultiplication or green-screen spill | Re-key from `#FFFFFF` source with `key_and_slice.py key --mode barrier --defringe 1`. |
| **Far eye clipped off cheek ("cyclops") at extreme yaw** | `headDepthRatio` too deep (`> 0.6`, basketball sphere) or `yawDeg` too large (`> 22°`) / double-stacking body+head yaw | Keep bas-relief `headDepthRatio` around `0.38–0.45` and `yawDeg` around `16°–19°`; rely on v3 9-point nonlinear keystone (`cheekSculpt`) for dramatic perspective without pushing eyes past `FaceMask`. |
| **Long back/side hair flies upward or swings like a rigid board when nodding (pitch)** | Hair layer projected on rigid `RigSurface::Head` (or uses unknown bare `back_hair` role) instead of gravity-hang `RigSurface::Hair` | Use standard roles `back_hair_C`, `back_hair_L`, `back_hair_R`, `side_hair_L`, `side_hair_R` (and multi-strand silk hair keys): `albedo-pet` maps them to `RigSurface::Hair` so only the scalp root rides 3D head pitch while hair below `head_cy - head_ry * 0.10` transitions smoothly to vertical gravity hang (preserving yaw Z-parallax + 3-stage silk wind sway). Keep face-hugging `front_bangs`/`ahoge`/`wisp_L/R` on `RigSurface::Head`. |
| **Static charm/bow visible underneath swinging dynamic charm** | Base outfit sprite (`shorts`, `choker`, `bodice`) still has the original static charm painted on it | Generate/inpaint a clean base sprite (`c_shorts_clean`, `g_bodice_core`, trimmed `c_choker_band`) with the static charm removed and register it in `proSprites`. |
| **Double ear fur ghosting during 3D ear parallax** | Original white inner fur left painted inside `ear_outer_L/R` behind `ear_inner_L/R` | Run `key_and_slice.py extract-anatomy` so `ear_outer_L/R` fills its hollow interior with a clean shaded pastel backing. |
| **Menu/UI crash on right-click in custom Win32 forks** | Holding a Rust `RefCell` borrow across modal `TrackPopupMenu` while 60 FPS `WM_TICK` runs | Always snapshot UI state and drop borrows before `TrackPopupMenu`; use `try_borrow`/`try_borrow_mut`. |
| **Cannot overwrite `albedo-pet.exe` from WSL2 (`Input/output error`)** | Running Windows process locks the `.exe` binary on NTFS | Close the running pet before copying, or copy to a temporary filename (`albedo-pet-new.exe`) and rename after closing. |

## 4. Controls & Interactive Shortcuts (`albedo-pet`)

- **Left-drag**: Move character window (pixel-accurate alpha click-through outside silhouette)
- **Mouse wheel**: Zoom in / out
- **Double-click or rub head hitbox**: Head-pat animation (crescent smile eyes, cheek blush, bouncing ahoge, heart particles)
- **Hover or click ear hitboxes**: Bouncy ear flick
- **Right-click**: Dynamic menu generated from `manifest.json` (`presets`, `moods`, feature toggles, OBS visibility, Broadcast Clean Mode)
- **Keyboard**:
  - `Enter` / `T`: Open native Chinese-IME desktop chat popup (forwards to Albedo `pet-mcp`)
  - `1`–`9`: Switch moods defined in `manifest.meta.moods`
  - `S`: Cycle presets defined in `manifest.meta.presets`
  - `P` / `E` / `B`: Trigger head-pat / ear-flick / jelly-blink manually
  - `V`: Toggle **九轴 3D 透视** (D3D11 v3 9-axis perspective mesh vs classic 2D mode, saved to `config.toml`)
  - `M`: Toggle **音乐律动** (native Windows WASAPI loopback 3-band beat/BPM groove synced to system playback audio, configurable via `music_rhythm` / `music_sensitivity` in `config.toml`)

## 5. OBS Studio Streaming Recipe

1. Keep `obs_window_mode = true` (prevents `WS_EX_TOOLWINDOW` from hiding the window from WGC).
2. OBS Source: **Window Capture -> Capture Method: Windows 10 (1903+)** -> select `Albedo Pet - <Name>`.
3. Turn off **Capture Cursor**.
4. Right-click pet -> enable **直播纯净模式（隐藏气泡）** if you want pure avatar overlay without text bubbles.
5. Position and resize freely in OBS scene — alpha transparency composites cleanly over games, slides, or chat overlays.

## 6. Albedo `pet-mcp` Integration

Server side (`mcp/pet/server.py` + `Dockerfile.pet`):
- Environment variables: `PET_NAME`, `PET_OWNER_NAME`, `PET_WS_TOKEN`, `PET_MCP_TOKEN`, `ALBEDO_WEBHOOK_URL`.
- Outbound client (`albedo-pet`) initiates WebSocket connection to server — works seamlessly behind home NAT with no port forwarding.
- Supported remote actions: `pet_say` (speech bubble + continuous lip-sync), `pet_emote` (mood + pulse triggers), `pet_dress` (switch preset/hair/outfit/accessories), `pet_status` (online check, active character metadata, DND status).

## 7. Optional Handoff to Live2D Cubism Editor / VTube Studio

If the user also needs an industry-standard `.moc3` model for VTube Studio or PrprLive:
1. Run `uv run .agents/skills/l2d-layer-processor/scripts/export_psd.py --manifest <char_dir>/manifest.json --out character.psd --verify`.
2. Drag `character.psd` directly into **Live2D Cubism Editor** — all groups (`shared`, `*_hair`, `*_outfit`, `pro_sprites`) and Unicode layer names import with intact canvas coordinates and RLE alpha.
3. Generate ArtMeshes, bind standard parameters (`ParamAngleX/Y/Z`, `ParamEyeLOpen/ROpen`, `ParamMouthOpenY/Form`, `ParamHairFront/Side/Back`), and export `.moc3` + `model3.json`.
