# ADR-0032 带标点弱依附降档与状语从句优先级修正

2026-12-09（Asia/Shanghai）。状态为**已接受**。用户已确认「定案版方案 A + B1」及下述自包含回归测试与验收标准；实施与真实运行另待授权。

## 背景

在现行英文源语分块策略 `english-typed-cue-dp.v14`（提交 `3c683d6`）中，切点优先级依次为：高影响结构（`level 2`）＞ 一般句法依附（`level 1`，不论是否带标点）＞ 超短块（`<834 ms`）＞ 普通无标点词间（`grade 2`）＞ 纯标点（`grade 1`）＞ 好从句边界（`grade 0`）。 [现行评分实现](../../src/srt_processing/domain/chunking.py#L97-L126)

这种层级存在两类同源的结构性错位：

1. **带逗号的弱依附（`level 1`）被排在无标点普通词间（`grade 2`）之前。** 句法规则无法穷举所有固定搭配和习惯短语（如 `at least`、`most of you`、`as long as`、`narrowed down`），其内部落在 `level 0 / grade 2`。当长句因容量（84 字符）或时长（7 秒）被迫切分、且句中没有更干净的纯标点或从句边界时，评分器宁可避开带有 `clause.relative`（非限制性定语从句）或 `attachment.adverbial`（副词短语）标签的逗号，强行切入无标点短语内部。例如 Part 1 `s293` 切在 `to, at | least partially,`，Part 1 `s337` 切在 `Initiative, which most of | you haven't heard of`。 [独立审查证据](../../output/nb24-independent-chunk-review-20261202/证据附录.md#L27-L45)
2. **状语从句好边界（`clause.adverbial`）被动词补语强罚分（`predicate.complement`）压制。** [stanza_chunking.py](../../src/srt_processing/infrastructure/stanza_chunking.py#L353-L361) 本意已将状语从句与补语分支互斥，但在两层嵌套（`VP` 补语从句本身以 `if / when` 状语开头）或相邻拼接（插入状语从句结束时紧接主句 `that` 补语起点）时，同一边界会同时带有 `clause.adverbial` 与 `predicate.complement`。由于 `predicate.complement` 属于 `level 2`，好从句边界被直接淹没，导致 Part 1 `s421` 切在 `prior | to the virus arriving`、Part 1 `s287` 切在 `put up | the next slide`、Part 2 `s965` 切在 `said, | or whoever it was," If...`。

## 备选与取舍

1. **为固定短语写死词表或硬保护（已否决）。** 只能逐条打补丁，覆盖面窄且维护成本高，无法解决通用的逗号 vs 无标点词间错位。
2. **将带标点 `level 1` 直接等同纯标点 `grade 1`（已否决）。** 全量首轮对照显示变动从 36 句扩大到 50 句，会与更干净的插入语收尾逗号争抢切点（如 Part 1 `s62` 提前切进 `which we didn't ask for,` 前端，Part 1 `s675` 扰动域名块边界）。因此必须把降档后的切点置于**纯标点（`grade 1`）与无标点普通词间（`grade 3`）之间（`grade 2`）**，仅在被迫与无标点普通词间竞争时优先尊重标点。
3. **对全部 10 类 `level 1` 带标点一刀切（已否决）。** 其余 8 类 `level 1` 在当前两场基线标点处命中为 0，但其中 `attachment.quantity`（[stanza_chunking.py](../../src/srt_processing/infrastructure/stanza_chunking.py#L456)）专门标在枚举逗号后以防止拆散数字列表。按明确结构类别放行，避免误伤这类规则。
4. **逗号定语从句区分「主语内嵌型」的方式：纯 `domain` 查 `span.last`（方式 1）vs 适配器树层父链判定（方式 2）。** 全量 65 处逗号定语从句中，Part 1 `s193`（`my dad, | who..., was employed`）与 `s258`（`Bill Martin, | who..., testified`）因从句嵌在主语 `NP` 内、后接主句谓语，切在前逗号会把主语留在上屏、破坏观感与中文译序。方式 1 仅查 `relative` span 右端是否紧接 `subject.predicate`，对主谓间夹副词或并列主语存在盲区；用户选择**方式 2**——在仓库自有适配器 `stanza_chunking.py` 沿父链直接判定主语内嵌并输出证据标签（不修改第三方 `stanza` 库或模型），代价为升级解析器 `ranking` 身份并离线重跑本地固定 Stanza 模型。
5. **`attachment.adverbial` + 标点是否叠加空帧门槛。** 全量 9 处变动中，8 处均有 4–35 空帧的真实气口；唯一紧连的 Part 2 `s886`（`pay dividends, | too then...`，40 ms / 1 帧）经溯源系上游编辑破折号剥离导致 `too` 后标点丢失（官网原文 `too — (laughs) —`，ASR 原文 `too, then`）。用户确认**直接全量纳入 `attachment.adverbial` + 标点**，不在该规则上耦合音频空帧门槛。
6. **是否连同放开全部带标点 `predicate.complement`（B2，暂搁置）。** 放开全部带标点 `predicate.complement` 会将影响面翻倍至 71 句并新切出首轮短块 `I mean,`，本轮只纳入纯标签冲突修复 **B1**（仅 9 处增量变动，零退步且同时修正了 Part 2 `s641`）。

## 决策

### 1. 适配器层：标出主语内嵌型非限制性定语从句（方式 2）

在 [stanza_chunking.py](../../src/srt_processing/infrastructure/stanza_chunking.py#L332-L343) 识别到 `clause.relative` 时，保持既有 `evidence.relative.comma` / `evidence.relative.no-comma` 与 `SyntaxSpan(..., "relative")` 不变；同时沿父链判定主语内嵌：

- 从该定语从句 `SBAR` 节点向上沿连续名词短语节点（`_NOMINALS = {"NP", "NML", "NX", "QP"}`，不跨 `PP` / `VP` / 子句）攀升至顶层名词短语 `top_np`；
- 若 `top_np` 的父节点是子句节点（`S`、`SINV`、`SQ`），且同一父节点中位于 `top_np` **右侧**的兄弟节点包含谓语成分（`VP` 或有限动词标签 `_FINITE_TAGS = {"MD", "VBD", "VBP", "VBZ"}`），则在定语从句起点边界额外附加证据标签 `evidence.relative.subject-embedded`。
- 不修改第三方 `stanza` 库、不更换模型文件；适配器 `ranking` 身份由 `typed-constituency-relations.v10` 升级为 `typed-constituency-relations.v11`。

### 2. 领域评分层：按明确类别降档带标点弱依附并修正 `clause.adverbial` 冲突

保留适配器输出的全部结构与标点证据，只调整 [chunking.py](../../src/srt_processing/domain/chunking.py#L97-L127) 中的纯函数 `_structural_level(relations)` 与 `_ordinary_grade(relations)`（因此第一轮 DP、短块合并、重切、超时救援、完整句合块与末端救援自动共享同一口径）：

1. **B1（状语从句不被 `predicate.complement` 压制）**：
   - 在 `_structural_level(relations)` 中，若同一边界同时包含 `clause.adverbial` 与 `predicate.complement`，则忽略该处的 `predicate.complement` 强罚分，但**继续检查其余全部强依附**（`subject.predicate`、`noun.infinitive`、`connector.after` 以及 `clause.relative` + `evidence.relative.no-comma`）。
   - 若无其余强依附或不可降档的 `level 1` 关系，则 `_structural_level` 返回 `0`，`_ordinary_grade` 因命中 `_GOOD_RELATIONS` 返回 `0`。`clause.adverbial` 与 `connector.after` 共存的边界（如 `and | if`）仍保持 `level 2`。
2. **定案版方案 A（两类明确带标点弱依附降档至 `grade 2`）**：
   - 其余 8 类 `level 1` 关系（`attachment.quantity`、`attachment.nominal-of`、`attachment.coordination`、`attachment.scope`、`attachment.frequency`、`attachment.temporal`、`attachment.adjectival`、`noun.clause`）**永不降档**，出现任一即返回 `level 1`。
   - 当无 `level 2` 且无上述 8 类 `level 1` 时：
     - `clause.relative` 仅在同时具备 `punctuation`、`evidence.relative.comma` 且**不含** `evidence.relative.subject-embedded` 时降为 `level 0`；否则保持 `level 1`（或无逗号时为 `level 2`）。
     - `attachment.adverbial` 在具备 `punctuation` 时降为 `level 0`；无标点时保持 `level 1`。
3. **复用既有四档普通边界槽位（不改动 `SCORE_FIELDS` 结构）**：
   - `_ordinary_grade(relations)` 仅在 `_structural_level(relations) == 0` 时生效：
     - `0`：命中 `_GOOD_RELATIONS`（好从句边界，含 B1 修正后的 `clause.adverbial`）；
     - `1`：纯 `punctuation`（不带降档弱依附的标点边界）；
     - `2`：带 `punctuation` 且带有降档弱依附（`clause.relative` 或 `attachment.adverbial`）的边界；
     - `3`：默认普通无标点边界（`ordinary`、`phrase.preposition` 及未知标签）。
   - 由此形成严格的全局排序：
     `level 2 ＞ 闪现(<250 ms) / 其余及无标点 level 1 ＞ 超短块(<834 ms) ＞ 无标点普通词间(grade 3) ＞ 带标点降档弱依附(grade 2) ＞ 纯标点(grade 1) ＞ 好从句(grade 0)`。
   - 降档后 `level == 0` 的切点本身带有 `punctuation` 或 `clause.adverbial`，自动兼容既有 `pause_reward()` 与 `_resplit_grade()` 规则。

### 3. 策略身份升级

[chunking_policy.py](../../src/srt_processing/domain/chunking_policy.py#L38-L71) 同步升级：
- `version`: `english-typed-cue-dp.v14` → `english-typed-cue-dp.v15`
- `boundary_ranking`: `...v8` → `...v9`（反映普通默认档 `3` 与降档标点弱依附 `grade 2`）
- `ordinary_default_grade`: `2` → `3`
- `SCORE_FIELDS` 字段顺序保持不变。

## 影响范围

- `src/srt_processing/infrastructure/stanza_chunking.py`：新增主语内嵌定语从句证据 `evidence.relative.subject-embedded` 与 `ranking` 身份 `v11`。
- `src/srt_processing/domain/chunking.py`：更新 `_structural_level()` 与 `_ordinary_grade()`。
- `src/srt_processing/domain/chunking_policy.py`：升级策略版本、`boundary_ranking` 与 `ordinary_default_grade`。
- `tests/srt_processing/` 与相关编排/契约测试：更新策略身份、`_ordinary_grade` 预期及新增定向正反例测试。
- `src/srt_processing/AGENTS.md`：实施完成时同步模块契约说明。
- 不修改源词文本、词 ID、词时间、硬保护范围、上游融合/句界逻辑、翻译模块或第三方 `stanza` 依赖。

## 复现与验收标准

### 1. 基线输入与冻结工件

以提交 `3c683d6`（策略 `english-typed-cue-dp.v14`）验收产出的 CNBC 2020 两场工件为基线，输入对齐与媒体边界 SHA-256 保持只读不变：

| 场次 | `source_alignment.json` SHA-256 | `media_boundary.json` SHA-256 | v14 块数 / 告警数 |
|---|---|---|---|
| Part 1 | `8103da173f6f6d6411587cdb13af5e11cfc4b5581925605cc47ceba2c5c7a72c` | `9cc5700dff11239a33b1d8fd31c6488c64178780ac3cff77c8cb0cafd6b3de39` | 1,675 / 739 |
| Part 2 | `c332caefdcccce60680de1dede98f00261474ee0f93ef46e97204cf1016516b5` | `6caabbf08bd28baa4b0be0905d90cad66efd9855cb4f29719c86f6303c0c8230` | 2,159 / 1,330 |

基线计划与回执见 [v14 Part 1 回执](../../output/adr0030-0031-acceptance-20261209-8nwwsz/v14-part1-receipt.json) 与 [v14 Part 2 回执](../../output/adr0030-0031-acceptance-20261209-8nwwsz/v14-part2-receipt.json)。

### 2. 复现与验证步骤

1. **定向与自包含离线回归测试**：在实施分支将本轮讨论的代表反例与保好样例沉淀为常驻 `tests/srt_processing/` 的自包含离线回归测试（使用固定词时间与等价句法树构造，不依赖外置大工件），并运行 `.venv/bin/python -m pytest tests/ -q -m "not live"` 须全绿通过。必交回归用例至少覆盖：
   - **非主语逗号定语从句（正例）**：`Part 1 s337`（`...Nuclear Threat Initiative, | which most of you haven't heard of...`）、`Part 1 s412`（`...buy at, | in which case you sell...`），验证降档为 `grade 2` 且切点回归逗号；
   - **主语内嵌逗号定语从句（保好负例与合成树形）**：`Part 1 s193`（`my dad, who was 26 years of age then, was employed`）、`Part 1 s258`（`Bill Martin, who..., testified`），外加「主谓间夹副词」和「并列主语」合成树形，验证适配器打上 `evidence.relative.subject-embedded` 且领域层保持 `level 1`；另覆盖「句首状语 `PP` 内逗号定语从句」对照，验证不误标为主语内嵌；
   - **带标点 `attachment.adverbial`（正例）**：`Part 1 s293`（`And it took us a long time to, | at least partially, correct that.`）、`Part 1 s373`（`...investment, | as long as they're an investment,`），验证降档为 `grade 2` 且切点回归逗号；
   - **B1 标签冲突（正例与负例对照）**：`Part 1 s421`（`But the truth is, | if you owned...`）、`Part 1 s287`（`...put up the next slide | that we are now...`）、`Part 2 s641`（`...what's happened | we said, essentially, when you buy`）、`Part 2 s965`（`...or whoever it was," | If the facts change...`），验证降为 `level 0 / grade 0`；另覆盖 `clause.adverbial` + `connector.after`（如 `and | if`），验证保持 `level 2`；
   - **不降档守卫与排序不变量（负例）**：`attachment.quantity` + 逗号（如 `10, 20, 30` 保持 `level 1`）、无逗号限制性定语从句（保持 `level 2`）、无标点 `attachment.adverbial`（保持 `level 1`）、`attachment.adverbial` + `connector.after` + 逗号（保持 `level 2`），以及纯标点（`grade 1`）严格优于降档带标点弱依附（`grade 2`）、后者严格优于无标点普通词间（`grade 3`）、三者均次于超短块（`<834 ms`）与 `level 1` / `level 2`。
2. **两场冻结输入离线重跑与逐窗对照**：在新输出目录中，使用本地已锁定的 Stanza 1.11.0 离线模型（不联网、不覆盖旧基线）运行完整英文分块发布 `v15`，核对输入指纹不变、缓存复用零改写、以及 `v14 → v15` 的全部变化窗口。

### 3. 可观察的通过条件（以 v14 内存预演为预期基线）

- **全量指标无严重退化**：
  - 预演基线为 Part 1 `1,675 → 1,674` 块（告警 `739 → 742`，基础 `CPS>20` `274→276`，借满 `CPS>20` `164→165`，短帧隙 `447→448`）；Part 2 `2,159 → 2,158` 块（告警 `1,330 → 1,332`，基础 `CPS>20` `579→582`，借满 `CPS>20` `404→404`，短帧隙 `716→715`）。
  - 两场**闪现块（`<250 ms`）零新增（保持 `2 / 3`）、超短块（`<834 ms`）零新增（保持 `16 / 34`）、超时块（`>7,000 ms`）零新增（保持 `2 / 1`）**。
  - 若方式 2 树层判定在本地真实 Stanza 全量重跑中额外识别出主语内嵌样例（除 `s193`、`s258` 外），须逐例记录差异并核验是否属于预期主语内嵌保护。
- **代表反例修复**：
  - `Part 1 s293`：`to, at | least partially,` → `to, | at least partially,`
  - `Part 1 s337`：`Initiative, which most of | you` → `Initiative, | which most of you`
  - `Part 1 s373`：`investment, as long | as` → `investment, | as long as`
  - `Part 1 s412` / `s513` / `s711`：`in which case | you`、`which to | us`、`the | second of which` 均回归逗号切点
  - `Part 1 s287` / `s421`：`put up | the next slide`、`prior | to the virus arriving` 回归从句边界
  - `Part 2 s641` / `s699` / `s965`：`s641` 保持 `...what's happened | we said, essentially, when you buy`（借满 `19.6 CPS`）；`s699` 回归 `is, | if the market went up a lot, we wouldn't have to pay anything,`；`s965` 完整切出引语 `If the facts change, I change my mind.`
- **未参与定规则的同类样例覆盖**：除上述代表反例外，验收时需逐条核对预演命中的其余窗口（Part 1 共 22 处、Part 2 共 20 处，含 `s31`、`s49`、`s71`、`s80`、`s171`、`s351`、`s410`、`s469`、`s574`、`s282`、`s354`、`s370`、`s375`、`s381`、`s447`、`s715`、`s771`、`s1112` 等），确认无新增结构破坏。

### 4. 不能退化的行为与保好样例

- **主语内嵌逗号定语从句保好**：Part 1 `s193`（`my dad, who was 26 years of age then, was employed`）、Part 1 `s258`（`Bill Martin, who..., testified` 与 `General Wood, who..., testified`）、Part 2 `s306` 保持 v14 原分组不变。
- **既有硬保护与阶段规则保好**：
  - ADR-0028 长停顿切分：Part 1 `s516` 四分块保持不变；
  - ADR-0029 域名硬保护：Part 1 `s675`（`on the berkshirehathaway. com site,`）保持不变；
  - ADR-0031 数字与量级硬保护：Part 1 `s576`（`$7 | and $8 billion`）保持不变；
  - ADR-0030 末端短块救援：Part 2 全部 6 处既有救援（`s427`、`s713–s714`、`s812–s813`、`s859`、`s933`、`s959–s960`）保持不变。
- **既有源链不变量**：所有块连续覆盖全部源词，词 ID、文本、起止词锚、句章与说话人守卫全部不变。

## 已知取舍与待决项

1. **已记录的局部取舍**：全量预演中包含少数因 7 秒/84 字上限或口语标点引起的权衡，包括 Part 1 `s610`（`question | and answer period`）、Part 2 `s1077`（`taking care | of`）、Part 2 `s886`（上游剥离 `——` 导致 `pay dividends, | too then`）、Part 2 `s467`（820 ms 气口切在 `but we do not think | if you own...`）。这些均在技术验收中如实记录，不作为额外特判项。
2. **上游编辑破折号剥离问题**：Part 2 `s886`（`too——` 剥离后无标点粘连 `then`）属于上游转录融合/句界标点处理范围，不在本 ADR 范围内，如需改善另行立项讨论。
3. **无逗号动词短语与其余 `predicate.complement` + 标点**：如 `buying it | back`、`take care | of` 及非 `clause.adverbial` 冲突的带逗号 `predicate.complement`（B2），不在本 ADR 范围内，待有更多证据时另行评估。
4. **听看与双语出版验证**：本 ADR 的冻结对照仅覆盖英文分块与时序工件，实际双语翻译对齐、画面抽查与原声核听仍须在取得授权后独立进行。
