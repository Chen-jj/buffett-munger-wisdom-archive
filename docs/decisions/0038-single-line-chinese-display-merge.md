# ADR-0038 双语展示层「1 中配 N 英」单行合并后处理（Pass 2）与双轨 ASS 投影

2026-12-13（Asia/Shanghai）。状态为**已定案（待实施）**。

本 ADR 定案在现行双语字幕生产链路中引入**展示层「1 中配 N 英」（首期策略锁死 `N ≤ 2`）严格单行中文合并后处理（Pass 2）**，以及配套的 `archive_core` 契约、`translation` 排时与账本、`srt_processing` 三轨导出、`subtitle_rendering` 双轨 ASS/切片/像素预检和 `quality_inspection`（[ADR-0036](../archive/decisions/0036-tiered-qc-and-holdout-acceptance.md)）全链路对齐方案。

---

## 背景与目标

现行管线要求中英字幕严格 1:1 绑定同一 `FinalCueDTO` 时间窗。在演讲与访谈场景中，由于英汉信息密度差异和语序倒置，常出现“同一完整英文句被拆为 2 屏，但对应中文 1 行即可自然说完”的情况，强行 1:1 拆分会造成语序拗口、接缝词冗余（如悬空动词/介词）、短尾碎屏跳动以及数字/并列结构跨屏割裂。

**前置摸底与 10 样本分层盲测证据**（基于最新 `v15` 分块 + `v6` 初译的 2,171 块 / 1,043 句组真实数据，1080p `HarmonyOS Sans SC Medium` 60px 安全宽 `1632px ≈ 27 字`）：
- 在「同源句 + 同说话人 + 同章节 + 停顿 `< 1.5s` + 合并总时长 `≤ 7.0s` + 直接拼接宽 `≤ 1.25×`」门槛下，命中 **194 / 1,043 句组（18.6%）**；推算至约 4.5 小时双集全片（3,832 块）约 **361 句组**。
- 与现有 [ADR-0034](../archive/decisions/0034-conditional-bilingual-postprocessing-judge-refiner.md)（`T1–T8`）触发窗仅重叠 **12 个句组（6.2%）**。
- 对 `Part 1` / `Part 2` 的 `p10 / p25 / p50 / p75 / p90` 共 10 条分层样本执行跨章单步盲测与实片烧录验证：**7 组通过合并（8 对合并窗）、3 组保留 1:1、0 机械拒收**；所有 4 组 Tier 2（原宽 `1.03×–1.17×`）均经自然汉语压缩落回 `0.85×–0.92×` 严格 1 行，实片抽帧确认上行中文位置纹丝不动、下行英文干净翻屏且零字体回退。

**核心目标**：
- 在**不破坏英文声学词锚、不改初译 `v6` 协议、不稀释 ADR-0034 纠错纯度**的前提下，通过极低 Token 成本的 Pass 2 批量后处理，将符合条件的相邻 2 屏合并为**严格 1 行常驻中文 + 2 屏独立英文**；
- 保持单套现行生产链路，全模块一次对齐，不维护旧 Schema 双运行时兼容分支。

---

## 架构定位与模块边界（遵循 ADR-0008）

依据 [test_architecture_boundaries.py](../../tests/test_architecture_boundaries.py) 静态导入约束，业务模块间禁止互调，跨模块装配仅限 [orchestration/infrastructure/composition.py](../../src/orchestration/infrastructure/composition.py)：

1. **不新增顶层 `STAGES` 阶段名**
   - Pass 2 作为 `bilingual_postprocessing` 阶段内部的第二串联步骤（**Pass 1 纠错重切 → Pass 2 单行展示合并**），对外仍发布单一权威草稿 `final_bilingual_draft.json`、报告 `bilingual_postprocessing_report.json` 与 `bilingual_postprocessing_manifest.json`，不破坏 [ADR-0037](../archive/decisions/0037-thin-cli-for-qc-and-render-handoff.md) CLI 的 `prepare / render / verify` 两段式交接。
