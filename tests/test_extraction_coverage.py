# -*- coding: utf-8 -*-
"""抽取不能漏段：章节要到最后一行，每一行都要进抽取窗口，规则过滤不能丢机制卡。不调用模型，不碰仓库里的数据。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import atomize_claims as atomize  # noqa: E402
import chapter_extract_claims as chapter  # noqa: E402
import kb_curation_vod_expansion as vod  # noqa: E402

ITEMS = [(t, f'第{t}秒的话') for t in range(0, 3001, 30)]


def chapters_from(*bounds):
    """模型把整场切成 bounds 这些章时，pass1 校验后的章节。"""
    answer = {'chapters': [{'title': 't', 'start': a, 'end': b, 'kind': 'lecture', 'summary': ''} for a, b in bounds]}
    with mock.patch.object(chapter.base, 'call_llm', return_value=(answer, {})):
        return chapter.pass1_chapters('stem', ITEMS)[:2]


class Coverage(unittest.TestCase):
    def assertAllLinesExtracted(self, chapters):
        text = '\n'.join(w[2] for ch in chapters for w in chapter.chapter_subwindows(ch, ITEMS))
        self.assertEqual([x for _, x in ITEMS if x not in text.replace('] ', ']\n').splitlines()], [])

    def test_every_line_reaches_a_window(self):
        for bounds in ([(0, 3000)], [(0, 300), (300, 3000)], [(0, 2700), (2700, 3000)], [(0, 2970), (2970, 3000)]):
            with self.subTest(bounds):
                chapters, problems = chapters_from(*bounds)
                self.assertEqual(problems, [])
                self.assertAllLinesExtracted(chapters)

    def test_last_chapter_stopping_early_is_extended(self):
        chapters, problems = chapters_from((0, 600), (600, 1500))
        self.assertTrue(problems)
        self.assertEqual(chapters[-1]['end'], 3000)
        self.assertAllLinesExtracted(chapters)
        first, last = (chapter.chapter_subwindows(ch, ITEMS) for ch in chapters)
        self.assertEqual(first, chapter.chapter_subwindows({**chapters[0], 'end': 600}, ITEMS))
        self.assertTrue(last[0][2].startswith('[00:10:00]'), '延长末章不能把前一章的内容再抽一遍')

    def test_middle_chapters_do_not_overlap(self):
        chapters, _ = chapters_from((0, 300), (300, 3000))
        first = chapter.chapter_subwindows(chapters[0], ITEMS)
        self.assertNotIn('第300秒的话', first[-1][2])

    def test_card_from_other_chapter_reaches_the_model(self):
        card = {'topic': '写字怪分写兵字和写有字两种', 'category': '敌人机制', 'chapter': {'kind': 'other'},
                'core_conclusions': ['写字怪有两种']}
        self.assertIsNone(atomize.is_noise(card))
        self.assertEqual(atomize.is_noise({**card, 'chapter': {'kind': 'warmup'}}), 'warmup')
        self.assertEqual(atomize.is_noise({**card, 'core_conclusions': []}), 'no_conclusion')


class TranscriptRows(unittest.TestCase):
    def rows(self, name, text):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / name).parent.mkdir(parents=True)
            (root / name).write_text(text, encoding='utf-8')
            with mock.patch.object(vod, 'TRANSCRIPTS_DIR', root / 'transcripts_txt'), \
                    mock.patch.object(vod, 'CLOUD_ASR_DIR', root / 'asr'):
                vod.transcript_rows.cache_clear()
                self.addCleanup(vod.transcript_rows.cache_clear)
                return vod.transcript_rows('BVrows_p1_1')

    def test_line_without_timestamp_joins_the_previous_one(self):
        rows = self.rows('transcripts_txt/BVrows_p1_1.txt', '开头没有时间\n[00:05] 索敌帧\n是三帧一次\n[01:00:01] 结束\n')
        self.assertEqual(rows, ((5, '索敌帧是三帧一次'), (3601, '结束')))

    def test_cloud_asr_jsonl(self):
        lines = [{'t_start': 5.4, 'text': '索敌帧，'}, {'start': 61, 'text': '三帧一次'}]
        rows = self.rows(CLOUD_NAME, '\n'.join(json.dumps(x, ensure_ascii=False) for x in lines) + '\n\n')
        self.assertEqual(rows, ((5, '索敌帧'), (61, '三帧一次')))


CLOUD_NAME = 'asr/BVrows_p1_1.jsonl'

if __name__ == '__main__':
    unittest.main()
