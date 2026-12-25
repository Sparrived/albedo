"""37-tile hex grid geometry (radius 3: C0 / A1..A6 / B1..B12 / D1..D18) & deterministic terrain."""

from __future__ import annotations

import hashlib
import random

from .models import Tile

# Axial directions (pointy-top hexes, clockwise starting top-right)
AXIAL_DIRECTIONS: tuple[tuple[int, int], ...] = (
    (0, -1),
    (1, -1),
    (1, 0),
    (0, 1),
    (-1, 1),
    (-1, 0),
)


def _generate_ring_coords(radius: int) -> list[tuple[int, int]]:
    """Generate axial (q, r) coordinates clockwise around a hex ring of given radius."""
    if radius == 0:
        return [(0, 0)]
    # Start at top-left-ish apex (0, -radius) and walk 6 edges clockwise
    edge_steps = (
        (1, 0),   # top-right
        (0, 1),   # right-down
        (-1, 1),  # bottom-right
        (-1, 0),  # bottom-left
        (0, -1),  # left-up
        (1, -1),  # top-left
    )
    q, r = 0, -radius
    pts: list[tuple[int, int]] = []
    for dq, dr in edge_steps:
        for _ in range(radius):
            pts.append((q, r))
            q += dq
            r += dr
    return pts


def _build_layout() -> tuple[tuple[str, int, int, int], ...]:
    items: list[tuple[str, int, int, int]] = [("C0", 0, 0, 0)]
    for idx, (q, r) in enumerate(_generate_ring_coords(1), start=1):
        items.append((f"A{idx}", q, r, 1))
    for idx, (q, r) in enumerate(_generate_ring_coords(2), start=1):
        items.append((f"B{idx}", q, r, 2))
    for idx, (q, r) in enumerate(_generate_ring_coords(3), start=1):
        items.append((f"D{idx}", q, r, 3))
    return tuple(items)


# Canonical 37-hex layout (radius 3):
#   C0: center capital (1 tile)
#   A1..A6: inner ring (6 tiles, explored at start)
#   B1..B12: mid ring (12 tiles, shrouded in fog)
#   D1..D18: outer frontier ring (18 tiles, shrouded in fog, +35% exploration rewards)
HEX_LAYOUT: tuple[tuple[str, int, int, int], ...] = _build_layout()

COORD_TO_AXIAL: dict[str, tuple[int, int]] = {c: (q, r) for c, q, r, _ in HEX_LAYOUT}
AXIAL_TO_COORD: dict[tuple[int, int], str] = {(q, r): c for c, q, r, _ in HEX_LAYOUT}
COORD_RING: dict[str, int] = {c: ring for c, _, _, ring in HEX_LAYOUT}
ALL_COORDS: tuple[str, ...] = tuple(c for c, _, _, _ in HEX_LAYOUT)


def normalize_coord(raw: str) -> str:
    s = (raw or "").strip().upper()
    return s if s in COORD_TO_AXIAL else ""


def neighbors(coord: str) -> list[str]:
    key = normalize_coord(coord)
    if not key:
        return []
    q, r = COORD_TO_AXIAL[key]
    out: list[str] = []
    for dq, dr in AXIAL_DIRECTIONS:
        nb = AXIAL_TO_COORD.get((q + dq, r + dr))
        if nb:
            out.append(nb)
    return out


def hex_to_pixel(q: int, r: int, radius: float, cx: float = 0.0, cy: float = 0.0) -> tuple[float, float]:
    """Pointy-top axial (q, r) -> pixel (x, y)."""
    import math

    x = cx + radius * math.sqrt(3.0) * (q + r / 2.0)
    y = cy + radius * 1.5 * r
    return (x, y)


def hex_corners(cx: float, cy: float, radius: float) -> list[tuple[float, float]]:
    """Return 6 vertices for a pointy-top hexagon."""
    import math

    pts: list[tuple[float, float]] = []
    for i in range(6):
        angle = math.radians(60 * i - 30)
        pts.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    return pts


def generate_initial_tiles(group_id: str) -> list[Tile]:
    """Deterministically generate a balanced, rich 37-hex territory for a group."""
    digest = hashlib.sha256(f"albedo-civ-map-v2:{group_id}".encode("utf-8")).digest()
    rng = random.Random(int.from_bytes(digest[:8], "big"))

    # Ring 1 (6 tiles, explored): balanced starter ring
    inner_terrains = ["plains", "plains", "forest", "forest", "river", "mountain"]
    rng.shuffle(inner_terrains)

    # Ring 2 (12 tiles, fog): mid-tier expansion
    mid_terrains = [
        "ruins",
        "ruins",
        "spring",
        "mountain",
        "mountain",
        "river",
        "river",
        "forest",
        "forest",
        "forest",
        "plains",
        "plains",
    ]
    rng.shuffle(mid_terrains)

    # Ring 3 (18 tiles, frontier fog): rich rare ruins, springs, and ore veins
    frontier_terrains = [
        "ruins",
        "ruins",
        "ruins",
        "ruins",
        "spring",
        "spring",
        "mountain",
        "mountain",
        "mountain",
        "river",
        "river",
        "river",
        "forest",
        "forest",
        "forest",
        "plains",
        "plains",
        "plains",
    ]
    rng.shuffle(frontier_terrains)

    tiles: list[Tile] = []
    i1 = i2 = i3 = 0
    for coord, q, r, ring in HEX_LAYOUT:
        if ring == 0:
            tiles.append(
                Tile(
                    group_id=group_id,
                    coord=coord,
                    q=q,
                    r=r,
                    terrain="plains",
                    explored=True,
                    building_id="capital",
                    building_level=1,
                    built_by_id="system",
                    built_by_name="月白",
                )
            )
        elif ring == 1:
            tiles.append(
                Tile(
                    group_id=group_id,
                    coord=coord,
                    q=q,
                    r=r,
                    terrain=inner_terrains[i1],
                    explored=True,
                )
            )
            i1 += 1
        elif ring == 2:
            tiles.append(
                Tile(
                    group_id=group_id,
                    coord=coord,
                    q=q,
                    r=r,
                    terrain=mid_terrains[i2],
                    explored=False,
                )
            )
            i2 += 1
        else:
            tiles.append(
                Tile(
                    group_id=group_id,
                    coord=coord,
                    q=q,
                    r=r,
                    terrain=frontier_terrains[i3],
                    explored=False,
                )
            )
            i3 += 1
    return tiles
