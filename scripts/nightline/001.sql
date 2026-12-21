-- One row owns one person's consent, job, publication and most recent grants.
CREATE SCHEMA IF NOT EXISTS nightline;
CREATE TABLE IF NOT EXISTS nightline.reports (
    persona text NOT NULL,
    report_year integer NOT NULL,
    group_id text NOT NULL,
    user_id text NOT NULL,
    cutoff timestamptz NOT NULL,
    consent_at timestamptz NOT NULL DEFAULT now(),
    edition text NOT NULL CHECK (edition IN ('local','ai')),
    state text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','running','ready','failed')),
    lease uuid,
    lease_until timestamptz,
    attempts integer NOT NULL DEFAULT 0,
    html text,
    ticket bytea UNIQUE,
    ticket_until timestamptz,
    session_hash bytea UNIQUE,
    session_until timestamptz,
    PRIMARY KEY (persona,report_year,group_id,user_id),
    CHECK ((state='ready') = (html IS NOT NULL)),
    CHECK ((state='running') = (lease IS NOT NULL AND lease_until IS NOT NULL)),
    CHECK ((ticket IS NULL) = (ticket_until IS NULL)),
    CHECK ((session_hash IS NULL) = (session_until IS NULL))
);
