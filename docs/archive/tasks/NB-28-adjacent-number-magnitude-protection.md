# NB-28 数字与相邻量级的最小硬保护

2026-12-09（Asia/Shanghai）。本轮授权实施 [ADR-0031](../decisions/0031-adjacent-number-magnitude-protection.md)。

## 实现切片

- 依赖 NB-26 的 v12 冻结基线，生产改动排在 NB-27 后以避免并发修改同一分块文件。
- 实现子 agent 可修改 `src/archive_core/domain/`、`src/transcription/domain/fusion.py`、`src/srt_processing/domain/chunking.py`、`chunking_policy.py` 和相关定向测试及策略身份断言。把现有数字格式、币种数字部分和量级词表提取为共享纯文本规则，分块在句内标记最小两词保护并升级策略身份。
- 保留金额语义和换算、融合判定、已有保护、源文本与时间、公开 DTO，以及连接词和范围引导处的切点资格。禁止改写冻结工件、提交、推送以及运行模型、外部 provider 或渲染。

## 验收

- 定向运行 `.venv/bin/python -m pytest tests/archive_core tests/transcription tests/srt_processing -q -m "not live"`，覆盖 ADR 的词面正反例和原有融合金额测试。
- 负责人将 v12 与仅启用量级保护的结果对照，核对 63 个命中、17 个新增禁切位置、Part 1 `s576` 唯一切点移动及 Part 2 分组一致，再验证组合版本只有两份 ADR 预定差异。
- 审查 diff，运行 `.venv/bin/python -m pytest tests/ -q -m "not live"` 和 `git diff --check`，保存两场指纹、分组、保护、预算与告警证据。

## 负责人验收

- 单独启用量级保护，Part 1／2 分别发布 37／26 对，净增 13／4 个禁切位置，合计带符号 10 处、无符号 7 处。唯一切点变化为 Part 1 `s576` 从 `w12214 | w12215` 移至 `w12212 | w12213`。切点左、右基础窗分别为 3.082／5.082 秒，10.71／15.35 CPS，新切点为 40 ms、1 个实测空帧。保好 `7 | or 8 billion` 及 ADR 所列已同屏金额。 [逐词对照](../../../output/adr0030-0031-acceptance-20261209-8nwwsz/comparison.json)
- 组合版 `english-typed-cue-dp.v14` 通过公开 `SourceChunkingCommand` 在隔离工作区发布 1,675／2,159 块，告警 739／1,330。冻结对齐及实测帧逐字节复用，视频链接到原文件，隔离清单投影对齐路径。输入及原回放工件的 SHA-256、mtime 和 inode 通过前后对照。运行只读缓存句法，未执行新推理。两场复用零写入、零句法读取，独立只读验证均通过。 [Part 1 发布回执](../../../output/adr0030-0031-acceptance-20261209-8nwwsz/part1-publication.json) · [Part 2 发布回执](../../../output/adr0030-0031-acceptance-20261209-8nwwsz/part2-publication.json)
- 组合版相对于 v12 仅有金额切点移动及六个短块合并窗口。其余块按源词范围对齐后除顺序编号外所有字段一致。逐块验证词覆盖、词锚、章节、说话人和硬保护。按实际 PTS 复算预算与告警，完整离线 **3220 通过、1 跳过、6 排除**。两场完整官网词元序列及金额语法、识别和同义判定对照一致。 [复算](../../../output/adr0030-0031-acceptance-20261209-8nwwsz/metrics.json) · [融合对照](../../../output/adr0031-fusion-equivalence-20261209-Oj561x/receipt.json) · [离线日志](../../../output/adr0030-0031-acceptance-20261209-8nwwsz/pytest.txt)

在 `output/` 下新建证据目录，复制 [回放脚本和三份隔离源码快照](../../../output/adr0030-0031-acceptance-20261209-8nwwsz/)，再从仓库根复验。组合发布使用当前 `src`，会写入新证据目录。此验收覆盖英文分块的文字和时序，原声及双语画面待复核。

```shell
for part in 1 2
do
  PYTHONPATH="$evidence_root/baseline-v12/src" .venv/bin/python -B "$evidence_root/replay.py" "$part" v12
  PYTHONPATH="$evidence_root/rescue-only/src" .venv/bin/python -B "$evidence_root/replay.py" "$part" v13
  PYTHONPATH="$evidence_root/magnitude-only/src" .venv/bin/python -B "$evidence_root/replay.py" "$part" magnitude-only
  PYTHONPATH=src .venv/bin/python -B "$evidence_root/replay.py" "$part" v14
done
.venv/bin/python -B "$evidence_root/compare.py"
.venv/bin/python -B "$evidence_root/audit_metrics.py"
```
