# ADR-0041 双轨质检引擎、切块下钻诊断与本地交互审片台

2026-12-26（Asia/Shanghai）。**已实施并归档，离线单测、架构边界、Part 1/2 只读回放及本地浏览器实机验收通过；真实端到端重跑、烧录与成片连播核听待另行授权。** 实施提交 `c1c0f7e`、`3cf8423`、`ff7e5c3`，扩展并替代 [ADR-0036](0036-tiered-qc-and-holdout-acceptance.md) 指标口径，扩展 [ADR-0037](0037-thin-cli-for-qc-and-render-handoff.md) CLI。

## 决策

- **确定性双轨红线与零 LLM 门禁**：在 `R1–R7` 外补齐内容与时序 S0 红线——`R8` 中文非白名单小写英文、`R9` 源码脏符号与编辑旁注、`R10` 未经 [ADR-0044](0044-local-asr-fusion-arbiter-and-pre-chunking-gate.md) `fusion_review_decisions.json` 确认的 `≥4` 实词官方丢弃、`R11` 句内 `≥3.5s` 或句首单起手词后 `≥2.5s` 长静音、`R12` 排除中文“一”字成语/虚指假阳性的双语数字失配、`R13` Pass 1 Refiner 回退；ADR-0033 v6 样式违规归为不阻断的确定性 S1 Lint；全片质检零 LLM 调用。[红线规则](../../../src/quality_inspection/domain/redlines.py) · [数字归一](../../../src/archive_core/interfaces/subtitle_text.py) · [红线单测](../../../tests/quality_inspection/test_domain_redlines.py)
- **三层正交指标与切块下钻隔离**：首页主看板仅保留 6 项中文优先归一化直接指标（`D1–D6`，按历史基线偏离预警，不设绝对及格线）；结果层严格隔离无偏随机连播（`O1` 条级留存率与字级 `1-HTER_zh`、`O2` 每百屏重大缺陷与全片确认 S0 底数）与高危队列命中率自评（`M1`），`O3` 单独度量按时长加权的物理阅读舒适度。[统计模块](../../../src/quality_inspection/domain/statistics.py) · [审片契约](../../../src/archive_core/interfaces/review.py) · 服务 [ADR-0043](0043-semantic-chunking-pause-guardrails-and-downstream-hardening.md) 回归的 `C1–C3`（八大禁拆违规、停顿贴合度、残余长静音分布）以纯标准库确定性计算，仅写入 `qc_report.json["chunking_diagnostics"]`、切块节点下钻与离线 HTML 折叠区，不污染 `D1–D6`。[切块诊断](../../../src/quality_inspection/domain/chunking_diagnostics.py) · [下钻单测](../../../tests/quality_inspection/test_chunking_diagnostics.py)
- **风险排序与长静音三档分流**：采样按风险分降序取代按时间先后截取，避开头尾 5 分钟分层抽取 3–4 段无偏连播；长静音按三档衔接人审——`R11` S0 强制阻断且突破 240s 预览预算 **100% 全量截取**进必审区（同展示组多处 `R11` 独立成卡），`2.5–3.5s` 句中残余作 S1 风险加分入高危队列择优，`2.0–2.5s` 仅记 `C3` 趋势不占人审名额。[采样](../../../src/quality_inspection/domain/sampling.py) · [采样单测](../../../tests/quality_inspection/test_domain_sampling.py)
- **可追溯叠加导出、本地审片台与门禁身份**：报告契约 `quality_inspection.report.v2`（`qc_version = "v4"`），裁决写入 `review_decisions.json` 并校验 `qc_report.json` 与 `final_bilingual_draft.json` 的 SHA-256；仅存在改字或 `R11` 时序处置时叠加不可变初稿生成 `reviewed_bilingual_draft.json` 并重导 3 份 SRT（纯 `waive` 零重写，不触碰 `source_chunking`）；编排放行要求 `R1–R6` 通过且 `R8–R13` 归零或具绑定有效裁决。[修订叠加](../../../src/srt_processing/application/review_overlay.py) · [编排装配](../../../src/orchestration/infrastructure/composition.py) · `src/webui/` 以标准库本地 HTTP 服务与静态前端承载审片闭环，经 `cli review` 启动并支持跳转至 ADR-0044 `/?mode=pre_chunking`。[审片会话](../../../src/webui/domain/session.py) · [CLI](../../../src/cli/interfaces/cli.py) · [审片台单测](../../../tests/webui/test_review_workbench.py)

否决全片 LLM 质检扫描（坚持质检零 LLM 成本，偶发纯语义滑坡由上游减错并由无偏连播 `O1`/`O2` 诚实度量）；否决 0–100 综合健康分与混算高危/无偏样本（防假绿灯与选择偏差）；否决将 `>2.5s` 句内静音全量设为 S0（Part 1 73 处、Part 2 48 处将击穿单集 15–25 分钟人审预算）；否决引入外部数据库、云持久化或重型前端构建链。

## 验收证据

- **离线回归与架构边界**（2026-12-26 于合并 ADR-0043/0044 后的独立工作树 `ff7e5c3` 执行）：`tests/test_architecture_boundaries.py` **41/41 通过**，`tests/ -q -m "not live"` **4,248 通过、1 跳过、6 排除**；`main` 合并后复核 `tests/test_architecture_boundaries.py`、`tests/quality_inspection/`、`tests/webui/` **366/366 通过**。[架构边界测试](../../../tests/test_architecture_boundaries.py)
- **冻结 `output/cnbc_2020_part1` / `part2` 只读回放**（输出至独立临时目录，冻结工件字节与 mtime 前后一致）：Part 2 命中全部 5 处未译小写英文（`R8`：`warns`/`billet`/`gap`/`contractive`/`middle extended`）、4 处脏符号（`R9` 含 `c1328`/`c1634`）、3 处大段丢词（`R10` 含 `c2033`/`c1851`）及 28 处 `R11`（含 `c619`/`c1037`/`c2070`）；`R12` 在 Part 1 `c9/c10` 与 Part 2 `c5/c7` 误报为 `0`。

| 指标 | CNBC 2020 Part 1 | CNBC 2020 Part 2 |
| :--- | :---: | :---: |
| `C1` 八大禁拆（撕裂率 / 违规切口 / 总项） | `6.77%`（`64/946`，`69` 项） | `6.76%`（`71/1051`，`77` 项） |
| `C2` 停顿贴合（`≥200ms` / `≥400ms` / `<50ms` / 中位） | `43.45%` / `38.69%` / `35.10%` / `101 ms` | `34.25%` / `28.35%` / `44.24%` / `60 ms` |
| `C3` 长静音（`>2.0s` / `>2.5s` / 三档 `S0:S1:趋势`） | `152` / `73` / `33:40:79` | `93` / `48` / `28:20:45` |
| `R11` 全量预览截取（+ 无偏连播段） | `33/33`（100%）+ `3` 段 | `28/28`（100%）+ `3` 段 |

- **本地浏览器实机与待授权范围**：`1440×900` 实测 `cli review` 只读挂载 Part 2 回放与原片，0 报错、0 溢出，核验默认折叠 `C1–C3` 抽屉、样例点击定位、`R11` 分流跳转、内联改字与处置落盘刷新 `O1/O2/M1`。本次未重跑真实翻译/烧录与成片连播核听，复现入口为 `PYTHONPATH=src .venv/bin/python -m cli review --asset-id <id> --output-root <dir>`。
