# 项目进度与交接

最近核对 **2026-12-10（Asia/Shanghai）**。流程规则见 [AGENTS.md](AGENTS.md)，细节和历史证据见 [文档索引](docs/README.md)。

## 已实现、已验证

| 范围 | 当前状态 | 证据 |
|---|---|---|
| 本地生产管线 | 采集、下载/显式派生、转录、英文分块、初译、双语编辑排时、SRT 导出和 ASS 烧录已实现。单资产编排提供 plan / run / resume / verify，真实 CNBC 已从空工作区经恢复跑通，九阶段同进程/新进程复用时为零昂贵调用、零阶段改写。 | [ADR-0008](docs/archive/decisions/0008-local-orchestration-and-integration-tests.md) · [NB-08 验收](docs/archive/tasks/NB-08-full-fresh-acceptance.md) |
| 全帧 PTS 扫描 | `ffprobe -show_frames` 取消 300 秒时限，使用实际帧时间戳继续排时与校验。模拟 301 秒扫描生成了边界文件并零次重新下载，重复运行复用证据。 | [ADR-0014](docs/archive/decisions/0014-pipeline-timeouts.md) · [NB-13 验收](docs/archive/tasks/NB-13-pipeline-timeouts.md) |
| CNBC 2020 融合与句界 | 按整句锚点选稿，移除按词数断句、fallback 发布门槛和日志 500 字符限制。两场复用原声学工件在独立位置完成重跑和对照。 | [ADR-0015](docs/archive/decisions/0015-cnbc-transcript-fusion-and-sentence-boundaries.md) · [NB-14 验收](docs/archive/tasks/NB-14-cnbc-fusion-sentence-replay.md) |
| CNBC 2020 带词时间融合 v3 | 两场复用 NB-14 声学输入并隔离回放，产出 15,492 和 20,404 个融合词。对比核验覆盖编码、数值等价、同窗 CTC、时间和来源。实际执行止于融合，复用回查零声学调用、零工件改写。 | [NB-15](docs/archive/tasks/NB-15-cnbc-timed-transcript-fusion.md) · [独立验收](output/cnbc-2020-adr0016-20261126/run-fusion-2/独立验收.md) |
| CNBC 2020 官网优先融合 | `run-fusion-3` 复用两场 `run-fusion-2` 冻结输入，仅运行融合。产出 15,512、20,414 个词及 189、168 处差异。时间、来源、输入保护和缓存复用通过。 | [NB-16](docs/archive/tasks/NB-16-cnbc-fusion-official-priority.md) · [前后审阅](output/cnbc-2020-adr0016-20261126/run-fusion-3/融合前后审阅.md) |
| CNBC 2020 融合标点句界 v3 | 按最终融合标点切句、两类 asr_only 同等资格、先分离编辑符号，停顿留 chunking；融合 v8 为 See's./And 发布真实独立词时间。两场 743 / 1,151 句，28 个反例与 4 个连续样例通过，首轮前缀误切修复。 | [ADR-0017](docs/archive/decisions/0017-sentence-boundary-evidence.md) · [NB-17](docs/archive/tasks/NB-17-fused-punctuation-sentence-boundaries.md) · [负责人验收](output/cnbc-2020-adr0017-20261128/run-accepted-2/负责人验收.md) |
| CNBC 2020 ASR 句尾补词标点 | 融合 v9 按双边词锚与有效句末去除五处提前句号。两场完整回放得到 740 / 1,149 句，其余断点、说话人、章节和逐词时序来源通过核对。 | [ADR-0019](docs/archive/decisions/0019-fusion-asr-sentence-tail-punctuation.md) · [NB-18](docs/archive/tasks/NB-18-fusion-sentence-tail-punctuation.md) |
| CNBC 章内说话人 | 采集、融合与源句保留显式和继承来源。两场分别补齐 321、449 个段落，全部句界位置和逐词时间锚经对照核验。用户确认长续段、短接话和插话三个片段。 | [ADR-0022](docs/archive/decisions/0022-cnbc-transcript-speaker-labels.md) · [NB-21](docs/archive/tasks/NB-21-cnbc-speaker-labels.md) |
| 英文分块 v9 | 两场固定 CNBC 输入组合产出 1674 / 2172 块。显式换人边界、超短块与局部重切、三处超时救援及 21 对相邻句合块通过工件复验。当轮短块合并保留 20 CPS 门槛。 | [ADR-0023](docs/archive/decisions/0023-chunking-speaker-change-guard.md) · [NB-23](docs/archive/tasks/NB-23-source-chunking-speaker-and-timing.md) |
| 音频说话人和短块停顿优先 | 已启用本地说话人分段，补齐两个资产的 6／2 个空姓名。短块超速合并要求实际 0–3 帧，停顿在 CPS 前比较。全长回归为 1674／2165 块。 | [ADR-0026](docs/archive/decisions/0026-acoustic-speakers-and-short-cue-pauses.md) · [NB-24](docs/archive/tasks/NB-24-diarization-and-short-cue-regression.md) |
| NB-12 固定样本迭代 | 当轮分块策略为 `english-typed-cue-dp.v8`（84 字符逻辑 cue，上屏布局由 rendering 负责）；comparison-v9 是实验编号。英文 165 块，真实初译和编辑后发布 166 cue 的唯一权威稿及 623 秒诊断样片；五阶段复用为零昂贵调用、零阶段改写。未重跑 ASR/词对齐。 | [ADR-0013](docs/archive/decisions/0013-typed-chunking-quality-and-regression.md) · [NB-12 最终验收](docs/archive/tasks/NB-12-chunking-quality-iteration.md#2026-11-15负责人目视范围与验收后doc-only收尾) |
| 面向用户的入口 | `src/cli/` 和 `src/webui/` 仍是脚手架，没有可用的 CLI 或评审 Web UI；不在当前实施队列。 | [CLI 指南](src/cli/AGENTS.md) · [Web UI 指南](src/webui/AGENTS.md) |

翻译配置默认使用 `codex-cli-chatgpt`；`openai-responses` 是显式备选，不自动回退。历史外发授权不自动延续。

## 未通过 / 未验证

- **整体字幕语义同步和出版质量未通过。** NB-12 已审读全部 97 句，但 c69「每天」比源文 `per day` 提前 4.042 秒；c66/c69「8 盎司装」有计量表述风险；c162 双破折号跨行是独立的布局问题。详见 [NB-12](docs/archive/tasks/NB-12-chunking-quality-iteration.md)。
- 样片仅供诊断复审。像素、字形、ASS 和媒体技术检查无错误；负责人只抽看 18 帧，未全片连续观看、未核听、未取得人工出版签字。音轨与原轨 packet hash 一致，不等于核听。
- 样片是本地忽略产物，不随 Git 分发：`output/orchestration-integration/NB12-20261113-frozen-source-v1/cnbc_2000_morning-ch6-7/video_中文字幕.mp4`。

## 当前队列与下一步

[ADR-0026](docs/archive/decisions/0026-acoustic-speakers-and-short-cue-pauses.md) 已实施。两场从实际 VAD 到 v10 分块的独立回归通过。片尾个例按用户意见搁置，听看质量另行复核。 [NB-24 验收](docs/archive/tasks/NB-24-diarization-and-short-cue-regression.md)

[ADR-0024 声学词边界](docs/archive/decisions/0024-acoustic-word-boundaries-across-pauses.md) 与 [ADR-0022 说话人标签](docs/archive/decisions/0022-cnbc-transcript-speaker-labels.md) 已验收归档。[ADR-0023 英文分块](docs/archive/decisions/0023-chunking-speaker-change-guard.md) 的技术实施与验收已收尾。实际显示、双语同屏量和相关片段核听仍待复核。 [NB-23 收尾与交接](docs/archive/tasks/NB-23-source-chunking-speaker-and-timing.md#负责人收尾与交接)

[ADR-0027 英文分块独立审阅问题集合](docs/decisions/0027-source-chunking-display-lead.md) 以 `5a7891a` 的两场 v10 工件为基线，保留 34 个代表例、版本归因、保好样例和讨论结论。固定短语暂缓，已确认的改动按各自 ADR 跟进。

2026-12-02，复现两场 v10 的 1,674／2,165 块并核对全部 49 个跨源句合块。用户确认跨句提前量作为观察数据。句内标点长停顿已按 [ADR-0028](docs/archive/decisions/0028-final-punctuation-pause-split.md) 实施，空档至少 1.5 秒，两边基础窗各至少 2 秒。v11 冻结回放为 1,675／2,165 块，仅新增 Part 1 `s516` 切点，原切点和告警保持。完整离线 **3154 通过、1 跳过、6 排除**。实际听看待复核。 [NB-25 验收](docs/archive/tasks/NB-25-final-punctuation-pause-split.md#负责人验收)

2026-12-02，[ADR-0029 跨词域名的最小硬保护](docs/archive/decisions/0029-split-domain-protection.md) 已实施。v12 只移动 Part 1 `s675` 的一处切点，域名两词同块。两场仍为 1,675／2,165 块、739／1,343 条告警，保留 ADR-0028 的长停顿切点。完整离线 **3169 通过、1 跳过、6 排除**。实际听看待复核。 [NB-26 验收](docs/archive/tasks/NB-26-split-domain-protection.md#负责人验收)

2026-12-09，[ADR-0030 末端短块救援](docs/archive/decisions/0030-final-short-cue-rescue.md) 与 [ADR-0031 相邻数字量级保护](docs/archive/decisions/0031-adjacent-number-magnitude-protection.md) 已实施归档。v14 使用同一上游证据重跑两场，分别生成 1,675／2,159 块。Part 1 仅移动 `s576` 的金额切点，Part 2 仅合并指定六处、超短 40 → 34。两场正式复用零写，全部预算和告警按实测 PTS 复算一致。原声与双语画面待复核。 [NB-27](docs/archive/tasks/NB-27-final-short-cue-rescue.md) · [NB-28](docs/archive/tasks/NB-28-adjacent-number-magnitude-protection.md)

2026-12-10，[ADR-0034 双语后处理按条件局部审校与受限修订重构](docs/archive/decisions/0034-conditional-bilingual-postprocessing-judge-refiner.md) 已实施归档（默认关闭「精致校对」开关，落地 T1–T8 最小权限触发矩阵、Judge 1 次与 Refiner 最多 3 次分离、路径 B 不退化护栏、`adjust_boundary` 整句放权、同步 v15 `merge_allowed` 及 T8 `omitted_cues` 显式省略溯源），完成阶段一全量离线/两场干跑及阶段二 v15 Part 1 切片 `r2` 真实后处理验收；全片长篇实跑、成片烧录与原声核听仍待后续确认。另保留 [ADR-0033 初译口语表达与中文风格规范](docs/decisions/0033-initial-translation-spoken-style-guidelines.md) 讨论稿与 P2「精致校对」开关 TODO。

2026-12-09，用户接受 [ADR-0032 带标点弱依附降档与状语从句优先级修正](docs/decisions/0032-punctuation-soft-attachment-and-adverbial-priority.md)（非主语内嵌逗号定语从句树层判定、带标点 `attachment.adverbial` 降档至纯标点与无标点普通词间之间、以及 `clause.adverbial` 与 `predicate.complement` 冲突修正，含必交自包含回归测试清单）。以 v14 为基线的内存预演为 1,674／2,158 块（22／20 处变化），零新增闪现/短块/超时。实施待授权。

2026-12-03，用户核听 Part 2 `s575` 的笑声打断与重说，以及 `s706–s707` 的 `it` 后长停顿，接受以现有词时间继续，搁置这类疑点。 [两段原声与核听结论](docs/decisions/0027-source-chunking-display-lead.md#2026-12-03-词时间核听)

2026-12-01，用户确认[相邻完整句合块](docs/archive/decisions/0023-chunking-speaker-change-guard.md#相邻完整句合块)。冻结对照按不限句首的方案从 23 对候选合并 21 对，其中 16 对原有一空帧、5 对原有零空帧，另两对因共享原块跳过。Part 2 `s9–s10` 合块为 80 字符、5.363 秒、14.92 CPS。生产组合复现全部 21 对。 [试跑结果](output/adr0023-complete-sentence-study-20261201-LKJ9A5/results.json)

ADR-0017 已完成并归档。当前回归基线位于 `output/cnbc-2020-adr0017-20261128/run-accepted-2`，融合身份 `monotonic-local-dp.v8`，词数 15,504 / 20,400；句界身份 `sentence-boundary.v3`，句数 743 / 1,151。v8 保留用户确认的 v7 选稿裁决，仅将 E11 的跨句组合拆成有真实逐词时间的两个词条。原 v7 基线及全部旧产物保留。[实际输入与输出](output/cnbc-2020-adr0017-20261128/run-accepted-2/replay_receipt.json)

ADR-0019 至 ADR-0021 已验收归档，目前没有活跃实施任务。最新融合和句界工件位于 `output/cnbc-2020-adr0021-20261129/run-accepted-2`，Part 1 为 740 句，Part 2 为 1,147 句。`around?` 和 `yet?` 均并回各自问句，`No,` 的排除记录完整。Part 2 `required capital`、`yet?` 和 `around?` 的文本回归通过，未新增核听。 [ADR-0021](docs/archive/decisions/0021-fusion-question-tail-excluded-prefix.md) · [实际回放](output/cnbc-2020-adr0021-20261129/run-accepted-2/replay_receipt.json)

负责人已逐项审查新增30个、取消7个断点：28个为ADR反例，另2个为可靠换人；7个取消点均为融合正文无句末时由官网补出的断点，按用户确认契约取消。所有既有有效融合句末断点保留，域名、姓名、章节、20ms句号、but Our连续、Greg接话及4个ASR-only回答前缀保住。典型例子已进入自包含离线测试。未核听全片，技术通过不扩展为整条管线出版质量通过。

既有融合留出样例及长达3.458秒的 `The—` 词区间仍待内容复核，不自动排入开发；不继续推进用户明确忽略的 Cass/Kass 取词问题。[ADR-0018](docs/archive/decisions/0018-cnbc-fusion-official-priority.md) · [NB-16](docs/archive/tasks/NB-16-cnbc-fusion-official-priority.md)。

NB-12 本轮技术交付已收尾，质量问题仍开放，未自动排入开发。用户复审 NB-12 诊断片时优先确认 c69 的跨屏错位和实际听看结果；要继续修正时，先确认范围与验收标准，再建新 ADR / 任务。当前不重跑昂贵阶段、不改权威稿或重置额度。

### TODO

- [ ] **[P2] 双语后处理新增「精致校对」功能开关（暂不实施，预留架构扩展位）。**
  - 默认关闭：后处理仅按程序条件局部触发（阅读/时长硬残余、显性线索与候选犹豫起头省略等），采用 Judge（评审）→ Refiner（修订）分层，在严格护栏下做受约束改写，不做无差别全量重译。
  - 开启时（P2 远期能力）：对全量句子开启，赋予大模型更高权限，涵盖纯语义与语用审校、译文润色及更充分的受控重切能力。
  - 架构与契约要求：本次后处理重构在范围规划（Scope Planner）与策略身份（manifest `identity`）上预留该开关扩展位，确保开关开/关两套产物身份隔离、不互相误复用。

- [x] **翻译后处理支持省略犹豫起头的双语 cue。** 已随 [ADR-0034](docs/archive/decisions/0034-conditional-bilingual-postprocessing-judge-refiner.md) 在后处理管线落地（T8 触发判定、`omitted_cues` 显式省略溯源、全源词守恒与三份 SRT 剔除投影，并在 v15 Part 1 切片真实试跑验证 `k1093 / k34` 省略与 `So` 因果对照测试）；其余 Part 1 全量章节实跑与原声核听留待全片复核。 [分块基线](output/cnbc-2020-chunking-20261129-n5eizpb7/cnbc_2020_part1/source_chunks.json) · [初译契约](docs/archive/decisions/0011-contextual-chunk-translation.md) · [旧双语后处理契约](docs/archive/decisions/0012-bilingual-translation-postprocessing.md)

- [x] **音频说话人分段。** 已在两场真实 CNBC 产物运行本地模型，保留官网姓名优先和未知回退。 [NB-24](docs/archive/tasks/NB-24-diarization-and-short-cue-regression.md)

## 最近验证

- 2026-12-10：ADR-0034 阶段一完整离线技术验收通过：**3380 passed, 1 skipped, 6 deselected**（含 `adjust_boundary` 对目标块所属完整源句放权修正、7 类离线回归、三份 SRT 显式省略投影与源词守恒、账本恢复、旧版隔离及零写复用；`src/` AST 跨层导入零违规、`git diff --check` 干净）。 [翻译模块契约](src/translation/AGENTS.md) · [归档 ADR-0034](docs/archive/decisions/0034-conditional-bilingual-postprocessing-judge-refiner.md)
- 2026-12-10：ADR-0034 阶段一 Scope Planner 冻结干跑为 **0 次外部调用**：v15 两场（占位中文仅测源侧 T1–T3/T8）触发 `10／12` 窗、直接命中 `10／12` 块（Part 1 四例 T8 全命中，Part 2 `T8=0` 且 5 处 `_allow_short_lead` 全部通过 `merge_allowed`）；11.17 冻结初译触发 `52／76` 窗、直接命中 `56／78` 块（3.36%／3.56%），窗外块 `1,514／1,988`（90.93%／90.82%）零改动。阶段二 v15 Part 1 三章节切片（`sec18 + sec19 + sec26`，63 句 / 131 块）真实试跑 `r2` 复用初译（0 次新初译调用），后处理仅 3 次调用（2 Judge + 1 Refiner）、0 回退：`win1`（`k34` `So`）直接省略并入 `omitted_cues` 且从三份 SRT 剔除，`win2`（`s57`）1 次重切为 4 块、句内 `<834 ms` 残块 `1 → 0`，同/新进程复用零调用零写文件；未核听原声与出版签字。 [阶段二 r2 证据](output/adr0034-stage2-v15-slice-20261210-r2/stage2_r2_summary.json)
- 2026-12-09：NB-27／NB-28 完整离线 **3220 通过、1 跳过、6 排除**。v12 两场工件逐字节复现，分别启用两项改动及正式组合发布，分组变化仅在两份 ADR 指定的七处。共保护 63 对相邻数字量级，净增 17 个禁切位置。 [冻结对照](output/adr0030-0031-acceptance-20261209-8nwwsz/comparison.json) · [完整离线日志](output/adr0030-0031-acceptance-20261209-8nwwsz/pytest.txt)
- 2026-12-02：NB-24 完整离线 **3132 通过、1 跳过、6 排除**。两场真实 VAD、ASR、强制对齐、官网融合、说话人分段、句界和英文分块成功。实际新进程复用零调用、零改写。 [独立回归](output/nb24-20261202-fresh-regression/unified-window64/)
- 2026-12-01：NB-23 负责人完整离线 **3099 通过、1 跳过、6 排除**。两场固定切句工件通过源词、实际 PTS、硬保护、告警、预算和复用核验。历史 25 个句内超短样例复现三条正例和两条复核切法，其余 20 例保留。 [分块验收与回放链接](docs/archive/tasks/NB-23-source-chunking-speaker-and-timing.md)
- 2026-12-01：用户认可长句超时救援的三例切法，已并入 ADR-0023。冻结对照的 Part 1 `s123`、`s164`、`s230` 分为 13、11、3 块，唯一超时块分别为 7.611、9.362、8.447 秒。`s164` 把 `and if we go` 带入长块，`s230` 保住定语从句并报告一处帧间隔不足。冻结对照排除指定两例后，其余 3,840 块除位置编号外逐字段一致，十三项合成检查通过。用已验收组合切句工件复算的三例逐块一致。 [ADR-0023 超时救援验收](docs/archive/decisions/0023-chunking-speaker-change-guard.md#超时救援验收) · [两场冻结复验](output/cnbc-2020-overlong-study-20261201/nearby-boundaries/verification.json)
- 2026-12-01：Part 2 `s439` 的 `right.` 原占 8.122 秒，其中 7.942 秒落在句号状态。用户核听确认 `All right` 出现在笑声之后，紧接提问。两种本地 CTC 模型的短窗重算将 `right` 定位到 00:51:25.2 附近。正式声学词界验收见 NB-22。 [ADR-0024 局部重对齐](docs/archive/decisions/0024-acoustic-word-boundaries-across-pauses.md#词放错位置时的局部重对齐候选) · [NB-22 验收](docs/archive/tasks/NB-22-acoustic-word-boundaries.md#验收记录)
- 2026-12-01：在隔离目录用原 ASR 窗口和同一模型复现 Part 1 `s670` 的 40 个词时间。候选只缩短 `years.`，第 5 块由 8.167 秒变为 0.935 秒。源码和冻结工件未改写，词尾待核听。 [单句对照](output/s670-alignment-20261201-1lIxc7/word-comparison.md)
- 2026-12-01：复用 CNBC 2020 两场的库存音频及固定模型，离线重放 10 个 ASR 片段。Part 1 `s670` 的 `years.` 将 7,447 ms 的停顿计入词尾，另有无标点的 `the` 等相似样本。该诊断提供了结合 CTC 字符证据与 VAD 定界的依据。 [ADR-0024](docs/archive/decisions/0024-acoustic-word-boundaries-across-pauses.md)
- 2026-11-29：NB-20 完整离线 **3040 passed / 1 skipped / 6 deselected**。使用已保存声学证据完整回放两场，较 v10 只移除 `subsidiaries` 后的断点，保留 `I think…` 的回答分界。缓存复用零新查询和阶段改写。 [验收记录](docs/archive/tasks/NB-20-question-tail-excluded-prefix.md)
- 2026-11-29：NB-19 负责人完整离线 **3030 passed / 1 skipped / 6 deselected**。两场按保存声学返回重新发布融合并完整恢复句界。对比 v9 只消除 `support` 后的断点，保留问答分界。同进程、新进程复用零新查询和零阶段改写。 [验收](docs/archive/tasks/NB-19-fusion-question-tail-punctuation.md)
- 2026-11-29：NB-18 负责人完整离线 **3021 passed / 1 skipped / 6 deselected**。两场用已存声学返回从融合服务重新发布，完整重跑句界恢复，逐项核对只移除五个目标断点。原工件指纹和公开 DTO 通过；同进程、新进程复用零新查询和阶段工件改写。 [回放回执](output/cnbc-2020-adr0019-20261129/run-accepted-2/replay_receipt.json) · [新进程复用回执](output/cnbc-2020-adr0019-20261129/run-accepted-2/new_process_reuse_receipt.json)
- 2026-11-29：复用 `run-accepted-2` 两场逐字节一致的 `source_alignment.json`，以 `english-typed-cue-dp.v8` 在新目录离线生成 1,654 / 2,191 个英文块，752 / 1,402 条告警。正式清单及告警报告复验通过，原始工件哈希、mtime 和 inode 核对一致。转录完成回执由六份已验证缓存补齐，复用清单记录的 64 词融合窗口，零音频提取、ASR、词对齐、融合评分、句界检测或联网调用。完整离线 **3010 passed / 1 skipped / 6 deselected**。本轮语义审阅仅覆盖代表例的文字、词时间和帧间隔。5 个超时长块中，3 个含单个超过 7 秒的词，另 2 个被超过 7 秒的句法保护跨度锁住。 [运行回执](output/cnbc-2020-chunking-20261129-n5eizpb7/run_receipt.json) · [Part 1 告警](output/cnbc-2020-chunking-20261129-n5eizpb7/cnbc_2020_part1/source_chunking_report.json) · [Part 2 告警](output/cnbc-2020-chunking-20261129-n5eizpb7/cnbc_2020_part2/source_chunking_report.json)
- 2026-11-28：NB-17 负责人完整离线 **3010 passed / 1 skipped / 6 deselected**；第二轮两场实际回放32/32逐例通过。独立复核所有有效融合句末、来源身份、完整覆盖及原输入指纹；同进程/新进程复用零新评分与改写，回放零模型调用。首轮未知回答前缀误切已退回子agent修正并新增回归。[最终验收](output/cnbc-2020-adr0017-20261128/run-accepted-2/负责人验收.md)
- 2026-11-28：仅修订 ADR-0017 的融合标点权威性、例子及验收条件，撤销按官网补切逗号和按官网续说合并融合句号的要求；文档一致性与链接核验通过。未改生产或测试代码，未重跑模型、句界或完整离线套件。
- 2026-11-27：实际发布 v7 融合及当前句界，两场公共 DTO、词时间和来源保持、原工件指纹、融合与句界缓存零改写复用通过。复用记录评分并补算一个本地 CTC 窗口，无新 ASR、全片对齐或联网下载；未核听全片，本轮未修改生产或测试代码。[回执](output/cnbc-2020-adr0017-20261127/run-boundaries-v7-3/replay_receipt.json)
- 2026-11-27：固定 `run-fusion-3` 实际 v6 融合词对照两版句界。提交版两场因 fallback 门槛失败，工作树版成功发布 734 / 1,137 句并零改写复用。负责人独立复核输入和结果来源、词时间及 DTO，全离线 **2956 passed / 1 skipped / 6 deselected**。[审查与回执](output/cnbc-2020-adr0017-20261127/run-boundaries-1/审查结论.md)
- 2026-11-27：融合提交候选的完整离线套件 **2954 passed / 1 skipped / 6 deselected**。隔离验证覆盖实际问题回归、融合 v3 来源接线及冻结金额的内存重放。[NB-16 提交前整理](docs/archive/tasks/NB-16-cnbc-fusion-official-priority.md#合并前整理与回归)
- 2026-11-27：NB-16 金额修复完整离线套件 **2953 passed / 1 skipped / 6 deselected**，定向验证 **125 passed**。用两场冻结输入和保存的声学返回在内存验证三处定稿，覆盖来源、时间、复用及原工件指纹。[验证结果](docs/archive/tasks/NB-16-cnbc-fusion-official-priority.md#2026-11-27-完整金额定稿修复)
- 2026-11-26：NB-16 完整离线套件 **2948 passed / 1 skipped / 6 deselected**。两场 `run-fusion-3` 各通过 45 项独立工件检查，确认全部 357 处差异对应实际发布词。原输入和旧融合指纹一致，融合复用零声学调用、零改写。[前后审阅](output/cnbc-2020-adr0016-20261126/run-fusion-3/融合前后审阅.md)
- 2026-11-26：NB-15 修订版完整离线套件 **2924 passed / 1 skipped / 6 deselected**。两场最终回放各通过 33 项独立工件检查，分别有 148、196 处正文、时序或 ASR 映射变化。原声学文件、基线章节和旧融合哈希复核一致。[最终独立验收](output/cnbc-2020-adr0016-20261126/run-fusion-2/独立验收.md)
- 2026-11-26：NB-15 编码修复完整离线套件 **2892 passed / 1 skipped / 6 deselected**。两场库存正文的清洗幂等，Part1 `didn’t` 匹配 `aw1450` 并复用原时间。原输入和旧融合哈希与 NB-14 回执一致。[NB-15](docs/archive/tasks/NB-15-cnbc-timed-transcript-fusion.md)
- 2026-11-26：Part1 `lethal / many` 允许共有词移动时，`many` 的词平均分更高。固定窗口及四个切点微调窗口的整段 CTC 均支持 `lethal`，与用户核听倾向一致。原工件未改写。[同窗诊断](docs/archive/decisions/0016-cnbc-timed-transcript-fusion.md#lethal--many-同窗诊断)
- 2026-11-25：NB-14 完整离线套件 **2891 passed / 1 skipped / 6 deselected**。实际 Part1、Part2 完成隔离重跑，独立工件回归 35 项通过。审阅正文含词级时间待核内容，重跑结果未重新核听。
- 2026-11-24：修复范围收窄到全帧 PTS 扫描后，离线套件 **2874 passed / 1 skipped / 6 deselected**。真实长片未重跑。
- 2026-11-23：文档整理后离线套件 **2873 passed / 1 skipped / 6 deselected**（排除 live）。未重新生成或核听样片。
- 2026-11-15：NB-12 最终验收记录为 **2873 passed / 7 skipped**；真实取证范围和已知限制见归档。此结果不代表字幕质量通过。

维护方式参考 Anthropic 的 [Effective harnesses for long-running agents](https://www.anthropic.com/research/effective-harnesses-for-long-running-agents)：原文用 `claude-progress.txt` 配合 Git 历史跨会话交接；本仓库采用工具无关的 Markdown 文件 `PROGRESS.md`。只留最近核对日期、已验证结果及其证据、未完成或被阻塞的事项和明确下一步；完整决策与实验过程留在 ADR、任务、归档和 Git。
