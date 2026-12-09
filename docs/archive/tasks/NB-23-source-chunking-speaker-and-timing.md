# NB-23 英文分块的换人、短块、超时及相邻完整句

2026-12-01（Asia/Shanghai）。实施依据为已接受的 [ADR-0023](../decisions/0023-chunking-speaker-change-guard.md)。前置 ADR-0022 与 ADR-0024 已实施，两场组合切句工件以 ADR-0023 固定的 SHA-256 为准。

1. 实现子 agent 先落实换人守卫，再加入短块救援及局部重切。覆盖未知姓名、显式换人位置、章内同人起头、双超短及历史 25 例。CPS 放宽先单独回放，按 ADR 的无劣化标准决定是否保留。
2. 同一实现子 agent 在短块之后接入严格切分失败时的超时救援、相邻完整句合块，并更新策略身份。单项复验三条超时样例、13 条合成边界、21 对冻结合块及其外邻块。
3. 回放子 agent 使用独立目录保存基线、逐项与组合产物及逐块变化。负责人审核 diff、直接核对产物和已通过的边界，运行 `.venv/bin/python -m pytest tests/ -q -m "not live"`，逐项记录技术结果与听看范围。

实现范围为 `src/srt_processing/`、`tests/srt_processing/` 及必要的源分块集成测试。保持公开工件结构、源词时间、上游代码、下游翻译和渲染。回放复用冻结对齐、实际 PTS 和本地已准备的句法证据。实验与审阅产物放入新 `output/` 目录。保留既有工件，真实联网、外发、模型下载与渲染需按 ADR-0008 核对本轮阶段授权。

## 前置依赖和 CPS 对照

- 本轮起点为 `f2ea7a3`。ADR-0022 与 ADR-0024 已在该分支实现，固定的两份切句文件通过 ADR 的 SHA-256 核对。额外复验 ADR-0024 最后两处词尾修正的工件。完整离线基线为 3061 通过、1 跳过、6 排除。
- 用冻结句法与实际 PTS 逐字段复现 v8 两场 1656 / 2190 块。只加换人守卫时，两个块数均保持。Part 2 `s144` 的 Buffett 点名单独成块，Greg 在 `s145` 和 `s146` 的两声 `Yeah.` 分别保留。
- 单开 CPS 放宽共改变 11 个窗口，得到 1655 / 2183 块。Part 2 `s45–s46` 合为 1101 ms、40 字符、36.331 CPS，最大可借时间为 0 ms。`s622–s623` 最高基础 CPS 从 26.694 升至 26.794。`s1144–s1147` 原为 5849 ms、7.865 CPS 的一块，放宽后以一帧间隔切为两块，末块仅 921 ms、36.916 CPS，用足 500 ms 预算仍为 23.927 CPS。逐项结果见 [Part 1](../../../output/adr0023-acceptance-20261201-NB23/bound-initial-part1/review.md) 和 [Part 2](../../../output/adr0023-acceptance-20261201-NB23/bound-initial-part2/review.md)。
- 修正对照按同一 PTS 最大可借预算，逐次放行局部最高 CPS 下降或达 20 的合并。两场结果逐字节等同于直接放宽，仍有上述结尾退化。生产沿用 20 CPS 合并门槛。 [修正 Part 1](../../../output/adr0023-acceptance-20261201-NB23/bound-repair-part1/comparison.json) · [修正 Part 2](../../../output/adr0023-acceptance-20261201-NB23/bound-repair-part2/comparison.json)

## 历史样例验收