2. **像素测量与离线只读契约解耦（惰性工厂 Port + Composition 注入）**
   - `translation/application/ports.py` 新增只读端口 `ChineseSingleLineMeasurer`（暴露 `safe_width_px: float`、`measure_width(text: str) -> float`、`identity: Mapping[str, Any]`）及其惰性工厂类型 `ChineseLineMeasurerFactory = Callable[[str], ChineseSingleLineMeasurer]`；
   - `subtitle_rendering/interfaces/` 新增只读工厂 `build_chinese_line_measurer(video_path, *, config_path=None, allow_download=False)`，100% 复用 [ADR-0035](../archive/decisions/0035-subtitle-rendering-profile-v2-and-preview.md) 的 `FfprobeMediaProbe` + `scale_profile` + `ExactFontAdapter`，自动适配标准 16:9（等效 1080p `1632px`）与原生 4:3 窄幅（等效 `1281.6px`）；**默认 `allow_download=False`**，确保离线只读 `verify()` / `inspect()` 路径绝不触发未授权字体下载，且在 `verify()` 命中复用时甚至无需惰性实例化 measurer（直接通过 manifest 中持久化的 `measurer_identity` 校验）；
   - `orchestration/infrastructure/composition.py` 在 `ProductionStage` 中统一透传配置路径（使 `bilingual_postprocessing` 与 `subtitle_rendering` 读取同一套渲染 Profile 预设，如 `cnbc-archive-16x9` vs `clean-16x9`），并将 `build_chinese_line_measurer` 装配注入 `bilingual_postprocessing`；独立调用 `build_bilingual_postprocessing_handler()` 未注入 `measurer_factory` 时在执行 Pass 2 前显式 fail-fast 报错（离线单测注入确定性桩）；
   - 将 `video`（`ArtifactType.SOURCE_VIDEO`）显式纳入 `bilingual_postprocessing_manifest.json` 的 `inputs` 证据映射（与 `srt_processing`、`quality_inspection` 一致），补齐输入绑定与 TOCTOU 复核。
3. **跨模块公共纯逻辑归口 `archive_core`**
   - 为避免 `domain` 违规导入 `infrastructure` 及多模块正则漂移，将以下纯逻辑上收至 `archive_core/interfaces/`：
     - `chinese_display_groups(cues)`（展示组聚合与连续性校验，位于 `archive_core/interfaces/bilingual.py`）；
     - `english_margin_v`、`english_line_pitch`、`chinese_margin_v`（ASS 纯几何高度计算，位于 `archive_core/interfaces/rendering.py`）；
     - ADR-0033 v6 确定性风格扫描与规范化中文数值提取（位于 `archive_core/interfaces/subtitle_text.py` 或同层新纯模块，由 `translation` Pass 2 与 `quality_inspection` 共用）。

---

## 定案规格

### 1. Pass 2 机械候选筛查门槛

Pass 2 在 **Pass 1 产出的最终分组（已完成 `T1–T8` 文本/词界修正与 `T8` 省略）** 上先做确定性预排时，对每对相邻未省略分组 `(g_i, g_{i+1})` 必须同时满足以下全部条件，才进入该句组的 `eligible_pairs`：

1. **物理词序紧邻（不跨 `T8` 省略词）**：`int(g_{i+1}.word_ids[0][1:]) == int(g_i.word_ids[-1][1:]) + 1`；
2. **同源句**：`set(sentence_ids(g_i)) & set(sentence_ids(g_{i+1}))` 非空；
3. **说话人与章节严格隔离**：直接复用 `postprocessing.py` 既有的 `merge_allowed()` 说话人/章节隔离判定（覆盖显式 `speaker_label`、匿名 `speaker_group` 差异与 `SPEAKER_CHANGE` 边界，杜绝匿名换人漏放）；
4. **停顿上限**：`g_{i+1}.start_ms - g_i.base_end_ms < 1500`（ms）；
5. **合并基础总时长上限**：`g_{i+1}.base_end_ms - g_i.start_ms <= 7000`（ms，统一以 `base_end_ms` 为基准，对齐 Netflix / Disney+ / TED 与本仓 `MAX_CHUNK_DURATION_MS = 7000`）；
6. **初筛像素宽度上限**：取两屏原译无逗号直拼与逗号拼接的实测宽度较小值，满足 `min(w_plain, w_comma) <= 1.25 * safe_width_px`（覆盖 Tier 1 `≤ 1.00×` 与 Tier 2 `1.00×–1.25×`）；
7. **合并跨度上限**：首期策略硬锁 `N = 2`；
8. **确定性句末强标点排除**：若 `g_i.chinese.rstrip("”’》）").endswith(("？", "！"))`，机械排除。

凡至少包含 1 个 `eligible_pair` 的完整 `sentence_group` 进入 Pass 2 待发送队列；不含任何候选对的句组零调用、原样透传。

