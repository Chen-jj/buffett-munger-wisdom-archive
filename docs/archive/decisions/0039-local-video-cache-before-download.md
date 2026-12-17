# ADR-0039 下载前本地视频缓存复用与自动回填

2026-12-17（Asia/Shanghai）。**已实施并归档，离线技术验收通过。** 实施提交 `4de0c72`。

## 决策

切换 `--output-root` 后，即使磁盘上已有同一资产的原片，空工作区也会重新解析远程播放地址并下载。CNBC 全片约 4 GB，因此在现行 `media_download` 阶段加入可跨输出根复用的原片缓存。采集阶段仍生成 `media_ref.json`，缓存检查在解析远程播放地址之前执行。现有工作区的下载产物及校验优先。 [下载服务](../../../src/media_download/application/download.py)

- 默认缓存为 `cache/videos/`，文件名用规范工作区名。默认画质用 `<asset_workspace>.mp4`，指定高度用 `<asset_workspace>_<H>p.mp4`。例如 `cnbc_2020_part1.mp4` 与 `cnbc_2020_part1_360p.mp4` 分别读写。缓存目录与输出根独立，并由 Git 忽略。 [命名与落盘](../../../src/media_download/infrastructure/video_cache.py) · [忽略规则](../../../.gitignore)
- `prepare --no-video-cache` 禁止缓存读写，`prepare --video-cache DIR` 指定本次缓存目录，同时传入两个开关返回 `2`。未传开关时读取 `--config` 对应的 `download.cache_dir`。相对路径以配置文件所在目录为基准，`null` 关闭缓存，缺省使用该目录下的 `cache/videos/`。 [默认配置](../../../config.yaml) · [CLI](../../../src/cli/interfaces/cli.py)
- 缓存接受手工放置的裸 MP4，检查文件可读且非空。空文件、断链、同名目录和不可读文件直接阻断。缺失时沿用远程下载流程，完成视频校验和清单后回填。命中落盘和回填各自在目标目录暂存，优先硬链接，跨盘或系统不支持链接时复制，再用 `os.replace` 原子发布。 [下载测试](../../../tests/media_download/test_media_download_contracts.py)
- 命中写入现行 `media-download.manifest.1`，下载状态为 `downloaded`，下载器为 `local-cache` v1，保留本轮 `media_ref`，以其值作为 `resolved_url`。对工作区实际视频计算大小与 SHA-256，按编排需要生成 `media_boundary.json`。阶段回执为 `succeeded`，`download_calls` 为 0。 [下载门面](../../../src/media_download/infrastructure/composition.py) · [编排接入](../../../src/orchestration/infrastructure/composition.py)
- `prepare --dry-run` 提示缓存命中，异常条目在加锁和采集前阻断。缓存设置不进入运行身份。`render` 复用已有工作区证据，`verify` 只读工作区且跳过缓存检查。 [CLI 离线集成](../../../tests/cli/test_cli_video_cache.py) · [CLI 参数测试](../../../tests/cli/test_cli_parsing_and_packaging.py)

否决为裸片增设强制索引和 `media_ref` 匹配，保留直接放片的用法。工作区采用硬链接或独立副本，以便缓存路径移动后仍能验证。异常缓存阻断，避免意外触发大体积下载。下游无需远程直链，命中时省略播放页解析。

## 验收证据

- 模拟 `EXDEV` 验证命中与回填均使用同目录原子复制，复制中断后清理暂存文件。覆盖异常缓存零解析、零下载、默认和 360p 互不污染、配置优先级、互斥退出码和新输出根复用。 [下载测试](../../../tests/media_download/test_media_download_contracts.py) · [CLI 离线集成](../../../tests/cli/test_cli_video_cache.py)
- CNBC 2020 Part 1 和 Part 2 的冻结原片以裸 MP4 放入临时缓存。生产编排在新输出根跑到下载阶段，播放地址解析和 `download_calls` 均为 0。工作区与对应缓存同 inode，真实 `ffprobe` 生成的 `media_boundary.json` 与冻结边界逐字节一致。独立 CLI `verify` 在禁止读取缓存及禁止写入工作区的沙箱内通过。
- CNBC 2000 Morning 用离线桩覆盖默认全画质的全片下载参数。首次解析和下载桩各调用 1 次，自动回填 1 秒、25 帧的合成 MP4。另一个进程用新输出根重跑，两项计数均为 0，边界与 `verify` 通过。实片复用和桩下载两组验收均止于下载阶段。

| 冻结原片 | 大小（字节） | 时长（毫秒） | 帧数 | 视频 SHA-256 |
| --- | ---: | ---: | ---: | --- |
| `cnbc:2020:part1` | 4,258,820,650 | 7,564,189 | 226,698 | `14eec04183ba2bfecb7bba3db4de940a16aa3be5911f2c5138fe978bed0115de` |
| `cnbc:2020:part2` | 4,810,442,478 | 8,539,997 | 255,943 | `7cc797ca54a5904c4cc9e797170243c94c017949f08dc1881d3c476b034fc093` |

2026-12-16 从仓库根运行 `.venv/bin/python -m pytest tests/ -q -m "not live"`，4,065 项通过、1 项原有 `local_media` 门控跳过、6 项 live 排除。架构边界 33 项通过。外网与冻结目录写入由沙箱阻止。冻结路径、内容散列及文件元数据的前后快照一致，快照 SHA-256 为 `153b995b351e6f44ad752dedcdba8411a1d3aaa42c7e4dbb3c5f3cc3f45d204a`。 [架构边界测试](../../../tests/test_architecture_boundaries.py)

2026-12-17 将 2020 两段原片作为独立副本放入默认缓存。缓存 SHA-256 与下载清单一致，`prepare --dry-run` 均确认命中。原片 inode、链接计数、文件大小与修改时间保持一致，两份缓存受 Git 忽略。

推送前复验的仓库工作区全量离线为 4,083 项通过，单独导出实施暂存树为 4,065 项通过。两轮均为 1 项既有门控跳过、6 项 live 排除。
