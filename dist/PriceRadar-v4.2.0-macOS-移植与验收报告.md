# PriceRadar v4.2.0 macOS 移植与验收报告

**结论：Windows 开发环境离线验证通过，macOS 实机尚未验证。**

- 验收日期：2026-11-24
- 验收环境：Windows 11 + Python 3.12.4 + Git Bash 5.2（用于 shell 脚本）+ Chrome / Edge 158（用于网页渲染）
- 验收脚本：`scripts/p13_macos_acceptance.py`，**76 / 76 项通过**（另有 Windows 回归 8 项通过）
- 全程未访问京东，未启动 BrowserSkill，未修改开发项目 artifacts，Windows v4.0.0 交付文件未改动。

## 一、交付物

| 文件 | 说明 |
| --- | --- |
| `priceradar-v4.2.0-macos-full.zip`（约 86 MB） | 完整安装包：运行程序、两种芯片的离线依赖、7 个 .command、WorkBuddy 技能包、安装说明、离线样本与示例看板 |
| `priceradar-workbuddy-skill-v4.2.0-macos.zip`（约 8 KB） | 单独的 Mac 版 WorkBuddy 技能导入包（SKILL.md + references/） |
| `PriceRadar-v4.2.0-macOS安装说明.md` | 中文安装与使用指南 |
| `PriceRadar-v4.2.0-macOS-安装前检查.command` | 独立的只读环境预检脚本（macOS 版本、芯片、Python、磁盘、浏览器、BrowserSkill） |
| `PriceRadar-v4.2.0-macOS-示例-商品红线监控.xlsx` | 示例 Excel |
| `PriceRadar-v4.2.0-macOS-离线示例报告.html` / `.xlsx` | 最新深色科技风格离线示例看板及其 Excel |
| `PriceRadar-v4.2.0-macOS-依赖说明.md` | 依赖版本、架构、SHA256、离线与联网安装条件 |
| `SHA256SUMS-v4.2.0-macos.txt` | 以上文件的 SHA256 |

## 二、Windows 依赖审计与处理

| # | Windows 专用实现 | 位置 | macOS 处理 | Windows 版 |
| --- | --- | --- | --- | --- |
| 1 | `.cmd` 双击入口、`install.ps1` / `launch.ps1` | packaging/windows-v4 | 新增 7 个 `.command` + `tools/install.sh`、`launch.sh`、`precheck.sh`（bash 3.2 兼容） | 不变 |
| 2 | `%LOCALAPPDATA%\PriceRadar\runtime_home.txt` | Windows 运行助手、SKILL.md | `~/Library/Application Support/PriceRadar/runtime_home.txt` | 不变 |
| 3 | PowerShell 调用行、`.venv\Scripts\python.exe`、`Invoke-Item` | Windows SKILL.md | zsh/bash 调用行、`.venv/bin/python`、`open` | 不变 |
| 4 | `msvcrt.locking` 运行锁 | `p10_skill_entry.run_lock` | POSIX 分支用 `fcntl.flock`（进程被杀自动释放） | 原逻辑，回归通过 |
| 5 | PowerShell `Get-CimInstance` 检测残留采集进程 | `p10_skill_entry.assert_no_collector` | POSIX 分支用 `ps -A -ww -o pid= -o command=`（UTF-8 解码） | 原逻辑，回归通过 |
| 6 | `ctypes.windll` 读取控制台代码页 | `p10_skill_entry.console_is_utf8` | 非 Windows 直接按 UTF-8 输出 | 原逻辑 |
| 7 | 默认 `~/.local/bin/bsk.exe` | `p5_bsk_runtime`、`p5g` | 非 Windows 用 `~/.local/bin/bsk`，找不到时查 PATH；`BSK_EXE` 仍可覆盖 | 仍为 bsk.exe |
| 8 | 报错提示指向 `start_bsk_daemon.ps1` | `p5f`、`p5g` | 非 Windows 提示「启动BrowserSkill.command」 | 原文案 |
| 9 | Chrome 路径只查 Program Files | `p5f` 自检 | 增加 `/Applications/Google Chrome.app` | 不变 |
| 10 | 注册表 / Program Files 找 Chrome、`os.startfile`、`CREATE_NO_WINDOW` | Windows 运行助手 | Mac 版运行助手：`/Applications`、`open`；新增芯片 / Rosetta / Python 架构检测 | 不变 |
| 11 | BSK 端口 54100（规避 Windows Hyper-V 保留端口） | Windows 启动脚本 | 不指定端口，使用 BrowserSkill 默认值 | 不变 |
| 12 | `win_amd64` wheel | Windows 安装包 | macOS arm64 / x86_64 两套 wheel，按 Python 架构自动选择 | 不变 |
| 13 | 文件编码 | .ps1 为 UTF-8 BOM + CRLF | .sh / .command 为 UTF-8 无 BOM + LF；Python 全部显式 UTF-8 | 不变 |