### 2. 单步跨章批量打包与风格单源对齐

- **单步判断+重写（Single-Pass）**：不拆 Judge / Refiner 两步，不传词级时间戳和 `protected_spans`。每个句组一次返回 `action: "keep" | "merge"`；若为 `"merge"`，返回选中且互不重叠的 `merges: [{chunk_ids: [id_a, id_b], chinese_text, reason}]`。
- **允许跨章节顺序打包**：按 `PASS2_BATCH_GROUP_LIMIT = 15` 句组/批打包（4.5 小时全片仅 ~19–25 次轻量请求，较章内打包节省约 2.5 倍请求开销与重复前缀 Token）。每个句组仅附带完整 `cues`、经现有章节边界截断的紧邻前 1 句 + 后 1 句只读上下文（绝不跨章越界读取）及 `eligible_pairs`；整批顶层只附 1 份对全批英文运行 `matched_glossary(...)` 命中的词条。
- **v6 风格规则单源复用（ADR-0033 跨阶段约束）**：
  - 将 `src/translation/domain/postprocessing.py` 中 `refiner_prompt` 的 ADR-0033 v6 规则抽为共享常量 `V6_SUBTITLE_STYLE_RULES`，Pass 1 Refiner 与 Pass 2 Merge 共同引用并进入 manifest prompt 指纹；
  - 显式声明 Pass 2 的唯一规则边界：**仅允许在被选中的单个合并对 `[id_a, id_b]` 内部按汉语自然语序重组与去重**，严禁将合并对之外的相邻屏信息挪入，且**禁止合并后在句尾留下悬空半句主语/助动词**（例如 10 样本试跑中发现的 `g5` 句尾悬空 `，美联储会`）。

### 3. 机械硬验收、零重试回退与账本/容错语义

Pass 2 收到单批有效响应后，对批内每个句组独立执行确定性机械验收；**单句组任一门禁不通过仅将该句组无损静默回退原 1:1，不做二次重试，不影响同批其他句组**：

1. **结构与边界校验**：`chunk_ids` 必须精确匹配该句组 `eligible_pairs` 中某一项（长度严格为 2），且组内所有选中对的 `chunk_ids` 互不重叠；
2. **严格 1 行像素硬闸**：`measurer.measure_width(chinese_text) <= safe_width_px`（按当前视频实际目标画布与 `HarmonyOS Sans SC Medium` 实测，含描边与阴影包络，超 1 像素即拒）；
3. **语义与标点守恒（复用 `archive_core` 公共规则）**：
   - **数字守恒**：对比**合并前两屏原中文**与**合并后中文**的规范化数值集合（复用 `quality_inspection` 同源数值解析），要求合并前原中文中的数值集合不得丢失（天然避免 `COVID-19 → 新冠` 与 `3.9 million → 390万` 误杀）；
   - **术语守恒**：原两屏原译中已命中的 `matched_glossary` 目标词不得在合并后改丢；
   - **成对引号/书名号守恒**：合并前后 `“`、`”`、`‘`、`’`、`《`、`》` 各自出现次数必须严格相等（防止破坏跨屏引号闭合）；
4. **ADR-0033 v6 确定性风格门禁**：调用 `archive_core` 公共 v6 扫描器（带 `1,000` / `401(k)` / `10-Q` 等既有白名单豁免），叠加 `has_forbidden_leading_ellipsis(chinese_text, "chinese", 0)` 强门禁（拦截非法句首 `…`，防止下游 `layout.py` 抛 `LayoutError`）；
5. **账本与瞬态容错语义（对齐初译 `TranslationWorkflow`）**：
   - Pass 2 使用独立批次账本（schema `translation.display-merge-ledger.v1`），缓存键绑定 Pass 1 输出分组指纹、`PASS2_POLICY_VERSION`（含门禁规则版本）、Pass 2 prompt/schema 指纹、`measurer.identity`、术语表 SHA-256 与 provider 身份；
   - **瞬态 Provider 故障（超时/断网/限流）不落账**，抛 `TranslationProviderFailure`，支持断点续跑重试该批（已完成批次命中账本零调用）；仅当收到有效响应后才落账，并按句组执行机械验收与静默回退。

### 4. 展示组感知排时（`trial()` / `final_cues()` 无状态可重算）

为确保 `BilingualPostprocessingWorkflow.verify()` / `reuse` 的核心不变量 `final_cues(saved_groups) == draft.cues` 保持严格成立，并防止合并中文导致组内前屏向后乱借静音隙：

