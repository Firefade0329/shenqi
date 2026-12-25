# pipeline/

每日检查、每周补查和批次提炼的完整步骤见 [CLOUD_RUNBOOK.md](CLOUD_RUNBOOK.md)。

## fetch_bili.py：录播列表与官方字幕抓取

替代早期一次性交互抓取，产出与仓库已有文件逐字段一致：

| 产物 | 格式 |
|---|---|
| `all_search_videos.json` | `{total_count, keyword: "神奇", mid: 592610, videos: [...]}`，`videos` 为 `x/space/wbi/arc/search` 原始字段，新→旧 |
| `subtitles/{BV}_p{page}_{cid}.json` | `{bvid, title, page, part, cid, lan, body: [{from,to,sid,location,content,music}]}` |
| `subtitle_inventory.json` | `[{bvid,title,total_duration,pubdate,pages:[{page,cid,part,duration,has_subtitle[,subtitle_checked_at][,sub_type,sub_file,items_count,total_chars]}]}]`，新→旧 |

全部 `indent=2`、`ensure_ascii=False`、LF、无末尾换行，纯标准库。

```bash
export BILI_SESSDATA=...            # 只从环境变量读取，绝不写盘/打印
python pipeline/fetch_bili.py --dry-run list              # 报告新增 BV（只读）
python pipeline/fetch_bili.py list --write                # 并入 all_search_videos.json
python pipeline/fetch_bili.py subtitles --new             # 已登记、尚未抓取的 BV：字幕 + 更新 inventory
python pipeline/fetch_bili.py subtitles --new --limit 3   # 分批：本次最多 3 个 BV，余下的下次继续
python pipeline/fetch_bili.py subtitles --recheck --limit 5  # 补查还有分P没有字幕的旧录播，从未查过的在前
python pipeline/fetch_bili.py subtitles BV17rp16HECP      # 指定 BV
python pipeline/fetch_bili.py --out /tmp/x subtitles --new  # 写到临时目录做验证
python pipeline/fetch_bili.py check --recent 10           # 核对最近 10 个已登记视频的分P增减和换顺序（只读，免登录）
```

- **列表**：UP 主 Lapis___（mid 592610）是多位主播共用的录播号，按关键词「神奇」走 WBI 签名的 `arc/search`。
- **分P**：`x/player/pagelist`；标题和发布时间取自投稿清单，所以指定的 BV 须先由 `list --write` 登记。
- **字幕**：`x/player/wbi/v2`（ai-zh 需登录）。无字幕的分P记 `has_subtitle: false`，留待 ASR。
  未登录时该接口返回空列表并带 `need_login_subtitle: true`，这表示「需登录」，不是「无字幕」：`subtitles` 写入前先用 `nav` 的 `isLogin` 确认登录，未登录直接停止（退出码 3，不写文件）；`--dry-run` 只显示「字幕状态未知」。
