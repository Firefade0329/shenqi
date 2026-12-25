# -*- coding: utf-8 -*-
"""测试公用：模拟的 B 站接口和临时仓库。不联网，不读真实登录信息，不碰仓库里的数据。"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / 'pipeline'), str(REPO / 'tools')]

import check_inventory  # noqa: E402,F401
import fetch_bili  # noqa: E402
import progress  # noqa: E402

NAV, ARC, PAGELIST, PLAYER = fetch_bili.EP_NAV, fetch_bili.EP_ARC, fetch_bili.EP_PAGELIST, fetch_bili.EP_PLAYER
SUBTITLE = 'https://subtitle.test/'
OLD_DATE = '2026-11-01'


def page(n, cid, part=None, duration=60):
    return {'page': n, 'cid': cid, 'part': part or f'part{cid}', 'duration': duration}


def video(bvid, created, length='1:00'):
    return {'bvid': bvid, 'title': f'【神奇】{bvid}', 'created': created, 'length': length}


def sub_name(bvid, p):
    return f"{bvid}_p{p['page']}_{p['cid']}.json"


def with_sub(bvid, p, **extra):
    """登记为有字幕的分P。"""
    return dict(p, has_subtitle=True, sub_type='ai-zh', sub_file=sub_name(bvid, p), items_count=1, total_chars=2, **extra)


def no_sub(p, checked=OLD_DATE, **extra):
    """登记为没有字幕的分P；checked=None 表示从未在登录状态下查过。"""
    return dict(p, has_subtitle=False, **({'subtitle_checked_at': checked} if checked else {}), **extra)


def entry(v, *pages):
    return {'bvid': v['bvid'], 'title': v['title'], 'total_duration': sum(p['duration'] for p in pages),
            'pubdate': v['created'], 'pages': list(pages)}


class FakeBili:
    """代替 urllib.request.urlopen。calls 记下每次请求，未知地址直接报错。"""

    def __init__(self):
        self.login = True          # nav 的 isLogin
        self.need_login = False    # 字幕接口返回空列表并声明需要登录
        self.listing = []          # 投稿列表，新→旧
        self.pages = {}            # bvid → 分P
        self.subs = {}             # cid → 字幕正文文字
        self.rules = []            # [(接口, 参数条件, 回应)]，回应是 bytes、dict 或异常
        self.calls = []

    def rule(self, endpoint, answer, **params):
        self.rules.append((endpoint, {k: str(v) for k, v in params.items()}, answer))

    def count(self, endpoint):
        return sum(1 for e, _ in self.calls if e == endpoint)

    def __call__(self, req, timeout=None):
        url, _, query = req.full_url.partition('?')
        params = dict(urllib.parse.parse_qsl(query))
        self.calls.append((url, params))
        for endpoint, cond, answer in self.rules:
            if endpoint == url and all(params.get(k) == v for k, v in cond.items()):
                break
        else:
            answer = self.answer(url, params)
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(answer if isinstance(answer, bytes) else json.dumps(answer).encode())

    def answer(self, url, params):
        if url == NAV:
            return {'code': 0 if self.login else -101, 'data': {
                'isLogin': self.login,
                'wbi_img': {'img_url': f"https://i/{'0' * 32}.png", 'sub_url': f"https://i/{'1' * 32}.png"}}}
        if url == ARC:
            start = (int(params['pn']) - 1) * 50
            return ok({'list': {'vlist': self.listing[start:start + 50]}, 'page': {'count': len(self.listing)}})
        if url == PAGELIST:
            pages = self.pages.get(params['bvid'])
            return ok(pages) if pages else {'code': -404, 'message': '啥都木有'}
        if url == PLAYER:
            cid = int(params['cid'])
            has = cid in self.subs and not self.need_login
            return ok({'need_login_subtitle': self.need_login, 'subtitle': {'subtitles': [
                {'lan': 'ai-zh', 'subtitle_url': f'{SUBTITLE}{cid}'}] if has else []}})
        if url.startswith(SUBTITLE):
            return {'body': [{'from': 0, 'to': 1, 'sid': 1, 'location': 2, 'music': 0,
                              'content': self.subs[int(url[len(SUBTITLE):])]}]}
        raise AssertionError(f'测试里出现了未模拟的请求：{url}')


def ok(data):
    return {'code': 0, 'data': data}


def http_error(code):
    return urllib.error.HTTPError('https://api.test/', code, 'blocked', {}, None)


class RepoCase(unittest.TestCase):
    """每个测试一个临时 git 仓库，两个脚本的 ROOT 都指向它。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.bili = FakeBili()
        env = {k: v for k, v in os.environ.items() if k != 'BILI_SESSDATA' and not k.startswith('GIT_')}
        for p in (mock.patch.object(fetch_bili, 'ROOT', str(self.root)),
                  mock.patch.object(progress, 'ROOT', self.root),
                  mock.patch.object(progress, 'EXPANSION', self.root / 'kb_trial/curation/vod_expansion'),
                  mock.patch('urllib.request.urlopen', self.bili),
                  mock.patch('time.sleep'),
                  mock.patch.dict(os.environ, env, clear=True)):
            p.start()
            self.addCleanup(p.stop)
        self.write('kb_trial/curated_high_quality.json', {'entries': []})
        self.repo([], [])

    # ---- 仓库内容 ----
    def write(self, rel, obj):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, indent=2),
                        encoding='utf-8', newline='\n')

    def repo(self, listed, inventory):
        """写投稿清单和登记，并补上登记里提到的字幕文件。"""
        self.write('all_search_videos.json', {'total_count': len(listed), 'keyword': '神奇', 'mid': 592610, 'videos': listed})
        self.write('subtitle_inventory.json', inventory)
        for v in inventory:
            for p in v['pages']:
                if p.get('sub_file'):
                    self.write(f"subtitles/{p['sub_file']}", {'bvid': v['bvid'], 'cid': p['cid'], 'body': [{'content': '旧字幕'}]})

    def commit(self):
        git = ['git', '-c', 'user.name=t', '-c', 'user.email=t@test', '-c', 'commit.gpgsign=false']
        for args in (['init', '-q'], ['add', '-A'], ['commit', '-q', '-m', 'x']):
            subprocess.run(git + args, cwd=self.root, check=True, capture_output=True)

    def tree(self):
        """{相对路径: 内容}，用来断言「什么都没变」。"""
        return {f.relative_to(self.root).as_posix(): f.read_bytes()
                for f in self.root.rglob('*') if f.is_file() and '.git' not in f.relative_to(self.root).parts}

    def inventory(self):
        return json.loads((self.root / 'subtitle_inventory.json').read_text(encoding='utf-8'))

    def pages_of(self, bvid):
        return next(v['pages'] for v in self.inventory() if v['bvid'] == bvid)

    def listed(self):
        return [v['bvid'] for v in json.loads((self.root / 'all_search_videos.json').read_text(encoding='utf-8'))['videos']]

    def sub_files(self):
        return sorted(f.name for f in (self.root / 'subtitles').glob('*')) if (self.root / 'subtitles').exists() else []

    def runs(self):
        return [r for f in self.root.glob('runs/*_fetch/manifest.json')
                for r in json.loads(f.read_text(encoding='utf-8'))['runs']]

    # ---- 运行脚本 ----
    def run_main(self, module, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = module.main(list(argv))
        self.out, self.err = out.getvalue(), err.getvalue()
        return code

    def fetch(self, *argv):
        self.bili.calls.clear()
        return self.run_main(fetch_bili, *argv)

    def progress(self, *argv):
        return self.run_main(progress, *argv)
