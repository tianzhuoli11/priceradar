# 环境与常见问题

## 前提（一次性准备）

- WorkBuddy 的工作空间选为 PriceRadar 项目文件夹，其中要有 `scripts\p10_skill_entry.py` 和 `.venv\Scripts\python.exe`。
- `.venv` 已安装项目 `requirements.txt` 中的依赖。缺少时告诉用户，征得同意后再安装。
- 本机已安装 BrowserSkill（`%USERPROFILE%\.local\bin\bsk.exe`），Chrome 已装好并启用它的扩展。
- 用户已在这个 Chrome 中自己登录京东。
- 如果装过 PriceRadar v2 技能（单个 B913A 检查），先停用它，避免两个同名技能同时触发。

安装本技能不会安装以上任何一项。

## BrowserSkill 未运行或未连接

请用户自己打开一个 PowerShell 窗口运行下面的命令，并保持窗口打开：

```powershell
& "$env:USERPROFILE\.local\bin\bsk.exe" daemon start --foreground --daemon-idle 2h
```

你不要代为启动、停止或重启。扩展未连接时，请用户在 Chrome 中点开扩展确认连接。

检测到多个浏览器时，让用户选一个，再给 `preflight`、`run`、`resume` 加 `--browser <编号>`。

## 采集期间

- 京东窗口要保持可见，不要最小化。窗口隐藏会导致暂停。
- WorkBuddy 默认权限模式下，运行脚本可能需要用户点确认。请用户按提示确认，不要求用户开启完全访问。
- 每次 `run` 最长约 20 分钟。如果命令被平台超时中止，任务会按中断处理：先用 `report` 出阶段报告，再由用户确认后 `resume`。

## 拿不到附件路径

WorkBuddy 公开文档没有说明附件在本机的保存位置。对话中没有路径、工作空间里也找不到同名文件时，请用户把 .xlsx 复制到工作空间，再告诉你文件名。不要全盘搜索。

## 表格要求

- 必须是 .xlsx，表头含「监控SKU / SKU / 商品型号」之一、「红线价 / 管控价」之一，以及「单位」（或在红线表头写明「元/箱」）。
- 品名、品牌、规格、箱规有则读取。
- 红线缺失、单位不是「箱」、型号不唯一、型号重复、禁售条目：单列原因，不采集。
