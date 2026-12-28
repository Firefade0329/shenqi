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
python pipeline/fetch_bili.py register BV17rp16HECP       # 投稿列表被拦时，凭已知的 BV 号或视频链接登记
python pipeline/fetch_bili.py subtitles --new             # 已登记、尚未抓取的 BV：字幕 + 更新 inventory
python pipeline/fetch_bili.py subtitles --new --limit 3   # 分批：本次最多 3 个 BV，余下的下次继续
python pipeline/fetch_bili.py subtitles --recheck --limit 5  # 补查还有分P没有字幕的旧录播，从未查过的在前
python pipeline/fetch_bili.py subtitles BV17rp16HECP      # 指定 BV
python pipeline/fetch_bili.py --out /tmp/x subtitles --new  # 写到临时目录做验证
python pipeline/fetch_bili.py check --recent 10           # 核对最近 10 个已登记视频的分P增减和换顺序（只读，免登录）
```

- **列表**：UP 主 Lapis___（mid 592610）是多位主播共用的录播号，按关键词「神奇」走 WBI 签名的 `arc/search`。
- **按 BV 号登记**：`register` 只请求 `x/player/pagelist`，不需要投稿列表，也不需要登录。标题由分P名里的直播标题和日期拼成，发布时间取最早一个分P的上传时间，条目带 `registered_from: "pagelist"`，没有播放量之类的字段。
  - 分P名里要有直播间号 31229274，否则不登记；人工核对过是神奇的录播，用 `--title` 给出标题再登记。
  - 2026-12-26 核对：4 部已登记的录播，这样推出的发布时间和投稿列表最多差 1 秒；补登记的 11 部，标题和时长与 UP 主空间页全部一致。UP 主事后改过标题的，推出来的会和页面不同。
  - `list` 连续遇到 8 部已登记的就停，用 `register` 登记的不计入：手动登记可能漏掉中间某一部，投稿列表恢复后要能翻到它。
- **分P**：`x/player/pagelist`；标题和发布时间取自投稿清单，所以指定的 BV 须先由 `list --write` 或 `register` 登记。
- **字幕**：`x/player/wbi/v2`（ai-zh 需登录）。无字幕的分P记 `has_subtitle: false`，留待 ASR。
  未登录时该接口返回空列表并带 `need_login_subtitle: true`，这表示「需登录」，不是「无字幕」：`subtitles` 写入前先用 `nav` 的 `isLogin` 确认登录，未登录直接停止（退出码 3，不写文件）；`--dry-run` 只显示「字幕状态未知」。
- **观众昵称**：有的直播开着读弹幕的工具，AI 字幕会把「某某进入直播间」听写进来。落盘前由根目录的 `viewer_names.py` 把昵称逐字换成 ＊，字数和时间不变；`clean_transcripts.py` 会再遮一次，`tests/test_viewer_names.py` 检查仓库里有没有漏遮。
  - 遮到的分P和条数会打印，并记进运行记录的 `masked_viewer_names`。**条数大于 0 时，提交前先人工看这个分P里的「某某说」**：它没有固定格式，脚本认不出来，提交了就公开了。在 `subtitles/` 里把昵称逐字换成 ＊，再重跑 `clean_transcripts.py`。
  - 自动遮会连带遮掉紧挨着的主播短句（报帧数、指位置之类），拿现有的四个分P比，自动比人工多遮了 128 条。提炼时遇到大片 ＊，可以把这个分P重新抓取到临时目录（`--out`）对照。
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

- 写盘前重新应用 `kb_trial/curation/revisions/` 里的修订清单，所以重新生成的条目不会丢掉改正。

## apply_revisions.py：按清单修订旧卡片

旧卡片不直接手改：`append_vod_expansion.py` 每次都会从批次清单重新生成 `vod_expansion:*` 条目，手改的内容会丢。把改动写成 `kb_trial/curation/revisions/<日期>_<主题>.json`，再运行：

```bash
python pipeline/apply_revisions.py           # 应用并写回，可重复运行
python pipeline/apply_revisions.py --check   # 只检查甄选层是否与清单一致，CI 会跑
python tools/stats.py --write
python rag_pack/build_rag_pack.py
python tools/validate_release.py
```

- **清单里每张卡片写明**：改哪个字段、改之前和改之后的全文、原因（带 BV、分P 和时间）。格式见脚本开头的说明。
- **原有引文不动**。需要新依据时用 `add_quotes` 补成佐证引文：脚本核对它逐字出自标注的那一行；也可以引用库内另一张卡片已有的引文。佐证的日期取自库内同一场录播的卡片，还没有卡片时取视频登记表。
- **对不上就整体中止**：条目当前的文字和清单里的「改之前」不同，说明它被别的改动碰过，要先查清楚。
- **已合并的清单不再改动**。再次修订同一张卡片时新建一批，文件名排在后面，「改之前」写上一批改完的文字。
- **引文出自别人的视频**（主播在直播里播放的）时加 `attribution`：视频作者、名称，以及主播在同场的态度。字幕不区分说话人，这类内容不能算作主播的结论。
- **矛盾由项目负责人定了取舍后**加 `conflict`：两边的卡片都保留、都要写，一边 `adopted`，一边 `not_adopted`。没有定的矛盾不加，照旧并列呈现。
- **几张卡片说的是同一件事**时加 `duplicate`：只作标记，不合并、不删除。组里每张都要写，列出全部卡片和内容最全的一张；某张比它多说的内容写在 `extra`。
- **用户确认过的卡片**（`user_verified`）改了文字，就必须同时降为 `agent_verified`。
- 起草和复核由不同的代理完成，复核方只看改后的文字和原文。修订单独开 PR，逐条写明原因。
- 完整重跑 `kb_curation_build.py` 之后，也要再运行一次本脚本。

## agent_extract.py：由 Claude 代理作答的抽取与原子化

代替外部 LLM 网关（`grok_client.py`），不需要 API 密钥。`chapter_extract_claims.py` 和 `atomize_claims.py` 的切窗、引文校验、去重、写盘照原样执行，只把调用模型的一步换成文件信箱：

```bash
python pipeline/agent_extract.py --stem <STEM> --model <实际作答的模型版本>
```

- 退出码 4：`knowledge_pilot/agent_llm/<STEM>/` 里有待回答的 `{id}.prompt.txt`，把 JSON 回答写成同名的 `{id}.answer.json` 后重跑同一条命令。每个分P问三轮：章节切分、逐窗抽取、逐卡拆分。
- 退出码 0：`knowledge_pilot/<STEM>.atoms.jsonl` 已写好，接 `enrich_atoms.py` 和 `kb_curation_vod_expansion.py export`。
- 提示的 id 由内容决定，中断后重跑不重复提问。用试运行批次 `trial_e2e1` 的回答重放，产出与原批次逐字节一致。

## screen_similar_cards.py：筛出可能重复或矛盾的卡片

把谈同一件事的卡片放到一起，供模型判断是重复、部分重叠、矛盾还是无关。脚本只读，不改任何卡片，也不下判断。

```bash
python pipeline/screen_similar_cards.py batch <批次>          # 工单里的候选对库内，审读前跑
python pipeline/screen_similar_cards.py batch <批次> --kept   # 审读后保留的命题对库内，并入前跑
python pipeline/screen_similar_cards.py file cards.jsonl      # 任意新卡片，每行至少有 claim
python pipeline/screen_similar_cards.py library --level high  # 库内互查：只取字面很像的
python pipeline/screen_similar_cards.py library               # 库内互查：每张卡片都和最像的几张同组
python pipeline/screen_similar_cards.py eval                  # 重测漏检，约 10 秒
```

结果写到 `dist/similar_cards/`（不入库），`.md` 给模型读，`.json` 给脚本用。同样的输入得到同样的结果。

- **新卡片对库内**：每条新卡片列出最像的 12 张库内卡片和 3 条同批候选。批次已并入时，不会和自己比。
- **库内互查**：按主题分组，每组最多 30 张，按最高相似度排序，可以从上往下读到预算用完为止。

| 档位 | 组数 | 涉及卡片 | 约多少字 | 用途 |
|---|---|---|---|---|
| `high` | 214 | 604 / 2342 | 7 万 | 清理字面重复 |
| `full` | 538 | 2342 / 2342 | 48 万 | 找说法不同的重复和矛盾。相当于把全库按主题重排后通读一遍 |

**方法**：用命题、主体、条件里的单字、相邻两字、英文词和数字算 TF-IDF 余弦相似度（占七成），再加上短的一条被长的一条包含的程度（占三成）。

### 漏检实测（2026-12-25，库内 2331 至 2342 条）

新卡片对库内，相关的旧卡片有没有出现在列出的 12 张里：

| 测试数据 | 找到 |
|---|---|
| 历史上审核判为重复而剔除的卡片 | 69 / 72 |
| claude-sonnet-5-6 用自己的话重写的同义卡片 | 60 / 60 |
| claude-sonnet-5-6 用自己的话重写、结论相反的卡片 | 60 / 60 |
| 随机抽 36 张库内卡片，Claude 逐对判读出的相关卡片 | 47 / 52（重复 11 / 12，疑似矛盾 10 / 10，部分重叠 26 / 30） |

库内互查，判读为相关的两张卡片有没有分到同一组：

| 判读来源 | 档位 | 重复 | 疑似矛盾 | 部分重叠 |
|---|---|---|---|---|
| 从 36 张随机卡片出发 | `high` | 1 / 12 | 1 / 10 | 1 / 30 |
| 从 36 张随机卡片出发 | `full` | 11 / 12 | 9 / 10 | 23 / 30 |
| 按相似度分层抽取的 310 对 | `high` | 49 / 61 | 8 / 14 | 10 / 24 |
| 按相似度分层抽取的 310 对 | `full` | 61 / 61 | 13 / 14 | 24 / 24 |

- **`high` 不能用来排除矛盾**：说法不同的矛盾，它几乎都找不到。查矛盾用 `full`。
- **容易漏的情况**：换了一套术语（「攻击间隔转好」和「攻击冷却归零」）；短句对长卡片里的某一分句；候选用了「本次活动」这类指代。试运行候选 006/c01 有四张重复卡片，只有一张进了前 12 名，排在第 11。
- **误报**：`high` 抽查 98 对，57 对相关（重复 45、部分重叠 8、疑似矛盾 4），41 对无关。新卡片的 12 张里，平均 1 到 2 张相关。
- **脚本分不出重复和矛盾**：试过用否定词、数字和反义词标记矛盾，310 对里 14 对疑似矛盾命中 7 对，211 对无关的却命中 123 对，所以没有采用。
- **试过但没有改善、因此没有加入**：同义词归并、`glossary.json` 别名归并、中文数字转阿拉伯数字。

**这些数字的局限**：
- 判读由编写脚本的同一个 Claude 线程（claude-opus-5-6）完成，不是人工核对；只看了卡片文本，没有回看原文。「疑似矛盾」都还没有核实。
- 随机卡片的相关项，是从本脚本的前 12 名和一个语义向量方法的前 6 名里挑的。后者在本地计算（scikit-learn 1.10.0 的 TF-IDF 加 TruncatedSVD 降到 200 维，jieba 0.42.1 分词，用全部逐字稿和卡片训练），没有调用外部模型。两种方法都没找到的不在统计内，所以实际漏检会更高。
- 改写测试卡片由 claude-sonnet-5-6 子代理以中等思考强度完成，没有逐张核对改写是否准确。全部测试没有使用第三方模型网关。
- 每条列 12 张、`full` 档取前 3 名，这两个参数是参考上述数据定的，结果会略偏乐观。

测试数据在 `screen_similar_cards_eval.json`，不是知识库内容。其中故意写错的机制每条都标了 `"故意写错": true`，命题字段叫 `false_claim`。库内卡片大量增加或改动脚本后，用 `eval` 重测。
