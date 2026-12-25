"""Data models for Albedo Civ (白银纪元)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

RESOURCE_KEYS: tuple[str, ...] = ("food", "materials", "science", "culture", "wealth")
IDEOLOGY_KEYS: tuple[str, ...] = (
    "order_freedom",
    "efficiency_leisure",
    "material_romance",
    "serious_meme",
)


def empty_resources() -> dict[str, float]:
    return {k: 0.0 for k in RESOURCE_KEYS}


def empty_ideology() -> dict[str, int]:
    return {k: 0 for k in IDEOLOGY_KEYS}


def clamp_ideology(values: dict[str, int]) -> dict[str, int]:
    return {k: max(-100, min(100, int(values.get(k, 0)))) for k in IDEOLOGY_KEYS}


@dataclass
class Tile:
    group_id: str
    coord: str
    q: int
    r: int
    terrain: str
    explored: bool = False
    building_id: str = ""
    building_level: int = 1
    built_by_id: str = ""
    built_by_name: str = ""
    explored_by_name: str = ""
    ruin_looted: bool = False


@dataclass
class Player:
    group_id: str
    user_id: str
    user_name: str
    role: str = "architect"
    ap: int = 3
    ap_date: str = ""
    role_changed_at: str = ""
    contribution: int = 0
    builds: int = 0
    researches: int = 0
    explores: int = 0
    votes: int = 0
    daily_first_build_date: str = ""
    joined_at: str = ""


@dataclass
class Proposal:
    proposal_id: str
    group_id: str
    kind: str  # "dilemma" | "custom"
    code: str
    title: str
    description: str
    option_a_label: str
    option_a_desc: str
    option_a_effect: dict[str, Any] = field(default_factory=dict)
    option_b_label: str = ""
    option_b_desc: str = ""
    option_b_effect: dict[str, Any] = field(default_factory=dict)
    proposer_id: str = ""
    proposer_name: str = ""
    status: str = "open"  # "open" | "passed_a" | "passed_b"
    votes: dict[str, dict[str, str]] = field(default_factory=dict)
    created_at: str = ""
    expires_at: str = ""
    resolved_at: str = ""

    def tally(self) -> tuple[int, int]:
        a = sum(1 for v in self.votes.values() if v.get("choice") == "A")
        b = sum(1 for v in self.votes.values() if v.get("choice") == "B")
        return a, b


@dataclass
class ChronicleEntry:
    entry_id: int
    group_id: str
    era: int
    day: int
    kind: str
    actor_name: str
    title: str
    detail: str
    created_at: str


@dataclass
class CivState:
    group_id: str
    name: str
    era: int = 1
    day: int = 1
    resources: dict[str, float] = field(default_factory=empty_resources)
    rates: dict[str, float] = field(default_factory=empty_resources)
    population: int = 5
    pop_cap: int = 8
    happiness: int = 72
    ideology: dict[str, int] = field(default_factory=empty_ideology)
    wonder_id: str = "eternal_hearth"
    wonder_progress: int = 0
    wonder_target: int = 6
    wonders_built: list[str] = field(default_factory=list)
    unlocked_techs: list[str] = field(default_factory=list)
    tech_progress: dict[str, int] = field(default_factory=dict)
    active_policies: list[str] = field(default_factory=list)
    policy_mods: dict[str, float] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)
    last_tick_at: str = ""
    created_at: str = ""


@dataclass
class ActionOutcome:
    ok: bool
    title: str
    summary: str
    details: list[str] = field(default_factory=list)
    view: str = "action"  # "overview" | "build" | "tech" | "council" | "chronicle" | "help" | "action"
    badge: str = ""
    tone: str = "info"  # "info" | "success" | "warn" | "epic"
    data: dict[str, Any] = field(default_factory=dict)
