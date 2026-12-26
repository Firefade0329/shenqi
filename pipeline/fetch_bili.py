#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B 站录播列表与官方字幕抓取（「神祇读神奇」，UP 主 Lapis___，mid 592610）。

补齐早期一次性交互抓取（all_search_videos.json / subtitles/ / subtitle_inventory.json）
的可复现脚本，输出格式与已有文件逐字段一致，可直接增量并入。纯标准库。

子命令:
  list                    列出 UP 主投稿（关键词「神奇」），与已有清单比对，报告新增 BV
  register BV...          投稿列表被拦时，凭已知的 BV 号或视频链接登记，只请求分P接口
  subtitles BV... | --new | --recheck
                          逐分P取 cid → 字幕列表 → 下载，写 subtitles/ 与 subtitle_inventory.json
                          （写入前先确认已登录；未登录直接停止，退出码 3；已归档的字幕不重抓）
  check [BV...]           核对已登记视频的分P增减和换顺序（只读，未登录可用）

通用参数:
  --out DIR     输出根目录（默认仓库根）。指向临时目录可做不落仓库的验证。
  --dry-run     只读请求与报告，不写任何数据文件（运行记录也只打印）。
  --sleep SEC   请求间隔（默认 1.5 秒），失败按指数退避重试。

登录: 设了环境变量 BILI_SESSDATA 就用它作 Cookie，绝不写盘/打印；没设时 Cookie 也可能由网络代理
附加。是否已登录一律以 nav 实测为准。
任何接口返回风控码（-352 / -799 / -412 等）都立即停止本次运行，不重试，也不换接口继续；
登录不保证不触发风控。

退出码: 0 正常；1 有视频查询失败（其余照常处理）或程序出错；2 触发风控已停止；3 需要登录已停止。
2 和 3 之前已抓完的视频会照常写入，重跑 subtitles --new 续抓余下的。

字幕落盘前遮掉「某某进入直播间」里的观众昵称（viewer_names.py），字数不变。遮到的分P和条数会打印，并记进
运行记录的 masked_viewer_names：「某某说」脚本认不出来，提交前要人工看。

