# V2 TODO：面向任意领域视频的下一代管线演进

记录当前 V1 阶段暂不实施、留待 V1 闭环与跨语料验收体系建立后再推进的中长期架构议题。

---

## 1. 语义断句终极形态：LLM/模型边界亲和度 + 确定性 DP 全局求解

### 背景与问题
- 现行 `source_chunking`（[chunking_policy.py](../../src/srt_processing/domain/chunking_policy.py) `english-typed-cue-dp.v15`）已历经 `ADR-0010` 至 `ADR-0032` 十余轮演进，积累了 13 项字典序评分目标与大量 Stanza 句法惩罚/豁免规则。
- 该引擎在**物理与硬结构不变量**（词序零丢失、精确声学词锚、说话人/章节隔离、数字量级/域名硬保护、硬时长与字数域）上已高度可靠，但在**细粒度口语语义搭配**（如 `question | and answer period`、`taking care | of`、`pay dividends, | too`）上已触及手工句法树规则的“跷跷板天花板”——修掉一类特例容易伤及另一类结构，换到新视频/新领域又会不断出现长尾搭配问题。
- 与此同时，开源项目（如 VideoLingo、VideoCaptioner）虽通过直接让 LLM 做语义断句获得了强跨领域泛化能力，但裸用 LLM 重切容易丢失精确声学词级时间锚、出现丢词/幻觉或破坏时长读速约束。

### V2 目标架构（Hybrid Semantic Scoring + Deterministic DP）
将“**软语义理解**”与“**硬物理/时间约束优化**”彻底解耦：

1. **硬约束与结构基线层保持确定性**：
   - 保留现有词级声学时间戳、官方稿/ASR 融合、说话人边界、章节边界、数字量级/域名/缩写等不可拆硬保护（`ProtectedSpanDTO`）。
2. **用轻量语义模型 / LLM 词间边界打分替代复杂 Stanza 手工权重表**：
   - 参考 Netflix 与学术界 *Neural Subtitle Segmentation* 思路：对完整源句的每个词间位置输出离散**语义切分亲和度**（例如 `0 = 强不可拆搭配/功能词粘连`、`1 = 普通可切`、`2 = 自然意群/从句边界`），取代持续膨胀的手工 Stanza 句法惩罚与豁免矩阵。
   - 输出受严格 Schema 约束（只对既有词间索引打分，禁止改写、增删、重排任何源词）。
3. **下游继续由现有确定性 DP 做全局最优求解**：
   - DP 联合「语义切分亲和度 + 真实解码帧停顿收益 + 时长区间（0.834–7.0s）+ 字符上限（84 chars）+ CPS 与节奏均衡」一次性求解最优分块方案。
   - 兼得两头优势：换到任意领域视频（访谈、演讲、纪录片、财报电话会、无官方稿纯 ASR）几乎零规则维护成本，同时 100% 守住词锚不漂移、零丢词、不超屏、不跨人换章。

### 启动前置条件（何时从 V1 切入 V2）
1. V1 核心链路完成全片闭环验收（[ADR-0033](../archive/decisions/0033-initial-translation-spoken-style-guidelines.md)、[ADR-0034](../archive/decisions/0034-conditional-bilingual-postprocessing-judge-refiner.md)、[ADR-0035](../archive/decisions/0035-subtitle-rendering-profile-v2-and-preview.md)）。
2. [ADR-0036](../archive/decisions/0036-tiered-qc-and-holdout-acceptance.md) 的**三层 QC 验收体系与跨语料黄金留出集**建立完成，具备客观、可量化的跨领域评估基线（避免凭单一视频主观感受改算法）。
3. V1 阶段若在多条新视频中确认 `v15`（加上 ADR-0034 局部边界微调后）仍存在显著的跨领域语义切裂率（例如 Tier 1 孤立功能词尾或人工抽检坏切率超出目标阈值），再正式立项 ADR 推进本架构。

### 设计与验收约束备忘
- **可复现与缓存身份**：词间语义打分须按源句文本 + 模型/prompt 版本哈希缓存，进入 `source_chunking_manifest.json` 身份，重复运行零新增调用。
- **降级与离线可测性**：保留可插拔 `BoundaryScorer` 端口，离线测试可注入确定性桩，异常或无外部调用授权时可显式报错或按配置回退基线，禁止静默混用版本。
- **消融验收**：必须固定同一份上游词对齐输入，在跨语料黄金留出集上对比 `v15` 与 Hybrid 方案的 Tier 0/1/2 全量指标与盲听体验。
