#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/progress.py - 每个分P处理到哪一步（纯标准库，只读，无网络）

进度全部从已提交的文件推出，不另存状态，所以中断后重跑得到同样的结果：
  待抓取      投稿清单里有，subtitle_inventory.json 里还没有（按录播计，还不知道有几个分P）
  未检查      subtitle_inventory.json 里没有字幕，也没在登录状态下查过
  待转写      登录状态下确认没有官方字幕
  待清洗      有原始字幕，没有 transcripts_txt/ 逐字稿
  待提炼      有逐字稿，但没有提炼记录
  待审核并入  有审读工单，所在批次的清单还没批准
  已完成      甄选库引用了它，或有提炼记录（包括提炼后 0 条）

提炼记录 = 甄选库引文、runs/*_llm*/manifest.json 的 stems、vod_expansion 工单，三者任一。
佐证引文（role 为 corroboration）不算：它可能来自还没提炼的分P。
分P按 cid 对应，不看页码：B 站调整分P顺序后页码会变，cid 不变。
早期批次没有留下 0 条产出的记录，所以少数老分P可能提炼过但仍显示「待提炼」。

用法（在仓库根目录）：
  python tools/progress.py                    # 各阶段的分P数和时长
  python tools/progress.py --stage 待提炼     # 列出该阶段的分P（新→旧）
  python tools/progress.py --pending --since 2026-10-15   # 定时任务退出前用：还有没有没做完的事

