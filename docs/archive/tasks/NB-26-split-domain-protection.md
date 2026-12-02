# NB-26 跨词域名的最小硬保护

2026-12-02（Asia/Shanghai）。用户授权实施 [ADR-0029](../decisions/0029-split-domain-protection.md)，与 [ADR-0028](../decisions/0028-final-punctuation-pause-split.md) 一起提交并推送。

## 实现切片

- 依赖 ADR-0028 当前工作区的 v11 分块和 [NB-25](NB-25-final-punctuation-pause-split.md) 两场冻结基线。依次共享现有纯文本识别、复用现有硬保护和分组入口、更新英文分块策略身份。
- 实现子 agent 可改 `src/archive_core/domain/`、`src/transcription/domain/sentences.py`、`src/srt_processing/domain/chunking.py`、`src/srt_processing/domain/chunking_policy.py` 及三个模块必要的定向测试。保留现有句界裁决优先顺序、公开 DTO 形状、源词锚、ADR-0028 阈值及其原有测试覆盖。金额和固定短语待另议。不得写入既有工件或调用模型、联网采集、翻译和渲染。
- 定向验证运行 `.venv/bin/python -m pytest tests/archive_core tests/transcription tests/srt_processing -q -m "not live"`。覆盖不同域名和后缀、尾词逗号及真实句号、普通句末、缩写、域名外标点和数字逗号。验证最小保护可追溯，常规分块和末轮长停顿均不会切开域名。

## 验收标准

- 审查 diff 并独立执行 `.venv/bin/python -m pytest tests/ -q -m "not live"` 与 `git diff --check`。
- 依 NB-25 的冻结指纹和复验命令复现 v11 的 1,675／2,165 块，使用相同的对齐、实际 PTS 与缓存句法运行候选。核对 Part 1 `s675` 的 `w14133/w14134` 同块且保护恰好覆盖两词；Part 1 `s33` 的 `w488/w489` 继续同块，原分组一致。
- 对两场逐块核对词锚、来源、句章、说话人、现有保护和未受影响窗口。审读变化块与邻块并用实际 PTS 复算预算、读速及告警。保留命令、两场回执和输入指纹。

## 负责人验收

- 审查代码和定向测试。定向离线 **1434 通过**。负责人运行完整离线套件，结果 **3169 通过、1 跳过、6 排除**。用默认及三种定制缩写策略对照 1,104 项句界判定，结果一致。 [完整离线日志](../../../output/adr0029-frozen-acceptance-20261202-8Apq6S/pytest.txt) · [句界对照](../../../output/adr0029-frozen-acceptance-20261202-8Apq6S/sentence-policy-equivalence.json)
- 独立重放两场 v11 和 v12，使用生产分块入口、相同的冻结对齐、实际帧与缓存句法。两场各 **1,675／2,165** 块，告警 **739／1,343**，旧硬保护和原输入指纹保持。以源词逐块校验文本、词时间、句章与说话人边界，实际 PTS 下的预算和告警全部复算一致。句界判定位置一致，零新句法推理。 [Part 1 对照](../../../output/adr0029-frozen-acceptance-20261202-8Apq6S/part1.json) · [Part 2 对照](../../../output/adr0029-frozen-acceptance-20261202-8Apq6S/part2.json) · [PTS 复算](../../../output/adr0029-frozen-acceptance-20261202-8Apq6S/metrics.json)
- Part 1 唯一变化窗口为 `s675` 的 `w14125–w14135`。切点从 `w14133/w14134` 移到 `w14130/w14131`，得到 `And we have put up it | on the berkshirehathaway. com site,`，两侧基础窗 **5.483／2.461 秒**，基础读速 **3.83／14.22 CPS**。新切点的 20 ms、1 个实测空帧继续报告短帧间隔。原先已同块的 `w488/w489` 及 `w1309/w1310` 仅新增最小保护证据，块与邻块一致。ADR-0028 在 `s516` 的切点保留。Part 2 分组及保护逐项一致。
- 从仓库根使用下列命令复验。在新证据目录复制验收脚本和 v11 源码快照即可重跑，验收脚本中的 v11、v12 回执均只新建。此次运行覆盖文本和时序，实际听看及双语成品质量待复核。

```shell
evidence_root=output/adr0029-frozen-acceptance-20261202-8Apq6S
for part in 1 2
do
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$evidence_root/baseline-v11/src" .venv/bin/python -B "$evidence_root/replay.py" "$part" v11
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src .venv/bin/python -B "$evidence_root/replay.py" "$part" v12
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src .venv/bin/python -B "$evidence_root/replay.py" "$part" verify
done
.venv/bin/python -B "$evidence_root/audit_metrics.py"
```
