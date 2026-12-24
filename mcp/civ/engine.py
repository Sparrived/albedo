"""Deterministic civilization state machine for Albedo Civ (Phase 1 + Phase 2)."""

from __future__ import annotations

import hashlib
import math
import random
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .ai_director import build_mural_prompt
from .content import (
    BASE_AP_CAP,
    BUILDING_BY_ID,
    BUILDING_BY_NO,
    BUILDINGS,
    DAILY_AP_GAIN,
    DILEMMAS,
    ERAS,
    EXPLORE_ENCOUNTERS,
    MAX_PHASE1_ERA,
    ROLES,
    TECH_BY_ID,
    TECH_BY_NO,
    TECHS,
    TERRAINS,
    WONDERS,
    BuildingSpec,
    TechSpec,
    resolve_role,
)
from .eco import EcoSnapshot, inspect_group_ecology
from .great_people import (
    GreatPerson,
    load_gacha_candidates,
    recruit_native_genius,
    slot_limit_for_era,
)
from .hexmap import ALL_COORDS, COORD_RING, generate_initial_tiles, neighbors, normalize_coord
from .models import (
    RESOURCE_KEYS,
    ActionOutcome,
    CivState,
    Player,
    Proposal,
    Tile,
    empty_ideology,
    empty_resources,
)
from .store import CivStore

SHANGHAI_TZ = timezone(timedelta(hours=8))

HOUSING_IDS = {"hut", "stone_homes"}
POLLUTER_IDS = {"bronze_foundry", "steam_factory", "coal_plant"}
CLEAN_BUFFER_IDS = {"civic_park", "cat_totem"}


def _now_utc(override: datetime | None = None) -> datetime:
    if override is not None:
        return override.astimezone(timezone.utc)
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_iso(raw: str, fallback: datetime) -> datetime:
    if not raw:
        return fallback
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(timezone.utc)
    except Exception:
        return fallback


def _local_date(dt: datetime) -> str:
    return dt.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d")


def _res_label(key: str, era: int) -> str:
    if key == "food":
        return "粮食"
    if key == "materials":
        return "建材"
    if key == "science":
        return "科研"
    if key == "culture":
        return "文化"
    if key == "wealth":
        return ERAS.get(era, ERAS[1]).wealth_label
    return key


def format_cost(cost: dict[str, int], era: int) -> str:
    parts = [f"{_res_label(k, era)} {v}" for k, v in cost.items() if v > 0]
    return " / ".join(parts) if parts else "免费"


def _stationed_map(civ: CivState) -> dict[str, GreatPerson]:
    raw = civ.extra.get("stationed_people") or []
    out: dict[str, GreatPerson] = {}
    for item in raw:
        if isinstance(item, dict):
            gp = GreatPerson.from_dict(item)
            if gp.stationed_coord:
                out[gp.stationed_coord] = gp
    return out


def _save_stationed(civ: CivState, mapping: dict[str, GreatPerson]) -> None:
    civ.extra["stationed_people"] = [gp.to_dict() for gp in mapping.values()]


def _native_roster(civ: CivState) -> list[GreatPerson]:
    raw = civ.extra.get("native_geniuses") or []
    return [GreatPerson.from_dict(item) for item in raw if isinstance(item, dict)]


def _save_native_roster(civ: CivState, roster: list[GreatPerson]) -> None:
    civ.extra["native_geniuses"] = [gp.to_dict() for gp in roster]


def _evaluate_tile_yields(
    tile: Tile,
    tiles: dict[str, Tile],
    era: int,
    stationed: GreatPerson | None = None,
) -> tuple[dict[str, float], int, list[str]]:
    """Compute base + adjacency + stationed Great Person yields for a single built tile."""
    if not tile.building_id or tile.building_id not in BUILDING_BY_ID:
        return empty_resources(), 0, []
    spec = BUILDING_BY_ID[tile.building_id]
    y = {k: float(spec.yields.get(k, 0.0)) for k in RESOURCE_KEYS}
    if tile.building_id == "capital":
        scale = 1.0 + (era - 1) * 0.45
        for k in RESOURCE_KEYS:
            y[k] *= scale

    nb_tiles = [tiles[c] for c in neighbors(tile.coord) if c in tiles]
    nb_terrains = {t.terrain for t in nb_tiles}
    nb_buildings = [t.building_id for t in nb_tiles if t.building_id]
    notes: list[str] = []
    happy = spec.happiness

    if spec.id == "hunting_camp" and tile.terrain == "forest":
        y["food"] *= 1.35
        y["materials"] *= 1.35
        notes.append("坐落【林地】粮/材 +35%")
    elif spec.id == "fishery" and (tile.terrain == "river" or "river" in nb_terrains):
        y["food"] *= 1.40
        notes.append("临近【河畔】粮食 +40%")
    elif spec.id == "quarry" and tile.terrain == "mountain":
        y["materials"] *= 1.45
        notes.append("依托【矿脉】建材 +45%")
    elif spec.id == "cat_totem" and tile.terrain in ("spring", "ruins"):
        y["culture"] *= 1.40
        happy += 3
        notes.append("立于【灵泉/遗迹】文化 +40% 民心 +3")
    elif spec.id == "farmland" and (tile.terrain == "plains" or "river" in nb_terrains):
        y["food"] *= 1.35
        notes.append("沃野/河畔灌溉 粮食 +35%")
    elif spec.id == "bronze_foundry" and (tile.terrain == "mountain" or "mountain" in nb_terrains):
        y["materials"] *= 1.35
        notes.append("临近【矿脉】建材 +35%")
    elif spec.id == "grand_bazaar":
        hubs = sum(1 for b in nb_buildings if b in HOUSING_IDS or b in ("cat_teahouse", "capital"))
        if hubs > 0:
            y["wealth"] *= 1.0 + 0.20 * hubs
            notes.append(f"毗邻 {hubs} 处繁华客流 国库 +{hubs * 20}%")
    elif spec.id == "academy_hall":
        boost = 0.0
        if tile.terrain == "ruins" or "ruins" in nb_terrains:
            boost += 0.30
            notes.append("毗邻【遗迹】科研 +30%")
        if "cat_teahouse" in nb_buildings:
            boost += 0.30
            notes.append("毗邻【猫爪茶馆】灵感科研 +30%")
        y["science"] *= 1.0 + boost
    elif spec.id == "steam_factory":
        if "coal_plant" in nb_buildings or "rail_hub" in nb_buildings:
            y["materials"] *= 1.30
            y["wealth"] *= 1.30
            notes.append("接入【电站/轨网】工业产值 +30%")
    elif spec.id == "coal_plant" and tile.terrain == "mountain":
        for k in RESOURCE_KEYS:
            y[k] *= 1.30
        notes.append("坑口【矿脉】发电 全产出 +30%")
    elif spec.id == "silver_press":
        if any(b in nb_buildings for b in ("academy_hall", "cat_teahouse", "capital")):
            y["culture"] *= 1.35
            notes.append("毗邻文教中心 文化 +35%")
    elif spec.id == "observatory" and tile.terrain in ("mountain", "ruins", "spring"):
        y["science"] *= 1.40
        notes.append("绝佳观星高地 科研 +40%")

    if "rail_hub" in nb_buildings and spec.id != "rail_hub":
        for k in RESOURCE_KEYS:
            y[k] *= 1.15
        notes.append("接入【枢纽车站】全产出 +15%")

    if tile.terrain == "spring" or "spring" in nb_terrains:
        if spec.category in ("housing", "culture", "science"):
            happy += 3
            notes.append("【月华灵泉】滋养 民心 +3")

    if spec.id in HOUSING_IDS:
        polluters = sum(1 for b in nb_buildings if b in POLLUTER_IDS)
        buffers = sum(1 for b in nb_buildings if b in CLEAN_BUFFER_IDS)
        net_pollute = max(0, polluters - buffers)
        if net_pollute > 0:
            penalty = 6 * net_pollute
            happy -= penalty
            notes.append(f"邻近重工烟尘 民心 -{penalty}")
        elif buffers > 0:
            happy += 2 * buffers
            notes.append(f"邻近公园/图腾 民心 +{2 * buffers}")

    if stationed is not None:
        b = stationed.bonus()
        pct = float(b["tile_pct"])
        for k in RESOURCE_KEYS:
            y[k] *= 1.0 + pct
        happy += int(b["happiness"])
        notes.append(f"伟人【{stationed.name}】驻守 产出 +{int(pct * 100)}%")

    return y, happy, notes


def compute_civilization_metrics(
    civ: CivState,
    tiles: dict[str, Tile],
    *,
    eco_mods: dict[str, float] | None = None,
) -> tuple[dict[str, float], int, int]:
    """Return (hourly_rates, pop_cap, happiness) derived from tiles + techs + wonders + policies + eco + great people."""
    agg_mods: dict[str, float] = dict(civ.policy_mods)
    for tid in civ.unlocked_techs:
        tspec = TECH_BY_ID.get(tid)
        if tspec:
            for mk, mv in tspec.bonus_mods.items():
                agg_mods[mk] = agg_mods.get(mk, 0.0) + mv
    for wid in civ.wonders_built:
        wspec = WONDERS.get(wid)
        if wspec:
            for mk, mv in wspec.mods.items():
                agg_mods[mk] = agg_mods.get(mk, 0.0) + mv
    if eco_mods:
        for mk, mv in eco_mods.items():
            agg_mods[mk] = agg_mods.get(mk, 0.0) + mv

    stationed_by_coord = _stationed_map(civ)
    for gp in stationed_by_coord.values():
        g_cult = float(gp.bonus().get("global_culture_pct", 0.0))
        if g_cult > 0:
            agg_mods["culture_pct"] = agg_mods.get("culture_pct", 0.0) + g_cult

    raw_rates = empty_resources()
    pop_cap = 0
    happiness = 65 + int(round(agg_mods.get("happiness_flat", 0.0)))

    for tile in tiles.values():
        if not tile.building_id or tile.building_id not in BUILDING_BY_ID:
            continue
        spec = BUILDING_BY_ID[tile.building_id]
        pop_cap += spec.pop_cap
        y, h_delta, _ = _evaluate_tile_yields(tile, tiles, civ.era, stationed=stationed_by_coord.get(tile.coord))
        happiness += h_delta
        for k in RESOURCE_KEYS:
            raw_rates[k] += y[k]

    happiness = max(10, min(100, happiness))
    pop_cap = max(8, pop_cap)

    if happiness >= 80:
        happy_mult = 1.15
    elif happiness < 40:
        happy_mult = 0.80
    else:
        happy_mult = 1.00

    final_rates = empty_resources()
    for k in RESOURCE_KEYS:
        pct = agg_mods.get(f"{k}_pct", 0.0)
        final_rates[k] = round(max(0.0, raw_rates[k] * (1.0 + pct) * happy_mult), 2)

    return final_rates, pop_cap, happiness


