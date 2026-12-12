# ADR-0036 发布前只读质检模块与编排预检门禁

2026-12-12（Asia/Shanghai）。状态为**已定案（待实施）**。

本 ADR 收敛并定案发布前质量验收的工程实现与工作纪律，负责**新建只读质检模块 `src/quality_inspection/`**、**`src/subtitle_rendering/` 只读切片渲染复用接口**，以及 **`src/orchestration/` 的预检阶段接入与硬红线拦截改造**。配套的轻量 CLI 命令壳归口至 [ADR-0037](./0037-thin-cli-for-qc-and-render-handoff.md)。

## 背景与目标

现有管线各阶段均产出结构化报告，但在长片验收与版本迭代中存在三类实际痛点：

1. **告警未分级**：致命硬错误（丢词、时间重叠、换人混屏、缺字、超界）与常规软提示混在数百上千条 `warning` 中，无法直观判断能否放行烧录。
2. **人工审文字耗神、盲烧整片成本高**：仅看文本或静帧难以同时核对音画同步、提前剧透、口语节奏、亮底可读性与角标避让；先烧整片再返工耗时过长。
3. **缺少直观可视化与历史对照**：难以一眼看清本次处理与 `output/` 中同视频历史版本之间的分布变化，也容易陷入为个案断句持续微调 `source_chunking v15` 的低效循环。

本方案将“文本/时间轴质检”与“烧录前视觉预览”合并为**单一预检阶段**：在 `srt_export` 结束后、全片 `subtitle_rendering` 之前自动产出**人类友好的可视化 HTML 报告 + 嵌入式带原声烧录切片视频**，由程序拦死硬红线、由人用 3–5 分钟听看切片完成签字放行。

## 架构定位与流水线位置

### 1. 模块边界（遵循 ADR-0008）

依据 [test_architecture_boundaries.py](../../tests/test_architecture_boundaries.py) 的静态导入约束（业务模块间禁止互调，跨模块装配仅限 `orchestration/infrastructure/composition.py`）：

- **新建 `src/quality_inspection/`**（标准 `domain / application / infrastructure / interfaces` 四层）：
  - 只读汇总上游阶段产物与报告，执行硬红线判定、分布指标计算、`output/` 同视频历史只读扫描、确定性抽检选片，以及 `qc_report.json` / `qc_report.html` 生成。
- **扩展 `src/subtitle_rendering/interfaces/`**：
  - 暴露只读切片渲染接口（如 `render_preview_clips`），接收时间区间清单并**100% 复用生产渲染的 ASS 生成、字体校验与 ffmpeg 参数（[ADR-0035](./0035-subtitle-rendering-profile-v2-and-preview.md)）**，确保预览切片与全片成片画面像素级一致，不维护两套渲染逻辑。
  - `subtitle_rendering` 生产阶段本身继续只依赖 `srt_processing_manifest.json`，保持模块解耦。
- **改造 `src/orchestration/`**：
  - 将 `quality_inspection` 加入生产阶段序列 `STAGES`，位于 `srt_export` 之后、`subtitle_rendering` 之前；
  - 由 [composition.py](../../src/orchestration/infrastructure/composition.py) 装配 `quality_inspection` 与 `subtitle_rendering.interfaces` 切片渲染能力；
  - 负责两段式断点停靠、SHA-256 零成本复用、进入 `subtitle_rendering` 前的硬红线拦截，以及全片烧录完成后的 R7 只读刷新。

### 2. 流水线位置与两段式接力

```text
acquisition ─▶ media_download ─▶ (media_derivation) ─▶ transcription ─▶ source_chunking
                                                                               │
     ┌─────────────────────────────────────────────────────────────────────────┘
     ▼
translation ─▶ bilingual_postprocessing ─▶ srt_export
                                               │
                                               ▼（自动衔接）
                        ┌──────────────────────────────────────────────┐
                        │  quality_inspection（烧录前预检阶段）          │
                        │  1. 硬红线 R1–R6 全检 + 全片 ASS/字体/安全区校验 │
                        │  2. 分布可视化 + output/ 同视频历史对比        │
                        │  3. 确定性烧录 ≤13 段高危&连播短视频切片       │
                        │  输出：<workspace>/qc/qc_report.html + clips/ │
                        └──────────────────────┬───────────────────────┘
                                               │
                              默认在此干净退出并释放 .pipeline.lock
                              （人工在浏览器听看切片 3–5 分钟后再放行）
                                               │
                     续跑 target_stage="subtitle_rendering"（上游全复用）
                        ├── R1–R6 任一 FAIL ──▶ 编排 blocked 拦截，拒绝盲烧
                        └── R1–R6 全部 PASS ──▶ 执行全片 subtitle_rendering
                                                      │
                                                      ▼（只读补检，不重烧切片）
                                         刷新 qc_report.html（补全 R7 音画核验）
```

