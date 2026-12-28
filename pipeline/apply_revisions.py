#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pipeline/apply_revisions.py - 把修订清单应用到甄选层（纯标准库，无网络）

旧卡片不直接手改。改动写成清单 kb_trial/curation/revisions/<批次>.json，由本脚本应用；
append_vod_expansion.py 每次都会从批次清单重新生成 vod_expansion:* 条目，它在写盘前调用同一套
逻辑，所以追加新批次不会丢掉修订。清单按文件名顺序应用，后面的批次可以接着改前面改过的字段。

清单格式：
  {"schema_version": "card-revisions-1.0", "batch": "<与文件名相同>", "date": "2026-12-26",
   "approved_by": "...", "approved_at": "...", "models": {"draft": "...", "check": "..."}, "note": "...",
   "revisions": [{
     "id": "<条目 id>",
     "changes": [{"field": "claim", "from": "<改之前的全文>", "to": "<改之后的全文>"}],
     "add_quotes": [{"transcript_file": "transcripts_txt/....txt", "t": 1234, "text": "<该行里的逐字文本>"},
                    {"from_entry": "<另一条目 id>", "text": "<该条目已有的一句引文>"}],
     "reason": "<依据，写明 BV、分P 和时间>"}]}

规则：
  - 可以改的字段见 FIELDS。attribution（引文出自别人的视频）、conflict（矛盾已定取舍）和 duplicate（说的是同一件事）
    是新加的说明，第一次写时 from 为 null，含义见 LEGENDS；conflict 必须两边的卡片都写，一边 adopted，一边 not_adopted。
  - duplicate 标出说同一件事的几张卡片，只作标记，不合并、不删除：{"ids": [全部卡片], "best": "<内容最全的一张>",
    "relation": "same|contains", "extra": "<这张比 best 多说的内容，没有就不写>"}。每一张都要写，除 extra 外完全相同。
  - 原有引文一个字都不改；需要新依据时用 add_quotes 补成佐证引文（role=corroboration）。
  - 改了文字就不再是用户确认过的内容，所以 user_verified 必须同时改成 agent_verified，不允许反过来。
  - 每次先按条目上的记录还原到修订之前，再从头应用全部清单；还原后的值必须等于清单里的 from，
    否则说明条目被别的改动碰过，整体中止、不写盘。
  - 每张改过的卡片带 revisions 字段：批次、日期、改动前后和原因。

用法（仓库根目录）：
  python pipeline/apply_revisions.py           # 应用并写回，可重复运行
  python pipeline/apply_revisions.py --check   # 只检查甄选层是否与清单一致，不一致时退出码 1
