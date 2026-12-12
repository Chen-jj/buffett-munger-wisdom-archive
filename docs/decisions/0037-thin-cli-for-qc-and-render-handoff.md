# ADR-0037 轻量 CLI 薄壳与预检—烧录两段式交接

2026-12-12（Asia/Shanghai）。状态为**已定案（待实施，依赖 [ADR-0036](./0036-tiered-qc-and-holdout-acceptance.md)）**。

本 ADR 负责填充现行仓库中已预留的 `src/cli/` 目录，提供一个**极薄、零业务逻辑的命令行入口**，用于驱动 [ADR-0036](./0036-tiered-qc-and-holdout-acceptance.md) 定案的“自动预检停靠 → 人工浏览 HTML 切片 → 续跑全片硬烧录”两段式工作流。

## 背景与职责边界

现行生产编排由 [PipelineService](../../src/orchestration/application/workflow.py) 驱动，已具备显式阶段授权、资产锁（`.pipeline.lock`）和 SHA-256 零成本复用能力，但目前缺少面向日常使用的命令行壳层（`src/cli/` 为空骨架目录）。

本 CLI 严格遵守以下边界：

1. **薄壳原则**：CLI 只负责解析命令行参数、通过 `orchestration.interfaces` 拼装 `PipelineCommand` 并调用编排、格式化终端摘要 / JSON 输出，以及按需非阻塞拉起浏览器打开 `qc_report.html`。**严禁在 CLI 内编写任何业务判定、统计计算、字幕读写、ffmpeg 调用，或直接解析 `qc_report.json` / `pipeline_runs/` 内部文件结构。**
2. **零阻塞锁原则**：CLI 不在终端内挂起等待人工输入并长期持有 `.pipeline.lock`；预检结束后进程正常退出、释放资产锁，待人工审片完成再通过 `render` 进入全片烧录。
3. **极简文件布局与架构边界（ADR-0008）**：
   - 不为“凑齐四层”制造空壳转发模块；仅实现 `src/cli/__main__.py` 与 `src/cli/interfaces/cli.py`（必要时拆 1 个只读格式化文件 `src/cli/interfaces/formatting.py`），其余预留子目录保持原状。
   - `src/cli/interfaces/cli.py` 仅允许导入 `orchestration.interfaces` 与 `archive_core.{domain,application}`，**严禁直接导入任何业务模块**（`acquisition`、`media_download`、`transcription`、`srt_processing`、`translation`、`subtitle_rendering`、`quality_inspection`）及 `orchestration.{domain,application,infrastructure}`。
   - 实施时同步更新 [tests/test_architecture_boundaries.py](../../tests/test_architecture_boundaries.py)：仅对 `Path("cli/interfaces/cli.py")` 放行 `orchestration.interfaces` 单向入口依赖，并在参数化单测中显式覆盖 `cli` 禁止导入业务模块及编排内部层的反例。
4. **零新增第三方依赖与离线可安装形态**：
   - 命令行解析使用 Python 标准库 `argparse`，浏览器打开使用 `webbrowser.open(path.as_uri())`。
   - 仓库根目录补充最小 `pyproject.toml`（`setuptools` + `where = ["src"]`，不迁移 `requirements.txt` 依赖管理）。在 `.venv` 执行离线 editable 安装：
     ```bash
     python -m pip install -e . --no-deps --no-build-isolation
     ```
     安装后可直接运行 `python -m cli <subcommand> ...`，同时继续兼容 `PYTHONPATH=src python -m cli <subcommand> ...`。

## 编排公共契约对齐（`orchestration.interfaces`）

为保证 CLI 零越界且不踩 SHA-256 复用与状态契约坑，由 `orchestration.interfaces` 统一暴露以下只读能力（内部实现位于 `orchestration`）：

1. **`load_latest_run_identity(asset_id, output_root)`**：
   - 只读扫描该资产工作区 `pipeline_runs/*/run.json`，跳过损坏 JSON 与 `status == "running"`，按 `(run_id[:15], mtime_ns)` 逆序取最近一条 `status in {"succeeded", "reused"}` 的回执 `input_identity`；
   - 完整还原 `source_asset_id`、`selection`、`locator`、`model_bundle_path`、`download_height`，**绝不继承 `start_stage`**（避免局部重跑回执静默跳过上游 SHA-256 校验）；
   - 无可用成功回执（如老工作区或仅有失败回执）时返回 `None`，由 CLI 给出明确提示要求显式传入 `--locator` 等参数；
   - 与 CLI 显式传参做冲突校验时，路径类字段（`output_root`、`model_bundle_path`）统一 `Path(...).resolve()` 后再比对，避免相对/绝对路径假冲突。
