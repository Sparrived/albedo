"""群友图鉴的持久化：一个人格一份 SQLite（``artifacts/gacha/gacha.db``）。

不用 PluginDataStore：它每次写入都整份重写 JSON、也没有锁，抽卡、送卡和交换都需要
"扣掉一边 + 加到另一边"在同一个事务里完成，一次失败不能只做一半。

卡池按群隔离：同一个人在两个群里是两张不同的卡，各自只用那个群里的公开发言写成。

卡有三种：

- ``member``：每人一张的常驻卡（R）；
- ``mood``：她心情好时给某人画的变体（SR）；
- ``moment``：群里的名场面（UR），引用一句原话，限量发行；
- ``awakened``：三星卡觉醒出的超级卡（SSR），她专门为收藏者画了一张插画，只此一份。

名场面和觉醒卡的插画由后台的画图任务（``art_jobs``）慢慢画，画好再挂到卡上。

被画的人也该知道自己被谁收藏了：``collectors`` 按人汇总谁手里有他的卡，
``fan_marks`` 记下已经告诉过他的里程碑（第一次被收藏、第 N 个收藏家、头号收藏家
换人、被升到满星），每个只说一次；``quiet`` 是不想被 @ 的人。

「画我」的同意（``likeness_consent``）只是插件这边的备忘：真正的授权记在框架的视觉资产
系统里（``grant_id`` 指向那条授权），画的时候由框架核验。照本人形象画的插画在卡上
标 ``art_likeness``，本人撤回同意时据此撤下。
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .charges import (
    REGEN_MAX,
    ChargeState,
    add_astral_shards,
    parse_utc,
    settle_charges,
    spend_one_charge,
)

KIND_MEMBER = "member"
KIND_MOOD = "mood"
KIND_MOMENT = "moment"
KIND_AWAKENED = "awakened"
KIND_DUO = "duo"
KIND_RELIC = "relic"
KIND_SPECIAL = "special"
KIND_PERSONAL_SP = "personal_sp"
KIND_SSP_UPGRADE = "ssp_upgrade"

DECK_KIND_LEGACY = "legacy"
DECK_KIND_CORE = "core"
DECK_KIND_THEMED = "themed"

DECK_STATUS_WARMING = "warming"
DECK_STATUS_OPEN = "open"
DECK_STATUS_SEALED = "sealed"
DECK_STATUS_ARCHIVED = "archived"

MAX_STARS = 3

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cards (
    card_id      TEXT PRIMARY KEY,
    group_id     TEXT NOT NULL,
    no           INTEGER NOT NULL,
    subject_id   TEXT NOT NULL,
    subject_name TEXT NOT NULL,
    subject_uid  TEXT NOT NULL DEFAULT '',
    rarity       TEXT NOT NULL,
    title        TEXT NOT NULL,
    skill_name   TEXT NOT NULL,
    skill_text   TEXT NOT NULL,
    note         TEXT NOT NULL,
    stats        TEXT NOT NULL DEFAULT '{}',
    minted_at    TEXT NOT NULL,
    UNIQUE (group_id, no)
);
CREATE INDEX IF NOT EXISTS idx_cards_subject ON cards(group_id, subject_id);

CREATE TABLE IF NOT EXISTS owned (
    group_id  TEXT NOT NULL,
    owner_id  TEXT NOT NULL,
    card_id   TEXT NOT NULL,
    copies    INTEGER NOT NULL DEFAULT 1,
    first_at  TEXT NOT NULL,
    PRIMARY KEY (group_id, owner_id, card_id)
);

CREATE TABLE IF NOT EXISTS players (
    group_id   TEXT NOT NULL,
    owner_id   TEXT NOT NULL,
    draw_date  TEXT NOT NULL DEFAULT '',
    draws_today INTEGER NOT NULL DEFAULT 0,
    total      INTEGER NOT NULL DEFAULT 0,
    pity       INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (group_id, owner_id)
);

CREATE TABLE IF NOT EXISTS group_settings (
    group_id          TEXT PRIMARY KEY,
    refresh_times     TEXT NOT NULL DEFAULT '',
    manual_refresh_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS playing (
    group_id TEXT PRIMARY KEY,
    since    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS opted_out (
    group_id   TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    at         TEXT NOT NULL,
    PRIMARY KEY (group_id, subject_id)
);

CREATE TABLE IF NOT EXISTS art_jobs (
    job_id     TEXT PRIMARY KEY,
    group_id   TEXT NOT NULL,
    kind       TEXT NOT NULL,
    card_id    TEXT NOT NULL,
    owner_id   TEXT NOT NULL DEFAULT '',
    owner_name TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'pending',
    attempts   INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS likeness_consent (
    group_id   TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    grant_id   TEXT NOT NULL,
    at         TEXT NOT NULL,
    PRIMARY KEY (group_id, subject_id)
);

CREATE TABLE IF NOT EXISTS fan_marks (
    group_id   TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    mark       TEXT NOT NULL,
    at         TEXT NOT NULL,
    PRIMARY KEY (group_id, subject_id, mark)
);

CREATE TABLE IF NOT EXISTS quiet (
    group_id   TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    at         TEXT NOT NULL,
    PRIMARY KEY (group_id, subject_id)
);

CREATE TABLE IF NOT EXISTS offers (
    offer_id   TEXT PRIMARY KEY,
    group_id   TEXT NOT NULL,
    from_id    TEXT NOT NULL,
    from_name  TEXT NOT NULL,
    to_id      TEXT NOT NULL,
    give_card  TEXT NOT NULL,
    want_card  TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS card_styles (
    style_id      TEXT PRIMARY KEY,
    group_id      TEXT NOT NULL DEFAULT '',
    name          TEXT NOT NULL,
    layout        TEXT NOT NULL DEFAULT 'starlight',
    config_json   TEXT NOT NULL DEFAULT '{}',
    custom_css    TEXT NOT NULL DEFAULT '',
    html_template TEXT NOT NULL DEFAULT '',
    source        TEXT NOT NULL DEFAULT 'organic',
    archived      INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_card_styles_group ON card_styles(group_id, archived);

CREATE TABLE IF NOT EXISTS decks (
    deck_id      TEXT PRIMARY KEY,
    group_id     TEXT NOT NULL,
    slug         TEXT NOT NULL,
    name         TEXT NOT NULL,
    subtitle     TEXT NOT NULL DEFAULT '',
    theme        TEXT NOT NULL DEFAULT '',
    kind         TEXT NOT NULL DEFAULT 'themed',
    source       TEXT NOT NULL DEFAULT 'system',
    style        TEXT NOT NULL DEFAULT 'starlight',
    style_id     TEXT NOT NULL DEFAULT '',
    style_config TEXT NOT NULL DEFAULT '{}',
    filter_json  TEXT NOT NULL DEFAULT '{}',
    caps_json    TEXT NOT NULL DEFAULT '{}',
    status       TEXT NOT NULL DEFAULT 'open',
    is_default   INTEGER NOT NULL DEFAULT 0,
    announced    INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL,
    sealed_at    TEXT NOT NULL DEFAULT '',
    expires_at   TEXT NOT NULL DEFAULT '',
    UNIQUE (group_id, slug)
);
CREATE INDEX IF NOT EXISTS idx_decks_group ON decks(group_id, status);
"""

# 第一期之后加的列：老库打开时补上，已有的卡保持原样（都是 member）。
_ADDED_COLUMNS = {
    "cards": {
        "kind": "TEXT NOT NULL DEFAULT 'member'",
        "quote": "TEXT NOT NULL DEFAULT ''",
        "cast_ids": "TEXT NOT NULL DEFAULT '[]'",
        "cast_names": "TEXT NOT NULL DEFAULT '[]'",
        "supply": "INTEGER NOT NULL DEFAULT 0",
        "issued": "INTEGER NOT NULL DEFAULT 0",
        "art": "TEXT NOT NULL DEFAULT ''",
        "base_card": "TEXT NOT NULL DEFAULT ''",
        "art_likeness": "INTEGER NOT NULL DEFAULT 0",
        "deck_id": "TEXT NOT NULL DEFAULT ''",
        "deck_seq": "INTEGER NOT NULL DEFAULT 0",
        "card_type": "TEXT NOT NULL DEFAULT ''",
        "related_ids": "TEXT NOT NULL DEFAULT '[]'",
        "related_names": "TEXT NOT NULL DEFAULT '[]'",
        "tags": "TEXT NOT NULL DEFAULT '[]'",
        "dormant": "INTEGER NOT NULL DEFAULT 0",
        "art_prompt": "TEXT NOT NULL DEFAULT ''",
        "style_override": "TEXT NOT NULL DEFAULT '{}'",
        "art_meta": "TEXT NOT NULL DEFAULT '{}'",
    },
    "owned": {
        "stars": "INTEGER NOT NULL DEFAULT 1",
        "notes": "TEXT NOT NULL DEFAULT '[]'",
    },
    # 收藏家的名字、当前选中的卡组、以及三槽静默抽卡次数。
    "players": {
        "name": "TEXT NOT NULL DEFAULT ''",
        "selected_deck": "TEXT NOT NULL DEFAULT ''",
        "charges_init": "INTEGER NOT NULL DEFAULT 0",
        "regen_charges": "INTEGER NOT NULL DEFAULT 3",
        "regen_anchor_at": "TEXT NOT NULL DEFAULT ''",
        "daily_chat_charges": "INTEGER NOT NULL DEFAULT 0",
        "last_chat_day": "TEXT NOT NULL DEFAULT ''",
        "bot_interact_charges": "INTEGER NOT NULL DEFAULT 0",
        "last_interact_day": "TEXT NOT NULL DEFAULT ''",
        "bonus_charges": "INTEGER NOT NULL DEFAULT 0",
        "claimed_bonus_grants": "TEXT NOT NULL DEFAULT '[]'",
        "astral_shards": "INTEGER NOT NULL DEFAULT 0",
    },
    "group_settings": {
        "default_deck": "TEXT NOT NULL DEFAULT ''",
        "last_organic_at": "TEXT NOT NULL DEFAULT ''",
        "charges_enabled_at": "TEXT NOT NULL DEFAULT ''",
        "bonus_grants": "TEXT NOT NULL DEFAULT '[]'",
    },
    "decks": {
        "expires_at": "TEXT NOT NULL DEFAULT ''",
        "style_id": "TEXT NOT NULL DEFAULT ''",
    },
}

