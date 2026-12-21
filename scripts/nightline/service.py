"""Run from scripts/: python -m nightline.service migrate|web|bot|worker."""
import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta
import gzip
import hmac
import logging
import os
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

from flask import Flask, Response, abort, request
import psycopg
from waitress import serve

import annual
from .store import Store


COOKIE = '__Secure-nightline'
RANDOM = re.compile(r'[A-Za-z0-9_-]{43}')
log = logging.getLogger('nightline')


@dataclass(frozen=True)
class Settings:
    store: Store
    origin: str
    token: str
    ai: bool = False
    preview_user: str = ''
    image_origin: str = ''

    @classmethod
    def load(cls, mode):
        env = os.environ
        persona = env['ALBEDO_ANNUAL_PERSONA']
        group = env['ALBEDO_ANNUAL_GROUP']
        year = int(env.get('ALBEDO_ANNUAL_YEAR', '2026'))
        end = datetime(year+1, 1, 1, tzinfo=annual.CN)
        cutoff = datetime.fromisoformat(env['ALBEDO_ANNUAL_CUTOFF']) if env.get('ALBEDO_ANNUAL_CUTOFF') else end-timedelta(microseconds=1)
        opens = datetime.fromisoformat(env['ALBEDO_ANNUAL_OPENS']) if env.get('ALBEDO_ANNUAL_OPENS') else end
        if not cutoff.tzinfo or not opens.tzinfo or cutoff.astimezone(annual.CN).year != year or opens < cutoff:
            raise ValueError('截止与开放时间必须包含时区、年份匹配且按序排列')
        origin = env['ALBEDO_ANNUAL_ORIGIN'].rstrip('/')
        url = urlsplit(origin)
        if not (url.hostname and not url.username and not url.password and origin == 'https://'+url.netloc
                and re.fullmatch(r'[a-zA-Z0-9.-]+(:[0-9]{1,5})?', url.netloc)):
            raise ValueError('需要 HTTPS 站点源，不含路径')
        token = env.get('ALBEDO_ANNUAL_TOKEN', '')
        if mode == 'bot' and (len(token)<32 or not token.isascii() or token.strip()!=token):
            raise ValueError('缺少内部身份凭证')
        if not persona.strip() or not re.fullmatch('[1-9][0-9]{0,19}', group) or not env['ALBEDO_ANNUAL_DSN'].strip():
            raise ValueError('缺少人格、群或 PG 连接')
        store = Store(env['ALBEDO_ANNUAL_DSN'], persona, year, group, cutoff.astimezone(annual.CN), opens.astimezone(annual.CN))
        preview = env.get('ALBEDO_ANNUAL_PREVIEW_USER','')
        if env.get('ALBEDO_ANNUAL_PUBLIC') != '1' and not re.fullmatch('[1-9][0-9]{0,19}', preview):
            raise ValueError('内测须指定唯一的私聊账号')
        images = env.get('ALBEDO_ANNUAL_IMAGE_ORIGIN', '') if mode == 'web' else ''
        if images and not re.fullmatch(r'https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?', images):
            raise ValueError('图片源必须是 HTTPS 源，不含路径')
        return cls(store, origin, token, env.get('ALBEDO_ANNUAL_AI') == '1', preview, images)


def ticket_message(cfg, ticket):
    return ('你的车票已准备好啦。永久有效，随时可以回来重温这一年。持票人可查看完整报告。\n'
            f'{cfg.origin}/{cfg.store.year}/#ticket={ticket}')


FAILED = '这次没能生成或通过核验。请稍后再发 /年度报告 重试。'


def reply(cfg, user, action):
    s = cfg.store
    guide = (f'月白夜行线 · {s.year} 年\n发送 /年度报告 生成或领取。仅使用指定群本人发言（含旧档），'
             f'截至 {s.cutoff:%Y-%m-%d %H:%M:%S}，{s.opens:%Y-%m-%d %H:%M} 起可领（北京时间）。')
    if cfg.ai:
        guide += '\n生成时会把筛选的原话、时间和统计交给配置的模型服务及上游写稿和审核。'
    guide += '\n永久车票仅私发，持票人可阅读完整报告，不提供自助删除。'
    if action == 'help':
        return guide
    state, ticket = s.command(user, action, ai=cfg.ai)
    if ticket:
        return ticket_message(cfg, ticket)
    return {
        'missing': '还没有生成，发送 /年度报告 即可开始。',
        'queued': '收到啦，正在排队。生成完成并开放后，我会私聊把车票送给你。',
        'running': '我还在整理你的回忆，不用重复申请。整理好会私聊你。',
        'failed': FAILED,
        'waiting': f'车票已准备好，{s.opens:%Y-%m-%d %H:%M}（北京时间）开放领取。',
        'ready': '回忆已经整理好啦，发送 /年度报告 领票。',
        'conflict': '报告截止日期与当前活动不一致，请联系管理员。',
    }[state]


