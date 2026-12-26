# ADR-0045 切块前人审疑难冲突备注透传与下游翻译 LLM 语境决断

2026-12-21（Asia/Shanghai）。**状态：提议草案（Proposed，不纳入 ADR-0044 实施范围，待独立评审获准后再动下游模块）。**

> 关联文档：[ADR-0044](../archive/decisions/0044-local-asr-fusion-arbiter-and-pre-chunking-gate.md)（上游双路 ASR 自动裁判与切块前核听闸门）、[ADR-0043](../archive/decisions/0043-semantic-chunking-pause-guardrails-and-downstream-hardening.md)（语义切块与展示起点继承）、[ADR-0041](../archive/decisions/0041-cursor-style-qc-and-local-review-webui.md)（双轨质检引擎与本地交互审片台）。

---

## 一、背景与动机

在 ADR-0044 的真实人工原声核听验收中，发现一类**仅凭 3–6 秒局部音频人耳也难以 100% 拍板**的残余疑难冲突，典型形态包括：
- 含背景噪声、快速连读或生僻历史/财经专名典故（例如 `Smoot-Hawley.` 斯姆特-霍利关税法、`Creator with` 《独立宣言》原文）；
- 口语吞音导致的细微数字/虚词分歧（例如 `5% or 60%` vs `5 or 6%,`），脱离前后多段语义仅听短音频难以判断合理性；
- 审片人在切块前核听台（`pre_chunking`）遇到此类条目时，目前只能在“强行盲选一项”或“阻断流水线”之间二选一，缺少把**不确定性线索与人工备注**交给下游拥有整章语境的翻译 LLM 协助决断的机制。

---

## 二、核心设计原则与职责红线

1. **上游锁定时间轴，下游只做语境消歧（禁止反向篡改时间轴）**：
   - 切块前核听阶段（`transcription_fusion → source_alignment`）仍负责产出**唯一确定、单调合法的英文词序列与毫秒时间轴**（严格满足 `R1`/`R2` 契约）；
   - 当人工将某条冲突标记为 **`defer_to_llm`**（附人工备注 `note`）时，上游闸门视该条为“已处理”予以放行，采用最安全默认英文读数（优先官方/Parakeet 共识）锁定 `source_alignment.json`，**严禁下游翻译 LLM 反向修改上游词数或时间轴**。
2. **只读注解单向透传（遵守 ADR-0008 模块边界）**：
   - 所有跨模块契约字段定义在 `src/archive_core/interfaces/`，上游 `src/transcription/` 仅写入只读审计注解，`src/srt_processing/` 原样随句/块携带（或按 `sentence_id` 索引），`src/translation/` 在构造翻译 prompt 时只读消费。
3. **可选英文字幕联动（严格显式审计）**：
   - 首期仅让翻译 LLM 依据整章上下文 + 人工备注 + 三方候选（Whisper / Parakeet / 官网稿）产出更准确的**中文译文**并记录决断理由，同时在最终 QC 报告（`qc_report.json` / WebUI）中高亮该句供终审一眼复核；
   - 若未来希望同步修正英文字幕显示文本，须作为**译后审校建议（`review_overlay`）**由人工一键确认，绝不在翻译阶段静默覆盖已验证英文源词。

---

## 三、建议契约与分模块改动范围（后续立项）

### 1. `src/archive_core/interfaces/`
- **`FusionReviewDecisionDTO`（`review.py`）**：
  - 扩展 `action` 允许值新增 `"defer_to_llm"`；
  - 复用 `note: str | None` 记录人工听感备注（如“听不清是 6% 还是 60%，结合上下文判断”）。
- **`SourceAlignmentDTO`（`transcription.py`）**：
  - 新增只读注解模型 `FusionDisputeNoteDTO`（挂靠于 `source_alignment.json` 的 `dispute_notes` 或统一 `annotations` 扩展，schema 版本升级留证）：
    - `note_id: str`
    - `word_ids: tuple[str, ...]` / `sentence_id: str`
    - `start_ms: int`, `end_ms: int`
    - `selected_default_text: str`
    - `whisper_text: str`, `parakeet_text: str | None`, `official_text: str`
    - `reviewer_note: str`
    - `trigger_codes: tuple[str, ...]`
    - `source_decision_id: str`

### 2. `src/webui/`（`pre_chunking` 核听台）
- 在切块前核听卡片新增快捷键/按钮 **`[L] 留备注交翻译 LLM 决断`**，弹出/聚焦备注输入框，落盘 `action="defer_to_llm"` 与 `note` 至 `fusion_review_decisions.json`，放行 `transcription_fusion` 闸门。

### 3. `src/transcription/`（`source_alignment` 阶段）
- `apply_fusion_review_decisions()` 处理 `action == "defer_to_llm"`：保持默认推荐文本与时间轴不变，将对应三方候选、人工备注及落位 `word_ids` / `sentence_id` 写入 `SourceAlignmentDTO`，并记录 `EventCode` 审计事件。

### 4. `src/srt_processing/`（仅透传，不改切块算法）
- 将命中的 `FusionDisputeNoteDTO` 按 `word_ids` / `sentence_id` 映射挂靠到对应的 `SourceChunkDTO`（只读元数据，不参与切块打分或边界计算）。

### 5. `src/translation/`（初译与 Pass 1/Pass 2 消费）
- 当当前翻译块（chunk）携带 `dispute_notes` 时，在 prompt 中注入结构化参考段：
  - 展示默认英文词、Whisper/Parakeet/官网三方候选以及人工备注；
  - 要求 LLM 结合前后整章上下文给出最合理的中文译法，并在结构化输出中返回 `dispute_resolution`（所采信候选 + 一句话依据），写入 `translation_result.json` 供 QC 报告与终审复查。

### 6. `src/quality_inspection/`
- 在 `qc_report.json` 与审片台中对包含 `dispute_resolution` 的字幕块自动打标（如 `deferred_fusion_dispute`），方便人工在最终审片台快速抽查 LLM 决断结果。

---

## 四、验收标准（待实施时执行）

1. `action="defer_to_llm"` 放行 `transcription_fusion` 闸门，且 `source_alignment.json` 满足 `R1`/`R2` 100% 单调与完整审计链；
2. 无 `dispute_notes` 的普通句子/块对 `src/translation/` prompt **零改动**（零额外 token 成本、零回归）；
3. 在含历史疑难样例（如 `Smoot-Hawley.`、`Creator with`、`5 or 6%,`）的离线对照测试中，翻译 LLM 能正确利用备注与上下文产出准确译文并输出可追溯的 `dispute_resolution`；
4. 严格通过 `tests/test_architecture_boundaries.py` 与全量非 live 单测。
