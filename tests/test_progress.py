# -*- coding: utf-8 -*-
"""tools/progress.py 与 tools/check_inventory.py 的回归测试，重点是定时任务退出前的判断。"""
import contextlib
import datetime
import io
import json
import unittest
from unittest import mock

from support import (NAV, RepoCase, check_inventory, entry, http_error, no_sub, page, progress, sub_name, video,
                     with_sub)

BOUNDARY = '2026-10-15'                      # 每日检查负责这一天及以后，旧录播任务负责以前
BEIJING = datetime.timezone(datetime.timedelta(hours=8))


def at(day, hour=0, minute=0):
    return int(datetime.datetime(2026, *day, hour, minute, tzinfo=BEIJING).timestamp())


NEW, OLD = video('BVnew', at((11, 1), 20)), video('BVold', at((9, 1), 20))


class ProgressCase(RepoCase):
    def transcript(self, v, *pages):
        for p in pages:
            self.write(f"transcripts_txt/{sub_name(v['bvid'], p)[:-5]}.txt", '逐字稿')

    def cite(self, *citations):
        self.write('kb_trial/curated_high_quality.json', {'entries': [{'citations': list(citations)}]})

    def stages(self):
        return {r['stem']: r['stage'] for r in progress.progress()}

    def new_and_old_backlog(self):
        """新旧录播各有一个待提炼的分P，都已提交。"""
        new, old = with_sub('BVnew', page(1, 11)), with_sub('BVold', page(1, 21))
        self.repo([NEW, OLD], [entry(NEW, new), entry(OLD, old)])
        self.transcript(NEW, new)
        self.transcript(OLD, old)
        self.commit()


class PendingTest(ProgressCase):
    def test_backlog_without_new_subtitles_is_still_work(self):
        """上次归档了却没提炼完，这次没有新投稿、没有新字幕：抓取不改文件，但不能结束。"""
        self.new_and_old_backlog()
        self.bili.listing = [NEW, OLD]
        self.bili.pages = {'BVnew': [page(1, 11)], 'BVold': [page(1, 21)]}
        self.assertEqual(self.fetch('subtitles', '--new', '--limit', '3'), 0)
        self.assertEqual(self.fetch('list', '--write'), 0)
        self.assertEqual(self.progress('--pending', '--since', BOUNDARY), 4)
        self.assertIn('未提交的改动\t0 处', self.out)
        self.assertIn('BVnew_p1_11', self.out)

    def test_blocked_fetch_does_not_hide_the_backlog(self):
        self.new_and_old_backlog()
        self.bili.rule(NAV, http_error(412))
        self.assertEqual(self.fetch('subtitles', '--new'), 2)
        self.assertEqual(self.progress('--pending', '--since', BOUNDARY), 4)

    def test_nothing_left(self):
        done = with_sub('BVnew', page(1, 11))
        self.repo([NEW], [entry(NEW, done, no_sub(page(2, 12)))])
        self.transcript(NEW, done)
        self.cite({'bvid_stem': 'BVnew_p1_11'})
        self.commit()
        self.assertEqual(self.progress('--pending', '--since', BOUNDARY), 0)
        self.assertIn('可以结束', self.out)

    def test_registration_without_subtitles_must_be_committed(self):
        """只登记到新录播，还没有字幕：登记是没提交的改动，不能结束。提交之后就可以结束。"""
        self.repo([OLD], [])
        self.commit()
        self.bili.listing = [NEW, OLD]
        self.assertEqual(self.fetch('list', '--write'), 0)
        self.assertEqual(self.progress('--pending', '--since', BOUNDARY), 4)
        self.assertIn('all_search_videos.json', self.out)
        self.commit()
        self.assertEqual(self.progress('--pending', '--since', BOUNDARY), 0)
        self.assertIn('待抓取\t1 部录播', self.out)

    def test_each_local_stage_counts(self):
        archived, reviewing = with_sub('BVnew', page(1, 11)), with_sub('BVnew', page(2, 12))
        self.repo([NEW], [entry(NEW, archived)])
        self.commit()
        self.assertEqual(self.progress('--pending'), 4)                 # 待清洗
        self.assertIn('待清洗\t1 个分P', self.out)
        self.repo([NEW], [entry(NEW, reviewing)])
        self.transcript(NEW, reviewing)
        self.write('kb_trial/curation/vod_expansion/workorders_b/vod_wo_001.json', {'stem': 'BVnew_p2_12'})
        self.commit()
        self.assertEqual(self.progress('--pending'), 4)                 # 待审核并入
        self.assertIn('待审核并入\t1 个分P', self.out)
        self.write('kb_trial/curation/vod_expansion/approved_manifest_b.json', {'status': 'approved'})
        self.commit()
        self.assertEqual(self.progress('--pending'), 0)

    def test_daily_and_backlog_ranges_never_overlap(self):
        """同一个日期切开：每个分P恰好归一个任务，边界当天零点归每日检查。"""
        edge = [video('BVedge0', at((10, 14), 23, 59)), video('BVedge1', at((10, 15)))]
        videos = [NEW, *reversed(edge), OLD]
        pages = {v['bvid']: with_sub(v['bvid'], page(1, 100 + i)) for i, v in enumerate(videos)}
        self.repo(videos, [entry(v, pages[v['bvid']]) for v in videos])
        for v in videos:
            self.transcript(v, pages[v['bvid']])
        self.commit()
        self.progress('--stage', '待提炼', '--since', BOUNDARY)
        daily = {line.split('_')[0] for line in self.out.splitlines()}
        self.progress('--stage', '待提炼', '--before', BOUNDARY)
        backlog = {line.split('_')[0] for line in self.out.splitlines()}
        self.assertEqual((daily, backlog), ({'BVnew', 'BVedge1'}, {'BVedge0', 'BVold'}))