2. **只读三态盘点接口（供 `verify` 使用）**：
   - 现行 `verify_run()` 返回的 `PipelinePlan` 会将 `StageInspection.status` 压缩为 `verify_reuse / execute / blocked` 且上游阻断会覆盖下游原因；`orchestration.interfaces` 须暴露只读盘点入口（或结果视图），直接返回各阶段真实的 `verified | absent | conflict` 状态、原因明细及已有 `qc_report.html` 路径，避免 CLI 靠字符串匹配猜测状态。
3. **预检结果透出与锁冲突异常**：
   - `quality_inspection` 阶段回执与摘要显式透出 `hard_redline_passed: bool`、`qc_report_html_path` 及 R1–R7 汇总，CLI 不直接读 `qc_report.json`；
   - `orchestration.interfaces` 导出 `AssetBusyError`，供 CLI 明确提示锁占用。

## 子命令规格（定案）

### 公共参数与校验规则

所有子命令支持以下公共参数：
- `--asset-id <source:group:item>`（必填）：严格按 `raw.split(":")` 校验 `len == 3`（允许 `group` 为空如 `youtube::abc`，禁止 `item` 含冒号），交 `AssetId(*parts)` 校验；
- `--output-root <dir>`（必填，内部统一 `Path(...).resolve()`）：强制显式指定输出根，避免误写入共享或冻结 `output/` 目录；
- `--config <path>`（可选，默认使用仓根 `config.yaml`）：透传给 `build_pipeline_handler(translation_config_path=...)`；
- `--json`（可选）：将结构化结果以单条 JSON 输出到 `stdout`，便于脚本或代理消费。

**Stanza 模型包路径（`--model-bundle`）解析与 fail-fast**：
- 优先级：显式 `--model-bundle` → 工作区最近成功回执中的 `model_bundle_path` → 仓根约定路径 `<repo>/output/models/stanza-en-1.11.0`（若目录存在）；**不引入额外环境变量**。
- 因 `PipelineService.run_asset` 对 `verify_reuse` 阶段仍会构造 `source_chunking` 处理器且其严格要求 `model_bundle_path` 非空，凡调用 `run_asset` 且路径经过 `source_chunking` 的命令（`prepare` 与 `render`），若最终未解析到有效模型包目录，须在加锁与执行前直接 fail-fast 报错。

### 1. `prepare`：执行至烧录前预检并停靠

- **语义**：调用编排执行至 `target_stage="quality_inspection"`（授权范围为 `acquisition` 至 `quality_inspection`，不含 `subtitle_rendering`）。
- **参数**：
  ```bash
  python -m cli prepare \
    --asset-id cnbc:2020:part2 \
    --locator <url-or-source> \
    --output-root output/<run-dir> \
    [--model-bundle <path>] \
    [--download-height <int>] \
    [--config <path>] \
    [--dry-run] \
    [--open] \
    [--json]
  ```
- **行为**：
  - `--dry-run`：仅调用 `PipelineService.plan_asset`（零加锁、零写入、零执行），展示各阶段预计 `execute / verify_reuse / blocked` 动作后退出；
  - 正式执行直接调用 `PipelineService.run_asset`（不额外多跑第三次 `plan_asset`，避免重复全盘 SHA-256）；
  - 输出各阶段执行/复用摘要、硬红线 R1–R6 判定（`PASS / FAIL`）、历史对比摘要及 `qc_report.html` 绝对路径；
  - 默认**不自动打开浏览器**；仅在非 `--dry-run`、传了 `--open` 且 `qc_report.html` 实际存在时，以 `webbrowser.open(path.as_uri())` 非阻塞拉起默认浏览器（拉起失败仅在 `stderr` 提示路径，不影响退出码）；
  - 预检产出完整报告但 `hard_redline_passed` 为 `false` 时，返回退出码 `3`，并明确指引打开 `qc_report.html` 排查。

### 2. `render`：人工审片通过后接续全片硬烧录

- **语义**：仅授权 `allowed_actions=("subtitle_rendering",)`、`max_stage_executions=1`、`target_stage="subtitle_rendering"`，上游全部通过 SHA-256 自动 `verify_reuse`（零重复下载/ASR/翻译/切片）。若上游存在 `absent` 或 `conflict`，绝不静默重算上游，直接 `blocked` 提示先回跑 `prepare`。
- **参数**：
  ```bash
  python -m cli render \
    --asset-id cnbc:2020:part2 \
    --output-root output/<run-dir> \
    [--locator <url-or-source>] \
    [--model-bundle <path>] \
    [--download-height <int>] \
    [--config <path>] \
    [--dry-run] \
    [--open] \
    [--json]
  ```
- **身份反查与门禁透传**：
  - 省略 `--locator` 等参数时，经 `load_latest_run_identity` 从最近成功回执补全完整身份；若显式传入且与回执不一致，立即以参数冲突报错；
  - 支持 `--dry-run` 预演是否具备放行条件；
  - 若 `quality_inspection` 未完成或 `hard_redline_passed` 为 `false`，编排返回 `blocked`，CLI 原样展示阻断原因与 `qc_report.html` 路径并返回退出码 `3`；
  - 全片烧录成功且编排完成 R7 只读刷新后，输出最终成片路径、R7 核验状态及刷新后的 `qc_report.html` 路径（传 `--open` 时打开刷新后的报告）。

