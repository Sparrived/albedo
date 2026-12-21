-- Additive upgrade. The original grant columns remain available for rollback.
ALTER TABLE nightline.reports ADD COLUMN IF NOT EXISTS permanent_ticket bytea UNIQUE;
UPDATE nightline.reports SET permanent_ticket = uuid_send(gen_random_uuid()) || uuid_send(gen_random_uuid())
WHERE state='ready' AND permanent_ticket IS NULL;

CREATE TABLE IF NOT EXISTS nightline.sessions (
    session_hash bytea PRIMARY KEY,
    persona text NOT NULL,
    report_year integer NOT NULL,
    group_id text NOT NULL,
    user_id text NOT NULL,
    expires_at timestamptz NOT NULL DEFAULT now() + interval '2 hours',
    FOREIGN KEY (persona,report_year,group_id,user_id)
        REFERENCES nightline.reports ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS sessions_expiry ON nightline.sessions(expires_at);
