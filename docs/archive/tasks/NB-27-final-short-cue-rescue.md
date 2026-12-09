# NB-27 英文分块末端的残留短块救援

2026-12-09（Asia/Shanghai）。本轮授权实施 [ADR-0030](../decisions/0030-final-short-cue-rescue.md)。

## 实现切片

- 依赖 [NB-26](NB-26-split-domain-protection.md) 已验收的 v12。本切片先独立完成，供 NB-28 叠加。
- 实现子 agent 可修改 `src/srt_processing/domain/chunking.py`、`chunking_policy.py` 与直接受影响的定向测试及策略身份断言。保留五个常规修整步骤，长停顿切分后调用一次独立末端救援，随后统一计算最终预算及告警。新增门槛集中在策略，升级分块身份。
- 保留公开 DTO、原词及时间、外侧切点和现有硬保护。禁止对资产或个例定制规则，禁止改写冻结工件、提交、推送以及运行 ASR、句法模型、外部 provider 或渲染。

## 验收

- 定向运行 `.venv/bin/python -m pytest tests/srt_processing -q -m "not live"`，由公开分组入口覆盖 ADR 的边界、外侧句法罚分、实际帧、跨句资格、读速和告警条件。
- 负责人复现 v12 的 1,675／2,165 块，隔离回放此切片，核对 Part 1 完全一致、Part 2 仅合并六处至 2,159 块。按原词 ID 验证外侧词界、读速、超时和保好样例，记录冻结输入指纹。
- 审查 diff，组合版本通过 `.venv/bin/python -m pytest tests/ -q -m "not live"` 和 `git diff --check`。

## 负责人验收

- v12 两场分块与回执逐字节复现。只启用短块救援的 v13 将 Part 2 从 2,165 块降至 2,159 块，恰好移除 `w7169`、`w12442`、`w14459`、`w15197`、`w16867`、`w17245` 后的六刀，外侧词界保持。Part 1 分块逐字段一致。 [单独与组合对照](../../../output/adr0030-0031-acceptance-20261209-8nwwsz/comparison.json)
- Part 2 不足 834 ms 的块从 40 降至 34。三个合并块的超速告警按实保留，`s859` 合块为 7.548 秒、10.47 CPS，保留最长时长告警。保好 `know | whether`、`well before`、1.535 秒停顿、域名硬保护和 ADR-0028 切点。按实测 PTS 逐块复算全部预算和告警。 [指标复算](../../../output/adr0030-0031-acceptance-20261209-8nwwsz/metrics.json)
- 公开入口的调用顺序、一次调用和边界条件均经审查及定向测试。组合策略 v14 完整离线 **3220 通过、1 跳过、6 排除**。两场正式发布与复用及复验命令见 [NB-28](NB-28-adjacent-number-magnitude-protection.md#负责人验收)。 [离线日志](../../../output/adr0030-0031-acceptance-20261209-8nwwsz/pytest.txt)
