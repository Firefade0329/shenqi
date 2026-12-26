# -*- coding: utf-8 -*-
"""pipeline/fetch_bili.py 的回归测试。接口全部模拟，数据写在临时目录。

运行：python -m unittest discover -s tests
"""
import http.client
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from support import (ARC, NAV, OLD_DATE, PAGELIST, PLAYER, SUBTITLE, RepoCase, entry, fetch_bili, http_error, no_sub,
                     ok, page, video, with_sub)

A, B, C = video('BVaaa', 300), video('BVbbb', 200), video('BVccc', 100)
AUDIO = {'has_audio': True, 'audio_file': 'audios/x.m4a', 'audio_size_bytes': 9, 'audio_size_mb': 0.1}
BLOCKS = [http_error(412), http_error(429)] + [{'code': c, 'message': 'x'} for c in (-352, -799, -412, -509)] \
    + [ok({'v_voucher': 'voucher_x'})]


class LoginTest(RepoCase):
    """「没拿到」不等于「没有字幕」。"""

    def setUp(self):
        super().setUp()
        self.repo([A], [])
        self.bili.pages = {'BVaaa': [page(1, 11), page(2, 12)]}

    def test_not_logged_in_stops_before_writing(self):
        self.bili.login, self.bili.need_login = False, True
        before = self.tree()
        self.assertEqual(self.fetch('subtitles', '--new'), 3)
        self.assertEqual(self.tree(), before)
        self.assertEqual([e for e, _ in self.bili.calls], [NAV])

    def test_dry_run_without_login_reports_unknown(self):
        self.bili.login, self.bili.need_login = False, True
        before = self.tree()
        self.assertEqual(self.fetch('--dry-run', 'subtitles', '--new'), 0)
        self.assertIn('状态未知', self.out)
        self.assertNotIn('无字幕', self.out)
        self.assertEqual(self.tree(), before)

    def test_login_lost_midway(self):
        """nav 说已登录，查到一半接口要求登录：停止，这个视频什么都不写。"""
        self.bili.subs = {11: '有字幕'}
        self.bili.rule(PLAYER, ok({'need_login_subtitle': True, 'subtitle': {'subtitles': []}}), cid=12)
        before = self.tree()
        self.assertEqual(self.fetch('subtitles', '--new'), 3)
        self.assertEqual(self.tree(), before)

    def test_expired_cookie_counts_as_not_logged_in(self):
        self.bili.login = False
        with mock.patch.dict(os.environ, BILI_SESSDATA='expired'):
            self.assertEqual(self.fetch('subtitles', '--new'), 3)

    def test_confirmed_no_subtitle(self):
        self.assertEqual(self.fetch('subtitles', '--new'), 0)
        for p in self.pages_of('BVaaa'):
            self.assertIs(p['has_subtitle'], False)
            self.assertRegex(p['subtitle_checked_at'], r'^\d{4}-\d\d-\d\d$')

    def test_unclear_answer_is_not_recorded_as_no_subtitle(self):
        """返回内容缺字幕列表，或有字幕条目却没有地址：都算查询失败。"""
        for data in (None, {}, {'subtitle': {}},
                     {'subtitle': {'subtitles': [{'lan': 'ai-zh', 'subtitle_url': ''}]}}):
            with self.subTest(data=data):
                self.repo([A], [])
                self.bili.rules = []
                self.bili.rule(PLAYER, ok(data), cid=11)
                self.assertEqual(self.fetch('subtitles', '--new'), 1)
                self.assertEqual(self.inventory(), [])

    def test_subtitle_file_without_body_is_not_recorded_as_no_subtitle(self):
        """有字幕条目，但下载到的内容里没有正文列表：是坏数据，不是没有字幕。"""
        for doc in ({}, {'code': -1}, {'body': None}):
            with self.subTest(doc=doc):
                self.repo([A], [])
                self.bili.subs, self.bili.rules = {11: '有字幕'}, []
                self.bili.rule(f'{SUBTITLE}11', doc)
                self.assertEqual(self.fetch('subtitles', '--new'), 1)
                self.assertEqual((self.inventory(), self.sub_files()), ([], []))

    def test_sessdata_never_printed_or_written(self):
        self.bili.subs = {11: '有字幕'}
        with mock.patch.dict(os.environ, BILI_SESSDATA='sessdata-for-test'):
            self.assertEqual(self.fetch('subtitles', '--new'), 0)
        self.assertNotIn('sessdata-for-test', self.out + self.err)
        self.assertFalse([k for k, v in self.tree().items() if b'sessdata-for-test' in v])


