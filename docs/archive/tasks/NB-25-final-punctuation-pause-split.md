# NB-25 句内标点长停顿末轮切分

2026-12-02（Asia/Shanghai）。依赖 [ADR-0028](../decisions/0028-final-punctuation-pause-split.md) 与下列两场冻结输入。技术验收完成。

- 实现子 agent 修改 `src/srt_processing/domain/chunking.py`、`src/srt_processing/domain/chunking_policy.py` 及 `tests/srt_processing/` 的最小必要测试。沿用现有硬保护、读取预算和分组入口。提交 diff 和定向测试结果，任何发现的范围外问题另记。产物、上游、翻译和渲染代码无需改动。源码与测试之外的文档和验收由负责人维护。
- 负责人审查实现和测试，运行 `.venv/bin/python -m pytest tests/ -q -m "not live"`。使用已存缓存句法和实际 PTS 回放两场，与基线逐字段比较。验收要点为 Part 1 仅新增一处切点、Part 2 分组一致、全部原边界与词锚完整、告警数保持以及原工件指纹一致。

## 冻结输入

基线来自 `5a7891a` 的英文分块 v10，位于 `output/nb24-20261202-fresh-regression/unified-window64/`。回放前核对对齐、分块、实际帧、报告、清单及缓存句法工件指纹。

| 场次 | `source_alignment.json` SHA-256 | `source_chunks.json` SHA-256 |
|---|---|---|
| Part 1 | `8103da173f6f6d6411587cdb13af5e11cfc4b5581925605cc47ceba2c5c7a72c` | `964287fcdc699733096b2718ea19b1d1fd9113c5abd541b0fc79628c53a846c5` |
| Part 2 | `c332caefdcccce60680de1dede98f00261474ee0f93ef46e97204cf1016516b5` | `2d63be166e20a30bf66ef06c475c9d7a9ec6bfe179297a8c3898f88920f311a1` |

## 负责人验收

- 独立审查实现及 22 个新分组测试参数场景，核对末轮位置、源标点单独取证、帧门槛、包含等号、两侧读速、保好规则及策略配置。实现子 agent 的模块离线套件 **633 通过**。负责人运行完整离线套件 **3154 通过、1 跳过、6 排除**，`git diff --check` 通过。 [完整离线日志](../../../output/adr0028-frozen-acceptance-20261202-8HIbb1/pytest.txt)
- 复用两场冻结词、帧和句法证据，由 `build_source_chunks` 在内存生成 v11。Part 1 **1,674 → 1,675**，只在 `s516` 的 `w10999 / w11000` 间新增切点，空档 **2,020 ms / 60 帧**，两边 **2,301／2,241 ms**。Part 2 **2,165 → 2,165**。原切点和词锚保留，其他块除位置编号外逐字段一致。技术告警保持 **739／1,343**，基线与句法输入指纹保持，零新句法推理。 [Part 1 回执](../../../output/adr0028-frozen-acceptance-20261202-8HIbb1/part1.json) · [Part 2 回执](../../../output/adr0028-frozen-acceptance-20261202-8HIbb1/part2.json)
- 在仓库根运行下列命令复验。试验输出为标准输出中的回执；原工作区继续供后续只读对照。此次技术验收覆盖冻结文本与时序，百分比片段的实际听看和语义取舍尚待复核。

```shell
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src .venv/bin/python -B output/adr0028-frozen-acceptance-20261202-8HIbb1/replay.py 1
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src .venv/bin/python -B output/adr0028-frozen-acceptance-20261202-8HIbb1/replay.py 2
```