--since 含当天，--before 不含当天，所以同一个日期正好把录播分成不重叠的两段。
--pending 的退出码：0 没有待处理的事，可以结束；4 还有。它看两样：没提交的改动，
以及这段日期里待清洗、待提炼、待审核并入的分P。待抓取和未检查要请求 B 站，只列出来，不影响退出码。
"""
import argparse
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXPANSION = ROOT / 'kb_trial' / 'curation' / 'vod_expansion'
STAGES = ['待抓取', '未检查', '待转写', '待清洗', '待提炼', '待审核并入', '已完成']
LOCAL_WORK = ['待清洗', '待提炼', '待审核并入']  # 不请求 B 站就能接着做的


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def traces():
    """返回 (甄选库各分P条数, 有提炼记录的分P, 工单未批准的分P)，分P用 cid 表示。"""
    cards, extracted, waiting = {}, set(), set()
    for e in load(ROOT / 'kb_trial' / 'curated_high_quality.json')['entries']:
        for stem in {c.get('bvid_stem') for c in e['citations']
                     if c.get('bvid_stem') and c.get('role') != 'corroboration'}:
            cards[stem] = cards.get(stem, 0) + 1
    for m in (ROOT / 'runs').glob('*_llm*/manifest.json'):
        extracted.update(load(m).get('stems', []))
    for d in EXPANSION.glob('workorders_*'):
        stems = {load(f)['stem'] for f in d.glob('vod_wo_*.json')}
        manifest = EXPANSION / f"approved_manifest_{d.name[len('workorders_'):]}.json"
        approved = manifest.exists() and str(load(manifest).get('status', '')).startswith('approved')
        (extracted if approved else waiting).update(stems)
    return {cid_of(s): n for s, n in cards.items()}, set(map(cid_of, extracted)), set(map(cid_of, waiting))


def cid_of(stem):
    return stem.rsplit('_', 1)[-1]


def seconds(length):
    """投稿清单的时长「分:秒」或「时:分:秒」。"""
    total = 0
    for part in length.split(':'):
        total = total * 60 + int(part)
    return total


def progress():
    """逐分P给出 {bvid, title, published, page, stem, duration, chars, cards, stage}，顺序同 inventory（新→旧）。
    待抓取的录播还没有分P信息，一部一行，page 为 None，排在最前。"""
    cards, extracted, waiting = traces()
    inventory = load(ROOT / 'subtitle_inventory.json')
    have = {v['bvid'] for v in inventory}
    rows = [{'bvid': v['bvid'], 'title': v['title'], 'published': beijing_date(v['created']), 'page': None,
             'stem': v['bvid'], 'duration': seconds(v.get('length', '0')), 'chars': 0, 'cards': 0, 'stage': '待抓取'}
            for v in load(ROOT / 'all_search_videos.json')['videos'] if v['bvid'] not in have]
    for v in inventory:
        for p in v['pages']:
            cid = str(p['cid'])
            # 已归档的文件名保留归档时的页码，以它为准
            stem = Path(p['sub_file']).stem if p.get('sub_file') else f"{v['bvid']}_p{p['page']}_{cid}"
            if cid in waiting:
                stage = '待审核并入'
            elif cid in cards or cid in extracted:
                stage = '已完成'
            elif not p['has_subtitle']:
                stage = '待转写' if p.get('subtitle_checked_at') else '未检查'
            elif not (ROOT / 'transcripts_txt' / f'{stem}.txt').exists():
                stage = '待清洗'
            else:
                stage = '待提炼'
            rows.append({'bvid': v['bvid'], 'title': v['title'], 'published': beijing_date(v['pubdate']), 'page': p['page'], 'stem': stem,
                         'duration': p['duration'], 'chars': p.get('total_chars', 0),
                         'cards': cards.get(cid, 0), 'stage': stage})
    return rows


def beijing_date(ts):
    return datetime.fromtimestamp(ts, timezone(timedelta(hours=8))).strftime('%Y-%m-%d')


def hours(rows):
    return f"{sum(r['duration'] for r in rows) / 3600:.1f}"


def count(rows, stage):
    return f"{len(rows)} {'部录播' if stage == '待抓取' else '个分P'}"


def uncommitted():
    out = subprocess.run(['git', '-c', 'core.quotepath=false', 'status', '--porcelain'], cwd=ROOT, check=True,
                         capture_output=True).stdout.decode('utf-8')
    return out.splitlines()


def pending(rows):
    """定时任务退出前的检查，返回退出码：0 可以结束，4 还有没做完的事。"""
    changes = uncommitted()
    print(f'未提交的改动\t{len(changes)} 处')
    for line in changes[:20]:
        print(f'  {line}')
    if len(changes) > 20:
        print(f'  …另有 {len(changes) - 20} 处')
    todo = bool(changes)
    for s in LOCAL_WORK:
        sel = [r for r in rows if r['stage'] == s]
        todo = todo or bool(sel)
        print(f'{s}\t{count(sel, s)}\t{hours(sel)} 小时')
        for r in sel:
            print(f"  {r['stem']}\t{r['title']}")
    for s in ('待抓取', '未检查'):
        sel = [r for r in rows if r['stage'] == s]
        if sel:
            print(f'{s}\t{count(sel, s)}（要请求 B 站，由抓取步骤处理，不影响能否结束）')
    print('结论：还有没做完的事，不能结束' if todo else '结论：没有待处理的事，可以结束')
    return 4 if todo else 0


def main(argv=None):
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument('--stage', choices=STAGES, help='列出该阶段的分P')
    mode.add_argument('--pending', action='store_true', help='退出前检查：没提交的改动和没做完的分P；有则退出码 4')
    ap.add_argument('--since', default='', metavar='YYYY-MM-DD', help='只看这一天（北京时间）及以后发布的录播')
    ap.add_argument('--before', default='9999', metavar='YYYY-MM-DD', help='只看这一天（北京时间）以前发布的录播，不含当天')
    args = ap.parse_args(argv)
    rows = [r for r in progress() if args.since <= r['published'] < args.before]
    if args.pending:
        return pending(rows)
    if not args.stage:
        for s in STAGES:
            sel = [r for r in rows if r['stage'] == s]
            print(f"{s}\t{count(sel, s)}\t{hours(sel)} 小时")
        return 0
    sel = [r for r in rows if r['stage'] == args.stage]
    for r in sel:
        print(f"{r['stem']}\t{r['duration'] // 60} 分钟\t{r['chars']} 字\t{r['title']}")
    print(f"共 {count(sel, args.stage)}，{hours(sel)} 小时", file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