审计中确认已跨平台、无需修改：pathlib 路径处理（无盘符、无分隔符拼接）、采集子进程用 `sys.executable` 且不用 shell、checkpoint / 报告目录相对运行目录、Excel 上传后立即复制进任务目录、所有子进程输出显式 UTF-8。

**业务逻辑未改动**：SKU 型号匹配、Excel 红线读取、每批 5 SKU、搜索卡片采集与翻页、`max(0, 红线−20) ≤ 卡片价 < 红线`（Decimal）、A/B/A2/C/D、风控暂停与人工恢复、证据保留。改动只限上表第 4–9 项的平台分支与提示文案。

## 三、架构支持状态

| 机型 | 状态 |
| --- | --- |
| Apple 芯片（M1–M4 及后续，arm64） | 已打包：`playwright-1.64.0-py3-none-macosx_11_0_arm64` + greenlet universal2（cp312–cp314）。**未实机验证** |
| Intel Mac（x86_64） | 已打包：`playwright-1.64.0-py3-none-macosx_10_13_x86_64` + greenlet universal2。**未实机验证** |
| Apple 芯片 + Intel 版 Python（Rosetta） | 按 Python 架构装 x86_64 依赖，可运行但较慢，环境检查会提示 |
| 最低系统 | macOS 11 Big Sur（greenlet / playwright arm64 包要求） |

## 四、验收结果（76 / 76）

**A. 安装包（17 项）**：单一顶层目录、CRC、UTF-8 文件名；不含 Git / .venv / artifacts / 截图 / Profile / Cookie / Windows 程序与 wheel；必需文件齐全；Unix 权限（.command / .sh 755）；shell 脚本无 BOM、LF、`#!/bin/bash`；MANIFEST 哈希一致；两种架构 wheel 正确；13 个核心模块与当前代码一致；包内示例看板为最新深色模板；技能包结构、版本、话术、无 Windows 调用、恢复话术；隐私扫描。

**B. Shell 脚本（19 项）**：`bash -n` 语法；无 bash 4+ 语法；.command 相对路径调用；不用 sudo、不改 Gatekeeper。以下在 Git Bash 中**模拟** macOS 命令（uname / sw_vers / sysctl / python / bsk / caffeinate / curl）验证：非 macOS、macOS 10.15、找不到 Python、隔离临时位置时安装均明确中文失败；失败不写定位文件、不留半装目录、保存安装记录；识别 Apple 芯片、Intel、Rosetta；按 Python 架构选依赖目录；BrowserSkill 已运行时不重复启动、未运行时只启动一次（前台 + caffeinate，不指定端口）、未安装且用户不同意时不联网；未安装时环境检查提示先安装。

