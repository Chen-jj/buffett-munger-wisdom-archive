# NB-20 问句右锚与已排除官网前缀

状态 **已完成，负责人验收通过**。执行 [ADR-0021](../decisions/0021-fusion-question-tail-excluded-prefix.md)，依赖已验收的 v10 工件与声学记录。

- 实现子 agent 可改融合领域、应用服务及其定向测试。使用已有排除记录，升版融合缓存，日志可追溯跳过的官网词 ID。句界服务、公开 schema、上游选择和时间不改。
- 只扩大问号分支的官网相邻条件。匹配完整的官网排除词序列及两个 ASR 锚。排除前缀有有效句末时保留原标点。保持旧行为和问答分界。
- 子 agent 运行定向离线测试并交回差异。负责人审查，独立运行 `.venv/bin/python -m pytest tests/ -q -m 'not live'`，用保存声学结果完整回放两场，与 v10 核对。交付五处句号和 `yet?` 保持正确、`around?` 修复、其他断点及逐词时间与来源一致、新进程与同进程复用证据。真实模型、联网、现有工件覆盖、提交和推送均在本轮范围之外。

## 实际回放

从正常融合服务发布 v11，完整重跑两场句界。Part 1 为 740 句，Part 2 为 1,147 句。比对 v10 只改变 `w4726` 和 `w4727` 的标点，移除 `w4726` 后的断点。`s291` 的问句以 `subsidiaries around?"` 结束，`s292` 从 `I think…` 开始，仍标为 Warren Buffett。原排除记录及两侧锚保持一致，修正事件记录 `ot4815`。逐词时间、来源、章节和其余断点核对通过。同进程及新进程复用零新查询和阶段工件改写。 [回放回执](../../../output/cnbc-2020-adr0021-20261129/run-accepted-2/replay_receipt.json) · [新进程复用](../../../output/cnbc-2020-adr0021-20261129/run-accepted-2/new_process_reuse_receipt.json)

子 agent 的定向离线测试 38 项通过。负责人完整离线 **3040 passed / 1 skipped / 6 deselected**。本轮验证覆盖文字和冻结工件，未新增核听。
