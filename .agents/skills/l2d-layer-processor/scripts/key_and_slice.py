#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["pillow>=10.0", "numpy>=1.24", "scipy>=1.10"]
# ///
"""
Generic Live2D image matting, defringing, slicing, bang-splitting, mirroring, and QC toolkit.

Subcommands:
  key               Key a single pure-white-BG image to clean RGBA (barrier or soft mode).
  slice-grid        Slice an RxC sprite sheet and key each cell independently.
  slice-components  Extract top-N connected components cleanly without rectangular bleed.
  slice-bangs       Master-slice front_bangs.png into feathered bang_L/C/R + warm bang_shadow.
  mirror            Mirror an RGBA asset horizontally and compute mirrored canvas coordinates.
  qc-sheet          Render dark-navy / light / checkerboard QC contact sheet or manifest composite.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageOps
from scipy import ndimage


# ---------------------------------------------------------------------------
# Core Matting & Image Processing Primitives
# ---------------------------------------------------------------------------

def white_bg_key_barrier(
    img_rgb: Image.Image,
    *,
    tol: float = 4.2,
    edge_soft: float = 15.0,
    min_island: int = 20,
    open_holes: bool = False,
    hole_min_px: int = 12,
) -> np.ndarray:
    """
    Closed-barrier exterior flood-fill keying against pure #FFFFFF background.
    Preserves opaque pure-white interiors (sclera, teeth, white clothes, sparkles).
    Optionally opens enclosed near-white gaps surrounded by colored strokes (useful for hair/lace).
    """
    arr = np.asarray(img_rgb.convert("RGB"), dtype=np.float32)
    r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
    dist_w = np.sqrt(((255.0 - r) ** 2 + (255.0 - g) ** 2 + (255.0 - b) ** 2) / 3.0)

    not_white = dist_w > tol
    closed_barrier = ndimage.binary_closing(not_white, iterations=1)
    walkable = ~closed_barrier

    seed = np.zeros_like(walkable, dtype=bool)
    seed[0, :] = seed[-1, :] = seed[:, 0] = seed[:, -1] = True
    bg_ext = ndimage.binary_propagation(seed & walkable, mask=walkable)
    bg_ext = ndimage.binary_dilation(bg_ext, iterations=1) & (dist_w <= tol)

    bg_holes = np.zeros_like(walkable, dtype=bool)
    if open_holes:
        ultra_white = (dist_w <= tol + 2.2) & (~bg_ext)
        lbl, n = ndimage.label(ultra_white)
        if n > 0:
            # Open enclosed ultra-white islands whose surrounding ring is saturated/non-white
            chroma = np.max(arr, axis=-1) - np.min(arr, axis=-1)
            for i in range(1, n + 1):
                m = lbl == i
                if int(m.sum()) < hole_min_px:
                    continue
                ring = ndimage.binary_dilation(m, iterations=3) & (~m) & (dist_w > tol + 4.0)
                if ring.any() and float((chroma[ring] > 14.0).mean()) > 0.45:
                    bg_holes |= m

    bg_core = bg_ext | bg_holes
    aa_band = ndimage.binary_dilation(bg_core, iterations=2) & (~bg_core)
    alpha = np.ones_like(dist_w, dtype=np.float32)
    alpha[bg_core] = 0.0
    soft_a = np.clip((dist_w - tol * 0.45) / max(1.0, edge_soft), 0.0, 1.0)
    alpha = np.where(aa_band, soft_a, alpha)

    if min_island > 0:
        fg = alpha > 0.12
        lbl_f, nf = ndimage.label(fg)
        if nf > 0:
            sz = ndimage.sum(fg, lbl_f, range(1, nf + 1))
            small = np.where(sz < min_island)[0] + 1
            if len(small) > 0:
                alpha[np.isin(lbl_f, small)] = 0.0

    # Linear white un-premultiplication on anti-aliased transition rim
    out_rgb = arr.copy()
    semi = (alpha > 0.08) & (alpha < 0.99)
    if semi.any():
        a_safe = np.maximum(alpha[semi], 0.25)[:, None]
        out_rgb[semi] = np.clip((arr[semi] - (1.0 - a_safe) * 255.0) / a_safe, 0.0, 255.0)

    clean_fg = alpha >= 0.92
    if clean_fg.any():
        _, (iy, ix) = ndimage.distance_transform_edt(~clean_fg, return_indices=True)
        very_faint = (alpha > 0.0) & (alpha <= 0.18)
        out_rgb[very_faint] = arr[iy[very_faint], ix[very_faint]]

    out_rgb[alpha <= 0.004] = 0.0
    alpha[alpha <= 0.004] = 0.0
    return np.clip(np.round(np.concatenate([out_rgb, (alpha * 255.0)[..., None]], axis=-1)), 0, 255).astype(np.uint8)


def defringe_rgba(rgba: np.ndarray, erode_px: int = 1, outer_taper: float = 0.90) -> np.ndarray:
    """Pull interior foreground RGB into the outer 1-2px semi-transparent rim to eliminate white halos."""
    out = rgba.astype(np.float32).copy()
    a = out[..., 3] / 255.0
    fg = a > 0.5
    if not fg.any():
        return rgba
    core = ndimage.binary_erosion(fg, iterations=erode_px) if erode_px > 0 else fg
    if not core.any():
        core = fg
    _, (iy, ix) = ndimage.distance_transform_edt(~core, return_indices=True)
    rim = (a > 0.01) & (~core)
    out[rim, :3] = out[iy[rim], ix[rim], :3]
    if outer_taper < 1.0:
        outer_rim = (a > 0.01) & (a < 0.85)
        out[outer_rim, 3] = np.clip(out[outer_rim, 3] * outer_taper, 0.0, 255.0)
    return np.clip(np.round(out), 0, 255).astype(np.uint8)


def white_unmultiply_soft(
    img_rgb: Image.Image,
    *,
    white_thresh: float = 8.0,
    full_dist: float = 135.0,
    boost: float = 1.12,
) -> np.ndarray:
    """Linear white un-multiplication for fine strokes, lashes, closed lips, blush, and glow."""
    arr = np.asarray(img_rgb.convert("RGB"), dtype=np.float32)
    max_drop = np.max(255.0 - arr, axis=-1)
    alpha = np.clip((max_drop - white_thresh) / max(1.0, (full_dist - white_thresh)), 0.0, 1.0)
    if boost != 1.0:
        alpha = np.clip(alpha * boost, 0.0, 1.0)
    a_safe = np.maximum(alpha, 0.08)[..., None]
    fg_rgb = np.clip((arr - (1.0 - alpha[..., None]) * 255.0) / a_safe, 0.0, 255.0)
    fg_rgb[alpha <= 0.008] = 0.0
    alpha[alpha <= 0.008] = 0.0
    return np.clip(np.round(np.concatenate([fg_rgb, (alpha * 255.0)[..., None]], axis=-1)), 0, 255).astype(np.uint8)


def tight_crop_rgba(rgba: np.ndarray, pad: int = 4, alpha_thresh: int = 10) -> tuple[np.ndarray, int, int]:
    ys, xs = np.where(rgba[..., 3] > alpha_thresh)
    if len(xs) == 0:
        raise RuntimeError("Keyed image has no visible pixels above alpha threshold.")
    h, w = rgba.shape[:2]
    x0, y0 = max(0, int(xs.min()) - pad), max(0, int(ys.min()) - pad)
    x1, y1 = min(w - 1, int(xs.max()) + pad), min(h - 1, int(ys.max()) + pad)
    return rgba[y0:y1 + 1, x0:x1 + 1], x0, y0


def resize_rgba(rgba: np.ndarray, width: int | None = None, height: int | None = None) -> Image.Image:
    im = Image.fromarray(rgba, "RGBA")
    if width and height:
        return im.resize((width, height), Image.Resampling.LANCZOS)
    if width:
        nh = max(1, int(round(im.height * (width / max(1, im.width)))))
        return im.resize((width, nh), Image.Resampling.LANCZOS)
    if height:
        nw = max(1, int(round(im.width * (height / max(1, im.height)))))
        return im.resize((nw, height), Image.Resampling.LANCZOS)
    return im


def key_image(
    im: Image.Image,
    *,
    mode: str,
    tol: float,
    edge_soft: float,
    open_holes: bool,
    defringe: int,
    white_thresh: float,
    full_dist: float,
    boost: float,
) -> np.ndarray:
    if mode == "soft":
        return white_unmultiply_soft(im, white_thresh=white_thresh, full_dist=full_dist, boost=boost)
    rgba = white_bg_key_barrier(im, tol=tol, edge_soft=edge_soft, open_holes=open_holes)
    if defringe >= 0:
        rgba = defringe_rgba(rgba, erode_px=defringe)
    return rgba


# ---------------------------------------------------------------------------
# Subcommand Handlers
# ---------------------------------------------------------------------------

def cmd_key(args: argparse.Namespace) -> int:
    im = Image.open(args.input).convert("RGB")
    rgba = key_image(
        im,
        mode=args.mode,
        tol=args.tol,
        edge_soft=args.edge_soft,
        open_holes=args.open_holes,
        defringe=args.defringe,
        white_thresh=args.white_thresh,
        full_dist=args.full_dist,
        boost=args.boost,
    )
    ox, oy = 0, 0
    if args.tight_crop:
        rgba, ox, oy = tight_crop_rgba(rgba, pad=args.pad)
    out_im = resize_rgba(rgba, width=args.width, height=args.height)
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_im.save(out_path)
    print(json.dumps({
        "file": str(out_path),
        "crop_x": ox,
        "crop_y": oy,
        "w": out_im.width,
        "h": out_im.height,
        "mode": args.mode,
    }, ensure_ascii=False))
    return 0


def cmd_slice_grid(args: argparse.Namespace) -> int:
    im = Image.open(args.input).convert("RGB")
    w, h = im.size
    rows, cols = args.rows, args.cols
    total = rows * cols
    names = args.names if args.names else [f"cell_{r}_{c}" for r in range(rows) for c in range(cols)]
    if len(names) != total:
        raise SystemExit(f"Expected {total} names for {rows}x{cols} grid, got {len(names)}.")
    modes = args.modes if args.modes else [args.mode] * total
    if len(modes) == 1:
        modes = modes * total
    if len(modes) != total:
        raise SystemExit(f"Expected 1 or {total} modes, got {len(modes)}.")

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cw, ch = w / cols, h / rows
    mx = int(round(cw * args.margin_frac))
    my = int(round(ch * args.margin_frac))

    results = []
    idx = 0
    for r in range(rows):
        for c in range(cols):
            x0 = max(0, int(round(c * cw)) + mx)
            y0 = max(0, int(round(r * ch)) + my)
            x1 = min(w, int(round((c + 1) * cw)) - mx)
            y1 = min(h, int(round((r + 1) * ch)) - my)
            cell = im.crop((x0, y0, x1, y1))
            rgba = key_image(
                cell,
                mode=modes[idx],
                tol=args.tol,
                edge_soft=args.edge_soft,
                open_holes=args.open_holes,
                defringe=args.defringe,
                white_thresh=args.white_thresh,
                full_dist=args.full_dist,
                boost=args.boost,
            )
            rgba, cx, cy = tight_crop_rgba(rgba, pad=args.pad)
            out_im = Image.fromarray(rgba, "RGBA")
            dst = out_dir / f"{names[idx]}.png"
            out_im.save(dst)
            results.append({"name": names[idx], "file": str(dst), "w": out_im.width, "h": out_im.height, "mode": modes[idx]})
            idx += 1

    print(json.dumps(results, indent=2, ensure_ascii=False))
    return 0


def cmd_slice_components(args: argparse.Namespace) -> int:
    im = Image.open(args.input).convert("RGB")
    rgba = key_image(
        im,
        mode=args.mode,
        tol=args.tol,
        edge_soft=args.edge_soft,
        open_holes=args.open_holes,
        defringe=args.defringe,
        white_thresh=args.white_thresh,
        full_dist=args.full_dist,
        boost=args.boost,
    )
    mask = rgba[..., 3] > args.alpha_thresh
    lbl_mask = ndimage.binary_dilation(mask, iterations=args.dilate) if args.dilate > 0 else mask
    lbl, n = ndimage.label(lbl_mask)
    if n < args.count:
        raise SystemExit(f"Expected at least {args.count} connected components, found {n}.")

    sizes = ndimage.sum(mask, lbl, range(1, n + 1))
    top_ids = np.argsort(sizes)[::-1][:args.count] + 1
    comps = []
    for cid in top_ids:
        cmask = (lbl == cid) & mask
        cmask_aa = ndimage.binary_dilation(cmask, iterations=2) & (lbl == cid)
        ys, xs = np.where(cmask)
        y0, y1 = max(0, int(ys.min()) - args.pad), min(rgba.shape[0] - 1, int(ys.max()) + args.pad)
        x0, x1 = max(0, int(xs.min()) - args.pad), min(rgba.shape[1] - 1, int(xs.max()) + args.pad)
        sub = rgba[y0:y1 + 1, x0:x1 + 1].copy()
        sub[~cmask_aa[y0:y1 + 1, x0:x1 + 1]] = 0
        comps.append((float(xs.mean()), float(ys.mean()), x0, y0, sub))

    comps.sort(key=lambda t: t[0] if args.sort == "x" else t[1])
    names = args.names if args.names else [f"part_{i+1}" for i in range(args.count)]
    if len(names) != args.count:
        raise SystemExit(f"Expected {args.count} names, got {len(names)}.")

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for name, (_, _, x0, y0, sub) in zip(names, comps):
        out_im = Image.fromarray(sub, "RGBA")
        dst = out_dir / f"{name}.png"
        out_im.save(dst)
        results.append({"name": name, "file": str(dst), "src_x": x0, "src_y": y0, "w": out_im.width, "h": out_im.height})

    print(json.dumps(results, indent=2, ensure_ascii=False))
    return 0


def cmd_slice_bangs(args: argparse.Namespace) -> int:
    """
    Deterministically split a single cohesive RGBA front_bangs image into 3 smoothly overlapping
    locks (bang_L, bang_C, bang_R) + a warm monochrome forehead shadow (bang_shadow).
    Guarantees 100% color/style parity with zero parting seams.
    """
    im = Image.open(args.input).convert("RGBA")
    arr = np.asarray(im, dtype=np.float32)
    h, w = arr.shape[:2]
    xs = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]

    # Smooth cosine-feathered partition with generous overlap so locks never tear apart
    cut_l = args.cut_left
    cut_r = args.cut_right
    feather = args.feather

    def smooth_step(edge0: float, edge1: float, x: np.ndarray) -> np.ndarray:
        t = np.clip((x - edge0) / max(1e-5, edge1 - edge0), 0.0, 1.0)
        return t * t * (3.0 - 2.0 * t)

    w_l = 1.0 - smooth_step(cut_l - feather, cut_l + feather, xs)
    w_r = smooth_step(cut_r - feather, cut_r + feather, xs)
    # Keep center lock slightly overlapping both L and R for gap-free rotation
    w_c = np.clip(
        smooth_step(cut_l - feather * 1.15, cut_l + feather * 0.45, xs)
        * (1.0 - smooth_step(cut_r - feather * 0.45, cut_r + feather * 1.15, xs)),
        0.0,
        1.0,
    )

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    pfx = f"{args.prefix}_" if args.prefix else ""

    meta = {}
    for suffix, weight, piv_frac in [("bang_L", w_l, 0.72), ("bang_C", w_c, 0.50), ("bang_R", w_r, 0.28)]:
        part = arr.copy()
        part[..., 3] = np.clip(part[..., 3] * weight, 0.0, 255.0)
        part_u8 = np.clip(np.round(part), 0, 255).astype(np.uint8)
        cropped, cx, cy = tight_crop_rgba(part_u8, pad=2, alpha_thresh=4)
        out_im = Image.fromarray(cropped, "RGBA")
        name = f"{pfx}{suffix}"
        dst = out_dir / f"{name}.png"
        out_im.save(dst)
        abs_x = args.offset_x + cx
        abs_y = args.offset_y + cy
        meta[name] = {
            "file": dst.name,
            "x": abs_x,
            "y": abs_y,
            "w": out_im.width,
            "h": out_im.height,
            "px": round(abs_x + out_im.width * piv_frac, 1),
            "py": round(abs_y + out_im.height * 0.16, 1),
        }

    # Subtle warm monochrome forehead shadow derived directly from master bangs alpha
    sh_alpha = ndimage.gaussian_filter(arr[..., 3] / 255.0, sigma=args.shadow_blur)
    # Fade shadow out near upper crown so only lower bangs cast shadow onto forehead
    ys = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    crown_fade = smooth_step(0.18, 0.42, ys)
    sh_alpha = np.clip(sh_alpha * crown_fade * args.shadow_opacity, 0.0, 1.0)
    sh_rgb = np.array([150.0, 118.0, 138.0], dtype=np.float32)  # warm rosy-plum shadow tint
    sh = np.zeros_like(arr, dtype=np.float32)
    sh[..., :3] = sh_rgb
    sh[..., 3] = sh_alpha * 255.0
    sh_u8 = np.clip(np.round(sh), 0, 255).astype(np.uint8)
    sh_crop, sx, sy = tight_crop_rgba(sh_u8, pad=2, alpha_thresh=3)
    sh_im = Image.fromarray(sh_crop, "RGBA")
    sh_name = f"{pfx}bang_shadow"
    sh_dst = out_dir / f"{sh_name}.png"
    sh_im.save(sh_dst)
    meta[sh_name] = {
        "file": sh_dst.name,
        "x": args.offset_x + sx,
        "y": args.offset_y + sy + args.shadow_drop_y,
        "w": sh_im.width,
        "h": sh_im.height,
        "px": round(args.offset_x + w * 0.5, 1),
        "py": round(args.offset_y + h * 0.18, 1),
        "opacity": 0.42,
    }

    print(json.dumps(meta, indent=2, ensure_ascii=False))
    return 0


def cmd_mirror(args: argparse.Namespace) -> int:
    im = Image.open(args.input).convert("RGBA")
    flipped = ImageOps.mirror(im)
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    flipped.save(out)
    fx = int(round(args.canvas_w - (args.x + im.width)))
    fpx = round(args.canvas_w - args.px, 1)
    print(json.dumps({
        "file": str(out),
        "x": fx,
        "y": args.y,
        "w": flipped.width,
        "h": flipped.height,
        "px": fpx,
        "py": args.py,
    }, ensure_ascii=False))
    return 0


def make_checkerboard(w: int, h: int, cell: int = 24) -> Image.Image:
    yy, xx = np.indices((h, w))
    pat = ((xx // cell) + (yy // cell)) % 2
    rgb = np.where(pat[..., None] == 0, 215, 185).astype(np.uint8)
    a = np.full((h, w, 1), 255, dtype=np.uint8)
    return Image.fromarray(np.concatenate([rgb, a], axis=-1), "RGBA")


def cmd_qc_sheet(args: argparse.Namespace) -> int:
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if args.manifest:
        mpath = Path(args.manifest)
        char_dir = mpath.parent
        m = json.loads(mpath.read_text(encoding="utf-8"))
        cw = int(m["canvas"]["width"])
        ch = int(m["canvas"]["height"])

        # Compose active preset (or all layers) onto transparent canvas
        preset_id = args.preset
        active_groups: set[str] | None = None
        if preset_id:
            presets = m.get("meta", {}).get("presets", [])
            found = next((p for p in presets if p.get("id") == preset_id), None)
            if found:
                hair = found.get("hair") or preset_id
                outfit = found.get("outfit") or preset_id
                active_groups = {"shared", "common", f"{hair}_hair", f"{hair}_ear", f"{hair}_acc", f"{outfit}_outfit", f"{outfit}_tail", f"{outfit}_doll"}
                active_groups.update(found.get("groups", []))

        comp = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        for layer in m.get("layers", []):
            grp = layer.get("group", "shared")
            if active_groups is not None and grp not in active_groups:
                continue
            role = layer.get("role", "")
            if role.startswith("mouth_") and role != "mouth_happy":
                continue
            rel = layer["file"].split("?")[0]
            fpath = char_dir / rel
            if not fpath.is_file():
                continue
            sp = Image.open(fpath).convert("RGBA")
            op = float(layer.get("opacity", 1.0))
            if op < 0.999:
                a_ch = sp.getchannel("A").point(lambda v: int(round(v * op)))
                sp.putalpha(a_ch)
            comp.alpha_composite(sp, (int(round(layer["x"])), int(round(layer["y"]))))

        # Render 3-up panel: Dark Navy | Light Neutral | Checkerboard (plus Head Close-up if requested)
        pw = args.panel_width
        ph = int(round(pw * (ch / max(1, cw))))
        small = comp.resize((pw, ph), Image.Resampling.LANCZOS)

        panels: list[tuple[str, Image.Image]] = []
        for title, bg in [
            ("Dark Navy (#121628)", Image.new("RGBA", (pw, ph), (18, 22, 40, 255))),
            ("Light Gray (#EFEFF4)", Image.new("RGBA", (pw, ph), (239, 239, 244, 255))),
            ("Checkerboard Alpha", make_checkerboard(pw, ph, cell=16)),
        ]:
            bg.alpha_composite(small)
            panels.append((title, bg))

        if args.head_crop:
            hb = next((l for l in m.get("layers", []) if l.get("role") == "head_base"), None)
            if hb:
                cx = hb["x"] + hb["w"] * 0.5
                cy = hb["y"] + hb["h"] * 0.45
                box_r = max(hb["w"], hb["h"]) * 0.92
            else:
                cx, cy, box_r = cw * 0.5, ch * 0.18, cw * 0.25
            crop_box = (
                max(0, int(cx - box_r)),
                max(0, int(cy - box_r)),
                min(cw, int(cx + box_r)),
                min(ch, int(cy + box_r)),
            )
            head_zoom = comp.crop(crop_box).resize((pw, pw), Image.Resampling.LANCZOS)
            bg_h = Image.new("RGBA", (pw, ph), (18, 22, 40, 255))
            bg_h.alpha_composite(head_zoom, (0, max(0, (ph - pw) // 2)))
            panels.append(("Head Close-Up (Dark)", bg_h))

        gap = 12
        sheet = Image.new("RGBA", (len(panels) * pw + (len(panels) + 1) * gap, ph + 2 * gap), (10, 12, 20, 255))
        draw = ImageDraw.Draw(sheet)
        for i, (title, p_im) in enumerate(panels):
            px = gap + i * (pw + gap)
            sheet.alpha_composite(p_im, (px, gap))
            draw.rectangle((px, gap, px + pw, gap + 28), fill=(10, 12, 24, 210))
            draw.text((px + 10, gap + 7), title, fill=(240, 245, 255, 255))
        sheet.convert("RGB").save(out_path)
        print(f"SAVED QC manifest composite: {out_path} ({sheet.width}x{sheet.height})")
        return 0

    if args.parts_dir:
        pdir = Path(args.parts_dir)
        files = sorted(pdir.glob("*.png"))
        if not files:
            raise SystemExit(f"No PNG files found in {pdir}")
        cols = min(6, max(1, int(math.ceil(math.sqrt(len(files))))))
        rows = int(math.ceil(len(files) / cols))
        tile = args.tile_size
        sheet = Image.new("RGBA", (cols * tile, rows * tile), (18, 22, 40, 255))
        draw = ImageDraw.Draw(sheet)
        for idx, fp in enumerate(files):
            r, c = divmod(idx, cols)
            tx, ty = c * tile, r * tile
            im = Image.open(fp).convert("RGBA")
            im.thumbnail((tile - 20, tile - 36), Image.Resampling.LANCZOS)
            ox = tx + (tile - im.width) // 2
            oy = ty + 28 + (tile - 36 - im.height) // 2
            draw.rectangle((tx + 2, ty + 2, tx + tile - 3, ty + tile - 3), outline=(55, 65, 95, 255))
            sheet.alpha_composite(im, (ox, oy))
            draw.text((tx + 8, ty + 6), fp.stem[:26], fill=(225, 235, 255, 255))
        sheet.convert("RGB").save(out_path)
        print(f"SAVED QC parts grid: {out_path} ({len(files)} parts, {sheet.width}x{sheet.height})")
        return 0

    raise SystemExit("Provide either --manifest or --parts-dir for qc-sheet.")


# ---------------------------------------------------------------------------
# CLI Construction
# ---------------------------------------------------------------------------

def add_matting_args(sp: argparse.ArgumentParser) -> None:
    sp.add_argument("--mode", choices=["barrier", "soft"], default="barrier", help="Matting mode (default: barrier)")
    sp.add_argument("--tol", type=float, default=4.2, help="[barrier] Pure-white Euclidean tolerance (default: 4.2)")
    sp.add_argument("--edge-soft", type=float, default=15.0, help="[barrier] AA rim ramp width (default: 15.0)")
    sp.add_argument("--open-holes", action="store_true", help="[barrier] Open enclosed white background holes between hair/lace")
    sp.add_argument("--defringe", type=int, default=1, help="[barrier] Foreground-pull defringe erosion px (-1 to disable, default: 1)")
    sp.add_argument("--white-thresh", type=float, default=8.0, help="[soft] Max-channel drop floor (default: 8.0)")
    sp.add_argument("--full-dist", type=float, default=135.0, help="[soft] Max-channel drop for full opacity (default: 135.0)")
    sp.add_argument("--boost", type=float, default=1.15, help="[soft] Alpha multiplier boost (default: 1.15)")
    sp.add_argument("--pad", type=int, default=4, help="Tight-crop pixel padding (default: 4)")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Generic Live2D matting, slicing, bang-splitting, and QC toolkit.")
    sub = p.add_subparsers(dest="command", required=True)

    sp_key = sub.add_parser("key", help="Key a single pure-white-BG image to RGBA")
    sp_key.add_argument("--in", dest="input", required=True, help="Input RGB/PNG path")
    sp_key.add_argument("--out", dest="output", required=True, help="Output RGBA PNG path")
    sp_key.add_argument("--tight-crop", action="store_true", help="Tight-crop to non-transparent bounds")
    sp_key.add_argument("--width", type=int, help="Optional target width (preserves aspect ratio unless --height also set)")
    sp_key.add_argument("--height", type=int, help="Optional target height")
    add_matting_args(sp_key)
    sp_key.set_defaults(func=cmd_key)

    sp_grid = sub.add_parser("slice-grid", help="Slice an RxC sprite sheet and key each cell")
    sp_grid.add_argument("--in", dest="input", required=True, help="Input sheet path")
    sp_grid.add_argument("--out-dir", required=True, help="Output directory")
    sp_grid.add_argument("--rows", type=int, required=True, help="Number of grid rows")
    sp_grid.add_argument("--cols", type=int, required=True, help="Number of grid columns")
    sp_grid.add_argument("--names", nargs="+", help="Row-major output stems (without .png)")
    sp_grid.add_argument("--modes", nargs="+", choices=["barrier", "soft"], help="Per-cell mode list (or single mode)")
    sp_grid.add_argument("--margin-frac", type=float, default=0.02, help="Inset fraction per cell edge (default: 0.02)")
    add_matting_args(sp_grid)
    sp_grid.set_defaults(func=cmd_slice_grid)

    sp_comp = sub.add_parser("slice-components", help="Extract top-N connected components from a sheet")
    sp_comp.add_argument("--in", dest="input", required=True, help="Input sheet path")
    sp_comp.add_argument("--out-dir", required=True, help="Output directory")
    sp_comp.add_argument("--count", type=int, required=True, help="Expected number of components")
    sp_comp.add_argument("--sort", choices=["x", "y"], default="x", help="Sort extracted parts by centroid x or y")
    sp_comp.add_argument("--names", nargs="+", help="Sorted output stems (without .png)")
    sp_comp.add_argument("--dilate", type=int, default=3, help="Component-merge dilation px (default: 3)")
    sp_comp.add_argument("--alpha-thresh", type=int, default=18, help="Foreground alpha threshold (default: 18)")
    add_matting_args(sp_comp)
    sp_comp.set_defaults(func=cmd_slice_components)

    sp_bangs = sub.add_parser("slice-bangs", help="Master-slice front_bangs.png into 3 locks + warm forehead shadow")
    sp_bangs.add_argument("--in", dest="input", required=True, help="Master front_bangs RGBA PNG path")
    sp_bangs.add_argument("--out-dir", required=True, help="Output directory")
    sp_bangs.add_argument("--prefix", default="", help="Optional preset prefix (e.g., 'g' -> g_bang_L)")
    sp_bangs.add_argument("--offset-x", type=int, default=0, help="Master front_bangs canvas X offset")
    sp_bangs.add_argument("--offset-y", type=int, default=0, help="Master front_bangs canvas Y offset")
    sp_bangs.add_argument("--cut-left", type=float, default=0.36, help="Normalized left split X (default: 0.36)")
    sp_bangs.add_argument("--cut-right", type=float, default=0.64, help="Normalized right split X (default: 0.64)")
    sp_bangs.add_argument("--feather", type=float, default=0.075, help="Smooth feather half-width (default: 0.075)")
    sp_bangs.add_argument("--shadow-blur", type=float, default=6.0, help="Forehead shadow Gaussian blur sigma")
    sp_bangs.add_argument("--shadow-opacity", type=float, default=0.55, help="Forehead shadow alpha strength")
    sp_bangs.add_argument("--shadow-drop-y", type=int, default=14, help="Vertical shadow offset in px (default: 14)")
    sp_bangs.set_defaults(func=cmd_slice_bangs)

    sp_mir = sub.add_parser("mirror", help="Mirror an RGBA asset horizontally around canvas center")
    sp_mir.add_argument("--in", dest="input", required=True)
    sp_mir.add_argument("--out", dest="output", required=True)
    sp_mir.add_argument("--canvas-w", type=float, required=True)
    sp_mir.add_argument("--x", type=int, required=True)
    sp_mir.add_argument("--y", type=int, required=True)
    sp_mir.add_argument("--px", type=float, required=True)
    sp_mir.add_argument("--py", type=float, required=True)
    sp_mir.set_defaults(func=cmd_mirror)

    sp_qc = sub.add_parser("qc-sheet", help="Render multi-background QC sheet from manifest.json or parts folder")
    sp_qc.add_argument("--manifest", help="Character Pack manifest.json path")
    sp_qc.add_argument("--preset", help="Optional preset ID when rendering from manifest")
    sp_qc.add_argument("--head-crop", action="store_true", help="Include zoomed dark-navy head close-up panel")
    sp_qc.add_argument("--panel-width", type=int, default=420, help="Panel width for manifest QC (default: 420)")
    sp_qc.add_argument("--parts-dir", help="Directory of PNG parts to render as a dark-navy grid")
    sp_qc.add_argument("--tile-size", type=int, default=260, help="Tile size for parts-dir QC grid (default: 260)")
    sp_qc.add_argument("--out", dest="output", required=True, help="Output QC PNG path")
    sp_qc.set_defaults(func=cmd_qc_sheet)

    return p


def main() -> int:
    args = build_parser().parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
