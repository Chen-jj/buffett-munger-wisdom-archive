# ADR-0020 融合时协调 ASR 问句句尾补词

- 状态 **已实施，负责人验收通过**。2026-11-29 用户要求扩展到问号，闭引号作为引语结构处理。[NB-19](../tasks/NB-19-fusion-question-tail-punctuation.md)

## 决策

沿用 [ADR-0019](0019-fusion-asr-sentence-tail-punctuation.md) 的双边词锚、连续补词和下一句起点。Part 2 `support?" yet? Well,` 的共有词锚是 `support` 和 `Well,`，补词是 `yet`。官网左锚和 ASR 补词末尾均为有效问号时，去掉左锚问号。附着在左锚问号后的明确闭引号跟随问句终点，在补词问号后闭合。引号作为结构证据独立识别，按原字符保留，相同闭引号去重，冲突时保留原稿。独立标点 token 不参与词锚匹配。

句号沿用 ADR-0019 的范围。问号需要两边标点一致，混用标点、感叹号和只有一侧锚的情况保留原稿。按既有句界规则切出问句和回答。

## 备选与验收

另立 `?"` 标点规则会把问号类别和引语结束位置绑定在一起。仅去掉提前问号会让闭引号留在补词之前。沿用句尾裁决，单独处理附着的闭引号，可同时覆盖普通问号和引语内问号。

基线为 [NB-18 Part 2 源稿](../../../output/cnbc-2020-adr0019-20261129/run-accepted-2/cnbc_2020_part2/source_alignment.json#L306454)。回放要求 `support yet?" ｜ Well,`，移除 `w1780` 后的断点，保留 `w1781` 后的断点和独立回答。维持两份输入和词时间来源，核对两场全部源句、旧句号修正、换人和章节。对比 v9 预期 Part 1 740 句，Part 2 1,148 句。此处口述仍待核听。

Part 2 的 `subsidiaries?" around?` 是同类标点现象，作为官网右锚不相邻的保护样例。官网为 `subsidiaries?" No, I think…`，ASR 为 `subsidiaries around? I think…`。官网 `No,`（`ot4815`）因缺少可靠的独立词时间而被融合排除，原官网顺序中仍在 `subsidiaries` 与 `I` 之间。本次保留该处产物，能否用跨过已排除官网词的共有词确认下一句起点，另行裁决。 [官网词](../../../output/cnbc-2020-adr0019-20261129/run-accepted-2/cnbc_2020_part2/transcript_fusion.json#L53232) · [排除记录](../../../output/cnbc-2020-adr0019-20261129/run-accepted-2/cnbc_2020_part2/transcript_fusion.json#L537803)

## 实际验收

后续 [ADR-0021](0021-fusion-question-tail-excluded-prefix.md) 使用同锚的排除记录修正了 `around?`。

融合 v10 和现行句界服务完整回放两场。Part 1 为 740 句，Part 2 为 1,148 句。对比 v9 仅消除 `support` 后的断点。同进程和新进程复用通过。完整离线测试 **3030 通过、1 跳过、6 按标记排除**。 [回放回执](../../../output/cnbc-2020-adr0020-20261129/run-accepted-1/replay_receipt.json)
