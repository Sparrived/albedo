---
name: l2d-display-guide
description: >-
  Deploy, display, tune, and debug Live2D Character Packs in the native Rust GPU desktop
  pet (`clients/albedo-pet`), configure OBS Studio transparent Window Capture (WGC),
  connect to Albedo `pet-mcp` for AI chat/emote/outfit control, or hand off PSDs to
  Live2D Cubism Editor. Use when the user asks how to render, preview, live-stream,
  fix visual artifacts in, or integrate a generated Live2D character.
---

# Live2D Display, Desktop Pet & OBS Streaming Guide

Guides end-to-end display of any Character Pack (`manifest.json` + `assets/*.png`) with
zero WebView overhead (~15–20 MB RAM, <1% CPU) using `clients/albedo-pet` (Direct2D /
Direct3D11 + DirectComposition), plus OBS transparent capture and Albedo `pet-mcp` bridging.

## Quick Display Checklist

1. **Validate the Character Pack first**:
   ```bash
   uv run .agents/skills/l2d-manifest-builder/scripts/manifest_tool.py validate \
     --manifest <character_dir>/manifest.json
   ```
2. **Build `albedo-pet.exe` (Windows / WSL2)**:
   - On Windows (PowerShell / cmd): run `clients/albedo-pet/build_windows.bat` or `cargo build --release` inside `clients/albedo-pet/`.
   - From WSL2 calling Windows toolchain:
     ```bash
     cd clients/albedo-pet && cargo.exe build --release --color=never < /dev/null
     ```
     *(Always redirect `< /dev/null` when invoking `.exe` from WSL2 to avoid PTY stdin hangs. Prefer default `crates.io` over third-party mirrors if large `windows`/`windows-sys` crates stall, and if `albedo-pet.exe` is currently running on Windows, close it before overwriting or copy to a new filename first.)*
3. **Deploy Character Pack + Generate `config.toml`** via [deploy_pet.py](./scripts/deploy_pet.py):
   ```bash
   uv run .agents/skills/l2d-display-guide/scripts/deploy_pet.py \
     --char-dir work/character \
     --dest /path/to/MyPet \
     --exe clients/albedo-pet/target/release/albedo-pet.exe \
     --obs-mode \
     --ws-url "wss://your-albedo-host/ws/pet"
   ```
   *(Pass `--ws-token` via env var `ALBEDO_PET_TOKEN` instead of shell history when possible.)*
4. **Launch `albedo-pet.exe`**:
   - Automatically discovers `character/manifest.json`, `characters/*/manifest.json`, or `web/manifest.json`
     (overridable via `character_dir` in `config.toml` or `ALBEDO_PET_CHARACTER_DIR`).
   - Right-click the character to access presets, moods, **`九轴 3D 透视 (V)`** (live 2D↔3D A/B toggle,
     hotkey **`V`**), **`音乐律动 (M)`** (native WASAPI loopback groove to system audio, hotkey **`M`**),
     OBS visibility toggle, and Broadcast Clean Mode (hide chat bubbles).

## OBS Studio Transparent Window Capture (Zero Green-Screen / Zero Web)

`albedo-pet` renders directly onto a premultiplied-alpha DirectComposition surface — OBS
captures transparency natively without a browser source or chroma key:

1. Ensure `obs_window_mode = true` in `config.toml` (or check **OBS 窗口采集可见** in the right-click menu).
2. In OBS Studio, add **Source -> Window Capture (窗口采集)**:
   - **Window**: `Albedo Pet - <Character Name>`
   - **Capture Method**: **Windows 10 (1903 and up)** (WGC preserves native transparent Alpha)
   - Uncheck **Capture Cursor**.
3. For clean streaming without desktop speech bubbles, check **直播纯净模式（隐藏气泡）**
   in the right-click menu (or set `hide_bubble = true` in `config.toml`).

## Connecting to Albedo `pet-mcp` (Remote AI Chat, Emotes & Outfits)

Configure top-level settings in `config.toml` (matching `clients/albedo-pet/src/config.rs`):
- `server_ws_url`: WebSocket endpoint of `mcp/pet/server.py` (e.g., `wss://<server>/ws/pet` or `ws://127.0.0.1:8939/ws/pet`; env override: `ALBEDO_PET_WS_URL`)
- `token`: Matches `ALBEDO_PET_CLIENT_TOKEN` / `ALBEDO_PET_MCP_TOKEN` on the server (env override: `ALBEDO_PET_TOKEN`)
- `perspective_9axis` / `perspective_strength`: Enable D3D11 v3 9-axis perspective mesh engine (default `true` / `1.0`, toggle live via **`V`**)
- On connect, `albedo-pet` sends `hello` with `character: { id, name, presets, moods, features }`
  so `pet-mcp` dynamically validates outfit/mood commands for **any** character with zero server-side hardcoding.

## Visual & Rigging Troubleshooting

If the user reports visual issues while viewing the character, consult
[display_and_obs.md](./references/display_and_obs.md) for root causes and exact fixes:
- Long hair flies upward/outward on head pitch (nodding) -> ensure hair uses `back_hair_C/L/R` or `side_hair_L/R` roles (mapped to `RigSurface::Hair` gravity-hang projection in `rig_3d.rs`, where only the scalp root follows 3D head pitch while hair below the eye-line hangs vertically under gravity).
- Vertical hairline seams across face/body -> never strip-slice `head_base`/`torso_front`; ensure `draw_warped` strip overlap >= `4.5px`.
- Double-image ghosting at large head angles -> disable/remove 45° alternate sprite alpha cross-fading; use `rig3d` mesh perspective instead.
- Head detaching from neck on yaw/pitch -> verify `neckPivot` sits at chin/neck junction (`head_base.y + head_base.h * 0.92`) and keep `head` pivot locked to torso/neck.
- Mouse tracking / ear physics too twitchy -> tune `rig3d` angle caps (`yawDeg`, `pitchDownDeg`, `rollDeg`) in `manifest.json`.
- Native desktop pet is the primary OBS streaming source (no need to maintain a parallel WebOBS/browser-source engine).
- Need `.moc3` / VTube Studio instead of `albedo-pet`? Export the Cubism-ready PSD via
  `l2d-layer-processor/scripts/export_psd.py --verify` and import directly into Live2D Cubism Editor.