def make_app(cfg, *, internal=False):
    app = Flask(__name__, static_folder=None)
    app.config['MAX_CONTENT_LENGTH'] = 2048
    s = cfg.store

    @app.after_request
    def protect(response):
        response.headers.setdefault('Cache-Control', 'private, no-store')
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Content-Security-Policy'] = "frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'none'"
        return response

    @app.errorhandler(psycopg.Error)
    def unavailable(_):
        return '夜行线暂时停靠，请稍后再试。', 503

    if internal:
        if len(cfg.token)<32:
            raise ValueError('需要内部身份凭证')

        @app.before_request
        def authorize():
            if not hmac.compare_digest(request.headers.get('Authorization', '').encode(), ('Bearer '+cfg.token).encode()):
                abort(403)

        def check_user(user):
            if not re.fullmatch('[1-9][0-9]{0,19}', user) or (cfg.preview_user and user != cfg.preview_user):
                abort(403)

        @app.post('/internal/notification')
        def notification():
            if request.get_json(silent=True) != {'group':s.group, 'preview':cfg.preview_user}:
                abort(403)
            job = s.notification(cfg.preview_user)
            if not job:
                return {}
            user, ticket = job
            return {'user': user, 'message': ticket_message(cfg, ticket) if ticket else FAILED}

        @app.post('/internal/command')
        def command():
            data = request.get_json(silent=True)
            if not isinstance(data, dict) or data.keys() != {'user','action','group'} or not all(isinstance(v, str) for v in data.values()):
                abort(400)
            check_user(data['user'])
            if data['group'] != s.group:
                abort(403)
            if data['action'] not in ('status','help','claim'):
                abort(400)
            return {'message': reply(cfg, data['user'], data['action'])}

        @app.post('/internal/mcp')
        def mcp():
            rpc = request.get_json(silent=True)
            if not isinstance(rpc, dict) or rpc.get('jsonrpc') != '2.0':
                abort(400)
            method = rpc.get('method')
            out = {'jsonrpc':'2.0', 'id':rpc.get('id')}
            tools = {'annual_status':'只读查询当前发言者的年报进度，不领票、不创建报告',
                     'annual_info':'查询月白夜行线时间和生成方式', 'annual_guide':'查询车票领取说明'}
            if method == 'initialize':
                result = dict(protocolVersion='2024-11-05', capabilities={'tools':{}},
                              serverInfo={'name':'nightline','version':'1'})
            elif method == 'notifications/initialized':
                return '', 202
            elif method == 'tools/list':
                result = {'tools':[dict(name=k, description=v, inputSchema={'type':'object','properties':{},'additionalProperties':False}) for k,v in tools.items()]}
            elif method == 'tools/call':
                user = request.headers.get('X-Albedo-Actor-Id','')
                check_user(user)
                channel = request.headers.get('X-Albedo-Channel','')
                if channel != 'qq:private:'+user and (cfg.preview_user or channel != 'qq:group:'+s.group):
                    abort(403)
                params = rpc.get('params')
                if not isinstance(params, dict) or not isinstance(params.get('name'),str) or params['name'] not in tools or params.get('arguments',{}) not in ({},None):
                    return dict(out,error={'code':-32602,'message':'仅支持无参数的本人查询'})
                msg = reply(cfg,user,'status' if params['name']=='annual_status' else 'help')
                result = {'content':[{'type':'text','text':msg}]}
            else:
                return dict(out,error={'code':-32601,'message':'Method not found'})
            return dict(out,result=result)

        return app

    prefix = f'/{s.year}/'
    assets = dict(annual.online_assets())
    asset_root = next(path.removesuffix('/book.js') for path in assets if path.endswith('/book.js'))
    landing = (Path(__file__).with_name('station.html').read_text(encoding='utf8')
               .replace('YEAR', str(s.year)).replace('ASSET_ROOT', asset_root))
    if cfg.image_origin:
        cdn_font = f'{cfg.image_origin}{prefix}{asset_root}/fonts/serif-400.woff2'
        css_key = f'{asset_root}/book.css'
        assets[css_key] = assets[css_key].decode('utf-8').replace(
            "src:url(fonts/serif-400.woff2) format('woff2')",
            f"src:url({cdn_font}) format('woff2'),url(fonts/serif-400.woff2) format('woff2')", 1
        ).encode('utf-8')
        landing = landing.replace(
            f"src:url({asset_root}/fonts/serif-400.woff2) format('woff2')",
            f"src:url({cdn_font}) format('woff2'),url({asset_root}/fonts/serif-400.woff2) format('woff2')", 1
        )
    compressed = {k:gzip.compress(v, mtime=0) for k,v in assets.items() if k.endswith(('.js','.css'))}

    def image_route(html, names):
        loader = (f'<script src="images.js" data-root="{prefix}{asset_root}/img/" '
                  f'data-origin="{cfg.image_origin}" data-images="{names}"></script>')
        if names == pictures:
            loader = (f'<link rel="preload" as="style" href="{asset_root}/book.css">'
                      f'<link rel="modulepreload" href="{asset_root}/book.js">'+loader)
        out = (html.replace("img-src 'self'", "img-src 'self' blob:", 1)
               .replace("connect-src 'none'", "connect-src 'self'", 1)
               .replace("connect-src 'self'", f"connect-src 'self' {cfg.image_origin}".strip(), 1)
               .replace('<title>', loader+'<title>', 1))
        if cfg.image_origin:
            if "font-src 'self'" in out:
                out = out.replace("font-src 'self'", f"font-src 'self' {cfg.image_origin}", 1)
            else:
                out = out.replace("img-src 'self' blob:;", f"img-src 'self' blob:; font-src 'self' {cfg.image_origin};", 1)
        return out

    pictures = ' '.join(Path(k).stem for k in assets if k.endswith('.webp') and not Path(k).stem.startswith('compact-'))
    landing = image_route(landing, 'logotype village express')

    @app.get(prefix+'images.js')
    def images_script():
        return Response(Path(__file__).with_name('images.js').read_bytes(), mimetype='text/javascript')

    @app.get(prefix)
    def station():
        return landing

    @app.get(prefix+'station.js')
    def station_script():
        return Response(Path(__file__).with_name('station.js').read_bytes(), mimetype='text/javascript')

    @app.get(prefix+'assets/<path:name>')
    def asset(name):
        key = 'assets/'+name
        data = assets.get(key)
        if data is None:
            abort(404)
        kind = {'.js':'text/javascript','.css':'text/css','.webp':'image/webp','.woff2':'font/woff2'}[Path(name).suffix]
        headers = {'Cache-Control':'public, max-age=31536000, immutable'}
        if key in compressed:
            headers['Vary'] = 'Accept-Encoding'
            if request.accept_encodings['gzip'] > 0:
                data = compressed[key]
                headers['Content-Encoding'] = 'gzip'
        return Response(data, mimetype=kind, headers=headers)

    @app.post(prefix+'exchange')
    def exchange():
        if request.headers.get('Origin') != cfg.origin:
            abort(403)
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or data.keys() != {'ticket'} or not isinstance(data['ticket'], str) or not RANDOM.fullmatch(data['ticket']):
            abort(400)
        session = s.exchange(data['ticket'])
        if not session:
            abort(403)
        response = Response(status=204)
        response.set_cookie(COOKIE, session, max_age=7200, secure=True, httponly=True, samesite='Lax', path=prefix+'report')
        return response

    @app.get(prefix+'report')
    def report():
        cookie = request.cookies.get(COOKIE,'')
        html = s.read(cookie) if RANDOM.fullmatch(cookie) and not request.args else None
        if html is None:
            return '请重新打开原车票链接验票，无需重新领票。', 403
        # Bind previously generated documents to the current build without rewriting any chat text.
        html = re.sub(r'(<(?:link rel="stylesheet" href|script type="module" src)=")assets/[a-f0-9]+/book\.',
                      rf'\g<1>{asset_root}/book.', html)
        return image_route(html, pictures)

    return app


