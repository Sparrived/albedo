"""Optional Chromium acceptance check. Synthetic records only."""
import unittest
import tempfile
from pathlib import Path
from datetime import datetime

from annual import CN, Message, render

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright, '需要 Playwright 和 Chromium')
class SkyBook(unittest.TestCase):
    def test_long_speech_and_letter_fit_without_skipping(self):
        from annual import illustrated
        setup = '你说过明天见，后来你真的来跟我说早上好。' * 9
        after = '这一页，我想再留一会儿。' * 18
        letter = '等到明年，我们再来翻一翻。' * 32
        page_html = illustrated('<section><small>2026</small><h1>今夜</h1></section>'
            f'<section><small>01</small><h2>去年的信</h2><p>{setup}</p>'
            '<blockquote><time>2026.12.01　01:00:00</time><br>明天见</blockquote>'
            f'<p style="color:#ffe1ac">{after}</p></section>'
            f'<section><small>回信</small><h2>写给你</h2><p>{letter}</p></section><footer>晚安</footer>')
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
            file = Path(tmp) / 'story.html'
            file.write_text(page_html, encoding='utf8')
            browser = pw.chromium.launch()
            for width,height in [(320,568),(390,844)]:
                page = browser.new_page(viewport=dict(width=width,height=height), reduced_motion='reduce', has_touch=True)
                page.goto(file.as_uri())
                page.locator('.hand-ticket').tap()
                shown = []
                for _ in range(50):
                    if page.locator('footer.in-view').count():
                        break
                    self.assertLessEqual(page.locator('main').evaluate('b=>b.scrollHeight-b.clientHeight'), 3)
                    shown.extend(page.locator('.in-view :is(.speech,blockquote):visible,.in-view.letter.opened>p:visible').evaluate_all(
                        'nodes=>nodes.map(n=>n.lastChild.textContent)'))
                    page.keyboard.press('ArrowRight')
                self.assertTrue(page.locator('footer.in-view').count())
                self.assertEqual(''.join(shown),setup+'明天见'+after+letter)
                page.close()
            browser.close()

    def test_atlas_is_personal_and_offline(self):
        at = datetime(2026, 6, 21, 22, tzinfo=CN)
        rows = [Message(at.replace(day=n), '早安', str(i)) for i, n in enumerate([2, 21, 21])]
        errors = []
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(reduced_motion='reduce', offline=True)
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.on('request', lambda req: errors.append('external') if req.url.startswith('http') else None)
            page.set_default_timeout(5000)
            for sample in ([], rows[:1], rows):
                report = Path(tmp) / f'{len(sample)}.html'
                report.write_text(render(sample, {}, 2026, at), encoding='utf8')
                page.goto(report.as_uri())
                page.wait_for_selector('.aboard .hand-ticket')
                self.assertEqual(page.locator('.pass').count(), 0)
                self.assertTrue(page.locator('.controls').is_hidden())
                self.assertEqual(page.locator('.star-chart').count(), int(bool(sample)))
                page.mouse.wheel(0, 2200)
                page.keyboard.press('PageDown')
                self.assertEqual(page.evaluate('scrollY'), 0)
                self.assertTrue(page.locator('section:first-child.in-view').count())
                self.assertTrue(page.locator('.beacon').is_hidden())
                if not sample:
                    page.locator('.hand-ticket').press('Enter')
                else:
                    page.get_by_label('检票上车').click()
                self.assertTrue(page.locator('nav [aria-label="记忆目录"]').is_hidden())
                self.assertTrue(page.get_by_label('回到上一步').is_hidden())
                self.assertEqual(page.locator('.route button,.horizon button:not(.join-stars),.atlas-side > button,.recall button,button.keepsake').count(), 0)
                page.keyboard.press('ArrowLeft')
                self.assertTrue(page.locator('main > :nth-child(2).in-view').count())
                if sample:
                    self.assertTrue(page.locator('.controls').is_hidden())
                    page.locator('.ticket').click()
                    if len(sample)>1:
                        track = page.get_by_label('选择发言日')
                        track.press('Home')
                        self.assertEqual(page.locator('.horizon output').inner_text(), '06 / 02')
                        track.press('End')
                        self.assertIn('2 条消息', page.locator('.horizon p').inner_text())
                        track.press('ArrowLeft')
                        self.assertTrue(page.locator('.timetable.in-view').count())
                        # Separate deliberate taps from the 260 ms double-tap guard.
                        page.wait_for_timeout(280)
                        page.locator('.join-stars').click()
                    page.get_by_label('查看六月的星座').click()
                    reading = page.locator('.atlas-read').inner_text()
                    self.assertIn(f'6 月 {sample[-1].at.day} 日', reading)
                    self.assertIn(f'{len(sample)} 条消息', reading)
                    page.wait_for_timeout(280)
                    page.locator('.star-gate').click()
                    if len(sample)>1:
                        page.keyboard.press('ArrowRight')
                    page.wait_for_selector('.portrait.on')
                    self.assertGreater(page.locator('.actor-eye-iris-l').evaluate('e => e.offsetWidth'), 20)
                    page.get_by_label('摸摸月白的头').click()
                    self.assertTrue(page.locator('.actor.happy').count())
                    for w, h in [(320, 568), (1280, 720)]:
                        page.set_viewport_size({'width': w, 'height': h})
                        self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), w)
                for _ in range(8):
                    if page.locator('footer.in-view').count():
                        break
                    self.assertTrue(page.get_by_label('选站回看').is_hidden())
                    page.keyboard.press('ArrowRight')
                page.wait_for_selector('footer.in-view')
                if len(sample) > 1:
                    with page.expect_download() as result:
                        page.get_by_label('下载 PNG 纪念卡').click()
                    self.assertTrue(result.value.path().read_bytes().startswith(b'\x89PNG'))
                page.get_by_label('选站回看').click()
                page.locator('dialog button').nth(2).click()
                self.assertTrue(page.locator('main > :nth-child(2).in-view').count())
                self.assertTrue(page.locator('nav [aria-label="记忆目录"]').is_visible())
            browser.close()
        self.assertEqual(errors, [])
