# -*- coding: utf-8 -*-
"""引文行时间校准：同一句话出现多次时，要取离上游时间最近的一行。用临时目录，不碰仓库里的数据。"""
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

import kb_curation_quote_times as times  # noqa: E402

TEXT = '[00:10] 超哥无法出道\n[10:00] 超哥\n[20:00] 超哥是个技术兵\n[30:00] 只出现一次的话\n'


class QuoteTimes(unittest.TestCase):
    def calibrate(self, *quotes):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 't.txt').write_text(TEXT, encoding='utf-8')
            cur = root / 'cur.json'
            cur.write_text(json.dumps({'entries': [{'citations': [{'transcript_file': 't.txt', 'quotes': list(quotes)}]}]},
                                      ensure_ascii=False), encoding='utf-8')
            with mock.patch.object(times, 'ROOT', root), mock.patch.object(times, 'CURATED', cur), \
                    contextlib.redirect_stdout(io.StringIO()):
                times.main()
                first = cur.read_text(encoding='utf-8')
                times.main()
            self.assertEqual(first, cur.read_text(encoding='utf-8'), '重复运行结果应不变')
            return [(q.get('t_start_line'), q.get('t_line_label')) for q in json.loads(first)['entries'][0]['citations'][0]['quotes']]

    def test_repeated_quote_uses_nearest_line(self):
        self.assertEqual(self.calibrate({'text': '超哥', 't_start': 600}, {'text': '超哥', 't_start': 1195}),
                         [(600, '10:00'), (1200, '20:00')])

    def test_window_quote_uses_its_own_label(self):
        self.assertEqual(self.calibrate({'text': '[10:00] 超哥', 't_start': 580}), [(600, '10:00')])

    def test_unique_quote_and_missing_start(self):
        self.assertEqual(self.calibrate({'text': '只出现一次的话', 't_start': 1780}, {'text': '超哥', 't_start': None}),
                         [(1800, '30:00'), (10, '00:10')])

    def test_unlocated_quote_untouched(self):
        self.assertEqual(self.calibrate({'text': '没有这句话', 't_start': 5}), [(None, None)])


if __name__ == '__main__':
    unittest.main()