def process_one(cfg, archive, db, bridge=None, config=None):
    store = cfg.store
    job = store.take(cfg.preview_user)
    if not job:
        return False

    def model(prompt, data):
        if not cfg.ai or not bridge or not config or not store.active(job):
            raise ValueError('AI 未启用或授权已失效')
        return annual.albedo_call(bridge, config, prompt, data)

    try:
        if job['attempts'] > 3:
            raise RuntimeError('任务租约多次超期')
        rows, audit = annual.collect(archive, db, store.group, job['user_id'], store.year, store.cutoff)
        html = generate(cfg, job['user_id'], rows, audit, model if job['edition']=='ai' else None)
    except Exception as exc:
        log.warning('生成未通过：%s', type(exc).__name__)
        html = None
    store.finish(job, html)
    return True


def generate(cfg, user, rows, audit, model):
    store = cfg.store
    voice = None
    if model:
        path = Path(os.environ['ALBEDO_ANNUAL_SOUL'])
        voice = annual.read_voice(path, store.persona, store.group, user, store.year, store.cutoff)
    return annual.render(rows, audit, store.year, store.cutoff, online=True, model_call=model, voice=voice)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=('migrate','bot','web','worker'))
    mode = parser.parse_args().mode
    cfg = Settings.load(mode)
    if mode == 'migrate':
        cfg.store.migrate()
    elif mode == 'worker':
        archive = Path(os.environ['ALBEDO_ANNUAL_ARCHIVE'])
        db = Path(os.environ['ALBEDO_ANNUAL_SQLITE'])
        bridge = Path(os.environ['ALBEDO_ANNUAL_BRIDGE']) if cfg.ai else None
        config = Path(os.environ['ALBEDO_ANNUAL_CONFIG']) if cfg.ai else None
        while True:
            try:
                if process_one(cfg, archive, db, bridge, config):
                    continue
            except psycopg.Error:
                log.warning('数据库暂时不可用')
            time.sleep(5)
    else:
        internal = mode == 'bot'
        serve(make_app(cfg, internal=internal), host='127.0.0.1', port=8941 if internal else 8942,
              threads=4, max_request_body_size=2048, expose_tracebacks=False)


if __name__ == '__main__':
    main()
