"""Candidate and redemption UI over a synthetic, browser-local HTTPS origin."""
import importlib.util
import unittest
from types import SimpleNamespace
from urllib.parse import urlsplit


@unittest.skipUnless(all(importlib.util.find_spec(p) for p in ('flask','waitress','psycopg','playwright')),
                     '需要安装夜行线服务依赖和 Playwright')
class Station(unittest.TestCase):
    def test_ticket_is_exchanged_only_on_submit(self):
        from playwright.sync_api import sync_playwright, expect
        from nightline.service import Settings, make_app

        site = 'https://nightline.test'
        url = site + '/2026/'
        code = 'A_-' + 'X'*40
        link = url + '#ticket=' + code
        requests, errors = [], []
        client = make_app(Settings(SimpleNamespace(year=2026),site,'',image_origin='https://images.test')).test_client()

        def respond(route):
            req = route.request
            path = urlsplit(req.url).path
            if req.url.startswith('https://images.test/'):
                return route.abort()
            if not req.url.startswith(url) or code in req.url:
                errors.append('unexpected destination')
                return route.abort()
            if path == '/2026/exchange':
                requests.append((req.method, req.post_data_json))
                return route.fulfill(status=[403,503,204][len(requests)-1])
            if path == '/2026/report':
                return route.fulfill(body='OK')
            res = client.get(path)
            return route.fulfill(status=res.status_code,headers=dict(res.headers),body=res.data)

        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={'width':390,'height':844},reduced_motion='reduce')
            page.on('pageerror',lambda e: errors.append(str(e)))
            page.route('**/*',respond)
            page.goto(link)
            field = page.get_by_label('私人车票')
            submit = page.get_by_role('button')
            expect(field).to_have_value(code)
            expect(page).to_have_url(url)
            self.assertFalse(requests)
            submit.click()
            expect(field).to_have_value('')
            expect(page.get_by_role('status')).to_contain_text('核对票码')
            expect(submit).to_be_enabled()
            for bad in ('',code[:-1],link.replace('2026','2025'),link.replace('nightline.test','other.test')):
                field.fill(bad)
                field.press('Enter')
                expect(field).to_have_attribute('aria-invalid','true')
            self.assertEqual(len(requests),1)
            field.fill(link)
            expect(field).to_have_value(code)
            submit.click()
            expect(page.get_by_role('status')).to_contain_text('重试')
            field.fill(' '+code+' ')
            field.press('Enter')
            expect(page).to_have_url(url+'report')
            self.assertEqual(requests,[('POST',{'ticket':code})]*3)
            self.assertFalse(errors)
            browser.close()
