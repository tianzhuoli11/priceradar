# 环境与常见问题（v4.2 · macOS）

## 组成

PriceRadar v4.2 macOS 版分两部分，都由用户按《安装说明》一次性准备：

1. **运行包**：用户双击「第1步-安装.command」后，程序被安装到 `~/Library/Application Support/PriceRadar/runtime`（下文 `$PR`），并在 `$PR/.venv` 建好独立环境；位置记录在 `~/Library/Application Support/PriceRadar/runtime_home.txt`。巡检任务、断点和报告都保存在 `$PR/artifacts/` 中。
2. **本技能**：只含说明，通过上面的记录文件找到运行包。

安装本技能不会安装运行包、Python 或 BrowserSkill。

## 环境检查

执行 SKILL.md 中的环境检查命令（`priceradar_tools.py doctor`）。它不访问京东、不启动 BrowserSkill。

- 「一、基本运行」有未通过：请用户重新双击「第1步-安装.command」。
- 「二、京东实时搜索」有未通过：按下文处理。
- 输出最后一行 `PRICERADAR_TOOLS=` 是 JSON，`ready_offline` / `ready_for_live_search` 分别表示离线功能与实时搜索前提是否满足；`platform` 中有 macOS 版本、芯片（arm64 / x86_64）和 Python 架构。

## BrowserSkill 未安装、未运行或未连接

请用户自己双击 PriceRadar 文件夹里的「启动BrowserSkill.command」：

- 未安装时，它会显示 BrowserSkill 官方安装命令（`curl -fsSL https://raw.githubusercontent.com/Tencent/BrowserSkill/main/install.sh | sh`，装到 `~/.local/bin/bsk`），用户输入 Y 后才安装。
- 已在运行时，它只提示“已经在运行”，不会重复启动。
- 未运行时，它在那个「终端」窗口里启动后台（`bsk daemon start --foreground`），**那个窗口要一直开着**；窗口打开期间 Mac 不会自动睡眠。

你不要代为启动、停止或重启后台：由 WorkBuddy 命令启动的进程可能在命令结束或超时后被结束，所以后台必须由用户在独立的「终端」窗口中运行。扩展未连接时，请用户在 Chrome 工具栏点开 BrowserSkill 扩展，确认显示已连接（Connected）。

检测到多个浏览器时，让用户选一个，再给 `preflight`、`run`、`resume` 加 `--browser <编号>`（编号来自返回的 `browsers`）。

## 京东登录

用户在自己日常使用、装了 BrowserSkill 扩展的 Chrome 中**自己**登录京东。不要索要账号、密码、验证码或 Cookie。

## 采集期间

- 京东所在的 Chrome 窗口要保持可见：不要最小化（黄色按钮）、不要被其他窗口完全挡住、不要切到别的桌面（空间）。macOS 会暂停看不见的网页，PriceRadar 检测到后会暂停本次巡检。
- 不要合上 MacBook 盖子或锁屏。
- WorkBuddy 默认权限模式下，运行命令可能需要用户点确认。请用户按提示确认，不要求用户开启完全访问。
- 每次 `run` 最长约 20 分钟。如果命令被平台超时中止，任务会按中断处理：先用 `report` 出阶段报告，再由用户确认后 `resume`。

## 拿不到附件路径

WorkBuddy 公开文档没有说明附件在本机的保存位置。对话中没有路径、工作空间和 `$PR/inbox` 里都找不到同名文件时：

1. 请用户双击 PriceRadar 文件夹里的「打开表格收件箱.command」，它会在「访达」中打开 `$PR/inbox`；
2. 用户把 .xlsx 拖进去，再告诉你文件名；
3. 你用 `PR plan --excel "$PR/inbox/<文件名>"`（文件名含单引号时按 SKILL.md 的写法）。

不要全盘搜索。macOS 若弹出“WorkBuddy 想访问「下载」/「文稿」文件夹”，请用户自己决定是否允许；不允许时用收件箱方式即可。`plan` 成功后表格已复制进任务目录，原文件可以删除。

## 旧版本

同一台 Mac 上如装过同名 `priceradar` 技能，先在 WorkBuddy 中停用或删除旧版，或在上传时选择更新。Windows 版技能不能用于 Mac。

## 表格要求

- 必须是 .xlsx，表头含「监控SKU / SKU / 商品型号」之一、「红线价 / 管控价」之一，以及「单位」（或在红线表头写明「元/箱」）。
- 品名、品牌、规格、箱规有则读取。
- 红线缺失、单位不是「箱」、型号不唯一、型号重复、禁售条目：单列原因，不采集。
- 示例：`$PR/samples/示例-商品红线监控.xlsx`。
