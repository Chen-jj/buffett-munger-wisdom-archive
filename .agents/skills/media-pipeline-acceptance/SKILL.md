---
name: media-pipeline-acceptance
description: 按既定授权回放冻结媒体工件或验收真实 ASR、翻译协议及完整双语样片，记录来源、复用、技术指标、原声核听和播放范围。用于明确的媒体验收任务。
---

# 媒体管线验收

1. 记录冻结输入及可复用上游的散列。在公开编排入口逐阶段执行，每阶段先验 manifest、来源链和实际工件。合成 provider 场景只证明协议行为。
2. 按 [ADR-0008 的逐阶段验收](../../../docs/archive/decisions/0008-local-orchestration-and-integration-tests.md#7-逐阶段产物审核样片交付与独立回归) 核对同进程和新进程复用。记录昂贵调用次数、正式工件写入情况及验收回执，两种复用均应为零调用、零写入。
3. 记录已审 cue、实际播放区间、像素抽帧范围、原声核听范围及待复核问题。

## 真实场景

从仓库根按本轮授权选择场景，替换示例中的绝对路径。环境准备见 [Quick Start](../../../README.md#quick-start)。

```bash
PATH="$PWD/.venv/bin:/opt/homebrew/opt/ffmpeg-full/bin:$PATH" \
RUN_ORCHESTRATION_INTEGRATION=1 \
ORCHESTRATION_INTEGRATION_SCENARIOS=asr \
ORCHESTRATION_ASR_OUTPUT_ROOT=/absolute/new/asr-run \
.venv/bin/python -m pytest tests/orchestration/integration/live/transcription/test_cnbc_transcription_live.py -q -s
```

```bash
RUN_ORCHESTRATION_INTEGRATION=1 \
ORCHESTRATION_INTEGRATION_SCENARIOS=provider_contract \
.venv/bin/python -m pytest tests/orchestration/integration/live/translation/test_integration_live.py -q -s
```

```bash
PATH="$PWD/.venv/bin:/opt/homebrew/opt/ffmpeg-full/bin:$PATH" \
RUN_ORCHESTRATION_INTEGRATION=1 \
ORCHESTRATION_INTEGRATION_SCENARIOS=full_fresh \
ORCHESTRATION_INTEGRATION_OUTPUT_ROOT=/absolute/new/full-run \
ORCHESTRATION_STANZA_MODEL_BUNDLE=/absolute/existing/stanza-bundle \
.venv/bin/python -m pytest tests/orchestration/integration/live/test_full_fresh_pipeline.py -q -s
```

经授权准备本地 Stanza bundle 时运行 `PYTHONPATH=src .venv/bin/python -m srt_processing.infrastructure.prepare_stanza /absolute/new/stanza-bundle`。说话人实验的可选依赖用 `.venv/bin/python -m pip install -r requirements-speaker-diarization.txt`，模型配置和冻结验证见 [ADR-0026](../../../docs/archive/decisions/0026-acoustic-speakers-and-short-cue-pauses.md)。
