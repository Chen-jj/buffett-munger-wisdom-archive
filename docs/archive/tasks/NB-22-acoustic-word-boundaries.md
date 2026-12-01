# NB-22 声学词边界修正与局部重对齐

2026-12-01（Asia/Shanghai）。两项声学对齐优化均已在特性分支实现并通过验收。 [ADR-0024](../decisions/0024-acoustic-word-boundaries-across-pauses.md)

## 切片一：误计入停顿的词尾

- 实现子 agent 负责改动，负责人独立审查和验收。范围为 `src/transcription/` 的强制对齐策略、适配器、缓存和诊断，以及受影响的 `tests/transcription/` 和编排契约测试。保持常规 WhisperX 音频/文字输入及公开词工件契约。绑定可验证 VAD 的路径、内容与缓存身份，复用原音频和原 ASR。只在可疑词上提取所需的同窗帧证据。安全修正只改变词尾。门槛以 ADR 试跑值为初始候选，记录选择与结果。
- 定向验收覆盖明确尾部空档、低字符置信保留、持续发声和短停顿保留、输入来源、单调性和复用。以冻结两场数据复验 `s670` 的 40 个词与下一词，尾部块基础窗复现 935 ms 或进入已核听的低于 1 秒区间。核对 `the` 的弱尾音及 `s439` 的弱证据保留。

## 切片二：位置错误的连续词组

- 依赖切片一的定向验收。实现子 agent 负责同一模块下的有界局部重对齐和对应回归。保留原片段、原词、ID、可靠邻词与整体时钟。只在可疑词组局部比对相邻窗口和声学证据。歧义保留原词时间并记录原因。局部佐证仅复用已缓存的本地模型，所有模型及决策参数纳入实际相关的缓存身份。
- 定向验收覆盖 `s439` 整组晚移、可靠的 `this next question` 锚点不动，及 `slide,`、`number` 两条诊断。重复短语、漏说、短气口、持续发声、数字及语音重叠均走保留或经证据确认的正确路径。另覆盖一组无官网逐字稿的输入。

## 负责人交付门槛

- 用同一份冻结音频、VAD、raw ASR 和缓存模型在独立目录回放两场。验证全部改动词和邻词，覆盖现行融合、句界和英文分块；保存来源校验和、前后差异和同进程及新进程复用证据。实际核听范围、人工词界、剩余歧义分别记录。
- 定向测试执行 `python -m pytest tests/transcription/ -q -m "not live"`，负责人执行 `python -m pytest tests/ -q -m "not live"`。禁止联网下载、外发、翻译、渲染，禁止覆盖冻结产物及纳入其他待议 ADR。两切片均通过后才合入主干。

## 验收记录

- 原 WhisperX 窗口定向重放复现 Part 1 `seg274/275` 的 104 个词和 Part 2 `seg127` 的 62 个词。第一切片在 `s670` 及紧邻下一词范围内只改 `years.` 词尾，块窗 935 ms。Part 2 `s439` 在第一切片保留原时间。
- 用户核听确认 `or three years` 的 935 ms、`the` 的 561 ms 候选尾音完整。另确认 00:51:25.104–00:51:25.305 的候选包含 `All right`，此前也确认它在笑声之后连着提问。`This` 原起点为 00:51:25.338。
- 用户核听两个保留样例。Part 1 听到 `next slice uh`，长停顿之后是 `1861`。Part 2 听到 `the number`，经停顿和 `uh` 后才接 `is`。候选保留原词及时间，并记录两处证据冲突。最终代码的逐片段声学重放验证了两条保留样例和三个已核听修正样例的精确时间。
- 特性分支已接入主干的 ADR-0022。完整离线套件 3056 通过、1 跳过、6 排除。无官网稿的身份路径用隔离音频输入验证，同进程及新进程复用成功。
- 两场组合回放使用经过校验的冻结输入和 ADR-0022 的已验收说话人标签。逐词检查 35,784 个 ASR 词和全部 24 个调整及邻词。两场只变更时间，融合正文、来源、句界和说话人信息一致。Part 1 为 740 句、1656 块，Part 2 为 1147 句、2190 块。`s439` 对应新块 `k782` 为 3.976 秒。 [逐词核对](../../../output/adr0024-acceptance-20261201-6ZN4Yz/combined-evidence/word-review.json)
- 经同进程和新进程复验，对齐、融合、句界及分块均零调用、零阶段写入。新进程复验显式禁止调用强制对齐和词边界修正。两场组合回放仅补算 5 个本地官网融合声学查询，联网次数为 0。 [组合回执](../../../output/adr0024-acceptance-20261201-6ZN4Yz/combined-evidence/combined-replay-receipt.json) · [复用回执](../../../output/adr0024-acceptance-20261201-6ZN4Yz/combined-evidence/new-process-reuse-receipt.json)
- 原窗口全量重跑也通过管线和复用检查。该对照先于最终短窗门槛校准和说话人标签组合回放，发现重算模型时少量分数波动及 Part 2 一处原对齐起点相差 20 ms。用于下游的组合发布版取经校验的冻结原始对齐返回，再运行最终词边界修正。最终代码另用两场代表片段跑真实 WhisperX 对齐确认目标结果。 [Part 1 原窗口回执](../../../output/adr0024-acceptance-20261201-6ZN4Yz/combined-evidence/native-part1-replay-receipt.json) · [Part 2 原窗口回执](../../../output/adr0024-acceptance-20261201-6ZN4Yz/combined-evidence/native-part2-replay-receipt.json)
- 首轮合入前的核听覆盖上述五个定位片段。其余词使用工件和声学诊断核对。该轮验收限于声学词时间和下游工件，未进行全片核听、翻译或成片检查。 [Part 1 切句工件](../../../output/adr0024-acceptance-20261201-6ZN4Yz/combined-evidence/part1-source-alignment.json) · [Part 2 切句工件](../../../output/adr0024-acceptance-20261201-6ZN4Yz/combined-evidence/part2-source-alignment.json)

## 独立核听后的词尾复核

- 用户通过独立的 2 秒窗和精确切片确认全部 24 个首轮变动词，另确认 `slide,` 的 389 ms 和 `number` 的 271 ms 探针候选。实现以固定的锚词相对窗口重算，实测 `slide,` 为 390 ms（00:28:02.352–00:28:02.742），`number` 为 262 ms（01:24:29.735–01:24:29.997），词头相同，尾端相差 1 ms 及 9 ms。规则版本为 `word-boundary.tail-and-relocation.v2`。
- 回归用例分别检查边界一致时收短、候选分歧时保留、左侧漏词时保留、右侧重复词时保留、右侧无独立证据时保留。完整离线套件 3061 通过、1 跳过、6 排除。
- 两场使用同一冻结 WhisperX 首轮返回复跑词边界、融合、句界和英文分块。35,784 个 ASR 词中仅改变上述两个词尾，首轮 24 个已核听词逐毫秒一致。两场 canonical 正文、来源、说话人、句界及章节均一致。 [逐词复核](../../../output/adr0024-tail-follow-up-20261201/word-regression.json) · [回放回执](../../../output/adr0024-tail-follow-up-20261201/replay-receipt.json)
- 修正后的源切句工件供下游继续使用。 [Part 1](../../../output/adr0024-tail-follow-up-20261201/part1-source-alignment.json) · [Part 2](../../../output/adr0024-tail-follow-up-20261201/part2-source-alignment.json)
