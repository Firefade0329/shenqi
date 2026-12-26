#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""viewer_names.py - 遮掉字幕里的观众昵称（纯标准库）

有的直播开着读弹幕的工具，AI 字幕会把「某某进入直播间」一起听写下来。昵称属于观众个人信息，
不进公开仓库。这里把昵称逐字换成 ＊，字数不变，所以字幕时间、断句和登记里的字数都不受影响。

mask_items(items)：遮好的新列表；已经遮过的再跑一次结果不变。
  - 「某某进入直播间」：前面紧挨着的字全部遮掉。同一条里夹着主播的话时会一起遮掉，宁可多遮。
  - 「进入直播间」单独成条：昵称在前一条。前一条紧挨着、又不长，就整条遮掉；本条写成「＊进直播间」，
    表示这里有人进场，昵称不在本条。
leaks(items)：还没遮的条目序号，给测试用。

只认得「进入直播间」。读弹幕的「某某说」没有固定格式，分不出昵称和主播的话，要人工看：
抽取时发现这类昵称，用同样的办法在 subtitles/ 里逐字换成 ＊，再重跑 clean_transcripts.py。
"""
import re

ENTER = '进入直播间'
MASK = '＊'
UNNAMED = MASK + '进直播间'  # 与 ENTER 等长
MAX_NAME = 16   # B 站昵称最长 16 个字
MAX_GAP = 0.05  # 秒；昵称和「进入直播间」拆成两条时，两条首尾相接


def _blank(text):
    """逐字换成 ＊，空格保留。"""
    return re.sub(r'\S', MASK, text)


def mask_text(text):
    """遮掉一条字幕里的昵称，返回 (新文字, 昵称是否可能在前一条)。"""
    parts, out, before = text.split(ENTER), '', False
    for i, part in enumerate(parts[:-1]):
        if part.rstrip().endswith(MASK):
            out += part + ENTER
        elif len(part.strip()) <= 2 and i == 0:  # 没有昵称，或只剩昵称的最后一两个字
            out, before = _blank(part) + (ENTER if part.strip() else UNNAMED), True
        elif part.strip():
            out += _blank(part) + ENTER
        else:
            out += part + UNNAMED
    return out + parts[-1], before


def mask_items(items):
    out = [dict(it) for it in items]
    for i, it in enumerate(out):
        text = it.get('content') or ''
        if ENTER not in text:
            continue
        it['content'], before = mask_text(text)
        if not before or i == 0:
            continue
        prev = out[i - 1]
        name = prev.get('content') or ''
        if (it['from'] - prev['to'] <= MAX_GAP and len(name) <= MAX_NAME
                and '直播间' not in name and MASK not in name):
            prev['content'] = _blank(name)
    return out


def leaks(items):
    return [i for i, (a, b) in enumerate(zip(items, mask_items(items))) if a.get('content') != b.get('content')]
