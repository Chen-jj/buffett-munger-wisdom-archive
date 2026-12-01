# ADR-0022 优化 CNBC 逐字稿说话人标签

2026-11-29（Asia/Shanghai）提议。2026-12-01 用户确认实施，状态为**已实施，技术验收与抽听通过**。

## 背景

CNBC 经常在一轮发言的首段写 `姓名:`，后续段落省写姓名。采集目前逐段独立提取姓名。2020 年股东大会 Part 2 的 610 个段落里有 449 个没有显式姓名。第 5 章第 3 段标了 `WARREN BUFFETT`，第 4 至 19 段无显式标签，第 20 段才以 `GREG ABEL` 开头。第 19 段的 `Greg, you've been watching …` 因此在切句工件中是 `speaker_label: null`。 [CNBC Part 2 逐字稿](https://buffett.cnbc.com/video/2020/05/04/berkshire-hathaway-annual-meeting-qa---may-02-2020.html) · [冻结段落工件](../../../output/cnbc-2020-adr0021-20261129/run-accepted-2/cnbc_2020_part2/chapters.json)

## 已确认规则

- 按章节从前往后读。段首显式姓名生效，同章后续无标签段落沿用最近一次显式姓名。遇到新的显式姓名立即切换。进入新章清空前值，首个显式标签出现前保持未知。
- 保留姓名是官网显式标注还是从同章前文沿用的区别，便于复核。该规则应用于 CNBC 结构化逐字稿的段落，融合和切句消费对应的姓名及来源。
- 保持空标签的现行做法保留了原文缺省状态，但会丢掉下游可用的发言轮次信息。章内沿用能补上 CNBC 常见的续段省写，准确性仍依赖官网段首标签与实际换人位置吻合。

## 工件与复用

- `chapters.json`、融合官网 token 及 `source_alignment.json` 的句子以可选 `speaker_label_source` 保存 `explicit` 或 `inherited`。同句同时有显式和继承证据时采用 `explicit`。缺少说话人时保留空姓名，省略来源。人读逐字稿只显示官网显式姓名。
- 旧 CNBC 逐字稿的非空姓名按显式证据读取，重新执行融合时在内存补齐来源，验证并保留旧章节哈希。新策略进入 CNBC 融合缓存身份，继续复用音频、VAD、ASR 和词对齐。需要新结果时使用新工作区或显式回放。此前成功的运行回执仍可只读校验。

## 验收

- 用冻结的 CNBC 2020 两场 `chapters.json` 作为输入，在独立工件回放前后对照。Part 2 第 5 章第 19 段及对应点名句应归 `WARREN BUFFETT`，紧接的两声 `Yeah.` 仍归 `GREG ABEL`。点名句末保有换人边界，两声 `Yeah.` 之间无换人标记。 [冻结切句工件](../../../output/cnbc-2020-adr0021-20261129/run-accepted-2/cnbc_2020_part2/source_alignment.json)
- 定向验收覆盖显式姓名、同章连续省写、显式换人和新章首个标签前的未知段落。显式标签、逐字稿正文、段落顺序、章节及词级时间锚保持一致。抽听长续段、短接话和插话，记录误归人及断点偏移。
- 核听样本覆盖 Part 1 的长续段及 Part 2 的短接话和插话。现行换人判定及历史回归见 [ADR-0017](0017-sentence-boundary-evidence.md#3-可靠换人独立于标点与停顿)。

实施与逐项核对见 [NB-21](../tasks/NB-21-cnbc-speaker-labels.md)。
