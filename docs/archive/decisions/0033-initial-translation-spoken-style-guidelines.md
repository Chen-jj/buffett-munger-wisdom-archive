# ADR-0033 初译口语表达与中文风格规范

2026-12-11（Asia/Shanghai）。状态为**已实施并归档（`6ff22fb`）**；全片 v6 初译重跑与成片核听仍待单独授权。本 ADR 确定中文字幕表达风格、标点排版、精简术语表收敛及条件式后处理提示词对齐口径，不增删英文块也不改变分块边界。

## 问题与收敛依据

在 [ADR-0011 初译契约](0011-contextual-chunk-translation.md) 下，初译按英文候选块 1:1 产出简体中文。既有提示词已确立语义忠实底线，但长片实测暴露了五类纯中文表达层失范：

1. **省略号滥用**：大量出现双省略号 `……`（渲染字体 `Hiragino Sans GB` 30px 下占 2 个汉字宽），多来自块内卡顿、普通跨屏未完句及逐字翻 `uh/um` 的「呃……」。
2. **破折号与书面复杂标点过重**：高频出现 `——`（曾引发双破折号跨视觉行拆裂）、块尾顿号 `、`（曾导致换行落到顿号开头渲染失败）、块尾冒号 `：` 与分号 `；`。
3. **填充词、结巴与重复词前后不一**：同类口语时译时省，`very, very` 机械写成「非常、非常」。
4. **全半角、空格与四位数写法分裂**：中英混排空格不一，偶发半角 `()` / `,`，四位数混用千分位逗号（`1,498`、`2,000`）。
5. **专名中英分裂与术语表冗余**：旧术语表 20 条包含过多高频通用词（易误触 T7），却漏掉易漂移或易留英文的锚点；同时偶发 `Charles 芒格` 类中英拼盘或随机音译普通提问者。

本规范参考 Netflix 简体中文/英文 Timed Text Style Guide 与 Amazon Prime Video Subtitling Guidelines（§3.1–3.4、§5.3），并保持与既有忠实度、英制单位及外币规则兼容。

## 已确认决策与被否决候选

### 1. 口语填充词、结巴与重起（Prime §3.1）

- **纯犹豫音与无实义口头禅**：`uh`、`um`、`er`、`ah`、`the uh...` 默认省略；`well`、`now`、`you know`、`like` 及句首 `and` 无实义时省略，仅在承担转场、缓和或反问语气时简洁保留。
- **1:1 非空占位**：纯犹豫音整块（如 `the uh...`）输出单个 `…`；独立连词块（`So`、`And`）输出最短自然衔接（`那么`、`而且`），交由后处理 T8 决定是否整条省略。
- **块内结巴与跨块重起**：块内单字重复与同块即时修正直接顺译；普通长句跨屏前块尾**不加标点**；真正说到一半放弃并在下一块重起时，前块尾用单个 `…`（如 `这就很…`），严禁脑补未说出的词。
- **重复词**：无意连说词（`that that`）只译一次；修辞强调词（`very, very`、`far, far, far`）改用自然中文强调词（`极其`、`远比以前好得多`），不用机械顿号叠词。

### 2. 省略号与破折号（Netflix 单省略号 + 禁破折号）

- 统一只用**单个 `U+2026`（`…`）**，禁用 `……`、`...`、`U+22EF`；句首严禁使用 `…`（整块仅含 `…` 占位除外）。
- `…` 仅限四类场景：(1) ≥ 2 秒长停顿或语气渐弱；(2) 被打断或跨块放弃重起（块尾）；(3) 极少数有实质语义转向的即时改口（如 `all — virtually all` → `所有…其实是几乎所有`）；(4) 纯犹豫音整块占位。
- **全面禁用破折号 `——`、`—`、`--`**：普通插入语一律用全角逗号 `，`。

### 3. 标点、全半角与中英空格（方案 2 + 无空格）

- 块内按需保留全角 `，` 与 `、`；**每条字幕块尾不加 `。`、`、`、`，`**（仅保留必要的 `？`、`！`、`”`、`》`、`…`；陈述性直接引语收束于块尾时引号内省略 `。`，问/叹句保留 `？`/`！`）。
- 禁用分号 `；`、跨屏孤立块尾冒号 `：`（仅同屏紧接 `：“` 或同屏解释可用 `：`）及叠用标点（`!?`/`?!`/`??`/`!!`）。
- 引号统一全角 `“”`（嵌套 `‘’`），跨多屏引语仅在整段首尾加引号，不逐屏重复；书籍/报刊/节目/影视用 `《》`，年报/`10-Q`/提案不加 `《》`。
- 中文标点全角，数字/`%`/保留英文半角；禁用全角数字/字母/`％`；四位数不加千分位逗号（`1498`、`2000`）；不混写阿拉伯与中文数字（保留 `10亿`、`390万`）；**中英混排、中数混排统一不加空格**。

### 4. 专名、间隔号、币种单位与反“伪精炼”

