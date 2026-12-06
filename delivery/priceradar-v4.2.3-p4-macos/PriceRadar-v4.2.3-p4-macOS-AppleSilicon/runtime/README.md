# PriceRadar 运行目录（macOS · Apple 芯片）

这是程序本体，请不要改动其中的文件。使用方法见上一层的《安装说明.md》。

安装后实际运行的是 `~/Library/Application Support/PriceRadar/runtime` 中的副本；巡检数据保存在数据文件夹（默认 `~/PriceRadarWork`）。

- `scripts/`：程序（`scripts/fixtures/` 是离线自检）
- `tools/`：安装、环境检查与启动脚本
- `wheels/macos-arm64/`：Apple 芯片离线依赖（只在安装时使用）
- `samples/`：示例表格、离线样本与示例看板
