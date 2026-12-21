"""Run only against a disposable PostgreSQL database (ANNUAL_TEST_DSN)."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import secrets
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import annual


@unittest.skipUnless(os.environ.get('ANNUAL_TEST_DSN'), 'requires disposable PostgreSQL')
class Nightline(unittest.TestCase):
    def setUp(self):
        from nightline.service import Settings, Store, make_app
        cutoff = datetime(2024, 12, 31, 23, 59, 59, tzinfo=annual.CN)
        s = Store(os.environ['ANNUAL_TEST_DSN'], 'test-'+secrets.token_hex(12), 2024, '101', cutoff, cutoff)
        s.migrate()
        self.s = s
        self.cfg = Settings(s, 'https://annual.example', secrets.token_hex(32), preview_user='201')
        self.api = make_app(self.cfg, internal=True).test_client()
        self.web = make_app(self.cfg).test_client()
        self.auth = {'Authorization': 'Bearer '+self.cfg.token}
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Path(tmp.name)
        self.db = self.archive/'state.db'
        with sqlite3.connect(self.db) as con:
            con.execute('CREATE TABLE events(seq int,ts,content,actor_id,channel,id,kind,source,role)')
            con.execute("INSERT INTO events VALUES(1,'2024-07-03T01:00:00Z','你好夏天','201','qq:group:101','a','message','qq','user')")
        con.close()
        records = [dict(group_id='101',channel_user_id=user,role='user',timestamp='2024-05-06T10:00:00Z',content=text)
                   for user,text in [('201','清晨的汽笛'),('202','别人的故事')]]
        (self.archive/'101.jsonl').write_text('\n'.join(map(json.dumps,records)),encoding='utf8')

    def tearDown(self):
        with self.s.connect() as db:
            db.execute('DELETE FROM nightline.reports WHERE persona=%s', (self.s.persona,))

    def call(self, action, user='201'):
        result = self.api.post('/internal/command', headers=self.auth, json=dict(group='101',user=user,action=action))
        self.assertEqual(result.status_code, 200)
        return result.json['message']

    def test_private_delivery(self):
        from nightline.service import process_one
        self.assertEqual(self.web.post('/internal/command', headers=self.auth).status_code,404)
        self.assertEqual(self.api.post('/internal/command').status_code,403)
        self.assertEqual(self.api.post('/internal/command', headers=self.auth,
                         json=dict(group='999',user='201',action='reserve')).status_code,403)
        self.assertEqual(self.api.post('/internal/command', headers=self.auth,
                         json=dict(group='101',user='202',action='reserve')).status_code,403)
        self.assertIn('还没有生成',self.call('status'))
        for action in ('delete','reserve','reserve_ai'):
            self.assertEqual(self.api.post('/internal/command',headers=self.auth,
                json=dict(group='101',user='201',action=action)).status_code,400)
        self.assertIsNone(self.s.take())
        self.assertNotIn('#ticket=', self.call('claim'))
        self.assertIn('排队',self.call('claim'))
        self.assertTrue(process_one(self.cfg,self.archive,self.db))
        self.assertFalse(process_one(self.cfg,self.archive,self.db))
        with self.s.connect() as db:
            row = db.execute('SELECT octet_length(permanent_ticket) AS n FROM nightline.reports WHERE persona=%s',
                             (self.s.persona,)).fetchone()
            self.assertEqual(row['n'], 32)
        self.assertEqual(replace(self.s, opens=datetime.now(annual.CN)+timedelta(days=1)).command('201','claim')[0],'waiting')
        self.assertNotIn('#ticket=',self.call('status'))
        def notify():
            return self.api.post('/internal/notification',headers=self.auth,json=dict(group='101',preview='201')).json
        first = notify()
        self.assertEqual(first['user'],'201')
        self.assertEqual(notify(),{})
        ticket = first['message'].split('#ticket=')[1]
        self.assertEqual(self.web.get('/2024/').status_code,200)
        self.assertEqual(self.web.get('/2024/report').status_code,403)
        self.assertEqual(self.web.post('/2024/exchange', json={'ticket':ticket}).status_code,403)
        res = self.web.post('/2024/exchange', json={'ticket':ticket},headers={'Origin':self.cfg.origin},base_url=self.cfg.origin)
        self.assertEqual(res.status_code,204)
        for flag in ['Secure','HttpOnly','SameSite=Lax']:
            self.assertIn(flag,res.headers['Set-Cookie'])
        self.assertEqual(self.call('claim').split('#ticket=')[1], ticket)
        self.assertIsNotNone(self.s.exchange(ticket))
        report = self.web.get('/2024/report',base_url=self.cfg.origin)
        self.assertEqual(report.status_code,200)
        self.assertIn('no-store',report.headers['Cache-Control'])
        self.assertIn('清晨的汽笛',report.text)
        self.assertNotIn('别人的故事',report.text)
        self.assertEqual(self.web.get('/2024/report?user=202',base_url=self.cfg.origin).status_code,403)
        self.assertEqual(self.api.post('/internal/command',headers=self.auth,
            json=dict(group='101',user='201',action='delete')).status_code,400)
        self.assertIsNotNone(self.s.exchange(ticket))

    def test_queries_never_generate_or_expose_ticket(self):
        headers = {**self.auth,'X-Albedo-Actor-Id':'201','X-Albedo-Channel':'qq:private:201'}
        def query(method, **params):
            return self.api.post('/internal/mcp',headers=headers,json=dict(jsonrpc='2.0',id=1,method=method,params=params))
        self.assertEqual(len(query('tools/list').json['result']['tools']),3)
        self.assertIn('还没有生成',query('tools/call',name='annual_status').json['result']['content'][0]['text'])
        self.assertIn('error',query('tools/call',name='annual_status',arguments={'user':'202'}).json)
        self.assertIn('error',query('tools/call',name='delete').json)
        self.assertIsNone(self.s.take())
        self.s.command('201','claim',ai=True)
        job=self.s.take()
        self.assertEqual(job['edition'],'ai')
        self.assertTrue(self.s.finish(job,'secret'))
        self.assertNotIn('#ticket=',query('tools/call',name='annual_status').text)
        headers['X-Albedo-Channel']='qq:group:101'
        self.assertEqual(query('tools/call',name='annual_status').status_code,403)

    def test_backfill_preserves_grants_without_reviving_old_links(self):
        from nightline.store import digest
        s = self.s
        old = secrets.token_urlsafe(32)
        with s.connect() as db:
            db.execute('''INSERT INTO nightline.reports
                (persona,report_year,group_id,user_id,cutoff,edition,state,html,ticket,ticket_until)
                VALUES (%s,%s,%s,'201',%s,'local','ready','old',%s,now()+interval '5 minutes')''',
                (*s.scope,s.cutoff,digest(old)))
        s.migrate()
        permanent = s.command('201','claim')[1]
        s.migrate()
        self.assertEqual(s.command('201','claim')[1],permanent)
        self.assertEqual(s.read(s.exchange(old)),'old')
        self.assertIsNone(s.exchange(old))
        self.assertEqual(s.read(s.exchange(permanent)),'old')

    def test_races_and_resend(self):
        s = self.s
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(list(pool.map(lambda _: s.command('201','claim')[0],range(4))),['queued']*4)
            jobs = list(filter(None,pool.map(lambda _: s.take(),range(4))))
            self.assertEqual(len(jobs),1)
            self.assertEqual(s.command('201','claim')[0],'running')
            self.assertTrue(s.finish(jobs[0],'new'))
            self.assertFalse(s.finish(jobs[0],'stale'))
            self.assertIsNone(s.notification('202'))
            self.assertIsNone(replace(s,opens=datetime.now(annual.CN)+timedelta(days=1)).notification('201'))
            self.assertEqual(sum(bool(n) for n in pool.map(lambda _: s.notification('201'),range(4))),1)
            original = s.command('201','claim')[1]
            ticket = s.command('201','claim')[1]
            self.assertEqual(original,ticket)
            self.assertIsNone(replace(s,group='102').exchange(ticket))
            self.assertIsNone(replace(s,opens=datetime.now(annual.CN)+timedelta(days=1)).exchange(ticket))
            sessions = list(filter(None,pool.map(s.exchange,[ticket]*4)))
            self.assertEqual(len(set(sessions)),4)
            self.assertTrue(all(s.read(cookie)=='new' for cookie in sessions))
            self.assertIsNone(replace(s,persona='other').read(sessions[0]))
            with s.connect() as db:
                db.execute('UPDATE nightline.sessions SET expires_at=now() WHERE persona=%s',(s.persona,))
            self.assertIsNone(s.read(sessions[0]))
            self.assertEqual(s.read(s.exchange(ticket)),'new')
            self.assertIsNone(s.take())
            self.assertIsNone(s.notification('201'))
            self.assertEqual(s.command('201','claim',ai=True)[1],ticket)

    def test_worker_failure_and_expired_lease(self):
        from nightline.service import process_one
        s = self.s
        s.command('201','claim',ai=True)
        job = s.take()
        with s.connect() as db:
            db.execute('UPDATE nightline.reports SET lease_until=now() WHERE lease=%s',(job['lease'],))
        self.assertFalse(s.active(job))
        with patch.dict(os.environ, ALBEDO_ANNUAL_SOUL='synthetic'), \
             patch.object(annual,'read_voice',return_value=('角色口吻',{'身份':'群友'},[])) as voice, \
             patch.object(annual,'albedo_call',return_value={}) as model:
            self.assertTrue(process_one(replace(self.cfg,ai=True),self.archive,self.db,Path('bridge'),Path('config')))
            voice.assert_called_once_with(Path('synthetic'),s.persona,s.group,'201',s.year,s.cutoff)
            model.assert_called_once()
            self.assertIn('角色口吻',model.call_args.args[2])
        self.assertEqual(s.command('201','status'),('failed',None))
        self.assertEqual(s.notification('201'),('201',None))
        with s.connect() as db:
            self.assertIsNone(db.execute('SELECT permanent_ticket FROM nightline.reports WHERE persona=%s',
                                         (s.persona,)).fetchone()['permanent_ticket'])
        self.assertEqual(s.command('201','claim',ai=True)[0],'queued')


if __name__ == '__main__':
    unittest.main(argv=['test_nightline'])
