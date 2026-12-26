# -*- coding: utf-8 -*-
"""审读回执的引文核对：逐字存在、时间戳对得上、不能为空，佐证引文同样要求。用临时目录，不碰仓库里的数据。"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import kb_curated_search as search  # noqa: E402
import kb_curation_vod_expansion as vod  # noqa: E402
import kb_curation_vod_loader as loader  # noqa: E402

A, B = 'BVtest_p1_1', 'BVtest_p2_2'
QUOTE = {'text': '索敌帧是三帧一次', 't_start': 65, 't_end': 70}
CORRO = {'stem': B, 'text': '这里说的是远程干员', 't_start': 3725, 't_end': 3730}


class QuoteCheck(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.exp = self.root / 'exp'
        texts = self.root / 'transcripts_txt'
        for d in (self.exp / 'workorders_t', self.exp / 'reviews_t', texts):
            d.mkdir(parents=True)
        (texts / f'{A}.txt').write_text('[00:05] 大家好\n[01:05] 索敌帧，是三帧一次\n[10:00] 结束了\n', encoding='utf-8')
        (texts / f'{B}.txt').write_text('[01:02:05] 这里说的是远程干员\n', encoding='utf-8')
        for name, value in (('EXPANSION_DIR', self.exp), ('TRANSCRIPTS_DIR', texts), ('CLOUD_ASR_DIR', self.root / 'asr')):
            patcher = mock.patch.object(vod, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        vod.transcript_rows.cache_clear()
        self.addCleanup(vod.transcript_rows.cache_clear)

    def converge(self, evidence, **extra):
        """写一份只有一条命题的回执，跑 converge，返回（错误列表，清单条目）。"""
        source = f'transcripts_txt/{A}.txt'
        self.dump('workorders_t/vod_wo_t_001.json', {
            'workorder_id': 'vod_wo_t_001', 'stem': A, 'source_file': source, 'source_sha256': 'x',
            'recorded_at': '2026-01-01', 'candidates': [{'local_id': 'c01', 'category': '索敌'}]})
        self.dump('reviews_t/vod_wo_t_001.json', {
            'workorder_id': 'vod_wo_t_001', 'source_sha256': 'x', 'reviewer_model': 'm', 'excluded': [],
            'claims': [{'local_id': 'c01', 'claim': '索敌帧三帧一次。', 'evidence': evidence, **extra}]})
        with contextlib.redirect_stdout(io.StringIO()):
            vod.converge_batch('t', approve=True)
        audit = json.loads((self.exp / 'audit_decisions_t.json').read_text(encoding='utf-8'))
        manifest = json.loads((self.exp / 'approved_manifest_t.json').read_text(encoding='utf-8'))
        return audit['errors'], manifest['entries']

    def dump(self, name, data):
        (self.exp / name).write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')

    def assertRejected(self, evidence, **extra):
        errors, entries = self.converge(evidence, **extra)
        self.assertTrue(errors)
        self.assertEqual(entries, [])

    def test_good_quotes_pass(self):
        for t_start in (65, 80, 50):   # 相差 15 秒以内都算对得上
            errors, entries = self.converge([{**QUOTE, 't_start': t_start}], corroboration=[CORRO])
            self.assertEqual(errors, [])
            self.assertEqual(entries[0]['corroboration'][0]['source_file'], f'transcripts_txt/{B}.txt')

    def test_no_corroboration(self):
        for extra in ({}, {'corroboration': None}, {'corroboration': []}):
            errors, entries = self.converge([QUOTE], **extra)
            self.assertEqual(errors, [])
            self.assertNotIn('corroboration', entries[0])

    def test_bad_evidence_rejected(self):
        for bad in ({'t_start': 65 + 88}, {'t_start': None}, {'text': '主播没说过的话'}, {'text': ''}, {'text': '，。'},
                    {'text': '大家好索敌帧'}):   # 最后一条拼接了两行
            with self.subTest(bad):
                self.assertRejected([{**QUOTE, **bad}])

    def test_bad_corroboration_rejected(self):
        for bad in ({'t_start': 3725 - 88}, {'text': '主播没说过的话'}, {'text': ''}, {'stem': 'BVnone_p1_9'}, {'stem': None}):
            with self.subTest(bad):
                self.assertRejected([QUOTE], corroboration=[{**CORRO, **bad}])

    def test_loader_rejects_empty_quotes(self):
        _, entries = self.converge([QUOTE], corroboration=[CORRO])
        args = ('t', self.exp / 'workorders_t', self.exp / 'reviews_t', self.exp / 'audit_decisions_t.json')
        with mock.patch.object(loader, 'ROOT', self.root):
            self.assertEqual(loader.verify_vod_entry(entries[0], *args), [])
            for field in ('evidence', 'corroboration'):
                item = json.loads(json.dumps(entries[0]))
                item[field][0]['text'] = ''
                self.assertTrue(loader.verify_vod_entry(item, *args), field)

    def test_search_labels_corroboration(self):
        _, entries = self.converge([QUOTE], corroboration=[CORRO])
        text = search.render({**loader.build_vod_entry(entries[0], 't'), 'score': 1})
        self.assertIn('  引文: ' + f'transcripts_txt/{A}.txt', text)
        self.assertIn('  佐证引文（只补主体、条件或口径）: ' + f'transcripts_txt/{B}.txt', text)


if __name__ == '__main__':
    unittest.main()