只在数据有实质变化时才写文件：新登记的视频、分P增减或顺序变化、新字幕、「未检查」变成「确认无字幕」。
只有复查日期不同不算变化，这时连运行记录也只打印，工作区保持干净，跑完不需要清理。
"""
import argparse
import datetime as _dt
import hashlib
import http.client
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from functools import reduce

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from viewer_names import mask_items, masked_count  # noqa: E402
MID = 592610
KEYWORD = "神奇"
ROOM = 31229274  # 直播间号，录播软件把它写进分P名
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
RISK_CODES = {-352: "风控校验失败", -799: "请求过于频繁", -412: "请求被拦截", -509: "请求过于频繁"}

EP_NAV = "https://api.bilibili.com/x/web-interface/nav"
EP_ARC = "https://api.bilibili.com/x/space/wbi/arc/search"
EP_PLAYER = "https://api.bilibili.com/x/player/wbi/v2"
EP_PAGELIST = "https://api.bilibili.com/x/player/pagelist"

MIXIN_TAB = [46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
             33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40,
             61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11,
             36, 20, 34, 44, 52]


class RiskControl(Exception):
    pass


class LoginRequired(Exception):
    """接口表示字幕需要登录才能查询：此时「没拿到」不等于「没有字幕」。"""


class Client:
    def __init__(self, sleep=1.5, retries=3):
        self.sleep = sleep
        self.retries = retries
        self.sessdata = os.environ.get("BILI_SESSDATA", "").strip()
        self._mixin = None
        self._login = None
        self._last = 0.0
        self.endpoints = set()
        self.requests = 0

    def _headers(self, referer="https://www.bilibili.com/"):
        h = {"User-Agent": UA, "Referer": referer}
        if self.sessdata:
            h["Cookie"] = "SESSDATA=" + self.sessdata
        return h

    def _wait(self):
        dt = time.monotonic() - self._last
        if dt < self.sleep:
            time.sleep(self.sleep - dt)
        self._last = time.monotonic()

    def get_raw(self, url, referer="https://www.bilibili.com/"):
        err = None
        for i in range(self.retries):
            self._wait()
            self.requests += 1
            try:
                req = urllib.request.Request(url, headers=self._headers(referer))
                with urllib.request.urlopen(req, timeout=30) as r:
                    return r.read()
            except urllib.error.HTTPError as e:
                if e.code in (412, 429):
                    raise RiskControl(f"HTTP {e.code}（请求被拦截）: {url.split('?')[0]}")
                err = e
            except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException) as e:
                err = e
            time.sleep(self.sleep * (2 ** (i + 1)))
        raise RuntimeError(f"请求失败（已重试 {self.retries} 次）: {url.split('?')[0]}: {err}")

    def get_json(self, endpoint, params=None, wbi=False, referer="https://www.bilibili.com/", ok=(0,)):
        params = dict(params or {})
        if wbi:
            params = self.sign(params)
        url = endpoint + ("?" + urllib.parse.urlencode(params) if params else "")
        self.endpoints.add(endpoint)
        d = parse_json(self.get_raw(url, referer), endpoint)
        code = d.get("code", 0)
        if code in RISK_CODES:
            raise RiskControl(f"{endpoint} 返回 code={code}（{RISK_CODES[code]}）：{d.get('message')}")
        if code not in ok:
            raise RuntimeError(f"{endpoint} 返回 code={code}: {d.get('message')}")
        data = d.get("data")
        if isinstance(data, dict) and set(data) == {"v_voucher"}:  # code=0 但只给人机验证凭据，也是风控
            raise RiskControl(f"{endpoint} 只返回 v_voucher（要求人机验证）")
        return data

    # ---- WBI 签名 ----
    def mixin_key(self):
        if self._mixin is None:
            data = self.get_json_nav()
            img = data["wbi_img"]
            raw = (img["img_url"].rsplit("/", 1)[1].split(".")[0]
                   + img["sub_url"].rsplit("/", 1)[1].split(".")[0])
            self._mixin = reduce(lambda s, i: s + raw[i], MIXIN_TAB, "")[:32]
        return self._mixin

    def get_json_nav(self):
        # nav 未登录时 code=-101 但仍返回 wbi_img；风控码照常抛 RiskControl
        data = self.get_json(EP_NAV, ok=(0, -101))
        if not data:
            raise RuntimeError(f"{EP_NAV} 返回空数据，无法判断登录状态")
        self._login = bool(data.get("isLogin"))
        return data

    def is_login(self):
        """以 nav 的 isLogin 为准：Cookie 可能来自环境变量，也可能由代理在请求离开后附加，
        还可能已经过期，所以不能只看本地有没有 SESSDATA。结果缓存。"""
        if self._login is None:
            self._login = bool(self.get_json_nav().get("isLogin"))
        return self._login

    def sign(self, params):
        params = dict(params, wts=int(time.time()))
        q = urllib.parse.urlencode(sorted(
            (k, "".join(c for c in str(v) if c not in "!'()*")) for k, v in params.items()))
        params["w_rid"] = hashlib.md5((q + self.mixin_key()).encode()).hexdigest()
        return params


# ---------------------------------------------------------------- 文件工具
def parse_json(raw, what):
    """返回内容不是 JSON 时按「这一次查询失败」处理，不让一个视频的坏数据中断整批。"""
    try:
        d = json.loads(raw.decode("utf-8"))
    except ValueError as e:
        raise RuntimeError(f"{what} 返回的不是 JSON：{e}")
    if not isinstance(d, dict):
        raise RuntimeError(f"{what} 返回的 JSON 不是对象")
    return d


def load_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def dump_json(path, obj, dry):
    """与已有数据文件一致：indent=2、ensure_ascii=False、LF、无末尾换行。"""
    text = json.dumps(obj, ensure_ascii=False, indent=2)
    if dry:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(path + ".tmp", path)  # 写到一半被中断时，原文件仍是完整的
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def paths(out):
    return {"search": os.path.join(out, "all_search_videos.json"),
            "inventory": os.path.join(out, "subtitle_inventory.json"),
            "subs": os.path.join(out, "subtitles")}


def existing_bvids(out):
    """投稿清单已登记的 BV，返回 (全部, 其中从投稿列表登记的)：优先读 --out 下文件，缺失时回退仓库根
    （便于临时目录验证）。只看投稿清单；是否抓过字幕由 pending_videos 按 inventory 判断。"""
    for base in dict.fromkeys([out, ROOT]):
        videos = load_json(paths(base)["search"], {}).get("videos", [])
        if videos:
            return {v["bvid"] for v in videos}, {v["bvid"] for v in videos if not v.get("registered_from")}
    return set(), set()


# ---------------------------------------------------------------- list
STOP_AFTER_SEEN = 8  # 连续遇到这么多已覆盖 BV 才停（接口顺序与发布时间并非严格单调）


def fetch_list(cli, stop_at=None):
    """返回投稿记录（arc/search 原始字段，接口顺序）。
    stop_at: 从投稿列表登记过的 BV；连续遇到 STOP_AFTER_SEEN 个即停（增量），这些条目不返回。
    用 register 登记的不算在内：它们之间可能漏了没人发来的，要接着往下翻。"""
    out, pn, run = [], 1, 0
    while True:
        d = cli.get_json(EP_ARC, {"mid": MID, "ps": 50, "pn": pn, "keyword": KEYWORD,
                                  "order": "pubdate", "tid": 0},
                         wbi=True, referer=f"https://space.bilibili.com/{MID}/video")
        vl = ((d or {}).get("list") or {}).get("vlist") or []
        if not vl and pn == 1:  # 这个关键词一直有投稿，空列表是接口异常，不能当作「没有新增」
            raise RuntimeError("投稿列表返回为空，无法判断有没有新投稿")
        for v in vl:
            if stop_at and v["bvid"] in stop_at:
                run += 1
                if run >= STOP_AFTER_SEEN:
                    return out
                continue
            run = 0
            out.append(v)
        total = (d.get("page") or {}).get("count", 0)
        if not vl or pn * 50 >= total:
            return out
        pn += 1


def cmd_list(cli, args):
    seen, from_list = existing_bvids(args.out)
    new = fetch_list(cli, stop_at=None if args.full else from_list)
    new = [v for v in new if v["bvid"] not in seen and KEYWORD in v.get("title", "")]
    print(f"已覆盖 {len(seen)} 个 BV；新增 {len(new)} 个")
    for v in new:
        day = _dt.datetime.fromtimestamp(v["created"], _dt.timezone(_dt.timedelta(hours=8)))
        print(f"  {v['bvid']}  {day:%Y-%m-%d}  {v.get('length', '')}  {v['title']}")
    written = {}
    if args.write and new:
        p = paths(args.out)
        base = load_json(p["search"], None) or load_json(paths(ROOT)["search"], {})
        base = dict(base) if base else {"total_count": 0, "keyword": KEYWORD, "mid": MID, "videos": []}
        base["videos"] = new + [v for v in base["videos"] if v["bvid"] not in {n["bvid"] for n in new}]
        base["total_count"] = len(base["videos"])
        written[p["search"]] = dump_json(p["search"], base, args.dry_run)
    return {"source": "arc_search", "covered": len(seen), "new": [v["bvid"] for v in new],
            "videos": new}, written


# ---------------------------------------------------------------- register
PART_NAME = re.compile(rf"(?:^|-){ROOM}-(\d{{8}})-\d{{6}}-\d{{3}}-(.+)$")


def video_from_pages(cli, bvid, title):
    """投稿列表拿不到时，由分P推出登记：标题按 UP 主一贯的格式拼，发布时间取最早一个分P的上传时间
    （2026-12-26 拿 4 部已登记的录播比对，与投稿列表里的发布时间最多差 1 秒）。"""
    pages = cli.get_json(EP_PAGELIST, {"bvid": bvid}) or []
    if not pages:
        raise RuntimeError("分P列表为空")
    named = PART_NAME.search(pages[0]["part"])
    if not title and not named:
        raise RuntimeError(f"分P名里没有直播间号 {ROOM}，不能确认是神奇的录播；人工核对后用 --title 给出标题")
    if not all(p.get("ctime") for p in pages):
        raise RuntimeError("分P缺少上传时间，推不出发布时间")
    total = sum(p["duration"] for p in pages)
    return {"bvid": bvid, "title": title or f"【神祇读神奇】{named[2]}│{named[1]}直播",
            "created": min(p["ctime"] for p in pages), "length": f"{total // 60}:{total % 60:02d}",
            "registered_from": "pagelist"}


def cmd_register(cli, args):
    """按 BV 号登记。已登记的跳过；一部失败不影响其余；中途被拦时，已查到的照常登记。"""
    p = paths(args.out)
    base = dict(load_json(p["search"], None) or load_json(paths(ROOT)["search"], {}))
    videos = list(base.get("videos", []))
    result = {"new": [], "known": []}
    for i, arg in enumerate(args.videos):
        found = re.search(r"BV[0-9A-Za-z]+", arg)
        bvid = found[0] if found else arg
        if any(v["bvid"] == bvid for v in videos):
            result["known"].append(bvid)
            print(f"  {bvid} 已登记，跳过")
            continue
        try:
            if not found:
                raise RuntimeError("里面没有 BV 号；短链接要先在浏览器里打开，换成完整链接")
            new = video_from_pages(cli, bvid, args.title)
        except RiskControl as e:
            if not result["new"]:
                raise
            result.update(stopped=str(e), not_registered=args.videos[i:], exit_code=2)
            print(f"[stop] 已停止，保留已查到的 {len(result['new'])} 部：{e}", file=sys.stderr)
            break
        except RuntimeError as e:
            result.setdefault("failed", []).append({"bvid": bvid, "error": str(e)})
            result["exit_code"] = 1
            print(f"  [warn] {bvid} 没有登记：{e}", file=sys.stderr)
            continue
        # 清单从新到旧：插在第一部比它早的前面
        at = next((k for k, v in enumerate(videos) if v["created"] < new["created"]), len(videos))
        videos.insert(at, new)
        result["new"].append(bvid)
        print(f"  {bvid}  {new['length']}  {new['title']}")
    written = {}
    if result["new"]:
        base.update(total_count=len(videos), videos=videos)
        written[p["search"]] = dump_json(p["search"], base, args.dry_run)
    print(f"新登记 {len(result['new'])} 部，已登记过 {len(result['known'])} 部，失败 {len(result.get('failed', []))} 部")
    return result, written


# ---------------------------------------------------------------- subtitles
def fetch_video(cli, bvid, meta):
    """分P取自 pagelist；标题和发布时间取自投稿清单（view 接口常被拦截，不使用）。"""
    if not meta:
        raise RuntimeError(f"{bvid} 不在投稿清单里，缺标题和发布时间；先运行 list --write 或 register 登记")
    pages = [{"page": p["page"], "cid": p["cid"], "part": p["part"], "duration": p["duration"]}
             for p in cli.get_json(EP_PAGELIST, {"bvid": bvid}) or []]
    if not pages:
        raise RuntimeError(f"{bvid} 分P列表为空")
    return {"bvid": bvid, "title": meta["title"],
            "total_duration": sum(p["duration"] for p in pages),
            "pubdate": meta["created"], "pages": pages}


def fetch_page_subtitle(cli, bvid, cid):
    """返回 (lan, body)。接口声明 need_login_subtitle 时抛 LoginRequired，不当作「无字幕」。"""
    d = cli.get_json(EP_PLAYER, {"bvid": bvid, "cid": cid}, wbi=True,
                     referer=f"https://www.bilibili.com/video/{bvid}")
    info = (d or {}).get("subtitle") or {}
    subs = info.get("subtitles") or []
    if not subs and (d or {}).get("need_login_subtitle"):
        raise LoginRequired(f"{bvid} cid={cid}: 字幕需登录后才能查询")
    if "subtitles" not in info:  # 连字幕列表这一项都没有，不能当作「确认无字幕」
        raise RuntimeError(f"{bvid} cid={cid}: 返回内容缺少字幕列表")
    pick = next((s for s in subs if s.get("lan") == "ai-zh"), None) or \
        next((s for s in subs if s.get("lan", "").startswith("zh")), None)
    if not pick:
        return None, None
    if not pick.get("subtitle_url"):  # 有字幕条目却没给地址：不能当作「确认无字幕」
        raise RuntimeError(f"{bvid} cid={cid}: 字幕条目缺少下载地址")
    url = pick["subtitle_url"]
    url = "https:" + url if url.startswith("//") else url
    cli.endpoints.add("aisubtitle.hdslb.com (subtitle_url)")
    body = parse_json(cli.get_raw(url), f"{bvid} cid={cid} 字幕文件").get("body")
    if not isinstance(body, list):  # 有字幕条目，内容却没有正文：是坏数据，不能当作「确认无字幕」
        raise RuntimeError(f"{bvid} cid={cid}: 字幕文件缺少正文")
    return pick["lan"], body


def pending_videos(out):
    """投稿清单已登记、subtitle_inventory.json 还没有的视频，即尚未抓取分P/字幕。"""
    base = out if os.path.exists(paths(out)["search"]) else ROOT
    have = {e["bvid"] for b in {base, out} for e in load_json(paths(b)["inventory"], [])}
    return [v for v in load_json(paths(base)["search"], {}).get("videos", []) if v["bvid"] not in have]


def recheck_videos(inv):
    """还有分P没有字幕的已登记视频：从未在登录状态查过的在前，其余按上次检查日期从早到晚。"""
    todo = []
    for e in inv:
        dates = [p.get("subtitle_checked_at", "") for p in e["pages"]
                 if not p["has_subtitle"] and not p.get("missing_at_source")]
        if dates:
            todo.append((min(dates), e["bvid"]))
    return [b for _, b in sorted(todo, key=lambda x: x[0])]


def fetch_entry(cli, args, bvid, meta, known):
    """抓一个 BV 的分P与字幕，返回 (inventory 条目, {文件名: 字幕内容})。
    只取数据不落盘：中途被拦截时，不会留下「字幕已写、登记未更新」的半成品。"""
    docs = {}
    v = fetch_video(cli, bvid, meta)
    for pg in v["pages"]:
        old = known.get((bvid, pg["cid"]), {})
        # has_audio/audio_file 等本脚本不产出的字段原样保留
        pg.update({k: val for k, val in old.items() if k not in pg and k != "missing_at_source"})
        if pg.get("has_subtitle"):  # 已归档：不重复请求，也不覆盖（甄选库引文按已归档的逐字稿校验）
            print(f"  {bvid} P{pg['page']} cid={pg['cid']} {pg['duration']}s 字幕已归档，跳过")
            continue
        try:
            lan, body = fetch_page_subtitle(cli, bvid, pg["cid"])
        except LoginRequired:
            if not args.dry_run:
                raise
            print(f"  {bvid} P{pg['page']} cid={pg['cid']} {pg['duration']}s 需登录，字幕状态未知")
            continue
        pg["subtitle_checked_at"] = _dt.date.today().isoformat()
        if body:
            fn = f"{bvid}_p{pg['page']}_{pg['cid']}.json"
            docs[fn] = {"bvid": bvid, "title": v["title"], "page": pg["page"], "part": pg["part"],
                        "cid": pg["cid"], "lan": lan,
                        "body": mask_items([{k: b.get(k) for k in ("from", "to", "sid", "location",
                                                                    "content", "music")} for b in body])}
            pg.update(has_subtitle=True, sub_type=lan, sub_file=fn, items_count=len(body),
                      total_chars=sum(len(b.get("content", "")) for b in body))
        else:
            pg["has_subtitle"] = False
        print(f"  {bvid} P{pg['page']} cid={pg['cid']} {pg['duration']}s "
              f"{'字幕 ' + lan + ' ' + str(pg['items_count']) + ' 条' if body else '确认无字幕（待 ASR）'}")
    # 补档/替换视频会让已登记的 cid 从 B 站消失：旧记录和已归档文件保留，只加标记
    now = {pg["cid"] for pg in v["pages"]}
    for (b, cid), old in known.items():
        if b == bvid and cid not in now:
            v["pages"].append(dict(old, missing_at_source=True))
            print(f"  [warn] {bvid} P{old['page']} cid={cid} 已从 B 站消失，保留原记录", file=sys.stderr)
    return v, docs


def same_entry(old, new):
    """除了复查日期，两份登记是否相同。第一次查过（原来没有日期）算变化：未检查变成了确认无字幕。"""
    def key(e):
        return dict(e, pages=[{k: bool(v) if k == "subtitle_checked_at" else v for k, v in p.items()}
                              for p in e["pages"]])
    return old is not None and key(old) == key(new)


def cmd_subtitles(cli, args):
    if not cli.is_login():
        if not args.dry_run:
            raise LoginRequired("当前未登录，拿不到 ai-zh 字幕；为避免把「需登录」误写成「无字幕」，已停止且未写任何文件")
        print("[warn] 当前未登录：只核对分P，字幕状态可能显示为「需登录」", file=sys.stderr)
    p = paths(args.out)
    listed = (load_json(p["search"], None) or load_json(paths(ROOT)["search"], {})).get("videos", [])
    bvids = list(args.bvids)
    if args.new:
        bvids += [v["bvid"] for v in pending_videos(args.out) if v["bvid"] not in bvids]
        print(f"待抓取 {len(bvids)} 个 BV（已登记、尚未抓取）")
    inv = load_json(p["inventory"], [])
    # 临时目录里还没有的 BV 沿用仓库里的登记
    have = {e["bvid"] for e in inv}
    archived = inv + [e for e in load_json(paths(ROOT)["inventory"], []) if e["bvid"] not in have]
    if args.recheck:
        bvids += [b for b in recheck_videos(archived) if b not in bvids]
        print(f"待补查 {len(bvids)} 个 BV（含没有字幕的分P）")
    # 分批补查时，复查日期就是「查到哪了」的记录，要写下来，否则每次都从同几个视频查起
    keep_dates = bool(args.recheck and args.limit and len(bvids) > args.limit)
    known = {(e["bvid"], pg["cid"]): pg for e in archived for pg in e["pages"]}
    # 顺序跟投稿清单（新→旧）一致，分批补抓时也不会乱；清单里没有的置前
    order = {v["bvid"]: i for i, v in enumerate(listed)}
    meta = {e["bvid"]: {"title": e["title"], "created": e["pubdate"]} for e in archived}
    meta.update({v["bvid"]: v for v in listed})
    written, result = {}, {"bvids": [], "unchanged": [], "videos": []}
    for i, bvid in enumerate(bvids):
        # 只数查询成功的：一直失败的视频（如已删除）排在前面时，不能占满名额、挡住后面的
        if args.limit and len(result["bvids"]) >= args.limit:
            print(f"已处理 {args.limit} 个 BV，余下 {len(bvids) - i} 个下次继续")
            break
        try:
            entry, docs = fetch_entry(cli, args, bvid, meta.get(bvid), known)
        except (RiskControl, LoginRequired) as e:
            if not result["bvids"]:
                raise
            result.update(stopped=str(e), not_fetched=bvids[i:],
                          exit_code=3 if isinstance(e, LoginRequired) else 2)
            print(f"[stop] 已停止，保留已抓完的 {len(result['bvids'])} 个 BV：{e}", file=sys.stderr)
            break
        except RuntimeError as e:  # 单个视频查询失败（已删除、不可见、网络错误）不影响其余视频
            result.setdefault("failed", []).append({"bvid": bvid, "error": str(e)})
            result["exit_code"] = 1
            print(f"  [warn] {bvid} 查询失败，跳过：{e}", file=sys.stderr)
            continue
        result["bvids"].append(bvid)
        result["videos"].append(entry)
        old = next((e for e in inv if e["bvid"] == bvid), None)
        if old == entry or (same_entry(old, entry) and not keep_dates):
            result["unchanged"].append(bvid)
            continue
        # 每抓完一个 BV 就落盘：先字幕文件，后 inventory；中断后重跑 --new 会重抓未登记的 BV，结果一致
        for fn, doc in docs.items():
            path = os.path.join(p["subs"], fn)
            written[path] = dump_json(path, doc, args.dry_run)
            masked = masked_count(doc["body"])
            if masked:  # 开着读弹幕的工具：「某某说」脚本认不出来，提交前要人工看
                result.setdefault("masked_viewer_names", []).append({"file": fn, "items": masked})
                print(f"  [注意] {fn}：{masked} 条字幕遮掉了观众昵称，提交前先人工看这个分P里的「某某说」")
        inv = sorted([entry] + [e for e in inv if e["bvid"] != bvid],
                     key=lambda e: order.get(e["bvid"], -1))
        written[p["inventory"]] = dump_json(p["inventory"], inv, args.dry_run)
    print(f"查询 {len(result['bvids'])} 个 BV：有变化 {len(result['bvids']) - len(result['unchanged'])} 个，"
          f"无变化 {len(result['unchanged'])} 个，失败 {len(result.get('failed', []))} 个")
    return result, written


# ---------------------------------------------------------------- check
def cmd_check(cli, args):
    """核对已登记视频的分P有没有增减或换顺序（只读，未登录可用）。"""
    inv = {e["bvid"]: e for e in load_json(paths(ROOT)["inventory"], [])}
    bvids = list(args.bvids) or list(inv)[:args.recent]
    changed, failed = [], []
    for bvid in bvids:
        try:
            now = {p["cid"]: p for p in cli.get_json(EP_PAGELIST, {"bvid": bvid}) or []}
            if not now:
                raise RuntimeError("分P列表为空")
        except RuntimeError as e:  # 已删除、不可见或网络错误：记下来，继续核对其余视频
            failed.append({"bvid": bvid, "error": str(e)})
            print(f"  {bvid} 查询失败：{e}")
            continue
        old = {p["cid"]: p for p in inv.get(bvid, {}).get("pages", []) if not p.get("missing_at_source")}
        added = [now[c] for c in now if c not in old]
        removed = [old[c] for c in old if c not in now]
        moved = [[old[c]["page"], now[c]["page"], c] for c in now if c in old and old[c]["page"] != now[c]["page"]]
        if added or removed or moved:
            changed.append({"bvid": bvid, "added": [[p["page"], p["cid"], p["duration"]] for p in added],
                            "removed": [[p["page"], p["cid"], p["duration"]] for p in removed], "moved": moved})
        print(f"  {bvid} 登记 {len(old)}P / 现有 {len(now)}P  新增 {len(added)}  消失 {len(removed)}  换顺序 {len(moved)}")
    print(f"核对 {len(bvids)} 个 BV；分P有变化 {len(changed)} 个；查询失败 {len(failed)} 个")
    return {"checked": bvids, "changed": changed, "failed": failed, "exit_code": 1 if failed else 0}, {}


# ---------------------------------------------------------------- main
def _rel_out(path):
    """仓库内写相对路径；仓库外只记 <external>，避免把本机路径写进记录。"""
    rel = os.path.relpath(path, ROOT)
    return "<external>" if rel.startswith("..") else rel.replace(os.sep, "/")


def write_manifest(args, cli, result, written, started):
    now = _dt.datetime.now().astimezone()
    rec = {"tool": "pipeline/fetch_bili.py", "command": args.cmd,
           "started_at": started.isoformat(timespec="seconds"),
           "finished_at": now.isoformat(timespec="seconds"),
           "args": {k: (_rel_out(v) if k == "out" else v)
                    for k, v in vars(args).items()},
           "logged_in": cli._login, "endpoints": sorted(cli.endpoints),
           "requests": cli.requests,
           "result": {k: v for k, v in result.items() if k != "videos"},
           "outputs": {os.path.relpath(k, args.out).replace(os.sep, "/"): v
                       for k, v in sorted(written.items())}}
    if args.dry_run or not written:  # 没有改动数据文件，就不留运行记录
        print(json.dumps(rec, ensure_ascii=False, indent=2))
        return
    path = os.path.join(args.out, "runs", f"{started:%Y%m%d}_fetch", "manifest.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # 同一天多次运行（list 之后再 subtitles）逐次追加，不覆盖前一次的记录
    doc = load_json(path, None) or {"date": f"{started:%Y-%m-%d}", "runs": []}
    doc["runs"].append(rec)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
    print(f"运行记录: {os.path.relpath(path, args.out)}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=ROOT, help="输出根目录（默认仓库根）")
    ap.add_argument("--dry-run", action="store_true", help="不写数据文件")
    ap.add_argument("--sleep", type=float, default=1.5, help="请求间隔秒数")
    sp = ap.add_subparsers(dest="cmd", required=True)
    pl = sp.add_parser("list", help="列出新增录播")
    pl.add_argument("--full", action="store_true", help="翻完全部分页（默认遇到已覆盖 BV 即停）")
    pl.add_argument("--write", action="store_true", help="把新增条目并入 all_search_videos.json")
    pr = sp.add_parser("register", help="凭已知的 BV 号或视频链接登记（不请求投稿列表，免登录）")
    pr.add_argument("videos", nargs="+", metavar="BV", help="BV 号或含 BV 号的视频链接")
    pr.add_argument("--title", help="人工核对过的视频标题；分P名里没有直播间号时必须给，一次只能登记一部")
    ps = sp.add_parser("subtitles", help="下载字幕并更新 subtitle_inventory.json")
    ps.add_argument("bvids", nargs="*")
    ps.add_argument("--new", action="store_true", help="处理 list --write 已登记、尚未抓取的 BV（不请求投稿列表）")
    ps.add_argument("--recheck", action="store_true", help="补查还有分P没有字幕的已登记视频，从未查过的在前")
    ps.add_argument("--limit", type=int, default=0, help="本次最多处理 N 个 BV（默认不限，查询失败的不计入），余下的下次继续")
    pc = sp.add_parser("check", help="核对已登记视频的分P增减和换顺序（只读，未登录可用）")
    pc.add_argument("bvids", nargs="*")
    pc.add_argument("--recent", type=int, default=10, help="未指定 BV 时核对最近 N 个（默认 10）")
    args = ap.parse_args(argv)
    args.out = os.path.abspath(args.out)
    if args.cmd == "subtitles" and not (args.bvids or args.new or args.recheck):
        ap.error("subtitles 需要 BV 号、--new 或 --recheck")
    if args.cmd == "register" and args.title and len(args.videos) > 1:
        ap.error("--title 一次只能用于一部录播")
    cli = Client(sleep=args.sleep)
    started = _dt.datetime.now().astimezone()
    try:
        result, written = {"list": cmd_list, "register": cmd_register, "subtitles": cmd_subtitles,
                           "check": cmd_check}[args.cmd](cli, args)
    except LoginRequired as e:
        print(f"[stop] {e}", file=sys.stderr)
        return 3
    except RiskControl as e:
        print(f"[stop] 触发风控，已停止：{e}\n  建议：隔较长时间再试一次，或加大 --sleep；登录状态下也可能被拦截，不要连续重试。",
              file=sys.stderr)
        return 2
    except RuntimeError as e:
        print(f"[error] {e}", file=sys.stderr)
        return 1
    write_manifest(args, cli, result, written, started)
    return result.get("exit_code", 0)


if __name__ == "__main__":
    sys.exit(main())