**C. 运行程序（32 项）**：把包内 runtime 装到模拟的 `~/Library/Application Support/PriceRadar`（含中文和空格），用 **SKILL.md 中原样的调用行在 bash 下**执行：示例表本批 5 个 SKU、超出部分留后续批次、3 行异常单列原因；中文 + 空格 + 单引号文件名按 `'\''` 规则识别；建任务不采集；未确认不运行；模拟风控暂停 → status 给出暂停原因 → 带确认也拒绝运行 → 阶段报告（最新模板，标明已暂停）→ 未确认不恢复 → 确认后在浏览器检查处停住且断点不变；下一批规则；离线演示；HTML / Excel / CSV / 汇总逐条一致且差额 = 红线 − 卡片价；精简样本与原始数据候选完全一致；卡片价 = 红线不展示、= 红线 − 20 展示；区间自检；打开最新报告；篡改检测；不引用开发目录；数据全部在用户数据目录内。

**D. 网页（5 项）**：Chrome、Edge 在 1440 px 与 390 px 下无脚本错误、无横向滚动、默认折叠、点击展开；渲染期间无网络请求。

**E. 隔离（3 项）**：开发项目 artifacts 未变；验收期间 git 状态未变；Windows v4.0.0 交付文件未变。

**Windows 回归（8 项，开发脚本临时副本，单独运行，不计入 76 项）**：建任务 5 SKU；未确认拒绝运行；BrowserSkill 只读检查；msvcrt 运行锁互斥；PowerShell 残留进程检测；控制台编码判断；默认 bsk.exe；看板自检。

## 五、WorkBuddy 与 BrowserSkill 的进程管理

- BrowserSkill 后台由用户双击「启动BrowserSkill.command」在独立「终端」窗口前台运行，不是 WorkBuddy 的子进程，所以不受 WorkBuddy 命令超时或结束的影响。启动前先查状态，已在运行就不再启动；CLI 调用一律 `BSK_AUTO_START=0`，PriceRadar 不会自己拉起后台。
- 每次 `run` 只采一个 SKU（最长约 20 分钟）。WorkBuddy 若中止命令，运行锁（flock）随进程释放，残留的采集子进程由 `ps` 检测并阻止重复采集；断点按“中断”处理，用户确认后 `resume`。
- 浏览器 ID 每次从 `bsk browsers` 读取实际连接的浏览器；多个时由用户选择。
- macOS 会暂停被隐藏、最小化或完全遮挡的网页，现有检测会因此暂停巡检；启动窗口打开期间用 `caffeinate -di` 防止睡眠和熄屏。

## 六、仍需 Mac 实机验证（接收端验收）

1. 在 Apple 芯片和 Intel Mac 上双击「第1步-安装.command」：Gatekeeper 放行流程、python.org / Homebrew Python 的识别、离线 wheel 安装、`.venv` 创建、环境检查全部通过。
2. POSIX 代码路径实际运行：`fcntl` 运行锁、`ps` 残留进程检测（本机无法执行，只做了语法与逻辑检查；在 WSL 中安装 Python 3.12 做 Linux 实测的尝试被权限策略拒绝）。
3. BrowserSkill：官方 install.sh 安装、`bsk daemon start --foreground --daemon-idle 2h` 参数在 macOS 版 CLI 上可用、`bsk --json status` 在后台未运行时返回非零、扩展连接与浏览器 ID。
4. WorkBuddy Mac 版：技能导入格式、触发话术、附件本地路径、命令超时时长、终端是 zsh 还是 bash、文件夹访问授权弹窗。
5. Safari 打开看板（CSS 已做 `-webkit-backdrop-filter` 与 `@supports` 降级，但未在 Safari / WebKit 中渲染测试）；macOS Chrome 打开看板。
6. 一次实际京东查询（需用户确认京东搜索正常后进行）：可见窗口、验证暂停、「恢复本次巡检」续跑。

## 七、未做的事

未制作 DMG 或签名 / 公证的安装程序（无法在 Windows 上制作和验证）；未提供绕过 Gatekeeper 的脚本；未访问京东；未提交、推送或切换 Git 分支。