- **字幕状态**：`has_subtitle: true` 为有字幕；`false` 且有 `subtitle_checked_at`（写下这条记录时在登录状态下查询的日期）为确认无字幕；`false` 且没有该字段为未检查。需要登录时整次运行停止，不改记录。各状态的数量由 `tools/stats.py` 写入文档。
- **分批与续跑**：`list --write` 先登记全部新增 BV；`subtitles --new` 处理「投稿清单里有、`subtitle_inventory.json` 里没有」的 BV，本身不请求投稿列表，列表被拦截时也能继续抓已登记的。中断或分批后重跑即可续上，不重复已抓取的视频。每抓完一个 BV 就写一次字幕文件和 inventory，中途被拦截不会留下半成品。单个视频查询失败（已删除、不可见、网络错误、返回内容不完整）记入 `failed` 并跳过，不占 `--limit` 的名额。inventory 顺序始终跟投稿清单一致。
- **只写有实质变化的**：新登记的视频、分P增减或换顺序、新字幕、未检查变成确认无字幕，才改数据文件。只有复查日期不同时不写（所以 `subtitle_checked_at` 不会因为空跑而更新）；唯一的例外是 `--recheck --limit N` 没查完全部时会写日期，因为下一批靠它接着查。没有改动数据文件的运行，运行记录只打印，不写入 `runs/`。
- **更新已登记视频**：按 `cid` 对照原记录。已归档字幕的分P直接跳过，不重复请求，也不覆盖：甄选库的引文按已归档的逐字稿校验。`has_audio`/`audio_file` 等本脚本不产出的字段原样保留。补档或替换视频导致已登记的 `cid` 从 B 站消失时，原记录和已归档文件保留，条目加 `missing_at_source: true`。
- **登录态**：以 `nav` 实测为准，`BILI_SESSDATA` 环境变量和由网络代理附加的 Cookie 都适用；Cookie 过期会被识别为未登录。
- **礼貌**：默认请求间隔 1.5s（`--sleep`），网络错误指数退避重试 3 次；任何接口返回风控码（-352/-799/HTTP 412、429 等，或只返回 `v_voucher`）都立即停止本次运行，不重试，也不换接口继续。登录状态下投稿列表也可能被拦截，隔较长时间再试。
- **退出码**：0 正常；1 有视频查询失败（其余照常处理）或程序出错；2 触发风控；3 需要登录。
- **运行记录**：改动了数据文件的运行写 `runs/<YYYYMMDD>_fetch/manifest.json`（时间、参数、端点、请求数、新增 BV、产物 sha256），同一天多次运行追加到 `runs` 数组；`--dry-run` 只打印。仓库外的 `--out` 记为 `<external>`。
- **回归测试**：`python -m unittest discover -s tests`，接口全部模拟，数据在临时目录，不联网也不需要登录，CI 每次都跑。改这个脚本或 `tools/progress.py` 时，先为要修的情形加一个会失败的测试。

## append_vod_expansion.py：录播扩展批次仅追加并入甄选层

完整的 `kb_curation_build.py` 依赖被 `.gitignore` 排除的本地缓存（`kb_trial/evidence.jsonl`、`kb_trial/docs.jsonl`、`kb_pilot_synth/**` 等），在新克隆上无法重放。2026-10-24 并入 vod_b1（169）/vod_b2（774）时**未跑完整重建**，改用本脚本对已提交的 `kb_trial/curated_high_quality.json` 做仅追加合并（1388 → 2331），既有条目逐字不变：

```bash
python pipeline/append_vod_expansion.py --check   # 只报告：每批追加数与复核失败数
python pipeline/append_vod_expansion.py           # 追加并写回（幂等：先剔除已有 vod_expansion:* 再重挂）
python tools/stats.py --write
python rag_pack/build_rag_pack.py
python tools/validate_release.py
```

- 加载与逐条复核走 `kb_curation_vod_loader.load_all_vod_expansions()`，与 `kb_curation_build.py` Phase-6 相同；只挂载 `status=approved` 的 `approved_manifest_*.json`，任一条复核失败即中止、不写盘。
- 新增条目写入 `evidence_review.status=supported`（置信上限 text-source-supported，`supports=vod_transcript_verbatim`），并在 `evidence_review_summary.vod_expansion_reverified` 单列计数；未运行 `kb_curation_evidence_apply.py`（其工单未入库）。
- 条目 id：`vod_expansion:{batch}:{stem}:{workorder_id}:{local_id}`（`local_id` 只在单个工单内唯一）。

## agent_extract.py：由 Claude 代理作答的抽取与原子化

代替外部 LLM 网关（`grok_client.py`），不需要 API 密钥。`chapter_extract_claims.py` 和 `atomize_claims.py` 的切窗、引文校验、去重、写盘照原样执行，只把调用模型的一步换成文件信箱：

```bash
python pipeline/agent_extract.py --stem <STEM> --model <实际作答的模型版本>
```

- 退出码 4：`knowledge_pilot/agent_llm/<STEM>/` 里有待回答的 `{id}.prompt.txt`，把 JSON 回答写成同名的 `{id}.answer.json` 后重跑同一条命令。每个分P问三轮：章节切分、逐窗抽取、逐卡拆分。
- 退出码 0：`knowledge_pilot/<STEM>.atoms.jsonl` 已写好，接 `enrich_atoms.py` 和 `kb_curation_vod_expansion.py export`。
- 提示的 id 由内容决定，中断后重跑不重复提问。用试运行批次 `trial_e2e1` 的回答重放，产出与原批次逐字节一致。
