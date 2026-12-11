#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["pillow>=10.0", "numpy>=1.24", "pytoshop>=1.2.1", "packbits>=0.6", "six>=1.16", "psd-tools>=1.9"]
# ///
"""
Generic Live2D Cubism-ready Photoshop PSD exporter (PackBits RLE + Unicode layer names + groups).

Builds a clean, verifiable RGBA PSD directly from a Character Pack `manifest.json`
(grouping layers automatically by `group` and optionally including `proSprites`).
"""
from __future__ import annotations

import argparse
import json
from collections import OrderedDict
from pathlib import Path

import numpy as np
import packbits
import psd_tools
import pytoshop
import pytoshop.codecs
from PIL import Image
from pytoshop.core import PsdFile
from pytoshop.enums import ChannelId, ColorMode, Compression, SectionDividerSetting as EnumsSDS
from pytoshop.layers import ChannelImageData, LayerAndMaskInfo, LayerInfo, LayerRecord
from pytoshop.tagged_block import SectionDividerSetting as TBSectionDivider, UnicodeLayerName

# Ensure pytoshop uses fast C/Python PackBits RLE codec
pytoshop.codecs.packbits = packbits


def ascii_fallback(name: str) -> str:
    s = "".join(c if 32 <= ord(c) < 127 else "_" for c in name).strip("_")
    return (s or "layer")[:31]


def make_layer_record(
    name: str,
    rgba: np.ndarray,
    *,
    top: int = 0,
    left: int = 0,
    visible: bool = True,
    opacity: int = 255,
) -> LayerRecord:
    ys, xs = np.where(rgba[..., 3] > 0)
    if len(xs) == 0:
        crop = np.zeros((1, 1, 4), dtype=np.uint8)
        t, l, b, r = top, left, top + 1, left + 1
    else:
        y0, y1 = int(ys.min()), int(ys.max()) + 1
        x0, x1 = int(xs.min()), int(xs.max()) + 1
        crop = np.ascontiguousarray(rgba[y0:y1, x0:x1])
        t, l, b, r = top + y0, left + x0, top + y1, left + x1

    channels = {
        ChannelId.transparency: ChannelImageData(image=np.ascontiguousarray(crop[..., 3]), compression=Compression.rle),
        ChannelId.red: ChannelImageData(image=np.ascontiguousarray(crop[..., 0]), compression=Compression.rle),
        ChannelId.green: ChannelImageData(image=np.ascontiguousarray(crop[..., 1]), compression=Compression.rle),
        ChannelId.blue: ChannelImageData(image=np.ascontiguousarray(crop[..., 2]), compression=Compression.rle),
    }
    return LayerRecord(
        top=t,
        left=l,
        bottom=b,
        right=r,
        channels=channels,
        name=ascii_fallback(name),
        blocks=[UnicodeLayerName(name=name)],
        opacity=max(0, min(255, opacity)),
        visible=visible,
    )


def make_group_records(group_name: str, children_bottom_to_top: list[LayerRecord], visible: bool = True) -> list[LayerRecord]:
    empty_ch = {
        c: ChannelImageData(image=np.zeros((0, 0), dtype=np.uint8))
        for c in (ChannelId.transparency, ChannelId.red, ChannelId.green, ChannelId.blue)
    }
    end_marker = LayerRecord(
        top=0, left=0, bottom=0, right=0,
        channels=empty_ch,
        name="</Layer group>",
        blocks=[
            UnicodeLayerName(name="</Layer group>"),
            TBSectionDivider(value=EnumsSDS.bounding_section_divider),
        ],
    )
    start_marker = LayerRecord(
        top=0, left=0, bottom=0, right=0,
        channels=empty_ch,
        name=ascii_fallback(group_name),
        blocks=[
            UnicodeLayerName(name=group_name),
            TBSectionDivider(value=EnumsSDS.open_folder),
        ],
        visible=visible,
    )
    # PSD stores records bottom-to-top: [end_marker, children..., start_marker]
    return [end_marker, *children_bottom_to_top, start_marker]


def export_manifest_to_psd(
    manifest_path: Path,
    out_path: Path,
    *,
    include_pro: bool = True,
    verify: bool = True,
) -> None:
    char_dir = manifest_path.parent
    m = json.loads(manifest_path.read_text(encoding="utf-8"))
    cw = int(round(m["canvas"]["width"]))
    ch = int(round(m["canvas"]["height"]))

    grouped: OrderedDict[str, list[dict]] = OrderedDict()
    for layer in m.get("layers", []):
        grp = layer.get("group", "shared")
        grouped.setdefault(grp, []).append(layer)

    if include_pro and m.get("proSprites"):
        pro_list = list(m["proSprites"].values())
        grouped.setdefault("pro_sprites", []).extend(pro_list)

    all_records: list[LayerRecord] = []
    loaded_count = 0
    for grp_name, items in grouped.items():
        children: list[LayerRecord] = []
        for item in items:
            rel = item["file"].split("?")[0]
            fpath = char_dir / rel
            if not fpath.is_file():
                print(f"[WARN] Missing asset skipped: {fpath}")
                continue
            im = Image.open(fpath).convert("RGBA")
            arr = np.asarray(im, dtype=np.uint8)
            op = int(round(float(item.get("opacity", 1.0)) * 255))
            vis = grp_name != "pro_sprites"
            children.append(
                make_layer_record(
                    item["id"],
                    arr,
                    top=int(round(item["y"])),
                    left=int(round(item["x"])),
                    visible=vis,
                    opacity=op,
                )
            )
            loaded_count += 1
        if children:
            all_records.extend(make_group_records(grp_name, children, visible=(grp_name != "pro_sprites")))

    psd = PsdFile(
        num_channels=4,
        height=ch,
        width=cw,
        depth=8,
        color_mode=ColorMode.rgb,
        layer_and_mask_info=LayerAndMaskInfo(
            layer_info=LayerInfo(layer_records=all_records)
        ),
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("wb") as f:
        psd.write(f)
    print(f"[SAVED] {out_path} ({cw}x{ch}, {loaded_count} layers across {len(grouped)} groups, {out_path.stat().st_size:,} bytes)")

    if verify:
        doc = psd_tools.PSDImage.open(out_path)
        n_groups = sum(1 for l in doc if l.is_group())
        n_leaves = sum(1 for l in doc.descendants() if not l.is_group())
        print(f"[VERIFIED] psd_tools opened cleanly: size={doc.size}, top_groups={n_groups}, leaf_layers={n_leaves}")


def main() -> int:
    p = argparse.ArgumentParser(description="Export a Character Pack manifest.json to a Cubism-ready PackBits RLE PSD.")
    p.add_argument("--manifest", required=True, help="Path to Character Pack manifest.json")
    p.add_argument("--out", required=True, help="Destination .psd file path")
    p.add_argument("--no-pro", action="store_true", help="Exclude proSprites from PSD")
    p.add_argument("--verify", action="store_true", help="Re-open and verify the generated PSD with psd_tools")
    args = p.parse_args()

    export_manifest_to_psd(
        Path(args.manifest),
        Path(args.out),
        include_pro=not args.no_pro,
        verify=args.verify,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
