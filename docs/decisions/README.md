# 当前 ADR

## 提议（讨论中）

[ADR-0033 初译口语表达与中文风格规范](0033-initial-translation-spoken-style-guidelines.md) 为讨论稿，界定只影响中文表达风格、不增删英文块与边界的初译口径（填充音、口误重起、自我修正、标点风格与精炼边界），待专题讨论收敛。

## 已接受（待实施）

[ADR-0032 带标点弱依附降档与状语从句优先级修正](0032-punctuation-soft-attachment-and-adverbial-priority.md) 已接受。涵盖非主语内嵌逗号定语从句（树层判定）与带标点 `attachment.adverbial` 降档至普通边界与纯标点之间，以及 `clause.adverbial` 与 `predicate.complement` 标签冲突修正，实施待授权。

## 审阅记录

[ADR-0027 英文分块独立审阅问题集合](0027-source-chunking-display-lead.md) 汇总样例、复算证据和讨论结论。实施状态见各项对应的 ADR。

## 已归档

[ADR-0034 双语后处理按条件局部审校与受限修订重构](../archive/decisions/0034-conditional-bilingual-postprocessing-judge-refiner.md) 已实施并完成阶段一离线/两场干跑及阶段二 v15 切片真实复跑技术验收，已归档；全片真实审校、成片烧录与原声核听仍待后续确认。

[ADR-0030 英文分块末端的残留短块救援](../archive/decisions/0030-final-short-cue-rescue.md) 与 [ADR-0031 数字与相邻量级的最小硬保护](../archive/decisions/0031-adjacent-number-magnitude-protection.md) 已实施，完整离线和两场固定输入集成验收通过。

[ADR-0029 跨词域名的最小硬保护](../archive/decisions/0029-split-domain-protection.md) 已实施归档。

[ADR-0028 英文分块末轮按标点长停顿切分](../archive/decisions/0028-final-punctuation-pause-split.md) 已实施归档。

[ADR-0026 音频说话人分段与超短块停顿优先](../archive/decisions/0026-acoustic-speakers-and-short-cue-pauses.md) 已实施归档。

[ADR-0023 英文分块的换人边界、短块、超时救援与相邻句合块](../archive/decisions/0023-chunking-speaker-change-guard.md) 已实施归档。

[ADR-0024 长停顿两侧的声学词边界](../archive/decisions/0024-acoustic-word-boundaries-across-pauses.md) 已验收归档。

[ADR-0021 用已排除的官网回答前缀确认问句右锚](../archive/decisions/0021-fusion-question-tail-excluded-prefix.md) 已验收归档。

[ADR-0020 融合时协调 ASR 问句句尾补词](../archive/decisions/0020-fusion-question-tail-punctuation.md) 已验收归档。

[ADR-0019 融合时协调 ASR 句尾补词的标点](../archive/decisions/0019-fusion-asr-sentence-tail-punctuation.md) 已完成两场句界回归并归档。

已实施的 [ADR-0017 修正句界恢复的标点与换人判定](../archive/decisions/0017-sentence-boundary-evidence.md) 已归档，保留固定输入、逐例验收及未核听限制。

[ADR-0022 优化 CNBC 逐字稿说话人标签](../archive/decisions/0022-cnbc-transcript-speaker-labels.md) 已实施，验收记录随 NB-21 归档。

现行行为从已实施归档的 [ADR-0008](../archive/decisions/0008-local-orchestration-and-integration-tests.md) 开始。其余见 [归档索引](../archive/README.md)，未被替代的契约继续生效。

新技术方案的讨论稿放在此目录：写明背景、备选与取舍、影响范围、验收标准和待决项，先标「提议」。用户确认后更新状态；实施完成或方案被替代后归档。当前质量缺口见 [PROGRESS.md](../../PROGRESS.md)，不把未通过项当作已获准实施的新方案。