class ArchivedDataTest(RepoCase):
    """已归档的字幕和历史字段不被改写。"""

    def test_archived_subtitle_is_not_downgraded_or_refetched(self):
        self.repo([A], [entry(A, with_sub('BVaaa', page(1, 11), **AUDIO), no_sub(page(2, 12), **AUDIO))])
        self.bili.pages = {'BVaaa': [page(1, 11), page(2, 12)]}
        self.bili.subs = {12: '新补发'}          # 接口此刻查不到 P1 的字幕
        before = self.tree()
        self.assertEqual(self.fetch('subtitles', 'BVaaa'), 0)
        p1, p2 = self.pages_of('BVaaa')
        self.assertEqual(p1, with_sub('BVaaa', page(1, 11), **AUDIO))
        self.assertTrue(p2['has_subtitle'])
        self.assertEqual({k: p2[k] for k in AUDIO}, AUDIO)
        self.assertEqual(self.tree()['subtitles/BVaaa_p1_11.json'], before['subtitles/BVaaa_p1_11.json'])
        self.assertNotIn('11', [p.get('cid') for _, p in self.bili.calls])

    def test_unknown_fields_survive_when_still_no_subtitle(self):
        old = no_sub(page(1, 11), checked=None, note='人工备注', **AUDIO)
        self.repo([A], [entry(A, old)])
        self.bili.pages = {'BVaaa': [page(1, 11)]}
        self.assertEqual(self.fetch('subtitles', '--recheck'), 0)
        new = self.pages_of('BVaaa')[0]
        self.assertTrue(new.pop('subtitle_checked_at'))
        self.assertEqual(new, old)

    def test_failed_video_keeps_its_old_record(self):
        old = [entry(A, with_sub('BVaaa', page(1, 11)), no_sub(page(2, 12), **AUDIO)), entry(B, no_sub(page(1, 21)))]
        self.repo([A, B], old)
        self.bili.pages = {'BVbbb': [page(1, 21)]}   # BVaaa 查询返回 -404
        self.bili.subs = {21: '新补发'}
        self.assertEqual(self.fetch('subtitles', '--recheck'), 1)
        self.assertEqual(self.inventory()[0], old[0])
        self.assertTrue(self.pages_of('BVbbb')[0]['has_subtitle'])


class ExternalOutTest(RepoCase):
    """--out 指向临时目录做验证：沿用仓库里的登记，但只写临时目录。"""

    def test_repo_is_used_but_not_touched(self):
        self.repo([A], [entry(A, with_sub('BVaaa', page(1, 11), **AUDIO), no_sub(page(2, 12), **AUDIO))])
        self.bili.pages, self.bili.subs = {'BVaaa': [page(1, 11), page(2, 12)]}, {12: '新补发'}
        before = self.tree()
        with tempfile.TemporaryDirectory() as out:
            self.assertEqual(self.fetch('--out', out, 'subtitles', '--recheck'), 0)
            files = {f.relative_to(out).as_posix(): f.read_text(encoding='utf-8') for f in Path(out).rglob('*.json')}
        self.assertEqual(self.tree(), before)
        p1, p2 = json.loads(files['subtitle_inventory.json'])[0]['pages']
        self.assertEqual(p1, with_sub('BVaaa', page(1, 11), **AUDIO))
        self.assertEqual((p2['has_subtitle'], p2['audio_file']), (True, AUDIO['audio_file']))
        self.assertIn('subtitles/BVaaa_p2_12.json', files)
        manifest = next(v for k, v in files.items() if k.startswith('runs/'))
        self.assertIn('<external>', manifest)
        self.assertNotIn(out, manifest)                             # 本机路径不写进记录


