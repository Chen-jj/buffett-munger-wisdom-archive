# ADR-0044 通用 ASR 自然停顿切段、Parakeet-TDT 自动裁判与切块前核听闸门

2026-12-22（Asia/Shanghai）。**已实施并归档，上游融合、单测、架构边界、无逐字稿 B5 门禁与 Rank 3 自然停顿切段验收通过；下游切块/翻译/烧录全链路重跑待另行授权，人审疑难冲突交下游翻译 LLM 决断已拆分为 [ADR-0045](../../decisions/0045-downstream-llm-fusion-dispute-notes.md)。** 实施提交 `c1c0f7e`。

## 决策

针对 CNBC 2020 Part 1（15,473 词）与 Part 2（20,311 词）19 组高危失败案例取证，确认三类与具体资产无关的普适缺陷：① `wav2vec2-large-xlsr-53-english` 字符级 CTC 对数似然带拼写先验且无长度归一化，反杀同音专名与短窗实词（`GAAP → gap`、`Fauci → Faust`、`Marmon → Barman`、`Oriental → Oriole`、`needs → makes`、`and it'll extend to → in middle extended`）；② `audio_asr.py` 忽略 `vad.json` 默认拼出 25–30s 超长块（80%–82% ≥20s），`alignment.py` 拆碎年代/序数（`1790s. → 1790 + s.`），`editorial.py` 剥离 `—` 时抹掉 207 处 ASR 标点，`fusion.py` 存在 `_publication_evidence` 倒挂、3 词硬截断丢弃长段（`c1851` 三人名、`c2033` 长段丢词）与 `_omit_asr_only` 锁死；③ 缺乏切块前人工核听闸门与无逐字稿错词发现信号。

- **自然停顿不重叠切段与通用防幻觉（Rank 3）**：在 [audio_asr 领域](../../../src/transcription/domain/audio_asr.py) 与 [WhisperX 适配器](../../../src/transcription/infrastructure/audio_asr.py) 让 WhisperX 直接消费预计算的自然停顿不重叠窗（目标 10–18s、含双边钳位缓冲硬上限 ≤20.0s、超 20s 连续语流三级兜底：150ms 次优停顿 → 短时 RMS 最低能量帧 → 1.5s 重叠解码词级去重），在无逐字稿模式下按 `forced_split_end` 抑制强切假句号（[sentences.py](../../../src/transcription/domain/sentences.py)），并将 `condition_on_previous_text=False`、`compression_ratio_threshold=2.4`、`no_speech_threshold=0.6`、`log_prob_threshold=-1.0` 显式纳入 `raw_asr` 缓存键。
- **通用清洗、两阶段括号旁注与 `editorial-break.v2`**：
  - [alignment.py](../../../src/transcription/domain/alignment.py) 与 [fusion 领域](../../../src/transcription/domain/fusion.py) 修复年代/序数/小数/表单号分词（`1790s.`、`3rd,`、`.406`、`10-Q`、`U.S.`）、扩展缩写与标准英语 ITN 口语等价归一（含货币、百分比、年份缩写 `2009/'09`、带分数 `9 1/2`、组合词空格 `share owners/shareowners`），并采用两阶段括号旁注剥离（词法标注闭合非嵌套 `≤15` 词 `candidate_aside` → 对齐后声学核销至 `ignored_content`）。
  - [editorial.py](../../../src/transcription/domain/editorial.py) 升级至 `editorial-break.v2`（去除 `cnbc` 硬编码、兼容 `v1`），剥离 `—` 时按原 ASR 标点与停顿保底恢复句读并记录 `editorial_punctuation_restored`；[transcription 契约](../../../src/archive_core/interfaces/transcription.py) 支持 `migrated_from_excluded=True`。
- **可选本地异构自动裁判（B1、B4、B5）**：
  - 在 [ports.py](../../../src/transcription/application/ports.py) 定义 `SecondaryAsrArbiter`，[parakeet_arbiter.py](../../../src/transcription/infrastructure/parakeet_arbiter.py) 锁定纯英文 `parakeet-tdt-0.6b-v2` + `sherpa-onnx` int8 ONNX（零新增依赖、4 文件 SHA-256 校验、本地磁盘缓存、BPE 独立空格 token 正确分词与 >20s 窗自动分片防 OOM）；有稿/无稿默认开启，支持 `--disable-fusion-arbiter` 关闭对照。
  - `arbiter=ON` 时**完全绕过**旧 Wav2Vec2 CTC 多窗文本打分（`_publication_evidence` 与 `_omit_asr_only` 修补严格限定在 `arbiter=OFF` 降级分支）；[arbiter.py](../../../src/transcription/domain/arbiter.py) 采用口语单元级左右词锚点子串抽取（失配返回 `ABSTAIN`，不按原始毫秒盲裁）。
  - **专名默认取官方与安全阀（经盲听实测修订）**：在 [phonemes.py](../../../src/transcription/domain/phonemes.py) 与 [fusion 应用服务](../../../src/transcription/application/fusion.py) 中，有官方逐字稿且非 `F2` 事实翻转时，大写专名/全大写缩写（含多词不等长专名如 `John Kenneth Galbraith`、`the Occidental`）近音（`≤0.35`）或 OOV 专名（`≤0.65` 或缩写，如 `Fauci`、`Marmon`、`Jaksich`、`Guyman`、`PacifiCorp`、`GAAP`）直接自动采纳官方拼写并记审计事件，不再刷爆人审队列；小写普通词、数字、否定词绝不受保护；仅当发音极端背离（`>0.65` 非缩写）才升入人审。同步加入 `F2` 否定词大跨度极短扩张护栏、静音 `≥400ms` 未恢复官方否定升审、`official_only` 合理声学时长（`≥max(120ms, 80ms/词)`）与紧邻重复子句拦截，以及膨胀邻词扩张重对齐 + 三级单调时间轴兜底链。
  - 无逐字稿模式遵循主 ASR 主干规则（Primary-ASR-Backbone），由 Parakeet 充当分歧探测器与候选提供器并叠加通用结构异常体检（`F4`/`F5`）。
