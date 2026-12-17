# 当前交接

最近核对 **2026-12-17（Asia/Shanghai）**。

## 讨论中

- **ADR-0040 渲染视觉断行规则。** 工作区已有试做改动，ADR 记录了离线回放结果。下一步继续讨论单行优先、非句末句点和紧密词组保护的适用范围，并确认验收口径。 [ADR-0040](docs/decisions/0040-subtitle-rendering-line-break-rules.md)

## 待复核

- **NB-12 整片语义同步和出版质量。** 已审读 97 个源句、抽查 18 帧。复核 c69「每天」提前 4.042 秒、c66/c69「8 盎司装」窄化计量口径及 c162 双破折号跨行，并完成全片连播、核听和签字。对照前需找回旧短片基线或确认可验证的替代输入。 [渲染归档](docs/archive/decisions/0006-subtitle-rendering-ass-and-burn-in.md)
- **官网稿融合。** 对留出片段、`The—` 长词时间及新增否定差异做独立核听。 [融合与句界证据](docs/archive/decisions/0017-sentence-boundary-evidence.md)

## 待授权

- **v6 初译。** 代表片段已对照，待授权重跑全片初译。 [ADR-0033](docs/archive/decisions/0033-initial-translation-spoken-style-guidelines.md)
- **双语后处理。** 已验到真实切片，待授权执行全片后处理、烧录和原声核听。 [ADR-0034](docs/archive/decisions/0034-conditional-bilingual-postprocessing-judge-refiner.md)
- **烧录、质检与 CLI 交接。** 已有渲染抽帧和离线验证，待授权开展真片端到端验收，包括预览、浏览器音画复核、全片烧录、连播和核听。 [ADR-0035](docs/archive/decisions/0035-subtitle-rendering-profile-v2-and-preview.md) · [ADR-0036](docs/archive/decisions/0036-tiered-qc-and-holdout-acceptance.md) · [ADR-0037](docs/archive/decisions/0037-thin-cli-for-qc-and-render-handoff.md)
- **单行中文展示组。** 离线验收已有记录，待授权在新输出根跑全片 Pass 1／Pass 2、核对复用和 R1–R7，并复核跨屏显示与成片音画。 [ADR-0038](docs/archive/decisions/0038-single-line-chinese-display-merge.md)

## 待决事项

- **P2「精致校对」。** 待定启用方案，全量与局部审校需使用独立工件身份。 [ADR-0034](docs/archive/decisions/0034-conditional-bilingual-postprocessing-judge-refiner.md)
- **V2 语义断句。** 待 V1 全片闭环与跨语料留出集建立后评估启动。 [V2 TODO](docs/todos/v2-todo.md)