class PageChangeTest(RepoCase):
    """分P按 cid 对应，不看页码。"""

    def setUp(self):
        super().setUp()
        self.p1, self.p2 = with_sub('BVaaa', page(1, 11), **AUDIO), no_sub(page(2, 12))
        self.repo([A], [entry(A, self.p1, self.p2)])

    def test_added_page(self):
        self.bili.pages = {'BVaaa': [page(1, 11), page(2, 12), page(3, 13)]}
        self.bili.subs = {13: '新分P'}
        self.assertEqual(self.fetch('check'), 0)
        self.assertIn('新增 1  消失 0', self.out)
        self.assertEqual(self.fetch('subtitles', 'BVaaa'), 0)
        self.assertEqual([p['cid'] for p in self.pages_of('BVaaa')], [11, 12, 13])
        self.assertEqual(self.pages_of('BVaaa')[0], self.p1)
        self.assertIn('BVaaa_p3_13.json', self.sub_files())

    def test_added_page_without_subtitle_is_kept(self):
        self.bili.pages = {'BVaaa': [page(1, 11), page(2, 12), page(3, 13)]}
        self.assertEqual(self.fetch('subtitles', 'BVaaa'), 0)
        self.assertIs(self.pages_of('BVaaa')[2]['has_subtitle'], False)

    def test_removed_page_is_marked_then_restored(self):
        self.bili.pages = {'BVaaa': [page(1, 12)]}
        self.assertEqual(self.fetch('check'), 0)
        self.assertIn('消失 1', self.out)
        self.assertEqual(self.fetch('subtitles', 'BVaaa'), 0)
        self.assertIn(dict(self.p1, missing_at_source=True), self.pages_of('BVaaa'))
        self.assertIn('BVaaa_p1_11.json', self.sub_files())
        before = self.tree()                                        # 已标记的不再反复算作变化
        self.assertEqual(self.fetch('check'), 0)
        self.assertIn('分P有变化 0 个', self.out)
        self.assertEqual(self.fetch('subtitles', 'BVaaa'), 0)
        self.assertEqual(self.tree(), before)
        self.bili.pages = {'BVaaa': [page(1, 11), page(2, 12)]}
        self.assertEqual(self.fetch('subtitles', 'BVaaa'), 0)
        self.assertEqual(self.pages_of('BVaaa')[0], self.p1)

    def test_replaced_page_keeps_both(self):
        """同一页码换了 cid（重新上传）：新的照常登记，旧的保留。"""
        self.bili.pages = {'BVaaa': [page(1, 99), page(2, 12)]}
        self.bili.subs = {99: '重传后的字幕'}
        self.assertEqual(self.fetch('subtitles', 'BVaaa'), 0)
        self.assertEqual({p['cid'] for p in self.pages_of('BVaaa')}, {99, 12, 11})
        self.assertEqual(self.sub_files(), ['BVaaa_p1_11.json', 'BVaaa_p1_99.json'])

    def test_reordered_pages(self):
        self.bili.pages = {'BVaaa': [page(1, 12), page(2, 11)]}
        self.assertEqual(self.fetch('check'), 0)
        self.assertIn('换顺序 2', self.out)
        self.assertIn('分P有变化 1 个', self.out)
        self.assertEqual(self.fetch('subtitles', 'BVaaa'), 0)
        moved = self.pages_of('BVaaa')[1]
        self.assertEqual(moved, dict(self.p1, page=2))              # 只有页码变，归档文件名不变
        self.assertEqual(self.sub_files(), ['BVaaa_p1_11.json'])
        self.assertEqual(self.fetch('check'), 0)
        self.assertIn('分P有变化 0 个', self.out)

    def test_check_is_read_only_and_survives_deleted_video(self):
        self.repo([A, B], [entry(A, self.p1, self.p2), entry(B, no_sub(page(1, 21)))])
        self.bili.login, self.bili.pages = False, {'BVbbb': [page(1, 21), page(2, 22)]}
        before = self.tree()
        self.assertEqual(self.fetch('check'), 1)
        self.assertIn('查询失败 1 个', self.out)
        self.assertIn('BVbbb 登记 1P / 现有 2P  新增 1', self.out)
        self.assertEqual(self.tree(), before)


