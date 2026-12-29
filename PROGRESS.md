# 当前交接

最近核对 **2026-12-29（Asia/Shanghai）**。

## 待复核

- **ADR-0046 非句首缩头后的中文观感。** 待授权按新预算重译并连播核听 15 处命中片段，重点复核 Part 1 `k186` 的中文超速、Part 2 `k627` 的合屏与 `k1768` 的跨屏衔接。Part 2 当前仍有 65 项切块前核听待处理。[ADR-0046](docs/archive/decisions/0046-non-initial-chunk-lead-pause-trim.md)

- **ADR-0043 切块质量。** 已归档实现，翻译后处理 16 处展示起点继承通过离线回放。待复核超速、盲评门槛、强停顿连词撕裂、必要句首前缀长静音，以及人工复核和真实成片。 [ADR-0043](docs/archive/decisions/0043-semantic-chunking-pause-guardrails-and-downstream-hardening.md)

- **NB-12 整片语义同步和出版质量。** 已审读 97 个源句、抽查 18 帧。复核 c69「每天」提前 4.042 秒、c66/c69「8 盎司装」窄化计量口径及 c162 双破折号跨行，并完成全片连播、核听和签字。对照前需找回旧短片基线或确认可验证的替代输入。 [渲染归档](docs/archive/decisions/0006-subtitle-rendering-ass-and-burn-in.md)
- **官网稿融合（ADR-0044 上游已实施归档）。** 双路 Parakeet-TDT 自动裁判、自然停顿不重叠切段与切块前核听闸门已完成上游实测验收；待授权在新输出根基于新版 `source_alignment.json` 重跑下游切块、翻译与成片端到端验收。 [ADR-0044 归档](docs/archive/decisions/0044-local-asr-fusion-arbiter-and-pre-chunking-gate.md) · [融合与句界证据](docs/archive/decisions/0017-sentence-boundary-evidence.md)

## 待授权

- **v6 初译。** 代表片段已对照，待授权重跑全片初译。 [ADR-0033](docs/archive/decisions/0033-initial-translation-spoken-style-guidelines.md)
- **双语后处理。** 已验到真实切片，待授权执行全片后处理、烧录和原声核听。 [ADR-0034](docs/archive/decisions/0034-conditional-bilingual-postprocessing-judge-refiner.md)
- **烧录、质检与 CLI 交接。** 已有渲染抽帧、离线验证与双轨质检/本地审片台只读回放验收，待授权开展真片端到端验收，包括预览、浏览器音画复核、全片烧录、连播和核听。 [ADR-0035](docs/archive/decisions/0035-subtitle-rendering-profile-v2-and-preview.md) · [ADR-0036](docs/archive/decisions/0036-tiered-qc-and-holdout-acceptance.md) · [ADR-0037](docs/archive/decisions/0037-thin-cli-for-qc-and-render-handoff.md) · [ADR-0040](docs/archive/decisions/0040-subtitle-rendering-line-break-rules.md) · [ADR-0041](docs/archive/decisions/0041-cursor-style-qc-and-local-review-webui.md)
- **单行中文展示组。** 离线验收已有记录，待授权在新输出根跑全片 Pass 1／Pass 2、核对复用和 R1–R7，并复核跨屏显示与成片音画。 [ADR-0038](docs/archive/decisions/0038-single-line-chinese-display-merge.md)

## 待决事项

- **P2「精致校对」。** 待定启用方案，全量与局部审校需使用独立工件身份。 [ADR-0034](docs/archive/decisions/0034-conditional-bilingual-postprocessing-judge-refiner.md)
- **P2「切块同分平局本地 LLM 裁决」。** 离线横评（CNBC 2020 Part 1/2 共 231 处 DP 同分平局，100% 逐条审计）证实：单序单选因 75%–89% 选项位置偏置不可直用，但加「正反序双向一致投票（`Fwd==Rev` 才改，否则退回 Stanza）」后呈稳定净正收益——`Mistral-Small-24B-Instruct-2501-4bit` 达 **7.50:1**（30 胜 / 1 平 / 4 退化，全客观指标优于基线，峰值 16.5 GB，单集 ~6.5 分钟），`Qwen2.5-7B-Instruct-4bit` 达 **5.43:1**（38 胜 / 6 平 / 7 退化，峰值 6.8 GB，单集 ~2 分钟）；`Llama-3.1-8B` / `Gemma-3-12B` / `Phi-4-14B` 表现较差不推荐。待实测 [ADR-0043](docs/archive/decisions/0043-semantic-chunking-pause-guardrails-and-downstream-hardening.md) 实施后的残留同分平局规模，再决定是否作为可选精修模块启用（进阶可试单 token 对称 logit 平均消偏）。
- **V2 语义断句。** 待 V1 全片闭环与跨语料留出集建立后评估启动。 [V2 TODO](docs/todos/v2-todo.md)
- **人审疑难冲突交下游翻译 LLM 决断。** 已形成独立提案，待评审获准后再动下游 `srt_processing` / `translation` 透传消费。 [ADR-0045](docs/decisions/0045-downstream-llm-fusion-dispute-notes.md)
