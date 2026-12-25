#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用 Claude 代理代替外部 LLM 网关跑抽取与原子化（纯标准库，不联网）。

chapter_extract_claims.py 和 atomize_claims.py 的切窗、引文校验、去重、写盘原样执行，
只把 base.call_llm 换成文件信箱：脚本要问的每个提示写成一个文件，代理写好回答后重跑即可接上。

用法（在仓库根目录）：
  python pipeline/agent_extract.py --stem <STEM> --model <实际作答的模型版本>
    退出码 4：knowledge_pilot/agent_llm/<STEM>/ 里有待回答的 {id}.prompt.txt。
              逐个读提示，把 JSON 回答写到同目录 {id}.answer.json，再运行同一条命令。
    退出码 0：该分P的 {STEM}.atoms.jsonl 已写好，可用 kb_curation_vod_expansion.py export 导出工单。
    退出码 1：脚本报错，或回答不是合法 JSON。
  一个分P要问三轮：章节切分 1 个提示，抽取每个窗口 1 个，原子化每张父卡 1 个。

knowledge_pilot/ 不入库；同一提示的 id 不变，所以中断后重跑不会重复提问。
"""
import argparse
import hashlib
import json
import os
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


class Pending(Exception):
    pass


class Mailbox:
    def __init__(self, folder, model):
        self.dir, self.model = folder, model
        self.dir.mkdir(parents=True, exist_ok=True)
        self.pending, self.used = [], 0
        self.lock = threading.Lock()

    def call_llm(self, prompt, *_args, **_kwargs):
        key = hashlib.sha256(prompt.encode('utf-8')).hexdigest()[:12]
        answer = self.dir / f'{key}.answer.json'
        with self.lock:
            if not answer.exists():
                (self.dir / f'{key}.prompt.txt').write_text(prompt, encoding='utf-8')
                self.pending.append(f'{key}.prompt.txt')
                raise Pending(key)
            self.used += 1
        try:
            return json.loads(answer.read_text(encoding='utf-8')), {'_model': self.model}
        except json.JSONDecodeError as e:
            raise SystemExit(f'{answer.name} 不是合法 JSON：{e}')


def run(module, argv):
    old, sys.argv = sys.argv, [module.__name__] + argv
    try:
        return module.main()
    except Pending:
        return None
    finally:
        sys.argv = old


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--stem', required=True)
    ap.add_argument('--source', choices=['official', 'cloud'], default='official')
    ap.add_argument('--model', required=True, help='实际作答的模型版本，写进每条记录')
    args = ap.parse_args()
    os.environ['GROK_MODEL'] = args.model  # 两个脚本导入时读取，作为记录里的模型名
    import atomize_claims
    import chapter_extract_claims
    import pilot_extract_claims as base
    box = Mailbox(chapter_extract_claims.OUT_DIR / 'agent_llm' / args.stem, args.model)
    base.call_llm = box.call_llm

    claims = chapter_extract_claims.OUT_DIR / f'{args.stem}.chapter_claims.jsonl'
    atoms = chapter_extract_claims.OUT_DIR / f'{args.stem}.atoms.jsonl'
    for module, argv, out in ((chapter_extract_claims, ['--stem', args.stem, '--source', args.source], claims),
                              (atomize_claims, ['--stem', args.stem], atoms)):
        out.unlink(missing_ok=True)  # 每次从回答重建，去重才覆盖全部窗口
        rc = run(module, argv)
        if box.pending:
            out.unlink(missing_ok=True)
            print(f'待回答 {len(box.pending)} 个（已回答 {box.used} 个），目录 {box.dir}：')
            for name in sorted(box.pending):
                print(f'  {name}')
            return 4
        if rc:
            return rc
    return 0


if __name__ == '__main__':
    sys.exit(main())