class ThreePendingVideos(RepoCase):
    """三部已登记、还没抓取的录播，每部两个分P，都有字幕。"""

    def setUp(self):
        super().setUp()
        self.repo([A, B, C], [])
        self.bili.pages = {v['bvid']: [page(1, v['created'] + 1), page(2, v['created'] + 2)] for v in (A, B, C)}
        self.bili.subs = {c: '字幕' for c in (301, 302, 201, 202, 101, 102)}

    def data_tree(self):
        return {k: v for k, v in self.tree().items() if not k.startswith('runs/')}

    def reset(self):
        for f in list(self.root.glob('subtitles/*')) + list(self.root.glob('runs/*/*')):
            f.unlink()
        self.repo([A, B, C], [])

    def finished_tree(self):
        """一次抓完、没有中断时的数据，之后恢复到抓取前。"""
        self.assertEqual(self.fetch('subtitles', '--new'), 0)
        done = self.data_tree()
        self.reset()
        return done


class RiskControlTest(ThreePendingVideos):
    """被拦就停：不重试，不换接口，已抓完的保留。"""

    def test_every_block_signal_stops_at_once(self):
        for argv, endpoint in ((['subtitles', '--new'], NAV), (['subtitles', '--new'], PAGELIST),
                               (['subtitles', '--new'], PLAYER), (['list', '--write'], ARC),
                               (['register', 'BVzzz'], PAGELIST), (['check', 'BVaaa', 'BVbbb'], PAGELIST)):
            for answer in BLOCKS:
                with self.subTest(argv=argv, endpoint=endpoint, answer=answer):
                    self.reset()
                    before = self.tree()
                    self.bili.rules = []
                    self.bili.rule(endpoint, answer)
                    self.assertEqual(self.fetch(*argv), 2)
                    self.assertEqual(self.bili.calls[-1][0], endpoint)
                    self.assertEqual(self.bili.count(endpoint), 1)
                    self.assertEqual(self.tree(), before)

    def test_blocked_midway_keeps_finished_videos_and_resumes(self):
        clean = self.finished_tree()
        self.bili.rule(PLAYER, http_error(412), cid=202)            # BVbbb 的第 2 个分P被拦
        self.assertEqual(self.fetch('subtitles', '--new'), 2)
        self.assertEqual(self.bili.calls[-1][1]['cid'], '202')
        self.assertEqual([v['bvid'] for v in self.inventory()], ['BVaaa'])
        self.assertEqual(self.sub_files(), ['BVaaa_p1_301.json', 'BVaaa_p2_302.json'])
        self.assertEqual(self.runs()[-1]['result']['not_fetched'], ['BVbbb', 'BVccc'])
        self.bili.rules = []
        self.assertEqual(self.fetch('subtitles', '--new'), 0)
        self.assertNotIn('BVaaa', [p.get('bvid') for _, p in self.bili.calls])
        self.assertEqual(self.data_tree(), clean)

    def test_blocked_list_does_not_register_half(self):
        """列表翻到第 2 页被拦：只登记第 1 页会留下以后再也扫不到的空档，所以整个不登记。"""
        self.repo([C], [])
        self.bili.listing = [video(f'BVn{i}', 1000 - i) for i in range(60)] + [C]
        self.bili.rule(ARC, http_error(412), pn=2)
        before = self.tree()
        self.assertEqual(self.fetch('list', '--write'), 2)
        self.assertEqual(self.tree(), before)


