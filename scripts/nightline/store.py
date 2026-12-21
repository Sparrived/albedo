"""Nightline's PG boundary. Source archives are not migrated or written here."""
import base64
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import secrets
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row


def digest(value):
    return sha256(value.encode('ascii')).digest()


SCOPE = 'persona=%s AND report_year=%s AND group_id=%s'
OWNER = SCOPE + ' AND user_id=%s'


@dataclass(frozen=True)
class Store:
    dsn: str
    persona: str
    year: int
    group: str
    cutoff: datetime
    opens: datetime

    @property
    def scope(self):
        return self.persona, self.year, self.group

    def connect(self):
        return psycopg.connect(self.dsn, row_factory=dict_row, connect_timeout=3,
                               options='-c statement_timeout=5000 -c lock_timeout=2000')

    def migrate(self):
        with self.connect() as db:
            for migration in ('001.sql', '002.sql', '003.sql'):
                db.execute(Path(__file__).with_name(migration).read_text(encoding='utf8'))

    def command(self, user, action, *, ai=False):
        if action not in ('claim', 'status'):
            raise ValueError('未知年报操作')
        owner = (*self.scope, user)
        with self.connect() as db:
            if action == 'claim':
                db.execute('''INSERT INTO nightline.reports AS r
                    (persona,report_year,group_id,user_id,cutoff,edition) VALUES (%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (persona,report_year,group_id,user_id) DO UPDATE
                    SET state='queued',attempts=0,consent_at=now(),edition=excluded.edition,notify_pending=false
                    WHERE r.state='failed' AND r.cutoff=excluded.cutoff''',
                           (*owner, self.cutoff, 'ai' if ai else 'local'))
            row = db.execute(f'''SELECT state,cutoff,notify_pending,now()>=%s AS opened
                                  FROM nightline.reports WHERE {OWNER}''',
                             (self.opens, *owner)).fetchone()
            if not row:
                return 'missing', None
            if row['cutoff'] != self.cutoff:
                return 'conflict', None
            if row['state'] != 'ready':
                return row['state'], None
            if not row['opened']:
                return 'waiting', None
            if action != 'claim':
                return 'ready', None
            # The upsert holds the row lock: a manual resend supersedes a pending notification.
            ticket = db.execute(f'''UPDATE nightline.reports SET notify_pending=false WHERE {OWNER}
                                    RETURNING permanent_ticket''', owner).fetchone()['permanent_ticket']
            if ticket is None:
                raise RuntimeError('报告缺少永久车票，请执行迁移')
            return 'issued', base64.urlsafe_b64encode(ticket).decode().rstrip('=')

    def notification(self, preview_user):
        # At most one automatic attempt. A failed DM can always be retried by the owner.
        with self.connect() as db:
            row = db.execute(f'''SELECT user_id,state,permanent_ticket FROM nightline.reports
                WHERE {SCOPE} AND cutoff=%s AND notify_pending AND (%s='' OR user_id=%s)
                AND (state='failed' OR (state='ready' AND now()>=%s))
                ORDER BY consent_at FOR UPDATE SKIP LOCKED LIMIT 1''',
                (*self.scope, self.cutoff, preview_user, preview_user, self.opens)).fetchone()
            if row is None:
                return None
            db.execute(f'UPDATE nightline.reports SET notify_pending=false WHERE {OWNER}',
                       (*self.scope, row['user_id']))
            ticket = row['permanent_ticket']
            return row['user_id'], base64.urlsafe_b64encode(ticket).decode().rstrip('=') if ticket else None

    def take(self, preview_user=''):
        with self.connect() as db:
            row = db.execute(f'''SELECT user_id,edition FROM nightline.reports
                WHERE {SCOPE} AND cutoff=%s AND cutoff<=now() AND (%s='' OR user_id=%s) AND
                  (state='queued' OR (state='running' AND lease_until<=now()))
                ORDER BY consent_at FOR UPDATE SKIP LOCKED LIMIT 1''', (*self.scope, self.cutoff, preview_user, preview_user)).fetchone()
            if not row:
                return None
            lease = uuid4()
            job = db.execute(f'''UPDATE nightline.reports SET attempts=attempts+1, state='running',
                lease=%s,lease_until=now()+interval '15 minutes' WHERE {OWNER}
                RETURNING user_id,edition,lease,attempts''', (lease, *self.scope, row['user_id'])).fetchone()
            return job

    def active(self, job):
        with self.connect() as db:
            return bool(db.execute(f'''SELECT 1 FROM nightline.reports WHERE {OWNER}
                AND lease=%s AND lease_until>now()''', (*self.scope, job['user_id'], job['lease'])).fetchone())

    def finish(self, job, html):
        # Publish the result and schedule the private notification in one commit.
        with self.connect() as db:
            return db.execute(f'''UPDATE nightline.reports SET html=%s,state=%s,permanent_ticket=%s,
                lease=NULL,lease_until=NULL,notify_pending=true
                WHERE {OWNER} AND lease=%s AND lease_until>now()''',
                (html, 'ready' if html else 'failed', secrets.token_bytes(32) if html else None,
                 *self.scope, job['user_id'], job['lease'])).rowcount == 1

    def exchange(self, ticket):
        raw = base64.urlsafe_b64decode(ticket + '=')
        if base64.urlsafe_b64encode(raw).decode().rstrip('=') != ticket:
            return None
        session = secrets.token_urlsafe(32)
        with self.connect() as db:
            row = db.execute(f'''SELECT user_id FROM nightline.reports
                WHERE {SCOPE} AND cutoff=%s AND state='ready' AND permanent_ticket=%s
                  AND now()>=%s FOR KEY SHARE''', (*self.scope, self.cutoff, raw, self.opens)).fetchone()
            if not row:
                # Legacy one-use links retain their original deadline, never become perpetual.
                row = db.execute(f'''UPDATE nightline.reports SET ticket=NULL,ticket_until=NULL
                    WHERE {SCOPE} AND cutoff=%s AND state='ready' AND ticket=%s
                    AND ticket_until>now() AND now()>=%s RETURNING user_id''',
                    (*self.scope, self.cutoff, digest(ticket), self.opens)).fetchone()
            if not row:
                return None
            db.execute('DELETE FROM nightline.sessions WHERE expires_at<=now()')
            db.execute('''INSERT INTO nightline.sessions (session_hash,persona,report_year,group_id,user_id)
                          VALUES (%s,%s,%s,%s,%s)''', (digest(session), *self.scope, row['user_id']))
            return session

    def read(self, session):
        with self.connect() as db:
            row = db.execute(f'''SELECT html FROM nightline.reports r WHERE {SCOPE} AND cutoff=%s
                AND state='ready' AND now()>=%s AND ((session_hash=%s AND session_until>now()) OR EXISTS (
                    SELECT 1 FROM nightline.sessions s WHERE s.session_hash=%s AND s.expires_at>now()
                    AND (s.persona,s.report_year,s.group_id,s.user_id)=(r.persona,r.report_year,r.group_id,r.user_id)))''',
                (*self.scope, self.cutoff, self.opens, digest(session), digest(session))).fetchone()
            return row['html'] if row else None
