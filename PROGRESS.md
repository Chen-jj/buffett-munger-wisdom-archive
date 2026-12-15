# 当前交接

最近核对 **2026-12-15（Asia/Shanghai）**。

## 待复核

- **ADR-0038 全片真实流程待另行授权。** 在新输出根复用已核验的上游输入和本机精确字体，运行 Pass 1 与 Pass 2、预览和全片烧录，并验证同进程与新进程复用的模型调用数、正式工件写入数均为零。检查 `qc_report.html` 的 R1–R6 和成片后的 R7，抽看跨屏常驻中文与 2→1 行英文切换，连播并核听原声，分别记录技术验收、语义同步和出版质量。 [ADR-0038](docs/archive/decisions/0038-single-line-chinese-display-merge.md)
- **整片语义同步和出版质量待复核。** NB-12 的 c69「每天」提前 4.042 秒，c66/c69「8 盎司装」窄化计量口径，c162 双破折号跨行。负责人审读 97 源句、抽查 18 帧，未连播全片、核听或签字。旧短片基线在上次盘点时未找到，继续对照前需找回可验证的基线或确认替代输入。
- **ADR-0034 全片真实流程待复核。** 已有两场离线干跑和 CNBC v15 Part 1 的三章真实后处理切片证据。全片后处理、烧录及原声核听需要本轮授权。 [ADR-0034](docs/archive/decisions/0034-conditional-bilingual-postprocessing-judge-refiner.md)
- 英文分块合块取舍和相关核听见 [英文分块评分与救援](docs/archive/decisions/0023-chunking-speaker-change-guard.md#相邻完整句合块验收)。尚未验收的融合留出样例和 `The—` 长词区间见 [融合与句界证据](docs/archive/decisions/0017-sentence-boundary-evidence.md)。

## 待决事项

- 全片 v6 初译待另行授权。 [ADR-0033](docs/archive/decisions/0033-initial-translation-spoken-style-guidelines.md)
- P2「精致校对」仍待启用方案。全量审校和局部审校的产物身份需隔离。 [ADR-0034](docs/archive/decisions/0034-conditional-bilingual-postprocessing-judge-refiner.md)
- ADR-0036 与 ADR-0037 的受控真片端到端验收待另行授权，包括预览切片生成、浏览器音画复核、全片烧录、连播观看及原声核听。 [ADR-0036](docs/archive/decisions/0036-tiered-qc-and-holdout-acceptance.md) · [ADR-0037](docs/archive/decisions/0037-thin-cli-for-qc-and-render-handoff.md)
- **V2 TODO**：面向任意领域视频的下一代语义断句（LLM/轻量模型边界亲和度 + 确定性 DP 全局求解），待 V1 闭环及跨语料留出集建立后评估启动。 [V2 TODO](docs/todos/v2-todo.md)

## 最近验证

- **跨屏中文开引号。** 同一原文句拆成相邻两屏时，开引号随引文放在后一屏。回归覆盖同句连续和跨句两种情况。
- **H.264 色彩范围。** 烧录和预览显式写入 limited-range 标记。此前 2020 两段成片实测为 `color_range=tv`，音轨散列和时长与原片一致。
- **质检预览失败。** R5 或 R6 未通过且预览渲染报错时，仍发布带失败原因的审核报告，烧录仍受红线拦截。三项修复合并后的离线回归为 4,045 通过、1 跳过、6 项 live 用例排除。

- **ADR-0038（`837adfe`）已归档并通过离线验收。** 后处理启用最终稿 v2 和报告 v5，包含 Pass 2 像素与文本硬闸、批次断点续跑和展示组排时复算。SRT 导出报告使用 v2，独立中文按组导出，英文和双语逐屏导出。渲染计划和 ASS 序列化使用 v3，中文按组常驻，英文逐屏更新。质检按组校验时间、来源和单行布局，抽检切片保留完整展示组。历史比对继续读取 `quality_inspection.report.v1`，现行质检清单标记新的规则版本。 [ADR-0038](docs/archive/decisions/0038-single-line-chinese-display-merge.md)
- 负责人在仓库根运行 `.venv/bin/python -m pytest tests/ -q -m "not live"`，**4,044 通过、1 项受控本地媒体回放跳过、6 项 live 排除**。仅导出 ADR-0038 实施暂存树复跑，**4,041 通过、1 项跳过、6 项排除**。架构边界测试单独运行 33 项通过。系统沙箱限制外网访问及对四个冻结目录的写入后复跑全量，结果一致。合成输入经生产编排完成 Pass 2、三轨 SRT 和 QC，R1–R6 全通过。同进程和独立进程只读验证均为零正式工件写入，独立进程禁止外部进程和网络调用。渲染离线用例覆盖 16:9 与 4:3 测量、英文从 2 行切到 1 行时的中文位置、像素中点帧和跨屏 ASS 裁剪。 [编排交接测试](tests/orchestration/integration/offline/test_display_merge_handoff.py) · [批次恢复测试](tests/orchestration/integration/offline/translation/test_display_merge_workflow.py) · [像素校验测试](tests/orchestration/integration/offline/rendering/test_pixel.py)

- **ADR-0036（`eeecad7`）与 ADR-0037（`25aca60`）已归档。** 只读质检、硬红线拦截、成片后 R7 刷新及 `prepare`／`render`／`verify` 两段式交接通过离线验收。离线 editable 安装和两种 CLI 帮助入口通过，仓库根非 live 测试 3,962 通过、1 跳过、6 排除，架构边界测试 33 通过。受控真片端到端验收及音画复核尚未执行，待另行授权。 [ADR-0036](docs/archive/decisions/0036-tiered-qc-and-holdout-acceptance.md) · [ADR-0037](docs/archive/decisions/0037-thin-cli-for-qc-and-render-handoff.md)

- **ADR-0035 已归档（`0264a2b`）**：生产链路已原位启用双语烧录 v2。仓库根非 live 测试 3,499 通过、1 跳过、6 排除。受控实测覆盖字体自动下载与精确命中、2024 高清色彩范围转换及红标零碰撞、1994 亮白桌布及 AAC 无损拷贝、360p 升 720p、原生 4:3 和旧工件冲突零写入。已视觉复核 7 张实片抽帧，全片连播与原声核听未执行。 [ADR-0035](docs/archive/decisions/0035-subtitle-rendering-profile-v2-and-preview.md) · [验收回执](output/adr0035-impl-acceptance-20261212/acceptance_receipt.json) · [2024 4行抽帧](output/adr0035-impl-acceptance-20261212/frames/2024_hd_cue1_4line_whiteblazer.png) · [1994 亮底抽帧](output/adr0035-impl-acceptance-20261212/frames/1994_bright_cue1_tablecloth.png) · [360p升720p抽帧](output/adr0035-impl-acceptance-20261212/frames/2024_360p_upscale_cue1_720p_upscaled.png) · [4:3窄幅抽帧](output/adr0035-impl-acceptance-20261212/frames/2024_4x3_narrow_cue1_4x3_adapted.png)

- **Gemini Doorbell 真实编排验收通过。** 新增显式 provider `gemini-doorbell`。正式 npm 包 0.1.3 通过本机 Gemini Hydrogen（medium）处理 CNBC 2020 Part 2 的两句既有问答（`03:59.543–04:04.225`）。编排从已冻结分块进入翻译，初译、Judge、Refiner 各调用一次，拆分 106 字符问句得到三条双语字幕。同进程及新进程复用均为零新增模型调用、零正式工件写入。保留五条字幕阅读诊断。仓库根非 live 测试 3,414 通过、1 跳过、6 排除。 [编排回执](output/gemini-doorbell-acceptance-20261212-tHMLXCGd/pipeline_receipt.json) · [验收与复用回执](output/gemini-doorbell-acceptance-20261212-tHMLXCGd/acceptance_receipt.json) · [后处理报告](output/gemini-doorbell-acceptance-20261212-tHMLXCGd/cnbc_2020_part2/bilingual_postprocessing_report.json) · [双语稿](output/gemini-doorbell-acceptance-20261212-tHMLXCGd/cnbc_2020_part2/final_bilingual_draft.json)
- **Gemini API CLI 真实技术验收通过。** 官方 `gemini-api` 0.7.0，`gemini-api-cli` 显式选用 `gemini-4-hydrogen`。通过本机 `agy` 既有代理的 IPv4 地址复用 CNBC 2020 Part 2 既有问答 s39–s40（`03:59.543–04:04.225`），合并原 `k64`、`k65` 构成 106 字符的 T1 验收块。真实调用为 1 次初译、1 次 Judge、1 次 Refiner。Refiner 拆分问句，得到 3 条双语字幕，无回退。同进程及新进程复用核实零新增模型调用、零正式工件写入。保留 6 条字幕阅读诊断。代理配置和 AI Studio key 由本机提供。 [验收回执](output/gemini-cli-acceptance-20261211-short-VNpLQMt0/acceptance_receipt.json) · [双语稿](output/gemini-cli-acceptance-20261211-short-VNpLQMt0/cnbc_2020_part2/final_bilingual_draft.json)
- Gemini 前两次验收分别遇到 `503` 和地区拒绝，原尝试账本已保留。 [首轮未完成报告](output/gemini-cli-acceptance-20261211-17OmAVtX/partial_acceptance_receipt.json) · [第二轮调用记录](output/gemini-cli-acceptance-20261211-followup-dUVGJjhg/provider_calls.jsonl)
- Gemini 初译、Judge 和 Refiner 的结构化请求均通过官方 CLI 离线预演，现有初译和后处理入口通过本地模拟 HTTP 走通。仓库根非 live 测试 3,409 通过、1 跳过、6 排除。 [离线预演](output/gemini-cli-acceptance-20261211-17OmAVtX/cli_dry_run_receipt.json)
- **ADR-0033 已归档（`6ff22fb`）**：`PROMPT_VERSION` 升至 `translation.contextual-chunks.zh-hans.v6`，`translation_glossary_v1.json` 收敛至 15 条高信噪比词条（`Standard Poor's` 译为 `标普`），条件式局部后处理的 Judge / Refiner 提示词已同步对齐 v6 风格，并记录“初译改风格须同步对齐后处理提示词”的跨阶段约束。 [ADR-0033](docs/archive/decisions/0033-initial-translation-spoken-style-guidelines.md)
- 受控纯初译 v5 vs v6 对照（CNBC 2020 v15 代表片段、未见对照片段及红线探针共 11 批 376 块）与弱模型无术语表筛词（100 候选词）均通过；离线测试 `354` 条翻译测试通过、完整非 live 套件 `3,401` 通过、`1` 跳过、`6` 排除，且已确认 v5 清单与旧术语表在 `overwrite=False` 时触发 `artifact_conflict`。
- 13 份归档专题的证据可在仓库内直接查阅。链接检查通过，完整离线套件 3,393 通过、1 跳过、6 排除。
