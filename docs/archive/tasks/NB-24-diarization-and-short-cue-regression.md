# NB-24 音频说话人、超短块停顿和两场回归

2026-12-02（Asia/Shanghai）。依据 [ADR-0026](../decisions/0026-acoustic-speakers-and-short-cue-pauses.md)，上游契约见 ADR-0022、ADR-0024，比较基线见 ADR-0023。

1. 短块实现 agent 负责 srt_processing 的纯规则、策略和定向测试。音频组经共享 SourceSentenceDTO 消费。复验最短时长与 0–4 帧、缺真实 PTS、换人守卫、评分顺序与实际停顿排序。报告两场冻结 A/B 与保留样例。
2. 说话人实现 agent 负责 transcription 和 archive_core 的最小公共字段、生产接线、模型准备、缓存、来源判定和定向测试，可触及编排配置的必要入口。保留官网姓名证据及源词时间，确定本地模型及可复现来源，证明持久化与复用。
3. 回归 agent 在独立输出根先实际运行两场 VAD 与 ASR，并保持可恢复的成功 manifest；依赖前两项完成后继续到 chunking。复用经校验的输入，验证对应阶段真实调用、逐项工件、新进程零调用与零工件改写。负责人检查 diff，独立运行 `.venv/bin/python -m pytest tests/ -q -m "not live"`，再提交与推送。

本次实验素材、模型及回执落到忽略的 output，既有冻结工件保留。生产不按句 ID、正文或资产调整阈值。

## 短块冻结对照

- 负责人定向自测含分块、共享 DTO 和源分块发布，949 项通过。两场冻结词锚、硬保护和第一轮分组一致。Part 1 为 1674 → 1674 块，Part 2 为 2172 → 2166 块，变化窗口分别为 0 和 8。
- 11、8、6 帧的已知切点保留。Part 2 `Yeah.` 仍与前面的 `Okay, Absolutely.` 同块。Part 2 `s1115` 的两个候选都跨一帧，规则保留 40 ms 停顿，采用跨 20 ms 的向后合并。该组合为 25.527 基础 CPS，500 ms 最大借时下为 19.983 CPS。告警按基础时间如实保留。
- Part 2 超短告警 48 → 40，超速 588 → 583，帧间隔 725 → 720。片尾差异保留在变化全表，遵用户要求搁置此个例。 [Part 1](../../../output/adr0026-chunking-frozen-20261202/part1/review.md) · [Part 2](../../../output/adr0026-chunking-frozen-20261202/part2/review.md)

## 音频说话人和离线自测

- 本地 CPU 使用 Sherpa-ONNX 2.0.3 的 Pyannote 3.0 分段及英文 NeMo TitaNet small。字幕分块读取资产内 `speaker_group`。姓名仅在有可靠显式锚时补到空值，已有官网姓名优先。模型、参数、PCM 及输出散列进入阶段验证。 [配置与投影规则](../../../src/transcription/AGENTS.md#本地说话人模型-adr-0026)
- Part 2 独立 70 秒样例通过实际模型产出 11 段、2 个说话人组。重建服务后复用为零推理、零改写。说话人相关定向套件 848 通过。 [本地模型回执](../../../output/nb24-20261202-fresh-regression/speaker-smoke/receipt.json)
- 负责人完整离线套件为 3128 通过、1 跳过、6 排除。

## 独立全长回归

两场从新的输出根实际发布 VAD。Part 1 为 1095 个语音 region、385 个 ASR 窗，Part 2 为 1180／298，VAD 字节与旧基线一致。Pyannote 4.0.4 默认开启使用指标遥测。发现首次进程建立外部连接后，校验并保全独立目录内的 VAD 和清单，随后中止尚未发布的 ASR。ASR 续跑关闭该遥测并拦截 Python 的外部网络连接，复用本轮新 VAD。所检查的遥测代码记录模型初始化和处理时长等指标。 [独立回归目录](../../../output/nb24-20261202-fresh-regression/)

两场实际 ASR 完成，Part 1 304 段，Part 2 343 段。首次默认融合窗口为 24 个词，Part 1 的 50 个 ASR 词和 6 个官网词构成 56 词局部差异窗，清单保留已完成的强制对齐。Part 2 首次完整分块成功。将本轮经校验的检查点绑定到 `unified-window64/`，两场统一恢复此前实际验收的 64 词有界融合配置。纯计划验证 Part 1 全覆盖，Part 2 的 8 项重复词计划选边与此前验收相同。 [初次 Part 1 失败日志](../../../output/nb24-20261202-fresh-regression/part1-continuation.log) · [统一配置复验目录](../../../output/nb24-20261202-fresh-regression/unified-window64/)

恢复后，两场都实际以 64 词窗口重做融合。Part 1 初次失败区的 50 个 ASR 词均可从发布词追溯。Part 2 统一配置仍与首次成功产物保持正文、时间和 ASR 来源逐词一致，4 个发布词改用此前验收的官网来源 ID。新目录复用的两场对齐和 Part 2 说话人结果均为本轮实际生成，且与首个尝试的 SHA-256 一致。最终代码完整离线 **3132 通过、1 跳过、6 排除**。

两场发布 15,504／20,400 个源词，740／1147 句和 27／37 章。与已验收声学基线相比，两场所有源句正文、首尾时间均保持。音频证据补齐 Part 1 的 6 个空姓名和 Part 2 的 2 个空姓名，Part 2 另有两个原未知句得到匿名组。保留姓名未知的句分别为 2 和 9。Part 1 增加一个由同资产音频组支持的换人边界，Part 2 的 92 个换人边界保持。组号是本地模型的聚类编号。 [Part 1 回执](../../../output/nb24-20261202-fresh-regression/unified-window64/part1-transcription-publication-1796174734552322000.json) · [Part 2 回执](../../../output/nb24-20261202-fresh-regression/unified-window64/part2-transcription-publication-1796174479603697000.json)

最终 Part 1／Part 2 为 **1674／2165** 个英文块。两场新进程均验证成功，VAD、ASR、强制对齐、融合评分、说话人推理、句法分析及阶段写入计数为零，完整工件快照逐字段一致。冻结分块对照和全长回归分开记录。片尾个例仍按用户意见搁置，听看质量留待人工复核。 [Part 1 分块回执](../../../output/nb24-20261202-fresh-regression/unified-window64/part1-through-chunking-1796174834088545000.json) · [Part 2 分块回执](../../../output/nb24-20261202-fresh-regression/unified-window64/part2-through-chunking-1796174741223700000.json) · [Part 1 复用](../../../output/nb24-20261202-fresh-regression/unified-window64/part1-new-process-verified-reuse-1796174882754192000.json) · [Part 2 复用](../../../output/nb24-20261202-fresh-regression/unified-window64/part2-new-process-verified-reuse-1796174774267666000.json)

负责人独立核对本轮 VAD／ASR 实跑证据，逐块重算词锚、完整覆盖、实际空帧、基础 CPS 与可借上限。公开只读核验确认 27／92 个换人边界及原工件指纹保持。 [独立检查回执](../../../output/nb24-20261202-fresh-regression/unified-window64/owner-final-audit.json)
