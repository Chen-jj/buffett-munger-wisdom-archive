# ADR-0040 渲染视觉断行规则修正：单行优先、非句末句点与分级软保护

2026-12-17（Asia/Shanghai）。**已实施并归档，离线技术验收通过；新规则下的实片烧录、连播与核听待另行授权。** 实施提交 `583ec72`。

## 决策

排查 CNBC 2020 Part 1 与 Part 2 全量 3,824 条成片渲染计划发现，106/106 条英文折行与 21/64 条中文折行本可单行放进 `1632 px` 安全宽度，却被强制拆为两行，集中表现为 `G. Jane`、`Dr. Fauci`、`Mr. Jackson`、`U. S. Treasury`、`i. e.`、`D. C.`、`berkshirehathaway. com`、`uh...` 以及中英混排 `副董事长G. | Jane`（次行带行首空格）、`这就像Dr. | Faust一样`。根因是旧版 `pixel-wrap.v5` 未把单行优先纳入评分，且将任意 `.` 视为强句末标点，同时缺乏超宽折行时的跨空格紧密词组保护与极端孤行护栏。

- **工件身份隔离**：将 `RENDER_LAYOUT_VERSION` 从 `pixel-wrap.v5` 升至 `pixel-wrap.v6`，通过 `RenderProfileDTO.sha256` 自动隔离旧版渲染计划与清单（`overwrite=False` 触发 `artifact_conflict`）。[渲染契约](../../../src/archive_core/interfaces/rendering.py)
- **评分优先级**：在 [布局模块](../../../src/subtitle_rendering/domain/layout.py) 将 `choose_visual_layout` 评分更新为 `(overflow_count, len(offsets), _cohesive_penalty, _boundary_penalty, lexical_penalty, problems, max(widths), variance, offsets)`。能单行放下时始终单行；中文候选断点同步禁止 `text[offset].isspace()`，杜绝次行行首空格。
- **两级软性防拆保护（`_cohesive_penalty`）**：二级原子保护（`+2`）覆盖跨空格点号词组（称谓/标识/月份缩写、人名首字母、空格缩略词、拆开域名）、英文数字与量级/单位（`$8 billion`、`50 percent`、`15 years` 等，排除高频介词 `in`）及中文间隔号 `·`/`・`/`‧` 紧邻两侧（`查理·芒格`、`约翰斯·霍普金斯`）；一级轻保护（`+1`）避免英文无标点行尾挂冠词/介词/不定式 `to`。极端窄屏无其他可行两行方案时按一级→二级优雅退让，避免整片渲染报 `LayoutError`。
- **引号内标点、英文从句优先与 15% 极端孤行护栏（`_boundary_penalty`）**：判标点前剥离左侧尾部右引号/右括号，使 `。”` / `."` 正常识别为强句末标点；四档罚分为强句末标点（`0`）< 非极端孤行的弱标点（`1`）< 非极端孤行的英文并列/从属连词前（`2`，如 `and`/`but`/`because`/`which`）< 普通词隙与非句末 `.`/`...`（`3`）。经实测 `HarmonyOS Sans SC Medium` 在 16:9（27 汉字/行）与 4:3（23 汉字/行）下的容量与 43 条真实超宽中文分布，取 `min(widths) / sum(widths) < 0.15` 作为弱标点/连词降级阈值，拦住 ≤ 4 字中文孤词与 1–2 短英文词（`所以，`、`Now,`），同时保留 ≥ 5 字完整分句（如 Part 2 `c247` 的 5 字 `当时想的是`，占比 17.2%）。
- **共享词表层与上游契约隔离**：在 [共享词表层](../../../src/archive_core/domain/spoken_text.py) 新增 `COHESIVE_PREFIX_ABBREVIATIONS`、`NON_TERMINAL_ABBREVIATIONS`、`RENDER_DOMAIN_SUFFIXES`（在原 7 后缀基础上为渲染侧扩展 19 个不与常见英文词重名的现代后缀如 `io`/`ai`/`co`/`dev`/`uk`，避开 `.in`/`.it`/`.to`/`.me`）、`ENGLISH_NUMERIC_UNITS`、`is_cohesive_dot_pair`、`is_non_terminal_period` 与 `is_adjacent_english_number_unit`。保留 `DEFAULT_ENGLISH_ABBREVIATIONS` 与 `is_split_domain` 默认 7 后缀不动，确保 `sentence-boundary.v3` 与 `srt_processing` 分块零变更。

否决保留“单行可放时强标点主动折两行”（造成短双句碎行与中文字幕随英文行数跳动）；否决硬性禁止紧密词组断行（极端窄屏会触发 `LayoutError`）；否决引入轻量标注模型（16:9 单行优先后 98%+ 字幕不折行，纯确定性规则零开销且可完整复验）；否决盲目匹配全部两字母国家后缀（与英文高频词冲突）；否决 20% 孤行阈值（误伤 5 字分句 `c247` 并劈开“资本项目”）；否决中文双破折号 `——` 与双人对话 `- ` 特判（初译已禁用双破折号，上游已按说话人切屏）。

## 验收证据

- **单元测试与契约回归**：覆盖单行优先、15% 孤行护栏、引号内标点、英文从句连词优先、一级虚词/二级原子逐级软退让、称谓/首字母/空格缩略词/多点缩写/拆开域名（含 `.io`/`.ai`/`.dev` 与 `.it`/`.in` 防误判）/英文数字单位/中文 `·` 中英混排及 `pixel-wrap.v6` 拒绝旧 `pixel-wrap.v5` 身份。[布局测试](../../../tests/subtitle_rendering/test_layout.py) · [渲染契约测试](../../../tests/archive_core/test_rendering_contracts.py)
- **真实字体只读回放与人工抽检**（本机 `HarmonyOS Sans SC Medium`、`allow_download=False`，零写入 `output/`）：
  - CNBC 2020 Part 1（1,669 条）：16:9 英文折行 `43 → 0`，中文折行 `39 → 29`（10 条单行误折含 `G. Jane` 收敛为单行，29 条真超宽折点 0 漂移）；4:3（`1440×1080`）英文超宽折行 1 条；二级原子误拆 0 处。
  - CNBC 2020 Part 2（2,155 条）：16:9 英文折行 `63 → 0`，中文折行 `25 → 14`（11 条单行误折含 `Dr. Faust` 收敛为单行，14 条真超宽折点 0 漂移）；4:3（`1440×1080`）英文超宽折行 4 条；二级原子误拆 0 处。
  - 人工抽检 12 条真实 16:9 中文、真实 4:3 英文、窄宽历史高危句（`Dr. Fauci`、`berkshirehathaway. com`、`$124 billion`）及未见通用样例（`Now,` 降级 + `Prof. Graham` + `15 years` + `because`、`openai. ai` + `$8 billion`、`所以，` 降级 + `查理·芒格`/`约翰斯·霍普金斯`），确认排版观感与极端窄宽软退让符合预期。
- **全量离线测试与边界门禁**：2026-12-17 从仓库根运行 `.venv/bin/python -m pytest tests/ -q -m "not live"`，**4,093 通过、1 项既有门控跳过、6 项 live 排除**；架构边界 33 项全部通过；`git diff --check` 无异常。[架构边界测试](../../../tests/test_architecture_boundaries.py)
