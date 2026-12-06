# PriceRadar v4.2.3 Windows 测试版 · 离线验收报告

**用途**：在 Windows 11 WorkBuddy 中运行和 macOS v4.2.3 相同的程序，用于两个平台的对照测试。它不替换正式的 Windows v4.0.0 交付包。
**结论**：离线验收 **67 / 67** 通过（Windows 11 开发机，在独立临时目录中真实安装）。没有访问京东，没有真实采集。**WorkBuddy 实机尚未验收**。

## 一、交付文件（`dist/`）

| 文件 | 说明 |
| --- | --- |
| `priceradar-v4.2.3-windows-test-full.zip`（约 38 MB） | 完整测试安装包：程序、Windows 64 位离线依赖（Python 3.12–3.14）、安装 / 环境检查 / BrowserSkill 启动入口、样本、技能包 |
| `priceradar-workbuddy-skill-v4.2.3-windows-test.zip`（约 8 KB） | Windows 版 WorkBuddy 技能（与完整包内的相同） |
| `PriceRadar-v4.2.3-Windows测试版安装说明.md` | 安装、导入技能、文件写入诊断 |
| `PriceRadar-v4.2.3-Windows测试版-离线示例报告.html` / `.xlsx` | 用包内程序离线生成的深色看板示例 |
| `PriceRadar-v4.2.3-Windows测试版-示例-商品红线监控.xlsx` | 示例输入表格 |
| 本报告、`SHA256SUMS-v4.2.3-windows-test.txt` | |

Windows v4.0.0 和 macOS v4.2.0–v4.2.3 的交付文件都没有被覆盖，校验和与原记录一致。构建脚本 `p11_build_delivery.py` 默认仍构建 v4.0.0；测试版用 `--version 4.2.3`，源文件放在新的 `packaging/windows-v4.2/`，原 `packaging/windows-v4/` 未改动。

## 二、只读审查结论

| 项目 | 结论 |
| --- | --- |
| 现有 Windows 交付 | v4.0.0（2026-11-23），程序早于 v4.2 看板、v4.2.1、v4.2.2，不能作为对照 |
| 当前代码与 macOS v4.2.3 | 13 个核心模块逐字一致（仅换行符不同）。本测试版只在 `p10_skill_entry.py` 中**新增**了 `diagnose` 子命令，其余程序不变 |
| 仅限 macOS 的内容 | 共享代码按平台分支：采集锁 `fcntl.flock` + `pass_fds` 只在 macOS/Linux 使用；`bsk` 路径会自动区分 `bsk.exe`。bash 脚本、`.command`、`~/Library/Application Support` 只在 macOS 包里，Windows 包不含 |
| Windows 进程互斥与断点 | 已实现：运行锁 `msvcrt.locking`（`.run.lock`）；采集进程检查用 PowerShell `Get-CimInstance Win32_Process`（v4.0.0 起的做法）；断点写入 `p5p.write_json`（先写 `.tmp` 再替换原文件） |
| BrowserSkill（本机） | CLI 0.4.1（Mac 为 0.5.0）。v4.2.2 的协作同步代码按 0.5.0 官方协议编写，只用 0.4.1 也支持的参数（`cooperate wait --timeout-ms`、`tab list --scope agent`、`navigate --context --observation`）。在 0.4.1 下，首次导航成功时流程与原来相同 |
| 技能中的 macOS 命令 | Windows 技能没有（已检查 bash、`.command`、`open`、`Application Support`、`sudo`、`.venv/bin/python`）；只用 PowerShell 调用行与 `Invoke-Item` |

## 三、本测试版相对 v4.0.0 的变化

