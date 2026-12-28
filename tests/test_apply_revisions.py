# -*- coding: utf-8 -*-
"""pipeline/apply_revisions.py 的回归测试：修订只在对得上时写盘，可重复运行，条目重新生成后能补回来。"""
import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import support  # noqa: F401  设置 sys.path
import apply_revisions

TRANSCRIPT = 'transcripts_txt/BVtest_p1_11.txt'
OTHER = 'transcripts_txt/BVtest_p2_12.txt'


def card(eid, claim, status='agent_verified', transcript=TRANSCRIPT, quote='原有引文'):
    return {'id': eid, 'claim': claim, 'subject': '主语', 'condition': '条件', 'scope': 'universal',
            'category': '寻路', 'source_layer': '官方AI字幕', 'track': 'vod_official',
            'citations': [{'id': eid, 'status': 'resolved_atom', 'source_layers': ['official'],
                           'transcript_file': transcript, 'bvid_stem': Path(transcript).stem,
                           'recorded_at': '2026-09-01', 'quotes': [{'text': quote, 't_start': 1, 't_end': None}]}],
            'source_files': [transcript], 'origin': {'trial_doc_id': eid}, 'review': {'status': status, 'reason': '旧理由'}}


def change(field, old, new):
    return {'field': field, 'from': old, 'to': new}


def revision(eid, *changes, reason='见 BVtest P1 0:00:05', **extra):
    return {'id': eid, 'changes': list(changes), 'reason': reason, **extra}


class ApplyRevisionsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        # 行时间校准由 kb_curation_quote_times.py 负责，它固定读写仓库本身，这里不运行
        for p in (mock.patch.object(apply_revisions, 'ROOT', self.root),
                  mock.patch('subprocess.run', return_value=mock.Mock(returncode=0))):
            p.start()
            self.addCleanup(p.stop)
        self.write(TRANSCRIPT, '# 标题\n[00:01] 原有引文\n[00:05] 其实要侧面阻挡才行\n[00:09] 重复的话\n[00:12] 重复的话\n')
        self.write(OTHER, '[01:02:03] 另一个分P里的依据\n')
        self.cards = [card('a', '甲'), card('b', '乙', status='user_verified'), card('c', '丙', transcript=OTHER, quote='丙的引文')]
        self.save_cards(self.cards)

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def save_cards(self, cards):
        text = apply_revisions.dump({'field_legend': {}, 'entry_count': len(cards), 'entries': copy.deepcopy(cards)})
        self.write('kb_trial/curated_high_quality.json', text)
        self.write('curated_high_quality.json', text)

    def batch(self, name, *revisions):
        self.write(f'kb_trial/curation/revisions/{name}.json', json.dumps(
            {'batch': name, 'date': '2026-12-26', 'note': '说明', 'revisions': list(revisions)}, ensure_ascii=False))

    def run_main(self, *argv):
        self.err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(self.err):
            return apply_revisions.main(list(argv))

    def text(self):
        return (self.root / 'kb_trial/curated_high_quality.json').read_text(encoding='utf-8')

    def entry(self, eid):
        return next(e for e in json.loads(self.text())['entries'] if e['id'] == eid)

    def assert_refused(self, message):
        before = self.text()
        self.assertEqual(self.run_main(), 1)
        self.assertIn(message, self.err.getvalue())
        self.assertEqual(self.text(), before, '对不上时不能写盘')

    # ---- 正常应用 ----
    def test_applies_text_quotes_and_record(self):
        self.batch('r1', revision('a', change('claim', '甲', '甲，侧面阻挡时'), change('scope', 'universal', 'instance'), add_quotes=[
            {'transcript_file': TRANSCRIPT, 't': 5, 'text': '要侧面阻挡才行'},
            {'transcript_file': OTHER, 't': 3723, 'text': '另一个分P里的依据'}]))
        self.assertEqual(self.run_main(), 0)
        e = self.entry('a')
        self.assertEqual((e['claim'], e['scope'], e['condition']), ('甲，侧面阻挡时', 'instance', '条件'))
        self.assertEqual(e['citations'][0], self.cards[0]['citations'][0], '原有引文不能动')
        self.assertEqual([c['role'] for c in e['citations'][1:]], ['corroboration'] * 2)
        self.assertEqual(e['citations'][2]['quotes'][0]['t_line_label'], '01:02:03')
        self.assertEqual(e['citations'][2]['recorded_at'], '2026-09-01')
        self.assertEqual(e['source_files'], [TRANSCRIPT, OTHER])
        self.assertEqual(e['revisions'][0]['changes'][0], change('claim', '甲', '甲，侧面阻挡时'))
        self.assertEqual({x['id']: x for x in json.loads(self.text())['entries']}['c'], self.cards[2], '没修订的条目不变')
        self.assertEqual((self.root / 'curated_high_quality.json').read_text(encoding='utf-8'), self.text())

    def test_quote_from_recording_without_cards_gets_publish_date(self):
        """录播还没有卡片时，佐证日期取视频登记表；以后这场录播入库，旧卡片不会因为补日期而变。"""
        new = 'transcripts_txt/BVnew_p1_21.txt'
        self.write(new, '[00:07] 新录播里的依据\n')
        self.write('all_search_videos.json', json.dumps([
            {'bvid': 'BVnew', 'created': 1785513600}, {'bvid': 'BVtest', 'created': 0}]))  # 2026-08-01 00:00 北京时间
        self.batch('r1', revision('a', change('claim', '甲', '甲1'), add_quotes=[{'transcript_file': new, 't': 7, 'text': '新录播里的依据'}]))
        self.assertEqual(self.run_main(), 0)
        before = self.entry('a')
        self.assertEqual(before['citations'][1]['recorded_at'], '2026-08-01')
        later = card('d', '丁', transcript=new, quote='新录播里的依据')
        later['citations'][0]['recorded_at'] = '2026-08-01'
        self.save_cards(self.cards + [later])
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.entry('a'), before)

    def test_quote_date_stays_empty_when_unknown(self):
        """库里没有这场录播的卡片，登记表里也查不到：日期留空，不猜。"""
        new = 'transcripts_txt/BVnew_p1_21.txt'
        self.write(new, '[00:07] 新录播里的依据\n')
        for registry in (None, [{'bvid': 'BVother', 'created': 1785513600}]):
            if registry is not None:
                self.write('all_search_videos.json', json.dumps(registry))
            self.batch('r1', revision('a', change('claim', '甲', '甲1'), add_quotes=[{'transcript_file': new, 't': 7, 'text': '新录播里的依据'}]))
            self.assertEqual(self.run_main(), 0)
            self.assertIsNone(self.entry('a')['citations'][1]['recorded_at'])

    def test_rerun_changes_nothing(self):
        self.batch('r1', revision('a', change('claim', '甲', '甲1'), add_quotes=[{'transcript_file': OTHER, 't': 3723, 'text': '依据'}]))
        self.run_main()
        first = self.text()
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.text(), first)

    def test_regenerated_entry_gets_revision_back(self):
        """append_vod_expansion.py 会从批次清单重新生成条目，修订要能补回来，结果逐字节一致。"""
        self.batch('r1', revision('a', change('claim', '甲', '甲1'), add_quotes=[{'transcript_file': OTHER, 't': 3723, 'text': '依据'}]))
        self.run_main()
        revised = self.text()
        payload = json.loads(revised)
        payload['entries'][0] = copy.deepcopy(self.cards[0])
        self.write('kb_trial/curated_high_quality.json', apply_revisions.dump(payload))
        self.assertEqual(self.run_main('--check'), 1)
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.text(), revised)

    def test_later_batch_builds_on_earlier(self):
        self.batch('r1', revision('a', change('claim', '甲', '甲1')))
        self.run_main()
        self.batch('r2', revision('a', change('claim', '甲1', '甲2')))
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.entry('a')['claim'], '甲2')
        self.assertEqual([r['batch'] for r in self.entry('a')['revisions']], ['r1', 'r2'])
        self.save_cards(self.cards)
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.entry('a')['claim'], '甲2', '从最初的文字也能一次走到最后一批')

    def test_quote_from_another_card(self):
        self.batch('r1', revision('a', change('claim', '甲', '甲1'), add_quotes=[{'from_entry': 'c', 'text': '丙的引文'}]))
        self.assertEqual(self.run_main(), 0)
        c = self.entry('a')['citations'][1]
        self.assertEqual((c['from_entry'], c['transcript_file'], c['role']), ('c', OTHER, 'corroboration'))

    def test_quote_cannot_come_from_corroboration(self):
        self.cards[2]['citations'].append({'id': 'c#1', 'status': 'resolved_atom', 'role': 'corroboration',
                                           'transcript_file': OTHER, 'quotes': [{'text': '佐证的话'}]})
        self.save_cards(self.cards)
        self.batch('r1', revision('a', change('claim', '甲', '甲1'), add_quotes=[{'from_entry': 'c', 'text': '佐证的话'}]))
        self.assert_refused('里没有这句引文')

    def test_withdrawn_or_edited_manifest_restores_original_text(self):
        original = json.loads(self.text())['entries']
        self.batch('r1', revision('a', change('claim', '甲', '甲1'), add_quotes=[{'transcript_file': OTHER, 't': 3723, 'text': '依据'}]))
        self.batch('r2', revision('a', change('claim', '甲1', '甲2')), revision('c', change('claim', '丙', '丙1')))
        self.run_main()
        self.batch('r2', revision('a', change('claim', '甲1', '甲3')))
        self.assertEqual(self.run_main(), 0)
        self.assertEqual((self.entry('a')['claim'], self.entry('c')), ('甲3', self.cards[2]))
        for name in ('r1', 'r2'):
            (self.root / f'kb_trial/curation/revisions/{name}.json').unlink()
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(json.loads(self.text())['entries'], original)

    def test_check_reports_unapplied_manifest(self):
        self.assertEqual(self.run_main('--check'), 0)
        self.batch('r1', revision('a', change('claim', '甲', '甲1')))
        before = self.text()
        self.assertEqual(self.run_main('--check'), 1)
        self.assertEqual(self.text(), before)
        self.run_main()
        self.assertEqual(self.run_main('--check'), 0)

    # ---- 对不上就整体中止 ----
    def test_refuses_when_card_text_moved(self):
        self.batch('r1', revision('c', change('claim', '丙', '丙1')), revision('a', change('claim', '别的文字', '甲1')))
        self.assert_refused('当前文字和清单里的 from 不同')

    def test_refuses_gap_between_batches(self):
        self.batch('r1', revision('a', change('claim', '甲', '甲1')))
        self.batch('r2', revision('a', change('claim', '甲', '甲2')))
        self.assert_refused('与上一批改完的文字不同')

    def test_refuses_hand_edit_after_revision(self):
        self.batch('r1', revision('a', change('claim', '甲', '甲1')))
        self.run_main()
        payload = json.loads(self.text())
        payload['entries'][0]['claim'] = '手改的文字'
        self.write('kb_trial/curated_high_quality.json', apply_revisions.dump(payload))
        self.assert_refused('当前文字和清单里的 from 不同')

    def test_refuses_malformed_batch(self):
        self.batch('r1', revision('a', change('claim', '甲', '甲1')), revision('a', change('scope', 'universal', 'instance')))
        self.assert_refused('同一条目在一个批次里出现两次')
        self.batch('r1', revision('a', change('claim', '甲', '甲1')))
        path = self.root / 'kb_trial/curation/revisions/r1.json'
        path.rename(path.with_name('r9.json'))
        self.assert_refused('batch 与文件名不同')

    def test_refuses_quote_not_on_that_line(self):
        for quote in ({'t': 9, 'text': '要侧面阻挡才行'}, {'t': 5, 'text': '编出来的话'}, {'t': 12, 'text': '重复的话'}):
            with self.subTest(quote):
                self.batch('r1', revision('a', change('claim', '甲', '甲1'), add_quotes=[{'transcript_file': TRANSCRIPT, **quote}]))
                self.assert_refused('引文不在')

    def test_refuses_unknown_card_field_or_missing_reason(self):
        for rev, message in ((revision('没有', change('claim', '甲', '甲1')), '没有这个条目'),
                             (revision('a', change('citations', [], [1])), '不能这样改'),
                             (revision('a', change('claim', '甲', '甲1'), reason=''), '缺少改动或原因')):
            with self.subTest(message):
                self.batch('r1', rev)
                self.assert_refused(message)

    def test_user_verified_must_be_downgraded(self):
        self.batch('r1', revision('b', change('claim', '乙', '乙1')))
        self.assert_refused('必须同时把 review.status 改成 agent_verified')
        self.batch('r1', revision('b', change('claim', '乙', '乙1'), change('review.status', 'user_verified', 'agent_verified')))
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.entry('b')['review']['status'], 'agent_verified')

    # ---- 出处和冲突说明 ----
    def test_attribution_is_added_without_touching_text(self):
        note = {'speaker': '某频道', 'work': '某系列', 'host_stance': 'agrees', 'host_note': '主播说「对」（0:00:05）。'}
        self.batch('r1', revision('b', change('attribution', None, note)))
        self.assertEqual(self.run_main(), 0)
        e = self.entry('b')
        self.assertEqual((e['attribution'], e['claim']), (note, '乙'))
        self.assertEqual(e['review']['status'], 'user_verified', '没有改文字，不用降级')
        first = self.text()
        self.run_main()
        self.assertEqual(self.text(), first)

    def test_refuses_incomplete_attribution(self):
        full = {'speaker': '某频道', 'work': '某系列', 'host_stance': 'disputes', 'host_note': '主播说「不对」（0:00:05）。'}
        for field, value in (('speaker', None), ('work', None), ('host_stance', '不详'), ('host_note', None)):
            with self.subTest(field):
                note = {k: v for k, v in {**full, field: value}.items() if v}
                self.batch('r1', revision('a', change('attribution', None, note)))
                self.assert_refused('attribution 不完整')

    @staticmethod
    def side(eid, other, decision, without=None):
        note = {'with': [other], 'decision': decision, 'needs_test': True,
                'decided_by': '项目负责人', 'decided_at': '2026-12-25', 'note': '说明'}
        note.pop(without, None)
        return revision(eid, change('conflict', None, note))

    def test_conflict_needs_both_sides(self):
        self.batch('r1', self.side('a', 'c', 'adopted'))
        self.assert_refused('没有对应的标记')
        self.batch('r1', self.side('a', 'c', 'adopted'), self.side('c', 'a', 'adopted'))
        self.assert_refused('没有对应的标记')
        # a 指向 c，但 c 和 b 才是一对
        self.batch('r1', self.side('a', 'c', 'adopted'), self.side('c', 'b', 'not_adopted'), self.side('b', 'c', 'adopted'))
        self.assert_refused('a: 冲突的另一边 c 没有对应的标记')
        self.batch('r1', self.side('a', 'c', 'adopted'), self.side('c', 'a', 'not_adopted'))
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.entry('c')['conflict']['decision'], 'not_adopted')

    def test_refuses_incomplete_conflict(self):
        for field in ('with', 'decided_by', 'decided_at', 'note'):
            with self.subTest(field):
                self.batch('r1', self.side('a', 'c', 'adopted', without=field), self.side('c', 'a', 'not_adopted'))
                self.assert_refused('a: conflict 不完整')

    @staticmethod
    def dup(eid, *ids, **extra):
        return revision(eid, change('duplicate', None, {'ids': list(ids), 'best': ids[0], 'relation': 'contains', **extra}))

    def test_duplicate_is_marked_on_every_card_without_touching_text(self):
        self.batch('r1', self.dup('a', 'a', 'b', 'c'), self.dup('b', 'a', 'b', 'c', extra='多一个例子'), self.dup('c', 'a', 'b', 'c'))
        self.assertEqual(self.run_main(), 0)
        e = self.entry('b')
        self.assertEqual((e['duplicate']['best'], e['duplicate']['extra'], e['claim']), ('a', '多一个例子', '乙'))
        self.assertEqual(e['review']['status'], 'user_verified', '没有改文字，不用降级')
        first = self.text()
        self.run_main()
        self.assertEqual(self.text(), first)

    def test_duplicate_needs_every_member(self):
        self.batch('r1', self.dup('a', 'a', 'b', 'c'), self.dup('b', 'a', 'b', 'c'))
        self.assert_refused('重复的另一张 c 没有对应的标记')
        self.batch('r1', self.dup('a', 'a', 'b'), self.dup('b', 'b', 'a'))
        self.assert_refused('没有对应的标记')
        self.batch('r1', self.dup('a', 'a', 'x'))
        self.assert_refused('重复的另一张 x 没有对应的标记')

    def test_refuses_incomplete_duplicate(self):
        for name, ids, extra in (('一张', ['a'], {}), ('不含自己', ['b', 'c'], {}), ('重复 id', ['a', 'b', 'b'], {}),
                                 ('best 不在组里', ['a', 'b'], {'best': 'c'}), ('关系', ['a', 'b'], {'relation': '相似'}),
                                 ('best 写了 extra', ['a', 'b'], {'extra': '多一句'}), ('多余的键', ['a', 'b'], {'note': '说明'}),
                                 ('相同却写 extra', ['b', 'a'], {'relation': 'same', 'extra': '多一句'})):
            with self.subTest(name):
                self.batch('r1', self.dup('a', *ids, **extra))
                self.assert_refused('a: duplicate 不完整')

    def test_new_fields_are_explained_in_legend(self):
        self.batch('r1', revision('a', change('claim', '甲', '甲1')))
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(json.loads(self.text())['field_legend'], apply_revisions.LEGENDS)

    def test_never_upgrades_review_status(self):
        self.batch('r1', revision('a', change('review.status', 'agent_verified', 'user_verified')))
        self.assert_refused('只能从 user_verified 改成 agent_verified')


if __name__ == '__main__':
    unittest.main()
