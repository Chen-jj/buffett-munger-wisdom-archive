# ADR-0031 数字与相邻量级的最小硬保护

2026-12-03（Asia/Shanghai）接受，2026-12-09 **已实施，技术验收通过**。[NB-28 验收](../tasks/NB-28-adjacent-number-magnitude-protection.md#负责人验收)

## 背景与取舍

Part 1 `s576` 在 `$8 | billion` 处切开，两词相隔 20 ms，有 0 个实测空帧。本地复跑的句法树把 `somewhere between` 纳入数量短语，现有数量条目规则因读到 `somewhere` 退出。同句的 `8 billion` 由现有句法规则保护。冻结对照比较了只保护相邻数字与量级、保护共享量级的两个数字，以及将 `between` 纳入保护。用户选择相邻两词的最小范围，保留并列和范围引导处的切点。 [初查与对照](../../decisions/0027-source-chunking-display-lead.md#2026-12-03-金额与直接单位) · [现行数量条目规则](../../../src/srt_processing/infrastructure/stanza_chunking.py#L431)

## 决策

1. 在句内词面证据阶段逐对检查两个直接相邻的源词。左词须是按现行格式识别的完整阿拉伯数字，币种符号可省。沿用现有的小数、千位分组及负号和币种符号位置。右词须匹配现行 `thousand`、`million`、`billion`、`trillion` 之一。右词末尾的标点保持其原有作用，词间的逗号等分隔符仍按既有规则处理。
2. 命中后生成只覆盖这两个词的 `ProtectedSpanDTO`，并进入首轮分块和后续阶段共用的禁止切点集合。`$8 billion` 和 `7 billion` 都适用。`7 | or 8 billion`、`$7 | and $8 billion` 与 `between` 外侧的切点保留原有资格。现有句法保护继续并用，源词和时间保持来源。
3. 把融合模块已用的数字词面格式、带币种符号的数字部分及量级词表提取为 `archive_core` 的共享纯文本规则。分块消费这些识别规则。金额换算、格式化、同义判定和 `MoneyAmount` 继续由融合负责。影响范围为共享识别及英文分块的保护工件和策略身份，融合的既有词面和识别结果须保持。 [共享数字与量级语法](../../../src/archive_core/domain/spoken_text.py#L28) · [分块的词面保护入口](../../../src/srt_processing/domain/chunking.py#L130)

## 冻结对照与验收

- 以 NB-26 的两场 v12 和同一份对齐、缓存句法及实际帧为基线。已完成的内存对照共命中 63 对相邻词，其中 46 处已有硬保护。新增 17 个禁切位置，包括带符号的 10 处和无符号的 7 处。块数仍为 1,675／2,165，Part 1 `s576` 的一刀从 `w12214 | w12215` 移到 `w12212 | w12213`，即从 `$8 | billion` 移到 `$7 | and $8 billion`，其余块分组逐字段一致。 [冻结输入与复现入口](../tasks/NB-26-split-domain-protection.md#负责人验收) · [Part 1 v12 基线](../../../output/adr0029-frozen-acceptance-20261202-8Apq6S/v12-part1-plan.json) · [Part 2 v12 基线](../../../output/adr0029-frozen-acceptance-20261202-8Apq6S/v12-part2-plan.json)
- 实施复验先复现 v12，再单独启用这条保护。逐词核对唯一变化处及邻块，保留 `s576` 的 `7 | or 8 billion`，复算时长、帧间隔、预算与告警。核对已同屏的 Part 1 `s128`、`s129` 的 `4 million` 和 `s591` 的 `$12 billion`，以及 Part 2 `s99` 的 `$40 billion`。这些块的现有分组须保持。核对已存硬保护和长停顿切点，保持词 ID、原文、词锚和输入指纹。
- 定向测试覆盖带符号和无符号、小数及合法千位分组、带末尾标点的量级，以及连词、范围引导词、词间标点和跨源句的反例。融合复用原有金额相关测试，核对迁移后的格式和同义判定。实施交付前运行 `.venv/bin/python -m pytest tests/ -q -m "not live"`，记录实际变化及基线对照。

## 待决项

拼写形式的数词及其他币种、计量单位的保护范围另用独立证据确认。本轮回放范围为阿拉伯数字和现有四个量级。
