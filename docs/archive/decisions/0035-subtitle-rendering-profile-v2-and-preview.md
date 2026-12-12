# ADR-0035 双语烧录渲染 v2：字幕折行、红标碰撞与跨平台字体

2026-12-12（Asia/Shanghai）。**已实施并归档**，实施提交 `0264a2b` 原位覆盖现行生产渲染链路，无 v1 兼容分支。静态抽帧预览与视觉护栏归口 ADR-0036。软字幕封装与 MP4 Chapters 暂不纳入。

## 已确认决策与工件身份

- **渲染 Profile** `bilingual-burnin.harmonyos-1920x1080.v2`，`version="v2"`、`RENDER_LAYOUT_VERSION="pixel-wrap.v5"`、`ASS_SERIALIZATION_VERSION="bilingual-ass.dual-style.v2"`。以 `1920×1080` 为基准，`maximum_subtitle_height=290`，中≤2 行、英≤2 行、总≤4 行，`alignment=2`（底部居中）。[config.yaml](../../../config.yaml) · [渲染接口](../../../src/archive_core/interfaces/rendering.py)
- **1080p 视觉样式**采用单字体 `HarmonyOS Sans SC Medium`，独立 `ZH`（`60px #FFFFFF`、`2.5px` 描边）与 `EN`（`36px #EAE2B7` 即 `&H00B7E2EA`、`2.0px` 描边）ASS 样式，中英区块间距 `6px`。`BorderStyle=1` 无底盒，纯黑描边 `&H00000000`，半透明黑柔影 `&H70000000`、`Shadow=2.2`，无 blur。[渲染实现](../../../src/subtitle_rendering/)
- **安全距离**默认 `cnbc-archive-16x9`，左右各 `144px`（画宽 7.5%），垂直底距 `124px`（画高 11.5%）。可选 `clean-16x9`，左右各 `144px`，底距 `68px`（画高 6.3%）。[config.yaml](../../../config.yaml)
- 源片高度 `< 720px` 时先用 `scale=-2:720:flags=lanczos` 升采样再烧录，`>= 720px` 时保留源尺寸。画布宽高比 `< 1.5`（如原生 4:3）时保留原画幅、不加黑边，字号缩至 `0.9×`（1080 高度等效 `54/32px`），左右边距各为画宽 5.5%。所有输出显式规范化为 limited-range `yuv420p`（`color_range=tv`）。[渲染实现](../../../src/subtitle_rendering/)
- **跨平台字体** `fonts/HarmonyOS_Sans_SC_Medium.ttf` 为 `8,227,312` 字节，SHA-256 为 `6ed1553edccddc48eb27ff25d134a4a715cf54211238d4840b3038576cba1944`，`OS/2` 字重 `500`，`ass_fontname="HarmonyOS Sans SC Medium"`，PostScript 名为 `HarmonyOS_Sans_SC_Medium`。`.gitignore` 忽略 `fonts/`，字体二进制不入 Git。缺失时下载到目标同目录下的临时目录，严格校验 SHA-256 后原子落盘，失败自动清理。离线用 `allow_download=False` 或 `SUBTITLE_RENDERING_DISABLE_FONT_DOWNLOAD=1` 禁网，严禁静默 fallback。[config.yaml](../../../config.yaml) · [渲染实现](../../../src/subtitle_rendering/)

## 实测症状与否决方案

- **旧字号频繁折成 3–4 行。** CNBC 1994、2004、2014、2024 的 66 条真实问答中，旧 `640×360` 基准放大到 1080p 时字号达 `90/60px`，35/66 条（53%）折成 3–4 行。改为 `60/36px` 后约 95%–97% 为中英各一行，1080p 基准按浮点比例缩放，避免旧基准的 3× 整数跳变。
- **长行英文撞右下角红标。** CNBC 归档固定红标为 `512×108px`（画高 10.0%）。底距 `65–68px` 时实测重叠 1,737 像素，`124px` 时零重叠并留出 `16px` 间隔。
- **系统字体随构建环境变化。** 否决 `PingFang.ttc` 和 `Hiragino Sans GB.ttc`，原因是跨平台不可复现且受许可限制。对比 `Noto Sans CJK SC Medium`、`IBM Plex Sans SC Medium`、`MiSans Medium` 和 `LXGW Neo XiHei Plus` 后，选用综合观感、中文引号紧致度、英文和数字容量最优的 `HarmonyOS Sans SC Medium`。[ADR-0006](0006-subtitle-rendering-ass-and-burn-in.md)
- **亮黄抢焦点、底盒跳动、低清直烧有锯齿。** 否决抢主字幕焦点的高饱和亮黄 `#FFE660`，以及随文字宽窄跳动的动态底盒。360p 升至 720p 已显著减轻锯齿，体积和编码耗时增幅为 240%–280%，因此否决增幅达 610%–769% 的 1080p 升采样方案。
- **历史成片复用冲突。** 否决保留 v1/v2 双分支。旧成片由 `RenderProfileDTO.sha256` 参与复用身份检查，`overwrite=False` 时触发 `artifact_conflict`，保护此前发布的工件。[渲染接口](../../../src/archive_core/interfaces/rendering.py)

## 验证与验收范围

- **离线验证。** 实施提交 `0264a2b` 在仓库根执行 `.venv/bin/python -m pytest tests/ -q -m "not live"`，3,499 通过、1 跳过、6 排除，含 AST 架构门禁。
- **受控真实渲染。** 实测缺失字体自动下载与 SHA-256 校验成功，`libass` 的 `fontselect` 精确命中且零 fallback。2024 高清样片从 `yuvj420p/pc` 转为 `yuv420p/tv`，字幕与红标零重叠，同进程与静态复用通过。1994 亮白桌布样片的 AAC 音轨无损拷贝，360p 自动升至 720p，原生 4:3 保持 `1440×1080`。历史 v1 manifest 在 `overwrite=False` 时触发 `artifact_conflict`，零写入。已视觉复核 7 张实片抽帧，全片连播观看与原声核听未执行。
