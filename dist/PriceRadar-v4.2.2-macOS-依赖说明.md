# PriceRadar v4.2.2 macOS 依赖说明

## 运行环境

| 项目 | 要求 |
| --- | --- |
| macOS | 11 Big Sur 或更新（playwright 的 arm64 包与 greenlet 包要求 macOS 11+） |
| 芯片 | Apple 芯片（arm64）或 Intel（x86_64）；安装时按 **Python 解释器的架构** 自动选择对应依赖 |
| Python | 3.12（推荐，python.org universal2 安装包或 Homebrew `python@3.12`）；3.13、3.14 也可。不使用 macOS 自带的 `/usr/bin/python3` |
| 浏览器 | Google Chrome（BrowserSkill 官方支持 Chrome / Microsoft Edge，基于 Chromium 125+）；Safari 只用于查看报告 |
| BrowserSkill | 腾讯官方 CLI，安装到 `~/.local/bin/bsk`（官方 install.sh 按 `uname -m` 选择 aarch64/x86_64-apple-darwin） |

## Python 依赖（固定版本，与 Windows v4.0.0 相同）

`requirements.lock.txt`：playwright==1.64.0, openpyxl==3.1.5, et_xmlfile==2.0.0, greenlet==3.5.6, pyee==14.0.0, typing_extensions==4.16.0

| 目录 | 文件 | 大小 | SHA256 |
| --- | --- | --- | --- |
| macos-arm64 | `et_xmlfile-2.0.0-py3-none-any.whl` | 0.0 MB | `7a91720bc7568435…` |
| macos-arm64 | `greenlet-3.5.6-cp312-cp312-macosx_11_0_universal2.whl` | 0.3 MB | `a5876d0a60355af9…` |
| macos-arm64 | `greenlet-3.5.6-cp313-cp313-macosx_11_0_universal2.whl` | 0.3 MB | `f96f0e30b5a95c76…` |
| macos-arm64 | `greenlet-3.5.6-cp314-cp314-macosx_11_0_universal2.whl` | 0.3 MB | `8cddea1b8339451c…` |
| macos-arm64 | `openpyxl-3.1.5-py2.py3-none-any.whl` | 0.3 MB | `5282c12b107bffee…` |
| macos-arm64 | `playwright-1.64.0-py3-none-macosx_11_0_arm64.whl` | 43.0 MB | `8de42430e9a7c8b0…` |
| macos-arm64 | `pyee-14.0.0-py3-none-any.whl` | 0.0 MB | `3ac2d3229a9677f7…` |
| macos-arm64 | `typing_extensions-4.16.0-py3-none-any.whl` | 0.0 MB | `481caa481374e813…` |
| macos-x86_64 | `et_xmlfile-2.0.0-py3-none-any.whl` | 0.0 MB | `7a91720bc7568435…` |
| macos-x86_64 | `greenlet-3.5.6-cp312-cp312-macosx_11_0_universal2.whl` | 0.3 MB | `a5876d0a60355af9…` |
| macos-x86_64 | `greenlet-3.5.6-cp313-cp313-macosx_11_0_universal2.whl` | 0.3 MB | `f96f0e30b5a95c76…` |
| macos-x86_64 | `greenlet-3.5.6-cp314-cp314-macosx_11_0_universal2.whl` | 0.3 MB | `8cddea1b8339451c…` |
| macos-x86_64 | `openpyxl-3.1.5-py2.py3-none-any.whl` | 0.3 MB | `5282c12b107bffee…` |
| macos-x86_64 | `playwright-1.64.0-py3-none-macosx_10_13_x86_64.whl` | 44.3 MB | `d76a501c9930b5a0…` |
| macos-x86_64 | `pyee-14.0.0-py3-none-any.whl` | 0.0 MB | `3ac2d3229a9677f7…` |
| macos-x86_64 | `typing_extensions-4.16.0-py3-none-any.whl` | 0.0 MB | `481caa481374e813…` |

说明：

- `playwright` 是平台相关的二进制包（内含 Node 驱动），arm64 与 x86_64 各一份，不能使用 Windows 的 `win_amd64` 包。
- `greenlet` 为 universal2 包，按 Python 小版本提供 cp312 / cp313 / cp314 三份。
- 其余依赖为纯 Python 包（`py3-none-any`），两种架构通用。
- 依赖文件来自 PyPI 官方源（pip download，`--only-binary=:all:`，按 macOS 平台标签下载），SHA256 见上表与 `runtime/MANIFEST.json`。

## 离线安装与联网安装

- **离线安装（默认）**：「第1步-安装.command」执行 `pip install --no-index --only-binary=:all: --find-links runtime/wheels/<架构>`，不需要联网。条件：Python 3.12～3.14、64 位、架构为 arm64 或 x86_64、macOS 11+。
- **联网安装（离线失败时，经用户输入 Y 同意）**：从 pypi.org 安装同样固定版本的依赖，约 50 MB。条件：能访问 pypi.org。
- **BrowserSkill** 不在安装包里，需联网用官方命令安装（「启动BrowserSkill.command」会在用户同意后执行）。Chrome 扩展从 Chrome 应用商店安装。
- 安装过程不使用 sudo，不修改 macOS 安全设置（Gatekeeper），不安装 Python 本身。