class ResumeTest(ThreePendingVideos):
    """分批、中断后续抓、重复运行，结果都和一次抓完相同。"""

    def test_batches_then_repeat(self):
        clean = self.finished_tree()
        for want in (['BVaaa'], ['BVaaa', 'BVbbb'], ['BVaaa', 'BVbbb', 'BVccc']):
            self.assertEqual(self.fetch('subtitles', '--new', '--limit', '1'), 0)
            self.assertEqual([v['bvid'] for v in self.inventory()], want)
            self.assertEqual(self.bili.count(ARC), 0)               # 续抓不请求投稿列表
        self.assertEqual(self.data_tree(), clean)
        self.assertEqual(len(self.runs()), 3)                       # 同一天的记录追加，不覆盖
        before = self.tree()
        self.assertEqual(self.fetch('subtitles', '--new'), 0)
        self.assertIn('待抓取 0 个', self.out)
        self.assertEqual(self.tree(), before)

    def test_failed_videos_do_not_use_up_the_limit(self):
        """已删除的视频一直失败，排在最前也不能挡住后面的。"""
        del self.bili.pages['BVaaa']
        self.assertEqual(self.fetch('subtitles', '--new', '--limit', '1'), 1)
        self.assertEqual([v['bvid'] for v in self.inventory()], ['BVbbb'])

    def test_crash_between_subtitle_and_inventory(self):
        """字幕文件写了、登记还没写就中断：重跑后与没有中断时相同。"""
        clean, real = self.finished_tree(), fetch_bili.dump_json

        def crash(path, obj, dry):
            if path.endswith('subtitle_inventory.json'):
                raise KeyboardInterrupt
            return real(path, obj, dry)
        with mock.patch.object(fetch_bili, 'dump_json', crash), self.assertRaises(KeyboardInterrupt):
            self.fetch('subtitles', '--new')
        self.assertEqual(self.inventory(), [])
        self.assertEqual(self.fetch('subtitles', '--new'), 0)
        self.assertEqual(self.data_tree(), clean)

    def test_crash_while_writing_inventory_leaves_old_file_intact(self):
        self.assertEqual(self.fetch('subtitles', '--new', '--limit', '1'), 0)
        before, real_open = self.inventory(), open

        def broken_open(path, mode='r', *a, **k):
            f = real_open(path, mode, *a, **k)
            if 'w' in mode and 'subtitle_inventory.json' in str(path):
                real_write = f.write

                def half(text):
                    real_write(text[:len(text) // 2])
                    f.flush()
                    raise KeyboardInterrupt
                return _Writer(f, half)
            return f
        with mock.patch('builtins.open', broken_open), self.assertRaises(KeyboardInterrupt):
            self.fetch('subtitles', '--new')
        self.assertEqual(self.inventory(), before)


class _Writer:
    def __init__(self, f, write):
        self.f, self.write = f, write

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.f.close()


class SingleFailureTest(RepoCase):
    """一个视频出错只影响它自己：不写半成品，其余照常。"""

    def test_one_bad_video(self):
        bad = {'分P接口报错': (PAGELIST, {'code': -500, 'message': 'x'}, {'bvid': 'BVbbb'}),
               '字幕接口报错': (PLAYER, {'code': -500, 'message': 'x'}, {'cid': 22}),
               '网络错误': (PLAYER, TimeoutError('timeout'), {'cid': 22}),
               '传输中断': (PLAYER, http.client.IncompleteRead(b''), {'cid': 22}),
               '字幕文件不是 JSON': (f'{SUBTITLE}22', b'<html>', {}),
               '分P接口不是 JSON': (PAGELIST, b'<html>', {'bvid': 'BVbbb'})}
        for name, (endpoint, answer, params) in bad.items():
            with self.subTest(name):
                self.repo([A, B, C], [])
                for f in self.root.glob('subtitles/*'):
                    f.unlink()
                self.bili.rules = []
                self.bili.pages = {'BVaaa': [page(1, 11)], 'BVbbb': [page(1, 21), page(2, 22)], 'BVccc': [page(1, 31)]}
                self.bili.subs = {11: 'a', 21: 'b', 22: 'b', 31: 'c'}
                self.bili.rule(endpoint, answer, **params)
                self.assertEqual(self.fetch('subtitles', '--new'), 1)
                self.assertEqual([v['bvid'] for v in self.inventory()], ['BVaaa', 'BVccc'])
                self.assertEqual(self.sub_files(), ['BVaaa_p1_11.json', 'BVccc_p1_31.json'])
                self.assertEqual([f['bvid'] for f in self.runs()[-1]['result']['failed']], ['BVbbb'])
                self.bili.rules = []
                self.assertEqual(self.fetch('subtitles', '--new'), 0)
                self.assertEqual([v['bvid'] for v in self.inventory()], ['BVaaa', 'BVbbb', 'BVccc'])

    def test_unregistered_bv_is_refused(self):
        self.bili.pages = {'BVzzz': [page(1, 1)]}
        before = self.tree()
        self.assertEqual(self.fetch('subtitles', 'BVzzz'), 1)
        self.assertIn('先运行 list --write 或 register', self.err)
        self.assertEqual(self.tree(), before)


class RegisterTest(RepoCase):
    """投稿列表被拦时，凭已知的 BV 号登记：只请求分P接口。"""

    def setUp(self):
        super().setUp()
        self.old = video('BV1old', 1793000000)
        self.repo([self.old], [entry(self.old, no_sub(page(1, 1)))])
        self.bili.pages = {
            'BV1new': [dict(page(1, 11, '31229274-20261130-190000-001-看看新干员', 7201), ctime=1796036401),
                       dict(page(2, 12, '31229274-20261130-210000-001-看看新干员', 59), ctime=1796043600)],
            'BV1mid': [dict(page(1, 21, '录制-31229274-20261101-190000-001-打活动'), ctime=1793530800)],
            'BV1who': [dict(page(1, 31, '第一期'), ctime=1796036401)]}
        self.bili.subs = {11: '字幕', 12: '字幕', 21: '字幕'}

    def entries(self):
        return json.loads((self.root / 'all_search_videos.json').read_text(encoding='utf-8'))

    def test_registers_from_bv_or_link_then_fetches_without_the_list(self):
        self.assertEqual(self.fetch('register', 'BV1mid', 'https://www.bilibili.com/video/BV1new/?p=2&vd_source=x'), 0)
        self.assertEqual({e for e, _ in self.bili.calls}, {PAGELIST})
        doc = self.entries()
        self.assertEqual([v['bvid'] for v in doc['videos']], ['BV1new', 'BV1mid', 'BV1old'])   # 新→旧
        self.assertEqual(doc['total_count'], 3)
        self.assertEqual(doc['videos'][0], {
            'bvid': 'BV1new', 'title': '【神祇读神奇】看看新干员│20261130直播', 'created': 1796036401,
            'length': '121:00', 'registered_from': 'pagelist'})
        self.assertEqual(self.fetch('subtitles', '--new'), 0)
        self.assertEqual(self.bili.count(ARC), 0)
        self.assertEqual([v['bvid'] for v in self.inventory()], ['BV1new', 'BV1mid', 'BV1old'])
        self.assertEqual(self.inventory()[0]['pubdate'], 1796036401)

    def test_registered_video_is_left_alone(self):
        self.assertEqual(self.fetch('register', 'BV1new'), 0)
        before = self.tree()
        self.assertEqual(self.fetch('register', 'BV1new', 'BV1old'), 0)
        self.assertEqual((self.bili.calls, self.tree()), ([], before))
        self.bili.listing = [video('BV1new', 1796036401), self.old]
        self.assertEqual(self.fetch('list', '--write'), 0)
        self.assertEqual(self.tree(), before)

    def test_list_finds_a_video_missed_between_registered_ones(self):
        """手动登记的可能漏掉中间某一部：投稿列表恢复后，不能因为连续遇到它们就停。"""
        known = [dict(video(f'BVr{i}', 1796000000 - i), registered_from='pagelist') for i in range(12)]
        old = [video(f'BVo{i}', 1793000000 - i) for i in range(60)]
        self.repo(known + old, [])
        missed = video('BVmissed', 1795000000)
        self.bili.listing = known + [missed] + old
        self.assertEqual(self.fetch('list', '--write'), 0)
        self.assertIn('BVmissed', self.listed())
        self.assertEqual(self.bili.count(ARC), 1)                    # 遇到足够多从列表登记的，照样提前停

    def test_other_rooms_need_a_checked_title(self):
        """分P名里没有直播间号，看不出是谁的录播：不登记，也不影响同一次的其他视频。"""
        self.assertEqual(self.fetch('register', 'BV1who', 'BV1mid'), 1)
        self.assertIn('--title', self.err)
        self.assertEqual(self.listed(), ['BV1mid', 'BV1old'])
        self.assertEqual(self.fetch('register', 'BV1who', '--title', '【神祇读神奇】核对过'), 0)
        self.assertEqual(self.entries()['videos'][0]['title'], '【神祇读神奇】核对过')

    def test_bad_answers_and_input_register_nothing(self):
        before = self.tree()
        self.bili.pages['BV1new'][1].pop('ctime')                    # 发布时间不能猜
        for argv in (['BV1new'], ['BV1gone'], ['https://b23.tv/abc']):
            with self.subTest(argv=argv):
                self.assertEqual(self.fetch('register', *argv), 1)
                self.assertEqual(self.tree(), before)
        with self.assertRaises(SystemExit):                          # 一个标题不能给两部录播
            self.fetch('register', 'BV1new', 'BV1mid', '--title', 'x')

    def test_blocked_midway_keeps_what_is_registered(self):
        self.bili.rule(PAGELIST, http_error(412), bvid='BV1mid')
        self.assertEqual(self.fetch('register', 'BV1new', 'BV1mid', 'BV1who'), 2)
        self.assertEqual([p['bvid'] for _, p in self.bili.calls], ['BV1new', 'BV1mid'])
        self.assertEqual(self.listed(), ['BV1new', 'BV1old'])

    def test_dry_run_writes_nothing(self):
        before = self.tree()
        self.assertEqual(self.fetch('--dry-run', 'register', 'BV1new'), 0)
        self.assertEqual(self.tree(), before)


class ListTest(RepoCase):
    def test_new_videos_are_registered_and_survive_a_later_block(self):
        """投稿列表经常被拦，好不容易拿到的登记不能因为随后抓字幕失败而丢掉。"""
        self.repo([C], [entry(C, no_sub(page(1, 31)))])
        self.bili.listing = [A, B, C]
        self.assertEqual(self.fetch('list', '--write'), 0)
        self.assertEqual(self.listed(), ['BVaaa', 'BVbbb', 'BVccc'])
        self.bili.rule(PAGELIST, http_error(412))
        self.assertEqual(self.fetch('subtitles', '--new'), 2)
        self.assertEqual(self.listed(), ['BVaaa', 'BVbbb', 'BVccc'])
        self.bili.rules, self.bili.pages = [], {'BVaaa': [page(1, 11)], 'BVbbb': [page(1, 21)]}
        self.assertEqual(self.fetch('subtitles', '--new'), 0)
        self.assertEqual(self.bili.count(ARC), 0)
        self.assertEqual([v['bvid'] for v in self.inventory()], ['BVaaa', 'BVbbb', 'BVccc'])

    def test_inventory_only_video_gets_registered_without_refetch(self):
        self.repo([C], [entry(A, no_sub(page(1, 11))), entry(C, no_sub(page(1, 31)))])
        self.bili.listing = [A, C]
        self.assertEqual(self.fetch('list', '--write'), 0)
        self.assertEqual(self.listed(), ['BVaaa', 'BVccc'])
        self.assertEqual(self.fetch('subtitles', '--new'), 0)
        self.assertIn('待抓取 0 个', self.out)

    def test_other_streamers_are_ignored(self):
        self.repo([C], [])
        self.bili.listing = [dict(A, title='别的主播'), C]
        before = self.tree()
        self.assertEqual(self.fetch('list', '--write'), 0)
        self.assertEqual(self.tree(), before)

    def test_empty_list_is_an_error_not_no_news(self):
        self.repo([C], [])
        before = self.tree()
        for data in (None, {}, {'list': {'vlist': []}, 'page': {'count': 0}}):
            with self.subTest(data=data):
                self.bili.rules = []
                self.bili.rule(ARC, ok(data))
                self.assertEqual(self.fetch('list', '--write'), 1)
                self.assertEqual(self.tree(), before)


class NoNoiseTest(RepoCase):
    """没有实质变化就不改仓库，跑完不需要清理工作区。"""

    def setUp(self):
        super().setUp()
        self.repo([A, B, C], [entry(A, with_sub('BVaaa', page(1, 11)), no_sub(page(2, 12))),
                              entry(B, no_sub(page(1, 21))), entry(C, no_sub(page(1, 31)))])
        self.bili.listing = [A, B, C]
        self.bili.pages = {'BVaaa': [page(1, 11), page(2, 12)], 'BVbbb': [page(1, 21)], 'BVccc': [page(1, 31)]}

    def test_nothing_new(self):
        for argv in (['subtitles', '--new', '--limit', '3'], ['list', '--write'], ['list'], ['check'],
                     ['subtitles', '--recheck'], ['subtitles', 'BVaaa']):
            with self.subTest(argv=argv):
                before = self.tree()
                self.assertEqual(self.fetch(*argv), 0)
                self.assertEqual(self.tree(), before)

    def test_permanent_failure_leaves_no_trace(self):
        self.repo([video('BVgone', 400), A, B, C], self.inventory())
        before = self.tree()
        self.assertEqual(self.fetch('subtitles', '--new'), 1)
        self.assertEqual(self.tree(), before)

    def test_recheck_writes_only_the_video_that_changed(self):
        self.bili.subs = {21: '新补发'}
        old = self.inventory()
        self.assertEqual(self.fetch('subtitles', '--recheck'), 0)
        new = self.inventory()
        self.assertEqual([new[0], new[2]], [old[0], old[2]])
        self.assertTrue(new[1]['pages'][0]['has_subtitle'])
        self.assertEqual(self.runs()[-1]['result']['unchanged'], ['BVaaa', 'BVccc'])

    def test_first_check_is_a_change(self):
        """未检查 → 确认无字幕，要写下来。"""
        self.repo([C], [entry(C, no_sub(page(1, 31), checked=None))])
        self.assertEqual(self.fetch('subtitles', '--recheck'), 0)
        self.assertIn('subtitle_checked_at', self.pages_of('BVccc')[0])

    def test_recheck_in_batches_reaches_every_video(self):
        """分批补查靠日期记住查到哪了：从未查过的在前，其余从早到晚，不会每次都查同几个。"""
        self.repo([A, B, C], [entry(A, no_sub(page(1, 11), checked='2026-11-03')),
                              entry(B, no_sub(page(1, 21), checked=OLD_DATE)), entry(C, no_sub(page(1, 31), checked=None))])
        self.bili.pages['BVaaa'] = [page(1, 11)]
        seen = []
        for _ in range(3):
            self.assertEqual(self.fetch('subtitles', '--recheck', '--limit', '1'), 0)
            seen += [p['cid'] for e, p in self.bili.calls if e == PLAYER]
        self.assertEqual(seen, ['31', '21', '11'])


if __name__ == '__main__':
    unittest.main()