**编排执行规则**：
- 当执行目标为 `target_stage="quality_inspection"` 时，`srt_export` 完成后自动运行 `quality_inspection`，产物落盘后正常退出并释放 `.pipeline.lock`，不在编排内做阻塞式终端交互。
- 无论 R1–R6 是否通过，`quality_inspection` 均完整输出 `qc_report.html`、`qc_report.json` 与切片视频供排查，并在报告及 manifest 中显式记录 `hard_redline_passed: bool`；同时由 `orchestration.interfaces` 在阶段回执或只读摘要接口中直接透出 `hard_redline_passed`、`qc_report_html_path`、R1–R7 汇总以及各阶段真实 `verified / absent / conflict` 盘点视图，供 [ADR-0037](./0037-thin-cli-for-qc-and-render-handoff.md) CLI 薄壳消费而无需解析内部 JSON。
- 当后续续跑（或显式一次授权）进入 `subtitle_rendering` 时，编排先通过既有 SHA-256 校验对前序阶段执行 `verify_reuse`（零重复下载/ASR/翻译/切片），并强制核验 `quality_inspection` 的 `hard_redline_passed == true`；若为 `false`，编排直接 `blocked` 拦截，绝不盲烧全片。
- 全片 `subtitle_rendering` 完成后，编排触发一次只读 R7 刷新（不重烧切片），更新 `qc_report.json` 与 `qc_report.html` 中的 R7 状态，并确保刷新后的产物仍满足 `quality_inspection` 的 SHA-256 `verify_reuse` 校验（避免后续 `verify` 误报 `conflict`）。

## 定案规格

### 1. 硬红线清单（R1–R7，全部 Must = 0）

任一红线命中即判定整份报告顶部为 `FAIL`，列出精确 `cue_id`、时间戳与原因明细：

| 编号 | 红线类别 | 判定内容 | 生效时机 |
|---|---|---|---|
| **R1** | 源词丢失 / 重复 / 错序 | 跨切分、翻译、后处理、SRT 导出核验源词序列完整性，禁止丢词、重复词块或乱序 | 烧录前（拦截） |
| **R2** | 时间轴倒挂 / 重叠 / 非正时长 | 禁止 `end_ms <= start_ms`、相邻 cue 时间倒挂或重叠（注：相邻帧隙 `< 2 帧` 归入分布概览，不作硬红线） | 烧录前（拦截） |
| **R3** | 显式换人或跨章节误合并 | 禁止将不同显式说话人或跨章节内容合并至同一屏字幕 | 烧录前（拦截） |
| **R4** | 中英 1:1 契约破坏 / 空字幕 | 禁止中英字幕条数/ID 错位，或存在空字符串/纯空白字幕 | 烧录前（拦截） |
| **R5** | 字体缺失或静默 Fallback | 全片 ASS 干跑与渲染核验零缺字、零字体静默回退（严格命中 [ADR-0035](./0035-subtitle-rendering-profile-v2-and-preview.md) 指定字体） | 烧录前（拦截） |
| **R6** | 排版超安全区或超行数上限 | 禁止超过 4 行上限（中 ≤ 2、英 ≤ 2）、宽度超出安全区裁切或高度超过 `maximum_subtitle_height` | 烧录前（拦截） |
| **R7** | 成片音画技术异常 | 全片烧录后核验输出色彩范围为标准 limited-range `yuv420p`，且音轨散列与时长和源视频一致 | 全片烧录后（刷新） |

### 2. 可视化 HTML 报告与同视频历史对比

产物统一写入 `<workspace>/qc/`（不触碰上游冻结产物）：
- `qc_report.html`：单页本地自包含 HTML（无外部 CDN 依赖、无后端服务，浏览器直接打开即可阅读与播放视频）；
- `qc_report.json`：结构化指标、红线明细与切片元数据快照，供后续历史对比与离线测试断言；
- `clips/clip_XX_*.mp4`：抽检短视频切片，在 HTML 内通过 `<video controls preload="metadata">` 原地播放。

**页面结构与可视化要求**：
1. **顶部总览栏**：红线总判定（`PASS / FAIL`）与 R1–R7 逐项状态、配置指纹（`chunking` 版本、翻译 Prompt 版本、渲染 Profile 摘要）、核心指标 KPI 卡片（带较历史基线的涨跌角标）。
2. **分布概览可视化**（内联 SVG/Canvas 渲染，**只如实展示分布与对比，不设拍脑袋的绿/黄/红及格阈值**）：
   - 英文时长分布直方图（标出 `< 0.834s` 过短区与 `> 7s` 过长区）；
   - 中文 / 英文 CPS（每秒字符数）分布图；
   - 2 行 / 3 行 / 4 行满屏排版占比堆叠条与帧隙 `< 2 帧` 计数；
   - 孤立功能词尾占比、ADR-0033 风格违规分类柱状图、ADR-0034 后处理触发/改写/回退柱状图。
3. **`output/` 同视频历史对比**：
   - 自动只读扫描 `output/` 下匹配同一 `asset_id` 的历史工作区；
   - 优先读取历史 `qc_report.json`，对尚未生成该文件的旧目录按需只读读取其阶段报告现场计算对比指标，**严禁改写或写入任何历史目录**；
   - 页面提供历史版本下拉切换（默认对比最近一次历史运行），叠加展示分布变化并显式标注两版配置指纹差异。
