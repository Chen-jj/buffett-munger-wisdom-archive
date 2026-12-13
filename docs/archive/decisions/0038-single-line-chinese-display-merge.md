# ADR-0038 双语字幕单行中文跨屏常驻与双轨 ASS

2026-12-13（Asia/Shanghai）。**已实施并归档，离线验收通过，全片真片复核待另行授权。** 实施提交 `837adfe`。

## 决策依据

一条英文源句拆成两屏时，逐屏拆分中文容易留下悬空动词、重复衔接词或被截断的数字和并列结构。保留英文声学词锚，由展示层判断两屏是否可以共享一条严格单行中文。现行 `bilingual_postprocessing` 阶段先运行 [ADR-0034](0034-conditional-bilingual-postprocessing-judge-refiner.md) 的纠错重切，再运行展示合并。英文分块、初译 v6 契约和 [ADR-0037](0037-thin-cli-for-qc-and-render-handoff.md) 的两段式交接继续采用各自的现行规则。

定案前摸底使用 v15 分块和 v6 初译，2,171 块对应 1,043 句组。候选门槛命中 194 个句组（18.6%），其中 12 个与 Pass 1 触发窗重叠。十个分层盲测样本中七组可合并、三组保留逐屏显示。四组原宽处于安全宽度的 1.03–1.17 倍，改写后落到 0.85–0.92 倍。这些数据来自定案前实验，覆盖范围为取样窗口。

## Pass 2 和排时

- 候选来自 Pass 1 的有效 cue。只允许合并两条物理词序相邻、共享源句且通过说话人和章节隔离的 cue。T8 省略词隔断相邻关系。两屏间停顿须小于 1,500 ms，合并基础窗口不超过 7,000 ms。原译直拼和以全角逗号拼接取较窄值，须不超过安全宽度的 1.25 倍。前屏以强问号或叹号收尾时排除。[候选与门禁实现](../../../src/translation/domain/display_merge.py) · [边界测试](../../../tests/translation/test_display_merge.py)
- 每批按顺序最多发送 15 个候选句组，可跨章节打包。每组仅附本章以内的相邻前后各一句，以及本组的完整 cue 和候选对。术语表在批顶层按英文命中去重。一次模型请求同时决定是否合并和提供改写，允许一组有多对互不重叠的合并。Pass 1 Refiner 和 Pass 2 共用 v6 风格指令。[批次恢复测试](../../../tests/orchestration/integration/offline/translation/test_display_merge_workflow.py)
- 以实测像素宽度执行单行硬闸，含描边与阴影。检查原中文的规范化数字集合、原译已命中的术语和各类引号、书名号计数，执行 v6 风格及现行渲染的行首行尾规则。使用原中文数值作为守恒基准，避免把英文 `COVID-19` 翻为「新冠」或把 `3.9 million` 写成「390万」误判为丢数。句组任一门禁失败时逐屏保留原译。独立账本 `translation.display-merge-ledger.v1` 绑定 Pass 1 结果、门禁、prompt/schema、测量器、术语表和 Provider 身份。瞬态故障的批次不落账，已写入的成功批次可复用。[门禁测试](../../../tests/translation/test_display_merge.py) · [账本测试](../../../tests/orchestration/integration/offline/translation/test_display_merge_workflow.py)
- 分组使用按出现顺序编号的 `chinese_display_group_id`。组内 cue 连续、词序紧邻、中文逐字一致，来源不得跨说话人或章节。前屏最多按英文最低展示时长借时。组尾按整组计算中文阅读需求，延展最多 500 ms，组长上限 7,000 ms。草稿重读后以同一套规则复算排时。[共享契约](../../../src/archive_core/interfaces/bilingual.py) · [草稿契约测试](../../../tests/archive_core/test_bilingual_contracts.py)

## 投影、配置与工件身份

| 工件 | 现行身份和展示规则 |
| --- | --- |
| 最终双语稿和后处理报告 | `subtitle.final-draft.v2` 与 `translation.postprocessing-report.v5`。报告记录合并、保留、机械回退、批次和像素证据。 |
| 三轨 SRT 和导出报告 | `subtitle.export-report.v2`。中文按展示组写入，时间从组首开始到组尾结束。英文和外挂双语逐屏写入。中文阅读告警归组首 cue。 |
| 渲染计划和 ASS | `subtitle-rendering.plan.v3` 和 `bilingual-ass.dual-style.v3`。每组一条连续 ZH，英文逐屏发射独立 EN。 |
| 质检报告 | `quality_inspection.report.v1` 继续用于历史对比。加入合并对数、覆盖屏占比和机械回退数，现行质检清单标记新版规则。 |

- 翻译阶段通过惰性工厂消费渲染侧的精确字体测量。编排为翻译、渲染和预检透传同一配置。1080p 16:9 安全宽为 1,632 px，等高原生 4:3 按目标画布舍入为 1,282 px。清单显式绑定源视频及测量身份，发布前复核证据。静态复用无需实例化测量器、运行 ffprobe 或下载字体。[编排](../../../src/orchestration/infrastructure/composition.py) · [测量测试](../../../tests/orchestration/integration/offline/rendering/test_composition.py)
- 显示组按组内最大英文行数预留中文垂直位置。英文从两行变成一行时，空白带仍计入布局及像素包络。切片中的 ZH 与切片窗口取交集，并沿用全片确定的高度。[ASS 测试](../../../tests/subtitle_rendering/test_ass.py) · [像素中点测试](../../../tests/orchestration/integration/offline/rendering/test_pixel.py)
- QC 在组首报告中文 SRT 时间偏差，检查展示组并集的来源和一行中文。中文 CPS、数字抽检和 v6 风格按组统计。组内共享的开引号只扫描一次。抽检边界保留完整展示组，并采样 Pass 2 已应用的改动。[风格与数字测试](../../../tests/quality_inspection/test_domain_statistics.py) · [抽检测试](../../../tests/quality_inspection/test_domain_sampling.py)

## 否决方案与验收范围

- 否决反向两屏中文配一屏英文，因为中文内部缺乏声学词锚。首期限制每个展示组两屏，由机械时长及像素上限控制跨屏边界。
- 否决为显示合并增设顶层阶段、拆成额外 Judge/Refiner 调用或为单组失败进行二次压缩。旧生产工件由冲突保护处理。历史报告无须重建，历史目录只剩旧渲染计划时跳过布局指标。
- 工作区离线全量为 4,044 通过。仅导出实施暂存树复测为 **4,041 通过、1 项本地真片回放按门禁跳过、6 项 live 排除**。两轮均有冻结目录写入和外网访问隔离的回归证据，架构边界 33 项通过。合成输入经编排产出分组 SRT 和 R1–R6 全通过的 QC 报告，同进程及新进程静态验证无正式工件写入。[编排交接测试](../../../tests/orchestration/integration/offline/test_display_merge_handoff.py) · [架构边界测试](../../../tests/test_architecture_boundaries.py)
- 后续真片复核使用另行授权的新输出根。验收范围包括真实 Pass 1/Pass 2、复用计数、R1–R7、常驻中文翻屏画面、成片连播和原声核听。分别记录技术验收、语义同步和出版质量。[当前交接](../../../PROGRESS.md)