### 3. `verify`：纯只读状态盘点

- **语义**：调用 `orchestration.interfaces` 只读盘点入口（零加锁、零写回执、零阶段执行），按全链路逐阶段输出真实的 `verified / absent / conflict` 状态、原因及已有 `qc_report.html` 路径。
- **参数**：
  ```bash
  python -m cli verify \
    --asset-id cnbc:2020:part2 \
    --output-root output/<run-dir> \
    [--locator <url-or-source>] \
    [--model-bundle <path>] \
    [--download-height <int>] \
    [--config <path>] \
    [--json]
  ```
- **盘点语义与退出码**：
  - 只要所有已存在阶段 SHA-256 校验通过且无任何 `conflict`，即返回退出码 `0`（包括“刚跑完 `prepare`、尚未 `render`”时 `subtitle_rendering` 为 `absent` 的健康中间态，并在终端提示下一步可直接执行 `render`）；
  - 任一阶段出现 `conflict` 返回退出码 `1`；
  - 脚本如需断言“全片已烧录交付”，读取 `--json` 中的阶段状态字段判断。

## 退出码契约

| 退出码 | 含义 |
|---|---|
| `0` | 正常完成（`prepare` 成功/复用且 R1–R6 `PASS`；`render` 成功/复用且 R7 `PASS`；`verify` 无 `conflict`；`--dry-run` 计划可执行） |
| `1` | 运行期阶段执行失败、未捕获异常、资产锁被占用（`AssetBusyError`），或 `verify` 检测到产物 `conflict` |
| `2` | 命令行参数错误、`AssetId` 格式非法、缺失必需身份/模型包路径，或显式参数与历史回执冲突 |
| `3` | 门禁或预检阻断（`prepare` 产出报告但 R1–R6 `FAIL`；`render` 或 `--dry-run` 计划为 `blocked`） |

## 明确不纳入 V1 的事项

- **不保留 `prepare --auto-render` 一键连跑**：需要连跑时由用户在 shell 中执行 `python -m cli prepare ... && python -m cli render ...`（R1–R6 红线拦截语义 100% 等价），避免扩展 `PipelineService.run_asset` 与 `LocalRunStore.read_run` 的中途持久化 `blocked` 状态机。
- **不改造 `PipelineService` 阶段进度回调 Hook**：保持编排核心契约简洁，CLI 仅输出简洁启动提示与最终摘要。
- **不暴露实验/测试级参数**：V1 不开放 `--from translation`、`--to <stage>`、`--resume`、派生片段 `selection` 或多资产批处理。
- **不引入 Web 服务、后台队列、任务调度器或持久数据库**，也不提供绕过显式授权或跳过 R1–R6 硬红线的后门参数。
- **不修改 `config.yaml` 生产字段语义**，也不新增 `BMWA_*` 等隐式环境变量。

## 实施拆解与验收标准

实施阶段（须在 [ADR-0036](./0036-tiered-qc-and-holdout-acceptance.md) 落地后进行）需满足以下验证：

1. **静态架构边界**：[tests/test_architecture_boundaries.py](../../tests/test_architecture_boundaries.py) 全量通过，确认仅 `src/cli/interfaces/cli.py` 依赖 `orchestration.interfaces`，对业务模块与编排内部层的禁止导入单测覆盖完整。
2. **离线打包与入口**：最小 `pyproject.toml` 支持离线 `pip install -e . --no-deps --no-build-isolation` 后直接运行 `python -m cli --help`，且兼容 `PYTHONPATH=src python -m cli`。
3. **身份反查与防呆单测**：覆盖 `render` / `verify` 仅传 `--output-root` + `--asset-id` 还原含 `source_asset_id` / `selection` 的最近成功回执、跳过 `running` / `failed` / 损坏回执、绝不继承 `start_stage`、相对/绝对路径规范化比对、显式传参冲突报退出码 `2`、`AssetId` 三段严格校验及 `model_bundle_path` 缺失 fail-fast。
4. **子命令与退出码全覆盖（离线桩）**：覆盖 `prepare`（PASS=0、R1–R6 FAIL=3、`--dry-run` 零加锁零写入、`--open` 仅在非 dry-run 且文件存在时触发）、`render`（仅授权 `subtitle_rendering`、红线未过/上游缺失返回 `3`、成功输出成片与 R7=0）、`verify`（预检中间态返回 `0`、任一 `conflict` 返回 `1`）、锁冲突（`AssetBusyError`=1）及 `--json` 输出结构稳定。
5. **仓库全量非 live 回归**：从仓库根独立运行 `python -m pytest tests/ -q -m "not live"` 全部通过。
