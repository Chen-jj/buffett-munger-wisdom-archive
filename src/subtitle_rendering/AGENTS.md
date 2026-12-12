# Subtitle rendering

- 发现跨屏语义错位或词锚错误时，在对应上游阶段修复，渲染继续消费权威稿。
- 生产仅使用 `bilingual-burnin.harmonyos-1920x1080.v2`，禁止 v1 兼容分支，旧工件通过 `RenderProfileDTO.sha256` 触发 `artifact_conflict`。`fonts/HarmonyOS_Sans_SC_Medium.ttf` 由 `fonts/` 忽略规则排除，缺失时自动下载并严格校验 SHA-256，禁止入 Git 或回退到其他字体。