- **显式双阶段编排、契约统一命名与独立切块前 WebUI（B2、B3）**：
  - [orchestration 模型](../../../src/orchestration/domain/models.py) 将 `STAGES` 中 `transcription` 拆分为 `transcription_fusion → source_alignment`，前者复用 `gate_passed` 阻断并新增 `--review-gate-mode pause|auto` 无头模式；全局统一命名为 `fusion_review_packet.json` / `fusion_review_decisions.json` / `review.fusion.v1` / `--mode pre_chunking`（同步清理旧 `pre_translation` 命名、更新 [verification.py](../../../src/transcription/interfaces/verification.py) 白名单与 [quality_inspection inputs.py](../../../src/quality_inspection/application/inputs.py) R10 衔接）。
  - [src/webui/](../../../src/webui/domain/session.py) 解耦对 `qc_report.json` 与 `final_bilingual_draft.json` 的硬依赖，`--mode pre_chunking` 仅凭 `fusion_review_packet.json` + `audio.wav` 独立运行，展示三方候选、原声回听与自定义听写落盘。

否决方案：否决将原始 CTC/对齐分喂给纯文本 LLM 仲裁（字符级打分失真且纯文本无法判别双边通顺的事实翻转）；否决面向具体视频编写术语表或 `initial_prompt`（无跨视频普适性）；否决将人工核听放在 `source_chunking` 之后（改词/改句界必然导致切块返工）；否决同时叠用 CTC 裁判 + 双路 ASR + LLM 裁判（错误难归因）。

## 验收证据

- **全量离线单测与架构边界**：2026-12-21 在独立特性分支跑通 `.venv/bin/python -m pytest tests/test_architecture_boundaries.py -q`（**41/41 通过**）与 `.venv/bin/python -m pytest tests/ -q -m "not live"`（**4,056 通过、1 跳过、6 排除**），`git diff --check` 无异常；`docs/decisions/0042-*.md`、`src/srt_processing/`、`src/translation/`、`src/subtitle_rendering/` 与既有冻结 `output/` 工件字节零变动。[ADR-0044 专项单测](../../../tests/transcription/test_adr0044_arbiter_and_cleaning.py) · [审片台单测](../../../tests/webui/test_review_workbench.py) · [架构边界测试](../../../tests/test_architecture_boundaries.py)
- **三组无头融合实测与 60 条高危盲听**（基于同一份冻结 `raw_asr.json`，在独立新验收根执行，验收后已清理临时文件）：
  - **速度与单调性**：Part 1（126.1 min）由单路 OFF `162.6s` 降至双路 ON **`45.2s`**（冷启动 Parakeet 增量 `35.0s` < 60s）；Part 2（142.3 min）由 `164.2s` 降至 **`44.9s`**（冷启动 Parakeet 增量 `39.7s` < 60s）；Part 1 / Part 2 / 留出集 `R1`/`R2` 100% 通过。
  - **纠错与专名优化**：在 56 条人工盲听 S0 高危样本上，Old / OFF 错 `38` 条，双路 ON（结合 11 条同音专名/序号/去重客观核实）净赢 `48` 条；历史核心案（`GAAP`、`Fauci`、`Marmon`、`Keynes`、`Oriental`、`incidentally`、`extend to`、`Lidor Zloof` 三人名自动恢复、`a deflationary → an inflationary`）与新发真 Bug（`treated/didn't we treat it`、`when we sell something` 重复子句）均已验证解决。
  - **切块前核听队列收敛**：优化专名默认取官方与 ITN/F5 去噪后，正常双路流水线待人审条目收敛为 **Part 1 34 条**（219 窗，降 66%）、**Part 2 59 条**（`F5` 误报 `22 → 4`，`c2033` 18 词丢弃留在 `F1`）、**未见留出集（Part 1 Ch 24–27 正式公司议程，19.5 min / 2,648 词）5 条**（降 83%），并通过真实生产 `pre_chunking` WebUI 端到端加载与 `206 Range` 音频播放验证。
- **无逐字稿 B5 门禁实测**（Part 1 全片 `official=None`）：全片 CPU int8 Parakeet 增量耗时 **`165.45s`（2.76 min << 10 min 门禁）**；对 14 处已知 Whisper S0 错词探针召回率由 OFF 的 `1/14 (7.1%)` 提升至 ON 的 **`9/14 (64.3%，9.0× 召回提升 >> 2× 门禁)`**，维持无稿模式默认开启。
- **Rank 3 自然停顿 VAD 切段独立对照**：全量窗统计 Part 1 `≥20s` 从 `79.9%`（中位 `25.97s`）降至 **`0% >20s`**（中位 `13.49s`、0 重叠），Part 2 从 `81.6%`（中位 `25.11s`）降至 **`0% >20s`**（中位 `13.95s`、0 重叠）；离线真实 WhisperX 对照中，`c2033` 片段（原 26.68s 长块整段漏听 21 词）在新自然停顿窗（10.22s / 14.61s）下由 WhisperX **在源头直接完整听回全部 21 词**。
