# ADR-0034 双语后处理按条件局部审校与受限修订重构

2026-12-10（Asia/Shanghai）。状态为**已实施，技术验收通过**（2026-12-09 起草，2026-12-10 完成阶段一离线交付与两场冻结干跑、阶段二 v15 Part 1 三章节切片 `r1`/`r2` 真实试跑及 `adjust_boundary` 整句放权修复）。本 ADR 替代 [ADR-0012 §2–3](0012-bilingual-translation-postprocessing.md#2-2026-11-07-nb-09-编辑生成修订取代机械触发方案) 中的全量 180 词分批重编策略，保留并演进其确定性排时、硬校验、先扣额度持久化账本与唯一权威稿契约；全片长篇真实审校、成片烧录、原声核听与出版签字仍待后续另行验收。

## 背景

2026-11-07（NB-09 D2）将双语后处理改为“按 180 源词 / 50 cue 全量分批，对所有句子开放自由重切与中文重写”，当时主要出于两个历史背景：① 上游英文分块仍停留在早期“逗号优先”版，切分质量不稳；② 旧版机械触发策略强制要求候选“消除空帧/CPS 告警才采纳”，导致高拒收率并逼出拆坏语义的改稿。

截至 2026-12-09，前提已发生根本变化：

1. **上游英文分块已演进至 `english-typed-cue-dp.v15`**（经 ADR-0013 / 0023 / 0026 / 0028–0032），系统性覆盖了句法软硬附着、说话人分段与换人保护、标点长停顿切分、末端短块救援、跨词域名及数字量级硬保护。CNBC 2020 两场 v15 产物（Part 1 共 1,674 块、Part 2 共 2,158 块）中，`>84 字符` 与 `>10,000 ms` 均为 0 条，句内短残块（`<834 ms`）仅余 6 / 12 条。
2. **现行全量重编出现明显的职责越界与反噬**：
   - **反向破坏上游好分块**：在 `output/cnbc-2020-coco-full-20261117/` 两场全量实测中，Part 2 初分块 `>84 字符` 为 0 条、`>7 秒` 仅 1 条，经现行后处理自由重切后暴涨至 45 条 `>84 字符`（最高 121 字符）与 23 条 `>7 秒`；两场各自发生 178 / 194 次单块内再拆（例如将 61 字符完整块劈成 `G. Jane also, who is | the vice chairman...`）。
   - **契约漂移冲突**：现行 [merge_allowed()](../../../src/translation/domain/postprocessing.py#L110-L125) 仍停留在 11.7 口径，未校验 `speaker_group` 与 `BoundarySource.SPEAKER_CHANGE`，且禁止任何跨句非完整末句合并——会直接拒收 v15 `_allow_short_lead` 合法产出的 5 处 Part 2 块（如 `k1668: "Yeah. if they're buying it back because it's fashionable,"`），哪怕模型原样保留初稿也会报错。
   - **高成本低收益且引入回归**：Part 1+2 初译共 107 批，现行后处理因 180 词小批膨胀至 243 批 / 261 次串行调用（含 17 批因漏词 2–72 词触发重试）；约 47% 仅做同义措辞微调，且在 NB-12 中反而由后处理引入 `c69`「每天」提前 4 秒、`c66/c69`「每份 8 盎司」窄化为「8 盎司装」等退化。
   - **载荷冗余与隐式串行耦合**：每个 180 词小批重复携带整章 `readonly_context`、三份重复英文、`video_sha256`、`analyzed_sentence_ids`、内部 DP `policy` 及数百条 `trial[].issues`；右到左原地修改 `groups` 造成批次强串行耦合。
3. **现行全覆盖校验阻塞出版省略需求**：[PROGRESS.md TODO](../../../PROGRESS.md#L66-L72) 要求支持长停顿前孤立犹豫起头块（如 `So` / `And`）的整条省略与可追溯记录，而现行 `proposed_words == window_words` 与 `FinalBilingualDraftDTO` 校验不允许显式省略。

因此，需要重新界定双语后处理的职责边界：

- **默认关闭「精致校对」开关（本次重构目标）**：后处理不再做无差别的二次全量翻译或全量重切，改为**程序确定性体检 → 按条件局部触发 → Judge（评审）与 Refiner（修订）分离 → 程序硬校验与不退化护栏 → 确定性统一排时定稿**。
- **预留「精致校对」开关（P2 待办，本次不实施）**：写入 [PROGRESS.md](../../../PROGRESS.md#L62-L65)；架构与 manifest 身份预留扩展位，日后开启时可对全量句子开放纯语义/语用审校、措辞润色及更充分的受控重切。
- **纯中文表达风格取舍归还初译**：口语填充音、口误重起、标点风格等不改英文块的取舍，由独立讨论稿 [ADR-0033](../../decisions/0033-initial-translation-spoken-style-guidelines.md) 在初译侧推进，不由默认后处理全量兜底。

## 备选与取舍

1. **维持全量 180 词自由编辑，仅靠调 prompt 约束（已否决）**。成本仍为初译 2.4 倍，且实践已证明仅靠 prompt 劝告无法阻止模型过度合并、随手拆块和同义改写扰动。
2. **完全禁止后处理重切（路径 A，暂不选为默认）**。架构最简，但无法兜底上游机器分块的极少数长尾盲区（例如 Stanza 句法误解析导致的句内短残块、超 84 字/超 10 秒残余或中文超两行容量）。
3. **采用触发式「戴镣铐的局部微调」+ Judge/Refiner 分离（路径 B，本 ADR 方案）**。
   - **不触发高噪音指标**：明确排除 `short_gap`（459 / 713 条）、`chinese_length > 16` 单行软目标（589 / 903 条）、普通 `english_cps > 20`（276 / 582 条）以及独立完整短句 `<834 ms`（10 / 22 条，如 `Yeah.`、`No.`）。
   - **按触发原因精确授权限**：结构/容量类硬残余才授予「重切 + 重译」权限；纯中文读速或显性语义漏项仅授予「重译」权限，且**从 Judge 的决策树和输出 Schema 中物理移除 `adjust_boundary`**，从机制上杜绝越权改边界。
   - **评改分离**：Judge 专注判错与给指导（默认 `keep`），仅非 `keep` 且需改写的窗口才调 Refiner，大幅减少无效调用与误改。
   - **程序硬护栏托底**：Refiner 任何破坏硬约束或引入新退化的边界修改一律程序拒收，重试失败则安全回退保留初译。
4. **是否在本次同时实现 P2「精致校对」开关（已否决）**。纯语义与语用全量审校的评测基准和成本边界需另行验证，本次先做实“开关关闭”的默认局部触发架构，并确保 Scope Planner 与 manifest `identity` 预留清晰接入位。

## 决策

### 1. 四阶段解耦架构（预留「精致校对」扩展位）

后处理重构为顺序清晰、各窗互不依赖的四阶段管线：

```text
入口校验与只读预排时（trial）
  ↓
1. Scope Planner（范围与权限规划）
   - 默认模式（polished_review=false）：程序按触发规则筛出局部窗口并赋予最小权限集
   - 远期 P2（polished_review=true，未启用）：全片规划，开放全量语义/润色权限
  ↓
2. Judge（评审 LLM，按触发窗独立运行）
   - 读取本窗不可变初稿 + 精简上下句 + 唯一触发原因 + 权限匹配的决策树与 Schema
   - 产出结构化裁决：keep / omit / revise_text / adjust_boundary（受窗口权限 Schema 约束）
  ↓
3. Refiner（修订 LLM，仅对 Judge 判为需要改稿的窗口运行）
   - Judge 判 keep：0 次 Refiner 调用
   - Judge 判 omit 且 next_cue 无需调整衔接：程序直接执行省略，0 次 Refiner 调用
   - 其余情况：按 Judge 指导在窗口权限内生成候选，并立即过单窗硬校验 + 不退化护栏
  ↓
4. 全局确定性排时、总检与唯一权威稿发布
   - 合并所有窗口结果 → 全片单次按需借时（PTS）→ 总不变量复验 → 发布 draft / report / manifest
```

- **彻底解除右到左串行耦合**：每个触发窗口仅基于**不可变的初译稿**与**前后固定 N 句只读上下文**（推荐前 3 句、后 2 句，不跨 section 时仅取邻句而非整章全发）构造输入，彻底去掉 `reversed(windows)` 对右侧已改 `outer_neighbors` 的隐式依赖。各窗口输入与缓存键完全独立，默认顺序执行即可复现，同时天然支持未来按窗并发。
- **模式身份显式绑定**：后处理 `identity` 显式记录 `review_mode: "conditional_local"`（预留未来 `"polished_full"`）及完整触发策略版本与阈值，确保不同模式产物绝不互相误复用。

### 2. 默认模式（开关关闭）的触发规则与最小权限矩阵

基于入口只读预排时（含合法借时上限）与确定性初筛，对每个 chunk / 完整句组判定是否触发送审；**同一窗口命中多条规则时，允许动作权限取并集**。

| 编号 | 触发规则（纯程序判定） | 判定口径 | 授予权限 | CNBC 2020 实测规模（Part 1 / Part 2） |
|---|---|---|---|---|
| T1 | **`english_length > 84`** | 英文 Unicode 字符数 `> 84` | `adjust_boundary` + `revise_text` | v15：0 / 0 |
| T2 | **`base_duration > 10000 ms`** | 基础时长 `base_end_ms - start_ms > 10000`（放宽至 10 秒以兼容短句救援 2 合法产生的 7–10 秒块） | `adjust_boundary` + `revise_text` | v15：0 / 0 |
| T3 | **句内短残块 `< 834 ms`** | `base_end_ms - start_ms < 834` **且**所属原句被切分为 `≥ 2` 块（排除 `Yeah.`、`No.` 等单块完整短句） | `adjust_boundary` + `revise_text` | v15：6 / 12 |
| T4 | **中文超两行安全容量** | `chinese_half_units(zh) > 2 × 2 × CHINESE_LINE_TARGET_UNITS`（即 `> 32` 单位 / `> 64` 半单位，对应现行单行 16 单位目标的两倍） | `adjust_boundary` + `revise_text` | 11.17 初译：8 / 2 |
| T5 | **借时后 `chinese_cps > 10`** | 经合法最大借时后的实际中文读速 `> 10 CPS`（`1000 * half_units > 2 * 10 * final_duration_ms`） | **仅 `revise_text`** | 11.17 初译：22 / 45 |
| T6 | **数字 / 百分比 / 货币显性缺失** | 英文含阿拉伯数字、货币符号（`$`/`€`/`£`）、百分号（`%`/`percent`）或量级词（`thousand`/`million`/`billion`/`trillion`），但对应中文块完全缺失数字与中文数词（`0-9` 及 `零一二两三四五六七八九十百千万亿半几`） | **仅 `revise_text`** | 11.17 初译：1 / 4（实捕 Part 1 `k386` 漏 `1929`、Part 2 `k737` 漏 `9/11`） |
| T7 | **术语表硬命中漏译** | 英文块按现行 `TERM_MATCH_VERSION` 命中默认术语表条目，但中文块未出现对应 `target` 译名 | **仅 `revise_text`** | 11.17 初译：15 / 13（含旧中点差异；实捕 Part 2 `k123` 漏 `Berkshire`） |
| T8 | **候选犹豫起头省略** | 独立完整短块仅含常见起头连词/语气词（不区分大小写及尾逗号：`so`、`and`、`well`、`now`、`uh`、`um`、`yeah`），`base_duration < 834 ms` 且至下一块静默间隙 `≥ 1500 ms` | `omit`（+ 必要时 `revise_next_text` 仅调下一屏中文衔接） | v15：4 / 0（精确命中 `PROGRESS.md` 记录的 4 例） |

**明确不触发的指标**（仍按实写入最终报告 `diagnostics`）：`short_gap`（`< 2` 空帧）、`chinese_length > 16` 单行软目标、普通 `english_cps > 20`、以及独立完整短句 `< 834 ms`（未命中 T8 者）。

#### 窗口划分规则
- **普通触发窗（T1–T7）**：以触发 chunk 所属的**完整句组**（`sentence_group`，保证原句与跨句合块完整不拆）为独立审查窗。若相邻触发窗归属同一句组则自动合并，权限取并集。
- **犹豫起头省略窗（T8）**：包含「候选犹豫起头块 + 紧随其后的首个完整句组（提供语用衔接上下文）」，其中后一句组的边界始终锁定不可重切，仅允许在需要时微调其首块中文衔接。
- **窗口重叠处理**：若 T8 的后一句组同时自身命中 T1–T7，合并为一个复合窗口，先判定是否省略候选块，再按该后一句组的实际权限执行审校/修订，避免两个窗口修改同一句组。

### 3. Judge 评审规则与权限隔离机制

Judge 采用**按权限裁剪的 prompt + 严格 JSON Schema**，绝不向无重切权限的窗口暴露重切说明或枚举值：

1. **含 `adjust_boundary` 权限的窗口（命中 T1–T4 之一）**：
   - Schema 允许 `decision` ∈ `{"keep", "revise_text", "adjust_boundary"}`（若同时含 T8 则另含 `"omit"`）。
   - 发送完整保守评审决策树：
     1. **默认 `keep`**：只有确有明确阅读或观感损伤、且存在明显更优方案时才判改。
     2. **优先不动边界**：若仅靠在不丢信息前提下精炼中文即可解除超长/超速问题（如 T4 中文超两行），优先判 `revise_text`。
     3. **同时满足三条件才判 `adjust_boundary`**：
        - 当前确有超长、超时、句内短残块、明显句法割裂或中英语序死结；
        - **同一源句内**存在更自然的语义切点（完整从句、标点、完整意群，不拆人名、数字与量级、域名、否定与限定范围、紧密修饰关系）；
        - 预期新分组满足字幕基本规格（英文正常 `≤ 84` 字符、时长 `0.83–7` 秒、不跨说话人/章节/长停顿、不拆硬保护跨度，且不为了消空帧或凑字数平衡拆坏语义）。
     4. **无明显更优解则必须 `keep`**，宁可保留残余告警，不做带副作用的折腾。
2. **仅含 `revise_text` 权限的窗口（仅命中 T5–T7，未命中 T1–T4）**：
   - Schema 仅允许 `decision` ∈ `{"keep", "revise_text"}`。
   - **完全移除 `adjust_boundary` 相关决策树条款与切分说明**。Judge 只判断：
     - T5（`chinese_cps > 10`）：中文是否存在冗余书面语/翻译腔可在**零信息损失**前提下精炼；若已足够简练则判 `keep`。
     - T6（数字缺失）：是真漏译/跨屏错位（判 `revise_text`），还是合理意译（如 `COVID-19` →「新冠」，判 `keep`）。
     - T7（术语未命中）：是漏用标准术语（判 `revise_text`），还是上下文义项不匹配（判 `keep`）。
3. **仅含 `omit` 权限的窗口（仅命中 T8）**：
   - Schema 仅允许 `decision` ∈ `{"keep", "omit"}`，并附带布尔字段 `adjust_next_chinese` 与简短 `reason`。
   - 判断标准：结合下一句内容，区分“仅起犹豫过渡/组织语言作用的填充连词”（判 `omit`，且说明下一句是否需要微调衔接词）与“承载实质因果、转折或独立回答含义的词”（判 `keep`，如表实质因果的 `So`）。

#### Judge 与 Refiner 的 Provider、额度与回退规则
- **Provider**：Judge 与 Refiner 复用同一已配置的 translation provider，不引入额外 provider 或自动 fallback。
- **Judge 额度（每触发窗最多 1 次）**：调用前先持久化扣减账本额度；**每个触发窗 Judge 只执行一次、不重试**。若 Judge 返回格式/Schema 非法、越权动作或出现不可恢复异常，该窗不进入 Refiner，直接安全回退保留原初译并在报告中记录 `retained_initial_draft=true` 与具体错误原因（若属瞬态 provider 失败中断流程，恢复时保留该已扣额度，不重置）。
- **Refiner 额度（每触发窗一共最多 3 次，含失败重试）**：仅在 Judge 判为需要修订且不能由程序直执省略时进入；每次调用前先持久化扣减额度，因格式错误、硬规则或路径 B 不退化护栏失败时带明确错误信息重试，总尝试上限 **3 次**；耗尽仍无合格稿则安全回退保留原初译并记入报告。

#### 载荷瘦身（Judge 与 Refiner 共用）
- 彻底移除 `video_sha256`、`analyzed_sentence_ids`、内部 DP `policy` 全量字典、`trial[].issues` 泛化告警列表，以及多份重复英文文本；
- 仅传入：本窗唯一触发原因与关键实测数值、本窗各 chunk（`id`、英文、初译中文、基础/借时后时长）、仅需重切权限时才传词表（`id`、`text`、`start_ms`、`end_ms`）与 `protected_spans`、窗口前后精简只读上下文（前 3 句、后 2 句，不跨 section）、本窗命中的 `glossary` 与 `annotations`。

### 4. Refiner 修订、硬校验与不退化护栏

Refiner 按 Judge 的结构化指令（`decision`、`target_chunk_ids`、`guidance`）与窗口权限执行：

- **仅 `revise_text` 模式**：Refiner 只接收 `chunk_id` 与对应英文/初译，只需返回被修改的 `{chunk_id, translated_text}`（Delta 格式），**严禁输出或改动任何 `word_ids`**，从根源消灭漏词重试。
- **`omit` 模式**：
  - 若 Judge `adjust_next_chinese == false`：程序直接执行省略，**0 次 Refiner 调用**；
  - 若 `adjust_next_chinese == true`：Refiner 仅按 `revise_text` 模式微调下一屏首块中文，不改边界。
- **`adjust_boundary` 模式**：Refiner 在指定源句内返回新的 `{first_word_id, last_word_id, translated_text}`（以及本窗内若有显式省略的 `omitted_word_ranges`）。

#### 单窗验收关卡（Refiner 返回后、最终排时前立即执行）
1. **结构与事实硬规则（所有模式强制）**：
   - 源词覆盖守恒：已上屏词 ∪ 显式省略词 == 窗口全部源词（连续、有序、无重复、无越界）；
   - `protected_spans` 不可拆分；
   - **同步修复 `merge_allowed` 与 chunking v15 契约**：补齐 `speaker_group`、`BoundarySource.SPEAKER_CHANGE` 及未知说话人桥接保护；允许原样保留上游已合法生成的 `_allow_short_lead` 跨句首块（不再因“未覆盖完整末句”误拒）。
2. **路径 B 不退化硬护栏（仅在边界实际发生变化时强制）**：
   - **限定同源句内微调**：不得新创造跨原句合并，不得跨章节/跨说话人，不得合并跨越 `≥ 1500 ms` 标点长停顿；
   - **禁止新造硬违规**：
     - 禁止新造 `english_length > 84`（若原句本来就有 `> 84`，新结果最大长度不得大于原最大长度）；
     - 禁止新造 `base_duration > 10000 ms`（且若原句所有块均 `≤ 7000 ms`，禁止新造 `> 7000 ms`）；
     - 禁止新造 `< 834 ms` 的句内短残块（若原句本有 `< 834 ms` 短残块，新结果短残块数量不得增加且总短缺时长不得恶化）；
     - 不得产生时间重叠或越出媒体边界。
   - **违规处理**：任一硬规则或护栏不通过即拒收本次候选，将明确错误原因反馈给该窗 Refiner 重试（Refiner 每窗一共最多执行 3 次、含失败重试，先持久化扣额度再调用）；仍无合格稿则**安全回退保留该窗原初译**，报告中标记 `retained_initial_draft=true`。

### 5. 显式省略的公共契约与最终排时

- **唯一权威排时不变**：所有窗口落定后，程序统一从 `canonical words` 重建所有保留 cue 的英文与 `start_ms` / `base_end_ms`，按现行规则（最多向后借 500 ms、保留 2 实测空帧、不越 7 秒与媒体尾、不提前 `start_ms`）计算 `final_end_ms`，并全片复验单调无重叠与残余 `diagnostics`。
- **可追溯的显式省略记录**：在 `FinalBilingualDraftDTO`（`archive_core`）新增可选/默认空的 `omitted_cues` 字段（每项记录 `word_ids`、`sentence_ids`、`english_text`、`initial_chinese_text`、`initial_chunk_ids`、`start_ms`、`end_ms`、`reason`）。
  - `validate_against_inputs()` 校验：`cues` 词集 与 `omitted_cues` 词集互不相交，二者按原词序合并后**精确等于** `source_alignment` 全部源词（严格区分“显式省略”与“意外漏词”）。
  - 下游 `srt_processing` 导出三份 SRT 与 `subtitle_rendering` 烧录仅投影 `cues`，`omitted_cues` 不上屏但完整保留溯源。

## 影响范围

- `src/archive_core/interfaces/bilingual.py`：为 `FinalBilingualDraftDTO` 增补 `omitted_cues` 契约与全词覆盖守恒校验（相应升级或明确 schema 兼容版本）。
- `src/translation/domain/postprocessing.py`：重构为 Scope Planner 触发规则、按权限裁剪的 Judge/Refiner Prompt 与 Schema、同步 v15 的 `merge_allowed`、单窗硬校验与路径 B 不退化护栏。
- `src/translation/application/postprocessing.py`：实现四阶段独立窗口执行流、Judge/Refiner 持久账本（保留先扣额度语义）、`review_mode` 身份绑定、无串行耦合与统一最终排时发布。
- `src/srt_processing/` 与 `src/subtitle_rendering/`：仅核对对 `FinalBilingualDraftDTO` 新字段的只读校验兼容性，不改分块算法、导出投影逻辑或视觉渲染规则。
- `tests/translation/`、`tests/archive_core/`、`tests/orchestration/integration/offline/translation/`：迁移与新增覆盖触发矩阵、权限隔离、不退化护栏、v15 `_allow_short_lead` 保好、省略溯源、账本恢复与零写复用的离线测试。
- `src/translation/AGENTS.md` 与 `src/archive_core/AGENTS.md`：实施完成时同步契约文档。
- **明确不改动**：`transcription` 源词与词时间、`source_chunking` 分块算法、初译 prompt（由 [ADR-0033](../../decisions/0033-initial-translation-spoken-style-guidelines.md) 独立推进）、P2「精致校对」全量模式实现（仅预留架构与 `review_mode` 扩展位）。

## 复现与验收标准

### 1. 基线输入与冻结工件

1. **CNBC 2020 v15 两场分块基线**（只读输入）：
   - `output/adr0032-acceptance-20261209/published-v15/cnbc_2020_part1/source_chunks.json`（1,674 块）
   - `output/adr0032-acceptance-20261209/published-v15/cnbc_2020_part2/source_chunks.json`（2,158 块）
2. **CNBC 2020 2026-11-17 真实初译与旧后处理对照基线**（只读对照，用于离线测算 T4–T7 触发行为与对比回归）：
   - `output/cnbc-2020-coco-full-20261117/cnbc_2020_part1/` 与 `part2/`
3. **NB-12 冻结短片基线**（97 句 / 165 块，只读对照）：
   - `output/orchestration-integration/NB12-20261113-frozen-source-v1/cnbc_2000_morning-ch6-7/`

### 2. 复现与验证步骤（分两阶段执行）

1. **阶段一：代码与架构验收（0 次真实 LLM 调用，实施交付必选）**：
   - 运行 `.venv/bin/python -m pytest tests/ -q -m "not live"` 须全部通过。
   - 必交自包含回归测试覆盖：
     - **触发矩阵精确性**：T1–T8 各条正反例（含 `base_duration = 9500 ms` 不触发、`10001 ms` 触发；独立完整短句 `< 834 ms` 不触发 T3；`short_gap` / `chinese_length = 20` / `english_cps = 22` 不触发；借时后降回 `≤ 10` 的中文 CPS 不触发 T5）；
     - **权限物理隔离**：仅命中 T5–T7 的窗口，其 Judge 请求 prompt 不含重切规则且 Schema 仅允许 `keep` / `revise_text`；若 fake provider 尝试返回 `adjust_boundary` 或改动 `word_ids`，程序立即拒绝；
     - **评改分离与省调用**：Judge 判 `keep` 或 `omit`（且 `adjust_next_chinese=false`）时，Refiner 调用次数严格为 0；
     - **路径 B 不退化护栏**：验证 Refiner 将原本合规块合并成 `> 84` 字符、`> 7000 ms`、或新造 `< 834 ms` 句内残块、或跨说话人/`SPEAKER_CHANGE`/长停顿时被程序拦截并消耗重试额度，3 次均不合法则安全回退原初译；
     - **v15 契约保好**：构造与 Part 2 `k1668` 等价的 `_allow_short_lead` 跨句首块，验证原样保留不会触发 `prohibited merge`；
     - **显式省略与溯源**：验证 `So`（240 ms + 2,361 ms 停顿）省略后进入 `omitted_cues`、SRT 导出不包含该条、总源词守恒通过，同时对照实质因果 `So` 判 `keep` 完整保留；
     - **独立窗口与账本恢复**：验证 Judge 严格每窗最多 1 次（格式非法直接回退原初译不重试）、Refiner 严格每窗一共最多 3 次（含失败重试），中断恢复后不重置 Judge/Refiner 额度、篡改账本报错、旧 `bounded-bilingual-editorial.v4` 产物不会与新 `conditional_local` 静默混用、有效正式复用零调用零改写。
   - **两场冻结输入只读规划干跑（0 外部调用）**：对 CNBC 2020 两场基线运行 Scope Planner 干跑，输出实际触发窗口清单、各规则命中数、权限分布与预期调用量上限，确认 95%+ 正常块不触发。此阶段全部通过即完成离线技术验收，不强制触发真实外发。
2. **阶段二：Prompt 真实效果验收（待阶段一通过后，按干跑触发窗数量另行取得外发授权再执行）**：
   - 不重跑转录、英文分块或初译，仅复用既有冻结初译，在独立新目录单独运行**后处理阶段**；
   - 按用户放行范围择一执行：
     - **最省方案**：仅跑 NB-12 冻结短片（97 句，预计个位数至十来次请求）；
     - **充分对照方案**：复用 CNBC 2020 Part 1 既有初译跑一次局部后处理（预计约 40 个触发窗），一次性实测代表反例（`k386` 漏 `1929`、4 例犹豫起头、句内短残块、`chinese_cps > 10`）与假阳性对照；
   - 记录真实 Judge / Refiner 调用次数、各类决策分布、回退次数及与旧全量后处理的逐例对照；技术验收与语义/听看复核分开记录，不以结构通过冒充出版质量通过。

### 3. 可观察的通过条件

- **未触发块 100% 原样保好**：未被 T1–T8 命中的 95%+ 正常块，其 `word_ids`、英文文本与中文初译**零改写**（彻底消除无差别措辞抖动与反向破坏）。
- **零新增容量/时长退化**：对比初分块，`> 84` 字符块数、`> 7000 ms` 块数、`> 10000 ms` 块数与句内 `< 834 ms` 短残块数均**严格不高于初分块**（杜绝旧版 Part 2 从 0 条 `> 84` 暴涨至 45 条的问题）。
- **代表反例与显性线索有效命中**：
  - v15 Part 1 四例犹豫起头候选（`k394 So`、`k501 And`、`k786 And`、`k1093 So`）全部进入 T8 审核队列，Part 2 无误报；
  - 11.17 初译基线中的显性漏译反例（Part 1 `k386` 漏 `1929`、Part 2 `k737` 漏 `9/11`、Part 2 `k123` 漏 `Berkshire`）均被 T6/T7 精准筛出；假阳性样例（如 `COVID-19` →「新冠」）在真实试跑中由 Judge 判 `keep`；
  - v15 Part 2 的 5 处 `_allow_short_lead` 合法块（`k1317`、`k1528`、`k1668`、`k1810`、`k1817`）全部保好不被拒收。
- **总调用量大幅下降**：真实试跑下，后处理总 LLM 调用数（Judge + Refiner）显著低于现行全量模式（现行 Part 1+2 为 261 次；新模式预期下降 60% 以上）。

### 4. 不能退化的行为与保好样例

- **唯一权威稿与下游投影一致**：三份 SRT 与 ASS 仍严格消费同一 `final_bilingual_draft.json`，英文正文与源词时间锚点零改写；
- **硬保护与说话人边界零击穿**：ADR-0023 / 0026 说话人守卫、ADR-0028 长停顿切点、ADR-0029 域名硬保护、ADR-0031 数字量级硬保护全部保持；
- **容错与零写复用不变**：任意窗口重试耗尽均安全回退原初译不崩溃；同进程与独立新进程复用严格保持零 provider 调用、零文件改写。

## 已确认决策与边界说明（2026-12-10）

1. **T8（候选犹豫起头省略 + `omitted_cues` 溯源）**：确认随本 ADR 同步实施，一次性完成 `FinalBilingualDraftDTO` 公共契约演进。
2. **T4（中文超两行安全容量）**：确认为 `> 32` 单位（`> 64` 半单位，即两倍 `CHINESE_LINE_TARGET_UNITS`）。
3. **Provider 与执行次数上限**：确认 Judge 与 Refiner 复用同一 provider；每触发窗 Judge **仅执行 1 次**（不重试，失败直接安全回退保留原初译），Refiner **一共最多执行 3 次**（含失败重试，耗尽安全回退保留原初译）。
4. **T6（数字显性缺失）匹配范围**：确认覆盖阿拉伯数字、货币符号（`$`/`€`/`£`）、百分号（`%`/`percent`）及量级词（`thousand`/`million`/`billion`/`trillion`），不展开英文普通拼写数词。
5. **分阶段验收与授权边界**：确认采用「阶段一离线代码/架构验收 + 0 调用干跑」与「阶段二可选单阶段真实试跑（复用既有冻结初译、不重跑上游，按干跑触发窗数另行决定是否放行 NB-12 短片或 Part 1 对照）」两阶段方式。本 ADR 标注「已接受」仅表示设计定案，实际编码拆解（由开发负责人 agent 拆成任务并派发子 agent）与阶段二真实外发均须另行取得用户明确授权。

## 实施与验收记录（2026-12-10）

1. **阶段一离线交付与 0 调用干跑**：
   - 完成 `OmittedCueDTO` 与全源词守恒校验（`archive_core`）、四阶段解耦重构（`Scope Planner → Judge → Refiner → 全局确定性排时`）、T1–T8 最小权限与物理裁剪、Judge 1 次 / Refiner 最多 3 次先扣额度账本、v15 `merge_allowed` 同步、路径 B 不退化护栏、P2 `polished_review` 身份隔离及 7 类离线回归，完整离线 **3380 passed, 1 skipped, 6 deselected**。
   - 只读冻结基线 0 调用干跑：`published-v15`（占位中文仅源侧）Part 1 / Part 2 触发 `10 / 12` 窗（Part 1 四例 T8 全命中，Part 2 `T8=0` 且 5 处 `_allow_short_lead` 全部通过）；11.17 初译基线触发 `52 / 76` 窗（精准捕获 `k386`、`k737`、`k123`，窗外块 `90.93% / 90.82%` 零改动）。
2. **阶段二真实切片试跑与 `adjust_boundary` 整句放权修复**：
   - 用户放行以 `published-v15/cnbc_2020_part1` 三章节切片（`sec18 + sec19 + sec26`，63 句 / 131 块）执行真实试跑（`codex-cli-chatgpt` / `gpt-5.6-sol`）。
   - 首轮（`output/adr0034-stage2-v15-slice-20261210/`）：初译 4 次、后处理 5 次（Judge 2 + Refiner 3），`win1`（`k34` `So`）直接省略并写入 `omitted_cues`；`win2`（`k112` `It's been moved`）因 Judge 仅在 `target_chunk_ids` 填写单块而未纳入同句相邻块被护栏拦截并安全回退。
   - 按用户方案修复 `_editable_indices()`：Judge 判 `adjust_boundary` 时自动将目标块所属完整源句放权给 Refiner 重切，保留句外锁定、路径 B 护栏与 `revise_text` 单块边界，补齐离线回归并复验 **3380 passed**。
   - 复跑 `r2`（`output/adr0034-stage2-v15-slice-20261210-r2/`，0 次新初译调用）：后处理共 **3 次调用**（Judge 2 + Refiner 1）、**0 次回退**，`k34` 省略并从三份 SRT 剔除，`s57`（`k112..k116`）1 次修订重切为 4 块（`c111` `"It's been moved and seconded"` 1,340 ms），句内 `<834 ms` 残块由 `1 → 0`；同/新进程复用均 0 调用 0 写文件。
3. **保留未验收项**：以上仅验证管道技术交付，未执行全片长篇实跑、视频烧录、原声核听与人工出版签字（`r2` 中 `c112`/`c113` 存在口语重说轻微重复用词）。