- `Group` 新增字段 `chinese_display_group_id: str | None = None`；
- `trial()` 与 `final_cues()` 显式感知 `chinese_display_group_id`：
  - **组内非末屏（`c_i`）**：仅按英文最小显示时长 `minimum_duration_ms` 决定是否借时，**不因共享中文长度申请 `extension_ms`**，保持英文屏间停顿不被侵占；
  - **组末屏（`c_{i+1}`）**：按**整组总基础时长** `last.base_end_ms - first.start_ms` 核算共享中文阅读时长需求，并在 `min(maximum_extension_ms(...), 7000 - (last.base_end_ms - first.start_ms))` 范围内最多延展 500ms（确保合并组总显示时长硬锁 `≤ 7000ms`）；
- `diagnostics` 中的 `chinese_cps` / `chinese_length` 按展示组评估（不再按单屏短时长对共享中文误报）。

### 5. 数据契约与全链路下游投影

#### 5.1 `FinalCueDTO`、`FinalBilingualDraftDTO` 与后处理报告
- `FinalCueDTO` 新增字段 `chinese_display_group_id: str | None = None`（格式 `dg1..dgM`，按出现顺序递增；未合并屏为 `None`）；`FinalBilingualDraftDTO.schema_version` 升级为 `subtitle.final-draft.v2`（原位覆盖，历史 v1 工件走 `artifact_conflict`）。
- **DTO 强不变量**（`__post_init__` 与 `validate_against_inputs` 强制校验）：
  1. 相同 `chinese_display_group_id` 的 cue 必须**在 `cues` 中物理连续**且**词序紧邻**（不跨 `omitted_cues`），成员数 `≥ 2`（契约兼容 `N ≥ 2`，首期策略生成 `N = 2`）；
  2. 同组所有 cue 的 `chinese_text` 必须逐字节一致；
  3. 同组所有 cue 的并集词范围必须共享连续源句链、满足说话人与章节隔离，且组总显示时长 `group[-1].final_end_ms - group[0].start_ms <= 7000`。
- `bilingual_postprocessing_report.json` 升级为 `translation.postprocessing-report.v5`，新增 `display_merge` 区块记录 `policy_version / candidate_group_count / merged_group_count / merged_pair_count / kept_group_count / rejected_fallback_group_count / batch_count / provider_calls / groups`（每组含合并前/后文本、实测像素宽、回退原因），供 `reuse` 复核与 `quality_inspection` 消费。

#### 5.2 SRT 导出与报告（`src/srt_processing/`）
- `english.srt`：按 `draft.cues` 逐屏导出；
- `chinese.srt`：按 `chinese_display_groups(draft.cues)` 按组导出（同组 2 屏合并为 1 条 `[first.start_ms, last.final_end_ms]`）；
- `bilingual.srt`：退化投影为按 `draft.cues` 逐屏导出（每条为 `cue.chinese_text + "\n" + cue.english_text`，防止外挂播放器重叠乱跳）；
- `SrtProcessingWorkflow.execute()` 同步更新 `chinese.srt` 往返解码校验，升级 `projection = "authoritative-display-groups.v2"` 与 `codec.identity["serialization"] = "logical-lines-display-groups.v2"`；
- `SrtExportReportDTO` 升级为 `subtitle.export-report.v2`：`summary` 扩展为 `{"cue_count", "chinese_group_count", "warning_count"}`；`reading.chinese_cps` / `reading.chinese_length` 按展示组评估，`validate_against_draft()` 对该两类告警按组时间窗 `[first.start_ms, last.final_end_ms]` 与组首 `cue_id` 校验。

#### 5.3 ASS 双轨渲染、切片裁剪与像素预检（`src/subtitle_rendering/`）
- `subtitle_rendering/application/inputs.py`：`load_render_inputs()` 对 `chinese.srt` 改按 `chinese_display_groups(source.cues)` 逐组校验条数、时间与文本（解除原先 1:1 硬锁）。
- `RenderCueDTO` & `SubtitleRenderPlanDTO`（升级 `SUBTITLE_RENDER_PLAN_SCHEMA_VERSION = "subtitle-rendering.plan.v3"`）：
  - `RenderCueDTO` 新增 `chinese_display_group_id: str | None` 与 `chinese_margin_v_english_lines: int`（同组取 `max(len(en_lines))`；未合并屏等于自身 `len(en_lines)`）；
  - `SubtitleRenderPlanDTO.validate_against_subtitle_plan()` 强制校验展示组 ID 一致、同组 `len(chinese_lines) == 1`、同组 `chinese_text_sha256` 一致及 `chinese_margin_v_english_lines == max(len(en_lines))`；
  - `RenderSummaryDTO` 保持 `chinese_line_counts` 按屏统计，新增 `display_merge_group_count` 字段。