- 外国（非日韩）人名使用标准间隔号 `·`（`U+00B7`），禁用 `・`、`•`；仅首字母缩写的人名去点（`T.K.` → `TK`）；公司/机构名不加间隔号。
- 公知人物、公司、地名、称谓及高频与会主讲人/主持人（含单名指代 `Warren`/`Charlie`/`Greg`/`Ajit`/`Becky`）一律使用规范中文，禁用中英拼盘；普通提问者及疑似 ASR 误听（`a JET`、`FLM`、`G. Jane`、`Dr. Faust`）保留原拉丁拼写与标点（避免被 `T.K. → TK` 误剥点）；惯用财经/科技品牌保留英文原拼：`GEICO`、`BNSF`、`AIG`、`FDIC`、`YouTube`、`Zoom`。
- 外币不换算人民币，保留英制计量口径（`盎司`、`英尺`、`英里`、`英亩`）；严禁省略数字、货币、单位、分母、比较口径（`by value`、`per 8-ounce serving`）、限定词、部分否定、条件或程度副词。

### 5. 承载方式与被否决候选

- **否决运行时正则自动改写**：跨屏引号配对、语义转向 `…` 与未完句区分均依赖语义上下文，机械正则会破坏忠实度；规则全部写入 Prompt 与 5 组泛化正反例，升级至 [prompt.py](../../src/translation/domain/prompt.py) `PROMPT_VERSION = "translation.contextual-chunks.zh-hans.v6"` 与 [translation_zh_hans_v1.txt](../../src/translation/application/prompts/translation_zh_hans_v1.txt)。
- **精简术语表（20 条 → 15 条）**：在 [translation_glossary_v1.json](../../src/translation/application/translation_glossary_v1.json) 仅保留“新 Prompt 覆盖不到”和“弱模型易漂移”词条：
  - 保留 6 条：`underlying value`（防漂移为`底层价值`）、`mathematical edge`（防`数学优势`）、`Buffett Limited Partnership`（防`企业`）、`See's Candy`、`net worth`、`Ajit Jain`；
  - 新增 9 条：`Ben Graham`/`Benjamin Graham` → `本·格雷厄姆`、`See's` → `喜诗糖果`、`S&P 500`/`S& P 500` → `标普500`、`Standard Poor's` → `标普`、`PacifiCorp` → `太平洋电力公司`、`Precision Castparts` → `精密铸件公司`、`FDIC` → `FDIC`（防弱模型展开为`联邦存款保险公司`）；
  - 移除 14 条：弱模型无术语表 100% 命中的高频词（`Warren`、`Buffett`、`Charlie`、`Munger`、`Berkshire`、`Coke` 等），降低 T7 误触风险；不加入裸 `Ajit` 以免误命中 `Ajit Jains` 测试用例。

## 实施踩坑与跨阶段对齐教训

1. **初译改风格，后处理 Judge / Refiner Prompt 必须同步对齐**：v6 初译去掉了块尾 `。`/`，`/`、` 并禁用 `——`/`……`、改用无空格混排后，条件式局部后处理（[postprocessing.py](../../src/translation/domain/postprocessing.py)）若仍用旧通用指令，Judge 会把合法的 v6 断句/去标点当成缺陷，Refiner 在 T1–T8 局部修文或重切时也会把译文拉回旧书面标点与空格习惯。已将 `judge_prompt` 与 `refiner_prompt`（`revise_text` / `adjust_boundary` 双模式）同步对齐 v6 规范，并保持 `POSTPROCESSING_VERSION = "conditional-bilingual-postprocessing.v1"`（由 `judge_prompts` / `refiner_prompts` 指纹锁定缓存身份）。
2. **与会高频单名与 ASR 误听标点边界**：实测显示即使强模型在仅出现单名（`Ajit`、`Greg`、`Becky`）的批次也会留英文，而词表又不能加裸 `Ajit`（防 `Ajit Jains` 边界误触），需在 Rule 18 与 Refiner 规则中显式声明；同时 `T.K. → TK` 需明确限定仅用于纯首字母缩写，避免把 `G. Jane` 剥成 `G Jane`。

## 验证与证据摘录（Git 管理与受控实测）

- **代码与提交**：已合入 `main`（`6ff22fb`）；核心回归位于 [test_translation_prompt.py](../../tests/orchestration/integration/offline/translation/test_translation_prompt.py) 与 [test_chunk_workflow.py](../../tests/orchestration/integration/offline/translation/test_chunk_workflow.py)（含 v5 manifest 及旧术语表哈希在 `overwrite=False` 时触发 `artifact_conflict` 不静默复用）。
- **离线测试**：定向翻译测试 `354 passed`，全量非 live 套件 `3401 passed, 1 skipped, 6 deselected`（均在 `6ff22fb` 提交前最终状态跑通）。
- **受控实测摘录**：
  - 弱模型无术语表筛词（`gemini-3.5-flash-lite`，100 条候选语境句）：77 命中、23 漂移/漏译（`FDIC` 展开、`See's` 与 `S& P 500` 留英文、`underlying value` / `mathematical edge` / `PacifiCorp` / `Precision Castparts` 漂移）。
  - 纯初译 v5 vs v6 对照（`codex-cli-chatgpt` / `gpt-5.6-sol`，CNBC 2020 v15 `part1`/`part2` 代表片段、未见对照片段及红线探针共 11 批 376 块）：376/376 1:1 非空；`double_ellipsis` 17→0、`dashes` 16→0、`semicolons` 5→0、`trailing_period` 183→0、`trailing_comma` 118→0、`trailing_dunhao` 4→0、`trailing_colon` 4→0、`cjk_latin_space` 9→0、`mixed_charles_munger` 4→0，跨屏引号配平、保留 `a JET`/`FLM`/`G. Jane`/`The Telling Investor` 原拼与全部忠实度红线无退化。
