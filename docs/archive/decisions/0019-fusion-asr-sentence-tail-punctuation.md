# ADR-0019 融合时协调 ASR 句尾补词的标点

- 状态 **已实施，负责人验收通过**。用户确认按两个词锚点和有效句末裁决，并要求两场完整句界回归。实施与验收见 [NB-18](../tasks/NB-18-fusion-sentence-tail-punctuation.md)。
- 日期 2026-11-29（Asia/Shanghai）。

## 背景

CNBC 2020 Part 1 在 `03:53.179–03:54.519` 的官网词为 `So, I'm not going to go through.`，对齐 ASR 为 `So I'm not going to go through that.`。基线融合采用官网的 `through.` 并保留带独立声学时间的 `that.`，结果为 `through. that.`。用户核听确认说出了 `that`，文本中它是 `go through` 的宾语。基线句界恢复按两个句号产生 `s35` 和 220 ms 的 `s36`。目标融合文本为 `So, I'm not going to go through that.`。 [Part 1 基线融合稿](../../../output/cnbc-2020-chunking-20261129-n5eizpb7/cnbc_2020_part1/transcript_fusion.json#L180626) · [Part 1 ASR](../../../output/cnbc-2020-chunking-20261129-n5eizpb7/cnbc_2020_part1/aligned_asr.json#L5081)

## 决策

在融合已经裁决词和时间之后、发布 `words` 之前，根据左右共有词锚点确定补词是否属于同一句的句尾。在有明确证据时，让最终融合文本的句号落到补词之后。例中的官网和 ASR 都在同一个下一句锚点 `I'll` 前结束上一句，ASR 在句末多出 `that.`。本次触发条件覆盖这种 ASR 句尾补词。

首版同时要求以下证据。

1. 左锚是与 ASR 一对一归一化匹配的官网词，融合写法和官网写法都以一个有效的普通句号结束。ASR 对应词是同一个普通词，词末没有标点。沿用现有的句末识别例外，保护缩写、小数、姓名、域名、引号和编辑符号。
2. 左右锚之间是一组已被融合保留的真正 ASR 独有词。两锚及整组补词在原 ASR 中连续，补词末尾是该区间唯一的有效句末，且该词在融合中已带普通句号。两个官网锚也直接相邻，右锚一对一匹配，作为下一句首词分别紧接在官网和 ASR 的句末之后。

左右锚各是一个共有词，如 `through` 和 `I'll`。句尾裁决只使用两份稿的词序、来源和有效句末。现有可靠换人及章节信号继续由句界恢复处理。

通过时只去掉左侧融合词的句号，保留补词已有的句号、其余字符、词序、逐词时间、来源 ID、原 ASR 字段和官网 token。证据不足时保留原标点。使用融合日志记录受影响的词、双边锚点和标点裁决，融合缓存绑定新规则版本。句界仍执行 [ADR-0017](0017-sentence-boundary-evidence.md)，按发布的融合标点和独立的换人、章节信号切句。现有选词与时间裁决沿用 [ADR-0018](0018-cnbc-fusion-official-priority.md)。

## 备选与取舍

| 方案 | 取舍 |
| --- | --- |
| **融合发布前局部协调** | 能同时使用官网句尾、对齐 ASR、最终补词和双边锚。证据齐全时覆盖相邻句跨官网段落的样例。 |
| 在句界恢复时识别孤立短句 | 同一正文会保留 `through. that.`，同时源句却跨过它的有效句号，影响以融合正文为标点权威的契约。 |
| 直接采用 ASR 的句界 | 可以覆盖更多官网与 ASR 断句差异，也会把 ASR 自身遗漏的句界带入正常匹配区。 |

## 可复现验收

以 [两场基线回执](../../../output/cnbc-2020-chunking-20261129-n5eizpb7/run_receipt.json) 对应的 `transcript_fusion.json`、`aligned_asr.json` 和 `source_alignment.json` 为冻结基线。只读扫描融合正文中一对一官网普通句号后的连续 `asr_only` 组，通过来源 ID 找左右锚，检查官网相邻、ASR 连续、ASR 句末仅在补词末尾。最终条件命中下列五处。`Yeah. yeah.` 的左 ASR 为带逗号的 `Yeah,`，保留原标点。

内存诊断先用现有句界恢复精确复现两场源稿，再从五处候选左锚各去掉一个句号。Part 1 从 743 句变为 740 句，Part 2 从 1,151 句变为 1,149 句。逐词末边界对照确认只去掉五处目标，补词末尾仍有句界，逐词时间和来源均与基线一致。正式验收须用实现后的融合服务发布，再完整重跑两场句界恢复。

| 用例 | 可观察的通过条件 |
| --- | --- |
| Part 1 `w507–w509`，`through. that. I'll` | 融合输出 `through that. I'll`，源句从原 `w501` 到 `w508`，下一句仍从 `w509` 开始。保留 `aw506`、`ot500`、`aw507` 和原词时间。 |
| Part 1 `w5216–w5219`，`were. long ago. But` | 用户核听确认。输出 `were long ago. ｜ But…`，保留 `ago.` 后的句界。 |
| Part 1 `w6970–w6972`，`order. here. I` | 用户核听确认。输出 `order here. ｜ I believe…`，保留 `here.` 后的句界。 |
| Part 2 `w6077–w6079`，`there. is. Now,` | 用户核听确认。输出 `there is. ｜ Now, in…`，`Now,` 仍为下一句首词。 |
| Part 2 `w13920–w13922`，`required. capital. It` | 文本回归预期为 `required capital. It`，源句在 `capital.` 后切开。作为同结构留出例独立核听，核听记录与文本回归分别验收。 [基线融合位置](../../../output/cnbc-2020-chunking-20261129-n5eizpb7/cnbc_2020_part2/transcript_fusion.json#L440018) |
| ADR-0017 E01 `class? ｜ Well,` | `class?` 只来自 ASR，保留问号及问答分界。当前源稿把该断点记为 `speaker_change`，问号也独立保留在正文。 |
| 换人及章节 | 如 Part 2 `named. ｜ Yeah.` 处 Greg Abel → Warren Buffett，以及第 36 章 `yeah.` 与第 37 章 `And Becky…` 的章分界，均保留。 |

核听确认的三个扩展样例中，官网左锚和右锚分别来自同章的相邻段落，段号为 6 → 7、19 → 20、4 → 5。另在两组内存对照中分别让右锚开启新章节和新说话轮次，补词之后的结构边界均保留。

离线构造用例贯通融合和句界恢复，逐项验证保留左侧标点和已有句界的条件。

- 左 ASR 已经结束成句，如 `We agreed. Okay. Next…`，保留 `agreed.` 后的句号。
- 官网和 ASR 缺共同的下一句起点，保留官网句号，避免把归属不明的补词并入上一句。
- 补词组中有多个句末，如 `early. Then we waited.`，保留现有句点。
- 左侧点号属于缩写，如 `Mr. Smith` 的 `Mr.`，完整保留缩写。

1. 运行自包含定向用例核对融合标点和句界，再运行完整离线套件 `.venv/bin/python -m pytest tests/ -q -m 'not live'`。
2. 用两场冻结输入和已有声学返回在新目录发布融合稿，分别完整重跑 Part 1 和 Part 2 的句界恢复。以基线 `source_alignment.json` 为对照，按来源和首尾词定位，逐一比较新增、移除和移动的断点，以及换人、章节和对应正文。源句流水号随合并顺延，比较以对应词为准。
3. 五个错误断点都消除，其他既有断点、说话人和章节归属通过核对，才算验收成功。预期 Part 1 为 740 句，Part 2 为 1,149 句。除五处左锚的句号外，融合词其他字段须与基线逐项一致，并复核旧工件指纹。同策略重跑命中缓存，零新增声学调用或工件改写。使用现有声学证据离线回放，实际阶段授权按 [ADR-0008](0008-local-orchestration-and-integration-tests.md) 核对。

## 实际验收

`monotonic-local-dp.v9` 使用已保存声学返回生成两份融合稿，随后用 `sentence-boundary.v3` 完整生成 740 / 1,149 句。逐句对照只移除五个目标断点，其余断点和说话人、章节归属均与基线相符。独立完整离线测试 3021 通过、1 跳过、6 按标记排除，基线指纹和同进程、新进程复用均通过。 [回放回执](../../../output/cnbc-2020-adr0019-20261129/run-accepted-2/replay_receipt.json) · [新进程复用回执](../../../output/cnbc-2020-adr0019-20261129/run-accepted-2/new_process_reuse_receipt.json)

## 待决项

- 核听 Part 2 `required capital`，核对 ASR 补词归属及应保留的句末。
