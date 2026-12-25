#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/check_inventory.py - 字幕文件与登记是否一一对应（只读，纯标准库，无网络）

两个数据 PR 先后合并、解冲突时整份取了一边的 subtitle_inventory.json，就会丢掉另一边的登记，
而字幕文件还在。本检查拦住这种情况，以及抓取中断留下的半成品：
  - subtitle_inventory.json 里 has_subtitle 为 true 的分P，字幕文件要存在，BV、cid、条数要一致
  - subtitles/ 下的每个文件都要有登记
  - BV 和 cid 不重复；all_search_videos.json 的 total_count 等于实际条数

用法：python tools/check_inventory.py      # 有问题则非零退出
"""
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def check():
    inventory = load(ROOT / 'subtitle_inventory.json')
    listing = load(ROOT / 'all_search_videos.json')
    fails, registered = [], set()
    for what, values in (('subtitle_inventory.json 的 BV', [v['bvid'] for v in inventory]),
                         ('subtitle_inventory.json 的 cid', [p['cid'] for v in inventory for p in v['pages']]),
                         ('all_search_videos.json 的 BV', [v['bvid'] for v in listing['videos']])):
        fails += [f'{what} 重复 {n} 次：{x}' for x, n in Counter(values).items() if n > 1]
    if listing['total_count'] != len(listing['videos']):
        fails.append(f"all_search_videos.json 的 total_count={listing['total_count']}，实际 {len(listing['videos'])} 条")
    for v in inventory:
        for p in v['pages']:
            where = f"{v['bvid']} P{p['page']} cid={p['cid']}"
            if not p['has_subtitle']:
                if p.get('sub_file'):
                    fails.append(f"{where}: 登记为没有字幕，却写着字幕文件 {p['sub_file']}")
                continue
            name = p.get('sub_file')
            path = ROOT / 'subtitles' / str(name)
            if not name or not path.exists():
                fails.append(f'{where}: 登记为有字幕，但文件不存在：{name}')
                continue
            registered.add(name)
            doc = load(path)
            if (doc['bvid'], doc['cid'], len(doc['body'])) != (v['bvid'], p['cid'], p['items_count']):
                fails.append(f'{where}: 与 {name} 的 BV、cid 或条数不一致')
    fails += [f'subtitles/{f.name} 没有登记' for f in sorted((ROOT / 'subtitles').glob('*.json'))
              if f.name not in registered]
    return fails, len(inventory), len(registered)


def main():
    fails, videos, files = check()
    for f in fails:
        print(f'FAIL {f}', file=sys.stderr)
    print(f'{videos} 部录播，{files} 份字幕与登记对应；问题 {len(fails)} 处')
    return 1 if fails else 0


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    sys.exit(main())
