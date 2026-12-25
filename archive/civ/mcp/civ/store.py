"""SQLite persistence layer for Albedo Civ (per-group isolated civilization state)."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .models import (
    ChronicleEntry,
    CivState,
    Player,
    Proposal,
    Tile,
    clamp_ideology,
    empty_ideology,
    empty_resources,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS civs (
    group_id             TEXT PRIMARY KEY,
    name                 TEXT NOT NULL,
    era                  INTEGER NOT NULL DEFAULT 1,
    day                  INTEGER NOT NULL DEFAULT 1,
    resources_json       TEXT NOT NULL DEFAULT '{}',
    rates_json           TEXT NOT NULL DEFAULT '{}',
    population           INTEGER NOT NULL DEFAULT 5,
    pop_cap              INTEGER NOT NULL DEFAULT 8,
    happiness            INTEGER NOT NULL DEFAULT 72,
    ideology_json        TEXT NOT NULL DEFAULT '{}',
    wonder_id            TEXT NOT NULL DEFAULT 'eternal_hearth',
    wonder_progress      INTEGER NOT NULL DEFAULT 0,
    wonder_target        INTEGER NOT NULL DEFAULT 6,
    wonders_built_json   TEXT NOT NULL DEFAULT '[]',
    unlocked_techs_json  TEXT NOT NULL DEFAULT '[]',
    tech_progress_json   TEXT NOT NULL DEFAULT '{}',
    active_policies_json TEXT NOT NULL DEFAULT '[]',
    policy_mods_json     TEXT NOT NULL DEFAULT '{}',
    extra_json           TEXT NOT NULL DEFAULT '{}',
    last_tick_at         TEXT NOT NULL,
    created_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tiles (
    group_id         TEXT NOT NULL,
    coord            TEXT NOT NULL,
    q                INTEGER NOT NULL,
    r                INTEGER NOT NULL,
    terrain          TEXT NOT NULL,
    explored         INTEGER NOT NULL DEFAULT 0,
    building_id      TEXT NOT NULL DEFAULT '',
    building_level   INTEGER NOT NULL DEFAULT 1,
    built_by_id      TEXT NOT NULL DEFAULT '',
    built_by_name    TEXT NOT NULL DEFAULT '',
    explored_by_name TEXT NOT NULL DEFAULT '',
    ruin_looted      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (group_id, coord)
);

CREATE TABLE IF NOT EXISTS players (
    group_id               TEXT NOT NULL,
    user_id                TEXT NOT NULL,
    user_name              TEXT NOT NULL,
    role                   TEXT NOT NULL DEFAULT 'architect',
    ap                     INTEGER NOT NULL DEFAULT 3,
    ap_date                TEXT NOT NULL DEFAULT '',
    role_changed_at        TEXT NOT NULL DEFAULT '',
    contribution           INTEGER NOT NULL DEFAULT 0,
    builds                 INTEGER NOT NULL DEFAULT 0,
    researches             INTEGER NOT NULL DEFAULT 0,
    explores               INTEGER NOT NULL DEFAULT 0,
    votes                  INTEGER NOT NULL DEFAULT 0,
    daily_first_build_date TEXT NOT NULL DEFAULT '',
    joined_at              TEXT NOT NULL,
    PRIMARY KEY (group_id, user_id)
);

CREATE TABLE IF NOT EXISTS proposals (
    proposal_id          TEXT PRIMARY KEY,
    group_id             TEXT NOT NULL,
    kind                 TEXT NOT NULL,
    code                 TEXT NOT NULL DEFAULT '',
    title                TEXT NOT NULL,
    description          TEXT NOT NULL,
    option_a_label       TEXT NOT NULL,
    option_a_desc        TEXT NOT NULL,
    option_a_effect_json TEXT NOT NULL DEFAULT '{}',
    option_b_label       TEXT NOT NULL,
    option_b_desc        TEXT NOT NULL,
    option_b_effect_json TEXT NOT NULL DEFAULT '{}',
    proposer_id          TEXT NOT NULL DEFAULT '',
    proposer_name        TEXT NOT NULL DEFAULT '',
    status               TEXT NOT NULL DEFAULT 'open',
    votes_json           TEXT NOT NULL DEFAULT '{}',
    created_at           TEXT NOT NULL,
    expires_at           TEXT NOT NULL,
    resolved_at          TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_proposals_group_status ON proposals(group_id, status);

CREATE TABLE IF NOT EXISTS chronicles (
    entry_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id    TEXT NOT NULL,
    era         INTEGER NOT NULL,
    day         INTEGER NOT NULL,
    kind        TEXT NOT NULL,
    actor_name  TEXT NOT NULL,
    title       TEXT NOT NULL,
    detail      TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chronicles_group ON chronicles(group_id, entry_id DESC);
"""