- 冻结两场复现第一轮 25 个句内超短残块。只开局部重切时，Part 2 `s492` 在 `know | whether` 处以 821 ms 气口形成 1246 / 4524 ms，620 ms 的备选先淘汰。`s511` 在 `money | advising` 处以 1341 ms 气口形成 1081 / 4624 ms，`advising` 的宾语保持完整。`s707` 在 `nothing | that` 处以 960 ms 气口形成 3661 / 2401 ms，右块基础 23.740 CPS，估算用足预算 23.303 CPS，后续 `I can tell` 保留起点。
- 两条可选复核样例采用局部重切。Part 1 `s174` 从 `move on | to` 改为 `sort | that`，延迟 1381 ms 后进入 840 ms、25 CPS 的尾块，500 ms 只读预算使估算降至 15.67 CPS。Part 2 `s259` 在 `some | that` 的 840 ms 气口切开，`well before` 与其谓语留在同一块，`some` 继续指代上下文讨论的企业。其余 20 例保留原切点。实际显示读速仍待画面复核。
- 历史 Part 2 `s256–s257` 合为 Greg 的 `Exactly. Yeah.`，基础窗 820 ms，保留最短时长告警。Buffett 随后的 `Yeah.` 单独成块。两处短起头 `s896–s897` 和 `s967–s968` 分别得到 3361 ms / 16.959 CPS、3883 ms / 17.512 CPS。Greg 最早的两声 `Yeah.` 都有各自的块。
- 历史 Part 2 `s258` 的短起头候选使高影响事件增加一个。仅用 `s259` 自身起点评估原 `that | well before` 切点时，额外的高影响事件消失，超短数减少一个。`Yeah.` 的衔接仍待核听，生产保留独立 `Yeah.`。 [定向评分](../../../output/adr0023-acceptance-20261201-NB23/targeted-scores.json)
- 单开超时救援，历史 Part 1 `s123`、`s164`、`s230` 的 13 / 11 / 3 块与已认可的逐块正文、时间、预算和告警一致。唯一超时块分别为 7611、9362、8447 ms，保留 `given | to` 的一帧告警。 [历史 Part 1](../../../output/adr0023-acceptance-20261201-NB23/historical-production-part1/comparison.json) · [历史 Part 2](../../../output/adr0023-acceptance-20261201-NB23/historical-production-part2/comparison.json)

## 固定两场组合验收

| 变体 | CNBC 2020 Part 1 | CNBC 2020 Part 2 |
|---|---:|---:|
| 换人守卫基线 | 1656 | 2190 |
| 仅双超短合块 | 1656 | 2189 |
| 仅短起头合块 | 1656 | 2188 |
| 仅句内局部重切 | 1656 | 2190 |
| 仅超时救援 | 1680 | 2190 |
| 仅相邻完整句合块 | 1650 | 2175 |
| 生产组合 | 1674 | 2172 |

- 单开相邻完整句合块逐对复现 23 个候选和 21 个结果，其中 5 对原有零个空帧、16 对原有一个空帧。两场未参与的 1644 / 2160 块除顺延编号外逐字段一致。组合仍复现全部 21 对，保住 Part 1 `s199–s200`、`s632–s633` 和 Part 2 `s30–s31`、`s984–s985` 的切点。
- 组合对照逐条审阅 10 / 22 个变化窗口和左右邻块。两场完整覆盖 15,504 / 20,400 词，保留全部源锚、句归属、硬保护、26 / 92 个显式换人边界。Part 1 `s122`、`s163`、`s229` 在固定输入上复现三个超时救援结果。Part 2 `s255–s256`（820 ms）及两个短起头 `s892–s893`、`s963–s964` 保留其独立消融结果，局部重切对应三正例与两条复核样例。
- 重点显示对照按首词上屏估算，Part 1 `s556–s557` 的转向提前 2.804 秒，`s732–s733` 的表决结论提前 1.942 秒，Part 2 `s842–s843` 的问题引入提前 2.001 秒。Part 2 `s9–s10` 为 80 字符、5363 ms、14.917 CPS，消除一个内部空帧，左右仍为 3 / 4 帧；后句提前 2.221 秒。`s706–s707` 后句提前 5.201 秒。实际双语字量、实播、画面抽查及核听待对应阶段授权后复核。 [Part 1 逐块](../../../output/adr0023-acceptance-20261201-NB23/bound-production-part1/review.md) · [Part 2 逐块](../../../output/adr0023-acceptance-20261201-NB23/bound-production-part2/review.md) · [冻结断言](../../../output/adr0023-acceptance-20261201-NB23/frozen-summary.json)