- `layout.py` & `preview.py`（`inspect_render_preflight`）：
  - `build_render_plan` 与 `inspect_render_preflight` 先按展示组求出每组 `max_en_lines`，再传入 `layout_cue`；
  - 凡属于展示组的 cue，硬断言 `len(chinese.break_offsets) == 0`（严格 1 行）；
  - `layout_cue` 使用 `archive_core/interfaces/rendering.py` 的 `english_line_pitch(style)`，将 `(max_en_lines - len(english.metrics)) * english_line_pitch(style)` 纳入 `block_height` 与 `expected_bounds.top`（同步纳入 `safe_area.contains()` 检查），确保 `EN1=2行、EN2=1行` 时 `pixel.py` 在 `EN2` 中点校验总高度包络零误报。
- `ass.py`（升级 `ASS_SERIALIZATION_VERSION = "bilingual-ass.dual-style.v3"`）：
  - 全片 `encode` 遍历 `chinese_display_groups(plan.cues)`：每组发射 **1 条连续 `ZH` 事件**（`start = first.ass_start_ms`, `end = last.ass_end_ms`, `marginv = chinese_margin_v(style, max_en_lines)`）+ **N 条独立 `EN` 事件**，跨屏零闪黑；
  - `Pysubs2AssCodec.validate()` 逐组核对 `len(zh_events) == len(display_groups)` 与 `len(en_events) == len(plan.cues)` 及往返文本/时间/`marginv`；
  - `encode_clip(window=(clip_start, clip_end))`：`ZH` 的 `marginv` **严禁在切片内重算**，一律复用全片预计算的 `chinese_margin_v_english_lines`；跨边界 `ZH` 时间窗先按展示组 `[group_first.start_ms, group_last.end_ms]` 与 `[clip_start, clip_end]` 求交再平移。

#### 5.4 只读质检对齐（`src/quality_inspection/`，兼容历史对比）
- **保持 `quality_inspection.report.v1` 不升版本号**（确保 `LocalHistoryScanner` 与所有历史 `qc_report.json` 无缝对比），仅以增量可选字段扩展 `kpis` / `distributions`。注：对未生成 `qc_report.json` 且仅残留旧 `subtitle_rendering_plan.json`（v2）的历史目录，沿用既有 `_historical_layout()` 静默跳过布局指标的退化行为（其余 KPI 仍照常对比），不保留 v2 解析分支。
- **硬红线更新**：
  - **R2**：`chinese.srt` 按 `chinese_display_groups` 校验连续、无重叠、与组时间窗一致，报错定位至组首 `cue_id`；
  - **R3**：除逐屏校验外，新增按展示组并集 `word_ids` 校验禁止跨章节、混说话人或跨 `SPEAKER_CHANGE`；
  - **R4**：校验 `draft.cues` 展示组连续性与同组中文一致性，`english.srt` & `bilingual.srt` 严格对齐 `draft.cues`，`chinese.srt` 严格对齐 `chinese_display_groups`；
  - **R6**：对属于合并展示组的 cue，新增硬断言 `chinese_line_count == 1`。
- **统计、风格扫描与切片抽检修复**：
  - `scan_adr0033_style_violations()` 按 `chinese_display_groups` 去重扫描（彻底消除同组双倍计数与跨屏开引号 `“` 重复入栈导致的 `unclosed_cross_cue_quote` 假阳性）；
  - 中文 CPS 分布、数字/单位跨屏一致性与 `_reading_targets()`（最高中文 CPS）均按 `chinese_display_groups` 聚合计算；
  - `_postprocessing_diffs()` 按展示组去重拼接 `after_chinese` 并同时承接 Pass 1 与 Pass 2 改动记录；
  - `sampling.py` 的 `_risk_bounds` / `_continuous_bounds` 边界吸附不拆散完整中文展示组，并将 Pass 2 实际合并窗口纳入“后处理改动”抽检池（全片切片总上限仍 `≤ 13 条`）；
  - `html_report.py` 扩展百分比/pp 渲染集合，正确展示新增 KPI（合并对数、合并覆盖屏占比、Pass 2 机械回退数）。

