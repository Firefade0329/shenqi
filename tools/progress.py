#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/progress.py - 每个分P处理到哪一步（纯标准库，只读，无网络）

进度全部从已提交的文件推出，不另存状态，所以中断后重跑得到同样的结果：
  未检查      subtitle_inventory.json 里没有字幕，也没在登录状态下查过
  待转写      登录状态下确认没有官方字幕
  待清洗      有原始字幕，没有 transcripts_txt/ 逐字稿
  待提炼      有逐字稿，但没有提炼记录
  待审核并入  有审读工单，所在批次的清单还没批准
  已完成      甄选库引用了它，或有提炼记录（包括提炼后 0 条）

提炼记录 = 甄选库引文、runs/*_llm*/manifest.json 的 stems、vod_expansion 工单，三者任一。
早期批次没有留下 0 条产出的记录，所以少数老分P可能提炼过但仍显示「待提炼」。

用法（在仓库根目录）：
  python tools/progress.py                    # 各阶段的分P数和时长
  python tools/progress.py --stage 待提炼     # 列出该阶段的分P（新→旧）
"""
import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXPANSION = ROOT / 'kb_trial' / 'curation' / 'vod_expansion'
STAGES = ['未检查', '待转写', '待清洗', '待提炼', '待审核并入', '已完成']


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def traces():
    """返回 (甄选库各分P条数, 有提炼记录的分P, 工单未批准的分P)。"""
    cards, extracted, waiting = {}, set(), set()
    for e in load(ROOT / 'kb_trial' / 'curated_high_quality.json')['entries']:
        for stem in {c.get('bvid_stem') for c in e['citations'] if c.get('bvid_stem')}:
            cards[stem] = cards.get(stem, 0) + 1
    for m in (ROOT / 'runs').glob('*_llm*/manifest.json'):
        extracted.update(load(m).get('stems', []))
    for d in EXPANSION.glob('workorders_*'):
        stems = {load(f)['stem'] for f in d.glob('vod_wo_*.json')}
        manifest = EXPANSION / f"approved_manifest_{d.name[len('workorders_'):]}.json"
        approved = manifest.exists() and str(load(manifest).get('status', '')).startswith('approved')
        (extracted if approved else waiting).update(stems)
    return cards, extracted, waiting


def progress():
    """逐分P给出 {bvid, title, published, page, stem, duration, chars, cards, stage}，顺序同 inventory（新→旧）。"""
    cards, extracted, waiting = traces()
    rows = []
    for v in load(ROOT / 'subtitle_inventory.json'):
        for p in v['pages']:
            stem = f"{v['bvid']}_p{p['page']}_{p['cid']}"
            if stem in waiting:
                stage = '待审核并入'
            elif stem in cards or stem in extracted:
                stage = '已完成'
            elif not p['has_subtitle']:
                stage = '待转写' if p.get('subtitle_checked_at') else '未检查'
            elif not (ROOT / 'transcripts_txt' / f'{stem}.txt').exists():
                stage = '待清洗'
            else:
                stage = '待提炼'
            rows.append({'bvid': v['bvid'], 'title': v['title'], 'published': beijing_date(v['pubdate']), 'page': p['page'], 'stem': stem,
                         'duration': p['duration'], 'chars': p.get('total_chars', 0),
                         'cards': cards.get(stem, 0), 'stage': stage})
    return rows


def beijing_date(ts):
    return datetime.fromtimestamp(ts, timezone(timedelta(hours=8))).strftime('%Y-%m-%d')


def hours(rows):
    return f"{sum(r['duration'] for r in rows) / 3600:.1f}"


def main(argv=None):
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--stage', choices=STAGES, help='列出该阶段的分P')
    ap.add_argument('--since', default='', metavar='YYYY-MM-DD', help='只看这一天（北京时间）及以后发布的录播')
    args = ap.parse_args(argv)
    rows = [r for r in progress() if r['published'] >= args.since]
    if not args.stage:
        for s in STAGES:
            sel = [r for r in rows if r['stage'] == s]
            print(f"{s}\t{len(sel)} 个分P\t{hours(sel)} 小时")
        return 0
    sel = [r for r in rows if r['stage'] == args.stage]
    for r in sel:
        print(f"{r['stem']}\t{r['duration'] // 60} 分钟\t{r['chars']} 字\t{r['title']}")
    print(f"共 {len(sel)} 个分P，{hours(sel)} 小时", file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
