#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""viewer_names.py - 遮掉字幕里的观众昵称（纯标准库）

有的直播开着读弹幕的工具，AI 字幕会把「某某进入直播间」一起听写下来。昵称属于观众个人信息，
不进公开仓库。这里把昵称逐字换成 ＊，字数不变，所以字幕时间、断句和登记里的字数都不受影响。

mask_items(items)：遮好的新列表；已经遮过的再跑一次结果不变。
  - 「某某进入直播间」：前面紧挨着的字全部遮掉。同一条里夹着主播的话时会一起遮掉，宁可多遮。
  - 「进入直播间」单独成条：昵称在前一条。前一条紧挨着、又不长，就整条遮掉；本条写成「＊进直播间」，
    表示这里有人进场，昵称不在本条。没有汉字的前一条基本都是外文昵称，字数放宽。
leaks(items)：还没遮的条目序号，给测试用。

masked_count(items)：带遮盖的条数。大于 0 说明这场直播开着读弹幕的工具。

只认得「进入直播间」。读弹幕的「某某说」没有固定格式，分不出昵称和主播的话，要在提交前人工看：
在 subtitles/ 里把昵称逐字换成 ＊，再重跑 clean_transcripts.py。
"""
import re

ENTER = '进入直播间'
MASK = '＊'
UNNAMED = MASK + '进直播间'  # 与 ENTER 等长
MAX_NAME = 16   # 前一条有汉字时最多几个字算昵称（B 站昵称最长 16 个字）
MAX_LATIN = 40  # 没有汉字时放宽：外文昵称会被听写成好几个单词，带空格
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


def _looks_like_name(text, has_enter):
    """紧挨在「进入直播间」前面的一条是不是昵称。has_enter=False：后一条已经写成 UNNAMED，
    有汉字的前一条可能是人工看过、留下的主播原话，只认带字母的外文昵称。"""
    if not text or '直播间' in text or MASK in text:
        return False
    if re.search(r'[\u4e00-\u9fff]', text):
        return has_enter and len(text) <= MAX_NAME
    return len(text) <= MAX_LATIN and (has_enter or bool(re.search('[A-Za-z]', text)))


def mask_items(items):
    out = [dict(it) for it in items]
    for i, it in enumerate(out):
        text = it.get('content') or ''
        has_enter = ENTER in text
        if has_enter:
            it['content'], before = mask_text(text)
        else:
            before = text.startswith(UNNAMED)
        if not before or i == 0:
            continue
        prev = out[i - 1]
        if it['from'] - prev['to'] <= MAX_GAP and _looks_like_name(prev.get('content') or '', has_enter):
            prev['content'] = _blank(prev['content'])
    return out


def masked_count(items):
    """有几条字幕带遮盖。"""
    return sum(MASK in (it.get('content') or '') for it in items)


def leaks(items):
    return [i for i, (a, b) in enumerate(zip(items, mask_items(items))) if a.get('content') != b.get('content')]
