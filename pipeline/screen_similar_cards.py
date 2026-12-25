#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pipeline/screen_similar_cards.py - 筛出可能重复或矛盾的卡片，供模型判断（纯标准库，无网络，只读）

只负责把谈同一件事的卡片找出来放在一起，不判断是重复还是矛盾，也不改动任何卡片。

用法（仓库根目录）：
  python pipeline/screen_similar_cards.py batch trial_e2e1          # 新批次的候选对库内（审读前）
  python pipeline/screen_similar_cards.py batch trial_e2e1 --kept   # 同上，改用审读后保留的命题（并入前）
  python pipeline/screen_similar_cards.py file cards.jsonl          # 任意新卡片对库内，每行至少有 claim
  python pipeline/screen_similar_cards.py library                   # 库内互查，按主题分组
  python pipeline/screen_similar_cards.py library --level high      # 库内互查，只看字面很像的
  python pipeline/screen_similar_cards.py eval                      # 用标注数据重测漏检

结果写到 dist/similar_cards/（不入库）：.md 给模型读，.json 给脚本用。
方法、漏检和误报的实测结果见 pipeline/README.md。
"""
import argparse
import json
import math
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CURATED = ROOT / 'kb_trial' / 'curated_high_quality.json'
VOD = ROOT / 'kb_trial' / 'curation' / 'vod_expansion'
EVAL = ROOT / 'pipeline' / 'screen_similar_cards_eval.json'
OUT = ROOT / 'dist' / 'similar_cards'

FIELD_WEIGHTS = (('claim', 1.0), ('subject', 0.5), ('condition', 0.3))
NO_CONDITION = {'universal', '未标注', '全域通用', '未限定', '不适用'}
CONTAINMENT = 0.3   # 相似度里「短的一条被长的一条包含」所占的比重，其余为余弦相似度
TOP_LIBRARY = 12    # 每条新卡片列出的库内卡片数
TOP_BATCH = 3       # 每条新卡片列出的同批卡片数
FLOOR = 0.10        # 低于此分数的不列
HIGH = 0.45         # 库内互查 high 档：只取分数达到此值的对
MID = 0.35          # 库内互查 full 档：分数达到此值，
TOP_EACH = 3        # 或者其中一张是另一张的前 TOP_EACH 名
GROUP_CAP = 30      # 每组最多卡片数


def tokens(text):
    """汉字取单字和相邻两字，英文单词和数字整体保留。"""
    out = Counter()
    for seg in re.findall(r'[a-z_]+|\d+(?:\.\d+)?%?|[\u4e00-\u9fff]+',
                          unicodedata.normalize('NFKC', text or '').lower()):
        if '\u4e00' <= seg[0] <= '\u9fff':
            out.update(seg)
            out.update(seg[i:i + 2] for i in range(len(seg) - 1))
        else:
            out[seg] += 1
    return out


def card_tokens(card):
    out = Counter()
    for field, weight in FIELD_WEIGHTS:
        value = card.get(field) or ''
        if field == 'condition' and value.strip() in NO_CONDITION:
            continue
        for tok, n in tokens(value).items():
            out[tok] += weight * n
    return out


class Index:
    def __init__(self, cards):
        self.cards = cards
        bags = [card_tokens(c) for c in cards]
        self.df = Counter(t for b in bags for t in b)
        self.vectors = [self.vector(b) for b in bags]
        self.mass = [sum(v.values()) or 1.0 for v in self.vectors]
        self.postings = defaultdict(list)
        for i, v in enumerate(self.vectors):
            for t, x in v.items():
                self.postings[t].append((i, x))

    def vector(self, bag):
        v = {t: (1 + math.log(n) if n > 1 else n)
             * math.log((len(self.cards) + 1) / (self.df.get(t, 0) + 0.5)) for t, n in bag.items()}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {t: x / norm for t, x in v.items()}

    def scores(self, vector):
        """{卡片序号: 相似度}，相似度在 0 到 1 之间，两个方向相同。"""
        cos, mine, theirs = defaultdict(float), defaultdict(float), defaultdict(float)
        for t, x in vector.items():
            for i, y in self.postings.get(t, ()):
                cos[i] += x * y
                mine[i] += x
                theirs[i] += y
        mass = sum(vector.values()) or 1.0
        return {i: (1 - CONTAINMENT) * c + CONTAINMENT * max(mine[i] / mass, theirs[i] / self.mass[i])
                for i, c in cos.items()}

    def nearest(self, card, k=None, skip=()):
        s = self.scores(self.vector(card_tokens(card)))
        ranked = sorted(((v, i) for i, v in s.items() if v >= FLOOR and i not in skip),
                        key=lambda x: (-x[0], self.cards[x[1]]['id']))
        return [(i, v) for v, i in ranked[:k]]


# ---------- 读入 ----------

def load_library():
    return json.loads(CURATED.read_text(encoding='utf-8'))['entries']


def load_batch(batch, kept):
    if kept:
        path = VOD / ('audit_decisions_%s.json' % batch)
        if not path.exists():
            raise SystemExit('找不到 %s，先运行 kb_curation_vod_expansion.py converge' % path.relative_to(ROOT))
        return [{'id': '%s/%s' % (d['workorder'], d['local_id']), **{f: d.get(f) for f, _ in FIELD_WEIGHTS}}
                for d in json.loads(path.read_text(encoding='utf-8'))['decisions'] if d['verdict'] == 'keep']
    files = sorted((VOD / ('workorders_%s' % batch)).glob('vod_wo_*.json'))
    if not files:
        raise SystemExit('找不到批次 %s 的工单，先运行 kb_curation_vod_expansion.py export' % batch)
    return [{'id': '%s/%s' % (wo['workorder_id'], c['local_id']), 'claim': c['proposition'],
             'condition': '；'.join(c.get('conditions') or [])}
            for wo in (json.loads(f.read_text(encoding='utf-8')) for f in files) for c in wo['candidates']]


def load_file(path):
    cards = [json.loads(line) for line in Path(path).read_text(encoding='utf-8').splitlines() if line.strip()]
    for n, c in enumerate(cards, 1):
        if not c.get('claim'):
            raise SystemExit('%s 第 %d 行没有 claim' % (path, n))
        c.setdefault('id', 'line%d' % n)
    if len({c['id'] for c in cards}) != len(cards):
        raise SystemExit('%s 里有重复的 id' % path)
    return cards


# ---------- 筛选 ----------

def screen_new(cards, library):
    lib, batch = Index(library), Index(cards)
    return [{'id': c['id'],
             'library': [[library[i]['id'], round(s, 3)] for i, s in lib.nearest(c, TOP_LIBRARY)],
             'batch': [[cards[i]['id'], round(s, 3)] for i, s in batch.nearest(c, TOP_BATCH, skip={n})]}
            for n, c in enumerate(cards)]


def screen_library(library, level):
    """选出库内的卡片对，返回 {(i, j): 相似度}，i < j。"""
    index = Index(library)
    pairs = {}
    for i, card in enumerate(library):
        for rank, (j, x) in enumerate(index.nearest(card, skip={i})):
            if x >= HIGH or (level == 'full' and (x >= MID or rank < TOP_EACH)):
                pairs[min(i, j), max(i, j)] = x
    return pairs


def group(pairs, cap=GROUP_CAP):
    """把卡片对并成不超过 cap 张的组。被上限拆开的对放进后续的组，所以每一对都至少同组一次。"""
    left = sorted(pairs, key=lambda p: (-pairs[p], p))
    groups = []
    while left:
        owner, members = {}, {}
        for i, j in left:
            for k in (i, j):
                if k not in owner:
                    owner[k], members[k] = k, [k]
            a, b = owner[i], owner[j]
            if a != b and len(members[a]) + len(members[b]) <= cap:
                for k in members[b]:
                    owner[k] = a
                members[a] += members.pop(b)
        inside = defaultdict(list)
        for p in left:
            if owner[p[0]] == owner[p[1]]:
                inside[owner[p[0]]].append(p)
        groups += [(members[a], ps) for a, ps in inside.items()]
        left = [p for p in left if owner[p[0]] != owner[p[1]]]
    return sorted(groups, key=lambda g: (-pairs[g[1][0]], g[1][0]))


# ---------- 输出 ----------

INTRO = ('以下由脚本按字面相似度筛出，只说明它们可能在谈同一件事。逐条判断：重复、部分重叠、矛盾，还是无关。\n'
         '判为矛盾前先看录制时间和条件是否相同。相似度低不代表无关，相似度高也不代表重复。\n')


def describe(card):
    cites = card.get('citations') or [{}]
    when = cites[0].get('recorded_at') or card.get('recorded_ym')
    note = '；'.join(x for x in (card.get('subject'), card.get('condition')) if x and x not in NO_CONDITION)
    tail = '，'.join(x for x in (card.get('source_layer'), when) if x)
    return '%s%s%s' % (card['claim'], '〔%s〕' % note if note else '', '（%s）' % tail if tail else '')


def write(name, payload, lines, out):
    out.mkdir(parents=True, exist_ok=True)
    (out / (name + '.json')).write_text(json.dumps(payload, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    (out / (name + '.md')).write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print('已写入 %s（约 %d 千字）和同名 .json' % (out / (name + '.md'), sum(map(len, lines)) // 1000))


def report_new(name, cards, library, out):
    rows = screen_new(cards, library)
    by_id = {c['id']: c for c in library}
    mine = {c['id']: c for c in cards}
    lines = ['# 新卡片查重：%s' % name, '', INTRO]
    for r in rows:
        lines += ['## %s' % r['id'], describe(mine[r['id']]), '']
        lines += ['- %.2f `%s` %s' % (s, i, describe(by_id[i])) for i, s in r['library']] or ['- 库内没有相近的卡片']
        lines += ['- %.2f 同批 `%s` %s' % (s, i, describe(mine[i])) for i, s in r['batch']] + ['']
    write('new_%s' % name, {'name': name, 'library_cards': len(library), 'cards': rows}, lines, out)
    print('%d 条新卡片，对库内 %d 条' % (len(cards), len(library)))


def report_library(library, level, out):
    pairs = screen_library(library, level)
    groups = group(pairs)
    lines = ['# 库内互查：%s 档' % level, '', INTRO,
             '按组内最高相似度排序，可以从上往下读到预算用完为止。卡片用「组号-序号」指代，对应的 id 在同名 .json 里。', '']
    data = []
    for n, (members, inner) in enumerate(groups, 1):
        order = list(dict.fromkeys(k for p in inner for k in p))
        no = {k: x for x, k in enumerate(order, 1)}
        lines += ['## 第 %d 组（%d 张，最高 %.2f）' % (n, len(order), pairs[inner[0]])]
        lines += ['- %d-%d %s' % (n, no[k], describe(library[k])) for k in order]
        lines += ['', '最像的几对：' + '，'.join('%d 和 %d（%.2f）' % (no[i], no[j], pairs[i, j]) for i, j in inner[:8]), '']
        data.append({'cards': {'%d-%d' % (n, no[k]): library[k]['id'] for k in order},
                     'pairs': [[library[i]['id'], library[j]['id'], round(pairs[i, j], 3)] for i, j in inner]})
    write('library_%s' % level, {'level': level, 'library_cards': len(library), 'groups': data}, lines, out)
    print('%d 对，%d 组，涉及 %d / %d 张卡片' % (
        len(pairs), len(groups), len({k for m, _ in groups for k in m}), len(library)))


def evaluate(library):
    """标注数据里指向的卡片，有多少条被新卡片查重列出；库内判读过的对，有多少被分到同一组。"""
    data = json.loads(EVAL.read_text(encoding='utf-8'))
    pos = {c['id']: i for i, c in enumerate(library)}
    index = Index(library)
    for name, rows in data['new_cards'].items():
        # 故意写错的改写用 false_claim 存命题，免得全文搜索时被当成有出处的结论
        rows = [dict(r, claim=r['false_claim']) if 'false_claim' in r else r for r in rows]
        usable = [r for r in rows if any(k in pos for k in r['expect'])]
        ranks = []
        for r in usable:
            near = [i for i, _ in index.nearest(r)]
            ranks.append(min((near.index(pos[k]) + 1 for k in r['expect'] if pos.get(k) in near), default=0))
        print('%s：%d 条中，第 1 名找到 %d，前 3 名 %d，前 %d 名 %d' % (
            name, len(usable), sum(r == 1 for r in ranks), sum(0 < r <= 3 for r in ranks),
            TOP_LIBRARY, sum(0 < r <= TOP_LIBRARY for r in ranks)))
    full = screen_library(library, 'full')
    for level, pairs in (('high', {p: x for p, x in full.items() if x >= HIGH}), ('full', full)):
        together = defaultdict(set)
        for n, (members, _) in enumerate(group(pairs)):
            for k in members:
                together[k].add(n)
        for name, rows in data['library_pairs'].items():
            hit, total = Counter(), Counter()
            for x, y, verdict in rows:
                if x in pos and y in pos:
                    total[verdict] += 1
                    hit[verdict] += bool(together[pos[x]] & together[pos[y]])
            print('库内 %s 档，%s：' % (level, name)
                  + '，'.join('%s %d/%d' % (v, hit[v], total[v]) for v in sorted(total)))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--out', type=Path, default=OUT, help='输出目录，默认 dist/similar_cards')
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('batch', help='vod_expansion 批次对库内')
    p.add_argument('batch')
    p.add_argument('--kept', action='store_true', help='用审读后保留的命题，而不是工单里的候选')
    p = sub.add_parser('file', help='JSONL 文件里的新卡片对库内')
    p.add_argument('path', type=Path)
    p = sub.add_parser('library', help='库内互查')
    p.add_argument('--level', choices=('high', 'full'), default='full')
    sub.add_parser('eval', help='用标注数据重测漏检')
    a = ap.parse_args(argv)

    library = load_library()
    if a.cmd == 'batch':
        # 批次已并入时，不拿它和自己比
        library = [c for c in library if not c['id'].startswith('vod_expansion:%s:' % a.batch)]
        report_new(a.batch + ('_kept' if a.kept else ''), load_batch(a.batch, a.kept), library, a.out)
    elif a.cmd == 'file':
        report_new(a.path.stem, load_file(a.path), library, a.out)
    elif a.cmd == 'library':
        report_library(library, a.level, a.out)
    else:
        evaluate(library)
    return 0


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    raise SystemExit(main())