4. **嵌入式音画抽检卡片流**：每张卡片包含 `<video controls>` 播放器、抽检分类标签、触发原因、时间戳范围、对应中英字幕文本及后处理改动前/后 diff。

### 3. 确定性音画切片抽检规则（无 LLM 参与）

抽检清单 **100% 由程序确定性规则挑选**，不调用 LLM（零额外 token 成本、完全可复现）。所有风险候选 cue 自动向前/向后各扩展约 3 秒上下文并贴齐自然句界；间隔 `≤ 10 秒` 的相邻候选自动合并为同一个连续切片，避免重复切片。

| 类别 | 抽检维度 | 筛选标准 | 配额上限 |
|---|---|---|---|
| **A. 风险定向**<br>（单条 8–15s） | 1. 排版极值 | 最宽中文单行、最宽英文单行、满 4 行字幕 | ≤ 2 条 |
| | 2. 读速 / 闪屏极值 | 最高中文 CPS、最短时长（`< 834ms`）字幕 | ≤ 2 条 |
| | 3. 数字 / 单位跨屏风险 | 正则比对同屏中英文数字集合不一致的 cue（用于快速暴露提前剧透或漏数） | ≤ 2 条 |
| | 4. ADR-0033 风格残留 | 静态扫描命中的禁用标点/破折号/跨屏引号未闭合项；**全片为 0 时不生成切片、不占名额** | ≤ 2 条 |
| | 5. ADR-0034 后处理改动 | 实际发生改写或拆合的后处理窗口 | ≤ 2 条 |
| **B. 观感连播**<br>（单条 30–45s） | 6. 中段连续原声抽检 | **避开全片开头 5 分钟与结尾 5 分钟**（排除开场/收尾非正式演讲内容），将剩余有效正片三等分，按 `asset_id` 确定性各取 1 段连续切片 | 固定 3 条 |

**总预算与短片退化规则**：
- **常规长片（`> 15 分钟`）**：风险定向 ≤ 10 条 + 观感连播 3 条，**全片合计 ≤ 13 条切片，累计时长控制在 3–4 分钟以内**。
- **中等时长（`5–15 分钟`）**：观感连播改按避开头尾各 `10%` 后的有效正片三等分抽 3 条，风险定向规则与总上限不变。
- **短片（`< 5 分钟`）**：跳过抽样与头尾避让，直接烧录整段作为唯一预览切片嵌入 HTML。

### 4. 工作纪律（0 代码）

- **`source_chunking v15` 冻结**：除非出现硬红线级缺陷（R1–R3 丢词、错序、换人泄漏、硬保护失效），否则不再向句法权重表追加个案断句补丁。
- **新片验收短路径**：硬红线 R1–R6 全 0 → 浏览分布可视化与历史对比确认无系统性异常 → 3–5 分钟听看 HTML 音画切片 → 放行全片烧录；对不引发歧义、不闪烁、不失同步的轻微长尾断行直接接受，不即时改规则。

## 明确不纳入本 ADR 的事项

- **拍脑袋预设的 KPI 绿/黄/红及格线**：不提前写死达标阈值，仅如实可视化展示分布与历史涨跌。
- **基于图像算法的自动亮度 / 动态角标检测**：直接通过音画切片肉眼确认，不引入高复杂度图像处理检测代码。
- **专门建设 5 类跨语料黄金留出集**：不单独建库；后续处理无官方稿访谈或老年代素材时随业务自然沉淀回归样本。
- **V1 后处理“孤立功能词尾微调”触发器**：先观察多条视频的真实分布数据再决定是否需要。
- **CLI 命令层封装（`prepare` / `render` 等）**：拆分至 [ADR-0037](./0037-thin-cli-for-qc-and-render-handoff.md) 独立设计与实施。

## 实施拆解与验收标准

实施阶段须满足以下验证（由离线单测与受控真实片段验证覆盖）：

1. **架构边界**：`tests/test_architecture_boundaries.py` 全量通过；`quality_inspection` 与 `subtitle_rendering` 间无直接互调，统一由 `orchestration/infrastructure/composition.py` 装配。
2. **硬红线覆盖**：离线单元测试逐项覆盖 R1–R7 的正常通过与故障拦截（含 R1–R6 失败时仍输出完整 HTML 报告且编排 `blocked` 拦截 `subtitle_rendering`，以及烧录后 R7 刷新）。
3. **切片策略覆盖**：离线单元测试验证 5 类风险定向选片、相邻 `≤ 10s` 合并、观感连播头尾 5 分钟避让、`5–15 分钟` 10% 退化、`< 5 分钟` 整段直出、`≤ 13 条` 总上限及确定性可复现。
4. **只读历史对比与 HTML 产物**：验证扫描 `output/` 同 `asset_id` 历史目录时零写入/零修改历史文件，生成的 `qc_report.html` 为自包含单页且可正常引用相对路径切片视频。
5. **编排两段式复用**：验证跑到 `target_stage="quality_inspection"` 释放锁退出后，再续跑 `target_stage="subtitle_rendering"` 时前序阶段全部 `verify_reuse`（零重复模型/ASR/切片调用）。