## 负责人独立复验

- 通过公开 `SourceChunkingCommand` 在独立工作区发布分块、报告和清单，受验收哈希约束的输入绑定到新工作区。公共发布产物与独立消融脚本的组合产物逐字段一致。四次发布逐块重算英文 CPS、实际帧间隔和预算，原输入哈希、mtime、inode 一致，每场仅补算两个本地 Stanza 句法缺项。 `english-typed-cue-dp.v9` 的同进程 reuse 和新进程只读 verify 均为零分析调用、零阶段写入。 [发布与复用](../../../output/adr0023-owner-acceptance-20261201-NB23/bound/) · [复验脚本](../../../output/adr0023-owner-acceptance-20261201-NB23/publish_and_verify.py) · [冻结回放说明](../../../output/adr0023-acceptance-20261201-NB23/README.md)
- 额外发布 ADR-0024 后续两处已确认词尾修正的工件，产出 1674 / 2171 块。Part 1 `s163` 获得严格解，原 `and if we go to the next slide` 缩为 1270 ms，所以该句没有超时例外。两场同进程与新进程复用通过。 [后续基线发布](../../../output/adr0023-owner-acceptance-20261201-NB23/follow-up/)
- 复用冻结原型的 13 项超时合成检查，12 次生产分组的切点、例外和告警与参考路径一致。 [合成复验](../../../output/adr0023-owner-acceptance-20261201-NB23/synthetic-overlong.json) · [复验脚本](../../../output/adr0023-owner-acceptance-20261201-NB23/audit_overlong.py)
- 定向套件 599 通过。负责人执行 `.venv/bin/python -m pytest tests/ -q -m "not live"`，结果为 **3099 通过、1 跳过、6 排除**。旧 v8 的分块清单按旧策略身份报告只读冲突。

## 负责人收尾与交接

2026-12-02（Asia/Shanghai），用户确认结束本轮 ADR-0023 技术实施。实现提交为 `c78374f`。后续 `5a7891a` 已实施 ADR-0026 并完成两场从 VAD 到 v10 分块的独立回归，作为后续方案的基线。NB-23 的单项和组合技术验收、离线套件、工件及复用证据见上文；NB-24 完整离线为 3132 通过、1 跳过、6 排除。 [NB-24 验收](NB-24-diarization-and-short-cue-regression.md)

- **ADR-0023 遗留的同步问题。** Part 2 `s706–s707` 的 `Key to that` 在 v8 分块中单列，从 v9 的相邻完整句合块起，按合块首词上屏会提前 5.201 秒，v10 沿用。ADR-0023 的原验收已记录该风险。双语同屏量、实际显示及核听仍待验证。 [v8/v9 逐块对照](../../../output/adr0023-acceptance-20261201-NB23/bound-production-part2/review.md#s706-s707)
- **归因复核。** 最新独立审查的 34 个代表例中，32 例在最后一份 v9 和最终 v10 的分组与基础窗一致。另两例是 Part 2 `s45–s46` 的快读速合块与片尾 `s1143–s1147` 的分组变化，均在 ADR-0026 固定输入对照中复现。片尾 `s1144` 的说话人归属按用户意见搁置。Part 1 `s675` 的域名跨块早已存在于 v8 第一轮；方案验收中的另一处域名 `s33` 在最新产物仍同块。 [独立审查](../../../output/nb24-independent-chunk-review-20261202/独立审查.md) · [固定输入 v9/v10 对照](../../../output/adr0026-chunking-frozen-20261202/part2/review.md)
- **后续入口。** [ADR-0027](../../decisions/0027-source-chunking-display-lead.md) 收录独立审查、负责人意见和复现实验设计。先讨论后句或独立分句提前显示，金额、域名、固定短语等句内切点问题作为后续研究样例保留。若发现本 ADR 已明确通过的保好条件有回归，按原条件和冻结输入复现后做定向修复。
