"""Great People (历史伟人) stationing system for Albedo Civ Phase 2.

Seamlessly bridges two talent sources:
  1. Optional read-only `gacha.db`: players can station their collected group member cards
     (R / SR / SSR / UR) as Historical Great People inside built facilities for real bonuses.
  2. Native Civilization Geniuses: players without gacha cards (or when gacha is disabled)
     can recruit era-authentic native geniuses via `/伟人 招募` so everyone gets full gameplay.
"""

from __future__ import annotations

import hashlib
import random
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

RARITY_BONUSES: dict[str, dict[str, Any]] = {
    "R": {"tile_pct": 0.25, "happiness": 1, "global_culture_pct": 0.0, "label": "R · 良才"},
    "SR": {"tile_pct": 0.40, "happiness": 2, "global_culture_pct": 0.0, "label": "SR · 名士"},
    "SSR": {"tile_pct": 0.55, "happiness": 4, "global_culture_pct": 0.04, "label": "SSR · 巨匠"},
    "UR": {"tile_pct": 0.65, "happiness": 5, "global_culture_pct": 0.08, "label": "UR · 传奇"},
}

NATIVE_GENIUS_POOL: dict[int, tuple[dict[str, str], ...]] = {
    1: (
        {"name": "阿白", "title": "星火猫祭司", "rarity": "SR", "skill": "篝火占星", "quote": "盯着火苗发呆也能悟出节气规律喵。"},
        {"name": "燧石", "title": "百器陶匠", "rarity": "R", "skill": "精工制陶", "quote": "泥巴捏得好，部落吃得饱。"},
        {"name": "风苇", "title": "银河老渔夫", "rarity": "R", "skill": "听潮撒网", "quote": "银鱼今天往东游，快架锅！"},
        {"name": "星痕", "title": "洞窟壁画宗师", "rarity": "SSR", "skill": "铭刻群史", "quote": "每一段抽象发言都值得刻上圣岩。"},
    ),
    2: (
        {"name": "墨衡", "title": "青铜算筹师", "rarity": "SR", "skill": "精算统筹", "quote": "每一枚金币都要花在刀刃上。"},
        {"name": "素盏", "title": "猫爪茶馆掌柜", "rarity": "SR", "skill": "茶香催稿", "quote": "喝完这杯桂花乌龙，灵感自然来。"},
        {"name": "希帕", "title": "星穹女学者", "rarity": "SSR", "skill": "几何启蒙", "quote": "在图书馆通宵不算熬夜，叫逐星。"},
        {"name": "阿金", "title": "大市集金秤官", "rarity": "R", "skill": "通商互市", "quote": "童叟无欺，猫条亦可抵税。"},
    ),
    3: (
        {"name": "铁爪", "title": "蒸汽摸鱼发明家", "rarity": "SSR", "skill": "自动齿轮", "quote": "只要机器转得够快，人类就能早点下班。"},
        {"name": "墨羽", "title": "银白大报社总编", "rarity": "SR", "skill": "头版拱火", "quote": "没有头条？那就去议会门口蹲守！"},
        {"name": "星轨", "title": "皇家观星台首席", "rarity": "UR", "skill": "反照率定理", "quote": "我们终将在更高处的轨道上重逢。"},
        {"name": "鸣笛", "title": "钢铁轨网调度长", "rarity": "R", "skill": "准点发车", "quote": "晚点一秒扣半条小鱼干。"},
    ),
}


