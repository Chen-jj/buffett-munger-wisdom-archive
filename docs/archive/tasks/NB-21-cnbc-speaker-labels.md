# NB-21 CNBC 逐字稿说话人标签

状态 **已完成，技术验收与抽听通过**。执行 [ADR-0022](../decisions/0022-cnbc-transcript-speaker-labels.md)。以主干 8a76378 及 CNBC 2020 两场 ADR-0021 的冻结工件为基线。仅实施章内段落说话人继承与来源传播。

## 分工与允许路径

- 实现子 agent 负责 `src/acquisition`、`src/archive_core`、`src/transcription` 的最小生产变更、相应公开契约指南与定向回归。跨层保存和回读测试放 `tests/orchestration/integration/offline/`，纯规则和序列化测试留在模块测试目录。依次完成段落 DTO 与生产采集输出、融合 token 与切句发布、定向验收。
- 使用可选字段 `speaker_label_source` 区分 `explicit`、`inherited`。源章内部从显式标签向前继承，进入新章重置。章首无标签保持未知。已标为继承的段落不能成为新的显式锚。旧 CNBC 冻结段落的已有姓名来自旧版显式解析，读取后适用同一条纯规则。人读 `transcript.txt` 继续反映显式姓名和正文。
- 切句消费融合词的官网词映射。同句有显式段落来源时记录 `explicit`，仅有继承证据时记录 `inherited`。无可靠映射时保持未知。维持换人、章节、标点和纯 ASR 前缀保护。缓存身份绑定 CNBC 说话人策略及输入哈希，上游声学工件可复用。
- 维持对齐、正文选稿、词锚、章节、下游分块与翻译规则。子 agent 只实现分配范围，返回差异、定向测试和实际风险。真实模型、联网、覆盖库存工件、提交及推送均不在实现授权内。

## 负责人独立验收

1. 审查差异和定向用例。验证采集保存、旧形状读取、来源标记往返、章内连续继承、多次换人、章首未知、舞台注记、非 CNBC 和 ASR-only 保持原行为。
2. 在新输出根用 ADR-0021 的两场 `chapters.json`、`aligned_asr.json` 和已记录声学返回通过生产阶段回放。逐词比较文本、时间及溯源，逐段比较标题、正文、顺序、显式标签。复核 Part 2 第 5 章第 19 段的点名归 Buffett，两个 `Yeah.` 均归 Greg，检查全部边界差异。核对原文件指纹，以及同进程和新进程复用时零查询、零阶段写入。
3. 从两场库存音轨抽查长续段、短接话和插话，标明时间窗、误归及断点偏移。负责人独立执行 `python -m pytest tests/ -q -m "not live"`。记录证据并更新交接，验收条件满足后提交并合入本地主干。


## 验收结果

| 检查 | Part 1 | Part 2 |
| --- | ---: | ---: |
| 继承姓名的段落 | 321 | 449 |
| 继承姓名的句子 | 632 | 859 |
| 无说话人证据的句子 | 8 | 11 |
| 逐字段对照的词数 | 15,504 | 20,400 |
| 冻结与候选的句数 | 均为 740 | 均为 1,147 |

- 章节标题、段落文本、顺序、显式姓名和舞台注记逐项一致。融合和切句的词正文、ID、时间及溯源逐字段一致。章节与编辑注记一致。句界位置全部一致。
- Part 2 第 5 章第 19 段和点名句归 Warren Buffett，来源为继承。第一声、第二声 `Yeah.` 均来自 Greg Abel 的显式段落，两声之间保持标点断句。唯一变化的断点来源是 Part 2 `w462` 之后的 `00:03:22.100`，即 Buffett 的 “We got another Charlie here.” 后接 Greg。既有句界改由换人解释，位置未移动。
- 本轮核听由用户确认。Part 1 `00:47–01:04` 的续段由 Buffett 发言。Part 2 `14:43.500–14:51.500` 的点名后两声 `Yeah.` 同属 Greg。Part 2 `04:29–04:41` 的 Becky Quick 插话位于 Buffett 的两段发言之间。三段均符合描述，未报告误归或明显偏移。插话处冻结转录缺少官网记录的开头 “All right. The next question”，本次逐词对照确认候选沿用此基线。补充的 `w462` 片段仅做工件对照。
- 正式回放消费 ADR-0021 冻结的章节与声学输入，在新目录运行生产融合和切句。同进程及新进程复用均为零记录评分查询、零阶段写入，原输入哈希、mtime 和 inode 保持一致。测试为 **3047 passed / 1 skipped / 6 deselected**，定向验证为 **485 passed**。运行命令为 `python -m pytest tests/ -q -m "not live"`。

[隔离回放回执](../../../output/cnbc-2020-adr0022-20261201/final.cJQLKD/replay_receipt.json) · [新进程复用回执](../../../output/cnbc-2020-adr0022-20261201/final.cJQLKD/new_process_reuse_receipt.json) · [回放脚本](../../../output/cnbc-2020-adr0022-20261201/final.cJQLKD/acceptance_replay.py) · [核听时间窗](../../../output/cnbc-2020-adr0022-20261201/acceptance.I45xMP/listening/windows.json)
