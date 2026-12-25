# 云端日常维护手册

每日检查和每周补查的定时任务按本文件执行。项目说明与本文件不一致时，以项目说明为准。
全部步骤在云端的新克隆上可运行，只用标准库，不调用付费 API，不下载音视频。

## 通用规则

- 从最新的默认分支开工，推送到本次会话指定的分支，不直接改默认分支，不合并自己的 PR。
- 抓取命令退出码：`0` 正常；`1` 个别视频失败，其余照常；`2` 触发风控；`3` 需要登录。
  遇到 `2` 或 `3`，本次不再请求 B 站的任何接口，不重试，也不换接口、请求头或镜像；已抓到的部分照常提交。
- 投稿列表每次运行只请求一次。
- 开工前先看打开的 PR。只有同一个任务自己上一次的 PR 还没合并时才等：接着处理它，不开新批次。
- 不同任务的数据 PR 可以同时打开，但都会改甄选库、统计和语料包，后合并的会冲突。处理办法：先合入最新的默认分支；`subtitles/`、`runs/`、`workorders_*`、`tasks_*`、`reviews_*` 和各批清单保留双方的文件；其余冲突都在生成的文件里，先取默认分支的版本，再依次重跑 `pipeline/append_vod_expansion.py`、`tools/stats.py --write` 和 `rag_pack/build_rag_pack.py`，不手工改生成的文件。
- **先跑脚本，有新内容才动用模型。**抓取命令没有带来新字幕时，用 `git checkout -- . && git clean -fd runs` 丢掉运行记录，立即结束：不通读、不提炼、不开 PR、不发通知。
- 失败次数记在项目记忆 `topics/daily-check-log.md`，同一任务连续 3 次失败才通知 Harrison；退出码 `3`（登录失效）当次就通知。
- 模型：抽取和审读都用 Opus，审读用高思考强度。小模型写的初稿要先用已审核的卡片与 Opus 对比，达标后才能用于抽取；审读始终用 Opus。每批在运行记录里写明实际模型版本。

## 每日检查

1. **补抓已登记的新录播**（不需要投稿列表）：`python pipeline/fetch_bili.py --sleep 3 subtitles --new --limit 3`
2. **检查新投稿**（上一步没有被拦才做，只运行一次）：`python pipeline/fetch_bili.py --sleep 3 list --write`；有新增且第 1 步没有用满 3 部时，再运行一次第 1 步。
3. 运行 `python tools/progress.py --stage 待提炼 --since 2026-10-15`，列出新录播里还没提炼完的分 P。没有新登记的录播、没有新字幕，这里也是 0 个：结束。
4. **归档**：运行下面「归档」一节。
5. **提炼**第 3 步列出的分 P，一次一部录播，按「提炼与审读」执行。做不完的由下一次接着做。
6. **提交**：归档和提炼放在同一个 PR，分成两个提交，按「提交」执行。

每日检查只提炼 2026-10-15 以后发布的新录播。更早的历史积压由另外的任务分批处理，步骤同「提炼与审读」和「提交」。

## 每周补查

1. 分 P 增减：`python pipeline/fetch_bili.py --sleep 3 check --recent 30`。有增减的视频运行 `subtitles <BV>`。
2. 补发的字幕：`python pipeline/fetch_bili.py --sleep 3 subtitles --recheck`，不加 `--limit`，每次把还没有字幕的分 P 全部查一遍（2026 年 12 月底是 24 个，约 40 次请求）。
3. 没有新分 P，也没有新字幕：结束。只有检查日期变化也算没有新内容。
4. 有新内容时归档并提交，再按「提炼与审读」处理新字幕，一次一部。

## 归档

```bash
python clean_transcripts.py && python build_glossary.py
python tools/stats.py --write && python rag_pack/build_rag_pack.py
```

已归档的字幕、逐字稿不得改写：甄选库的引文按它们逐字校验。`git diff --stat` 里出现既有的字幕或逐字稿文件时，先停下查原因。

## 提炼与审读

批次名 `{日期}_{BV}`，例如 `20261226_BV1dVcbzFEdd`。抽取和审读必须由不同的上下文完成。

1. **抽取**，每个分 P：反复运行 `python pipeline/agent_extract.py --stem <STEM> --model <实际作答的模型版本>`，
   退出码 4 时回答它列出的提示，直到退出码 0。回答者只依据提示里的逐字稿，引文照抄，不补充自己的游戏知识。
   一个分 P 交给一个子代理，免得主线程塞满逐字稿。
2. `python enrich_atoms.py`，再运行一次 `python kb_curation_vod_expansion.py export --stems <STEM1>,<STEM2> --batch <批次>`，把本批全部分 P 一起列上：工单每次都从 001 编号，分开导出会互相覆盖。
3. **审读**，交给没参与抽取的 Opus 子代理，高思考强度，只给它 `kb_trial/curation/vod_expansion/PROMPT.md`、本批的 `workorders_*`、`tasks_*` 和逐字稿，不给抽取方的判断。它另外要做：
   - 查重：先按原文判完四道闸门，再看相似卡片列表。列表由 `python pipeline/screen_similar_cards.py batch <批次>` 生成（只读），在 `dist/similar_cards/`，每条候选列出最像的 12 张库内卡片。
     列表只用于判断重复和矛盾，不能当作候选成立的依据；它有漏检，拿不准时再用 `python kb_curated_search.py "<关键词>"` 换两三种说法查。已有相同结论的判 `reject`，理由写明重复的条目 id；能补强旧条目的新证据另开修订 PR。与已有结论矛盾的判 `pending`，写明双方 id 和出处，并交 Harrison 判断。
   - 判 `reject`：讲工具或软件用法的、转述弹幕或他人未验证说法的、官方节目原声（看鹰角、看前瞻等环节，字幕是节目旁白，不是主播本人）。
   - 条件、主体和命题里不留审读备注，备注写进理由或限制。
   - 主播带保留语气的话（「可以认为」「应该是」）不写成定论：命题只写原话确定的部分，保留的部分写进限制。
   - 证据不足、术语有歧义或数值对不上时判 `pending`，写明缺什么，不猜。
4. `python kb_curation_vod_expansion.py converge --batch <批次> --approve`，错误数必须为 0。它不写批准人，在 `approved_manifest_<批次>.json` 里手工补两个顶层字段：`"approved_by": "PR 独立审核线程（受仓库所有者 Firefade0329 委托，随 PR 合并生效）"` 和 `"approved_at": "<日期>"`。
5. `python pipeline/append_vod_expansion.py --check`，确认只追加；再去掉 `--check` 运行。
6. 写 `runs/{日期}_{BV}_llm/manifest.json`：批次、分 P、各环节实际模型版本、提示词哈希、候选数、保留数、重复数、冲突数。没有可保留的卡片也要写，并注明原因，这样 `tools/progress.py` 才会把它算作已完成。
7. 重新运行「归档」一节的第二行命令。

## 提交

1. 本地跑完 `.github/workflows/ci.yml` 的全部检查和 `python scripts/privacy_gate.py`（默认分支固定有 8 处已核实的命中，多出一处都不行）。
2. 推送并开 PR。描述写明：抓取结果、候选数和保留数、查重与冲突结果、各环节实际模型版本、已知限制、检查结果。
3. GitHub 上的检查通过后，把 PR 链接、最新提交号、类别和需要重点看的地方交给审核线程，之后不再推送，除非被退回。
