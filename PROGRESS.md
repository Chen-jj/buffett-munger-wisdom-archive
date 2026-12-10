# 当前交接

最近核对 **2026-12-10（Asia/Shanghai）**。

## 待复核

- **整片语义同步和出版质量待复核。** NB-12 的 c69「每天」比源文提前 4.042 秒，c66/c69 有计量表述风险，c162 有独立的视觉断行问题。负责人审读 97 源句并抽查 18 帧，未连续播放全片、未核听、未取得出版签字。若继续修订，先确认样片复审范围与验收条件。 [NB-12 验收](docs/archive/tasks/NB-12-chunking-quality-iteration.md)
- **ADR-0034 全片真实流程待复核。** 已有两场离线干跑和 CNBC v15 Part 1 的三章真实后处理切片证据。全片后处理、烧录及原声核听需要本轮授权。 [ADR-0034](docs/archive/decisions/0034-conditional-bilingual-postprocessing-judge-refiner.md) · [切片证据](output/adr0034-stage2-v15-slice-20261210-r2/stage2_r2_summary.json)
- 已有英文分块风险和用户核听决定见 [ADR-0027 审阅](docs/decisions/0027-source-chunking-display-lead.md)。尚未验收的融合留出样例和 `The—` 长词区间按 [NB-16](docs/archive/tasks/NB-16-cnbc-fusion-official-priority.md) 复核。

## 待决事项

- [ADR-0033 初译口语与中文风格](docs/decisions/0033-initial-translation-spoken-style-guidelines.md) 待专题讨论。
- P2「精致校对」仍待启用方案。全量审校和局部审校的产物身份需隔离。 [ADR-0034](docs/archive/decisions/0034-conditional-bilingual-postprocessing-judge-refiner.md)

## 最近验证

- 文档精简后核对了 13 个启动目录的 Codex 提示。完整离线套件 3,393 通过、1 跳过、6 排除。 [加载记录](output/agent-docs-followup-20261210-NvFTWdL6/loading-check.json) · [离线日志](output/agent-docs-followup-20261210-NvFTWdL6/offline.log)