之后：python tools/stats.py --write && python rag_pack/build_rag_pack.py && python tools/validate_release.py
"""
import argparse
import copy
import hashlib
import json
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEXT_FIELDS = ('claim', 'subject', 'condition', 'scope')
FIELDS = TEXT_FIELDS + ('review.status', 'attribution', 'conflict', 'duplicate')
STANCES = {'not_stated': '主播没有就这一条表态', 'agrees': '主播说了同样的意思', 'disputes': '主播有不同看法'}
DECISIONS = {'adopted': '采用', 'not_adopted': '不采用'}
RELATIONS = {'same': '内容相同', 'contains': 'best 包含其余各张的内容，个别多出来的写在 extra'}
MANIFEST_KEY = 'revision_manifest_'
LEGENDS = {
    'revisions': '修订记录（清单见 kb_trial/curation/revisions/）：批次、日期、每个字段改动前后的全文和原因。'
                 'review 与 evidence_review 里的理由写于修订之前，说法不同时以这里为准',
    'attribution': '只在说话人不是主播时出现：引文是主播在直播里播放的别人视频的旁白。speaker/work 为视频作者和名称；'
                   'host_stance 为主播在同场的态度，not_stated=没有表态、agrees=说了同样的意思、disputes=有不同看法，细节在 host_note',
    'conflict': '与 with 里的卡片说法矛盾，已由项目负责人定了取舍，两边都保留。decision 为 adopted=采用、not_adopted=不采用；'
                'needs_test=true 表示还要在游戏里实测',
    'duplicate': '与 ids 里的其他卡片说的是同一件事，都保留，引用时算一条。best 为内容最全的一张；relation 为 same=内容相同、'
                 'contains=best 包含其余各张；extra 为这张比 best 多说的内容',
}


class RevisionError(Exception):
    pass


def curated_path():
    return ROOT / 'kb_trial' / 'curated_high_quality.json'


def sha256(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def load_batches():
    batches = []
    for p in sorted((ROOT / 'kb_trial' / 'curation' / 'revisions').glob('*.json')):
        m = json.loads(p.read_text(encoding='utf-8'))
        if m.get('batch') != p.stem:
            raise RevisionError(f'{p.name}: batch 与文件名不同')
        ids = [r['id'] for r in m['revisions']]
        if len(set(ids)) != len(ids):
            raise RevisionError(f'{p.name}: 同一条目在一个批次里出现两次')
        batches.append(m)
    return batches


def get_field(entry, field):
    for key in field.split('.'):
        entry = entry.get(key)
    return entry


def set_field(entry, field, value):
    *parents, last = field.split('.')
    for key in parents:
        entry = entry[key]
    if value is None:
        entry.pop(last, None)
    else:
        entry[last] = value


def check_notes(by_id):
    """attribution、conflict 和 duplicate 的内容是否完整，成对、成组的标记是否对得上。"""
    for eid, e in by_id.items():
        a, c, d = e.get('attribution'), e.get('conflict'), e.get('duplicate')
        if a and not (a.get('speaker') and a.get('work') and a.get('host_stance') in STANCES
                      and (a['host_stance'] == 'not_stated' or a.get('host_note'))):
            raise RevisionError(f'{eid}: attribution 不完整')
        if c:
            if not (c.get('with') and c.get('decided_by') and c.get('decided_at') and c.get('note')):
                raise RevisionError(f'{eid}: conflict 不完整')
            for other in c['with']:
                back = by_id.get(other, {}).get('conflict') or {}
                if eid not in back.get('with', []) or {c.get('decision'), back.get('decision')} != set(DECISIONS):
                    raise RevisionError(f'{eid}: 冲突的另一边 {other} 没有对应的标记')
        if d:
            ids = d.get('ids') or []
            if (len(set(ids)) != len(ids) or len(ids) < 2 or eid not in ids or d.get('best') not in ids
                    or d.get('relation') not in RELATIONS or set(d) - {'ids', 'best', 'relation', 'extra'}
                    or ('extra' in d and (not d['extra'] or eid == d['best'] or d['relation'] == 'same'))):
                raise RevisionError(f'{eid}: duplicate 不完整')
            for other in ids:
                back = by_id.get(other, {}).get('duplicate') or {}
                if any(back.get(k) != d[k] for k in ('ids', 'best', 'relation')):
                    raise RevisionError(f'{eid}: 重复的另一张 {other} 没有对应的标记')


def publish_dates():
    """{BV 号: 发布日期}，与 kb_curation_vod_expansion.BVID_DATE 同一口径。库里还没有卡片的录播靠它得到日期。"""
    path = ROOT / 'all_search_videos.json'
    if not path.is_file():
        return {}
    videos = json.loads(path.read_text(encoding='utf-8'))
    videos = videos if isinstance(videos, list) else videos.get('videos', [])
    beijing = timezone(timedelta(hours=8))
    return {v['bvid']: datetime.fromtimestamp(v['created'], tz=beijing).strftime('%Y-%m-%d')
            for v in videos if v.get('bvid') and v.get('created')}


def timed_lines(rel, cache):
    if rel not in cache:
        path = ROOT / rel
        if not rel.startswith('transcripts_txt/') or not path.is_file():
            raise RevisionError(f'佐证引文的逐字稿不存在：{rel}')
        lines = []
        for m in re.finditer(r'(?m)^\[(\d+:\d+(?::\d+)?)\]\s*(.*)$', path.read_text(encoding='utf-8')):
            sec = 0
            for n in m[1].split(':'):
                sec = sec * 60 + int(n)
            lines.append((sec, m[2], m[1]))
        cache[rel] = lines
    return cache[rel]


def transcript_citation(quote, recorded, cache):
    """逐字稿里的一句。必须逐字出自标注的那一行，并且是全文第一次出现，否则引文定位会指到别处。"""
    rel, text = quote['transcript_file'], quote['text']
    hits = [line for line in timed_lines(rel, cache) if text in line[1]]
    if not hits or hits[0][0] != quote['t']:
        raise RevisionError(f"引文不在 {rel} 第 {quote['t']} 秒那一行，或更早的行里也有：「{text}」")
    stem = Path(rel).stem
    return {
        'status': 'resolved_atom',
        'role': 'corroboration',
        'source_layers': ['official'],
        'transcript_file': rel,
        'bvid_stem': stem,
        'recorded_at': recorded.get(stem) or recorded.get(stem.split('_')[0]),
        'quotes': [{'text': text, 't_start': quote['t'], 't_end': None, 't_start_upstream': quote['t'],
                    't_start_line': quote['t'], 't_line_label': hits[0][2]}],
    }


def entry_citation(quote, by_id):
    """库里另一张卡片已有的一句引文，出处照抄。"""
    source = by_id.get(quote['from_entry'])
    for c in (source or {}).get('citations', []):
        if c.get('role') != 'corroboration' and any(q['text'] == quote['text'] for q in c['quotes']):
            q = next(q for q in c['quotes'] if q['text'] == quote['text'])
            keep = ('status', 'source_layers', 'track', 'window_id', 'as_of', 'transcript_file', 'bvid_stem', 'recorded_at')
            return {'role': 'corroboration', **{k: c[k] for k in keep if k in c},
                    'from_entry': quote['from_entry'], 'quotes': [dict(q)]}
    raise RevisionError(f"{quote['from_entry']} 里没有这句引文：「{quote['text']}」")


def strip(entry):
    """按记录把条目还原到修订之前。字段已经不是当时改成的文字时不动它，留给 apply 报错。"""
    for rec in reversed(entry.pop('revisions', [])):
        for c in rec['changes']:
            if get_field(entry, c['field']) == c['to']:
                set_field(entry, c['field'], c['from'])
        entry['citations'] = [c for c in entry['citations'] if not c['id'].startswith(f"{entry['id']}#revision:{rec['batch']}:")]
        entry['source_files'] = [f for f in entry['source_files'] if f not in rec.get('source_files_added', [])]


def apply(payload):
    """就地修改 payload，返回 {批次: 条目数}。任何一条对不上就抛 RevisionError。"""
    batches = load_batches()
    by_id = {e['id']: e for e in payload['entries']}
    for e in payload['entries']:
        strip(e)
    recorded = publish_dates()
    for e in payload['entries']:
        for c in e['citations']:
            if c.get('bvid_stem') and c.get('recorded_at'):
                recorded.setdefault(c['bvid_stem'], c['recorded_at'])

    chains = {}
    for m in batches:
        for r in m['revisions']:
            if r['id'] not in by_id:
                raise RevisionError(f"{m['batch']}: 没有这个条目 {r['id']}")
            if not r.get('reason') or not r.get('changes'):
                raise RevisionError(f"{r['id']}: 缺少改动或原因")
            for c in r['changes']:
                where = f"{r['id']} 的 {c['field']}"
                if c['field'] not in FIELDS or not c['to'] or c['from'] == c['to']:
                    raise RevisionError(f'{where}: 不能这样改')
                if c['field'] == 'review.status' and (c['from'], c['to']) != ('user_verified', 'agent_verified'):
                    raise RevisionError(f'{where}: 只能从 user_verified 改成 agent_verified')
                chain = chains.setdefault((r['id'], c['field']), [c['from']])
                if chain[-1] != c['from']:
                    raise RevisionError(f'{where}: {m["batch"]} 的 from 与上一批改完的文字不同')
                chain.append(c['to'])
    for (eid, field), chain in chains.items():
        if get_field(by_id[eid], field) != chain[0]:
            raise RevisionError(f'{eid} 的 {field}: 当前文字和清单里的 from 不同，条目可能被别的改动碰过')
        set_field(by_id[eid], field, chain[-1])
    for eid, field in chains:
        if field in TEXT_FIELDS and by_id[eid]['review']['status'] == 'user_verified':
            raise RevisionError(f'{eid}: 改了用户确认过的文字，必须同时把 review.status 改成 agent_verified')
    check_notes(by_id)

    cache = {}
    for key in [k for k in payload if k.startswith(MANIFEST_KEY)]:
        del payload[key]
    for m in batches:
        for r in m['revisions']:
            e, added = by_id[r['id']], []
            for i, q in enumerate(r.get('add_quotes') or [], 1):
                c = entry_citation(q, by_id) if 'from_entry' in q else transcript_citation(q, recorded, cache)
                e['citations'].append({'id': f"{e['id']}#revision:{m['batch']}:{i}", **c})
                f = c.get('transcript_file')
                if f and f not in e['source_files'] + added:
                    added.append(f)
            e['source_files'] = e['source_files'] + added
            e.setdefault('revisions', []).append({
                'batch': m['batch'], 'date': m['date'], 'changes': copy.deepcopy(r['changes']), 'reason': r['reason'],
                **({'source_files_added': added} if added else {}),
            })
        payload[f"{MANIFEST_KEY}{m['batch']}"] = {
            'source': f"kb_trial/curation/revisions/{m['batch']}.json",
            'revised': len(m['revisions']),
            'entry_ids': [r['id'] for r in m['revisions']],
            'note': m.get('note', ''),
        }
        payload.setdefault('field_legend', {}).update(LEGENDS)
    payload['entries'] = payload.pop('entries')      # entries 固定放最后
    return {m['batch']: len(m['revisions']) for m in batches}


def dump(payload):
    return json.dumps(payload, ensure_ascii=False, indent=1, sort_keys=False) + '\n'


def finish(payload, **stats_extra):
    """写回甄选层，并同步随它变化的文件：引文行时间、curated_stats.json、根目录副本。"""
    curated = curated_path()
    curated.write_text(dump(payload), encoding='utf-8', newline='\n')
    rc = subprocess.run([sys.executable, 'kb_curation_quote_times.py'], cwd=ROOT, stdout=subprocess.DEVNULL).returncode
    if rc != 0:
        raise SystemExit('kb_curation_quote_times.py failed with code %d' % rc)
    entries = json.loads(curated.read_text(encoding='utf-8'))['entries']
    stats = ROOT / 'kb_trial' / 'curation' / 'curated_stats.json'
    if stats.exists():
        st = json.loads(stats.read_text(encoding='utf-8'))
        st.update({
            'entries': len(entries),
            'by_review_status': dict(Counter(e['review']['status'] for e in entries)),
            'by_source_layer': dict(Counter(e['source_layer'] for e in entries)),
            'by_category': dict(Counter(e['category'] for e in entries).most_common()),
            'by_scope': dict(Counter(str(e['scope']) for e in entries).most_common()),
            'by_track': dict(Counter(e['track'] for e in entries).most_common()),
            'source_docs': len({e['origin']['trial_doc_id'] for e in entries}),
            **stats_extra,
            'output_sha256': sha256(curated),
        })
        stats.write_text(json.dumps(st, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
    # validate_release.py requires the repo-root copy to be byte-identical
    (ROOT / 'curated_high_quality.json').write_bytes(curated.read_bytes())
    return len(entries)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--check', action='store_true', help='只检查是否与清单一致，不写盘')
    a = ap.parse_args(argv)
    before = curated_path().read_text(encoding='utf-8')
    payload = json.loads(before)
    try:
        report = apply(payload)
    except RevisionError as err:
        print(f'修订清单对不上，没有写盘：{err}', file=sys.stderr)
        return 1
    print(json.dumps({'revised': report}, ensure_ascii=False))
    if a.check:
        if dump(payload) != before:
            print('甄选层与修订清单不一致，请运行 python pipeline/apply_revisions.py', file=sys.stderr)
            return 1
        return 0
    finish(payload)
    return 0


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    raise SystemExit(main())