def _loads(raw: str, default):
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


class CivStore:
    """Thread-safe SQLite store for Albedo Civ."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connect() as conn:
            conn.executescript(_SCHEMA)
            conn.commit()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            with self._connect() as conn:
                try:
                    yield conn
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise

    # --- Civ CRUD ---

    def list_group_ids(self, conn: sqlite3.Connection) -> list[str]:
        rows = conn.execute("SELECT group_id FROM civs ORDER BY created_at ASC").fetchall()
        return [str(r["group_id"]) for r in rows]

    def get_civ(self, conn: sqlite3.Connection, group_id: str) -> CivState | None:
        row = conn.execute("SELECT * FROM civs WHERE group_id = ?", (group_id,)).fetchone()
        if not row:
            return None
        res = empty_resources()
        res.update({k: float(v) for k, v in _loads(row["resources_json"], {}).items() if k in res})
        rates = empty_resources()
        rates.update({k: float(v) for k, v in _loads(row["rates_json"], {}).items() if k in rates})
        ideo = empty_ideology()
        ideo.update({k: int(v) for k, v in _loads(row["ideology_json"], {}).items() if k in ideo})
        return CivState(
            group_id=row["group_id"],
            name=row["name"],
            era=int(row["era"]),
            day=int(row["day"]),
            resources=res,
            rates=rates,
            population=int(row["population"]),
            pop_cap=int(row["pop_cap"]),
            happiness=int(row["happiness"]),
            ideology=clamp_ideology(ideo),
            wonder_id=row["wonder_id"],
            wonder_progress=int(row["wonder_progress"]),
            wonder_target=int(row["wonder_target"]),
            wonders_built=list(_loads(row["wonders_built_json"], [])),
            unlocked_techs=list(_loads(row["unlocked_techs_json"], [])),
            tech_progress={k: int(v) for k, v in _loads(row["tech_progress_json"], {}).items()},
            active_policies=list(_loads(row["active_policies_json"], [])),
            policy_mods={k: float(v) for k, v in _loads(row["policy_mods_json"], {}).items()},
            extra=dict(_loads(row["extra_json"], {})),
            last_tick_at=row["last_tick_at"],
            created_at=row["created_at"],
        )

    def save_civ(self, conn: sqlite3.Connection, civ: CivState) -> None:
        conn.execute(
            """
            INSERT INTO civs (
                group_id, name, era, day, resources_json, rates_json, population, pop_cap,
                happiness, ideology_json, wonder_id, wonder_progress, wonder_target,
                wonders_built_json, unlocked_techs_json, tech_progress_json,
                active_policies_json, policy_mods_json, extra_json, last_tick_at, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(group_id) DO UPDATE SET
                name=excluded.name,
                era=excluded.era,
                day=excluded.day,
                resources_json=excluded.resources_json,
                rates_json=excluded.rates_json,
                population=excluded.population,
                pop_cap=excluded.pop_cap,
                happiness=excluded.happiness,
                ideology_json=excluded.ideology_json,
                wonder_id=excluded.wonder_id,
                wonder_progress=excluded.wonder_progress,
                wonder_target=excluded.wonder_target,
                wonders_built_json=excluded.wonders_built_json,
                unlocked_techs_json=excluded.unlocked_techs_json,
                tech_progress_json=excluded.tech_progress_json,
                active_policies_json=excluded.active_policies_json,
                policy_mods_json=excluded.policy_mods_json,
                extra_json=excluded.extra_json,
                last_tick_at=excluded.last_tick_at
            """,
            (
                civ.group_id,
                civ.name,
                civ.era,
                civ.day,
                json.dumps(civ.resources, ensure_ascii=False),
                json.dumps(civ.rates, ensure_ascii=False),
                civ.population,
                civ.pop_cap,
                civ.happiness,
                json.dumps(clamp_ideology(civ.ideology), ensure_ascii=False),
                civ.wonder_id,
                civ.wonder_progress,
                civ.wonder_target,
                json.dumps(civ.wonders_built, ensure_ascii=False),
                json.dumps(civ.unlocked_techs, ensure_ascii=False),
                json.dumps(civ.tech_progress, ensure_ascii=False),
                json.dumps(civ.active_policies, ensure_ascii=False),
                json.dumps(civ.policy_mods, ensure_ascii=False),
                json.dumps(civ.extra, ensure_ascii=False),
                civ.last_tick_at,
                civ.created_at,
            ),
        )

    # --- Tiles ---

    def get_tiles(self, conn: sqlite3.Connection, group_id: str) -> dict[str, Tile]:
        rows = conn.execute("SELECT * FROM tiles WHERE group_id = ?", (group_id,)).fetchall()
        out: dict[str, Tile] = {}
        for r in rows:
            t = Tile(
                group_id=r["group_id"],
                coord=r["coord"],
                q=int(r["q"]),
                r=int(r["r"]),
                terrain=r["terrain"],
                explored=bool(r["explored"]),
                building_id=r["building_id"],
                building_level=int(r["building_level"]),
                built_by_id=r["built_by_id"],
                built_by_name=r["built_by_name"],
                explored_by_name=r["explored_by_name"],
                ruin_looted=bool(r["ruin_looted"]),
            )
            out[t.coord] = t
        return out

    def save_tile(self, conn: sqlite3.Connection, tile: Tile) -> None:
        conn.execute(
            """
            INSERT INTO tiles (
                group_id, coord, q, r, terrain, explored, building_id, building_level,
                built_by_id, built_by_name, explored_by_name, ruin_looted
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(group_id, coord) DO UPDATE SET
                terrain=excluded.terrain,
                explored=excluded.explored,
                building_id=excluded.building_id,
                building_level=excluded.building_level,
                built_by_id=excluded.built_by_id,
                built_by_name=excluded.built_by_name,
                explored_by_name=excluded.explored_by_name,
                ruin_looted=excluded.ruin_looted
            """,
            (
                tile.group_id,
                tile.coord,
                tile.q,
                tile.r,
                tile.terrain,
                1 if tile.explored else 0,
                tile.building_id,
                tile.building_level,
                tile.built_by_id,
                tile.built_by_name,
                tile.explored_by_name,
                1 if tile.ruin_looted else 0,
            ),
        )

    # --- Players ---

    def get_player(self, conn: sqlite3.Connection, group_id: str, user_id: str) -> Player | None:
        row = conn.execute(
            "SELECT * FROM players WHERE group_id = ? AND user_id = ?", (group_id, user_id)
        ).fetchone()
        if not row:
            return None
        return self._row_to_player(row)

    def list_players(self, conn: sqlite3.Connection, group_id: str) -> list[Player]:
        rows = conn.execute(
            "SELECT * FROM players WHERE group_id = ? ORDER BY contribution DESC, joined_at ASC",
            (group_id,),
        ).fetchall()
        return [self._row_to_player(r) for r in rows]

    @staticmethod
    def _row_to_player(r: sqlite3.Row) -> Player:
        return Player(
            group_id=r["group_id"],
            user_id=r["user_id"],
            user_name=r["user_name"],
            role=r["role"],
            ap=int(r["ap"]),
            ap_date=r["ap_date"],
            role_changed_at=r["role_changed_at"],
            contribution=int(r["contribution"]),
            builds=int(r["builds"]),
            researches=int(r["researches"]),
            explores=int(r["explores"]),
            votes=int(r["votes"]),
            daily_first_build_date=r["daily_first_build_date"],
            joined_at=r["joined_at"],
        )

    def save_player(self, conn: sqlite3.Connection, player: Player) -> None:
        conn.execute(
            """
            INSERT INTO players (
                group_id, user_id, user_name, role, ap, ap_date, role_changed_at,
                contribution, builds, researches, explores, votes,
                daily_first_build_date, joined_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(group_id, user_id) DO UPDATE SET
                user_name=excluded.user_name,
                role=excluded.role,
                ap=excluded.ap,
                ap_date=excluded.ap_date,
                role_changed_at=excluded.role_changed_at,
                contribution=excluded.contribution,
                builds=excluded.builds,
                researches=excluded.researches,
                explores=excluded.explores,
                votes=excluded.votes,
                daily_first_build_date=excluded.daily_first_build_date
            """,
            (
                player.group_id,
                player.user_id,
                player.user_name,
                player.role,
                player.ap,
                player.ap_date,
                player.role_changed_at,
                player.contribution,
                player.builds,
                player.researches,
                player.explores,
                player.votes,
                player.daily_first_build_date,
                player.joined_at,
            ),
        )

    # --- Proposals ---

    def get_open_proposal(self, conn: sqlite3.Connection, group_id: str) -> Proposal | None:
        row = conn.execute(
            "SELECT * FROM proposals WHERE group_id = ? AND status = 'open' ORDER BY created_at DESC LIMIT 1",
            (group_id,),
        ).fetchone()
        return self._row_to_proposal(row) if row else None

    def list_used_dilemma_codes(self, conn: sqlite3.Connection, group_id: str) -> set[str]:
        rows = conn.execute(
            "SELECT code FROM proposals WHERE group_id = ? AND kind = 'dilemma' AND code != ''",
            (group_id,),
        ).fetchall()
        return {str(r["code"]) for r in rows}

    def save_proposal(self, conn: sqlite3.Connection, prop: Proposal) -> None:
        conn.execute(
            """
            INSERT INTO proposals (
                proposal_id, group_id, kind, code, title, description,
                option_a_label, option_a_desc, option_a_effect_json,
                option_b_label, option_b_desc, option_b_effect_json,
                proposer_id, proposer_name, status, votes_json,
                created_at, expires_at, resolved_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(proposal_id) DO UPDATE SET
                status=excluded.status,
                votes_json=excluded.votes_json,
                resolved_at=excluded.resolved_at
            """,
            (
                prop.proposal_id,
                prop.group_id,
                prop.kind,
                prop.code,
                prop.title,
                prop.description,
                prop.option_a_label,
                prop.option_a_desc,
                json.dumps(prop.option_a_effect, ensure_ascii=False),
                prop.option_b_label,
                prop.option_b_desc,
                json.dumps(prop.option_b_effect, ensure_ascii=False),
                prop.proposer_id,
                prop.proposer_name,
                prop.status,
                json.dumps(prop.votes, ensure_ascii=False),
                prop.created_at,
                prop.expires_at,
                prop.resolved_at,
            ),
        )

    @staticmethod
    def _row_to_proposal(r: sqlite3.Row) -> Proposal:
        return Proposal(
            proposal_id=r["proposal_id"],
            group_id=r["group_id"],
            kind=r["kind"],
            code=r["code"],
            title=r["title"],
            description=r["description"],
            option_a_label=r["option_a_label"],
            option_a_desc=r["option_a_desc"],
            option_a_effect=dict(_loads(r["option_a_effect_json"], {})),
            option_b_label=r["option_b_label"],
            option_b_desc=r["option_b_desc"],
            option_b_effect=dict(_loads(r["option_b_effect_json"], {})),
            proposer_id=r["proposer_id"],
            proposer_name=r["proposer_name"],
            status=r["status"],
            votes=dict(_loads(r["votes_json"], {})),
            created_at=r["created_at"],
            expires_at=r["expires_at"],
            resolved_at=r["resolved_at"],
        )

    # --- Chronicles ---

    def add_chronicle(
        self,
        conn: sqlite3.Connection,
        group_id: str,
        era: int,
        day: int,
        kind: str,
        actor_name: str,
        title: str,
        detail: str,
        created_at: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO chronicles (group_id, era, day, kind, actor_name, title, detail, created_at)
            VALUES (?,?,?,?,?,?,?,?)
            """,
            (group_id, era, day, kind, actor_name, title, detail, created_at),
        )

    def list_chronicles(self, conn: sqlite3.Connection, group_id: str, limit: int = 12) -> list[ChronicleEntry]:
        rows = conn.execute(
            "SELECT * FROM chronicles WHERE group_id = ? ORDER BY entry_id DESC LIMIT ?",
            (group_id, limit),
        ).fetchall()
        return [
            ChronicleEntry(
                entry_id=int(r["entry_id"]),
                group_id=r["group_id"],
                era=int(r["era"]),
                day=int(r["day"]),
                kind=r["kind"],
                actor_name=r["actor_name"],
                title=r["title"],
                detail=r["detail"],
                created_at=r["created_at"],
            )
            for r in rows
        ]
