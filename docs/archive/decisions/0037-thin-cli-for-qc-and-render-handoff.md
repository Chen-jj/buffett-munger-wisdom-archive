# ADR-0037 轻量 CLI 薄壳与预检—烧录两段式交接

2026-12-12（Asia/Shanghai）。**已实施（离线验收通过，真片实测待另行授权，依赖 [ADR-0036](./0036-tiered-qc-and-holdout-acceptance.md)）**，实施提交 `25aca60`。

## 已确认决策与公共契约

- **CLI 薄壳。** 仅负责用标准库 `argparse` 解析参数、组装 `PipelineCommand`、调用编排、输出终端摘要或单条 JSON，以及按需以 `webbrowser.open(path.as_uri())` 打开本地报告。业务判定、统计、字幕读写、ffmpeg 调用和内部 JSON 解析由各自模块负责。CLI 只消费 `orchestration.interfaces` 和 `archive_core` 允许的入口，禁止直接依赖业务模块及编排内部层。预检结束即退出并释放资产锁，人工审片在进程外完成。[CLI 实现](../../../src/cli/) · [架构边界测试](../../../tests/test_architecture_boundaries.py)
- **运行身份。** `load_latest_run_identity(asset_id, output_root)` 从最近一条 `succeeded` 或 `reused` 回执恢复 `RunIdentity`，包含 `source_asset_id`、`selection`、`locator`、`model_bundle_path` 和 `download_height` 等字段，无 `start_stage`，避免局部重跑回执跳过上游 SHA-256 校验。无有效成功回执时返回 `None`，调用者需显式提供身份参数。显式参数与回执冲突时报参数错误，路径先规范化再比较。[编排公共入口](../../../src/orchestration/interfaces/__init__.py)
- **只读盘点与结果。** `inspect_workspace_stages` 独立返回各阶段的 `verified`、`absent` 或 `conflict`、原因和已有报告路径，零加锁、零写回执、零执行。预检回执透出 `hard_redline_passed`、`qc_report_html_path` 和 R1–R7 汇总。公共入口导出 `AssetBusyError` 供 CLI 报告锁占用。[编排公共入口](../../../src/orchestration/interfaces/__init__.py)
- **公共参数。** 三个命令均要求 `--asset-id source:group:item` 和显式 `--output-root`，资产 ID 严格三段且允许空 group。可用 `--config`、`--download-height` 显式指定配置和下载高度，用 `--json` 输出结构化结果。`--locator` 对 `prepare` 必填，对 `render` 和 `verify` 可由回执补齐。[CLI 实现](../../../src/cli/)
- **Stanza 模型包。** 解析优先级为显式 `--model-bundle`、最近成功回执中的路径（`render` 恢复身份时）、仓库约定目录 `output/models/stanza-en-1.11.0`。正式 `prepare`、`render` 即使复用上游也需要模型包目录，缺失时在加锁和执行前报错。`--dry-run` 可在无模型包时预演，`verify` 可直接盘点。[CLI 测试](../../../tests/cli/)

## 子命令与退出码

| 命令 | 执行范围 |
|---|---|
| `prepare` | 执行至 `quality_inspection` 并退出。输出阶段摘要、R1–R6、历史对比摘要和 HTML 报告路径。 |
| `render` | 人工审片后仅授权 `subtitle_rendering`，至多执行一个阶段。上游按 SHA-256 复用，缺失、冲突或预检红线失败时阻断。成功后输出成片路径、R7 与刷新后的报告路径。 |
| `verify` | 只读输出各阶段的真实状态。预检已完成且成片阶段为 `absent` 时，只要无 `conflict` 仍返回 0。全片交付可通过 JSON 检查烧录阶段状态。 |

`prepare` 和 `render` 支持 `--dry-run`，只生成编排计划，零加锁、零写入、零执行。正式执行时显式传 `--open` 且报告存在才尝试打开浏览器，打开失败只提示路径。

| 退出码 | 含义 |
|---|---|
| `0` | 预检红线通过、烧录成功且 R7 通过、盘点无冲突，或预演计划可执行。 |
| `1` | 阶段执行失败、R7 核验失败、其他运行异常、资产锁占用，或盘点发现冲突。 |
| `2` | 参数或资产 ID 无效，必需身份或模型包缺失，或显式参数与成功回执冲突。 |
| `3` | 预检产出报告但 R1–R6 失败，或执行、预演计划被门禁阻断。 |

## 实测症状与否决方案

- **人工审片需要明确交接。** 否决 `prepare --auto-render`，保留独立的 `prepare` 和 `render`，避免为中途阻断扩充回执状态机。CLI 以最终摘要交接结果，否决为其扩展 `PipelineService` 进度回调契约。
- **阶段授权保持显式。** 否决 `--from`、`--to`、`--resume` 等实验参数、派生片段选择和多资产批处理，避免扩大 V1 的阶段控制契约。否决 Web 服务、后台队列、调度器和持久数据库，本地单资产交接由现有编排、资产锁和回执完成。
- **离线安装沿用现有依赖管理。** 最小 `pyproject.toml` 用 setuptools 从 `src` 发现包。否决迁移 `requirements.txt` 和引入第三方 CLI 依赖，保留现有配置字段语义与显式参数，否决添加 `BMWA_*` 隐式环境变量。[打包入口](../../../pyproject.toml)

## 验证与验收范围

- **离线安装与入口。** 从仓库根执行 `.venv/bin/python -m pip install -e . --no-deps --no-build-isolation`，离线 editable 安装通过。在该虚拟环境中，`python -m cli --help` 和 `PYTHONPATH=src python -m cli --help` 均通过。[打包入口](../../../pyproject.toml) · [CLI 测试](../../../tests/cli/)
- **离线验证。** `.venv/bin/python -m pytest tests/test_architecture_boundaries.py -q` 为 33 通过。CLI 离线桩和实际编排集成测试通过，仓库根执行 `.venv/bin/python -m pytest tests/ -q -m "not live"` 共 3,962 通过、1 跳过、6 排除。[架构边界测试](../../../tests/test_architecture_boundaries.py) · [CLI 测试](../../../tests/cli/)
- **真片 CLI 端到端验收待另行授权。** 真实视频的预检、人工音画复核及全片烧录交接尚未执行。
