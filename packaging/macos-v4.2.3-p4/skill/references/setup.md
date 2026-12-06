# 环境、工作空间与常见问题（v4.2.3-p4 · macOS · Apple 芯片）

## 组成

PriceRadar Mac 版分三部分，都由用户按《安装说明》一次性准备：

1. **运行程序**：双击「第1步-安装.command」后装到 `~/Library/Application Support/PriceRadar/runtime`（下文 `$PR`），带独立环境 `$PR/.venv`；位置记在 `~/Library/Application Support/PriceRadar/runtime_home.txt`。WorkBuddy 只**读取和运行**这里的程序，不往这里写文件。
2. **数据文件夹**：默认 `~/PriceRadarWork`（个人文件夹里的 PriceRadarWork），位置记在 `~/Library/Application Support/PriceRadar/data_home.txt`。巡检任务、断点、采集记录、报告全部保存在这里的 `artifacts/`；`inbox/` 是表格收件箱。
3. **本技能**：只含说明，通过上面两个记录文件找到程序和数据文件夹。

安装本技能不会安装运行程序、Python 或 BrowserSkill。

## 工作空间（最重要）

WorkBuddy 默认权限下，任务可以在**工作空间**里自由保存文件；在工作空间以外修改文件需要用户逐次确认，而巡检程序运行中无法弹出确认，就会被拒绝（旧版 v4.2.3 报 `Brokered host rename overwrite refused by file policy: prompt`、`mkdir … EEXIST`，就是这个原因）。

所以：**在 WorkBuddy 中新建 PriceRadar 巡检任务时，请用户把数据文件夹（默认「PriceRadarWork」）选为工作空间**。

`PR diagnose` 不是 `ALL_OK`，或任何命令返回 `FILE_POLICY_BLOCKED` 时，请用户：

1. 在 WorkBuddy 新建一个任务，选择工作空间时选个人文件夹里的「PriceRadarWork」；
2. 在新任务里重新上传表格（或说「继续上次巡检」，任务和断点都在数据文件夹里，不会丢）；
3. 再执行 `PR diagnose` 确认 `ALL_OK`。

如果用户的 WorkBuddy 不能选择工作空间：请用户在 WorkBuddy「安全中心 → 文件规则」中，为数据文件夹的「读取 / 写入」设为「允许」（这是 WorkBuddy 提供的标准授权方式），然后再 `PR diagnose`。**不要**建议开启「允许完全访问」，**不要**建议关闭任何安全设置；用户自己决定是否授权。

## 环境检查

执行 SKILL.md 中的环境检查命令（`priceradar_tools.py doctor`）。它不访问京东、不启动 BrowserSkill。

- 「一、基本运行」有未通过：请用户重新双击「第1步-安装.command」。
- 「二、京东实时搜索」有未通过：按下文处理。
- doctor 在 WorkBuddy 外（终端）也能运行，它证明程序和数据文件夹正常，但**不能**代替 `PR diagnose`：只有 `PR diagnose` 是在 WorkBuddy 的文件规则下测试的。

## BrowserSkill 未安装、未运行或未连接

请用户自己双击 PriceRadar 文件夹里的「启动BrowserSkill.command」：

- 未安装时，它会显示 BrowserSkill 官方安装命令（装到 `~/.local/bin/bsk`），用户输入 Y 后才安装。
- 已在运行时，它只提示“已经在运行”，不会重复启动。
- 未运行时，它在那个「终端」窗口里启动后台，**那个窗口要一直开着**；窗口打开期间 Mac 不会自动睡眠。
- 建议 BrowserSkill 版本 0.6.0 或更新（doctor 会显示版本）。

你不要代为启动、停止或重启后台。扩展未连接时，请用户在 Chrome 工具栏点开 BrowserSkill 扩展，确认显示已连接（Connected）。检测到多个浏览器时，让用户选一个，再给 `preflight`、`run`、`resume` 加 `--browser <编号>`（编号来自返回的 `browsers`）。

## 京东登录

用户在自己日常使用、装了 BrowserSkill 扩展的 Chrome 中**自己**登录京东。不要索要账号、密码、验证码或 Cookie。

## 采集期间

- 采集时会出现一个可见的 Chrome 窗口（BrowserSkill 的 Agent 窗口）。不要最小化、不要被其他窗口完全挡住、不要切到别的桌面（空间）。macOS 会暂停看不见的网页，PriceRadar 检测到后会暂停。
- 不要合上 MacBook 盖子或锁屏。
- 每次 `PR run` 最长约 8 分钟（单段 4 页 / 330 秒预算，外层硬上限 480 秒）。WorkBuddy 运行命令前可能需要用户点确认，请用户按提示确认。
- 如果第一次在这台 Mac 上使用，验收时会用 `PR timing-probe` 测一次 WorkBuddy 允许单条命令运行多久（需要至少 510 秒）。结果是 `COMMAND_LIMIT_TOO_SHORT` 时不要开始实时采集，请用户把结果发给发包方。

## 拿不到附件路径

WorkBuddy 公开文档没有说明附件在本机的保存位置。对话中没有路径、工作空间和 `$PRICERADAR_DATA_DIR/inbox` 里都找不到同名文件时：

1. 请用户双击 PriceRadar 文件夹里的「打开表格收件箱.command」，它会在「访达」中打开数据文件夹里的 `inbox`；
2. 用户把 .xlsx 拖进去，再告诉你文件名；
3. 你用 `PR plan --excel "$PRICERADAR_DATA_DIR/inbox/<文件名>"`（文件名含单引号时按 SKILL.md 的写法）。

不要全盘搜索。macOS 若弹出“WorkBuddy 想访问「下载」/「文稿」文件夹”，请用户自己决定是否允许；不允许时用收件箱方式即可。

## 旧版本

- 同一台 Mac 上如装过同名 `priceradar` 技能（v4.2.0–v4.2.3），先在 WorkBuddy 中删除旧版或在上传时选择更新。Windows 版技能不能用于 Mac。
- 旧版的巡检记录留在 `~/Library/Application Support/PriceRadar/runtime/artifacts`，没有删除，也不会自动继续；新巡检从新上传表格开始。

## 表格要求

- 必须是 .xlsx，表头含「监控SKU / SKU / 商品型号」之一、「红线价 / 管控价」之一，以及「单位」（或在红线表头写明「元/箱」）。
- 品名、品牌、规格、箱规有则读取。
- 红线缺失、单位不是「箱」、型号不唯一、型号重复、禁售条目：单列原因，不采集。
- 示例：`$PR/samples/示例-商品红线监控.xlsx`。