class CivEngine:
    """High-level game service wrapping CivStore with transactional, deterministic mutations."""

    def __init__(
        self,
        store: CivStore,
        *,
        state_db_path: Path | None = None,
        state_dsn: str = "",
        gacha_db_path: Path | None = None,
    ) -> None:
        self.store = store
        self.state_db_path = state_db_path
        self.state_dsn = (state_dsn or "").strip()
        self.gacha_db_path = gacha_db_path

    def _ap_cap(self, civ: CivState) -> int:
        bonus = int(round(civ.policy_mods.get("ap_cap_bonus", 0.0)))
        for wid in civ.wonders_built:
            wspec = WONDERS.get(wid)
            if wspec:
                bonus += int(round(wspec.mods.get("ap_cap_bonus", 0.0)))
        return BASE_AP_CAP + bonus

    def _eco(self, group_id: str, now: datetime) -> EcoSnapshot:
        return inspect_group_ecology(self.state_db_path, group_id, state_dsn=self.state_dsn, now=now)

    def _enqueue_mural(self, civ: CivState, title: str, detail: str, now: datetime) -> dict[str, Any]:
        murals = list(civ.extra.get("murals") or [])
        job = {
            "mural_id": f"m-{uuid.uuid4().hex[:8]}",
            "era": civ.era,
            "day": civ.day,
            "title": title,
            "detail": detail,
            "prompt": build_mural_prompt(civ, title, detail),
            "status": "pending",  # "pending" | "ready" | "failed"
            "image_path": "",
            "created_at": _iso(now),
        }
        murals.insert(0, job)
        civ.extra["murals"] = murals[:20]
        return job

    def _ensure_civ_and_tick(
        self,
        conn,
        group_id: str,
        now: datetime,
    ) -> tuple[CivState, dict[str, Tile], EcoSnapshot, list[str]]:
        eco = self._eco(group_id, now)
        eco_mods = eco.aggregate_mods()
        civ = self.store.get_civ(conn, group_id)
        system_notes: list[str] = []
        if civ is None:
            now_iso = _iso(now)
            civ = CivState(
                group_id=group_id,
                name="白银营地",
                era=1,
                day=1,
                resources={"food": 55.0, "materials": 70.0, "science": 22.0, "culture": 18.0, "wealth": 32.0},
                rates=empty_resources(),
                population=5,
                pop_cap=8,
                happiness=72,
                ideology=empty_ideology(),
                wonder_id=ERAS[1].wonder_id,
                wonder_progress=0,
                wonder_target=WONDERS[ERAS[1].wonder_id].target_steps,
                last_tick_at=now_iso,
                created_at=now_iso,
            )
            tiles_list = generate_initial_tiles(group_id)
            tiles = {t.coord: t for t in tiles_list}
            rates, pop_cap, happy = compute_civilization_metrics(civ, tiles, eco_mods=eco_mods)
            civ.rates = rates
            civ.pop_cap = pop_cap
            civ.happiness = happy
            self.store.save_civ(conn, civ)
            for t in tiles_list:
                self.store.save_tile(conn, t)
            self.store.add_chronicle(
                conn,
                group_id,
                era=1,
                day=1,
                kind="founding",
                actor_name="月白",
                title="白银营地点燃第一簇篝火",
                detail="各位执政官齐聚银月之下，属于本群的文明纪元正式启幕。",
                created_at=now_iso,
            )
            return civ, tiles, eco, system_notes

        tiles = self.store.get_tiles(conn, group_id)
        if len(tiles) < len(ALL_COORDS):
            # Seamlessly expand legacy 19-hex saves to the new 37-hex map
            for gen_t in generate_initial_tiles(group_id):
                if gen_t.coord not in tiles:
                    tiles[gen_t.coord] = gen_t
                    self.store.save_tile(conn, gen_t)
            system_notes.append("疆域已扩编至 37 格超大版图（新增边疆外环 D1~D18，探险回报 +35%）！")

        open_prop = self.store.get_open_proposal(conn, group_id)
        if open_prop and now >= _parse_iso(open_prop.expires_at, now):
            msg = self._resolve_proposal(conn, civ, open_prop, now, expired=True)
            system_notes.append(msg)

        last_dt = _parse_iso(civ.last_tick_at, now)
        elapsed_hours = max(0.0, min(48.0, (now - last_dt).total_seconds() / 3600.0))

        rates, pop_cap, happy = compute_civilization_metrics(civ, tiles, eco_mods=eco_mods)
        civ.rates = rates
        civ.pop_cap = pop_cap
        civ.happiness = happy

        caps = ERAS[civ.era].storage_cap
        if elapsed_hours > 0.001:
            for k in RESOURCE_KEYS:
                civ.resources[k] = round(min(float(caps[k]), civ.resources[k] + rates[k] * elapsed_hours), 2)
            if civ.population < civ.pop_cap and civ.resources["food"] >= 25.0:
                growth = int(elapsed_hours // 6.0)
                if growth > 0:
                    civ.population = min(civ.pop_cap, civ.population + growth)
            civ.last_tick_at = _iso(now)

        created_dt = _parse_iso(civ.created_at, now)
        day_delta = (now.astimezone(SHANGHAI_TZ).date() - created_dt.astimezone(SHANGHAI_TZ).date()).days
        civ.day = max(1, day_delta + 1)

        self.store.save_civ(conn, civ)
        return civ, tiles, eco, system_notes

    def _ensure_player(
        self,
        conn,
        civ: CivState,
        user_id: str,
        user_name: str,
        now: datetime,
    ) -> Player:
        uid = (user_id or "guest").strip()
        uname = (user_name or uid).strip()[:20]
        today = _local_date(now)
        cap = self._ap_cap(civ)
        p = self.store.get_player(conn, civ.group_id, uid)
        if p is None:
            p = Player(
                group_id=civ.group_id,
                user_id=uid,
                user_name=uname,
                role="architect",
                ap=DAILY_AP_GAIN,
                ap_date=today,
                joined_at=_iso(now),
            )
            self.store.save_player(conn, p)
            return p

        p.user_name = uname
        if p.ap_date != today:
            try:
                prev = datetime.strptime(p.ap_date, "%Y-%m-%d").date()
                curr = datetime.strptime(today, "%Y-%m-%d").date()
                days = max(1, (curr - prev).days)
            except Exception:
                days = 1
            p.ap = min(cap, p.ap + days * DAILY_AP_GAIN)
            p.ap_date = today
        elif p.ap > cap:
            p.ap = cap
        self.store.save_player(conn, p)
        return p

    def _spend_ap(self, player: Player, cost: int = 1) -> str | None:
        if player.ap < cost:
            return f"今日行动力（AP）不足（当前 {player.ap}，需要 {cost}）。明天 00:00 将自动恢复 +{DAILY_AP_GAIN} AP，投票则无需消耗 AP。"
        player.ap -= cost
        return None

    def _apply_ideology(self, civ: CivState, delta: dict[str, int]) -> None:
        if not delta:
            return
        for k, v in delta.items():
            if k in civ.ideology:
                civ.ideology[k] = max(-100, min(100, civ.ideology[k] + int(v)))

    def _resolve_proposal(
        self,
        conn,
        civ: CivState,
        prop: Proposal,
        now: datetime,
        *,
        expired: bool = False,
    ) -> str:
        a_votes, b_votes = prop.tally()
        if b_votes > a_votes:
            winner = "B"
            prop.status = "passed_b"
            label = prop.option_b_label
            eff = prop.option_b_effect
        else:
            winner = "A"
            prop.status = "passed_a"
            label = prop.option_a_label
            eff = prop.option_a_effect

        prop.resolved_at = _iso(now)
        self.store.save_proposal(conn, prop)

        if prop.code and prop.code not in civ.active_policies:
            civ.active_policies.append(f"{prop.code}:{winner}")

        mods = eff.get("mods") or {}
        for mk, mv in mods.items():
            civ.policy_mods[mk] = round(civ.policy_mods.get(mk, 0.0) + float(mv), 4)

        caps = ERAS[civ.era].storage_cap
        instant = eff.get("instant") or {}
        for rk, rv in instant.items():
            if rk in civ.resources:
                civ.resources[rk] = round(max(0.0, min(float(caps[rk]), civ.resources[rk] + float(rv))), 2)

        self._apply_ideology(civ, eff.get("ideology") or {})

        reason = "（到期自动结算）" if expired else f"（A:{a_votes} 票 vs B:{b_votes} 票）"
        self.store.add_chronicle(
            conn,
            civ.group_id,
            era=civ.era,
            day=civ.day,
            kind="policy",
            actor_name="文明议会",
            title=f"法案落槌：《{prop.title}》→ {label}",
            detail=f"议会表决通过选项 {winner}【{label}】{reason}。",
            created_at=_iso(now),
        )
        return f"议会法案《{prop.title}》已落槌通过【{label}】{reason}"

    def _explorable_fog_coords(self, tiles: dict[str, Tile]) -> list[str]:
        """Return fogged tiles adjacent to at least one explored tile (natural outward expansion)."""
        out: list[str] = []
        for c in ALL_COORDS:
            t = tiles.get(c)
            if t and not t.explored:
                if any(tiles[nb].explored for nb in neighbors(c) if nb in tiles):
                    out.append(c)
        return out

    def _pick_best_coord(self, spec: BuildingSpec, tiles: dict[str, Tile], era: int) -> str:
        """Score every empty explored tile for this building and return the highest-synergy coordinate."""
        empties = [c for c in ALL_COORDS if c in tiles and tiles[c].explored and not tiles[c].building_id]
        if not empties:
            return ""
        best_coord = empties[0]
        best_score = -1e9
        for c in empties:
            sim_tile = Tile(
                group_id=tiles[c].group_id,
                coord=c,
                q=tiles[c].q,
                r=tiles[c].r,
                terrain=tiles[c].terrain,
                explored=True,
                building_id=spec.id,
            )
            y, h_delta, notes = _evaluate_tile_yields(sim_tile, tiles, era)
            # Also check if placing a polluter next to housing hurts neighbor happiness
            pollute_pen = 0.0
            if spec.id in POLLUTER_IDS:
                for nb in neighbors(c):
                    if nb in tiles and tiles[nb].building_id in HOUSING_IDS:
                        pollute_pen += 12.0
            score = sum(y.values()) * 2.0 + h_delta * 1.5 + len(notes) * 3.0 - pollute_pen
            if score > best_score:
                best_score = score
                best_coord = c
        return best_coord

    def _effective_cost(self, base_cost: dict[str, int], player: Player) -> dict[str, int]:
        eff = dict(base_cost)
        if player.role == "architect" and "materials" in eff:
            eff["materials"] = max(1, int(math.floor(eff["materials"] * 0.85)))
        return eff

    def _can_afford(self, civ: CivState, cost: dict[str, int]) -> bool:
        return all(civ.resources.get(k, 0.0) >= v for k, v in cost.items())

    def _suggest_next_step(
        self,
        civ: CivState,
        tiles: dict[str, Tile],
        player: Player,
        open_prop: Proposal | None,
    ) -> dict[str, str]:
        """Compute a beginner-friendly, immediately actionable next-step recommendation."""
        if civ.era < MAX_PHASE1_ERA and not self._advance_requirements_missing(civ, tiles):
            return {
                "kind": "advance_era",
                "cmd": "/文明 晋升",
                "tip": "条件已齐！发送 /文明 晋升 开启全新纪元",
            }
        if open_prop is not None and player.user_id not in open_prop.votes:
            return {
                "kind": "vote_hint",
                "cmd": "/议会",
                "tip": f"议会正在表决《{open_prop.title}》，发 /议会 或 /投 A|B（免 AP！）",
            }
        if player.ap <= 0:
            return {
                "kind": "rest",
                "cmd": "/公报",
                "tip": "今日 AP 已用完，可逛 /公报 /史书 /伟人，明早 00:00 自动恢复 +3 AP",
            }

        built_n = sum(1 for t in tiles.values() if t.building_id and t.building_id != "capital")
        empties = [c for c in ALL_COORDS if c in tiles and tiles[c].explored and not tiles[c].building_id]
        avail_buildings = self._available_buildings(civ)

        # Priority 1: early economy buildings (prefer current era affordable buildings)
        affordable_b = [b for b in avail_buildings if self._can_afford(civ, self._effective_cost(b.cost, player))]
        if empties and affordable_b and (built_n < 3 or (civ.population >= civ.pop_cap - 1 and any(b.pop_cap > 0 for b in affordable_b))):
            if civ.population >= civ.pop_cap - 1:
                housing = [b for b in affordable_b if b.pop_cap > 0]
                pick_b = housing[-1] if housing else affordable_b[-1]
            else:
                # Prefer food/industry starter if early
                pick_b = next((b for b in affordable_b if b.id == "hunting_camp"), affordable_b[-1])
            coord = self._pick_best_coord(pick_b, tiles, civ.era)
            tname = TERRAINS[tiles[coord].terrain].name
            return {
                "kind": "build",
                "building": str(pick_b.no),
                "coord": coord,
                "cmd": f"/建 {pick_b.no} {coord}",
                "tip": f"推荐在 {coord}({tname}) 建【{pick_b.name}】：发 /建 {pick_b.no} {coord} 或一键 /开干",
            }

        # Priority 2: unlock available tech
        researchable = [
            t for t in TECHS
            if t.id not in civ.unlocked_techs
            and t.era <= civ.era
            and all(p in civ.unlocked_techs for p in t.prereqs)
        ]
        if researchable and (civ.resources["science"] >= 14 or built_n >= 2):
            researchable.sort(key=lambda t: (t.cost - int(civ.tech_progress.get(t.id, 0)), t.no))
            pick_t = researchable[0]
            return {
                "kind": "research",
                "tech": str(pick_t.no),
                "cmd": f"/研 {pick_t.no}",
                "tip": f"推进科技【{pick_t.name}】({pick_t.unlocks})：发 /研 {pick_t.no} 或一键 /开干",
            }

        # Priority 3: explore outward fog
        fog = self._explorable_fog_coords(tiles)
        food_need = 5 if player.role == "explorer" else 10
        if fog and civ.resources["food"] >= food_need:
            target = fog[0]
            return {
                "kind": "explore",
                "target": target,
                "cmd": f"/探 {target}",
                "tip": f"揭开荒野迷雾 {target} 挖遗迹宝藏：发 /探 {target} 或一键 /开干",
            }

        # Priority 4: push era wonder
        wonder = WONDERS[civ.wonder_id]
        if wonder.id not in civ.wonders_built and self._can_afford(civ, self._effective_cost(wonder.step_cost, player)):
            return {
                "kind": "wonder",
                "cmd": "/建 奇观",
                "tip": f"集资推进时代奇观【{wonder.name}】：发 /建 奇观 或一键 /开干",
            }

        # Fallback: build any affordable building or gather resources
        if empties and affordable_b:
            pick_b = affordable_b[-1]
            coord = self._pick_best_coord(pick_b, tiles, civ.era)
            return {
                "kind": "build",
                "building": str(pick_b.no),
                "coord": coord,
                "cmd": f"/建 {pick_b.no} {coord}",
                "tip": f"扩建【{pick_b.name}】到 {coord}：发 /建 {pick_b.no} {coord} 或一键 /开干",
            }

        return {
            "kind": "gather",
            "cmd": "/文明 采集",
            "tip": "国库稍紧，先统筹一波粮材储备：发 /文明 采集 或一键 /开干",
        }

    def _snapshot(
        self,
        conn,
        civ: CivState,
        tiles: dict[str, Tile],
        player: Player,
        eco: EcoSnapshot,
    ) -> dict[str, Any]:
        players = self.store.list_players(conn, civ.group_id)
        open_prop = self.store.get_open_proposal(conn, civ.group_id)
        chronicles = self.store.list_chronicles(conn, civ.group_id, limit=10)
        stationed = _stationed_map(civ)
        coach = self._suggest_next_step(civ, tiles, player, open_prop)
        return {
            "civ": civ,
            "tiles": tiles,
            "player": player,
            "players": players,
            "open_proposal": open_prop,
            "chronicles": chronicles,
            "eco": eco,
            "stationed": stationed,
            "murals": list(civ.extra.get("murals") or []),
            "coach": coach,
            "total_tiles": len(ALL_COORDS),
            "ap_cap": self._ap_cap(civ),
            "majority_needed": max(1, len(players) // 2 + 1),
        }

    # --- Public Actions ---

    def overview(self, group_id: str, user_id: str, user_name: str, now: datetime | None = None) -> ActionOutcome:
        ts = _now_utc(now)
        with self.store.transaction() as conn:
            civ, tiles, eco, notes = self._ensure_civ_and_tick(conn, group_id, ts)
            player = self._ensure_player(conn, civ, user_id, user_name, ts)
            snap = self._snapshot(conn, civ, tiles, player, eco)
            era_spec = ERAS[civ.era]
            summary = (
                f"{civ.name} · 第{era_spec.roman}纪元【{era_spec.name}】第 {civ.day} 天 | "
                f"人口 {civ.population}/{civ.pop_cap} 民心 {civ.happiness}"
            )
            return ActionOutcome(
                ok=True,
                title=f"{civ.name} · 疆域总览",
                summary=summary,
                details=notes,
                view="overview",
                data=snap,
            )

    def gm_brief(self, group_id: str, user_id: str, user_name: str, now: datetime | None = None) -> str:
        """Rich Game-Master cue sheet so Yuebai can proactively host and guide the civilization."""
        res = self.overview(group_id, user_id, user_name, now=now)
        d = res.data
        civ: CivState = d["civ"]
        tiles: dict[str, Tile] = d["tiles"]
        players: list[Player] = d["players"]
        prop: Proposal | None = d["open_proposal"]
        eco: EcoSnapshot = d["eco"]
        coach: dict[str, str] = d.get("coach") or {}
        stationed: dict[str, GreatPerson] = d["stationed"]
        era = ERAS[civ.era]
        wonder = WONDERS[civ.wonder_id]

        built_n = sum(1 for t in tiles.values() if t.building_id and t.building_id != "capital")
        explored_n = sum(1 for t in tiles.values() if t.explored)
        missing = self._advance_requirements_missing(civ, tiles)

        # Determine dramatic story arc phase
        if civ.era < MAX_PHASE1_ERA and not missing:
            arc = f"【纪元跃迁前夜】所有条件已齐，只需引导大家喊一句晋升即可步入第{ERAS[civ.era + 1].roman}纪元！"
        elif built_n <= 1:
            arc = "【创世起步期】刚点亮篝火，最适合带群友盖第一座资源建筑、起个好玩的国号，手把手带热气氛。"
        elif prop is not None:
            av, bv = prop.tally()
            arc = f"【议会博弈期】《{prop.title}》正在激战（A:{av} vs B:{bv}，满{d['majority_needed']}票落槌），非常适合吃瓜拱火催票！"
        elif wonder.id not in civ.wonders_built and civ.wonder_progress >= max(1, civ.wonder_target - 2):
            arc = f"【奇观封顶冲刺期】时代奇观【{wonder.name}】仅差最后 {civ.wonder_target - civ.wonder_progress} 步竣工！"
        else:
            arc = f"【平稳发展期】第{era.roman}纪元「{era.name}」稳步扩张中，可按需引导建设、点科技、开中环/边疆迷雾或派驻伟人。"

        idle_players = [f"{p.user_name}(剩{p.ap}AP)" for p in players if p.ap > 0]
        unvoted = []
        if prop is not None:
            unvoted = [p.user_name for p in players if p.user_id not in prop.votes]

        lines = [
            f"=== 银白大史官 · 主持手卡（{civ.name}） ===",
            f"当前幕次：{arc}",
            self.status_text(group_id, user_id, user_name, now=now),
            f"尚有行动力的执政官：{'、'.join(idle_players) if idle_players else '今天大家都已行动完毕'}",
        ]
        if unvoted:
            lines.append(f"当前法案尚未投票的群友：{'、'.join(unvoted)}（投票免 AP，可顺口提醒）")
        if eco.night_owl_name:
            lines.append(f"可调侃的群聊彩蛋：昨晚 {eco.night_owl_name} 熬夜触发了【不眠灯火】科研加成。")
        if eco.top_memes:
            lines.append(f"近期群热梗：{'、'.join(m['term'] for m in eco.top_memes[:2])}（可用于开一场群梗动态议会 action='council', dynamic=True）。")
        if stationed:
            lines.append("在岗伟人可借题发挥：" + "、".join(f"{g.name}@{c}({g.skill_name})" for c, g in stationed.items()))
        if coach.get("tip"):
            lines.append(f"最推荐引导群友做的下一步：{coach['tip']}")
        lines.append(
            "主持风格提醒：不要让群友去死记硬背斜杠指令！直接用月白自然俏皮的口吻讲清现状，给出 2 个简单选项问大家想干嘛，"
            "对方口头答应后你直接调用 civ 工具代劳并附带发图即可。"
        )
        return "\n".join(lines)

    def build_gm_cue(self, outcome: ActionOutcome) -> str:
        """Generate a concise post-action hosting hint appended to MCP tool results for Yuebai."""
        d = outcome.data or {}
        coach = d.get("coach") or {}
        players: list[Player] = d.get("players") or []
        player: Player | None = d.get("player")
        prop: Proposal | None = d.get("open_proposal")
        cues: list[str] = []

        if outcome.tone == "epic" and outcome.ok:
            cues.append("这是一次重大历史里程碑！请用带点仪式感又俏皮的大史官口吻向全群祝贺，并顺势引出下一个时代/阶段的目标。")
        elif not outcome.ok:
            cues.append("操作未成功，请用温和好懂的大白话说明原因，并直接替对方提出最顺手的替代方案（例如帮他采集或换块地）。")
        else:
            if player is not None and player.ap > 0:
                cues.append(f"{player.user_name} 今天还剩 {player.ap} 点 AP，可以自然问他要不要顺手接着推进下一项。")
            else:
                others = [p.user_name for p in players if (player is None or p.user_id != player.user_id) and p.ap > 0]
                if others:
                    cues.append(f"当前执政官今日 AP 已花完，可以顺口 Q 一下还有行动力的 {', '.join(others[:2])} 来接棒。")

        if prop is not None and player is not None and player.user_id not in prop.votes:
            cues.append(f"顺带一提：议会《{prop.title}》正在投票（免 AP），可顺口问对方站 A 还是站 B。")
        elif coach.get("tip"):
            cues.append(f"下一步参考：{coach['tip']}")
        return " ".join(cues)

    def find_director_nudge(self, group_id: str, now: datetime | None = None) -> dict[str, str] | None:
        """Check if this civilization has a genuinely exciting story moment worth Yuebai nudging the group."""
        ts = _now_utc(now)
        today = _local_date(ts)
        with self.store.transaction() as conn:
            civ, tiles, eco, _ = self._ensure_civ_and_tick(conn, group_id, ts)
            if str(civ.extra.get("last_director_nudge_date") or "") == today:
                return None
            players = self.store.list_players(conn, group_id)
            if not players:
                return None

            # 1. Era advancement ready!
            if civ.era < MAX_PHASE1_ERA and not self._advance_requirements_missing(civ, tiles):
                next_era = ERAS[civ.era + 1]
                return {
                    "kind": "era_ready",
                    "headline": f"可以跃迁至第{next_era.roman}纪元【{next_era.name}】啦！",
                    "prompt_hint": f"【{civ.name}】已经攒齐全部条件，随时可以告别当前时代迈入第{next_era.roman}纪元【{next_era.name}】！请用兴奋的大史官口吻喊群友们一起见证晋升（群友只需回复一句话，你就能直接调用 civ(action='advance_era') 完成晋升）。",
                }

            # 2. Council dilemma stalled for >= 4 hours and close to majority
            prop = self.store.get_open_proposal(conn, group_id)
            if prop is not None:
                created = _parse_iso(prop.created_at, ts)
                if (ts - created) >= timedelta(hours=4):
                    av, bv = prop.tally()
                    unvoted = [p.user_name for p in players if p.user_id not in prop.votes]
                    if unvoted:
                        return {
                            "kind": "council_nudge",
                            "headline": f"议会法案《{prop.title}》僵持中",
                            "prompt_hint": f"议会两难法案《{prop.title}》目前 A[{prop.option_a_label}]({av}票) vs B[{prop.option_b_label}]({bv}票)，{', '.join(unvoted[:3])} 还没表态（投票免 AP）。请用月白俏皮拱火的语气随口催一下票，顺便帮他们省事：只要口头说选 A 还是选 B，你直接帮他们投票！",
                        }

            # 3. Wonder almost complete (<= 2 steps remaining)
            wonder = WONDERS[civ.wonder_id]
            rem = civ.wonder_target - civ.wonder_progress
            if wonder.id not in civ.wonders_built and 0 < rem <= 2:
                return {
                    "kind": "wonder_sprint",
                    "headline": f"奇观【{wonder.name}】仅差最后 {rem} 步竣工！",
                    "prompt_hint": f"时代奇观【{wonder.name}】已经建到 {civ.wonder_progress}/{civ.wonder_target}，只差最后 {rem} 步就能封顶落成并解锁史诗壁画！请自然招呼群里还有 AP 的执政官来敲下最后一块基石。",
                }

            return None

    def mark_director_nudged(self, group_id: str, local_date: str) -> None:
        with self.store.transaction() as conn:
            civ = self.store.get_civ(conn, group_id)
            if not civ:
                return
            civ.extra["last_director_nudge_date"] = local_date
            self.store.save_civ(conn, civ)

    def status_text(self, group_id: str, user_id: str, user_name: str, now: datetime | None = None) -> str:
        res = self.overview(group_id, user_id, user_name, now=now)
        d = res.data
        civ: CivState = d["civ"]
        tiles: dict[str, Tile] = d["tiles"]
        players: list[Player] = d["players"]
        prop: Proposal | None = d["open_proposal"]
        eco: EcoSnapshot = d["eco"]
        stationed: dict[str, GreatPerson] = d["stationed"]
        era = ERAS[civ.era]
        wonder = WONDERS[civ.wonder_id]

        built_count = sum(1 for t in tiles.values() if t.building_id and t.building_id != "capital")
        explored_count = sum(1 for t in tiles.values() if t.explored)
        empty_list = [f"{c}({TERRAINS[tiles[c].terrain].short})" for c in ALL_COORDS if tiles[c].explored and not tiles[c].building_id]
        lines = [
            f"【白银纪元 · {civ.name}】第{era.roman}纪元「{era.name}」第 {civ.day} 天",
            f"人口：{civ.population}/{civ.pop_cap}｜民心：{civ.happiness}/100｜已开图：{explored_count}/{len(ALL_COORDS)}｜建筑：{built_count} 座",
            "空地坐标：" + (" ".join(empty_list) if empty_list else "暂无空地"),
            "资源储备与时产："
            + "，".join(
                f"{_res_label(k, civ.era)} {int(civ.resources[k])}/{era.storage_cap[k]} (+{civ.rates[k]:.1f}/h)"
                for k in RESOURCE_KEYS
            ),
            f"时代奇观【{wonder.name}】：进度 {civ.wonder_progress}/{civ.wonder_target}（{wonder.desc}）",
            f"已解锁科技（{len(civ.unlocked_techs)}）："
            + ("、".join(TECH_BY_ID[t].name for t in civ.unlocked_techs if t in TECH_BY_ID) or "暂无"),
        ]
        if eco.buffs:
            lines.append("群聊生态增益：" + "；".join(f"【{b.name}】{b.desc}" for b in eco.buffs))
        if stationed:
            lines.append(
                "在岗历史伟人："
                + "、".join(f"{gp.name}({gp.rarity}@{coord})" for coord, gp in stationed.items())
            )
        missing = self._advance_requirements_missing(civ, tiles)
        if civ.era >= MAX_PHASE1_ERA:
            lines.append("时代进度：已抵达 Phase 1/2 最高纪元【Era III 齿轮与蒸汽】。")
        elif not missing:
            lines.append("时代晋升：条件已全部达成！任一执政官发送 `/文明 晋升` 即可步入下一纪元！")
        else:
            lines.append("距下一时代还差：" + "；".join(missing))

        if prop:
            av, bv = prop.tally()
            lines.append(f"进行中议会：《{prop.title}》A[{prop.option_a_label}]({av}票) vs B[{prop.option_b_label}]({bv}票)")
        if players:
            top = "、".join(f"{p.user_name}({ROLES[p.role].short}, 功勋{p.contribution})" for p in players[:6])
            lines.append(f"执政官：{top}")
        return "\n".join(lines)

    def build_catalog(self, group_id: str, user_id: str, user_name: str, now: datetime | None = None) -> ActionOutcome:
        ts = _now_utc(now)
        with self.store.transaction() as conn:
            civ, tiles, eco, notes = self._ensure_civ_and_tick(conn, group_id, ts)
            player = self._ensure_player(conn, civ, user_id, user_name, ts)
            snap = self._snapshot(conn, civ, tiles, player, eco)
            available = self._available_buildings(civ)
            empty_coords = [c for c in ALL_COORDS if tiles[c].explored and not tiles[c].building_id]
            snap["available_buildings"] = available
            snap["empty_coords"] = empty_coords
            snap["recommended_coords"] = {b.id: self._pick_best_coord(b, tiles, civ.era) for b in available}
            return ActionOutcome(
                ok=True,
                title=f"{civ.name} · 建筑蓝图与奇观",
                summary=f"可用蓝图 {len(available)} 种 · 空闲地块 {len(empty_coords)} 处 · 剩余 AP {player.ap}/{snap['ap_cap']}",
                details=notes,
                view="build",
                data=snap,
            )

    def _available_buildings(self, civ: CivState) -> list[BuildingSpec]:
        out: list[BuildingSpec] = []
        for b in BUILDINGS:
            if b.id == "capital" or b.era > civ.era:
                continue
            if b.req_tech and b.req_tech not in civ.unlocked_techs:
                continue
            out.append(b)
        return out

    def _resolve_building(self, query: str) -> BuildingSpec | None:
        raw = (query or "").strip()
        if not raw:
            return None
        if raw.isdigit():
            return BUILDING_BY_NO.get(int(raw))
        for b in BUILDINGS:
            if b.id == "capital":
                continue
            if raw == b.name or raw == b.id or raw in b.name:
                return b
        return None

    def build(
        self,
        group_id: str,
        user_id: str,
        user_name: str,
        building_query: str,
        coord_raw: str,
        now: datetime | None = None,
    ) -> ActionOutcome:
        ts = _now_utc(now)
        with self.store.transaction() as conn:
            civ, tiles, eco, notes = self._ensure_civ_and_tick(conn, group_id, ts)
            player = self._ensure_player(conn, civ, user_id, user_name, ts)

            spec = self._resolve_building(building_query)
            if spec is None:
                return ActionOutcome(
                    ok=False,
                    title="未找到该建筑蓝图",
                    summary=f"无法识别建筑「{building_query}」，发送 `/建` 查看可建编号。",
                    tone="warn",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )
            if spec.era > civ.era:
                return ActionOutcome(
                    ok=False,
                    title="时代尚未解锁",
                    summary=f"【{spec.name}】属于第{ERAS[spec.era].roman}纪元，当前尚处第{ERAS[civ.era].roman}纪元。",
                    tone="warn",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )
            if spec.req_tech and spec.req_tech not in civ.unlocked_techs:
                req_name = TECH_BY_ID[spec.req_tech].name
                return ActionOutcome(
                    ok=False,
                    title="前置科技未点亮",
                    summary=f"建造【{spec.name}】需先完成科技【{req_name}】，发送 `/研` 查看科技树。",
                    tone="warn",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )

            auto_picked = False
            coord = normalize_coord(coord_raw)
            if not coord_raw.strip() or coord_raw.strip().lower() in ("自动", "auto", "推荐", "随便"):
                coord = self._pick_best_coord(spec, tiles, civ.era)
                auto_picked = bool(coord)
                if not coord:
                    return ActionOutcome(
                        ok=False,
                        title="当前没有空地",
                        summary="已探索区域已全部建满！请先发 `/探 自动` 揭开新迷雾，或 `/建 拆 坐标` 腾地。",
                        tone="warn",
                        data=self._snapshot(conn, civ, tiles, player, eco),
                    )
            if not coord or coord not in tiles:
                return ActionOutcome(
                    ok=False,
                    title="坐标无效",
                    summary=f"坐标「{coord_raw}」不存在。请使用地图坐标（A1~A6 / B1~B12 / D1~D18），或直接发 `/建 {spec.no}` 自动挑最优空地！",
                    tone="warn",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )
            tile = tiles[coord]
            if not tile.explored:
                return ActionOutcome(
                    ok=False,
                    title="该地块仍处迷雾之中",
                    summary=f"请先发送 `/探 {coord}` 派遣开拓队揭开迷雾后再动工。",
                    tone="warn",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )
            if tile.building_id:
                existing = BUILDING_BY_ID[tile.building_id].name
                return ActionOutcome(
                    ok=False,
                    title="地块已被占用",
                    summary=f"{coord} 上已建有【{existing}】（主持：{tile.built_by_name}）。如需腾地可发送 `/建 拆 {coord}`。",
                    tone="warn",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )

            ap_err = self._spend_ap(player, 1)
            if ap_err:
                return ActionOutcome(ok=False, title="行动力不足", summary=ap_err, tone="warn", data=self._snapshot(conn, civ, tiles, player, eco))

            eff_cost = dict(spec.cost)
            if player.role == "architect" and "materials" in eff_cost:
                eff_cost["materials"] = max(1, int(math.floor(eff_cost["materials"] * 0.85)))

            lacking = [
                f"{_res_label(k, civ.era)}缺 {int(math.ceil(v - civ.resources[k]))}"
                for k, v in eff_cost.items()
                if civ.resources[k] < v
            ]
            if lacking:
                player.ap += 1
                return ActionOutcome(
                    ok=False,
                    title="国库资源不足",
                    summary=f"建造【{spec.name}】还需：{'、'.join(lacking)}。可先发 `/文明 采集` 统筹物资。",
                    tone="warn",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )

            for k, v in eff_cost.items():
                civ.resources[k] = round(civ.resources[k] - v, 2)

            extra_notes: list[str] = list(notes)
            today = _local_date(ts)
            if player.role == "steward" and player.daily_first_build_date != today:
                player.daily_first_build_date = today
                rebate = max(3, int(round(sum(eff_cost.values()) * 0.15)))
                cap_w = ERAS[civ.era].storage_cap["wealth"]
                civ.resources["wealth"] = round(min(float(cap_w), civ.resources["wealth"] + rebate), 2)
                extra_notes.append(f"执政财长被动触发：每日首建统筹返还 +{rebate} {_res_label('wealth', civ.era)}")

            tile.building_id = spec.id
            tile.built_by_id = player.user_id
            tile.built_by_name = player.user_name
            self.store.save_tile(conn, tile)

            self._apply_ideology(civ, spec.ideology_shift)
            rates, pop_cap, happy = compute_civilization_metrics(civ, tiles, eco_mods=eco.aggregate_mods())
            civ.rates = rates
            civ.pop_cap = pop_cap
            civ.happiness = happy
            if spec.pop_cap > 0 and civ.population < civ.pop_cap:
                civ.population = min(civ.pop_cap, civ.population + 1)

            player.builds += 1
            player.contribution += 18 + spec.era * 6
            self.store.save_player(conn, player)
            self.store.save_civ(conn, civ)

            _, _, adj_notes = _evaluate_tile_yields(tile, tiles, civ.era)
            if auto_picked:
                extra_notes.insert(0, f"智能选址：已自动为你挑中【{coord} · {TERRAINS[tile.terrain].name}】")
            if adj_notes:
                extra_notes.extend([f"邻接效果：{n}" for n in adj_notes])

            self.store.add_chronicle(
                conn,
                group_id,
                era=civ.era,
                day=civ.day,
                kind="build",
                actor_name=player.user_name,
                title=f"于 {coord} 建成【{spec.name}】",
                detail=f"由{ROLES[player.role].name} {player.user_name} 主持兴建于{TERRAINS[tile.terrain].name}。",
                created_at=_iso(ts),
            )
            snap = self._snapshot(conn, civ, tiles, player, eco)
            return ActionOutcome(
                ok=True,
                title=f"落成！{coord} · {spec.name}",
                summary=f"{player.user_name} 耗费 {format_cost(eff_cost, civ.era)} 在 {coord}（{TERRAINS[tile.terrain].name}）建成【{spec.name}】！",
                details=extra_notes,
                view="overview",
                badge=f"剩余 AP {player.ap}/{snap['ap_cap']}",
                tone="success",
                data=snap,
            )

    def demolish(
        self,
        group_id: str,
        user_id: str,
        user_name: str,
        coord_raw: str,
        now: datetime | None = None,
    ) -> ActionOutcome:
        ts = _now_utc(now)
        with self.store.transaction() as conn:
            civ, tiles, eco, notes = self._ensure_civ_and_tick(conn, group_id, ts)
            player = self._ensure_player(conn, civ, user_id, user_name, ts)
            coord = normalize_coord(coord_raw)
            if not coord or coord not in tiles:
                return ActionOutcome(ok=False, title="坐标无效", summary=f"找不到地块「{coord_raw}」。", tone="warn", data=self._snapshot(conn, civ, tiles, player, eco))
            tile = tiles[coord]
            if not tile.building_id:
                return ActionOutcome(ok=False, title="地块为空", summary=f"{coord} 上当前没有任何建筑。", tone="warn", data=self._snapshot(conn, civ, tiles, player, eco))
            if tile.building_id == "capital":
                return ActionOutcome(ok=False, title="首都不可拆除", summary="文明中心 C0 承载着火种，不可拆除。", tone="warn", data=self._snapshot(conn, civ, tiles, player, eco))

            ap_err = self._spend_ap(player, 1)
            if ap_err:
                return ActionOutcome(ok=False, title="行动力不足", summary=ap_err, tone="warn", data=self._snapshot(conn, civ, tiles, player, eco))

            old_spec = BUILDING_BY_ID[tile.building_id]
            refund = int(round(old_spec.cost.get("materials", 0) * 0.40))
            cap_m = ERAS[civ.era].storage_cap["materials"]
            civ.resources["materials"] = round(min(float(cap_m), civ.resources["materials"] + refund), 2)

            tile.building_id = ""
            tile.built_by_id = ""
            tile.built_by_name = ""
            self.store.save_tile(conn, tile)

            # Recall any Great Person stationed on this demolished tile
            st = _stationed_map(civ)
            if coord in st:
                recalled = st.pop(coord)
                _save_stationed(civ, st)
                notes.append(f"原驻守伟人【{recalled.name}】已自动返回伟人馆待命")

            rates, pop_cap, happy = compute_civilization_metrics(civ, tiles, eco_mods=eco.aggregate_mods())
            civ.rates = rates
            civ.pop_cap = pop_cap
            civ.happiness = happy
            civ.population = min(civ.population, civ.pop_cap)
            self.store.save_civ(conn, civ)
            self.store.save_player(conn, player)

            self.store.add_chronicle(
                conn,
                group_id,
                era=civ.era,
                day=civ.day,
                kind="build",
                actor_name=player.user_name,
                title=f"拆除 {coord} 的【{old_spec.name}】",
                detail=f"回收建材 +{refund}，腾出土地用于新规划。",
                created_at=_iso(ts),
            )
            snap = self._snapshot(conn, civ, tiles, player, eco)
            return ActionOutcome(
                ok=True,
                title=f"已拆除 {coord} · {old_spec.name}",
                summary=f"{player.user_name} 拆除了 {coord} 上的【{old_spec.name}】，回收建材 +{refund}。",
                details=notes,
                view="overview",
                badge=f"剩余 AP {player.ap}/{snap['ap_cap']}",
                tone="info",
                data=snap,
            )

    def build_wonder(self, group_id: str, user_id: str, user_name: str, now: datetime | None = None) -> ActionOutcome:
        ts = _now_utc(now)
        with self.store.transaction() as conn:
            civ, tiles, eco, notes = self._ensure_civ_and_tick(conn, group_id, ts)
            player = self._ensure_player(conn, civ, user_id, user_name, ts)
            wonder = WONDERS[civ.wonder_id]
            if wonder.id in civ.wonders_built or civ.wonder_progress >= civ.wonder_target:
                return ActionOutcome(
                    ok=False,
                    title="本时代奇观已巍然落成",
                    summary=f"【{wonder.name}】已竣工！请检查科技与人口条件后发 `/文明 晋升` 开启下一纪元。",
                    tone="info",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )
            ap_err = self._spend_ap(player, 1)
            if ap_err:
                return ActionOutcome(ok=False, title="行动力不足", summary=ap_err, tone="warn", data=self._snapshot(conn, civ, tiles, player, eco))

            cost = dict(wonder.step_cost)
            if player.role == "architect" and "materials" in cost:
                cost["materials"] = max(1, int(math.floor(cost["materials"] * 0.85)))
            lacking = [
                f"{_res_label(k, civ.era)}缺 {int(math.ceil(v - civ.resources[k]))}"
                for k, v in cost.items()
                if civ.resources[k] < v
            ]
            if lacking:
                player.ap += 1
                return ActionOutcome(
                    ok=False,
                    title="奇观建材不足",
                    summary=f"推进【{wonder.name}】还缺：{'、'.join(lacking)}。",
                    tone="warn",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )

            for k, v in cost.items():
                civ.resources[k] = round(civ.resources[k] - v, 2)

            step_gain = 2 if player.role == "architect" else 1
            civ.wonder_progress = min(civ.wonder_target, civ.wonder_progress + step_gain)
            player.builds += 1
            player.contribution += 28 * step_gain

            completed = False
            if civ.wonder_progress >= civ.wonder_target:
                completed = True
                if wonder.id not in civ.wonders_built:
                    civ.wonders_built.append(wonder.id)
                self._enqueue_mural(
                    civ,
                    f"奇观落成 · {wonder.name}",
                    f"{player.user_name} 主持完成第{ERAS[civ.era].roman}纪元世界奇观【{wonder.name}】",
                    ts,
                )
                self.store.add_chronicle(
                    conn,
                    group_id,
                    era=civ.era,
                    day=civ.day,
                    kind="wonder",
                    actor_name=player.user_name,
                    title=f"世界奇观落成：【{wonder.name}】！",
                    detail=f"{player.user_name} 敲下最后一块基石！{wonder.desc}",
                    created_at=_iso(ts),
                )

            rates, pop_cap, happy = compute_civilization_metrics(civ, tiles, eco_mods=eco.aggregate_mods())
            civ.rates = rates
            civ.pop_cap = pop_cap
            civ.happiness = happy
            self.store.save_civ(conn, civ)
            self.store.save_player(conn, player)
            snap = self._snapshot(conn, civ, tiles, player, eco)

            if completed:
                return ActionOutcome(
                    ok=True,
                    title=f"奇观竣工！{wonder.name}",
                    summary=f"{player.user_name} 完成了第{ERAS[civ.era].roman}纪元奇观【{wonder.name}】！",
                    details=[wonder.desc, "史诗纪念壁画已排期绘制，稍后可发 `/壁画` 鉴赏！", *notes],
                    view="action",
                    badge="世界奇观达成",
                    tone="epic",
                    data=snap,
                )
            return ActionOutcome(
                ok=True,
                title=f"奇观施工 · {wonder.name}",
                summary=f"{player.user_name} 投入 {format_cost(cost, civ.era)}，进度 +{step_gain}（当前 {civ.wonder_progress}/{civ.wonder_target}）。",
                details=[wonder.desc, *notes],
                view="action",
                badge=f"剩余 AP {player.ap}/{snap['ap_cap']}",
                tone="success",
                data=snap,
            )

    def tech_tree(self, group_id: str, user_id: str, user_name: str, now: datetime | None = None) -> ActionOutcome:
        ts = _now_utc(now)
        with self.store.transaction() as conn:
            civ, tiles, eco, notes = self._ensure_civ_and_tick(conn, group_id, ts)
            player = self._ensure_player(conn, civ, user_id, user_name, ts)
            snap = self._snapshot(conn, civ, tiles, player, eco)
            return ActionOutcome(
                ok=True,
                title=f"{civ.name} · 科技演进树",
                summary=f"已点亮 {len(civ.unlocked_techs)}/{len(TECHS)} 项科技 · 可用科研 {int(civ.resources['science'])} · 发送 `/研 编号` 推进",
                details=notes,
                view="tech",
                data=snap,
            )

    def _resolve_tech(self, query: str) -> TechSpec | None:
        raw = (query or "").strip()
        if not raw:
            return None
        if raw.isdigit():
            return TECH_BY_NO.get(int(raw))
        for t in TECHS:
            if raw == t.name or raw == t.id or raw in t.name:
                return t
        return None

    def research(
        self,
        group_id: str,
        user_id: str,
        user_name: str,
        tech_query: str,
        now: datetime | None = None,
    ) -> ActionOutcome:
        ts = _now_utc(now)
        with self.store.transaction() as conn:
            civ, tiles, eco, notes = self._ensure_civ_and_tick(conn, group_id, ts)
            player = self._ensure_player(conn, civ, user_id, user_name, ts)
            spec = self._resolve_tech(tech_query)
            if spec is None:
                return ActionOutcome(
                    ok=False,
                    title="未找到科技项目",
                    summary=f"无法识别科技「{tech_query}」，请发 `/研` 查看科技树编号。",
                    tone="warn",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )
            if spec.id in civ.unlocked_techs:
                return ActionOutcome(
                    ok=False,
                    title="科技已点亮",
                    summary=f"【{spec.name}】早已掌握，无需重复研发。",
                    tone="info",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )
            if spec.era > civ.era:
                return ActionOutcome(
                    ok=False,
                    title="尚未进入该纪元",
                    summary=f"【{spec.name}】属于第{ERAS[spec.era].roman}纪元，需先完成时代晋升。",
                    tone="warn",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )
            missing_pre = [TECH_BY_ID[p].name for p in spec.prereqs if p not in civ.unlocked_techs]
            if missing_pre:
                return ActionOutcome(
                    ok=False,
                    title="前置科技未完成",
                    summary=f"研究【{spec.name}】需先完成：{'、'.join(missing_pre)}。",
                    tone="warn",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )
            ap_err = self._spend_ap(player, 1)
            if ap_err:
                return ActionOutcome(ok=False, title="行动力不足", summary=ap_err, tone="warn", data=self._snapshot(conn, civ, tiles, player, eco))

            current = int(civ.tech_progress.get(spec.id, 0))
            remaining = max(1, spec.cost - current)
            mult = 1.30 if player.role == "scholar" else 1.00

            avail_sci = int(math.floor(civ.resources["science"]))
            needed_pool = max(0, int(math.ceil(remaining / mult)) - 10)
            spent_sci = min(avail_sci, max(0, needed_pool))
            civ.resources["science"] = round(civ.resources["science"] - spent_sci, 2)

            gain = max(10, int(round((10 + spent_sci) * mult)))
            new_prog = min(spec.cost, current + gain)
            civ.tech_progress[spec.id] = new_prog
            player.researches += 1
            player.contribution += 16 + int(gain // 2)

            details: list[str] = list(notes)
            completed = False
            if new_prog >= spec.cost:
                completed = True
                civ.unlocked_techs.append(spec.id)
                civ.tech_progress.pop(spec.id, None)
                if player.role == "scholar":
                    cap_c = ERAS[civ.era].storage_cap["culture"]
                    civ.resources["culture"] = round(min(float(cap_c), civ.resources["culture"] + 15), 2)
                    details.append("首席学者被动触发：科研突破额外赠 +15 文化")
                self.store.add_chronicle(
                    conn,
                    group_id,
                    era=civ.era,
                    day=civ.day,
                    kind="tech",
                    actor_name=player.user_name,
                    title=f"科技突破：【{spec.name}】",
                    detail=f"{spec.unlocks}；{spec.desc}",
                    created_at=_iso(ts),
                )

            rates, pop_cap, happy = compute_civilization_metrics(civ, tiles, eco_mods=eco.aggregate_mods())
            civ.rates = rates
            civ.pop_cap = pop_cap
            civ.happiness = happy
            self.store.save_civ(conn, civ)
            self.store.save_player(conn, player)
            snap = self._snapshot(conn, civ, tiles, player, eco)

            if completed:
                return ActionOutcome(
                    ok=True,
                    title=f"科技突破！{spec.name}",
                    summary=f"{player.user_name} 投入 {spent_sci} 科研点攻克【{spec.name}】！{spec.unlocks}",
                    details=[spec.desc, *details],
                    view="tech",
                    badge=f"剩余 AP {player.ap}/{snap['ap_cap']}",
                    tone="epic",
                    data=snap,
                )
            return ActionOutcome(
                ok=True,
                title=f"研发推进 · {spec.name}",
                summary=f"{player.user_name} 消耗 {spent_sci} 科研点，推进 +{gain}（当前 {new_prog}/{spec.cost}）。",
                details=[spec.unlocks, *details],
                view="tech",
                badge=f"剩余 AP {player.ap}/{snap['ap_cap']}",
                tone="success",
                data=snap,
            )

    def explore(
        self,
        group_id: str,
        user_id: str,
        user_name: str,
        target: str,
        now: datetime | None = None,
    ) -> ActionOutcome:
        ts = _now_utc(now)
        with self.store.transaction() as conn:
            civ, tiles, eco, notes = self._ensure_civ_and_tick(conn, group_id, ts)
            player = self._ensure_player(conn, civ, user_id, user_name, ts)
            raw = (target or "").strip()

            fog_coords = self._explorable_fog_coords(tiles)
            all_fog = [c for c in ALL_COORDS if not tiles[c].explored]
            if not raw:
                if fog_coords:
                    return ActionOutcome(
                        ok=True,
                        title="开拓指南 · 可探索前沿迷雾",
                        summary=f"当前可直接探索 {len(fog_coords)} 处前沿（全图剩 {len(all_fog)} 格迷雾）：{' / '.join(fog_coords[:10])}",
                        details=[
                            f"直接发 `/探 {fog_coords[0]}` 或省事发 `/探 自动` 立即出发（耗 1 AP + 10 粮，开拓家减半）",
                            "边疆外环 D1~D18 探险奖励额外 +35%！也可发 `/探 巡逻` 搜刮补给。",
                        ],
                        view="overview",
                        data=self._snapshot(conn, civ, tiles, player, eco),
                    )
                return ActionOutcome(
                    ok=True,
                    title=f"全图 {len(ALL_COORDS)} 格已尽数探明",
                    summary="所有迷雾皆已散去！可发送 `/探 巡逻` 派遣远征队搜寻遗迹补给。",
                    view="overview",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )

            is_patrol = raw in ("巡逻", "patrol", "搜刮", "远征")
            is_auto = raw.lower() in ("自动", "auto", "随便", "随机")
            if is_auto:
                if fog_coords:
                    coord = fog_coords[0]
                else:
                    is_patrol = True
                    coord = ""
            else:
                coord = "" if is_patrol else normalize_coord(raw)
            if not is_patrol and (not coord or coord not in tiles):
                return ActionOutcome(
                    ok=False,
                    title="未知探索目标",
                    summary=f"找不到坐标「{raw}」。当前可探前沿：{' / '.join(fog_coords[:8]) or '已全部探索（可发 /探 巡逻）'}",
                    tone="warn",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )
            if not is_patrol and tiles[coord].explored:
                return ActionOutcome(
                    ok=False,
                    title="该地块已探明",
                    summary=f"{coord}（{TERRAINS[tiles[coord].terrain].name}）已经探索过了。可探前沿：{' / '.join(fog_coords[:8]) or '无（可发 /探 巡逻）'}",
                    tone="info",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )
            if not is_patrol and coord not in fog_coords:
                return ActionOutcome(
                    ok=False,
                    title="尚需先开拓前线通道",
                    summary=f"边疆地块 {coord} 尚未与已探疆域接壤。请先探索邻近中环（如 `/探 {fog_coords[0]}` 或 `/探 自动`）。",
                    tone="warn",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )

            ap_err = self._spend_ap(player, 1)
            if ap_err:
                return ActionOutcome(ok=False, title="行动力不足", summary=ap_err, tone="warn", data=self._snapshot(conn, civ, tiles, player, eco))

            food_cost = 5 if player.role == "explorer" else 10
            if civ.resources["food"] < food_cost:
                player.ap += 1
                return ActionOutcome(
                    ok=False,
                    title="行军口粮不足",
                    summary=f"本次探索需要 {food_cost} 粮食（当前 {int(civ.resources['food'])}）。可先 `/文明 采集`。",
                    tone="warn",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )
            civ.resources["food"] = round(civ.resources["food"] - food_cost, 2)

            seed_str = f"{group_id}:{coord or 'patrol'}:{player.user_id}:{civ.day}:{player.explores}:{int(ts.timestamp())}"
            rng = random.Random(int.from_bytes(hashlib.sha256(seed_str.encode()).digest()[:8], "big"))

            if is_patrol:
                terrain = rng.choice(["forest", "river", "mountain", "ruins", "plains"])
                enc = rng.choice(EXPLORE_ENCOUNTERS[terrain])
                scale = (0.75 + 0.25 * civ.era) * (1.30 if player.role == "explorer" else 1.0)
                heading = f"巡逻奇遇 · {enc['title']}"
            else:
                tile = tiles[coord]
                tile.explored = True
                tile.explored_by_name = player.user_name
                self.store.save_tile(conn, tile)
                terrain = tile.terrain
                enc = rng.choice(EXPLORE_ENCOUNTERS.get(terrain, EXPLORE_ENCOUNTERS["plains"]))
                frontier_mult = 1.35 if COORD_RING.get(coord, 2) >= 3 else 1.0
                scale = (1.0 + 0.30 * (civ.era - 1)) * (1.30 if player.role == "explorer" else 1.0) * frontier_mult
                tag = "【边疆远征 +35%】" if frontier_mult > 1.0 else ""
                heading = f"开图 {coord}（{TERRAINS[terrain].name}）{tag}· {enc['title']}"

            caps = ERAS[civ.era].storage_cap
            gained_parts: list[str] = []
            for rk, rv in (enc.get("rewards") or {}).items():
                amt = int(round(rv * scale))
                civ.resources[rk] = round(min(float(caps[rk]), civ.resources[rk] + amt), 2)
                gained_parts.append(f"{_res_label(rk, civ.era)} +{amt}")

            if "starlight_library" in civ.wonders_built and terrain == "ruins":
                bonus_sci = 15
                civ.resources["science"] = round(min(float(caps["science"]), civ.resources["science"] + bonus_sci), 2)
                gained_parts.append(f"图书馆遗迹加成 科研 +{bonus_sci}")

            self._apply_ideology(civ, enc.get("ideology") or {})
            player.explores += 1
            player.contribution += 20 if not is_patrol else 12
            self.store.save_player(conn, player)
            self.store.save_civ(conn, civ)

            if not is_patrol:
                self.store.add_chronicle(
                    conn,
                    group_id,
                    era=civ.era,
                    day=civ.day,
                    kind="explore",
                    actor_name=player.user_name,
                    title=f"探明荒野 {coord}（{TERRAINS[terrain].name}）",
                    detail=f"遭遇「{enc['title']}」，收获 {' / '.join(gained_parts)}。",
                    created_at=_iso(ts),
                )
            snap = self._snapshot(conn, civ, tiles, player, eco)
            return ActionOutcome(
                ok=True,
                title=heading,
                summary=f"{enc['story']}",
                details=[f"探险收获：{' / '.join(gained_parts)}", f"消耗口粮：{food_cost}", *notes],
                view="action" if is_patrol else "overview",
                badge=f"剩余 AP {player.ap}/{snap['ap_cap']}",
                tone="success",
                data=snap,
            )

    def gather(self, group_id: str, user_id: str, user_name: str, now: datetime | None = None) -> ActionOutcome:
        ts = _now_utc(now)
        with self.store.transaction() as conn:
            civ, tiles, eco, notes = self._ensure_civ_and_tick(conn, group_id, ts)
            player = self._ensure_player(conn, civ, user_id, user_name, ts)
            ap_err = self._spend_ap(player, 1)
            if ap_err:
                return ActionOutcome(ok=False, title="行动力不足", summary=ap_err, tone="warn", data=self._snapshot(conn, civ, tiles, player, eco))

            mult = (1.35 if player.role == "steward" else 1.0) * (1.0 + 0.45 * (civ.era - 1))
            gains = {
                "food": int(round(18 * mult)),
                "materials": int(round(20 * mult)),
                "wealth": int(round(12 * mult)),
            }
            caps = ERAS[civ.era].storage_cap
            for k, v in gains.items():
                civ.resources[k] = round(min(float(caps[k]), civ.resources[k] + v), 2)

            player.contribution += 10
            self.store.save_civ(conn, civ)
            self.store.save_player(conn, player)
            snap = self._snapshot(conn, civ, tiles, player, eco)
            got = " / ".join(f"{_res_label(k, civ.era)} +{v}" for k, v in gains.items())
            return ActionOutcome(
                ok=True,
                title="物资统筹完成",
                summary=f"{ROLES[player.role].name} {player.user_name} 组织了一次全城采集统筹！",
                details=[f"入库物资：{got}", *notes],
                view="action",
                badge=f"剩余 AP {player.ap}/{snap['ap_cap']}",
                tone="success",
                data=snap,
            )

    def set_role(
        self,
        group_id: str,
        user_id: str,
        user_name: str,
        role_query: str,
        now: datetime | None = None,
    ) -> ActionOutcome:
        ts = _now_utc(now)
        with self.store.transaction() as conn:
            civ, tiles, eco, _ = self._ensure_civ_and_tick(conn, group_id, ts)
            player = self._ensure_player(conn, civ, user_id, user_name, ts)
            if not role_query.strip():
                lines = [f"• {r.name}（`/文明 职业 {r.short}`）：{r.desc}" for r in ROLES.values()]
                return ActionOutcome(
                    ok=True,
                    title=f"执政官专精 · 当前：{ROLES[player.role].name}",
                    summary="发送 `/文明 职业 工匠/学者/开拓/财长` 即可切换专精（冷却 24 小时）。",
                    details=lines,
                    view="action",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )
            spec = resolve_role(role_query)
            if spec is None:
                return ActionOutcome(
                    ok=False,
                    title="未知职业",
                    summary="可选执政官专精：工匠 / 学者 / 开拓 / 财长。",
                    tone="warn",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )
            if player.role == spec.id:
                return ActionOutcome(
                    ok=True,
                    title=f"已是{spec.name}",
                    summary=f"你当前已担任【{spec.name}】：{spec.desc}",
                    tone="info",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )
            if player.role_changed_at:
                last_change = _parse_iso(player.role_changed_at, ts - timedelta(days=2))
                if (ts - last_change) < timedelta(hours=24):
                    left_h = max(1, int(math.ceil((timedelta(hours=24) - (ts - last_change)).total_seconds() / 3600)))
                    return ActionOutcome(
                        ok=False,
                        title="专精切换冷却中",
                        summary=f"执政官专精每 24 小时可调整一次，约 {left_h} 小时后可再切换。",
                        tone="warn",
                        data=self._snapshot(conn, civ, tiles, player, eco),
                    )
            player.role = spec.id
            player.role_changed_at = _iso(ts)
            self.store.save_player(conn, player)
            return ActionOutcome(
                ok=True,
                title=f"就任【{spec.name}】",
                summary=f"{player.user_name} 已转任文明【{spec.name}】！",
                details=[f"专属被动：{spec.desc}"],
                view="action",
                tone="success",
                data=self._snapshot(conn, civ, tiles, player, eco),
            )

    def rename_civ(
        self,
        group_id: str,
        user_id: str,
        user_name: str,
        new_name: str,
        now: datetime | None = None,
    ) -> ActionOutcome:
        ts = _now_utc(now)
        cleaned = (new_name or "").strip()
        if len(cleaned) < 2 or len(cleaned) > 16:
            return ActionOutcome(ok=False, title="国号长度不合规", summary="文明名称需为 2~16 个字，例如：`/文明 改名 白银猫猫共和国`。", tone="warn")
        with self.store.transaction() as conn:
            civ, tiles, eco, _ = self._ensure_civ_and_tick(conn, group_id, ts)
            player = self._ensure_player(conn, civ, user_id, user_name, ts)
            old_name = civ.name
            civ.name = cleaned
            self.store.save_civ(conn, civ)
            self.store.add_chronicle(
                conn,
                group_id,
                era=civ.era,
                day=civ.day,
                kind="rename",
                actor_name=player.user_name,
                title=f"颁布新国号：【{cleaned}】",
                detail=f"{player.user_name} 正式将文明由「{old_name}」更名为「{cleaned}」。",
                created_at=_iso(ts),
            )
            return ActionOutcome(
                ok=True,
                title=f"国号确立：{cleaned}",
                summary=f"自今日起，「{old_name}」正式更名为【{cleaned}】并载入史册！",
                view="overview",
                tone="epic",
                data=self._snapshot(conn, civ, tiles, player, eco),
            )

    def council(
        self,
        group_id: str,
        user_id: str,
        user_name: str,
        *,
        dynamic_dilemma: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> ActionOutcome:
        ts = _now_utc(now)
        with self.store.transaction() as conn:
            civ, tiles, eco, notes = self._ensure_civ_and_tick(conn, group_id, ts)
            player = self._ensure_player(conn, civ, user_id, user_name, ts)
            prop = self.store.get_open_proposal(conn, group_id)
            if prop is None and dynamic_dilemma is not None:
                prop = Proposal(
                    proposal_id=f"ai-{uuid.uuid4().hex[:10]}",
                    group_id=group_id,
                    kind="dynamic",
                    code=str(dynamic_dilemma.get("code") or f"ai_{uuid.uuid4().hex[:6]}"),
                    title=str(dynamic_dilemma["title"]),
                    description=str(dynamic_dilemma["description"]),
                    option_a_label=str(dynamic_dilemma["option_a_label"]),
                    option_a_desc=str(dynamic_dilemma["option_a_desc"]),
                    option_a_effect=dict(dynamic_dilemma.get("option_a_effect") or {}),
                    option_b_label=str(dynamic_dilemma["option_b_label"]),
                    option_b_desc=str(dynamic_dilemma["option_b_desc"]),
                    option_b_effect=dict(dynamic_dilemma.get("option_b_effect") or {}),
                    proposer_id="ai",
                    proposer_name="月白史官 · 群梗特案",
                    status="open",
                    votes={},
                    created_at=_iso(ts),
                    expires_at=_iso(ts + timedelta(hours=24)),
                )
                self.store.save_proposal(conn, prop)
                notes.append("月白结合近期群聊风向起草了本群限定两难特案！发送 `/投 A` 或 `/投 B` 表决。")
            elif prop is None:
                used = self.store.list_used_dilemma_codes(conn, group_id)
                candidates = [d for d in DILEMMAS if d.min_era <= civ.era and d.code not in used]
                if candidates:
                    chosen = candidates[0]
                    prop = Proposal(
                        proposal_id=f"p-{uuid.uuid4().hex[:10]}",
                        group_id=group_id,
                        kind="dilemma",
                        code=chosen.code,
                        title=chosen.title,
                        description=chosen.description,
                        option_a_label=chosen.option_a_label,
                        option_a_desc=chosen.option_a_desc,
                        option_a_effect=chosen.option_a_effect,
                        option_b_label=chosen.option_b_label,
                        option_b_desc=chosen.option_b_desc,
                        option_b_effect=chosen.option_b_effect,
                        proposer_id="system",
                        proposer_name="月白史官",
                        status="open",
                        votes={},
                        created_at=_iso(ts),
                        expires_at=_iso(ts + timedelta(hours=24)),
                    )
                    self.store.save_proposal(conn, prop)
                    notes.append("议会已呈递新的时代两难议题，发送 `/投 A` 或 `/投 B` 参与表决（不耗 AP）！")
            snap = self._snapshot(conn, civ, tiles, player, eco)
            if prop is None:
                return ActionOutcome(
                    ok=True,
                    title="议会休会中",
                    summary="当前时代的官方议题已全部表决完毕！可发送 `/提案 标题 | 选项A | 选项B` 发起群友自定义公投，或 `/议会 动态` 让月白现场起草群梗法案。",
                    details=notes,
                    view="council",
                    data=snap,
                )
            return ActionOutcome(
                ok=True,
                title=f"文明议会 · 《{prop.title}》",
                summary=f"发送 `/投 A` 或 `/投 B` 参与表决（过 {snap['majority_needed']} 票即刻落槌，不耗 AP）。",
                details=notes,
                view="council",
                data=snap,
            )

    def has_open_proposal(self, group_id: str, now: datetime | None = None) -> bool:
        ts = _now_utc(now)
        with self.store.transaction() as conn:
            self._ensure_civ_and_tick(conn, group_id, ts)
            return self.store.get_open_proposal(conn, group_id) is not None

    def propose_custom(
        self,
        group_id: str,
        user_id: str,
        user_name: str,
        title: str,
        opt_a: str,
        opt_b: str,
        now: datetime | None = None,
    ) -> ActionOutcome:
        ts = _now_utc(now)
        t = (title or "").strip()[:28]
        a = (opt_a or "").strip()[:24]
        b = (opt_b or "").strip()[:24]
        if not t or not a or not b:
            return ActionOutcome(
                ok=False,
                title="提案格式有误",
                summary="用法：`/提案 议题标题 | 选项A | 选项B`（用 `|` 分隔三段）。",
                tone="warn",
            )
        with self.store.transaction() as conn:
            civ, tiles, eco, _ = self._ensure_civ_and_tick(conn, group_id, ts)
            player = self._ensure_player(conn, civ, user_id, user_name, ts)
            existing = self.store.get_open_proposal(conn, group_id)
            if existing is not None:
                return ActionOutcome(
                    ok=False,
                    title="当前已有待决法案",
                    summary=f"请先对《{existing.title}》完成投票（`/投 A` 或 `/投 B`）再发起新提案。",
                    tone="warn",
                    view="council",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )
            ap_err = self._spend_ap(player, 1)
            if ap_err:
                return ActionOutcome(ok=False, title="行动力不足", summary=ap_err, tone="warn", data=self._snapshot(conn, civ, tiles, player, eco))

            prop = Proposal(
                proposal_id=f"c-{uuid.uuid4().hex[:10]}",
                group_id=group_id,
                kind="custom",
                code=f"custom_{uuid.uuid4().hex[:6]}",
                title=t,
                description=f"由执政官 {player.user_name} 发起的群友全民公投！通过后永久载入《白银编年史》，并激发全城 +15 文化与抽象思潮。",
                option_a_label=a,
                option_a_desc="通过后铭刻正史，全城文化 +15、民心 +2（自由+4，抽象+5）",
                option_a_effect={
                    "instant": {"culture": 15},
                    "mods": {"happiness_flat": 2.0},
                    "ideology": {"order_freedom": 4, "serious_meme": 5},
                },
                option_b_label=b,
                option_b_desc="通过后铭刻正史，全城文化 +15、民心 +2（自由+4，抽象+5）",
                option_b_effect={
                    "instant": {"culture": 15},
                    "mods": {"happiness_flat": 2.0},
                    "ideology": {"order_freedom": 4, "serious_meme": 5},
                },
                proposer_id=player.user_id,
                proposer_name=player.user_name,
                status="open",
                votes={player.user_id: {"choice": "A", "name": player.user_name}},
                created_at=_iso(ts),
                expires_at=_iso(ts + timedelta(hours=24)),
            )
            player.contribution += 12
            self.store.save_player(conn, player)
            self.store.save_proposal(conn, prop)
            snap = self._snapshot(conn, civ, tiles, player, eco)
            return ActionOutcome(
                ok=True,
                title=f"新提案受理：《{t}》",
                summary=f"{player.user_name} 发起了全民公投并默认赞成 A！各位执政官请发送 `/投 A` 或 `/投 B`。",
                view="council",
                badge=f"剩余 AP {player.ap}/{snap['ap_cap']}",
                tone="success",
                data=snap,
            )

    def vote(
        self,
        group_id: str,
        user_id: str,
        user_name: str,
        choice_raw: str,
        now: datetime | None = None,
    ) -> ActionOutcome:
        ts = _now_utc(now)
        c = (choice_raw or "").strip().upper()
        if c in ("1", "赞成", "支持"):
            c = "A"
        elif c in ("2", "反对"):
            c = "B"
        if c not in ("A", "B"):
            return ActionOutcome(ok=False, title="投票选项无效", summary="请发送 `/投 A` 或 `/投 B`。", tone="warn")

        with self.store.transaction() as conn:
            civ, tiles, eco, notes = self._ensure_civ_and_tick(conn, group_id, ts)
            player = self._ensure_player(conn, civ, user_id, user_name, ts)
            prop = self.store.get_open_proposal(conn, group_id)
            if prop is None:
                return ActionOutcome(
                    ok=False,
                    title="当前没有进行中的投票",
                    summary="发送 `/议会` 开启新时代两难法案，或 `/提案 标题 | A | B` 发起公投。",
                    tone="info",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )

            first_time = player.user_id not in prop.votes
            prop.votes[player.user_id] = {"choice": c, "name": player.user_name}
            if first_time:
                player.votes += 1
                player.contribution += 8
                self.store.save_player(conn, player)
            self.store.save_proposal(conn, prop)

            players = self.store.list_players(conn, group_id)
            majority = max(1, len(players) // 2 + 1)
            av, bv = prop.tally()

            if av >= majority or bv >= majority:
                msg = self._resolve_proposal(conn, civ, prop, ts, expired=False)
                rates, pop_cap, happy = compute_civilization_metrics(civ, tiles, eco_mods=eco.aggregate_mods())
                civ.rates = rates
                civ.pop_cap = pop_cap
                civ.happiness = happy
                self.store.save_civ(conn, civ)
                snap = self._snapshot(conn, civ, tiles, player, eco)
                snap["resolved_proposal"] = prop
                return ActionOutcome(
                    ok=True,
                    title=f"法案落槌！《{prop.title}》",
                    summary=msg,
                    details=[f"执政官 {player.user_name} 投下决定性一票（选项 {c}）！", *notes],
                    view="action",
                    badge="议会正式生效",
                    tone="epic",
                    data=snap,
                )

            snap = self._snapshot(conn, civ, tiles, player, eco)
            chosen_label = prop.option_a_label if c == "A" else prop.option_b_label
            return ActionOutcome(
                ok=True,
                title=f"已投票：{c} · {chosen_label}",
                summary=f"{player.user_name} 投票支持【{chosen_label}】（当前 A:{av} 票 vs B:{bv} 票，满 {majority} 票即落槌）。",
                details=notes,
                view="council",
                tone="success",
                data=snap,
            )

    def _advance_requirements_missing(self, civ: CivState, tiles: dict[str, Tile]) -> list[str]:
        era = ERAS[civ.era]
        missing: list[str] = []
        for tid in era.advance_techs:
            if tid not in civ.unlocked_techs:
                missing.append(f"科技【{TECH_BY_ID[tid].name}】")
        wonder = WONDERS[era.wonder_id]
        if wonder.id not in civ.wonders_built:
            missing.append(f"奇观【{wonder.name}】({civ.wonder_progress}/{civ.wonder_target})")
        if civ.population < era.advance_min_pop:
            missing.append(f"人口 {civ.population}/{era.advance_min_pop}")
        built = sum(1 for t in tiles.values() if t.building_id and t.building_id != "capital")
        if built < era.advance_min_buildings:
            missing.append(f"建筑数量 {built}/{era.advance_min_buildings}")
        return missing

    def advance_era(self, group_id: str, user_id: str, user_name: str, now: datetime | None = None) -> ActionOutcome:
        ts = _now_utc(now)
        with self.store.transaction() as conn:
            civ, tiles, eco, notes = self._ensure_civ_and_tick(conn, group_id, ts)
            player = self._ensure_player(conn, civ, user_id, user_name, ts)
            if civ.era >= MAX_PHASE1_ERA:
                return ActionOutcome(
                    ok=False,
                    title="已达当前版本最高纪元",
                    summary="【Era III 齿轮与蒸汽】是当前终章！赛博与星际纪元将在 Phase 3 开放，现在可继续冲刺奇观与全科技。",
                    tone="info",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )
            missing = self._advance_requirements_missing(civ, tiles)
            if missing:
                return ActionOutcome(
                    ok=False,
                    title="尚未满足时代晋升条件",
                    summary="晋升下一纪元还需完成：" + "、".join(missing),
                    tone="warn",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )

            old_era = ERAS[civ.era]
            civ.era += 1
            new_era = ERAS[civ.era]
            civ.wonder_id = new_era.wonder_id
            civ.wonder_progress = 0
            civ.wonder_target = WONDERS[new_era.wonder_id].target_steps
            caps = new_era.storage_cap
            for k, gift in (("food", 40), ("materials", 50), ("science", 30), ("culture", 30), ("wealth", 45)):
                civ.resources[k] = round(min(float(caps[k]), civ.resources[k] + gift), 2)

            self._enqueue_mural(
                civ,
                f"纪元跃迁 · 第{new_era.roman}纪元【{new_era.name}】",
                f"在 {player.user_name} 的见证下，{civ.name}告别「{old_era.name}」，步入「{new_era.name}」",
                ts,
            )

            rates, pop_cap, happy = compute_civilization_metrics(civ, tiles, eco_mods=eco.aggregate_mods())
            civ.rates = rates
            civ.pop_cap = pop_cap
            civ.happiness = happy
            player.contribution += 50
            self.store.save_player(conn, player)
            self.store.save_civ(conn, civ)

            self.store.add_chronicle(
                conn,
                group_id,
                era=civ.era,
                day=civ.day,
                kind="era_up",
                actor_name=player.user_name,
                title=f"纪元跃迁！步入第{new_era.roman}纪元【{new_era.name}】",
                detail=f"告别「{old_era.name}」，{civ.name} 正式迈入「{new_era.name}」：{new_era.subtitle}",
                created_at=_iso(ts),
            )
            snap = self._snapshot(conn, civ, tiles, player, eco)
            return ActionOutcome(
                ok=True,
                title=f"纪元跃迁 · 第{new_era.roman}纪元【{new_era.name}】！",
                summary=f"在 {player.user_name} 的见证下，{civ.name} 迈入新时代！仓储扩容并解锁全新科技、建筑与世界奇观。",
                details=[new_era.subtitle, f"新时代奇观已立项：【{WONDERS[new_era.wonder_id].name}】；史诗壁画已排期绘制！", *notes],
                view="overview",
                badge=f"ERA {new_era.roman}",
                tone="epic",
                data=snap,
            )

    def quick_play(self, group_id: str, user_id: str, user_name: str, now: datetime | None = None) -> ActionOutcome:
        """One-click beginner-friendly action (`/开干` / `/下一步`): executes the smartest next step."""
        ts = _now_utc(now)
        ov = self.overview(group_id, user_id, user_name, now=ts)
        coach = ov.data.get("coach") or {}
        kind = coach.get("kind")
        if kind == "advance_era":
            return self.advance_era(group_id, user_id, user_name, now=ts)
        if kind == "vote_hint":
            return self.council(group_id, user_id, user_name, now=ts)
        if kind == "rest":
            return ActionOutcome(
                ok=True,
                title="今日行动力已用完",
                summary=coach.get("tip") or "明天 00:00 将自动恢复 +3 AP，可发 `/公报` 或 `/史书` 逛逛！",
                view="overview",
                data=ov.data,
            )
        if kind == "build":
            return self.build(group_id, user_id, user_name, str(coach.get("building", "")), str(coach.get("coord", "")), now=ts)
        if kind == "research":
            return self.research(group_id, user_id, user_name, str(coach.get("tech", "")), now=ts)
        if kind == "explore":
            return self.explore(group_id, user_id, user_name, str(coach.get("target", "自动")), now=ts)
        if kind == "wonder":
            return self.build_wonder(group_id, user_id, user_name, now=ts)
        return self.gather(group_id, user_id, user_name, now=ts)

    def research_auto(self, group_id: str, user_id: str, user_name: str, now: datetime | None = None) -> ActionOutcome:
        ts = _now_utc(now)
        ov = self.overview(group_id, user_id, user_name, now=ts)
        civ: CivState = ov.data["civ"]
        researchable = [
            t for t in TECHS
            if t.id not in civ.unlocked_techs
            and t.era <= civ.era
            and all(p in civ.unlocked_techs for p in t.prereqs)
        ]
        if not researchable:
            return ActionOutcome(ok=False, title="当前时代科技已全数点亮", summary="请筹备时代奇观与人口后发送 `/文明 晋升`！", tone="info", data=ov.data)
        researchable.sort(key=lambda t: (t.cost - int(civ.tech_progress.get(t.id, 0)), t.no))
        return self.research(group_id, user_id, user_name, str(researchable[0].no), now=ts)

    def chronicle(self, group_id: str, user_id: str, user_name: str, now: datetime | None = None) -> ActionOutcome:
        ts = _now_utc(now)
        with self.store.transaction() as conn:
            civ, tiles, eco, notes = self._ensure_civ_and_tick(conn, group_id, ts)
            player = self._ensure_player(conn, civ, user_id, user_name, ts)
            snap = self._snapshot(conn, civ, tiles, player, eco)
            return ActionOutcome(
                ok=True,
                title=f"《{civ.name} · 白银编年史》",
                summary=f"收录史料 {len(snap['chronicles'])} 条 · 开国执政官 {len(snap['players'])} 位",
                details=notes,
                view="chronicle",
                data=snap,
            )

    # --- Phase 2: Great People (gacha.db + Native Geniuses) ---

    def _combined_candidates(self, civ: CivState, player: Player) -> list[GreatPerson]:
        stationed_ids = {gp.person_id for gp in _stationed_map(civ).values()}
        gacha_list = load_gacha_candidates(self.gacha_db_path, civ.group_id, player.user_id, player.user_name)
        native_list = _native_roster(civ)
        combined: list[GreatPerson] = []
        seen: set[str] = set()
        for gp in (*gacha_list, *native_list):
            if gp.person_id in seen or gp.person_id in stationed_ids:
                continue
            seen.add(gp.person_id)
            combined.append(gp)
        return combined

    def great_people_view(self, group_id: str, user_id: str, user_name: str, now: datetime | None = None) -> ActionOutcome:
        ts = _now_utc(now)
        with self.store.transaction() as conn:
            civ, tiles, eco, notes = self._ensure_civ_and_tick(conn, group_id, ts)
            player = self._ensure_player(conn, civ, user_id, user_name, ts)
            snap = self._snapshot(conn, civ, tiles, player, eco)
            candidates = self._combined_candidates(civ, player)
            snap["gp_candidates"] = candidates
            snap["gp_slot_limit"] = slot_limit_for_era(civ.era)
            built_coords = [c for c in ALL_COORDS if tiles[c].building_id]
            snap["gp_built_coords"] = built_coords
            return ActionOutcome(
                ok=True,
                title=f"{civ.name} · 历史伟人馆",
                summary=f"已派驻 {len(snap['stationed'])}/{snap['gp_slot_limit']} 位 · 待命贤才 {len(candidates)} 位",
                details=notes,
                view="great_people",
                data=snap,
            )

    def recruit_genius(self, group_id: str, user_id: str, user_name: str, now: datetime | None = None) -> ActionOutcome:
        ts = _now_utc(now)
        with self.store.transaction() as conn:
            civ, tiles, eco, notes = self._ensure_civ_and_tick(conn, group_id, ts)
            player = self._ensure_player(conn, civ, user_id, user_name, ts)
            roster = _native_roster(civ)
            if len(roster) >= 10:
                return ActionOutcome(
                    ok=False,
                    title="本土贤才馆已满",
                    summary="文明已汇聚 10 位本土天才，可直接发 `/伟人 派驻 编号 坐标` 任命上岗。",
                    tone="info",
                    view="great_people",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )
            ap_err = self._spend_ap(player, 1)
            if ap_err:
                return ActionOutcome(ok=False, title="行动力不足", summary=ap_err, tone="warn", data=self._snapshot(conn, civ, tiles, player, eco))
            cult_cost = 12
            if civ.resources["culture"] < cult_cost:
                player.ap += 1
                return ActionOutcome(
                    ok=False,
                    title="文化积淀不足",
                    summary=f"招募文明本土天才需要 {cult_cost} 文化（当前 {int(civ.resources['culture'])}）。",
                    tone="warn",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )
            civ.resources["culture"] = round(civ.resources["culture"] - cult_cost, 2)
            existing_ids = {g.person_id for g in roster} | {g.person_id for g in _stationed_map(civ).values()}
            gp = recruit_native_genius(
                group_id,
                civ.era,
                player.user_id,
                player.user_name,
                existing_ids,
                f"{civ.day}:{len(roster)}:{player.user_id}:{int(ts.timestamp())}",
            )
            roster.append(gp)
            _save_native_roster(civ, roster)
            player.contribution += 14
            self.store.save_civ(conn, civ)
            self.store.save_player(conn, player)
            self.store.add_chronicle(
                conn,
                group_id,
                era=civ.era,
                day=civ.day,
                kind="great_person",
                actor_name=player.user_name,
                title=f"礼聘本土伟人：【{gp.name}】({gp.rarity})",
                detail=f"{gp.title}「{gp.name}」加入文明——{gp.quote}",
                created_at=_iso(ts),
            )
            snap = self._snapshot(conn, civ, tiles, player, eco)
            snap["gp_candidates"] = self._combined_candidates(civ, player)
            snap["gp_slot_limit"] = slot_limit_for_era(civ.era)
            snap["gp_built_coords"] = [c for c in ALL_COORDS if tiles[c].building_id]
            return ActionOutcome(
                ok=True,
                title=f"贤才来投！{gp.rarity} · {gp.name}",
                summary=f"{gp.title}【{gp.name}】（特技：{gp.skill_name}）已入驻伟人馆！发送 `/伟人 派驻 {gp.name} 坐标` 即可上岗。",
                details=[f"名言：「{gp.quote}」", *notes],
                view="great_people",
                badge=f"剩余 AP {player.ap}/{snap['ap_cap']}",
                tone="epic" if gp.rarity in ("SSR", "UR") else "success",
                data=snap,
            )

    def station_great_person(
        self,
        group_id: str,
        user_id: str,
        user_name: str,
        query: str,
        coord_raw: str,
        now: datetime | None = None,
    ) -> ActionOutcome:
        ts = _now_utc(now)
        with self.store.transaction() as conn:
            civ, tiles, eco, notes = self._ensure_civ_and_tick(conn, group_id, ts)
            player = self._ensure_player(conn, civ, user_id, user_name, ts)
            coord = normalize_coord(coord_raw)
            if not coord or coord not in tiles or not tiles[coord].building_id:
                return ActionOutcome(
                    ok=False,
                    title="派驻坐标无效",
                    summary=f"地块「{coord_raw}」上尚未建成建筑。请先 `/建` 设施或派驻至首都 C0。",
                    tone="warn",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )
            candidates = self._combined_candidates(civ, player)
            q = (query or "").strip()
            chosen: GreatPerson | None = None
            if q.isdigit():
                idx = int(q) - 1
                if 0 <= idx < len(candidates):
                    chosen = candidates[idx]
            else:
                for gp in candidates:
                    if q == gp.name or q in gp.name or q in gp.title:
                        chosen = gp
                        break
            if chosen is None:
                return ActionOutcome(
                    ok=False,
                    title="未找到待命伟人",
                    summary=f"找不到编号或名字为「{query}」的待命伟人。发 `/伟人` 查看清单，或 `/伟人 招募` 礼聘天才。",
                    tone="warn",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )

            st = _stationed_map(civ)
            limit = slot_limit_for_era(civ.era)
            if coord not in st and len(st) >= limit:
                return ActionOutcome(
                    ok=False,
                    title="伟人派驻席位已满",
                    summary=f"第{ERAS[civ.era].roman}纪元最多同时派驻 {limit} 位伟人。请先 `/伟人 撤回 <坐标>` 腾出席位或晋升纪元。",
                    tone="warn",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )

            chosen.stationed_coord = coord
            st[coord] = chosen
            _save_stationed(civ, st)
            rates, pop_cap, happy = compute_civilization_metrics(civ, tiles, eco_mods=eco.aggregate_mods())
            civ.rates = rates
            civ.pop_cap = pop_cap
            civ.happiness = happy
            player.contribution += 10
            self.store.save_civ(conn, civ)
            self.store.save_player(conn, player)

            bname = ERAS[civ.era].capital_name if tiles[coord].building_id == "capital" else BUILDING_BY_ID[tiles[coord].building_id].name
            pct = int(chosen.bonus()["tile_pct"] * 100)
            src_lbl = "群友图鉴卡" if chosen.source == "gacha" else "本土天才"
            self.store.add_chronicle(
                conn,
                group_id,
                era=civ.era,
                day=civ.day,
                kind="great_person",
                actor_name=player.user_name,
                title=f"任命【{chosen.name}】驻守 {coord}（{bname}）",
                detail=f"{src_lbl} {chosen.rarity}「{chosen.name}」施展【{chosen.skill_name}】，该设施产出 +{pct}%！",
                created_at=_iso(ts),
            )
            snap = self._snapshot(conn, civ, tiles, player, eco)
            snap["gp_candidates"] = self._combined_candidates(civ, player)
            snap["gp_slot_limit"] = limit
            snap["gp_built_coords"] = [c for c in ALL_COORDS if tiles[c].building_id]
            return ActionOutcome(
                ok=True,
                title=f"派驻成功 · {chosen.name} → {coord}",
                summary=f"{chosen.rarity} 伟人【{chosen.name}】已入驻 {coord}（{bname}），设施产出 +{pct}%！",
                details=notes,
                view="great_people",
                tone="success",
                data=snap,
            )

    def recall_great_person(
        self,
        group_id: str,
        user_id: str,
        user_name: str,
        coord_raw: str,
        now: datetime | None = None,
    ) -> ActionOutcome:
        ts = _now_utc(now)
        with self.store.transaction() as conn:
            civ, tiles, eco, _ = self._ensure_civ_and_tick(conn, group_id, ts)
            player = self._ensure_player(conn, civ, user_id, user_name, ts)
            coord = normalize_coord(coord_raw)
            st = _stationed_map(civ)
            if not coord or coord not in st:
                return ActionOutcome(
                    ok=False,
                    title="该地块无驻守伟人",
                    summary=f"地块「{coord_raw}」当前没有派驻中的伟人。",
                    tone="info",
                    data=self._snapshot(conn, civ, tiles, player, eco),
                )
            removed = st.pop(coord)
            _save_stationed(civ, st)
            rates, pop_cap, happy = compute_civilization_metrics(civ, tiles, eco_mods=eco.aggregate_mods())
            civ.rates = rates
            civ.pop_cap = pop_cap
            civ.happiness = happy
            self.store.save_civ(conn, civ)
            snap = self._snapshot(conn, civ, tiles, player, eco)
            snap["gp_candidates"] = self._combined_candidates(civ, player)
            snap["gp_slot_limit"] = slot_limit_for_era(civ.era)
            snap["gp_built_coords"] = [c for c in ALL_COORDS if tiles[c].building_id]
            return ActionOutcome(
                ok=True,
                title=f"已撤回 {removed.name}",
                summary=f"伟人【{removed.name}】已从 {coord} 调回待命席。",
                view="great_people",
                tone="info",
                data=snap,
            )

    # --- Phase 2: Gazette & Murals ---

    def mural_gallery(self, group_id: str, user_id: str, user_name: str, now: datetime | None = None) -> ActionOutcome:
        ts = _now_utc(now)
        with self.store.transaction() as conn:
            civ, tiles, eco, notes = self._ensure_civ_and_tick(conn, group_id, ts)
            player = self._ensure_player(conn, civ, user_id, user_name, ts)
            snap = self._snapshot(conn, civ, tiles, player, eco)
            murals = snap["murals"]
            return ActionOutcome(
                ok=True,
                title=f"{civ.name} · 史诗壁画馆",
                summary=f"已立项纪念壁画 {len(murals)} 幅（每次奇观落成或纪元跃迁自动铭刻）",
                details=notes,
                view="mural",
                data=snap,
            )

    def list_pending_murals(self) -> list[tuple[str, dict[str, Any]]]:
        jobs: list[tuple[str, dict[str, Any]]] = []
        with self.store.transaction() as conn:
            for gid in self.store.list_group_ids(conn):
                civ = self.store.get_civ(conn, gid)
                if not civ:
                    continue
                for m in civ.extra.get("murals") or []:
                    if isinstance(m, dict) and m.get("status") == "pending":
                        jobs.append((gid, dict(m)))
        return jobs

    def update_mural_status(self, group_id: str, mural_id: str, status: str, image_path: str = "") -> None:
        with self.store.transaction() as conn:
            civ = self.store.get_civ(conn, group_id)
            if not civ:
                return
            murals = list(civ.extra.get("murals") or [])
            changed = False
            for m in murals:
                if isinstance(m, dict) and m.get("mural_id") == mural_id:
                    m["status"] = status
                    if image_path:
                        m["image_path"] = image_path
                    changed = True
                    break
            if changed:
                civ.extra["murals"] = murals
                self.store.save_civ(conn, civ)

    def list_groups_due_gazette(self, local_date: str) -> list[str]:
        due: list[str] = []
        with self.store.transaction() as conn:
            for gid in self.store.list_group_ids(conn):
                civ = self.store.get_civ(conn, gid)
                if not civ:
                    continue
                if str(civ.extra.get("last_gazette_date") or "") != local_date:
                    due.append(gid)
        return due

    def mark_gazette_sent(self, group_id: str, local_date: str) -> None:
        with self.store.transaction() as conn:
            civ = self.store.get_civ(conn, group_id)
            if not civ:
                return
            civ.extra["last_gazette_date"] = local_date
            self.store.save_civ(conn, civ)
