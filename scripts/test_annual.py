import json
import re
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from annual import CN, LETTER, OUTLINE, PROMPT, Message, candidates, collect, online_assets, render, story


def writer(verdict=None):
    """One reviewed chapter over the first candidate of the only month."""
    def call(prompt, data):
        if prompt == OUTLINE:
            return dict(threads=[dict(angle='画画', ids=[data['months']['2026-10'][0]['id']])])
        if prompt == PROMPT:
            return dict(title='星光', chapters=[dict(heading='画笔', body='翻开画册。', ids=list(data['evidence']))])
        if prompt == LETTER:
            return dict(letter=['给你的信。'])
        return verdict or dict(grounded=True, private=True, personal=True)
    return call


class Yearbook(unittest.TestCase):
    def test_scoped_voice_and_neutral_review(self):
        import annual
        now = datetime(2026,10,1,tzinfo=CN)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'SOUL.md'
            path.write_text('# 你是月白\n## 性格与气质\n- **温和机灵、情绪平稳**：好奇\n'
                            '- **和朋友相处**：自然\n- **说话感觉**：独有声线\n- **和甲的关系**：专属称呼\n'
                            '## 你的真实世界\n不应传递',encoding='utf8')
            sample = dict(time=now.isoformat(), text='甲你好喵', role='assistant', actor='self',channel='qq:group:22')
            examples = [sample,dict(sample,role='user'),dict(sample,actor='123'),
                        dict(sample,channel='qq:private:33'),dict(sample,time=(now+timedelta(days=1)).isoformat())]
            path.with_name('readers.json').write_text(json.dumps({'a':{'2026':{'22':{'33':dict(name='甲',creator=True,examples=examples)}}}}))
            for scope in [('b','22','33',2026),('a','23','33',2026),('a','22','34',2026),('a','22','33',2025)]:
                other = annual.read_voice(path,*scope,now)
                self.assertNotIn('专属称呼',str(other))
                self.assertFalse(other[2])
            voice = annual.read_voice(path,'a','22','33',2026,now)
        self.assertEqual(voice[2],['甲你好喵'])
        self.assertNotIn('不应传递',voice[0])
        seen=[]
        def call(prompt,data):
            if prompt.startswith(annual.REVIEW):
                self.assertNotIn('独有声线',prompt)
                self.assertNotIn('口吻样本',data)
                self.assertEqual(data['broadcast']['total'],'好多话呀喵')
                return dict(grounded=len(seen)>3, private=True, personal=True)
            self.assertIn('专属称呼',prompt)
            self.assertEqual(data['口吻样本'],['甲你好喵'])
            self.assertEqual(data['facts']['收信人']['称呼'],'甲')
            seen.append(prompt)
            if OUTLINE in prompt:return writer()(OUTLINE,data)
            if PROMPT in prompt:return dict(writer()(PROMPT,data),broadcast={'total':'好多话呀喵'})
            if LETTER in prompt:return writer()(LETTER,data)
            return data['plan']
        page=render([Message(now,'第一次画星星','a')],{},2026,now,model_call=call,voice=voice,online=True)
        self.assertEqual(len(seen),4)
        self.assertIn('好多话呀喵',page)
        self.assertNotIn('甲你好喵',page)
        self.assertNotIn('专属称呼',page)

    def test_fact_repair_must_pass_new_review(self):
        now = datetime(2026,10,1,tzinfo=CN)
        rows = [Message(now,'第一次画星星','a')]
        def generate(approved):
            def call(prompt,data):
                if prompt in (OUTLINE, PROMPT, LETTER):
                    return writer()(prompt,data)
                if prompt == annual.REVIEW:
                    return dict(grounded=approved and data['plan']['title']=='修订稿',private=True,personal=True)
                return dict(data['plan'],title='修订稿')
            return render(rows,{},2026,now,online=True,model_call=call)
        import annual
        self.assertIn('修订稿',generate(True))
        with self.assertRaises(ValueError):
            generate(False)

    def test_personal_atlas_does_not_embed_unselected_text(self):
        now = datetime(2026, 2, 28, 23, 59, tzinfo=CN)
        rows = [Message(now + timedelta(minutes=i), '验证码不该被嵌入图表', str(i)) for i in range(3)]
        page = render(rows, {}, 2026, rows[-1].at)
        self.assertIn('data-days="[[2, 28, 1], [3, 1, 2]]"', page)
        hours = json.loads(page.split('data-hours="')[1].split('"')[0])
        self.assertEqual((hours[0], hours[23], sum(hours)), (2, 1, 3))
        self.assertNotIn(rows[0].text, page)

    def test_bookmark_and_punchline(self):
        now = datetime(2026, 1, 1, tzinfo=CN)
        rows = [Message(now, '画好了', 'a'), Message(now, '电话', 'b')]
        groups, index = candidates(rows, [], ['a'])
        self.assertEqual(list(index.values()), rows[:1])
        for ref in ['b', 'missing']:
            with self.assertRaises(ValueError):
                candidates(rows, [], [ref])
        ch = dict(heading='画笔', body='等一下。', ids=list(index), after='让我看看！')
        def page():
            return render(rows, {}, 2026, now, bookmarks=['a'], planner=lambda _: dict(
                title='星光', chapters=[ch], letter=['晚安。']))
        html = page()
        self.assertLess(html.index('画好了'), html.index('让我看看'))
        ch['after'] = '<script>'
        self.assertNotIn('画好了', page())
        with self.assertRaises(ValueError):
            render(rows, {}, 2026, now, bookmarks=['a'], model_call=self.fail)

    def test_rhythm_and_short_phrases(self):
        from annual import rhythm, catchphrases, Counter
        now = datetime(2026, 1, 1, tzinfo=CN)
        rows = [Message(now+timedelta(days=i), word, str(i)) for i in range(16) if i != 3
                for word in ['？','早安','晚安','私人内容']]
        html = rhythm(rows, Counter(m.at.date() for m in rows))
        self.assertIn('15 天', html)
        self.assertIn('<b>12</b>', html)
        self.assertNotIn('私人内容', catchphrases(rows))
        self.assertIn('「？」　15 次', catchphrases(rows))

    def test_monthly_pool(self):
        rows = [Message(datetime(2026, month, day, tzinfo=CN), text, f'{month}-{day}')
                for month in range(1, 13) for day, text in enumerate([
                    f'我终于完成了第{month}幅作品', f'第{month}次展览在哪里呢', '我的电话是多少呢'], 1)]
        groups, index = candidates(rows, [])
        self.assertEqual(len(index), 24)
        self.assertNotIn('电话', str(groups))
        self.assertEqual({m.at.month for m in index.values()}, set(range(1, 13)))

    def test_review_is_separate_and_fail_closed(self):
        now = datetime(2026, 10, 1, tzinfo=CN)
        rows = [Message(now, '第一次画星星', 'a'), Message(now+timedelta(days=3), '另一页故事', 'b')]
        verdict = dict(grounded=True, private=True, personal=True)
        from annual import OUTLINE, PROMPT, LETTER
        def call(prompt, data):
            if prompt == OUTLINE:
                self.assertEqual(data['facts']['本人消息数'], 2)
                return dict(threads=[dict(angle='画画', ids=[data['months']['2026-10'][0]['id']])])
            self.assertEqual(len(data['evidence']), 1)
            self.assertNotIn('另一页故事', str(data))
            if prompt == PROMPT:
                return dict(title='星光', chapters=[dict(heading='画笔', body='翻开画册。\n“2” ✨', ids=list(data['evidence']))])
            if prompt == LETTER:
                self.assertIn('画笔', str(data['plan']))
                return dict(letter=['给你的信。'*45]*6)
            return verdict
        def page():
            return render(rows, {}, 2026, rows[-1].at, model_call=call)
        self.assertIn('第一次画星星', page())
        self.assertIn('“2” ✨', page())
        self.assertEqual(page().count('给你的信。'), 270)
        for value in [False, 1, 'true', None]:
            verdict['private'] = value
            self.assertNotIn('第一次画星星', page())
            self.assertNotIn('翻开画册', page())

    def test_tomorrow_is_first_message_not_cherry_picked(self):
        now = datetime(2026, 5, 31, 23, tzinfo=CN)
        rows = [Message(now, '明天见', 'a'), Message(now+timedelta(hours=9), '早安', 'b')]
        self.assertCountEqual(candidates(rows, [])[1].values(), rows)
        rows.insert(1, Message(now+timedelta(hours=2), '电话', 'c'))
        self.assertNotIn(rows[0], candidates(rows, [])[1].values())

    def test_editorial_reorder_and_rejection(self):
        now = datetime(2026, 10, 1, tzinfo=CN)
        rows = [Message(now + timedelta(days=i), text, f'Albedo · #{i}')
                for i, text in enumerate(['第一次来这里', '验证码123456', '后来又来了'])]
        draft = {}

        def edit(groups):
            self.assertNotIn('123456', str(groups))
            ids = [group[0]['id'] for group in reversed(groups)]
            draft.update(title='往回翻', chapters=[dict(heading='后来', body='从这页开始。', ids=ids)],
                         letter=['很高兴又见到你。'])
            return draft

        page = render(rows, {}, 2026, rows[-1].at, planner=edit)
        self.assertLess(page.index('后来又来了'), page.index('第一次来这里'))
        self.assertIn('很高兴又见到你', page)
        ids = draft['chapters'][0]['ids']
        for bad in [[], ['unknown'], ids * 2]:
            draft['chapters'][0]['ids'] = bad
            page = render(rows, {}, 2026, rows[-1].at, planner=lambda _: draft)
            self.assertNotIn('<blockquote>', page)
            self.assertNotIn('很高兴又见到你', page)

    def test_model_failure_does_not_expose_candidates(self):
        now = datetime(2026, 10, 1, tzinfo=CN)
        def timeout(groups):
            raise TimeoutError('私人内容')
        page = render([Message(now, '私人内容', 'ref')], {}, 2026, now, planner=timeout)
        self.assertIn('未通过核对', page)
        self.assertNotIn('私人内容', page)

    def test_context_stops_at_boundaries(self):
        now = datetime(2026, 5, 1, tzinfo=CN)
        def page(between, seconds=120, source='Albedo'):
            rows = [Message(now, '试试Blender', 'Albedo · #1'),
                    Message(now+timedelta(seconds=1), between, 'Albedo · #2'),
                    Message(now+timedelta(seconds=seconds), 'Blender真好用', source+' · #3')]
            return render(rows, {}, 2026, rows[-1].at)
        result = page('今晚开工')
        self.assertIn('Blender真好用', result)
        self.assertNotIn('核对出处', result)
        self.assertNotIn('Albedo · #', result)
        for html in (page('验证码'), page('今晚开工',121), page('今晚开工', source='SiriusPulse')):
            self.assertNotIn('Blender真好用', html)
        self.assertNotIn('翻看前后', page('BlenderPlus',121))

    def test_refrain_and_two_questions(self):
        now = datetime(2026, 5, 1, tzinfo=CN)
        rows = [Message(now+timedelta(seconds=s), text, f'Albedo · #{i}')
                for i,(s,text) in enumerate([(0,'醒了没月白'), (1,'小猫晚安啦喵'),
                    (2,'小狗晚安啦喵'), (11,'小鱼晚安啦喵'), (86400,'最早的消息是什么'),
                    (91000,'最早的话是谁说的'), (91020,'我是说最早那句话')])]
        html = render(rows, {}, 2026, rows[-1].at)
        self.assertIn('两次问起', html)
        self.assertIn('连着三句', html)
        for m in rows:
            self.assertEqual(html.count(m.text), 1)
        self.assertTrue(html.index('最早的话是谁说的') < html.index('醒了没月白'))

    def test_plan_requires_matching_action_object_and_time(self):
        start = datetime(2026, 3, 1, tzinfo=CN)
        def titles(end, days=30):
            rows = [Message(start, '我想学吉他', 'a'), Message(start+timedelta(days=days), end, 'b')]
            return [title for title, _, _ in story(rows)]
        self.assertEqual(titles('我终于学会了吉他'), ['后来，又说起了这件事'])
        for end in ('我买了吉他', '我学会了钢琴', '我没学会吉他', '我学会了吉他吗'):
            self.assertNotIn('后来，又说起了这件事', titles(end))
        self.assertNotIn('后来，又说起了这件事', titles('我开始学吉他', 1))

    def test_cross_month_evidence(self):
        texts = ['今天试试Blender', 'Blender验证码', 'Blender真好玩', '用Blender做了杯子']
        rows = [Message(datetime(2026, i, 1, tzinfo=CN), text, str(i))
                for i, text in enumerate(texts, 1)]
        parts = story(rows)
        self.assertEqual(parts[0][0], '又见「Blender」')
        self.assertEqual([m.ref for _, _, quotes in parts for m in quotes], ['1','3','4'])
        self.assertNotIn('又见', render(rows[:3], {}, 2026, rows[-1].at))

    def test_merge(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)
            ts = '2025-12-31T16:01:00Z'
            base = dict(group_id='1', role='human', channel_user_id='2', timestamp=ts,
                        content='第一句话', platform_message_id='42')
            data = [base, base, dict(base, group_id='3'), dict(base, role='assistant'),
                    dict(base, content='戳了一下 月白'), dict(base, channel_user_id='3', content='另一位成员'),
                    dict(base, timestamp='2025-12-31T15:59:59Z')]
            (path/'1.jsonl').write_text('bad\n'+'\n'.join(map(json.dumps, data)), encoding='utf8')
            db = path/'state.db'
            conn = sqlite3.connect(db)
            conn.execute('create table events(seq integer primary key,id,ts,content,channel,actor_id,role,kind,source)')
            for eid, channel, uid, kind in [('mig:1','group:1','2','message'), ('x','private:2','2','message'),
                                            ('y','group:1','3','message'), ('z','group:1','2','poke'),
                                            ('ok','group:1','2','message')]:
                conn.execute("insert into events values(null,?,?,?,?,?,'user',?,'qq')",
                             (eid, ts, eid, 'qq:'+channel, uid, kind))
            conn.commit()
            conn.close()
            rows, audit = collect(path, db, '1','2',2026,datetime(2026,2,1,tzinfo=CN))
            self.assertEqual([m.text for m in rows], ['第一句话','ok'])
            self.assertEqual(audit, {'duplicate':1,'invalid':1,'poke':1,'old_moon_pokes':1})
            from annual import private_batch
            roster, output = path/'participants', path/'batch'
            roster.write_text('2\n3\n4\n')
            args = path, db, '1', roster, 2026, datetime(2026,2,1,tzinfo=CN), output
            private_batch(*args)
            recipients = dict(line.split('\t') for line in (output/'private-index.tsv').read_text().splitlines())
            self.assertEqual(set(recipients), {'2','3','4'})
            pages = {u:(output/f).read_text(encoding='utf8') for u,f in recipients.items()}
            self.assertIn('<br>第一句话</blockquote>', pages['2'])
            self.assertNotIn('<br>第一句话</blockquote>', pages['3'] + pages['4'])
            self.assertIn('<br>另一位成员</blockquote>', pages['3'])
            self.assertNotIn('另一位成员', pages['2'] + pages['4'])
            self.assertIn('没有找到', pages['4'])
            with self.assertRaises(FileExistsError):
                private_batch(*args)

    def test_different_lives(self):
        def page(*words):
            now = datetime(2026,12,1,tzinfo=CN)
            rows = [Message(now-timedelta(days=10*(len(words)-i)), text, f'Albedo · #{i}')
                    for i,text in enumerate(words)]
            return render(rows, {}, 2026, now)
        echo = page('早上好呀','最早的消息是什么')
        self.assertLess(echo.index('最早的消息是什么'), echo.index('早上好呀'))
        self.assertNotIn('醒了。', echo)
        self.assertIn('祝福',page('生日快乐','恭喜'))
        self.assertIn('原样说过 2 次',page('早安','今晚吃什么','今晚吃什么'))
        hidden = page('[引用]他人原话','<script>','验证码123456')
        self.assertNotIn('他人原话',hidden)
        self.assertNotIn('<script>',hidden)
        self.assertNotIn('123456',hidden)
        self.assertIn('没有找到',page())

    def test_online_page_keeps_the_body_and_shares_assets(self):
        now = datetime(2026, 10, 1, tzinfo=CN)
        rows = [Message(now, '第一次画星星', 'a'), Message(now+timedelta(days=3), '另一页故事', 'b')]
        page = render(rows, {}, 2026, rows[-1].at, model_call=writer(), online=True)
        self.assertIn('第一次画星星', page)
        assets = online_assets()
        self.assertEqual(assets, online_assets())
        self.assertTrue(all(re.fullmatch(r'assets/[0-9a-f]{12}/[\w./-]+', key) for key in assets))
        self.assertLessEqual({'book.js', 'book.css'}, {key.rsplit('/', 1)[1] for key in assets})
        refs = re.findall(r'(?:href|src)="(assets/[^"]+)"', page)
        self.assertEqual(len(refs), 2)
        self.assertLessEqual(set(refs), set(assets))
        self.assertIn("script-src 'self'", page)
        for leaked in ('<style', 'data:', 'http://', 'https://', '<script>'):
            self.assertNotIn(leaked, page)
        self.assertIsNone(re.search(r'<script[^>]*>[^<]', page))
        self.assertNotIn('第一次画星星'.encode(), b''.join(assets.values()))
        # Without a model the authorized local rule version is served over the same shared assets.
        local = render(rows, {}, 2026, rows[-1].at, online=True)
        self.assertIn('第一次画星星', local)
        self.assertEqual(set(re.findall(r'(?:href|src)="(assets/[^"]+)"', local)), set(refs))
        # The offline page still carries its own script and art.
        self.assertIn('data:image/webp;base64,', render(rows, {}, 2026, rows[-1].at))

    def test_online_failure_raises_instead_of_hiding_material(self):
        now = datetime(2026, 10, 1, tzinfo=CN)
        rows = [Message(now, '第一次画星星', 'a'), Message(now+timedelta(days=3), '另一页故事', 'b')]
        def timeout(prompt, data):
            raise TimeoutError('私人内容')
        for call in (timeout, writer(dict(grounded=True, private=False, personal=True))):
            with self.assertRaises(ValueError) as caught:
                render(rows, {}, 2026, rows[-1].at, model_call=call, online=True)
            self.assertNotIn('私人内容', str(caught.exception))
        plan = dict(title='星光', chapters=[dict(heading='画笔', body='翻开画册。', ids=['x'])], letter=['给你的信。'])
        for kwargs in (dict(planner=lambda _: plan), dict(bookmarks=['a'], model_call=writer())):
            with self.assertRaises(ValueError):
                render(rows, {}, 2026, rows[-1].at, online=True, **kwargs)

    def test_online_without_evidence_stays_statistical(self):
        now = datetime(2026, 10, 1, tzinfo=CN)
        rows = [Message(now, '验证码123456', 'a'), Message(now, '<script>', 'b')]
        page = render(rows, {}, 2026, now, model_call=self.fail, online=True)
        self.assertIn('没有找到', page)
        self.assertIn('条消息', page)
        self.assertNotIn('123456', page)