@dataclass
class GreatPerson:
    person_id: str
    name: str
    title: str
    rarity: str
    source: str  # "gacha" | "native"
    skill_name: str
    quote: str
    owner_id: str
    owner_name: str
    stationed_coord: str = ""

    def bonus(self) -> dict[str, Any]:
        return RARITY_BONUSES.get(self.rarity.upper(), RARITY_BONUSES["R"])

    def to_dict(self) -> dict[str, Any]:
        return {
            "person_id": self.person_id,
            "name": self.name,
            "title": self.title,
            "rarity": self.rarity,
            "source": self.source,
            "skill_name": self.skill_name,
            "quote": self.quote,
            "owner_id": self.owner_id,
            "owner_name": self.owner_name,
            "stationed_coord": self.stationed_coord,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "GreatPerson":
        return cls(
            person_id=str(d.get("person_id") or ""),
            name=str(d.get("name") or "无名贤者"),
            title=str(d.get("title") or "文明贤者"),
            rarity=str(d.get("rarity") or "R").upper(),
            source=str(d.get("source") or "native"),
            skill_name=str(d.get("skill_name") or "群策群力"),
            quote=str(d.get("quote") or ""),
            owner_id=str(d.get("owner_id") or ""),
            owner_name=str(d.get("owner_name") or ""),
            stationed_coord=str(d.get("stationed_coord") or ""),
        )


def slot_limit_for_era(era: int) -> int:
    """Active stationed Great People slots grow with civilization era (Era I: 2, Era II: 3, Era III: 4)."""
    return max(2, min(5, int(era) + 1))


def load_gacha_candidates(
    gacha_db_path: Path | None,
    group_id: str,
    owner_id: str,
    owner_name: str,
) -> list[GreatPerson]:
    """Read-only lookup of a player's owned gacha cards in this group."""
    if not gacha_db_path or not gacha_db_path.is_file():
        return []
    conn: sqlite3.Connection | None = None
    try:
        uri = f"file:{gacha_db_path.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=3.0)
        conn.row_factory = sqlite3.Row
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "cards" not in tables or "owned" not in tables:
            return []

        # Match either bare qq uid or canonical user_id
        owner_variants = {owner_id}
        if owner_id.startswith("qq:"):
            owner_variants.add(owner_id.split(":")[-1])
        else:
            owner_variants.add(f"qq:{owner_id}")
        placeholders = ",".join("?" for _ in owner_variants)

        rows = conn.execute(
            f"""
            SELECT c.card_id, c.no, c.subject_name, c.rarity, c.title, c.skill_name, c.note, o.copies
            FROM owned o
            JOIN cards c ON c.card_id = o.card_id
            WHERE o.group_id = ? AND o.owner_id IN ({placeholders}) AND o.copies > 0
            ORDER BY
                CASE c.rarity WHEN 'UR' THEN 4 WHEN 'SSR' THEN 3 WHEN 'SR' THEN 2 ELSE 1 END DESC,
                o.copies DESC,
                c.no ASC
            LIMIT 12
            """,
            (group_id, *owner_variants),
        ).fetchall()

        out: list[GreatPerson] = []
        for r in rows:
            rarity = str(r["rarity"] or "R").upper()
            if rarity not in RARITY_BONUSES:
                rarity = "R"
            stars = min(3, max(1, int(r["copies"] or 1)))
            star_tag = "★" * stars
            out.append(
                GreatPerson(
                    person_id=f"gacha:{r['card_id']}",
                    name=str(r["subject_name"] or f"卡#{r['no']}"),
                    title=f"{str(r['title'] or '群友卡片')} {star_tag}".strip(),
                    rarity=rarity,
                    source="gacha",
                    skill_name=str(r["skill_name"] or "群友羁绊"),
                    quote=str(r["note"] or "")[:48],
                    owner_id=owner_id,
                    owner_name=owner_name,
                )
            )
        return out
    except Exception:
        return []
    finally:
        if conn is not None:
            conn.close()


def recruit_native_genius(
    group_id: str,
    era: int,
    owner_id: str,
    owner_name: str,
    existing_ids: set[str],
    seed_salt: str,
) -> GreatPerson:
    """Recruit an era-appropriate native civilization genius."""
    pool: list[dict[str, str]] = []
    for e in range(1, max(1, min(3, era)) + 1):
        pool.extend(NATIVE_GENIUS_POOL.get(e, ()))

    rng = random.Random(int.from_bytes(hashlib.sha256(f"{group_id}:{seed_salt}".encode()).digest()[:8], "big"))
    # Prefer unrecruited names first
    fresh = [item for item in pool if f"native:{item['name']}" not in existing_ids]
    chosen = rng.choice(fresh if fresh else pool)
    suffix = "" if f"native:{chosen['name']}" not in existing_ids else f"_{rng.randint(10, 99)}"
    return GreatPerson(
        person_id=f"native:{chosen['name']}{suffix}",
        name=chosen["name"],
        title=chosen["title"],
        rarity=chosen["rarity"],
        source="native",
        skill_name=chosen["skill"],
        quote=chosen["quote"],
        owner_id=owner_id,
        owner_name=owner_name,
    )