---

## 明确不纳入本 ADR 的事项

- **反向「中长英短（2 中配 1 英）」**：收益低且缺少中文内部切屏声学锚点，明确不做。
- **无时长上限的任意跨屏合并**：坚持 `gap < 1.5s` 且基础总时长 `≤ 7.0s`、延展后总时长 `≤ 7.0s`。
- **Pass 2 门禁失败二次压缩重试**：单句直接无损回退原 1:1，控制 Token 成本与复杂度。
- **修改初译 v6 协议或 `source_chunking v15`**：保持初译 1:1 稳定基线与分块冻结纪律。
- **保留旧 Schema（`final-draft.v1` / `render-plan.v2` / `ass.v2`）双运行时兼容分支**：保持单套现行生产链路，历史产物通过 `artifact_conflict` 保护。

---

## 实施拆解与验收标准

1. **契约与公共纯逻辑（`archive_core`）**：
   - 升级 `FinalCueDTO` / `FinalBilingualDraftDTO`（v2）、`SrtExportReportDTO`（v2）、`RenderCueDTO` / `SubtitleRenderPlanDTO`（v3）、`ASS_SERIALIZATION_VERSION`（v3）；
   - 新增 `chinese_display_groups`、纯几何 `english_margin_v / english_line_pitch / chinese_margin_v` 以及共享 v6 风格扫描与数值解析；
   - 单测覆盖展示组连续性、词序紧邻（禁止跨省略词）、同组文本一致、跨人/跨章/超 7s 拦截及 v1 历史工件拒绝。
2. **测量端口与编排注入（`subtitle_rendering` + `translation` + `orchestration`）**：
   - 实现 `build_chinese_line_measurer(..., allow_download=False)`（覆盖 16:9 与 4:3 窄幅）与 `ChineseLineMeasurerFactory` 惰性端口；
   - `bilingual_postprocessing_manifest.inputs` 纳入 `video`，`ProductionStage` 统一透传配置并装配注入；
   - 单测验证 `verify()` 离线零 `ffprobe` / 零下载，`tests/test_architecture_boundaries.py` 全量通过。
3. **Pass 2 批量后处理与展示组排时（`translation`）**：
   - 抽离 `V6_SUBTITLE_STYLE_RULES` 共享常量；改造 `trial()` / `final_cues()` 感知展示组；
   - 实现候选筛查（复用 `merge_allowed()`）、跨章 15 组打包、单步 Schema 解析、严格 1 行/数字/术语/引号/v6/句首 `…` 机械验收、零重试回退与独立账本（瞬态错误不落账可续跑）；
   - 离线单测验证 `final_cues(saved_groups) == draft.cues` 复用闭环、重叠对消解、超宽 1px/漏数/引号失衡/非法 `…` 回退、瞬态故障续跑零重复调用。
4. **SRT 导出与 ASS 渲染（`srt_processing` + `subtitle_rendering`）**：
   - 更新 `chinese.srt` 按组导出、`bilingual.srt` 退化导出、`SrtExportReportDTO` v2、`load_render_inputs()` 按组校验 `chinese.srt`；
   - 实现 ASS 1 条常驻 `ZH` + N 条独立 `EN`、`max_en_lines` 垂直锁定与 `expected_bounds` 空白带包络、`encode_clip()` 跨组裁剪；
   - 单测显式覆盖 **`EN1=2行、EN2=1行`** 下的 `layout_cue`、`ass.validate`、`pixel.py` 中点帧校验与 `encode_clip()` 一致性。
5. **只读质检对齐（`quality_inspection`）**：
   - 同步 R2/R3/R4/R6、按组去重风格扫描（含跨屏开引号 `“` 合并用例不误报 `unclosed_cross_cue_quote`）、按组 CPS/数字抽检、`_postprocessing_diffs` 去重、不拆散展示组的切片边界吸附及 HTML 百分比 KPI；
   - 离线单测验证历史 `quality_inspection.report.v1` 对比零破坏。
6. **全仓回归与受控实测**：
   - 仓库根运行 `.venv/bin/python -m pytest tests/ -q -m "not live"` 全量通过；
   - 在本轮另行授权的受控真实片段上核验 Pass 1 + Pass 2 执行、同进程/新进程 `verify_reuse` 零新增调用、`qc_report.html` R1–R6 全 PASS 及实片音画复核。