class StageTest(ProgressCase):
    def test_reordered_page_stays_done(self):
        """分P换了顺序：页码变了，已入库、已提炼和待审核的状态都不能变，逐字稿也不用重做。"""
        pages = [with_sub('BVnew', page(n, 10 + n)) for n in (1, 2, 3, 4)]
        self.transcript(NEW, *pages)
        self.cite({'bvid_stem': 'BVnew_p1_11'})
        self.write('runs/20261101_BVnew_llm/manifest.json', {'stems': ['BVnew_p2_12']})     # 提炼后 0 条
        self.write('kb_trial/curation/vod_expansion/workorders_b/vod_wo_001.json', {'stem': 'BVnew_p3_13'})
        want = {'BVnew_p1_11': '已完成', 'BVnew_p2_12': '已完成', 'BVnew_p3_13': '待审核并入', 'BVnew_p4_14': '待提炼'}
        for order in (pages, [dict(p, page=5 - p['page']) for p in reversed(pages)]):
            self.repo([NEW], [entry(NEW, *order)])
            self.assertEqual(self.stages(), want)

    def test_corroboration_is_not_extraction(self):
        pages = [with_sub('BVnew', page(n, 10 + n)) for n in (1, 2)]
        self.repo([NEW], [entry(NEW, *pages)])
        self.transcript(NEW, *pages)
        self.cite({'bvid_stem': 'BVnew_p1_11'}, {'bvid_stem': 'BVnew_p2_12', 'role': 'corroboration'})
        self.assertEqual(self.stages(), {'BVnew_p1_11': '已完成', 'BVnew_p2_12': '待提炼'})

    def test_unregistered_and_unchecked(self):
        self.repo([dict(NEW, length='333:44'), OLD], [entry(OLD, no_sub(page(1, 21)), no_sub(page(2, 22), checked=None))])
        self.assertEqual(self.stages(), {'BVnew': '待抓取', 'BVold_p1_21': '待转写', 'BVold_p2_22': '未检查'})
        self.assertEqual(progress.progress()[0]['duration'], 333 * 60 + 44)
        self.assertEqual(self.progress(), 0)
        self.assertIn('待抓取\t1 部录播\t5.6 小时', self.out)


class CheckInventoryTest(RepoCase):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(check_inventory, 'ROOT', self.root)
        patch.start()
        self.addCleanup(patch.stop)
        self.repo([NEW, OLD], [entry(NEW, with_sub('BVnew', page(1, 11))), entry(OLD, no_sub(page(1, 21)))])

    def check(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            code = check_inventory.main()
        return code, err.getvalue()

    def test_consistent(self):
        self.assertEqual(self.check(), (0, ''))

    def test_problems_are_caught(self):
        good = self.tree()

        def inventory(change):
            inv = json.loads(good['subtitle_inventory.json'])
            change(inv)
            self.write('subtitle_inventory.json', inv)

        def listing(**kw):
            self.write('all_search_videos.json', dict(json.loads(good['all_search_videos.json']), **kw))
        cases = {
            '没有登记': lambda: inventory(lambda inv: inv.pop(0)),                       # 解冲突时丢了登记
            '文件不存在': lambda: (self.root / 'subtitles/BVnew_p1_11.json').unlink(),
            '登记为没有字幕': lambda: inventory(lambda inv: inv[0]['pages'][0].update(has_subtitle=False)),
            '条数不一致': lambda: inventory(lambda inv: inv[0]['pages'][0].update(items_count=7)),
            'cid 重复': lambda: inventory(lambda inv: inv[1]['pages'][0].update(cid=11)),
            'BV 重复': lambda: inventory(lambda inv: inv.append(inv[1])),
            'total_count': lambda: listing(total_count=5),
        }
        for message, damage in cases.items():
            with self.subTest(message):
                for rel, data in good.items():
                    self.write(rel, data.decode('utf-8'))
                damage()
                code, err = self.check()
                self.assertEqual(code, 1)
                self.assertIn(message, err)


if __name__ == '__main__':
    unittest.main()