- 程序：v4.2 深色科技看板、v4.2.1 采集锁、v4.2.2 BrowserSkill 协作同步（与 macOS v4.2.3 相同）。
- 新增 **文件写入诊断** `diagnose`：用 PriceRadar 自己的函数，在真实任务目录下的 `artifacts\workbuddy_jobs\_diagnostics\<时间>\` 中做以下操作并逐项记录：
  - 按 create_job / add_batch / run_batch 的方式建目录，并重复创建 `logs`；
  - 覆盖写 `batch_checkpoint.json` 6 次；
  - 经 `.tmp` 替换 `access_gate.json` 3 次；
  - p5f 断点写入 3 次；
  - 不覆盖旧报告的报告目录；
  - 运行锁加锁 / 解锁；
  - 检查没有 `.tmp` 残留。
  每步都保存原始报错字段（类型、errno、winerror、message），以及 Python、工作目录、`sitecustomize`、WorkBuddy 环境变量名。加 `--with-real-gate` 时，会把真实的 `access_gate.json` 按原内容重写一次，并逐字节核对。不访问京东，不调用 BrowserSkill，不改动任何任务。
- 安装位置长度上限从 150 改为 **100 个字符**：验收中发现，安装位置约 120 字符时，离线演示的深层文件（`…\reports\<时间>\report\evidence_all_candidates.json`）会超过 Windows 260 字符的路径上限而失败。v4.0.0 也有同样的隐患，只是它的文件夹名更短，没有触发。
- 技能 4.2.3：增加「恢复本次巡检」说法、看板说明和「检查 PriceRadar 文件写入」。调用方式不变。

## 四、离线验收（`scripts/p11_delivery_acceptance.py --version 4.2.3`）

在独立临时目录（含中文与空格）解压最终 ZIP，用模拟的 `%LOCALAPPDATA%` 真实运行安装程序，通过技能中的 PowerShell 调用行执行全部命令。

| # | 你要求的验证 | 对应检查 | 结果 |
| --- | --- | --- | --- |
| 1 | Windows 安装与 Python 依赖 | 两种解压方式、文件哈希一致；首次安装成功、依赖来自离线 wheel；独立 `.venv`；定位文件；环境检查；`.cmd` 入口；路径含 `&`、路径过长、无 Python 时明确失败 | 通过 |
| 2 | Skill 路径和命令 | 技能 zip 结构、version 4.2.3 / windows；调用行使用 `%LOCALAPPDATA%\PriceRadar\runtime_home.txt` 与 `.venv\Scripts\python.exe`；不含 macOS 命令 | 通过 |
| 3 | Excel 解析 | 本批 5 个 SKU 且红线取自表格；其余留到下一批；缺红线 / 非箱 / 禁售单列；中文、空格、单引号文件名；原表未改 | 通过 |
| 4 | 创建任务、保存 checkpoint | plan 建任务并复制表格；停在等待用户确认，没有采集 | 通过 |
| 5 | checkpoint 多次更新 | plan / run / status / defer / next 后断点可读、批次推进、无 `.tmp` 残留；诊断中覆盖 6 次 | 通过 |
| 6 | access_gate.json 临时文件原子替换 | 诊断 3 次替换；`--with-real-gate` 后真实文件字节不变、状态不变 | 通过 |
| 7 | logs 重复创建 | `exist_ok` 重复创建通过；普通 `mkdir` 重复时按 Python 规则报 `FileExistsError`（errno 17 / WinError 183），被记录为正常 | 通过 |
| 8 | 暂停与恢复 | 暂停后状态与原因；暂停中拒绝 run；阶段报告；恢复须用户确认、断点不变；确认后停在浏览器检查（未装 BSK）；下一批规则 | 通过 |
| 9 | 深色网页报告 | 深色科技看板模板；HTML / Excel / CSV / 汇总一致；20 元区间上下界；与原始完整采集数据得到相同候选 | 通过 |
| 10 | 历史数据保护 | 诊断前后已有任务逐文件哈希一致；开发项目 `artifacts/` 和 git 状态不变；运行目录不引用开发项目 | 通过 |
| — | 进程互斥 | PowerShell 采集进程检查可用；msvcrt 运行锁可获取和释放 | 通过 |
| — | v4.2.1 / v4.2.2 修复在包内 | 源码检查 + 用**安装后的 .venv** 运行 BrowserSkill 协作同步回归 33 / 33（模拟 BSK） | 通过 |

**合计 67 / 67。**

## 五、仍需在 Windows WorkBuddy 实机验收

- WorkBuddy 的技能上传格式、触发说法、调用命令的超时时间、附件路径。
- WorkBuddy 环境下 `diagnose` 的实际结果，作为与 Mac 对照的数据。
- WorkBuddy 环境下采集进程检查（PowerShell `Get-CimInstance`）是否被拦截。本次只在普通进程中验证过。
- BrowserSkill 扩展连接（端口 54100）。本机为 0.4.1，与 Mac 的 0.5.0 不同；如需完全对照，可由你决定是否升级。
- 任何真实京东搜索（本轮未进行）。
