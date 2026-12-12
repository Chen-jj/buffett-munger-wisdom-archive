# 当前交接

最近核对 **2026-12-12（Asia/Shanghai）**。

## 待复核

- **整片语义同步和出版质量待复核。** NB-12 的 c69「每天」提前 4.042 秒，c66/c69「8 盎司装」窄化计量口径，c162 双破折号跨行。负责人审读 97 源句、抽查 18 帧，未连播全片、核听或签字。旧短片基线在上次盘点时未找到，继续对照前需找回可验证的基线或确认替代输入。
- **ADR-0034 全片真实流程待复核。** 已有两场离线干跑和 CNBC v15 Part 1 的三章真实后处理切片证据。全片后处理、烧录及原声核听需要本轮授权。 [ADR-0034](docs/archive/decisions/0034-conditional-bilingual-postprocessing-judge-refiner.md)
- 英文分块合块取舍和相关核听见 [英文分块评分与救援](docs/archive/decisions/0023-chunking-speaker-change-guard.md#相邻完整句合块验收)。尚未验收的融合留出样例和 `The—` 长词区间见 [融合与句界证据](docs/archive/decisions/0017-sentence-boundary-evidence.md)。

## 待决事项

- 全片 v6 初译待另行授权。 [ADR-0033](docs/archive/decisions/0033-initial-translation-spoken-style-guidelines.md)
- P2「精致校对」仍待启用方案。全量审校和局部审校的产物身份需隔离。 [ADR-0034](docs/archive/decisions/0034-conditional-bilingual-postprocessing-judge-refiner.md)
- 双语烧录渲染视觉规范与跨平台字体已按 ADR-0035 原位落地并通过全量离线与受控真实渲染验收（待最终审阅、提交及 ADR 归档；原静态抽帧预览议题归口至 ADR-0036）。 [ADR-0035](docs/decisions/0035-subtitle-rendering-profile-v2-and-preview.md)
- 分层质量验收体系（三层 QC、分布指标、跨语料黄金留出集及渲染静态抽帧视觉护栏）处于讨论中。 [ADR-0036](docs/decisions/0036-tiered-qc-and-holdout-acceptance.md)
- **V2 TODO**：面向任意领域视频的下一代语义断句（LLM/轻量模型边界亲和度 + 确定性 DP 全局求解），待 V1 闭环及跨语料留出集建立后评估启动。 [V2 TODO](docs/todos/v2-todo.md)

## 最近验证

- **ADR-0035 双语烧录渲染规范落地并通过受控真实渲染验收。** 现行生产渲染链路已原位覆盖为 `bilingual-burnin.harmonyos-1920x1080.v2`（`pixel-wrap.v5`、`bilingual-ass.dual-style.v2`，无 v1 兼容分支），`.gitignore` 已隔离 `fonts/`，实现缺失时自动下载至临时目录并校验 SHA-256（`6ed1553edccddc48eb27ff25d134a4a715cf54211238d4840b3038576cba1944`、`8,227,312` 字节）后原子落盘至 `fonts/HarmonyOS_Sans_SC_Medium.ttf`（离线禁用网络、严禁 fallback）；独立 `ZH`/`EN` 双样式（60/36px、`#FFFFFF`/`#EAE2B7`、2.5/2.0px 描边、`&H70000000` 柔影 2.2px、6px 区块间距）、`cnbc-archive-16x9`（底距 124px）/ `clean-16x9`（底距 68px）双预设、`< 720p -> 720p` `lanczos` 升采样、4:3 窄画幅适配（54/32px、5.5% 水平边距）及 limited-range `yuv420p`（`color_range=tv`）均已落地。仓库根非 live 测试 `3,499` 通过、`1` 跳过、`6` 排除；受控真实生产渲染验收覆盖 2024 高清（`yuvj420p/pc -> yuv420p/tv`、右下角红标 0 碰撞、同进程与静态复用通过）、1994 亮白桌布（AAC 无损拷贝）、360p 自动升 720p、原生 4:3（`1440×1080`）及历史 v1 manifest 触发 `artifact_conflict`（零写入），7 张实片抽帧已视觉复核无异常。 [验收回执](output/adr0035-impl-acceptance-20261212/acceptance_receipt.json) · [2024 4行抽帧](output/adr0035-impl-acceptance-20261212/frames/2024_hd_cue1_4line_whiteblazer.png) · [1994 亮底抽帧](output/adr0035-impl-acceptance-20261212/frames/1994_bright_cue1_tablecloth.png) · [360p升720p抽帧](output/adr0035-impl-acceptance-20261212/frames/2024_360p_upscale_cue1_720p_upscaled.png) · [4:3窄幅抽帧](output/adr0035-impl-acceptance-20261212/frames/2024_4x3_narrow_cue1_4x3_adapted.png)

- **Gemini Doorbell 真实编排验收通过。** 新增显式 provider `gemini-doorbell`。正式 npm 包 0.1.3 通过本机 Gemini Hydrogen（medium）处理 CNBC 2020 Part 2 的两句既有问答（`03:59.543–04:04.225`）。编排从已冻结分块进入翻译，初译、Judge、Refiner 各调用一次，拆分 106 字符问句得到三条双语字幕。同进程及新进程复用均为零新增模型调用、零正式工件写入。保留五条字幕阅读诊断。仓库根非 live 测试 3,414 通过、1 跳过、6 排除。 [编排回执](output/gemini-doorbell-acceptance-20261212-tHMLXCGd/pipeline_receipt.json) · [验收与复用回执](output/gemini-doorbell-acceptance-20261212-tHMLXCGd/acceptance_receipt.json) · [后处理报告](output/gemini-doorbell-acceptance-20261212-tHMLXCGd/cnbc_2020_part2/bilingual_postprocessing_report.json) · [双语稿](output/gemini-doorbell-acceptance-20261212-tHMLXCGd/cnbc_2020_part2/final_bilingual_draft.json)
- **Gemini API CLI 真实技术验收通过。** 官方 `gemini-api` 0.7.0，`gemini-api-cli` 显式选用 `gemini-4-hydrogen`。通过本机 `agy` 既有代理的 IPv4 地址复用 CNBC 2020 Part 2 既有问答 s39–s40（`03:59.543–04:04.225`），合并原 `k64`、`k65` 构成 106 字符的 T1 验收块。真实调用为 1 次初译、1 次 Judge、1 次 Refiner。Refiner 拆分问句，得到 3 条双语字幕，无回退。同进程及新进程复用核实零新增模型调用、零正式工件写入。保留 6 条字幕阅读诊断。代理配置和 AI Studio key 由本机提供。 [验收回执](output/gemini-cli-acceptance-20261211-short-VNpLQMt0/acceptance_receipt.json) · [双语稿](output/gemini-cli-acceptance-20261211-short-VNpLQMt0/cnbc_2020_part2/final_bilingual_draft.json)
- Gemini 前两次验收分别遇到 `503` 和地区拒绝，原尝试账本已保留。 [首轮未完成报告](output/gemini-cli-acceptance-20261211-17OmAVtX/partial_acceptance_receipt.json) · [第二轮调用记录](output/gemini-cli-acceptance-20261211-followup-dUVGJjhg/provider_calls.jsonl)
- Gemini 初译、Judge 和 Refiner 的结构化请求均通过官方 CLI 离线预演，现有初译和后处理入口通过本地模拟 HTTP 走通。仓库根非 live 测试 3,409 通过、1 跳过、6 排除。 [离线预演](output/gemini-cli-acceptance-20261211-17OmAVtX/cli_dry_run_receipt.json)
- **ADR-0033 已归档（`6ff22fb`）**：`PROMPT_VERSION` 升至 `translation.contextual-chunks.zh-hans.v6`，`translation_glossary_v1.json` 收敛至 15 条高信噪比词条（`Standard Poor's` 译为 `标普`），条件式局部后处理的 Judge / Refiner 提示词已同步对齐 v6 风格，并记录“初译改风格须同步对齐后处理提示词”的跨阶段约束。 [ADR-0033](docs/archive/decisions/0033-initial-translation-spoken-style-guidelines.md)
- 受控纯初译 v5 vs v6 对照（CNBC 2020 v15 代表片段、未见对照片段及红线探针共 11 批 376 块）与弱模型无术语表筛词（100 候选词）均通过；离线测试 `354` 条翻译测试通过、完整非 live 套件 `3,401` 通过、`1` 跳过、`6` 排除，且已确认 v5 清单与旧术语表在 `overwrite=False` 时触发 `artifact_conflict`。
- 13 份归档专题的证据可在仓库内直接查阅。链接检查通过，完整离线套件 3,393 通过、1 跳过、6 排除。
