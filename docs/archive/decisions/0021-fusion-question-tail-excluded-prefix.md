# ADR-0021 用已排除的官网回答前缀确认问句右锚

- 状态 **已实施，负责人验收通过**。2026-11-29 用户确认并授权修改与回归。实施见 [NB-20](../tasks/NB-20-question-tail-excluded-prefix.md)。

## 背景与决策

[ADR-0020](0020-fusion-question-tail-punctuation.md) 修正了 `support?" yet?`。Part 2 的 `subsidiaries?" around?` 在 v10 仍有两个断点。官网为 `subsidiaries?" No, I think…`，ASR 为 `subsidiaries around? I think…`。融合已有一条排除记录，把 `No,` 留在正文之外，记录的 ASR 左右锚正是 `subsidiaries` 和 `I`。

对 ADR-0020 的问号分支，允许官网两锚之间有已排除的回答前缀。该前缀必须与一条排除记录的官网词 ID 序列完全一致，记录的左右 ASR 锚也须分别指向当前左右锚。前缀中须无独立有效句末。其余问号、引号和 ASR 连续补词条件沿用 ADR-0020。只修正标点，保留原排除决定。使用排除记录确认跳过范围，避免任意跳过官网词或重新裁决词时间；句号分支沿用 ADR-0019。

## 验收

以 [v10 两场回执](../../../output/cnbc-2020-adr0020-20261129/run-accepted-1/replay_receipt.json) 为基线。定向测试覆盖同锚且排除记录完整、锚不一致、记录缺失或不完整、被排除词存在有效句末及句号行为。使用已保存声学返回，独立完整重跑两场融合和句界。预期 `subsidiaries around?" ｜ I think…`，只移除 `w4726` 后的断点，`No,` 仍有排除记录，`yet?` 和五处句号修正保留。两场预期 740 / 1,147 句。逐词和逐句核对原时序、来源、说话人和章节。运行完整离线套件并核对同进程、新进程缓存复用。

最终回放满足以上预期，记录 `ot4815` 并保持问答分界。完整离线 **3040 通过、1 跳过、6 按标记排除**。回放复用保存声学证据，真实模型调用为零。 [实际回执](../../../output/cnbc-2020-adr0021-20261129/run-accepted-2/replay_receipt.json)