_PG_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS card_styles (
        style_id      TEXT PRIMARY KEY,
        group_id      TEXT NOT NULL DEFAULT '',
        name          TEXT NOT NULL,
        layout        TEXT NOT NULL DEFAULT 'starlight',
        config_json   JSONB NOT NULL DEFAULT '{}'::jsonb,
        custom_css    TEXT NOT NULL DEFAULT '',
        html_template TEXT NOT NULL DEFAULT '',
        source        TEXT NOT NULL DEFAULT 'organic',
        archived      INTEGER NOT NULL DEFAULT 0,
        created_at    TEXT NOT NULL,
        updated_at    TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_card_styles_group ON card_styles (group_id, archived)",
    """CREATE TABLE IF NOT EXISTS decks (
        deck_id      TEXT PRIMARY KEY,
        group_id     TEXT NOT NULL,
        slug         TEXT NOT NULL,
        name         TEXT NOT NULL,
        subtitle     TEXT NOT NULL DEFAULT '',
        theme        TEXT NOT NULL DEFAULT '',
        kind         TEXT NOT NULL DEFAULT 'themed',
        source       TEXT NOT NULL DEFAULT 'system',
        style        TEXT NOT NULL DEFAULT 'starlight',
        style_id     TEXT NOT NULL DEFAULT '',
        style_config JSONB NOT NULL DEFAULT '{}'::jsonb,
        filter_json  JSONB NOT NULL DEFAULT '{}'::jsonb,
        caps_json    JSONB NOT NULL DEFAULT '{}'::jsonb,
        status       TEXT NOT NULL DEFAULT 'open',
        is_default   INTEGER NOT NULL DEFAULT 0,
        announced    INTEGER NOT NULL DEFAULT 0,
        created_at   TEXT NOT NULL,
        sealed_at    TEXT NOT NULL DEFAULT '',
        expires_at   TEXT NOT NULL DEFAULT '',
        UNIQUE (group_id, slug)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_decks_group ON decks (group_id, status)",
    """CREATE TABLE IF NOT EXISTS cards (
        card_id        TEXT PRIMARY KEY,
        group_id       TEXT NOT NULL,
        no             INTEGER NOT NULL,
        subject_id     TEXT NOT NULL,
        subject_name   TEXT NOT NULL,
        subject_uid    TEXT NOT NULL DEFAULT '',
        rarity         TEXT NOT NULL,
        title          TEXT NOT NULL,
        skill_name     TEXT NOT NULL,
        skill_text     TEXT NOT NULL,
        note           TEXT NOT NULL,
        stats          JSONB NOT NULL DEFAULT '{}'::jsonb,
        minted_at      TEXT NOT NULL,
        kind           TEXT NOT NULL DEFAULT 'member',
        quote          TEXT NOT NULL DEFAULT '',
        cast_ids       JSONB NOT NULL DEFAULT '[]'::jsonb,
        cast_names     JSONB NOT NULL DEFAULT '[]'::jsonb,
        supply         INTEGER NOT NULL DEFAULT 0,
        issued         INTEGER NOT NULL DEFAULT 0,
        art            TEXT NOT NULL DEFAULT '',
        base_card      TEXT NOT NULL DEFAULT '',
        art_likeness   INTEGER NOT NULL DEFAULT 0,
        deck_id        TEXT NOT NULL DEFAULT '',
        deck_seq       INTEGER NOT NULL DEFAULT 0,
        card_type      TEXT NOT NULL DEFAULT '',
        related_ids    JSONB NOT NULL DEFAULT '[]'::jsonb,
        related_names  JSONB NOT NULL DEFAULT '[]'::jsonb,
        tags           JSONB NOT NULL DEFAULT '[]'::jsonb,
        dormant        INTEGER NOT NULL DEFAULT 0,
        art_prompt     TEXT NOT NULL DEFAULT '',
        style_override JSONB NOT NULL DEFAULT '{}'::jsonb,
        art_meta       JSONB NOT NULL DEFAULT '{}'::jsonb,
        UNIQUE (group_id, no)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_cards_subject ON cards (group_id, subject_id)",
    "CREATE INDEX IF NOT EXISTS idx_cards_deck ON cards (group_id, deck_id, deck_seq, no)",
    """CREATE TABLE IF NOT EXISTS owned (
        group_id TEXT NOT NULL,
        owner_id TEXT NOT NULL,
        card_id  TEXT NOT NULL,
        copies   INTEGER NOT NULL DEFAULT 1,
        first_at TEXT NOT NULL,
        stars    INTEGER NOT NULL DEFAULT 1,
        notes    JSONB NOT NULL DEFAULT '[]'::jsonb,
        PRIMARY KEY (group_id, owner_id, card_id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_owned_card ON owned (card_id)",
    """CREATE TABLE IF NOT EXISTS players (
        group_id             TEXT NOT NULL,
        owner_id             TEXT NOT NULL,
        draw_date            TEXT NOT NULL DEFAULT '',
        draws_today          INTEGER NOT NULL DEFAULT 0,
        total                INTEGER NOT NULL DEFAULT 0,
        pity                 INTEGER NOT NULL DEFAULT 0,
        name                 TEXT NOT NULL DEFAULT '',
        selected_deck        TEXT NOT NULL DEFAULT '',
        charges_init         INTEGER NOT NULL DEFAULT 0,
        regen_charges        INTEGER NOT NULL DEFAULT 3,
        regen_anchor_at      TEXT NOT NULL DEFAULT '',
        daily_chat_charges   INTEGER NOT NULL DEFAULT 0,
        last_chat_day        TEXT NOT NULL DEFAULT '',
        bot_interact_charges INTEGER NOT NULL DEFAULT 0,
        last_interact_day    TEXT NOT NULL DEFAULT '',
        bonus_charges        INTEGER NOT NULL DEFAULT 0,
        claimed_bonus_grants JSONB NOT NULL DEFAULT '[]'::jsonb,
        astral_shards        INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (group_id, owner_id)
    )""",
    """CREATE TABLE IF NOT EXISTS group_settings (
        group_id           TEXT PRIMARY KEY,
        refresh_times      TEXT NOT NULL DEFAULT '',
        manual_refresh_at  TEXT NOT NULL DEFAULT '',
        default_deck       TEXT NOT NULL DEFAULT '',
        last_organic_at    TEXT NOT NULL DEFAULT '',
        charges_enabled_at TEXT NOT NULL DEFAULT '',
        bonus_grants       JSONB NOT NULL DEFAULT '[]'::jsonb
    )""",
    """CREATE TABLE IF NOT EXISTS playing (
        group_id TEXT PRIMARY KEY,
        since    TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS opted_out (
        group_id   TEXT NOT NULL,
        subject_id TEXT NOT NULL,
        at         TEXT NOT NULL,
        PRIMARY KEY (group_id, subject_id)
    )""",
    """CREATE TABLE IF NOT EXISTS art_jobs (
        job_id     TEXT PRIMARY KEY,
        group_id   TEXT NOT NULL,
        kind       TEXT NOT NULL,
        card_id    TEXT NOT NULL,
        owner_id   TEXT NOT NULL DEFAULT '',
        owner_name TEXT NOT NULL DEFAULT '',
        status     TEXT NOT NULL DEFAULT 'pending',
        attempts   INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_art_jobs_pending ON art_jobs (status, created_at) WHERE status = 'pending'",
    """CREATE TABLE IF NOT EXISTS likeness_consent (
        group_id   TEXT NOT NULL,
        subject_id TEXT NOT NULL,
        grant_id   TEXT NOT NULL,
        at         TEXT NOT NULL,
        PRIMARY KEY (group_id, subject_id)
    )""",
    """CREATE TABLE IF NOT EXISTS fan_marks (
        group_id   TEXT NOT NULL,
        subject_id TEXT NOT NULL,
        mark       TEXT NOT NULL,
        at         TEXT NOT NULL,
        PRIMARY KEY (group_id, subject_id, mark)
    )""",
    """CREATE TABLE IF NOT EXISTS quiet (
        group_id   TEXT NOT NULL,
        subject_id TEXT NOT NULL,
        at         TEXT NOT NULL,
        PRIMARY KEY (group_id, subject_id)
    )""",
    """CREATE TABLE IF NOT EXISTS offers (
        offer_id   TEXT PRIMARY KEY,
        group_id   TEXT NOT NULL,
        from_id    TEXT NOT NULL,
        from_name  TEXT NOT NULL,
        to_id      TEXT NOT NULL,
        give_card  TEXT NOT NULL,
        want_card  TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_offers_to ON offers (group_id, to_id, created_at DESC)",
)

_PG_ADDED_COLUMNS: dict[str, dict[str, str]] = {
    "cards": {
        "kind": "TEXT NOT NULL DEFAULT 'member'",
        "quote": "TEXT NOT NULL DEFAULT ''",
        "cast_ids": "JSONB NOT NULL DEFAULT '[]'::jsonb",
        "cast_names": "JSONB NOT NULL DEFAULT '[]'::jsonb",
        "supply": "INTEGER NOT NULL DEFAULT 0",
        "issued": "INTEGER NOT NULL DEFAULT 0",
        "art": "TEXT NOT NULL DEFAULT ''",
        "base_card": "TEXT NOT NULL DEFAULT ''",
        "art_likeness": "INTEGER NOT NULL DEFAULT 0",
        "deck_id": "TEXT NOT NULL DEFAULT ''",
        "deck_seq": "INTEGER NOT NULL DEFAULT 0",
        "card_type": "TEXT NOT NULL DEFAULT ''",
        "related_ids": "JSONB NOT NULL DEFAULT '[]'::jsonb",
        "related_names": "JSONB NOT NULL DEFAULT '[]'::jsonb",
        "tags": "JSONB NOT NULL DEFAULT '[]'::jsonb",
        "dormant": "INTEGER NOT NULL DEFAULT 0",
        "art_prompt": "TEXT NOT NULL DEFAULT ''",
        "style_override": "JSONB NOT NULL DEFAULT '{}'::jsonb",
        "art_meta": "JSONB NOT NULL DEFAULT '{}'::jsonb",
    },
    "owned": {
        "stars": "INTEGER NOT NULL DEFAULT 1",
        "notes": "JSONB NOT NULL DEFAULT '[]'::jsonb",
    },
    "players": {
        "name": "TEXT NOT NULL DEFAULT ''",
        "selected_deck": "TEXT NOT NULL DEFAULT ''",
        "charges_init": "INTEGER NOT NULL DEFAULT 0",
        "regen_charges": "INTEGER NOT NULL DEFAULT 3",
        "regen_anchor_at": "TEXT NOT NULL DEFAULT ''",
        "daily_chat_charges": "INTEGER NOT NULL DEFAULT 0",
        "last_chat_day": "TEXT NOT NULL DEFAULT ''",
        "bot_interact_charges": "INTEGER NOT NULL DEFAULT 0",
        "last_interact_day": "TEXT NOT NULL DEFAULT ''",
        "bonus_charges": "INTEGER NOT NULL DEFAULT 0",
        "claimed_bonus_grants": "JSONB NOT NULL DEFAULT '[]'::jsonb",
        "astral_shards": "INTEGER NOT NULL DEFAULT 0",
    },
    "group_settings": {
        "default_deck": "TEXT NOT NULL DEFAULT ''",
        "last_organic_at": "TEXT NOT NULL DEFAULT ''",
        "charges_enabled_at": "TEXT NOT NULL DEFAULT ''",
        "bonus_grants": "JSONB NOT NULL DEFAULT '[]'::jsonb",
    },
    "decks": {
        "expires_at": "TEXT NOT NULL DEFAULT ''",
        "style_id": "TEXT NOT NULL DEFAULT ''",
    },
}

_PG_SCHEMA_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PG_IDLE_PING_SECONDS = 60.0

# 仅保留三大常驻卡组的内置默认样式作为数据库初始种子（INSERT OR IGNORE，不覆盖在线热改配置）
BUILTIN_PERMANENT_STYLES: tuple[dict[str, Any], ...] = (
    {
        "style_id": "core_starlight",
        "name": "月夜星轨",
        "layout": "starlight",
        "config": {
            "bespoke": False,
            "style_name": "月夜星轨",
            "badge": "常驻R池",
            "is_light": False,
            "bg_primary": "#0b1128",
            "bg_secondary": "#141e44",
            "accent": "#f2c86b",
            "accent_secondary": "#93c5fd",
            "frame_material": "champagne_gold",
            "texture": "linen",
            "emblem": "",
            "swatch": "linear-gradient(135deg, #10193a, #243b7a, #f2c86b)",
            "swatch_fg": "#ffffff",
            "art_style": "精致日系插画，深邃夜色与鎏金月光的柔和冷暖光晕，精致细节，横幅收藏卡主图",
            "art_aspect": "landscape_3_2",
        },
        "custom_css": "",
        "html_template": "",
    },
    {
        "style_id": "bots_cyber",
        "name": "赛博机魂录",
        "layout": "cyber_terminal",
        "config": {
            "bespoke": True,
            "palette_key": "system_bots",
            "style_name": "赛博机魂录",
            "badge": "常驻BOT",
            "is_light": False,
            "bg_primary": "#070f1f",
            "bg_secondary": "#112442",
            "accent": "#38bdf8",
            "accent_secondary": "#c084fc",
            "frame_material": "brushed_titanium",
            "texture": "grid",
            "emblem": "◈",
            "swatch": "linear-gradient(135deg, #070f1f, #112442, #38bdf8)",
            "swatch_fg": "#ffffff",
            "art_style": "精致赛博机能日系插画，霓虹青紫与电光星辉、干净利落的科技幻想光影，横幅收藏卡主图",
            "art_aspect": "landscape_3_2",
        },
        "custom_css": "",
        "html_template": "",
    },
    {
        "style_id": "liaozhai_relic",
        "name": "青灯志异录",
        "layout": "museum_relic",
        "config": {
            "bespoke": True,
            "palette_key": "system_liaozhai",
            "style_name": "青灯志异录",
            "badge": "聊斋志异",
            "is_light": False,
            "bg_primary": "#091b1d",
            "bg_secondary": "#153638",
            "accent": "#f0c66c",
            "accent_secondary": "#67e8f9",
            "frame_material": "oxidized_bronze",
            "texture": "waves",
            "emblem": "❖",
            "swatch": "linear-gradient(135deg, #091b1d, #153638, #f0c66c)",
            "swatch_fg": "#ffffff",
            "art_style": "新中式奇谭志异厚涂插画，青灯墨韵、幽微金光与电影感叙事氛围，横幅复古画卷收藏卡主图",
            "art_aspect": "landscape_3_2",
        },
        "custom_css": "",
        "html_template": "",
    },
)


class SoldOut(Exception):
    """限量卡已经全部发出。"""


class NoCharges(Exception):
    """抽卡次数不足。"""


def _json_dumps(value: Any) -> str:
    """Serialize JSON cleanly for both SQLite TEXT and PostgreSQL JSONB (strip NUL bytes)."""
    return json.dumps(value, ensure_ascii=False).replace("\x00", "").replace("\\u0000", "")


def _json_list(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    if not value:
        return []
    try:
        loaded = json.loads(value)
    except (ValueError, TypeError):
        return []
    return [str(item) for item in loaded] if isinstance(loaded, list) else []


def _json_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if not value:
        return {}
    try:
        loaded = json.loads(value)
    except (ValueError, TypeError):
        return {}
    return dict(loaded) if isinstance(loaded, dict) else {}


def _json_objects(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, (list, tuple)):
        return [dict(item) for item in value if isinstance(item, dict)]
    if not value:
        return []
    try:
        loaded = json.loads(value)
    except (ValueError, TypeError):
        return []
    if not isinstance(loaded, list):
        return []
    return [dict(item) for item in loaded if isinstance(item, dict)]


def _validate_pg_schema(schema: str) -> str:
    s = str(schema or "").strip()
    if not s:
        return ""
    if not _PG_SCHEMA_NAME_RE.match(s):
        raise ValueError(f"invalid PostgreSQL schema name: {s!r}")
    return s


def _sqlite_to_pg_sql(sql: str) -> str:
    """Convert SQLite `?` placeholders outside single-quoted literals to psycopg `%s`."""
    out: list[str] = []
    in_quote = False
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            if in_quote and i + 1 < n and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_quote = not in_quote
        elif ch == "%" :
            out.append("%%")
        elif ch == "?" and not in_quote:
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


class _DualRow:
    """Row wrapper matching sqlite3.Row: supports row[0], row['col'], row.keys(), and dict(row)."""

    __slots__ = ("_cols", "_vals", "_map")

    def __init__(self, cols: tuple[str, ...], vals: tuple[Any, ...]) -> None:
        self._cols = cols
        self._vals = vals
        self._map = dict(zip(cols, vals))

    def __getitem__(self, key: int | str) -> Any:
        if isinstance(key, int):
            return self._vals[key]
        return self._map[key]

    def keys(self) -> tuple[str, ...]:
        return self._cols

    def __iter__(self) -> Iterator[Any]:
        return iter(self._vals)

    def __len__(self) -> int:
        return len(self._vals)

    def __contains__(self, key: object) -> bool:
        return key in self._map

    def __repr__(self) -> str:
        return f"_DualRow({self._map!r})"


def _pg_dual_row_factory(cursor: Any) -> Any:
    desc = cursor.description
    if desc is None:
        def _empty(values: Sequence[Any]) -> tuple[Any, ...]:
            return tuple(values)
        return _empty
    cols = tuple(getattr(col, "name", col[0]) for col in desc)

    def _make_row(values: Sequence[Any]) -> _DualRow:
        return _DualRow(cols, tuple(values))

    return _make_row


class _PGConnAdapter:
    """Thin adapter exposing sqlite3-compatible `.execute(sql, params)` over a psycopg3 connection."""

    __slots__ = ("_conn",)

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Any:
        pg_sql = _sqlite_to_pg_sql(sql)
        if params:
            clean_params = tuple(
                p.replace("\x00", "") if isinstance(p, str) else p for p in params
            )
            return self._conn.execute(pg_sql, clean_params)
        return self._conn.execute(pg_sql)


@dataclass(slots=True)
class CardStyle:
    style_id: str
    group_id: str = ""
    name: str = ""
    layout: str = "starlight"
    config: dict[str, Any] = field(default_factory=dict)
    custom_css: str = ""
    html_template: str = ""
    source: str = "organic"
    archived: bool = False
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "CardStyle":
        return cls(
            style_id=str(row["style_id"]),
            group_id=str(row["group_id"] or ""),
            name=str(row["name"] or ""),
            layout=str(row["layout"] or "starlight"),
            config=_json_dict(row["config_json"]),
            custom_css=str(row["custom_css"] or ""),
            html_template=str(row["html_template"] or ""),
            source=str(row["source"] or "organic"),
            archived=bool(row["archived"]),
            created_at=str(row["created_at"] or ""),
            updated_at=str(row["updated_at"] or ""),
        )


@dataclass(slots=True)
class Deck:
    deck_id: str
    group_id: str
    slug: str
    name: str
    subtitle: str = ""
    theme: str = ""
    kind: str = DECK_KIND_THEMED
    source: str = "system"
    style: str = "starlight"
    style_id: str = ""
    style_config: dict[str, Any] = field(default_factory=dict)
    filter_spec: dict[str, Any] = field(default_factory=dict)
    caps: dict[str, Any] = field(default_factory=dict)
    status: str = DECK_STATUS_OPEN
    is_default: bool = False
    announced: bool = False
    created_at: str = ""
    sealed_at: str = ""
    expires_at: str = ""

    @property
    def drawable(self) -> bool:
        return self.status == DECK_STATUS_OPEN

    @property
    def sealed(self) -> bool:
        return self.status == DECK_STATUS_SEALED

    @property
    def archived(self) -> bool:
        return self.status == DECK_STATUS_ARCHIVED

    @property
    def warming(self) -> bool:
        return self.status == DECK_STATUS_WARMING

    def days_left(self, now: datetime) -> int | None:
        exp = parse_utc(self.expires_at)
        if exp is None:
            return None
        now_utc = parse_utc(now) or datetime.now(timezone.utc)
        rem_sec = (exp - now_utc).total_seconds()
        if rem_sec <= 0:
            return 0
        return max(1, int((rem_sec + 86399) // 86400))

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Deck":
        keys = set(row.keys())
        style_key = str(row["style"] or "starlight")
        style_id = str(row["style_id"] or "") if "style_id" in keys else ""
        cfg = _json_dict(row["style_config"])
        # Live hydration when joined with `card_styles` table
        if "cs_style_id" in keys and row["cs_style_id"]:
            cs_layout = str(row["cs_layout"] or "").strip()
            if cs_layout:
                style_key = cs_layout
            cs_cfg = _json_dict(row["cs_config_json"])
            merged = {**cfg, **cs_cfg}
            if row["cs_name"]:
                merged["style_name"] = str(row["cs_name"])
            if row["cs_custom_css"]:
                merged["custom_css"] = str(row["cs_custom_css"])
            if row["cs_html_template"]:
                merged["html_template"] = str(row["cs_html_template"])
            merged["style_id"] = str(row["cs_style_id"])
            cfg = merged
        return cls(
            deck_id=str(row["deck_id"]),
            group_id=str(row["group_id"]),
            slug=str(row["slug"]),
            name=str(row["name"]),
            subtitle=str(row["subtitle"] or ""),
            theme=str(row["theme"] or ""),
            kind=str(row["kind"] or DECK_KIND_THEMED),
            source=str(row["source"] or "system"),
            style=style_key,
            style_id=style_id,
            style_config=cfg,
            filter_spec=_json_dict(row["filter_json"]),
            caps=_json_dict(row["caps_json"]),
            status=str(row["status"] or DECK_STATUS_OPEN),
            is_default=bool(row["is_default"]),
            announced=bool(row["announced"]),
            created_at=str(row["created_at"] or ""),
            sealed_at=str(row["sealed_at"] or ""),
            expires_at=str(row["expires_at"] or "") if "expires_at" in keys else "",
        )


@dataclass(slots=True)
class Card:
    card_id: str
    group_id: str
    no: int
    subject_id: str
    subject_name: str
    subject_uid: str
    rarity: str
    title: str
    skill_name: str
    skill_text: str
    note: str
    stats: dict[str, int | None] = field(default_factory=dict)
    minted_at: str = ""
    kind: str = KIND_MEMBER
    quote: str = ""
    cast_ids: list[str] = field(default_factory=list)
    cast_names: list[str] = field(default_factory=list)
    supply: int = 0
    issued: int = 0
    #: 插画文件名（在 ``artifacts/gacha/art/`` 下），没有插画是空串。
    art: str = ""
    #: 觉醒卡是从哪张卡觉醒来的。
    base_card: str = ""
    #: 插画是不是照卡上这个人本人的形象画的（他同意了「画我」）。
    art_likeness: bool = False
    #: 所属卡组 ID（空串代表未归组的老卡或测试卡）。
    deck_id: str = ""
    #: 在所属卡组内的收藏序号（1-based，0 表示未分配）。
    deck_seq: int = 0
    #: V2 细粒度卡型：member / duo / moment / relic / special / awakened（空时回退 kind）。
    card_type: str = ""
    #: 与本卡强关联的所有群友 canonical ID（覆盖单人、双人、名场面、梗物卡）。
    related_ids: list[str] = field(default_factory=list)
    related_names: list[str] = field(default_factory=list)
    #: 2–3 个极简特征/梗标签，替代五维数字。
    tags: list[str] = field(default_factory=list)
    #: 常驻活水池中长期未发言成员置为休眠（不删已持有，仅暂停公共池抽取）。
    dormant: bool = False
    #: 主题卡组预热生图用的预设画面描述。
    art_prompt: str = ""
    #: 单卡级视觉覆盖（如主图裁切焦点、单卡配色/徽标/CSS 覆写）。
    style_override: dict[str, Any] = field(default_factory=dict)
    #: 生图元数据（画风、参考图类型与来源、终稿提示词等）。
    art_meta: dict[str, Any] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return f"No.{self.no:03d}"

    @property
    def effective_type(self) -> str:
        return self.card_type or self.kind

    @property
    def name(self) -> str:
        """在台词和图鉴里怎么称呼这张卡：人物卡是人名，名场面/梗物/双人卡取标题或关联名。"""
        et = self.effective_type
        if et in (KIND_MOMENT, KIND_RELIC, KIND_SPECIAL):
            return self.title or self.subject_name
        if et == KIND_DUO:
            if self.related_names:
                return " × ".join(self.related_names[:2])
            return self.subject_name or self.title
        return self.subject_name or self.title

    @property
    def sold_out(self) -> bool:
        return self.supply > 0 and self.issued >= self.supply

    def all_member_ids(self) -> set[str]:
        ids: set[str] = set()
        if self.subject_id:
            ids.add(self.subject_id)
        ids.update(x for x in self.cast_ids if x)
        ids.update(x for x in self.related_ids if x)
        return ids

    def involves(self, user_id: str) -> bool:
        return bool(user_id) and user_id in self.all_member_ids()

    @classmethod
    def from_row(cls, row: Any) -> "Card":
        stats = _json_dict(row["stats"])
        keys = set(row.keys())
        return cls(
            card_id=row["card_id"],
            group_id=row["group_id"],
            no=int(row["no"]),
            subject_id=row["subject_id"],
            subject_name=row["subject_name"],
            subject_uid=row["subject_uid"],
            rarity=row["rarity"],
            title=row["title"],
            skill_name=row["skill_name"],
            skill_text=row["skill_text"],
            note=row["note"],
            stats=stats if isinstance(stats, dict) else {},
            minted_at=row["minted_at"],
            kind=row["kind"],
            quote=row["quote"],
            cast_ids=_json_list(row["cast_ids"]),
            cast_names=_json_list(row["cast_names"]),
            supply=int(row["supply"]),
            issued=int(row["issued"]),
            art=row["art"],
            base_card=row["base_card"],
            art_likeness=bool(row["art_likeness"]),
            deck_id=str(row["deck_id"] or "") if "deck_id" in keys else "",
            deck_seq=int(row["deck_seq"] or 0) if "deck_seq" in keys else 0,
            card_type=str(row["card_type"] or "") if "card_type" in keys else "",
            related_ids=_json_list(row["related_ids"]) if "related_ids" in keys else [],
            related_names=_json_list(row["related_names"]) if "related_names" in keys else [],
            tags=_json_list(row["tags"]) if "tags" in keys else [],
            dormant=bool(row["dormant"]) if "dormant" in keys else False,
            art_prompt=str(row["art_prompt"] or "") if "art_prompt" in keys else "",
            style_override=_json_dict(row["style_override"]) if "style_override" in keys else {},
            art_meta=_json_dict(row["art_meta"]) if "art_meta" in keys else {},
        )


@dataclass(slots=True)
class Player:
    draw_date: str = ""
    draws_today: int = 0
    total: int = 0
    pity: int = 0
    selected_deck: str = ""
    charges: ChargeState = field(default_factory=ChargeState)


@dataclass(slots=True)
class GroupSettings:
    #: 本群默认卡组 ID。
    default_deck: str = ""
    #: 最近一次日常自然生长卡组巡检/诞生的时刻（UTC ISO）。
    last_organic_at: str = ""
    #: 本群启用三槽静默次数制的时刻（UTC ISO，绝不倒算上线前的历史旧发言）。
    charges_enabled_at: str = ""


@dataclass(slots=True)
class Owned:
    card: Card
    copies: int
    stars: int = 1
    notes: list[str] = field(default_factory=list)


@dataclass(slots=True)
class Collector:
    """一位收藏家手里有某个人的哪些卡（常驻卡、心情卡、觉醒卡合计）。"""

    owner_id: str
    name: str
    copies: int
    stars: int
    awakened: bool
    first_at: str


@dataclass(slots=True)
class Offer:
    offer_id: str
    group_id: str
    from_id: str
    from_name: str
    to_id: str
    give_card: str
    want_card: str
    created_at: str


class GachaStore:
    """一个人格的卡池、收藏与抽卡记录。所有写入都在锁内的事务里完成。"""

    _DECK_JOIN_SQL = """
        SELECT d.*,
               cs.style_id AS cs_style_id,
               cs.name AS cs_name,
               cs.layout AS cs_layout,
               cs.config_json AS cs_config_json,
               cs.custom_css AS cs_custom_css,
               cs.html_template AS cs_html_template
        FROM decks d
        LEFT JOIN card_styles cs ON cs.style_id = d.style_id AND d.style_id != ''
    """

    def __init__(
        self,
        path: Path | str | None = None,
        *,
        dsn: str = "",
        pg_schema: str = "",
        init_schema: bool = True,
        connect_timeout: float = 5.0,
        pg_connect: Any = None,
    ) -> None:
        raw_dsn = str(dsn or "").strip()
        if not raw_dsn and isinstance(path, str) and path.strip().startswith(("postgresql://", "postgres://")):
            raw_dsn = path.strip()
            path = None

        self._lock = threading.RLock()
        self._connect_timeout = float(connect_timeout or 5.0)
        self._pg_connect_fn = pg_connect
        self._pg_conn: Any = None
        self._pg_last_used: float = 0.0
        self._draw_conn: sqlite3.Connection | None = None
        self._tx_depth: int = 0
        self.pg_schema = _validate_pg_schema(pg_schema)
        self.dsn = raw_dsn

        if self.dsn:
            self.backend = "postgres"
            self.path: Path | None = Path(path) if path else None
            self._init_pg(init_schema=init_schema)
        else:
            if path is None:
                raise ValueError("GachaStore requires either a SQLite path or a PostgreSQL dsn")
            self.backend = "sqlite"
            self.path = Path(path)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._connect() as conn:
                conn.executescript(_SCHEMA)
                for table, columns in _ADDED_COLUMNS.items():
                    have = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
                    for name, decl in columns.items():
                        if name not in have:
                            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
        self.ensure_builtin_styles()

    def _open_pg_conn(self, *, allow_create_schema: bool = False) -> Any:
        if self._pg_connect_fn is not None:
            conn = self._pg_connect_fn(self.dsn, row_factory=_pg_dual_row_factory)
        else:
            import psycopg

            conn = psycopg.connect(
                self.dsn,
                connect_timeout=int(max(1, round(self._connect_timeout))),
                row_factory=_pg_dual_row_factory,
            )
        if self.pg_schema:
            if allow_create_schema:
                try:
                    with conn.transaction():
                        conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{self.pg_schema}"')
                except Exception:
                    # Runtime roles may not have CREATE ON DATABASE when DBA pre-created the schema
                    pass
            with conn.transaction():
                conn.execute(f'SET search_path TO "{self.pg_schema}"')
        self._pg_last_used = time.monotonic()
        return conn

    def _init_pg(self, *, init_schema: bool = True) -> None:
        with self._lock:
            self._pg_conn = self._open_pg_conn(allow_create_schema=init_schema)
            if not init_schema:
                return
            with self._pg_conn.transaction():
                for stmt in _PG_SCHEMA_STATEMENTS:
                    self._pg_conn.execute(stmt)
                for table, columns in _PG_ADDED_COLUMNS.items():
                    rows = self._pg_conn.execute(
                        """SELECT column_name FROM information_schema.columns
                        WHERE table_schema = current_schema() AND table_name = %s""",
                        (table,),
                    ).fetchall()
                    have = {str(r[0]) for r in rows}
                    for name, decl in columns.items():
                        if name not in have:
                            self._pg_conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {name} {decl}")

    def _ensure_pg_conn_locked(self) -> Any:
        conn = self._pg_conn
        need_open = (
            conn is None
            or bool(getattr(conn, "closed", False))
            or bool(getattr(conn, "broken", False))
        )
        if not need_open and (time.monotonic() - self._pg_last_used) > _PG_IDLE_PING_SECONDS:
            try:
                conn.execute("SELECT 1").fetchone()
                conn.commit()
            except Exception:
                try:
                    conn.close()
                except Exception:
                    pass
                need_open = True
        if need_open:
            conn = self._open_pg_conn(allow_create_schema=False)
            self._pg_conn = conn
        return conn

    def close(self) -> None:
        with self._lock:
            if self._pg_conn is not None:
                try:
                    self._pg_conn.close()
                except Exception:
                    pass
                self._pg_conn = None

    @contextmanager
    def _connect(self) -> Iterator[Any]:
        with self._lock:
            if self.backend == "postgres":
                if self._tx_depth == 0:
                    conn = self._ensure_pg_conn_locked()
                else:
                    conn = self._pg_conn
                self._tx_depth += 1
                try:
                    with conn.transaction():
                        yield _PGConnAdapter(conn)
                    self._pg_last_used = time.monotonic()
                finally:
                    self._tx_depth -= 1
                return

            if self._draw_conn is not None:
                yield self._draw_conn
                return
            assert self.path is not None
            conn = sqlite3.connect(self.path)
            conn.row_factory = sqlite3.Row
            try:
                with conn:
                    yield conn
            finally:
                conn.close()

    # ── 卡面样式表（数据库驱动，内置仅保留三大常驻种子） ───────────────────

    def ensure_builtin_styles(self, now: str = "") -> None:
        ts = now or datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            for item in BUILTIN_PERMANENT_STYLES:
                conn.execute(
                    """INSERT INTO card_styles (
                        style_id, group_id, name, layout, config_json, custom_css,
                        html_template, source, archived, created_at, updated_at
                    ) VALUES (?, '', ?, ?, ?, ?, ?, 'builtin', 0, ?, ?)
                    ON CONFLICT (style_id) DO NOTHING""",
                    (
                        item["style_id"],
                        item["name"],
                        item["layout"],
                        _json_dumps(item["config"]),
                        item.get("custom_css", ""),
                        item.get("html_template", ""),
                        ts,
                        ts,
                    ),
                )

    def card_style(self, style_id: str) -> CardStyle | None:
        sid = str(style_id or "").strip()
        if not sid:
            return None
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM card_styles WHERE style_id = ?", (sid,)).fetchone()
        return CardStyle.from_row(row) if row else None

    def list_card_styles(self, group_id: str = "", *, include_archived: bool = False) -> list[CardStyle]:
        with self._connect() as conn:
            if include_archived:
                rows = conn.execute(
                    "SELECT * FROM card_styles WHERE group_id IN ('', ?) ORDER BY (source = 'builtin') DESC, created_at ASC",
                    (group_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM card_styles WHERE group_id IN ('', ?) AND archived = 0 ORDER BY (source = 'builtin') DESC, created_at ASC",
                    (group_id,),
                ).fetchall()
        return [CardStyle.from_row(r) for r in rows]

    def upsert_card_style(
        self,
        *,
        style_id: str,
        group_id: str = "",
        name: str,
        layout: str = "starlight",
        config: dict[str, Any] | None = None,
        custom_css: str = "",
        html_template: str = "",
        source: str = "curated",
        archived: bool = False,
        now: str = "",
    ) -> CardStyle:
        sid = str(style_id or "").strip() or uuid.uuid4().hex
        ts = now or datetime.now(timezone.utc).isoformat()
        cfg = dict(config or {})
        if name:
            cfg.setdefault("style_name", name.strip())
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO card_styles (
                    style_id, group_id, name, layout, config_json, custom_css,
                    html_template, source, archived, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(style_id) DO UPDATE SET
                    name = excluded.name,
                    layout = excluded.layout,
                    config_json = excluded.config_json,
                    custom_css = excluded.custom_css,
                    html_template = excluded.html_template,
                    archived = excluded.archived,
                    updated_at = excluded.updated_at""",
                (
                    sid,
                    group_id,
                    name.strip()[:24],
                    (layout or "starlight").strip(),
                    _json_dumps(cfg),
                    str(custom_css or "")[:6000],
                    str(html_template or "")[:24000],
                    source.strip() or "curated",
                    int(bool(archived)),
                    ts,
                    ts,
                ),
            )
            row = conn.execute("SELECT * FROM card_styles WHERE style_id = ?", (sid,)).fetchone()
        return CardStyle.from_row(row)

    def archive_card_style(self, style_id: str, *, archived: bool = True, now: str = "") -> None:
        ts = now or datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "UPDATE card_styles SET archived = ?, updated_at = ? WHERE style_id = ?",
                (int(bool(archived)), ts, style_id),
            )

    def set_deck_style(
        self,
        group_id: str,
        deck_id: str,
        *,
        style_id: str,
        layout: str = "",
        style_config: dict[str, Any] | None = None,
    ) -> Deck | None:
        cs = self.card_style(style_id)
        eff_layout = (layout or (cs.layout if cs else "") or "starlight").strip()
        eff_cfg = dict(style_config) if style_config is not None else (dict(cs.config) if cs else {})
        if cs:
            eff_cfg["style_id"] = cs.style_id
            eff_cfg.setdefault("style_name", cs.name)
            if cs.custom_css:
                eff_cfg["custom_css"] = cs.custom_css
            if cs.html_template:
                eff_cfg["html_template"] = cs.html_template
        with self._connect() as conn:
            conn.execute(
                "UPDATE decks SET style_id = ?, style = ?, style_config = ? WHERE group_id = ? AND deck_id = ?",
                (style_id, eff_layout, _json_dumps(eff_cfg), group_id, deck_id),
            )
        return self.deck(group_id, deck_id)

    # ── 卡组（V2） ────────────────────────────────────────────────────

    def create_deck(
        self,
        *,
        group_id: str,
        slug: str,
        name: str,
        subtitle: str = "",
        theme: str = "",
        kind: str = DECK_KIND_THEMED,
        source: str = "system",
        style: str = "starlight",
        style_id: str = "",
        style_config: dict[str, Any] | None = None,
        filter_spec: dict[str, Any] | None = None,
        caps: dict[str, Any] | None = None,
        status: str = DECK_STATUS_OPEN,
        is_default: bool = False,
        announced: bool = False,
        now: str = "",
        deck_id: str = "",
        expires_at: str = "",
    ) -> Deck:
        did = deck_id or uuid.uuid4().hex
        ts = now or datetime.utcnow().isoformat() + "+00:00"
        with self._connect() as conn:
            if is_default:
                conn.execute("UPDATE decks SET is_default = 0 WHERE group_id = ?", (group_id,))
            conn.execute(
                """INSERT INTO decks (
                    deck_id, group_id, slug, name, subtitle, theme, kind, source,
                    style, style_id, style_config, filter_json, caps_json, status, is_default,
                    announced, created_at, sealed_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    did,
                    group_id,
                    slug.strip().lower(),
                    name.strip(),
                    subtitle.strip(),
                    theme.strip(),
                    kind,
                    source,
                    style.strip() or "starlight",
                    style_id.strip(),
                    _json_dumps(style_config or {}),
                    _json_dumps(filter_spec or {}),
                    _json_dumps(caps or {}),
                    status,
                    int(bool(is_default)),
                    int(bool(announced)),
                    ts,
                    ts if status in (DECK_STATUS_SEALED, DECK_STATUS_ARCHIVED) else "",
                    expires_at.strip(),
                ),
            )
            if is_default:
                conn.execute(
                    """INSERT INTO group_settings (group_id, default_deck) VALUES (?, ?)
                    ON CONFLICT (group_id) DO UPDATE SET default_deck = excluded.default_deck""",
                    (group_id, did),
                )
            row = conn.execute(f"{self._DECK_JOIN_SQL} WHERE d.deck_id = ?", (did,)).fetchone()
        return Deck.from_row(row)

    def decks(self, group_id: str, *, include_warming: bool = False, only_open: bool = False) -> list[Deck]:
        with self._connect() as conn:
            if only_open:
                rows = conn.execute(
                    f"{self._DECK_JOIN_SQL} WHERE d.group_id = ? AND d.status = ? ORDER BY d.is_default DESC, d.created_at DESC",
                    (group_id, DECK_STATUS_OPEN),
                ).fetchall()
            elif include_warming:
                rows = conn.execute(
                    f"{self._DECK_JOIN_SQL} WHERE d.group_id = ? ORDER BY d.is_default DESC, d.created_at DESC",
                    (group_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"{self._DECK_JOIN_SQL} WHERE d.group_id = ? AND d.status != ? ORDER BY d.is_default DESC, d.created_at DESC",
                    (group_id, DECK_STATUS_WARMING),
                ).fetchall()
        order_rank = {
            DECK_STATUS_OPEN: 0,
            DECK_STATUS_SEALED: 1,
            DECK_STATUS_WARMING: 2,
            DECK_STATUS_ARCHIVED: 3,
        }
        perm_rank = {"core": 0, "bots": 1, "liaozhai": 2}
        result = [Deck.from_row(r) for r in rows]
        result.sort(
            key=lambda d: (
                0 if d.is_default else 1,
                order_rank.get(d.status, 9),
                0 if d.kind == DECK_KIND_THEMED else (1 if d.kind == DECK_KIND_CORE else 2),
                perm_rank.get(d.slug, 9) if d.kind == DECK_KIND_CORE else 0,
                d.created_at,
            )
        )
        return result

    def deck(self, group_id: str, deck_id: str) -> Deck | None:
        if not deck_id:
            return None
        with self._connect() as conn:
            row = conn.execute(
                f"{self._DECK_JOIN_SQL} WHERE d.group_id = ? AND d.deck_id = ?", (group_id, deck_id)
            ).fetchone()
        return Deck.from_row(row) if row else None

    def deck_by_slug(self, group_id: str, slug: str) -> Deck | None:
        s = (slug or "").strip().lower()
        if not s:
            return None
        with self._connect() as conn:
            row = conn.execute(
                f"{self._DECK_JOIN_SQL} WHERE d.group_id = ? AND LOWER(d.slug) = ?", (group_id, s)
            ).fetchone()
        return Deck.from_row(row) if row else None

    def find_deck(
        self,
        group_id: str,
        query: str,
        *,
        include_warming: bool = False,
        only_open: bool = False,
    ) -> Deck | None:
        q = str(query or "").strip()
        if not q:
            return None
        all_decks = self.decks(group_id, include_warming=include_warming, only_open=only_open)
        if not all_decks:
            return None
        ql = q.lower().lstrip("#＃")
        if ql.isdigit():
            idx = int(ql)
            if 1 <= idx <= len(all_decks):
                return all_decks[idx - 1]
        for d in all_decks:
            if d.deck_id.lower() == ql or d.slug.lower() == ql or d.name.lower() == ql:
                return d
        slug_aliases = {
            "主卡组": "core",
            "常驻": "core",
            "常驻群友": "core",
            "群友": "core",
            "bot": "bots",
            "bots": "bots",
            "机器人": "bots",
            "机魂": "bots",
            "聊斋": "liaozhai",
            "志异": "liaozhai",
            "聊斋志异": "liaozhai",
            "事件": "liaozhai",
            "奇闻": "liaozhai",
        }
        alias_slug = slug_aliases.get(ql)
        if alias_slug:
            for d in all_decks:
                if d.slug.lower() == alias_slug:
                    return d
        for d in all_decks:
            if ql in d.name.lower() or ql in d.slug.lower() or (d.subtitle and ql in d.subtitle.lower()):
                return d
        return None

    def default_deck(self, group_id: str) -> Deck | None:
        settings = self.group_settings(group_id)
        if settings.default_deck:
            d = self.deck(group_id, settings.default_deck)
            if d is not None and d.drawable:
                return d
        all_decks = self.decks(group_id)
        for d in all_decks:
            if d.is_default and d.drawable:
                return d
        for d in all_decks:
            if d.drawable:
                return d
        return all_decks[0] if all_decks else None

    def ensure_core_deck(self, group_id: str, now: str) -> Deck:
        existing = self.deck_by_slug(group_id, "core")
        if existing is not None:
            return existing
        self.ensure_builtin_styles(now)
        cs = self.card_style("core_starlight")
        has_drawable = any(d.drawable for d in self.decks(group_id))
        return self.create_deck(
            group_id=group_id,
            slug="core",
            name="常驻群友集",
            subtitle="仅含 R 卡 · 月白熟悉的真人群友常驻图鉴（不含 BOT）",
            theme="记录本群月白熟悉的真人群友真实个性、口头禅与日常梗，轻松可爱、生动传神",
            kind=DECK_KIND_CORE,
            source="system",
            style=cs.layout if cs else "starlight",
            style_id="core_starlight",
            style_config=dict(cs.config) if cs else {},
            filter_spec={"active_days": 45, "dormant_days": 60, "min_messages": 20, "min_lines": 8, "bot_policy": "exclude"},
            caps={"max_mood_cards": 0, "rarity_only": "R", "draw_weight": 30},
            status=DECK_STATUS_OPEN,
            is_default=not has_drawable,
            announced=True,
            now=now,
        )

    def ensure_bots_deck(self, group_id: str, now: str) -> Deck:
        existing = self.deck_by_slug(group_id, "bots")
        if existing is not None:
            return existing
        self.ensure_builtin_styles(now)
        cs = self.card_style("bots_cyber")
        return self.create_deck(
            group_id=group_id,
            slug="bots",
            name="常驻 BOT 集",
            subtitle="月白认识的群内 BOT · 熟悉出 R，有立绘再解锁 SR / SSR",
            theme="收录月白熟悉的本群 BOT 伙伴：熟悉后生成 R 卡，登记立绘后再自动绘制 SR 与 SSR 专属插画卡",
            kind=DECK_KIND_CORE,
            source="system",
            style=cs.layout if cs else "cyber_terminal",
            style_id="bots_cyber",
            style_config=dict(cs.config) if cs else {},
            filter_spec={"active_days": 60, "min_messages": 25, "min_lines": 10, "bot_policy": "only"},
            caps={"rarities_per_bot": ["R", "SR", "SSR"], "draw_weight": 20},
            status=DECK_STATUS_OPEN,
            is_default=False,
            announced=True,
            now=now,
        )

    def ensure_liaozhai_deck(self, group_id: str, now: str) -> Deck:
        existing = self.deck_by_slug(group_id, "liaozhai")
        if existing is not None:
            return existing
        self.ensure_builtin_styles(now)
        cs = self.card_style("liaozhai_relic")
        return self.create_deck(
            group_id=group_id,
            slug="liaozhai",
            name="聊斋志异",
            subtitle="常驻事件录 · 定期收录群聊小事件与奇闻（SR 起步）",
            theme="定期收录群聊中不足以独立成套、但妙趣横生的小事件、突发名场面与奇闻轶事（每件 1-2 张，SR 起步）",
            kind=DECK_KIND_CORE,
            source="system",
            style=cs.layout if cs else "museum_relic",
            style_id="liaozhai_relic",
            style_config=dict(cs.config) if cs else {},
            filter_spec={"event_pool": True, "min_rarity": "SR"},
            caps={"min_rarity": "SR", "cooldown_days": 3, "seen_bursts": [], "draw_weight": 15},
            status=DECK_STATUS_OPEN,
            is_default=False,
            announced=True,
            now=now,
        )

    def ensure_permanent_decks(self, group_id: str, now: str) -> tuple[Deck, Deck, Deck]:
        """Ensure all 3 permanent system decks exist: core (humans R), bots (familiar BOTs R/SR/SSR), liaozhai (mini-events SR+)."""
        core = self.ensure_core_deck(group_id, now)
        bots = self.ensure_bots_deck(group_id, now)
        liaozhai = self.ensure_liaozhai_deck(group_id, now)
        return core, bots, liaozhai

    def update_deck_caps(self, group_id: str, deck_id: str, patch: dict[str, Any]) -> None:
        d = self.deck(group_id, deck_id)
        if d is None:
            return
        merged = dict(d.caps or {})
        merged.update(patch)
        with self._connect() as conn:
            conn.execute(
                "UPDATE decks SET caps_json = ? WHERE group_id = ? AND deck_id = ?",
                (_json_dumps(merged), group_id, deck_id),
            )

    def set_deck_status(
        self,
        group_id: str,
        deck_id: str,
        status: str,
        *,
        now: str = "",
        make_default: bool = False,
        expires_at: str | None = None,
    ) -> Deck | None:
        with self._connect() as conn:
            is_closed = status in (DECK_STATUS_SEALED, DECK_STATUS_ARCHIVED)
            sealed_at = now if is_closed else ""
            if is_closed:
                conn.execute(
                    "UPDATE decks SET status = ?, sealed_at = ?, is_default = 0 WHERE group_id = ? AND deck_id = ?",
                    (status, sealed_at, group_id, deck_id),
                )
            else:
                if expires_at is not None:
                    conn.execute(
                        "UPDATE decks SET status = ?, sealed_at = '', expires_at = ? WHERE group_id = ? AND deck_id = ?",
                        (status, expires_at, group_id, deck_id),
                    )
                else:
                    conn.execute(
                        "UPDATE decks SET status = ?, sealed_at = '' WHERE group_id = ? AND deck_id = ?",
                        (status, group_id, deck_id),
                    )
            if make_default and status == DECK_STATUS_OPEN:
                conn.execute("UPDATE decks SET is_default = 0 WHERE group_id = ?", (group_id,))
                conn.execute("UPDATE decks SET is_default = 1 WHERE group_id = ? AND deck_id = ?", (group_id, deck_id))
                conn.execute(
                    """INSERT INTO group_settings (group_id, default_deck) VALUES (?, ?)
                    ON CONFLICT (group_id) DO UPDATE SET default_deck = excluded.default_deck""",
                    (group_id, deck_id),
                )
            elif is_closed:
                # Re-point group default_deck if the closed deck was previously default
                cur_def = conn.execute(
                    "SELECT default_deck FROM group_settings WHERE group_id = ?", (group_id,)
                ).fetchone()
                if cur_def and str(cur_def["default_deck"] or "") == deck_id:
                    fallback = conn.execute(
                        "SELECT deck_id FROM decks WHERE group_id = ? AND status = ? ORDER BY (kind = 'core') DESC, created_at DESC LIMIT 1",
                        (group_id, DECK_STATUS_OPEN),
                    ).fetchone()
                    new_def = str(fallback["deck_id"]) if fallback else ""
                    conn.execute(
                        "UPDATE group_settings SET default_deck = ? WHERE group_id = ?",
                        (new_def, group_id),
                    )
                    if new_def:
                        conn.execute("UPDATE decks SET is_default = 1 WHERE group_id = ? AND deck_id = ?", (group_id, new_def))
            row = conn.execute(
                f"{self._DECK_JOIN_SQL} WHERE d.group_id = ? AND d.deck_id = ?", (group_id, deck_id)
            ).fetchone()
        return Deck.from_row(row) if row else None

    def mark_deck_announced(self, group_id: str, deck_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE decks SET announced = 1 WHERE group_id = ? AND deck_id = ?",
                (group_id, deck_id),
            )

    def set_default_deck(self, group_id: str, deck_id: str) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE decks SET is_default = 0 WHERE group_id = ?", (group_id,))
            conn.execute("UPDATE decks SET is_default = 1 WHERE group_id = ? AND deck_id = ?", (group_id, deck_id))
            conn.execute(
                """INSERT INTO group_settings (group_id, default_deck) VALUES (?, ?)
                ON CONFLICT (group_id) DO UPDATE SET default_deck = excluded.default_deck""",
                (group_id, deck_id),
            )

    def set_last_organic_at(self, group_id: str, now: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO group_settings (group_id, last_organic_at) VALUES (?, ?)
                ON CONFLICT (group_id) DO UPDATE SET last_organic_at = excluded.last_organic_at""",
                (group_id, now),
            )

    def set_selected_deck(self, group_id: str, owner_id: str, deck_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO players (group_id, owner_id, selected_deck) VALUES (?, ?, ?)
                ON CONFLICT (group_id, owner_id) DO UPDATE SET selected_deck = excluded.selected_deck""",
                (group_id, owner_id, deck_id),
            )

    def resolve_active_deck(self, group_id: str, owner_id: str, *, allow_archived: bool = False) -> Deck | None:
        pl = self.player(group_id, owner_id)
        if pl.selected_deck:
            chosen = self.deck(group_id, pl.selected_deck)
            if chosen is not None and (allow_archived or chosen.drawable):
                return chosen
        return self.default_deck(group_id)

    def migrate_legacy_to_v2(self, group_id: str, now: str) -> dict[str, Any]:
        """Lossless V1 -> V2 migration for one group:

        - Creates archived `S0 · 创世典藏` (`style='legacy_classic'`, `status='archived'`).
        - Removes legacy cards that nobody owns (0 holders), keeping every owned card untouched.
        - Preserves all owned copies, stars, whispers, awakened SSRs, and fan_marks.
        - Creates fresh live `core` (`常驻群友集`) as default drawable deck.
        Idempotent: safe to call repeatedly.
        """
        existing_s0 = self.deck_by_slug(group_id, "s0")
        with self._connect() as conn:
            unassigned = conn.execute(
                "SELECT card_id, no FROM cards WHERE group_id = ? AND (deck_id IS NULL OR deck_id = '') ORDER BY no",
                (group_id,),
            ).fetchall()
        if not unassigned:
            core, _, _ = self.ensure_permanent_decks(group_id, now)
            return {"migrated": False, "kept": 0, "pruned": 0, "core_deck_id": core.deck_id}

        if existing_s0 is None:
            s0 = self.create_deck(
                group_id=group_id,
                slug="s0",
                name="S0 · 创世典藏",
                subtitle="一期图鉴绝版纪念（仅可查，不再可抽）",
                theme="一期创世经典图鉴留档",
                kind=DECK_KIND_LEGACY,
                source="legacy",
                style="legacy_classic",
                style_config={"badge": "S0 绝版"},
                status=DECK_STATUS_ARCHIVED,
                is_default=False,
                announced=True,
                now=now,
            )
        else:
            s0 = existing_s0

        kept = 0
        pruned = 0
        with self._connect() as conn:
            owned_ids = {
                str(r[0])
                for r in conn.execute(
                    "SELECT DISTINCT card_id FROM owned WHERE group_id = ? AND copies > 0",
                    (group_id,),
                ).fetchall()
            }
            seq_row = conn.execute(
                "SELECT COALESCE(MAX(deck_seq), 0) FROM cards WHERE group_id = ? AND deck_id = ?",
                (group_id, s0.deck_id),
            ).fetchone()
            seq = int(seq_row[0] or 0)
            for row in unassigned:
                cid = str(row["card_id"])
                if cid in owned_ids:
                    seq += 1
                    conn.execute(
                        "UPDATE cards SET deck_id = ?, deck_seq = ? WHERE card_id = ?",
                        (s0.deck_id, seq, cid),
                    )
                    kept += 1
                else:
                    conn.execute("DELETE FROM offers WHERE give_card = ? OR want_card = ?", (cid, cid))
                    conn.execute("DELETE FROM art_jobs WHERE card_id = ? AND status = 'pending'", (cid,))
                    conn.execute("DELETE FROM cards WHERE card_id = ?", (cid,))
                    pruned += 1

        core, _, _ = self.ensure_permanent_decks(group_id, now)
        self.ensure_charges_enabled_at(group_id, now)
        return {
            "migrated": True,
            "s0_deck_id": s0.deck_id,
            "core_deck_id": core.deck_id,
            "kept": kept,
            "pruned": pruned,
        }

    # ── 卡池 ──────────────────────────────────────────────────────────

    def add_card(
        self,
        *,
        group_id: str,
        subject_id: str,
        subject_name: str,
        subject_uid: str,
        rarity: str,
        title: str,
        skill_name: str,
        skill_text: str,
        note: str,
        stats: dict[str, Any],
        now: str,
        kind: str = KIND_MEMBER,
        quote: str = "",
        cast_ids: list[str] | None = None,
        cast_names: list[str] | None = None,
        supply: int = 0,
        issued: int = 0,
        base_card: str = "",
        deck_id: str = "",
        deck_seq: int = 0,
        card_type: str = "",
        related_ids: list[str] | None = None,
        related_names: list[str] | None = None,
        tags: list[str] | None = None,
        dormant: bool = False,
        art_prompt: str = "",
        style_override: dict[str, Any] | None = None,
        art_meta: dict[str, Any] | None = None,
    ) -> Card:
        rel_ids = list(related_ids or [])
        rel_names = list(related_names or [])
        if not rel_ids and subject_id:
            rel_ids = [subject_id]
        if not rel_names and subject_name and kind != KIND_MOMENT:
            rel_names = [subject_name]
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(no), 0) + 1 FROM cards WHERE group_id = ?", (group_id,)
            ).fetchone()
            seq = int(deck_seq or 0)
            if deck_id and seq <= 0 and kind != KIND_AWAKENED:
                srow = conn.execute(
                    "SELECT COALESCE(MAX(deck_seq), 0) + 1 FROM cards WHERE group_id = ? AND deck_id = ? AND kind != ?",
                    (group_id, deck_id, KIND_AWAKENED),
                ).fetchone()
                seq = int(srow[0] or 1)
            card = Card(
                card_id=uuid.uuid4().hex,
                group_id=group_id,
                no=int(row[0]),
                subject_id=subject_id,
                subject_name=subject_name,
                subject_uid=subject_uid,
                rarity=rarity,
                title=title,
                skill_name=skill_name,
                skill_text=skill_text,
                note=note,
                stats=dict(stats),
                minted_at=now,
                kind=kind,
                quote=quote,
                cast_ids=list(cast_ids or []),
                cast_names=list(cast_names or []),
                supply=supply,
                issued=issued,
                base_card=base_card,
                deck_id=deck_id,
                deck_seq=seq,
                card_type=card_type or kind,
                related_ids=rel_ids,
                related_names=rel_names,
                tags=list(tags or []),
                dormant=bool(dormant),
                art_prompt=art_prompt,
                style_override=dict(style_override or {}),
                art_meta=dict(art_meta or {}),
            )
            conn.execute(
                """INSERT INTO cards (
                    card_id, group_id, no, subject_id, subject_name,
                    subject_uid, rarity, title, skill_name, skill_text, note, stats, minted_at,
                    kind, quote, cast_ids, cast_names, supply, issued, art, base_card,
                    deck_id, deck_seq, card_type, related_ids, related_names, tags, dormant, art_prompt,
                    style_override, art_meta
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    card.card_id,
                    card.group_id,
                    card.no,
                    card.subject_id,
                    card.subject_name,
                    card.subject_uid,
                    card.rarity,
                    card.title,
                    card.skill_name,
                    card.skill_text,
                    card.note,
                    _json_dumps(card.stats),
                    card.minted_at,
                    card.kind,
                    card.quote,
                    _json_dumps(card.cast_ids),
                    _json_dumps(card.cast_names),
                    card.supply,
                    card.issued,
                    card.base_card,
                    card.deck_id,
                    card.deck_seq,
                    card.card_type,
                    _json_dumps(card.related_ids),
                    _json_dumps(card.related_names),
                    _json_dumps(card.tags),
                    int(card.dormant),
                    card.art_prompt,
                    _json_dumps(card.style_override),
                    _json_dumps(card.art_meta),
                ),
            )
        return card

    def set_dormant(self, card_id: str, dormant: bool) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE cards SET dormant = ? WHERE card_id = ?", (int(bool(dormant)), card_id))

    def set_card_style_override(self, card_id: str, override: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE cards SET style_override = ? WHERE card_id = ?",
                (_json_dumps(override or {}), card_id),
            )

    def unpainted_art_card_ids(self, group_id: str) -> set[str]:
        """Cards whose own background illustration job (`deck_art`/`moment`) has not finished painting yet."""
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT DISTINCT aj.card_id
                FROM art_jobs aj
                JOIN cards c ON c.card_id = aj.card_id
                WHERE aj.group_id = ? AND aj.kind NOT IN (?, ?) AND aj.status IN ('pending', 'failed')
                  AND c.art = ''""",
                (group_id, KIND_AWAKENED, KIND_SSP_UPGRADE),
            ).fetchall()
        return {str(r[0]) for r in rows if r[0]}

    def visible_cards(self, group_id: str, viewer_id: str, *, deck_id: str = "") -> list[Card]:
        """某人在图鉴里看得到的卡：别人专属的觉醒卡/个人SP卡、未持有的休眠卡与尚未画完插画的卡不算进收集目标。"""
        mine = {item.card.card_id for item in self.collection(group_id, viewer_id)}
        unpainted = self.unpainted_art_card_ids(group_id)
        pool = self.cards(group_id, deck_id=deck_id)
        return [
            card
            for card in pool
            if (card.kind != KIND_AWAKENED or card.card_id in mine)
            and (card.kind != KIND_PERSONAL_SP or card.subject_id == viewer_id or card.card_id in mine)
            and (not card.dormant or card.card_id in mine)
            and (card.card_id not in unpainted or card.card_id in mine)
        ]

    def ssr_for_base(self, group_id: str, base_card: str) -> Card | None:
        """常驻 R 卡满 3★ 对应的全群唯一共享 SSR 典藏卡（已生成过则后续满星直接复用同一张）。"""
        if not base_card:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM cards WHERE group_id = ? AND kind = ? AND base_card = ? ORDER BY minted_at ASC, no ASC LIMIT 1",
                (group_id, KIND_AWAKENED, base_card),
            ).fetchone()
        return Card.from_row(row) if row else None

    def max_star_owner_ids(self, group_id: str, card_id: str) -> list[str]:
        """本群中已将某张卡升至满星（>= MAX_STARS）的所有持有人 owner_id。"""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT owner_id FROM owned WHERE group_id = ? AND card_id = ? AND stars >= ? ORDER BY first_at ASC",
                (group_id, card_id, MAX_STARS),
            ).fetchall()
        return [str(r["owner_id"]) for r in rows]

    def awakened_from(self, group_id: str, owner_id: str, base_card: str) -> Card | None:
        """这个人手里的某张常驻卡对应的满星赠予 SSR 卡（兼容旧调用名）。"""
        for item in self.collection(group_id, owner_id):
            if item.card.kind == KIND_AWAKENED and item.card.base_card == base_card:
                return item.card
        return None

    def set_art_prompt(self, card_id: str, art_prompt: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE cards SET art_prompt = ? WHERE card_id = ?",
                (str(art_prompt or ""), card_id),
            )

    def set_art(
        self,
        card_id: str,
        name: str,
        *,
        likeness: bool = False,
        art_meta: dict[str, Any] | None = None,
    ) -> None:
        """给卡挂上插画与生图元数据；``name`` 为空串就是撤下插画。"""
        with self._connect() as conn:
            if art_meta is not None:
                conn.execute(
                    "UPDATE cards SET art = ?, art_likeness = ?, art_meta = ? WHERE card_id = ?",
                    (name, int(bool(name) and likeness), _json_dumps(art_meta), card_id),
                )
            else:
                conn.execute(
                    "UPDATE cards SET art = ?, art_likeness = ? WHERE card_id = ?",
                    (name, int(bool(name) and likeness), card_id),
                )

    def likeness_art(self, group_id: str, subject_id: str) -> list[Card]:
        """本群里照这个人本人形象画了插画的卡。"""
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT * FROM cards WHERE group_id = ? AND subject_id = ? AND art != ''
                AND art_likeness = 1""",
                (group_id, subject_id),
            ).fetchall()
        return [Card.from_row(row) for row in rows]

    # ── 「画我」的同意 ────────────────────────────────────────────────

    def set_likeness_consent(self, group_id: str, subject_id: str, grant_id: str, now: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO likeness_consent (group_id, subject_id, grant_id, at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (group_id, subject_id) DO UPDATE SET
                    grant_id = excluded.grant_id,
                    at = excluded.at""",
                (group_id, subject_id, grant_id, now),
            )

    def likeness_consent(self, group_id: str, subject_id: str) -> str:
        """这个人在本群同意「画我」时那条视觉授权的编号；没同意是空串。"""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT grant_id FROM likeness_consent WHERE group_id = ? AND subject_id = ?",
                (group_id, subject_id),
            ).fetchone()
        return str(row[0]) if row else ""

    def clear_likeness_consent(self, group_id: str, subject_id: str) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM likeness_consent WHERE group_id = ? AND subject_id = ?",
                (group_id, subject_id),
            )
        return cursor.rowcount > 0

    def set_likeness_denied(self, group_id: str, subject_id: str, now: str) -> None:
        self.set_likeness_consent(group_id, subject_id, "__denied__", now)

    def likeness_denied(self, group_id: str, subject_id: str) -> bool:
        return self.likeness_consent(group_id, subject_id) == "__denied__"

    def update_card_copy(
        self,
        card_id: str,
        *,
        subject_name: str,
        title: str,
        skill_name: str,
        skill_text: str,
        note: str,
        stats: dict[str, Any],
        now: str,
        quote: str | None = None,
        tags: list[str] | None = None,
    ) -> None:
        """Refresh an existing card's text & metadata in place while preserving its number, copies, and stars."""
        with self._connect() as conn:
            if quote is not None and tags is not None:
                conn.execute(
                    """UPDATE cards
                    SET subject_name = ?, title = ?, skill_name = ?, skill_text = ?, note = ?,
                        stats = ?, quote = ?, tags = ?, minted_at = ?
                    WHERE card_id = ?""",
                    (
                        subject_name,
                        title,
                        skill_name,
                        skill_text,
                        note,
                        _json_dumps(stats),
                        quote,
                        _json_dumps(tags),
                        now,
                        card_id,
                    ),
                )
            else:
                conn.execute(
                    """UPDATE cards
                    SET subject_name = ?, title = ?, skill_name = ?, skill_text = ?, note = ?, stats = ?, minted_at = ?
                    WHERE card_id = ?""",
                    (
                        subject_name,
                        title,
                        skill_name,
                        skill_text,
                        note,
                        _json_dumps(stats),
                        now,
                        card_id,
                    ),
                )

    _EDITABLE_CARD_COLUMNS: dict[str, bool] = {
        "subject_name": False,
        "title": False,
        "skill_name": False,
        "skill_text": False,
        "note": False,
        "quote": False,
        "tags": True,
        "style_override": True,
    }

    def edit_card_fields(
        self,
        group_id: str,
        card_id: str,
        *,
        patch: dict[str, Any],
    ) -> Card | None:
        """Edit whitelisted editorial/visual fields of an existing card in place (preserving no, rarity, supply, copies, stars)."""
        assignments: list[str] = []
        values: list[Any] = []
        for col, is_json in self._EDITABLE_CARD_COLUMNS.items():
            if col not in patch:
                continue
            assignments.append(f"{col} = ?")
            values.append(_json_dumps(patch[col]) if is_json else patch[col])
        if not assignments:
            return self.card(group_id, card_id)
        values.extend([group_id, card_id])
        with self._connect() as conn:
            conn.execute(
                f"UPDATE cards SET {', '.join(assignments)} WHERE group_id = ? AND card_id = ?",
                tuple(values),
            )
        return self.card(group_id, card_id)

    def clear_card_owned_notes(
        self,
        group_id: str,
        card_id: str,
        *,
        keyword: str = "",
    ) -> int:
        """Clear (all or keyword-matching) star-up whispers stored on holders' owned rows for a card."""
        kw = str(keyword or "").strip().lower()
        updated = 0
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT owner_id, notes FROM owned WHERE group_id = ? AND card_id = ?",
                (group_id, card_id),
            ).fetchall()
            for r in rows:
                cur_notes = _json_list(r["notes"])
                if not cur_notes:
                    continue
                if kw:
                    new_notes = [n for n in cur_notes if kw not in str(n).lower()]
                else:
                    new_notes = []
                if new_notes != cur_notes:
                    conn.execute(
                        "UPDATE owned SET notes = ? WHERE group_id = ? AND owner_id = ? AND card_id = ?",
                        (_json_dumps(new_notes), group_id, str(r["owner_id"]), card_id),
                    )
                    updated += 1
        return updated

    def personal_sp_card(self, group_id: str, deck_id: str, subject_id: str) -> Card | None:
        """查询某玩家在指定卡组中唯一的个人专属 SP/SSP 卡。"""
        with self._connect() as conn:
            row = conn.execute(
                """SELECT * FROM cards
                WHERE group_id = ? AND deck_id = ? AND subject_id = ? AND kind = ?
                ORDER BY no ASC LIMIT 1""",
                (group_id, deck_id, subject_id, KIND_PERSONAL_SP),
            ).fetchone()
        return Card.from_row(row) if row else None

    def upgrade_card_rarity(
        self,
        group_id: str,
        card_id: str,
        *,
        rarity: str,
        title: str | None = None,
        tags: list[str] | None = None,
    ) -> Card | None:
        """原地升级卡片稀有度（例如满 3★ 的元旦专属 SP 卡自动进阶为 SSP），保留编号、星级、份数与悄悄话。"""
        assignments = ["rarity = ?"]
        values: list[Any] = [str(rarity).strip().upper()]
        if title is not None and title.strip():
            assignments.append("title = ?")
            values.append(title.strip()[:32])
        if tags is not None:
            assignments.append("tags = ?")
            values.append(_json_dumps([str(t).strip()[:16] for t in tags if str(t).strip()][:4]))
        values.extend([group_id, card_id])
        with self._connect() as conn:
            conn.execute(
                f"UPDATE cards SET {', '.join(assignments)} WHERE group_id = ? AND card_id = ?",
                tuple(values),
            )
        return self.card(group_id, card_id)

    def is_top_collector(self, group_id: str, owner_id: str, *, min_cards: int = 3) -> bool:
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT owner_id, COUNT(DISTINCT card_id) AS cnt
                FROM owned WHERE group_id = ? AND copies > 0
                GROUP BY owner_id ORDER BY cnt DESC""",
                (group_id,),
            ).fetchall()
        if not rows:
            return False
        top_cnt = int(rows[0]["cnt"])
        if top_cnt < min_cards:
            return False
        return any(str(r["owner_id"]) == owner_id and int(r["cnt"]) == top_cnt for r in rows)

    def grant(self, *, group_id: str, owner_id: str, card_id: str, now: str) -> None:
        """直接把一份卡放进某人的收藏（觉醒卡生来就是他的）。"""
        with self._connect() as conn:
            _give(conn, group_id, owner_id, card_id, now)

    # ── 画图任务 ──────────────────────────────────────────────────────

    def add_art_job(
        self,
        *,
        group_id: str,
        kind: str,
        card_id: str,
        now: str,
        owner_id: str = "",
        owner_name: str = "",
    ) -> str:
        job_id = uuid.uuid4().hex
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO art_jobs (job_id, group_id, kind, card_id, owner_id, owner_name,
                    status, attempts, created_at) VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, ?)""",
                (job_id, group_id, kind, card_id, owner_id, owner_name, now),
            )
        return job_id

    def pending_art_job(self, group_id: str, owner_id: str, card_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                """SELECT 1 FROM art_jobs WHERE group_id = ? AND owner_id = ? AND card_id = ?
                AND status = 'pending'""",
                (group_id, owner_id, card_id),
            ).fetchone()
        return row is not None

    def pending_art_job_for_card(self, group_id: str, card_id: str, *, kind: str = "") -> bool:
        with self._connect() as conn:
            if kind:
                row = conn.execute(
                    "SELECT 1 FROM art_jobs WHERE group_id = ? AND card_id = ? AND kind = ? AND status = 'pending'",
                    (group_id, card_id, kind),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT 1 FROM art_jobs WHERE group_id = ? AND card_id = ? AND status = 'pending'",
                    (group_id, card_id),
                ).fetchone()
        return row is not None

    def next_art_job(self) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM art_jobs WHERE status = 'pending' ORDER BY created_at LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def art_job_tried(self, job_id: str, *, status: str = "pending") -> int:
        """记一次尝试并更新状态，返回累计尝试次数。"""
        with self._connect() as conn:
            conn.execute(
                "UPDATE art_jobs SET attempts = attempts + 1, status = ? WHERE job_id = ?",
                (status, job_id),
            )
            row = conn.execute(
                "SELECT attempts FROM art_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
        return int(row[0]) if row else 0

    def finish_art_job(self, job_id: str, status: str) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE art_jobs SET status = ? WHERE job_id = ?", (status, job_id))

    def pending_deck_art_count(self, group_id: str, deck_id: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                """SELECT COUNT(*) FROM art_jobs aj
                JOIN cards c ON c.card_id = aj.card_id
                WHERE aj.group_id = ? AND c.deck_id = ? AND aj.status = 'pending'""",
                (group_id, deck_id),
            ).fetchone()
        return int(row[0] or 0) if row else 0

    def cards(self, group_id: str, *, deck_id: str = "") -> list[Card]:
        with self._connect() as conn:
            if deck_id:
                rows = conn.execute(
                    "SELECT * FROM cards WHERE group_id = ? AND deck_id = ? ORDER BY deck_seq ASC, no ASC",
                    (group_id, deck_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM cards WHERE group_id = ? ORDER BY no", (group_id,)
                ).fetchall()
        return [Card.from_row(row) for row in rows]

    def drawable_cards(
        self,
        group_id: str,
        *,
        deck_id: str = "",
        exclude_owned_limited_for: str = "",
    ) -> list[Card]:
        """公共抽卡池：排除专属觉醒卡、休眠卡以及已归档/预热中卡组；若指定玩家，跳过其已持有的限量卡。"""
        if deck_id:
            d = self.deck(group_id, deck_id)
            if d is not None and not d.drawable:
                return []
            raw = self.cards(group_id, deck_id=deck_id)
        else:
            blocked_decks = {
                d.deck_id
                for d in self.decks(group_id, include_warming=True)
                if not d.drawable
            }
            raw = [c for c in self.cards(group_id) if not c.deck_id or c.deck_id not in blocked_decks]

        unpainted = self.unpainted_art_card_ids(group_id)
        base = [
            card
            for card in raw
            if card.kind not in {KIND_AWAKENED, KIND_PERSONAL_SP}
            and not card.dormant
            and card.card_id not in unpainted
        ]
        if not exclude_owned_limited_for or not base:
            return base
        owned_ids = {
            item.card.card_id
            for item in self.collection(group_id, exclude_owned_limited_for)
            if item.copies > 0
        }
        if not owned_ids:
            return base
        filtered = [card for card in base if not (card.supply > 0 and card.card_id in owned_ids)]
        return filtered if any(not card.sold_out for card in filtered) else base

    def card(self, group_id: str, card_id: str) -> Card | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM cards WHERE group_id = ? AND card_id = ?", (group_id, card_id)
            ).fetchone()
        return Card.from_row(row) if row else None

    def card_of(self, group_id: str, subject_id: str, *, deck_id: str = "") -> Card | None:
        """这个人的常驻卡（若未指定 deck_id，优先返回常驻活水池中的新卡，其次回退 S0 老卡）。"""
        core = None if deck_id else self.deck_by_slug(group_id, "core")
        with self._connect() as conn:
            if deck_id:
                row = conn.execute(
                    """SELECT * FROM cards WHERE group_id = ? AND subject_id = ? AND kind = ? AND deck_id = ?
                    ORDER BY no LIMIT 1""",
                    (group_id, subject_id, KIND_MEMBER, deck_id),
                ).fetchone()
                return Card.from_row(row) if row else None
            if core is not None:
                row = conn.execute(
                    """SELECT * FROM cards WHERE group_id = ? AND subject_id = ? AND kind = ? AND deck_id = ?
                    ORDER BY no LIMIT 1""",
                    (group_id, subject_id, KIND_MEMBER, core.deck_id),
                ).fetchone()
                if row is not None:
                    return Card.from_row(row)
            row = conn.execute(
                """SELECT * FROM cards WHERE group_id = ? AND subject_id = ? AND kind = ?
                ORDER BY no LIMIT 1""",
                (group_id, subject_id, KIND_MEMBER),
            ).fetchone()
        return Card.from_row(row) if row else None

    def subjects_with_cards(self, group_id: str, *, deck_id: str = "") -> set[str]:
        with self._connect() as conn:
            if deck_id:
                rows = conn.execute(
                    "SELECT DISTINCT subject_id FROM cards WHERE group_id = ? AND kind = ? AND deck_id = ?",
                    (group_id, KIND_MEMBER, deck_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT DISTINCT subject_id FROM cards WHERE group_id = ? AND kind = ? AND subject_id != ''",
                    (group_id, KIND_MEMBER),
                ).fetchall()
        return {row[0] for row in rows if row[0]}

    def last_minted(self, group_id: str, kind: str, subject_id: str = "") -> str:
        """某类卡（可限定某个人）最近一次发行的时间，没有则为空串。"""
        sql = "SELECT MAX(minted_at) FROM cards WHERE group_id = ? AND kind = ?"
        params: tuple[str, ...] = (group_id, kind)
        if subject_id:
            sql += " AND subject_id = ?"
            params += (subject_id,)
        with self._connect() as conn:
            row = conn.execute(sql, params).fetchone()
        return str(row[0] or "")

    # ── 群设置 ────────────────────────────────────────────────────────

    def group_settings(self, group_id: str) -> GroupSettings:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT default_deck, last_organic_at, charges_enabled_at FROM group_settings WHERE group_id = ?",
                (group_id,),
            ).fetchone()
        if row is None:
            return GroupSettings()
        return GroupSettings(
            default_deck=str(row["default_deck"] or ""),
            last_organic_at=str(row["last_organic_at"] or ""),
            charges_enabled_at=str(row["charges_enabled_at"] or ""),
        )

    def ensure_charges_enabled_at(self, group_id: str, now: str) -> str:
        """Lazily record the UTC timestamp when this group started the 3-bucket charge system."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT charges_enabled_at FROM group_settings WHERE group_id = ?",
                (group_id,),
            ).fetchone()
            existing = str(row["charges_enabled_at"] or "").strip() if row else ""
            if existing:
                return existing
            conn.execute(
                """INSERT INTO group_settings (group_id, charges_enabled_at) VALUES (?, ?)
                ON CONFLICT (group_id) DO UPDATE SET
                    charges_enabled_at = CASE
                        WHEN group_settings.charges_enabled_at = '' THEN excluded.charges_enabled_at
                        ELSE group_settings.charges_enabled_at
                    END""",
                (group_id, now),
            )
        return now

    def group_bonus_grants(self, group_id: str) -> list[dict[str, Any]]:
        """Return the ordered list of group-wide independent bonus draw grants."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT bonus_grants FROM group_settings WHERE group_id = ?",
                (group_id,),
            ).fetchone()
        if row is None:
            return []
        return _json_objects(row["bonus_grants"])

    def grant_group_bonus_charges(
        self,
        group_id: str,
        *,
        grant_id: str,
        amount: int,
        label: str = "",
        now: str = "",
    ) -> dict[str, Any]:
        """Idempotently grant `+amount` independent bonus draw charges to EVERY member in `group_id`.

        Existing rows in `players` are credited immediately; members who haven't drawn yet
        automatically claim the grant from `group_settings.bonus_grants` on their first
        `/次数` or `/抽卡`, never double-credited and never capped by the 3 regular buckets.
        """
        gid = str(grant_id or "").strip()
        amt = int(amount)
        if not gid or amt <= 0:
            raise ValueError("grant_id must be non-empty and amount must be positive")
        now_iso = now or datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            gs = conn.execute(
                "SELECT bonus_grants FROM group_settings WHERE group_id = ?",
                (group_id,),
            ).fetchone()
            grants = _json_objects(gs["bonus_grants"]) if gs is not None else []
            if any(str(g.get("id") or "").strip() == gid for g in grants):
                return {
                    "already_granted": True,
                    "grant_id": gid,
                    "amount": amt,
                    "label": label,
                    "updated_players": 0,
                }
            grants.append({"id": gid, "amount": amt, "label": label, "at": now_iso})
            grants_json = _json_dumps(grants)
            conn.execute(
                """INSERT INTO group_settings (group_id, bonus_grants) VALUES (?, ?)
                ON CONFLICT (group_id) DO UPDATE SET bonus_grants = excluded.bonus_grants""",
                (group_id, grants_json),
            )
            rows = conn.execute(
                "SELECT owner_id, bonus_charges, claimed_bonus_grants FROM players WHERE group_id = ?",
                (group_id,),
            ).fetchall()
            updated = 0
            for row in rows:
                claimed = _json_list(row["claimed_bonus_grants"])
                if gid in claimed:
                    continue
                claimed.append(gid)
                new_bonus = max(0, int(row["bonus_charges"] or 0)) + amt
                conn.execute(
                    """UPDATE players
                    SET bonus_charges = ?, claimed_bonus_grants = ?
                    WHERE group_id = ? AND owner_id = ?""",
                    (new_bonus, _json_dumps(claimed), group_id, row["owner_id"]),
                )
                updated += 1
        return {
            "already_granted": False,
            "grant_id": gid,
            "amount": amt,
            "label": label,
            "updated_players": updated,
        }

    def high_star_owned(self, group_id: str, *, limit: int = 40) -> list[tuple[str, int, int, list[str]]]:
        """Return distinct (card_id, copies, stars, notes) rows with stars >= 2 for render cache pre-warming."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT card_id, copies, stars, notes FROM owned WHERE group_id = ? AND stars >= 2 ORDER BY stars DESC, first_at DESC LIMIT ?",
                (group_id, max(1, int(limit))),
            ).fetchall()
        out: list[tuple[str, int, int, list[str]]] = []
        for r in rows:
            out.append((str(r["card_id"]), int(r["copies"] or 1), int(r["stars"] or 2), _json_list(r["notes"])))
        return out

    # ── 哪些群在玩 ────────────────────────────────────────────────────

    def mark_playing(self, group_id: str, now: str) -> None:
        """有人在这个群里 /抽卡 过，这个群才算开张，后台才会给这里的人画卡。"""
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO playing (group_id, since) VALUES (?, ?) ON CONFLICT (group_id) DO NOTHING",
                (group_id, now),
            )

    def playing_groups(self) -> set[str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT group_id FROM playing").fetchall()
        return {row[0] for row in rows}

    # ── 退出与加入 ────────────────────────────────────────────────────

    def opt_out(self, group_id: str, subject_id: str, now: str) -> int:
        """退出图鉴：删掉本群里画了这个人的所有卡（包括他出演的名场面），
        连同所有人手里的那几张；「画我」的同意也一并删掉。返回删掉的张数。"""
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO opted_out (group_id, subject_id, at) VALUES (?, ?, ?)
                ON CONFLICT (group_id, subject_id) DO UPDATE SET at = excluded.at""",
                (group_id, subject_id, now),
            )
            for table in ("likeness_consent", "fan_marks"):
                conn.execute(
                    f"DELETE FROM {table} WHERE group_id = ? AND subject_id = ?",
                    (group_id, subject_id),
                )
            rows = conn.execute("SELECT * FROM cards WHERE group_id = ?", (group_id,)).fetchall()
            ids = [row["card_id"] for row in rows if Card.from_row(row).involves(subject_id)]
            for card_id in ids:
                conn.execute("DELETE FROM owned WHERE card_id = ?", (card_id,))
                conn.execute(
                    "DELETE FROM offers WHERE give_card = ? OR want_card = ?", (card_id,) * 2
                )
                conn.execute("DELETE FROM cards WHERE card_id = ?", (card_id,))
        return len(ids)

    def opt_in(self, group_id: str, subject_id: str) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM opted_out WHERE group_id = ? AND subject_id = ?",
                (group_id, subject_id),
            )
        return cursor.rowcount > 0

    def opted_out(self, group_id: str) -> set[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT subject_id FROM opted_out WHERE group_id = ?", (group_id,)
            ).fetchall()
        return {row[0] for row in rows}

    # ── 抽卡与收藏 ────────────────────────────────────────────────────

    @staticmethod
    def _charges_from_row(row: sqlite3.Row | None) -> ChargeState:
        if row is None:
            return ChargeState(initialized=False)
        keys = set(row.keys())
        bonus = max(0, int(row["bonus_charges"])) if "bonus_charges" in keys and row["bonus_charges"] is not None else 0
        astral_shards = (
            max(0, int(row["astral_shards"]))
            if "astral_shards" in keys and row["astral_shards"] is not None
            else 0
        )
        claimed = tuple(_json_list(row["claimed_bonus_grants"])) if "claimed_bonus_grants" in keys else ()
        init_flag = bool(int(row["charges_init"])) if "charges_init" in keys else False
        if not init_flag:
            return ChargeState(
                bonus=bonus,
                claimed_bonus_ids=claimed,
                astral_shards=astral_shards,
                initialized=False,
            )
        return ChargeState(
            regen=int(row["regen_charges"]) if "regen_charges" in keys else REGEN_MAX,
            regen_anchor_at=str(row["regen_anchor_at"] or "") if "regen_anchor_at" in keys else "",
            daily_chat=int(row["daily_chat_charges"]) if "daily_chat_charges" in keys else 0,
            last_chat_day=str(row["last_chat_day"] or "") if "last_chat_day" in keys else "",
            bot_interact=int(row["bot_interact_charges"]) if "bot_interact_charges" in keys else 0,
            last_interact_day=str(row["last_interact_day"] or "") if "last_interact_day" in keys else "",
            bonus=bonus,
            claimed_bonus_ids=claimed,
            astral_shards=astral_shards,
            initialized=True,
        )

    def player(self, group_id: str, owner_id: str) -> Player:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM players WHERE group_id = ? AND owner_id = ?", (group_id, owner_id)
            ).fetchone()
        if row is None:
            return Player()
        keys = set(row.keys())
        return Player(
            draw_date=row["draw_date"],
            draws_today=int(row["draws_today"]),
            total=int(row["total"]),
            pity=int(row["pity"]),
            selected_deck=str(row["selected_deck"] or "") if "selected_deck" in keys else "",
            charges=self._charges_from_row(row),
        )

    def save_player_charges(
        self,
        group_id: str,
        owner_id: str,
        charges: ChargeState,
        *,
        name: str = "",
    ) -> None:
        """Persist settled charges (including independent bonus bucket & astral shards) for a player."""
        claimed_json = _json_dumps(list(charges.claimed_bonus_ids))
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO players (
                    group_id, owner_id, name,
                    charges_init, regen_charges, regen_anchor_at,
                    daily_chat_charges, last_chat_day,
                    bot_interact_charges, last_interact_day,
                    bonus_charges, claimed_bonus_grants, astral_shards
                ) VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (group_id, owner_id) DO UPDATE SET
                    name = CASE WHEN excluded.name != '' THEN excluded.name ELSE players.name END,
                    charges_init = 1,
                    regen_charges = excluded.regen_charges,
                    regen_anchor_at = excluded.regen_anchor_at,
                    daily_chat_charges = excluded.daily_chat_charges,
                    last_chat_day = excluded.last_chat_day,
                    bot_interact_charges = excluded.bot_interact_charges,
                    last_interact_day = excluded.last_interact_day,
                    bonus_charges = excluded.bonus_charges,
                    claimed_bonus_grants = excluded.claimed_bonus_grants,
                    astral_shards = excluded.astral_shards""",
                (
                    group_id,
                    owner_id,
                    name,
                    charges.regen,
                    charges.regen_anchor_at,
                    charges.daily_chat,
                    charges.last_chat_day,
                    charges.bot_interact,
                    charges.last_interact_day,
                    max(0, int(charges.bonus)),
                    claimed_json,
                    max(0, int(charges.astral_shards)),
                ),
            )

    @contextmanager
    def draw_transaction(self, group_id: str, owner_id: str) -> Iterator[None]:
        """Synchronous only: no awaits while the reentrant store lock is held.

        Postgres _connect already nests via savepoints. SQLite operations must
        borrow the outer connection without committing between individual draws.
        """
        with self._connect() as conn:
            if self._draw_conn is not None:
                # SQLite already holds the outer BEGIN IMMEDIATE write lock.
                yield
                return
            if self.backend == "postgres":
                conn.execute(
                    "INSERT INTO players (group_id, owner_id) VALUES (?, ?) "
                    "ON CONFLICT (group_id, owner_id) DO NOTHING", (group_id, owner_id),
                )
                conn.execute(
                    "SELECT total FROM players WHERE group_id = ? AND owner_id = ? FOR UPDATE",
                    (group_id, owner_id),
                ).fetchone()
                yield
            else:
                conn.execute("BEGIN IMMEDIATE")
                self._draw_conn = conn
                try:
                    yield
                finally:
                    self._draw_conn = None

    def record_draw(
        self,
        *,
        group_id: str,
        owner_id: str,
        card: Card,
        pity_after: int,
        now: str,
        name: str = "",
        out_meta: dict[str, Any] | None = None,
    ) -> tuple[int, str, ChargeState]:
        """Atomically deduct 1 draw charge (regen -> daily_chat -> bot_interact -> bonus), claim supply, and grant card.

        If the player already owns this card at max stars (`stars >= MAX_STARS`), the duplicate is NOT
        added to `owned.copies` (and does not consume limited supply); instead it converts directly into
        +1 Astral Shard (星象碎片), and every 3 shards automatically exchange into +1 independent bonus draw.

        Returns `(copies, spent_bucket, remaining_charges)` and optionally populates `out_meta`.
        Raises `NoCharges` if no charges are available, or `SoldOut` if limited supply is exhausted.
        """
        now_dt = parse_utc(now) or datetime.now(timezone.utc)
        with self.draw_transaction(group_id, owner_id), self._connect() as conn:
            gs_row = conn.execute(
                "SELECT bonus_grants FROM group_settings WHERE group_id = ?",
                (group_id,),
            ).fetchone()
            grants = _json_objects(gs_row["bonus_grants"]) if gs_row is not None else []
            row = conn.execute(
                "SELECT * FROM players WHERE group_id = ? AND owner_id = ?",
                (group_id, owner_id),
            ).fetchone()
            # A non-reset advances the locked counter, never a caller's stale snapshot.
            pity_after = 0 if pity_after == 0 else int(row["pity"] if row else 0) + 1
            settled = settle_charges(
                self._charges_from_row(row),
                now=now_dt,
                group_bonus_grants=grants,
            )
            if settled.total <= 0:
                raise NoCharges()

            existing_owned = conn.execute(
                "SELECT copies, stars FROM owned WHERE group_id = ? AND owner_id = ? AND card_id = ?",
                (group_id, owner_id, card.card_id),
            ).fetchone()
            is_maxed_dup = (
                existing_owned is not None
                and int(existing_owned["copies"] or 0) > 0
                and int(existing_owned["stars"] or 1) >= MAX_STARS
            )

            if not is_maxed_dup and card.supply > 0:
                taken = conn.execute(
                    "UPDATE cards SET issued = issued + 1 WHERE card_id = ? AND issued < supply",
                    (card.card_id,),
                ).rowcount
                if not taken:
                    raise SoldOut(card.card_id)

            after, spent_bucket = spend_one_charge(settled, now=now_dt)
            exchanged_draws = 0
            if is_maxed_dup:
                after, exchanged_draws = add_astral_shards(after, 1)

            claimed_json = _json_dumps(list(after.claimed_bonus_ids))
            conn.execute(
                """INSERT INTO players (
                    group_id, owner_id, draw_date, draws_today, total, pity, name,
                    charges_init, regen_charges, regen_anchor_at,
                    daily_chat_charges, last_chat_day,
                    bot_interact_charges, last_interact_day,
                    bonus_charges, claimed_bonus_grants, astral_shards
                ) VALUES (?, ?, ?, 1, 1, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (group_id, owner_id) DO UPDATE SET
                    draw_date = excluded.draw_date,
                    draws_today = players.draws_today + 1,
                    total = players.total + 1,
                    pity = excluded.pity,
                    name = CASE WHEN excluded.name != '' THEN excluded.name ELSE players.name END,
                    charges_init = 1,
                    regen_charges = excluded.regen_charges,
                    regen_anchor_at = excluded.regen_anchor_at,
                    daily_chat_charges = excluded.daily_chat_charges,
                    last_chat_day = excluded.last_chat_day,
                    bot_interact_charges = excluded.bot_interact_charges,
                    last_interact_day = excluded.last_interact_day,
                    bonus_charges = excluded.bonus_charges,
                    claimed_bonus_grants = excluded.claimed_bonus_grants,
                    astral_shards = excluded.astral_shards""",
                (
                    group_id,
                    owner_id,
                    now,
                    pity_after,
                    name,
                    after.regen,
                    after.regen_anchor_at,
                    after.daily_chat,
                    after.last_chat_day,
                    after.bot_interact,
                    after.last_interact_day,
                    max(0, int(after.bonus)),
                    claimed_json,
                    max(0, int(after.astral_shards)),
                ),
            )
            if is_maxed_dup:
                copies = int(existing_owned["copies"])
            else:
                _give(conn, group_id, owner_id, card.card_id, now)
                copies = conn.execute(
                    "SELECT copies FROM owned WHERE group_id = ? AND owner_id = ? AND card_id = ?",
                    (group_id, owner_id, card.card_id),
                ).fetchone()[0]
        if out_meta is not None:
            out_meta["shard_converted"] = is_maxed_dup
            out_meta["shards_gained"] = 1 if is_maxed_dup else 0
            out_meta["draws_exchanged"] = exchanged_draws
            out_meta["astral_shards"] = after.astral_shards
        return int(copies), spent_bucket, after

    def remember_name(self, group_id: str, owner_id: str, name: str) -> None:
        """记下一位收藏家现在的称呼（收到别人送的卡、但自己从没抽过的人也要有名字）。"""
        if not name:
            return
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO players (group_id, owner_id, name) VALUES (?, ?, ?)
                ON CONFLICT (group_id, owner_id) DO UPDATE SET name = excluded.name""",
                (group_id, owner_id, name),
            )

    # ── 被画的人：谁收藏了我 ──────────────────────────────────────────

    def collectors(self, group_id: str, subject_id: str) -> list[Collector]:
        """谁手里有与这个人强关联的卡（单人卡、心情卡、双人卡、梗物卡、觉醒卡，不算本人和纯群体名场面）。

        排序：觉醒过他的卡 > 星级高 > 份数多 > 收得早。
        """
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT owned.owner_id AS owner_id,
                    owned.copies AS copies,
                    owned.stars AS stars,
                    owned.first_at AS first_at,
                    cards.kind AS kind,
                    cards.subject_id AS subject_id,
                    cards.related_ids AS related_ids,
                    COALESCE(players.name, '') AS name
                FROM owned
                JOIN cards ON cards.card_id = owned.card_id
                LEFT JOIN players
                    ON players.group_id = owned.group_id AND players.owner_id = owned.owner_id
                WHERE owned.group_id = ? AND owned.owner_id != ?
                    AND cards.kind != 'moment'""",
                (group_id, subject_id),
            ).fetchall()
        agg: dict[str, dict[str, Any]] = {}
        for row in rows:
            rel = _json_list(row["related_ids"])
            if str(row["subject_id"]) != subject_id and subject_id not in rel:
                continue
            oid = str(row["owner_id"])
            bucket = agg.setdefault(
                oid,
                {
                    "name": "",
                    "copies": 0,
                    "stars": 0,
                    "awakened": False,
                    "first_at": str(row["first_at"]),
                },
            )
            if row["name"]:
                bucket["name"] = str(row["name"])
            bucket["copies"] += int(row["copies"])
            bucket["stars"] = max(bucket["stars"], int(row["stars"]))
            bucket["awakened"] = bucket["awakened"] or (str(row["kind"]) == KIND_AWAKENED)
            if str(row["first_at"]) < bucket["first_at"]:
                bucket["first_at"] = str(row["first_at"])
        fans = [
            Collector(
                owner_id=oid,
                name=b["name"],
                copies=b["copies"],
                stars=b["stars"],
                awakened=b["awakened"],
                first_at=b["first_at"],
            )
            for oid, b in agg.items()
        ]
        fans.sort(key=lambda fan: (-fan.awakened, -fan.stars, -fan.copies, fan.first_at))
        return fans

    def claim_mark(self, group_id: str, subject_id: str, mark: str, now: str) -> bool:
        """这个里程碑以前没告诉过他：记下来并返回 True；说过了返回 False。"""
        with self._connect() as conn:
            cursor = conn.execute(
                """INSERT INTO fan_marks (group_id, subject_id, mark, at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (group_id, subject_id, mark) DO NOTHING""",
                (group_id, subject_id, mark, now),
            )
        return cursor.rowcount > 0

    def set_quiet(self, group_id: str, subject_id: str, quiet: bool, now: str) -> bool:
        """不想被 @（或者又想了）。返回状态有没有变。"""
        with self._connect() as conn:
            if quiet:
                cursor = conn.execute(
                    """INSERT INTO quiet (group_id, subject_id, at)
                    VALUES (?, ?, ?)
                    ON CONFLICT (group_id, subject_id) DO NOTHING""",
                    (group_id, subject_id, now),
                )
            else:
                cursor = conn.execute(
                    "DELETE FROM quiet WHERE group_id = ? AND subject_id = ?",
                    (group_id, subject_id),
                )
        return cursor.rowcount > 0

    def is_quiet(self, group_id: str, subject_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM quiet WHERE group_id = ? AND subject_id = ?",
                (group_id, subject_id),
            ).fetchone()
        return row is not None

    def collection(self, group_id: str, owner_id: str, *, deck_id: str = "") -> list[Owned]:
        with self._connect() as conn:
            if deck_id:
                rows = conn.execute(
                    """SELECT cards.*, owned.copies AS copies, owned.stars AS stars,
                        owned.notes AS notes FROM owned
                    JOIN cards ON cards.card_id = owned.card_id
                    WHERE owned.group_id = ? AND owned.owner_id = ? AND cards.deck_id = ?
                    ORDER BY cards.deck_seq ASC, cards.no ASC""",
                    (group_id, owner_id, deck_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    """SELECT cards.*, owned.copies AS copies, owned.stars AS stars,
                        owned.notes AS notes FROM owned
                    JOIN cards ON cards.card_id = owned.card_id
                    WHERE owned.group_id = ? AND owned.owner_id = ?
                    ORDER BY cards.no""",
                    (group_id, owner_id),
                ).fetchall()
        return [
            Owned(
                card=Card.from_row(row),
                copies=int(row["copies"]),
                stars=int(row["stars"]),
                notes=_json_list(row["notes"]),
            )
            for row in rows
        ]

    def owned(self, group_id: str, owner_id: str, card_id: str) -> Owned | None:
        for item in self.collection(group_id, owner_id):
            if item.card.card_id == card_id:
                return item
        return None

    # ── 送卡、交换、升星 ──────────────────────────────────────────────

    def give(self, *, group_id: str, from_id: str, to_id: str, card_id: str, now: str) -> bool:
        """把一份卡从 from 手里移到 to 手里。from 没有这张卡时什么也不做，返回 False。"""
        with self._connect() as conn:
            if not _take(conn, group_id, from_id, card_id):
                return False
            _give(conn, group_id, to_id, card_id, now)
        return True

    def offer(
        self,
        *,
        group_id: str,
        from_id: str,
        from_name: str,
        to_id: str,
        give_card: str,
        want_card: str,
        now: str,
    ) -> Offer:
        """发起一次交换。同一对人之间只保留最新的一份。"""
        offer = Offer(
            offer_id=uuid.uuid4().hex,
            group_id=group_id,
            from_id=from_id,
            from_name=from_name,
            to_id=to_id,
            give_card=give_card,
            want_card=want_card,
            created_at=now,
        )
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM offers WHERE group_id = ? AND from_id = ? AND to_id = ?",
                (group_id, from_id, to_id),
            )
            conn.execute(
                """INSERT INTO offers (
                    offer_id, group_id, from_id, from_name, to_id, give_card, want_card, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    offer.offer_id,
                    group_id,
                    from_id,
                    from_name,
                    to_id,
                    give_card,
                    want_card,
                    now,
                ),
            )
        return offer

    def pending_offer(
        self, group_id: str, to_id: str, *, now: datetime, ttl: timedelta
    ) -> Offer | None:
        """别人发给我的、还没过期的最新一份交换。"""
        horizon = (now - ttl).isoformat()
        with self._connect() as conn:
            row = conn.execute(
                """SELECT * FROM offers WHERE group_id = ? AND to_id = ? AND created_at >= ?
                ORDER BY created_at DESC LIMIT 1""",
                (group_id, to_id, horizon),
            ).fetchone()
        return Offer(**dict(row)) if row else None

    def close_offer(self, offer_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM offers WHERE offer_id = ?", (offer_id,))

    def swap(self, offer: Offer, now: str) -> bool:
        """成交：双方各交出一份、各收到一份。任何一方已经没有那张卡就整笔作废。"""
        try:
            with self._connect() as conn:
                # 任何一边拿不出卡都抛 _Abort，让整个事务回滚，谁也不少一张。
                if not _take(conn, offer.group_id, offer.from_id, offer.give_card):
                    raise _Abort()
                if not _take(conn, offer.group_id, offer.to_id, offer.want_card):
                    raise _Abort()
                _give(conn, offer.group_id, offer.to_id, offer.give_card, now)
                _give(conn, offer.group_id, offer.from_id, offer.want_card, now)
                conn.execute("DELETE FROM offers WHERE offer_id = ?", (offer.offer_id,))
        except _Abort:
            self.close_offer(offer.offer_id)
            return False
        return True

    def star_up(self, *, group_id: str, owner_id: str, card_id: str, note: str) -> int:
        """消耗一份重复卡升一星并记下她追加的那句话，返回新的星级；条件不满足返回 0。"""
        with self._connect() as conn:
            row = conn.execute(
                """SELECT copies, stars, notes FROM owned
                WHERE group_id = ? AND owner_id = ? AND card_id = ?""",
                (group_id, owner_id, card_id),
            ).fetchone()
            if row is None or int(row["copies"]) < 2 or int(row["stars"]) >= MAX_STARS:
                return 0
            notes = [*_json_list(row["notes"]), note]
            stars = int(row["stars"]) + 1
            conn.execute(
                """UPDATE owned SET copies = copies - 1, stars = ?, notes = ?
                WHERE group_id = ? AND owner_id = ? AND card_id = ?""",
                (stars, _json_dumps(notes), group_id, owner_id, card_id),
            )
        return stars


class _Abort(Exception):
    pass


def _take(conn: Any, group_id: str, owner_id: str, card_id: str) -> bool:
    row = conn.execute(
        "SELECT copies FROM owned WHERE group_id = ? AND owner_id = ? AND card_id = ?",
        (group_id, owner_id, card_id),
    ).fetchone()
    if row is None or int(row[0]) < 1:
        return False
    if int(row[0]) == 1:
        conn.execute(
            "DELETE FROM owned WHERE group_id = ? AND owner_id = ? AND card_id = ?",
            (group_id, owner_id, card_id),
        )
    else:
        conn.execute(
            """UPDATE owned SET copies = copies - 1
            WHERE group_id = ? AND owner_id = ? AND card_id = ?""",
            (group_id, owner_id, card_id),
        )
    return True


def _give(conn: Any, group_id: str, owner_id: str, card_id: str, now: str) -> None:
    conn.execute(
        """INSERT INTO owned (group_id, owner_id, card_id, copies, first_at)
        VALUES (?, ?, ?, 1, ?)
        ON CONFLICT (group_id, owner_id, card_id) DO UPDATE SET copies = owned.copies + 1""",
        (group_id, owner_id, card_id, now),
    )
