#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["pillow>=10.0"]
# ///
"""
Generic Character Pack manifest.json builder, Pro-sprite registrar, and validator.

Subcommands:
  init          Generate manifest.json from a character folder + optional layer spec JSON.
  register-pro  Merge Pro Pack sprites into manifest.json["proSprites"] with actual PNG sizes.
  validate      Strictly validate a Character Pack (schema, files, dimensions, alpha, roles, pivots).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from PIL import Image

CORE_REQUIRED_ROLES = {
    "head_base",
    "eye_sclera_L",
    "eye_sclera_R",
    "eye_iris_L",
    "eye_iris_R",
    "eye_lash_L",
    "eye_lash_R",
}

DEFAULT_MOODS = [
    {"id": "happy", "label": "开心"},
    {"id": "cat", "label": "猫猫嘴"},
    {"id": "surprised", "label": "惊讶"},
    {"id": "neutral", "label": "平静"},
]

DEFAULT_RIG3D = {
    "enabled": True,
    "yawDeg": 17.5,
    "pitchDownDeg": 15.5,
    "pitchUpDeg": 13.0,
    "rollDeg": 9.5,
    "bodyYawDeg": 7.5,
    "bodyPitchDeg": 5.5,
    "bodyRollDeg": 3.8,
    "perspectiveFov": 1.0,
    "headDepthRatio": 0.42,
    "cheekSculpt": 0.92,
}

# Standard back-to-front draw priority matching clients/albedo-pet/src/engine/{d2d_render,mesh_render,rig_3d}.rs
ROLE_Z_ORDER = [
    "tail",
    "back_hair_R",
    "back_hair_L",
    "back_hair_C",
    "skirt_back",
    "torso_back",
    "cranium_back",
    "leg_L",
    "leg_R",
    "torso_base",
    "arm_L",
    "arm_R",
    "torso_front",
    "waist_bow",
    "neck",
    "neck_acc",
    "head_base",
    "bang_shadow",
    "nose",
    "mouth_happy",
    "mouth_cat",
    "mouth_o",
    "mouth_neutral",
    "eye_sclera_R",
    "eye_iris_R",
    "eye_lash_R",
    "eye_sclera_L",
    "eye_iris_L",
    "eye_lash_L",
    "ear_R",
    "ear_inner_R",
    "ear_L",
    "ear_inner_L",
    "side_hair_R",
    "side_hair_L",
    "front_bangs",
    "eyebrow_R",
    "eyebrow_L",
    "hair_acc_R",
    "hair_acc_L",
    "hair_orn_R",
    "hair_orn_L",
    "head_crown",
    "head_front_acc",
]


def infer_role_and_group(stem: str) -> tuple[str, str]:
    """Infer generic (role, group) from a PNG filename stem."""
    # Accept legacy bare `back_hair` filenames by normalizing to `back_hair_C`
    if stem == "back_hair":
        return "back_hair_C", "shared"
    if stem.endswith("_back_hair"):
        return "back_hair_C", f"{stem[:-len('_back_hair')]}_hair"
    for known in ROLE_Z_ORDER:
        if stem == known:
            return known, "shared"
        if stem.endswith("_" + known):
            prefix = stem[: -(len(known) + 1)]
            if "hair" in known or "bang" in known or known == "cranium_back":
                return known, f"{prefix}_hair"
            if known.startswith("ear_"):
                return known, f"{prefix}_ear"
            if known == "tail":
                return known, f"{prefix}_tail"
            if "acc" in known or "orn" in known or "crown" in known:
                return known, f"{prefix}_acc"
            return known, f"{prefix}_outfit"
    return stem, "shared"


def infer_default_pivot(role: str, x: float, y: float, w: float, h: float) -> tuple[float, float]:
    """Compute sensible anchor pivot (px, py) by anatomical role."""
    if role in (
        "front_bangs",
        "side_hair_L",
        "side_hair_R",
        "back_hair_C",
        "back_hair_L",
        "back_hair_R",
        "bang_shadow",
    ):
        return round(x + w * 0.5, 1), round(y + h * 0.14, 1)
    if role in ("ear_L", "ear_inner_L"):
        return round(x + w * 0.72, 1), round(y + h * 0.85, 1)
    if role in ("ear_R", "ear_inner_R"):
        return round(x + w * 0.28, 1), round(y + h * 0.85, 1)
    if role == "tail":
        return round(x + w * 0.25, 1), round(y + h * 0.20, 1)
    if role == "head_base":
        return round(x + w * 0.5, 1), round(y + h * 0.92, 1)
    if role == "neck":
        return round(x + w * 0.5, 1), round(y + h * 0.62, 1)
    return round(x + w * 0.5, 1), round(y + h * 0.5, 1)


def auto_geometry(layers: list[dict], cw: float, ch: float) -> tuple[dict, dict, dict, dict]:
    """Derive neckPivot, waistPivot, eyeAnchor, and hitboxes from layer geometry."""
    by_role = {l["role"]: l for l in layers}

    hb = by_role.get("head_base")
    if hb:
        neck = {"x": round(hb["x"] + hb["w"] * 0.5, 1), "y": round(hb["y"] + hb["h"] * 0.92, 1)}
        head_box = {
            "x0": round(hb["x"] - 36.0, 1),
            "y0": round(max(0.0, hb["y"] - 80.0), 1),
            "x1": round(hb["x"] + hb["w"] + 36.0, 1),
            "y1": round(hb["y"] + hb["h"] * 0.80, 1),
            "particleX": round(hb["x"] + hb["w"] * 0.5, 1),
            "particleY": round(hb["y"] + 20.0, 1),
        }
    else:
        neck = {"x": round(cw * 0.5, 1), "y": round(ch * 0.23, 1)}
        head_box = None

    torso = by_role.get("torso_front")
    if torso:
        waist = {"x": round(torso["x"] + torso["w"] * 0.5, 1), "y": round(torso["y"] + torso["h"] * 0.55, 1)}
    else:
        waist = {"x": round(cw * 0.5, 1), "y": round(ch * 0.42, 1)}

    el, er = by_role.get("eye_sclera_L"), by_role.get("eye_sclera_R")
    if el and er:
        eye_anchor = {"x": round((el["px"] + er["px"]) * 0.5, 1), "y": round((el["py"] + er["py"]) * 0.5, 1)}
    elif el:
        eye_anchor = {"x": el["px"], "y": el["py"]}
    else:
        eye_anchor = {"x": round(cw * 0.5, 1), "y": round(ch * 0.18, 1)}

    hitboxes: dict = {}
    if head_box:
        hitboxes["head"] = head_box
    for role, key in [("ear_L", "earL"), ("ear_R", "earR")]:
        ea = by_role.get(role)
        if ea:
            hitboxes[key] = {
                "x0": round(ea["x"] - 15.0, 1),
                "y0": round(ea["y"], 1),
                "x1": round(ea["x"] + ea["w"] + 15.0, 1),
                "y1": round(ea["y"] + ea["h"], 1),
                "particleX": round(ea["x"] + ea["w"] * 0.5, 1),
                "particleY": round(ea["y"] + ea["h"] * 0.45, 1),
            }

    return neck, waist, eye_anchor, hitboxes


def cmd_init(args: argparse.Namespace) -> int:
    char_dir = Path(args.char_dir)
    assets_dir = char_dir / "assets"
    if not assets_dir.is_dir():
        raise SystemExit(f"Assets directory not found: {assets_dir}")

    layers: list[dict] = []
    if args.spec:
        spec_items = json.loads(Path(args.spec).read_text(encoding="utf-8"))
        for item in spec_items:
            lid = item["id"]
            rel_file = item.get("file") or f"assets/{lid}.png"
            fpath = char_dir / rel_file.split("?")[0]
            if not fpath.is_file():
                raise SystemExit(f"Asset referenced in spec not found: {fpath}")
            with Image.open(fpath) as im:
                w, h = im.size
            role = item.get("role") or lid
            group = item.get("group") or "shared"
            x = float(item.get("x", 0))
            y = float(item.get("y", 0))
            dpx, dpy = infer_default_pivot(role, x, y, w, h)
            entry = {
                "id": lid,
                "file": rel_file,
                "group": group,
                "role": role,
                "x": x,
                "y": y,
                "w": w,
                "h": h,
                "px": float(item.get("px", dpx)),
                "py": float(item.get("py", dpy)),
                "opacity": float(item.get("opacity", 1.0)),
            }
            if "zOffset" in item:
                entry["zOffset"] = float(item["zOffset"])
            if "meshDiv" in item:
                entry["meshDiv"] = int(item["meshDiv"])
            layers.append(entry)
    else:
        files = sorted(assets_dir.glob("*.png"))
        if not files:
            raise SystemExit(f"No PNG assets found in {assets_dir}")
        scanned = []
        for fp in files:
            with Image.open(fp) as im:
                w, h = im.size
            role, group = infer_role_and_group(fp.stem)
            z_rank = ROLE_Z_ORDER.index(role) if role in ROLE_Z_ORDER else len(ROLE_Z_ORDER)
            x = round((args.canvas_w - w) * 0.5)
            y = round((args.canvas_h - h) * 0.5)
            px, py = infer_default_pivot(role, x, y, w, h)
            scanned.append((z_rank, fp.stem, {
                "id": fp.stem,
                "file": f"assets/{fp.name}",
                "group": group,
                "role": role,
                "x": x,
                "y": y,
                "w": w,
                "h": h,
                "px": px,
                "py": py,
                "opacity": 1.0,
            }))
        scanned.sort(key=lambda t: (t[0], t[1]))
        layers = [t[2] for t in scanned]

    neck, waist, eye_anchor, hitboxes = auto_geometry(layers, args.canvas_w, args.canvas_h)

    # Detect non-shared preset prefixes from layer groups
    preset_ids: list[str] = []
    for l in layers:
        g = l["group"]
        if g in ("shared", "common"):
            continue
        prefix = g.rsplit("_", 1)[0]
        if prefix and prefix not in preset_ids:
            preset_ids.append(prefix)

    presets = [
        {"id": pid, "label": pid, "hair": pid, "outfit": pid, "proPrefix": ""}
        for pid in (preset_ids or ["default"])
    ]

    has_ears = any(l["role"] in ("ear_L", "ear_R") or l["group"].endswith("_ear") for l in layers)
    has_tail = any(l["role"] == "tail" or l["group"].endswith("_tail") for l in layers)
    has_acc = any(l["group"].endswith("_acc") or l["role"] in ("head_crown", "head_front_acc", "neck_acc") for l in layers)

    manifest = {
        "meta": {
            "id": args.id,
            "name": args.name,
            "eyeAnchor": eye_anchor,
            "hitboxes": hitboxes,
            "presets": presets,
            "moods": DEFAULT_MOODS,
            "features": {"ears": has_ears, "tail": has_tail, "acc": has_acc},
        },
        "canvas": {"width": args.canvas_w, "height": args.canvas_h},
        "neckPivot": neck,
        "waistPivot": waist,
        "rig3d": DEFAULT_RIG3D,
        "layers": layers,
        "proSprites": {},
    }

    out_path = char_dir / "manifest.json"
    out_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"[SAVED] {out_path} ({len(layers)} layers, {len(presets)} preset(s))")
    return 0


def cmd_register_pro(args: argparse.Namespace) -> int:
    mpath = Path(args.manifest)
    char_dir = mpath.parent
    m = json.loads(mpath.read_text(encoding="utf-8"))
    pro = m.setdefault("proSprites", {})

    items = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    if isinstance(items, dict):
        items = [{"id": k, **v} for k, v in items.items()]

    added = 0
    for item in items:
        key = item["id"]
        rel_file = item.get("file") or f"assets/{key}.png"
        fpath = char_dir / rel_file.split("?")[0]
        if not fpath.is_file():
            raise SystemExit(f"Pro sprite asset not found: {fpath}")
        with Image.open(fpath) as im:
            w, h = im.size
        x = float(item["x"])
        y = float(item["y"])
        role = item.get("role") or key
        dpx, dpy = infer_default_pivot(role, x, y, w, h)
        pro[key] = {
            "id": key,
            "file": rel_file,
            "group": item.get("group") or "shared",
            "role": role,
            "x": x,
            "y": y,
            "w": w,
            "h": h,
            "px": float(item.get("px", dpx)),
            "py": float(item.get("py", dpy)),
            "opacity": float(item.get("opacity", 1.0)),
        }
        if "zOffset" in item:
            pro[key]["zOffset"] = float(item["zOffset"])
        if "meshDiv" in item:
            pro[key]["meshDiv"] = int(item["meshDiv"])
        added += 1

    mpath.write_text(json.dumps(m, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"[UPDATED] {mpath}: registered {added} proSprite(s) (total={len(pro)})")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    mpath = Path(args.manifest)
    if not mpath.is_file():
        print(f"[ERROR] manifest not found: {mpath}", file=sys.stderr)
        return 1

    char_dir = mpath.parent
    m = json.loads(mpath.read_text(encoding="utf-8"))
    errors: list[str] = []
    warnings: list[str] = []

    canvas = m.get("canvas") or {}
    cw = float(canvas.get("width", 0))
    ch = float(canvas.get("height", 0))
    if cw <= 0 or ch <= 0:
        errors.append(f"Invalid canvas size: {canvas}")

    for piv_key in ("neckPivot", "waistPivot"):
        piv = m.get(piv_key)
        if not isinstance(piv, dict) or "x" not in piv or "y" not in piv:
            errors.append(f"Missing required pivot: {piv_key}")
        elif not (0 <= float(piv["x"]) <= cw and 0 <= float(piv["y"]) <= ch):
            warnings.append(f"{piv_key} ({piv['x']}, {piv['y']}) is outside canvas ({cw}x{ch})")

    layers = m.get("layers")
    if not isinstance(layers, list) or not layers:
        errors.append("manifest.layers must be a non-empty list")
        layers = []

    seen_ids: set[str] = set()
    seen_roles: set[str] = set()
    groups: set[str] = set()

    def check_sprite(entry: dict, label: str) -> None:
        rel = str(entry.get("file", "")).split("?")[0]
        if not rel:
            errors.append(f"{label}: missing 'file'")
            return
        fpath = char_dir / rel
        if not fpath.is_file():
            errors.append(f"{label}: asset file missing -> {fpath}")
            return
        try:
            with Image.open(fpath) as im:
                aw, ah = im.size
                if im.mode != "RGBA":
                    warnings.append(f"{label}: image mode is {im.mode}, expected RGBA ({rel})")
                else:
                    bbox = im.getchannel("A").getbbox()
                    if bbox is None:
                        errors.append(f"{label}: alpha channel is completely transparent ({rel})")
        except Exception as e:
            errors.append(f"{label}: failed to open PNG {rel}: {e}")
            return

        mw, mh = int(round(float(entry.get("w", 0)))), int(round(float(entry.get("h", 0))))
        if mw != aw or mh != ah:
            warnings.append(f"{label}: manifest size ({mw}x{mh}) != actual PNG size ({aw}x{ah})")

        x, y = float(entry.get("x", 0)), float(entry.get("y", 0))
        if cw > 0 and ch > 0 and (x + mw < 0 or y + mh < 0 or x > cw or y > ch):
            warnings.append(f"{label}: placed completely outside canvas ({x},{y},{mw}x{mh})")

    for idx, l in enumerate(layers):
        lid = l.get("id", f"layer[{idx}]")
        if lid in seen_ids:
            errors.append(f"Duplicate layer id: {lid}")
        seen_ids.add(lid)
        seen_roles.add(l.get("role", ""))
        groups.add(l.get("group", "shared"))
        check_sprite(l, f"layers[{lid}]")

    missing_roles = sorted(CORE_REQUIRED_ROLES - seen_roles)
    if missing_roles:
        warnings.append(f"Missing recommended core roles for full jelly-eye/head rig: {', '.join(missing_roles)}")

    pro = m.get("proSprites") or {}
    if isinstance(pro, dict):
        for pk, pv in pro.items():
            check_sprite(pv, f"proSprites[{pk}]")
        # Check v3 paired anatomy consistency
        has_neck = "neck_cylinder" in pro
        has_clean = "head_base_clean" in pro
        if has_neck != has_clean:
            warnings.append(
                "proSprites should pair 'neck_cylinder' and 'head_base_clean' together "
                "(albedo-pet v3 only activates independent neck when both are present)"
            )
    if "back_hair" in seen_roles:
        warnings.append(
            "Layer uses bare role 'back_hair'; rename to 'back_hair_C' (and optional 'back_hair_L'/'back_hair_R') "
            "so albedo-pet applies head-attached reverse parallax and gravity-drape hair physics"
        )

    # Preset coverage check
    presets = (m.get("meta") or {}).get("presets") or []
    for p in presets:
        pid = p.get("id", "?")
        hair = p.get("hair") or pid
        outfit = p.get("outfit") or pid
        explicit = set(p.get("groups") or [])
        if not explicit:
            matched = any(
                g in ("shared", "common")
                or g.startswith(f"{hair}_")
                or g.startswith(f"{outfit}_")
                for g in groups
            )
            if not matched:
                warnings.append(f"Preset '{pid}' matches no layer groups (available: {sorted(groups)})")

    print(f"Validated {mpath}: layers={len(layers)}, proSprites={len(pro)}, groups={len(groups)}")
    for w in warnings:
        print(f"  [WARN] {w}")
    for e in errors:
        print(f"  [ERROR] {e}", file=sys.stderr)

    if errors:
        print(f"FAILED with {len(errors)} error(s) and {len(warnings)} warning(s).", file=sys.stderr)
        return 1
    print(f"OK ({len(warnings)} warning(s)).")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Generic Live2D Character Pack manifest.json builder & validator.")
    sub = p.add_subparsers(dest="command", required=True)

    sp_init = sub.add_parser("init", help="Create manifest.json from assets/ or a layer spec JSON")
    sp_init.add_argument("--char-dir", required=True, help="Character Pack root directory containing assets/")
    sp_init.add_argument("--id", required=True, help="Short lowercase character ID (e.g., my_char)")
    sp_init.add_argument("--name", required=True, help="Display character name")
    sp_init.add_argument("--canvas-w", type=float, default=1512.0, help="Canonical canvas width (default: 1512)")
    sp_init.add_argument("--canvas-h", type=float, default=2688.0, help="Canonical canvas height (default: 2688)")
    sp_init.add_argument("--spec", help="Optional JSON file listing ordered layers with coordinates")
    sp_init.set_defaults(func=cmd_init)

    sp_pro = sub.add_parser("register-pro", help="Register Pro Pack sprites into manifest.json['proSprites']")
    sp_pro.add_argument("--manifest", required=True, help="Path to manifest.json")
    sp_pro.add_argument("--spec", required=True, help="Path to JSON array or object mapping proSprite entries")
    sp_pro.set_defaults(func=cmd_register_pro)

    sp_val = sub.add_parser("validate", help="Strictly validate a Character Pack manifest.json")
    sp_val.add_argument("--manifest", required=True, help="Path to manifest.json")
    sp_val.set_defaults(func=cmd_validate)

    return p


def main() -> int:
    args = build_parser().parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
