# -*- coding: utf-8 -*-
"""viewer_names.py 的测试，以及「仓库里的字幕和工单没有漏遮观众昵称」的检查。例子里的昵称都是编的。

运行：python -m unittest discover -s tests
"""
import json
import re
import subprocess
import unittest

from support import REPO, RepoCase, page, video
from viewer_names import ENTER, MASK, UNNAMED, leaks, mask_items

SCANNED = ('subtitles', 'cleaned_subtitles', 'transcripts_txt', 'kb_trial/curation/vod_expansion/workorders_*',
           'kb_trial/curation/vod_expansion/tasks_*', 'kb_pilot_synth/prompts_*')


def items(*texts, gap=0.0):
    return [{'from': i * (1 + gap), 'to': i * (1 + gap) + 1, 'content': t} for i, t in enumerate(texts)]


def masked(*texts, gap=0.0):
    return [x['content'] for x in mask_items(items(*texts, gap=gap))]


class MaskTest(unittest.TestCase):
    def test_name_in_the_same_item(self):
        self.assertEqual(masked('测试昵称进入直播间', 'abc def进入直播间哦'),
                         ['＊＊＊＊进入直播间', '＊＊＊ ＊＊＊进入直播间哦'])

    def test_two_names_in_one_item(self):
        self.assertEqual(masked('甲乙丙进入直播间丁戊己进入直播间'), ['＊＊＊进入直播间＊＊＊进入直播间'])

    def test_name_split_into_the_previous_item(self):
        self.assertEqual(masked('先看费用条', '测试昵称', '进入直播间'), ['先看费用条', '＊＊＊＊', UNNAMED])
        self.assertEqual(masked('测试昵称', '之二进入直播间'), ['＊＊＊＊', '＊＊进入直播间'])

    def test_speech_is_kept(self):
        long = '这一句是主播讲的内容所以不会当成昵称处理'
        self.assertEqual(masked(long, '进入直播间'), [long, UNNAMED])           # 前一条太长
        self.assertEqual(masked('先看费用条', '进入直播间', gap=0.5), ['先看费用条', UNNAMED])  # 中间有停顿
        self.assertEqual(masked('先看费用条', '直播间人不多'), ['先看费用条', '直播间人不多'])

    def test_long_latin_name_in_the_previous_item(self):
        name = 'made up viewer name of six'  # 26 个字符，外文昵称会被写成好几个单词
        stars = '＊＊＊＊ ＊＊ ＊＊＊＊＊＊ ＊＊＊＊ ＊＊ ＊＊＊'
        self.assertEqual(masked(name, '进入直播间'), [stars, UNNAMED])
        # 后一条已经遮过、前一条漏了，也要报出来；主播的原话和数字不算
        self.assertEqual(leaks(items(name, UNNAMED)), [0])
        self.assertEqual(leaks(items('先看费用条', UNNAMED, '673', UNNAMED)), [])

    def test_length_and_input_are_unchanged(self):
        src = items('测试昵称', '进入直播间', '甲 乙进入直播间丙进入直播间')
        before = json.dumps(src)
        self.assertEqual([len(x['content']) for x in mask_items(src)], [len(x['content']) for x in src])
        self.assertEqual(json.dumps(src), before)

    def test_masking_twice_changes_nothing(self):
        once = mask_items(items('测试昵称', '进入直播间', '甲乙丙进入直播间丁戊进入直播间', '进入直播间'))
        self.assertEqual(mask_items(once), once)
        self.assertEqual(leaks(once), [])

    def test_leaks_reports_unmasked_items(self):
        self.assertEqual(leaks(items('先看费用条，再看攻击范围，然后放干员', '测试昵称进入直播间')), [1])


class FetchTest(RepoCase):
    def test_new_subtitles_are_masked_before_writing(self):
        v = video('BVaaa', 300)
        self.repo([v], [])
        self.bili.pages = {'BVaaa': [page(1, 11)]}
        self.bili.subs = {11: '测试昵称进入直播间'}
        self.assertEqual(self.fetch('subtitles', '--new'), 0)
        text = next(t for name, t in self.tree().items() if 'BVaaa_p1_11' in str(name))
        text = text.decode('utf-8') if isinstance(text, bytes) else text
        self.assertIn(MASK * 4 + ENTER, text)
        self.assertNotIn('测试昵称', text)
        # 打印并记进运行记录，提醒提交前人工看「某某说」
        self.assertIn('某某说', self.out)
        self.assertEqual(self.runs()[-1]['result']['masked_viewer_names'], [{'file': 'BVaaa_p1_11.json', 'items': 1}])

    def test_no_reminder_without_viewer_names(self):
        self.repo([video('BVaaa', 300)], [])
        self.bili.pages = {'BVaaa': [page(1, 11)]}
        self.bili.subs = {11: '先看费用条'}
        self.assertEqual(self.fetch('subtitles', '--new'), 0)
        self.assertNotIn('某某说', self.out)
        self.assertNotIn('masked_viewer_names', self.runs()[-1]['result'])


class RepoTest(unittest.TestCase):
    def test_no_unmasked_viewer_names(self):
        """「进入直播间」前面必须是 ＊。失败时：subtitles/ 里的用 mask_items 遮好，重跑 clean_transcripts.py。"""
        files = subprocess.run(['git', 'ls-files', '-z', '--', *SCANNED], cwd=REPO, capture_output=True, check=True)
        bad = []
        for name in files.stdout.decode('utf-8').split('\0'):
            if not name:
                continue
            text = (REPO / name).read_text(encoding='utf-8')
            if ENTER not in text and MASK not in text:
                continue
            bad += [f'{name}:{text.count(chr(10), 0, m.start()) + 1}' for m in re.finditer(ENTER, text)
                    if not text[:m.start()].rstrip().endswith(MASK)]
            if name.startswith('subtitles/'):
                bad += [f'{name} 第 {i} 条' for i in leaks(json.loads(text)['body'])]
        self.assertEqual(bad, [], '有观众昵称没有遮掉')


if __name__ == '__main__':
    unittest.main()
