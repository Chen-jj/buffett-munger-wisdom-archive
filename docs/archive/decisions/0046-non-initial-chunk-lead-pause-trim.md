# ADR-0046 非句首块前导短词后长静音导致字幕提前显示（缩头）

2026-12-29（Asia/Shanghai）。**已实施，离线技术验收通过。中文读速、语义同步与成片观感仍待复核。**

## 决策与取舍

[ADR-0043](0043-semantic-chunking-pause-guardrails-and-downstream-hardening.md) 在切块前处理原句开头。长句切成多屏后，介词等短词常因句法保护留在下一屏开头。若说完短词后停顿数秒，整屏中文会提前揭示正文，触发 [R11 长静音告警](0041-cursor-style-qc-and-local-review-webui.md)。

[切块策略](../../../src/srt_processing/domain/chunking_policy.py) 从 `english-typed-cue-dp.v19` 升至 `v20`，记录 `non_initial_lead_trim=post-rescue-pause-lead.v1`。在 [DP 切分与全部救援结束后](../../../src/srt_processing/domain/chunking.py)，只处理尚未缩头的非句首块。保留原词、切点、英文文本和结束时间，记录原起点，推迟到停顿后的首词再显示。先确定所有显示起点，再计算本屏阅读预算、告警和前一屏的可延长时间及帧间隙。

- 前导限 1–2 词，发声合计不足 1000ms，两词内部间隔不足 1500ms，后接至少 2500ms 静音。块内正文至少剩 3 词、834ms。[契约校验](../../../src/archive_core/interfaces/bilingual.py) 独立核对时间锚点，保留原句首裁决及链式停顿语义。Part 1 的 `k779` 前导发声 1024ms，Part 2 的 `k442` 正文仅 701ms，均维持原起点。
- 前移短词可能破坏句法保护或在前屏留下悬空介词，删词会破坏覆盖。下调静音阈值会误伤强调停顿。保留英文切点，中文组合交给 [Pass 2](0038-single-line-chinese-display-merge.md)。未新增模型调用或语义门禁。
- 后处理重切时，由保留原首词的屏继承显示起点。合屏只改变中文展示组。R11 从实际显示起点统计静音。

## 固定输入对照

基线提交 `a339f83`。锁定本地 Stanza 重算句法，沿用冻结句首裁决。两份对齐共 3895 块，词序、切点、英文文本、基础结束时间、保护区间及省略记录均不变。下表按源块统计，短帧间隙指不足两帧。

| CNBC 2020 | 缩头 / 总块数 | R11 S0 | S1 | 短于 834ms | 短帧间隙 | 英文超过 20 字符/秒 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Part 1 开发集 | 9 / 1711 | 10 → 4 | 30 → 27 | 16 → 16 | 459 → 458 | 299 → 303 |
| Part 2 留出集 | 6 / 2184 | 10 → 5 | 22 → 21 | 45 → 45 | 700 → 699 | 609 → 610 |

- **Part 1** 的 `source_alignment.json` SHA-256 为 `1df80e3b5923eff7178a2d1b2d8dab6542eed1d42d9afc1f6f98d20b2040c3bb`。在独立输出根通过[公开切块入口](../../../src/srt_processing/interfaces/source_chunking.py)回放，15 条句首裁决全部命中缓存。v19 因策略变化拒绝复用，v20 同进程和新进程复用均为零分析、零写入。沿用冻结译文和原后处理决策，英文、中文、双语分别导出 1710、1599、1710 条，R1–R4 违规均为零。
- **Part 2** 的 `source_alignment.json` SHA-256 为 `7bbab4fa2c462b6b22333d20c6776d2ced5a6416389f461d1cc92604c3cb639a`。对齐与切块哈希匹配原切块清单。验收时转录清单已变，65 项仍待核听，仅在内存中用冻结输入运行 `build_source_chunks` 和 [chunking_report](../../../src/srt_processing/application/source_chunking.py)。缺少冻结译文，合成中文三轨回放的 R1–R4 违规均为零，仅验证契约。未发布工件或更改人审状态。

## 中文观感与待复核项

逐条审读 15 处的词级时间和前后文，Part 1 对照原中文成稿。R11 减少不能证明每处观感都改善。未按新预算重新翻译，未烧录、播放或核听。

- Part 1 的 `k189` 把结论推迟到重复的 “that that” 及长停顿之后，仍有 2.56 秒可读。`k1354` 避免金额提前揭晓，但实义动词 “paid” 对应的中文也随之延后。
- Part 1 的 `k186` 是读速反例。沿用“二战时我就深信不疑”，基础窗口 841ms，延长后仍仅 885ms，约 10.17 字/秒。优先复核精简译文或与邻屏合并的效果。`k801`、`k1344` 约 8 字/秒，需结合相邻快屏审看。
- 新增英文读速告警涉及 Part 1 的 `k71`、`k186`、`k801`、`k1344` 和 Part 2 的 `k627`。Part 2 获得真实译文后还需检查 `k627` 保费信息的合屏机会及 `k1768` 否定句跨屏衔接。

## 回归入口

[切块与预算](../../../tests/srt_processing/test_source_chunking.py) · [句首保护和非法锚点](../../../tests/srt_processing/test_pause_lead.py) · [策略身份](../../../tests/srt_processing/test_segmentation.py) · [重切、合屏、三轨导出与 R11](../../../tests/orchestration/integration/offline/translation/test_postprocessing_workflow.py)

从仓库根运行 `python -m pytest tests/test_architecture_boundaries.py -q`，41 项通过。运行 `python -m pytest tests/ -q -m "not live"`，4389 项通过，1 项本地渲染测试按开关跳过，6 项 live 测试未选中。
