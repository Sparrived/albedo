-- Albedo Gacha ("群友图鉴") storage schema (PostgreSQL 14+).
--
-- Table/index DDL below is schema-agnostic and idempotent: it applies to whichever
-- schema is first in `search_path` (recommended: dedicated `gacha` schema inside the
-- `albedo` database, or `public` in a standalone database).
--
-- Recommended least-privilege provisioning (run once as `postgres` superuser on DB `albedo`):
--   CREATE ROLE albedo_gacha LOGIN PASSWORD 'REPLACE_WITH_STRONG_PASSWORD';
--   CREATE SCHEMA IF NOT EXISTS gacha AUTHORIZATION albedo_gacha;
--   REVOKE ALL ON SCHEMA gacha FROM PUBLIC;
--   GRANT CONNECT ON DATABASE albedo TO albedo_gacha;
--   GRANT USAGE, CREATE ON SCHEMA gacha TO albedo_gacha;
--   ALTER ROLE albedo_gacha SET search_path = gacha;
--   -- Optional read-only grant for analytics / backup inspection:
--   -- GRANT USAGE ON SCHEMA gacha TO albedo_ro;
--   -- ALTER DEFAULT PRIVILEGES FOR ROLE albedo_gacha IN SCHEMA gacha GRANT SELECT ON TABLES TO albedo_ro;

CREATE TABLE IF NOT EXISTS card_styles (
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
);

CREATE INDEX IF NOT EXISTS idx_card_styles_group
    ON card_styles (group_id, archived);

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
);

CREATE INDEX IF NOT EXISTS idx_decks_group
    ON decks (group_id, status);

CREATE TABLE IF NOT EXISTS cards (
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
);

CREATE INDEX IF NOT EXISTS idx_cards_subject
    ON cards (group_id, subject_id);
CREATE INDEX IF NOT EXISTS idx_cards_deck
    ON cards (group_id, deck_id, deck_seq, no);

CREATE TABLE IF NOT EXISTS owned (
    group_id TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    card_id  TEXT NOT NULL,
    copies   INTEGER NOT NULL DEFAULT 1,
    first_at TEXT NOT NULL,
    stars    INTEGER NOT NULL DEFAULT 1,
    notes    JSONB NOT NULL DEFAULT '[]'::jsonb,
    PRIMARY KEY (group_id, owner_id, card_id)
);

CREATE INDEX IF NOT EXISTS idx_owned_card
    ON owned (card_id);

CREATE TABLE IF NOT EXISTS players (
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
    PRIMARY KEY (group_id, owner_id)
);

CREATE TABLE IF NOT EXISTS group_settings (
    group_id           TEXT PRIMARY KEY,
    refresh_times      TEXT NOT NULL DEFAULT '',
    manual_refresh_at  TEXT NOT NULL DEFAULT '',
    default_deck       TEXT NOT NULL DEFAULT '',
    last_organic_at    TEXT NOT NULL DEFAULT '',
    charges_enabled_at TEXT NOT NULL DEFAULT ''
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

CREATE INDEX IF NOT EXISTS idx_art_jobs_pending
    ON art_jobs (status, created_at)
    WHERE status = 'pending';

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

CREATE INDEX IF NOT EXISTS idx_offers_to
    ON offers (group_id, to_id, created_at DESC);

CREATE TABLE IF NOT EXISTS bonds (
    bond_id    TEXT PRIMARY KEY,
    group_id   TEXT NOT NULL,
    user_a     TEXT NOT NULL,
    name_a     TEXT NOT NULL,
    user_b     TEXT NOT NULL,
    name_b     TEXT NOT NULL,
    title      TEXT NOT NULL,
    "desc"     TEXT NOT NULL DEFAULT '',
    score      INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE (group_id, user_a, user_b)
);

CREATE INDEX IF NOT EXISTS idx_bonds_group
    ON bonds (group_id, score DESC);
