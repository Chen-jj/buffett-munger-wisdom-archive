# 当前交接

最近核对 **2026-12-10（Asia/Shanghai）**。

## 待复核

- **整片语义同步和出版质量待复核。** NB-12 的 c69「每天」提前 4.042 秒，c66/c69「8 盎司装」窄化计量口径，c162 双破折号跨行。负责人审读 97 源句、抽查 18 帧，未连播全片、核听或签字。旧短片基线在上次盘点时未找到，继续对照前需找回可验证的基线或确认替代输入。
- **ADR-0034 全片真实流程待复核。** 已有两场离线干跑和 CNBC v15 Part 1 的三章真实后处理切片证据。全片后处理、烧录及原声核听需要本轮授权。 [ADR-0034](docs/archive/decisions/0034-conditional-bilingual-postprocessing-judge-refiner.md)
- 英文分块合块取舍和相关核听见 [英文分块评分与救援](docs/archive/decisions/0023-chunking-speaker-change-guard.md#相邻完整句合块验收)。尚未验收的融合留出样例和 `The—` 长词区间见 [融合与句界证据](docs/archive/decisions/0017-sentence-boundary-evidence.md)。

## 待决事项

- 全片 v6 初译待另行授权。 [ADR-0033](docs/decisions/0033-initial-translation-spoken-style-guidelines.md)
- P2「精致校对」仍待启用方案。全量审校和局部审校的产物身份需隔离。 [ADR-0034](docs/archive/decisions/0034-conditional-bilingual-postprocessing-judge-refiner.md)
- 双语烧录渲染 Profile v2（字体、字号、安全距离与抽帧预览）处于讨论中。 [ADR-0035](docs/decisions/0035-subtitle-rendering-profile-v2-and-preview.md)
- 分层质量验收体系（三层 QC、分布指标与跨语料黄金留出集）处于讨论中。 [ADR-0036](docs/decisions/0036-tiered-qc-and-holdout-acceptance.md)
- **V2 TODO**：面向任意领域视频的下一代语义断句（LLM/轻量模型边界亲和度 + 确定性 DP 全局求解），待 V1 闭环及跨语料留出集建立后评估启动。 [V2 TODO](docs/todos/v2-todo.md)

## 最近验证

- 条件式局部后处理的 Judge 和 Refiner 提示词已对齐 ADR-0033 v6 字幕风格。术语表已将 `Standard Poor's` 的译名更新为 `标普`。编译检查通过，翻译测试 354 通过，完整非 live 套件 3,401 通过、1 跳过、6 排除。 [ADR-0033](docs/decisions/0033-initial-translation-spoken-style-guidelines.md)
- **ADR-0033 已实施并完成受控端到端验收。** `PROMPT_VERSION` 升级至 `translation.contextual-chunks.zh-hans.v6`，落实 ADR-0033 §1–§7 的口语、标点、空格和专名规则，配套 5 组正反例。 [ADR-0033](docs/decisions/0033-initial-translation-spoken-style-guidelines.md)
- 弱模型 `gemini-3.5-flash-lite` 在无术语表条件下筛选了 100 个候选词。`translation_glossary_v1.json` 收敛至 15 条高信噪比词条，保留 6 条、新增 9 条、移除 14 条冗余或 T7 误触发风险较高的词条。 [弱模型筛选报告](output/adr0033-acceptance-20261210/weak_model_screening_report.md)
- v5 与 v6 的受控纯初译对照通过。使用 `codex-cli-chatgpt` / `gpt-5.6-sol`，覆盖 CNBC 2020 v15 Part 1 和 Part 2 的代表片段、未见对照片段及忠实度红线样例，共 11 批、376 块。376/376 块均为 1:1 非空输出，样式、标点、空格及引号配对问题无残留。计数分别为 `double_ellipsis` 17→0、`dashes` 16→0、`semicolons` 5→0、`trailing_period` 183→0、`trailing_comma` 118→0、`trailing_dunhao` 4→0、`trailing_colon` 4→0、`cjk_latin_space` 9→0、`mixed_charles_munger` 4→0。 [对照脚本](output/adr0033-acceptance-20261210/run_e2e_v5_vs_v6.py)
- ADR-0033 的编译检查通过。`tests/translation/` 与 `tests/orchestration/integration/offline/translation/` 共 352 通过，完整离线套件（`tests/ -q -m "not live"`）3,399 通过、1 跳过、6 排除。离线回归确认已发布的 v5 清单或旧术语表摘要在 `overwrite=False` 时均引发 `artifact_conflict`，且冲突检查和执行均未调用提供方或改写工件。
- 13 份归档专题的证据可在仓库内直接查阅。链接检查通过，完整离线套件 3,393 通过、1 跳过、6 排除。
