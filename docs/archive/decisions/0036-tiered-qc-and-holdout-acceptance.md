# ADR-0036 发布前只读质检模块与编排预检门禁

2026-12-12（Asia/Shanghai）。**已实施（离线验收通过，真片实测待另行授权；指标口径、确定性内容红线与交互审片台已由 [ADR-0041](./0041-cursor-style-qc-and-local-review-webui.md) 升级替代）**，实施提交 `eeecad7`。命令行交接见 [ADR-0037](./0037-thin-cli-for-qc-and-render-handoff.md)。

## 已确认决策与工件身份

- **质检与渲染边界。** `quality_inspection` 只读汇总上游工件和报告，判定 R1–R4、聚合 R5–R7、计算分布并发布质检工件。`subtitle_rendering.interfaces` 提供 `inspect_render_preflight`、`render_preview_clips` 和 `audit_rendered_media`。全片预检和切片复用生产 ASS、字体校验与 ffmpeg 渲染配置，生产渲染继续消费 `srt_processing_manifest.json`。质检与渲染的跨模块装配由编排负责。[质检实现](../../../src/quality_inspection/) · [渲染实现](../../../src/subtitle_rendering/) · [编排装配](../../../src/orchestration/infrastructure/composition.py) · [ADR-0035](./0035-subtitle-rendering-profile-v2-and-preview.md)
- **两段式接力。** 生产顺序为 `srt_export → quality_inspection → subtitle_rendering`。执行至 `target_stage="quality_inspection"` 后发布报告并释放资产锁，留出人工审片窗口。预检可在红线失败时发布诊断报告，编排只在 R1–R6 全部通过且上游工件通过 SHA-256 `verify_reuse` 时放行全片烧录。成片后只读核验媒体，刷新质检报告和 manifest 的 R7 结果，保持 SHA-256 可复用，切片沿用原件。编排回执透出 `hard_redline_passed`、报告路径和红线汇总。[编排验收](../../../tests/orchestration/unit/test_qc_orchestration.py)
- **本地报告与历史对比。** `<workspace>/qc/` 保存 `qc_report.json`、`qc_report.html` 和 `clips/clip_*.mp4`。HTML 内联样式、脚本和 SVG，浏览器可离线打开，通过相对路径就地播放带原声切片。页首展示红线总判定、逐项状态、版本指纹和指标变化，切片卡片展示抽检原因、时间范围、中英字幕和后处理前后差异。只读扫描输出根及适用的 `output/` 同资产历史工作区，优先读取历史 QC JSON，旧工作区可从阶段报告即时计算。默认对比最近一次历史运行，可切换基线并查看配置指纹与分布差异，历史工件保持只读。[质检实现](../../../src/quality_inspection/)
- **分布只作诊断。** 展示英文时长分布（标出 `< 0.834s` 与 `> 7s`）、中英文 CPS、2/3/4 行排版占比、`< 2 帧` 帧隙计数、孤立功能词尾占比、ADR-0033 风格违规分类，以及 ADR-0034 后处理触发、改写、回退分布。历史涨跌与分桶用于人工判读，放行以硬红线为准。[质检测试](../../../tests/quality_inspection/)

## 硬红线

R1–R7 均要求零命中。命中时在报告中标记 `FAIL`，并在适用时列出 cue ID、时间戳和原因。R1–R6 在全片烧录前拦截，R7 在成片后核验。

| 编号 | 判定 |
|---|---|
| R1 | 源词序列跨分块、翻译、后处理和 SRT 导出保持完整、有序、无重复。 |
| R2 | cue 时长为正，时间轴无倒挂或重叠，时间戳在媒体范围内。相邻帧隙 `< 2 帧` 计入分布。 |
| R3 | 同一屏不得跨显式说话人或章节合并。 |
| R4 | 中英字幕条数和 ID 一一对应，无空字符串或纯空白字幕。 |
| R5 | 全片 ASS 预检精确命中 ADR-0035 指定字体，零缺字、零静默 fallback。 |
| R6 | 中英各最多 2 行、总计最多 4 行，宽度在安全区内，高度不超过 `maximum_subtitle_height`。 |
| R7 | 成片为 limited-range `yuv420p`（`color_range=tv`），音轨数量、散列与时长均和源片一致。 |

## 确定性音画抽检

- **风险定向。** 无 LLM。选取排版极值（最宽中英文单行、满 4 行）、读速或闪屏极值（最高中文 CPS、最短且低于 834ms 的 cue）、同屏中英文数字集合不一致、ADR-0033 风格残留、ADR-0034 实际改写或拆合窗口，每类最多 2 段。ADR-0033 全片零命中时占 0 个名额。风险片段通常为 8–15 秒，候选前后各扩约 3 秒并尽量贴齐自然句界。相邻扩展区间间隔 ≤ 10 秒、合并的风险目标跨度 ≤ 30 秒时合并。
- **连播与总预算。** 超过 15 分钟的长片避开头尾各 5 分钟，5–15 分钟的素材避开头尾各 10%。将有效正片三等分，按 `asset_id` 确定性地各取 1 段 30–45 秒。风险定向最多 10 段，与 3 段连播合计 ≤ 13 段，累计 ≤ 4 分钟。短于 5 分钟时整段烧成唯一预览，跳过抽样与头尾避让。[选片实现](../../../src/quality_inspection/domain/sampling.py)

## 实测症状与否决方案

- **告警量大，单项涨跌缺乏跨片依据。** 否决预设 KPI 绿／黄／红及格线，保留原始分布和同资产基线供人工判断。
- **亮底与角标的影响取决于实际画面。** 生产渲染切片可供人工确认，否决额外增加 V1 图像亮度和动态角标检测的复杂度。预检红线通过后先查分布与历史变化，再听看切片核对同步、提前剧透、节奏、可读性和角标避让，随后人工放行全片烧录。
- **跨语料回归样本随业务沉淀。** 否决单建五类语料的黄金留出库，从后续无官方稿访谈、老年代素材等实际处理积累样本。
- **孤立功能词尾先观测。** 否决 V1 新增孤立功能词尾 Refiner 触发器，待多部真实视频积累分布后再评估。
- **`source_chunking v15` 冻结。** 仅在修复 R1–R3 硬红线缺陷时考虑修改句法权重，例如丢词、错序、换人泄漏或硬保护失效。无歧义、无闪烁且同步正常的轻微长尾断行接受为现行取舍。[分块工作纪律](../../../src/srt_processing/AGENTS.md)

## 验证与验收范围

- **离线验证。** 从仓库根运行 `.venv/bin/python -m pytest tests/ -q -m "not live"`，3,962 通过、1 跳过、6 排除，覆盖质检单元测试和编排集成测试。单独运行 `.venv/bin/python -m pytest tests/test_architecture_boundaries.py -q`，33 通过。[质检测试](../../../tests/quality_inspection/) · [编排测试](../../../tests/orchestration/unit/test_qc_orchestration.py) · [架构边界测试](../../../tests/test_architecture_boundaries.py)
- **受控真片验收待另行授权。** 端到端预览切片生成、浏览器检查、全片连播观看及原声核听均未执行。
