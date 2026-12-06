# PriceRadar v4.2.1 macOS 修复与验收报告

**问题**：Mac M2 实机首次查询 B913A1S 时，PriceRadar 在开始采集前报「无法确认是否还有采集进程在运行」，WorkBuddy 同时弹出涉及 `/bin/ps` 的授权请求（用户已拒绝）。没有发起京东采集。

**结论**：已修复。Windows 开发环境离线验证、Linux（WSL，真实 POSIX 内核）锁与补丁实测全部通过；**WorkBuddy Mac 实机尚未验证**。

## 一、原因

`p10_skill_entry.py` 的 `cmd_run` / `cmd_resume` 在启动采集前调用 `assert_no_collector()`，用来防止“入口进程被 WorkBuddy 结束后，残留的 p5f 采集子进程还在跑，又启动第二个采集”。v4.2.0 在 macOS 上用 `ps -A -ww` 列出全部进程来判断。WorkBuddy 沙箱不允许执行 `ps`，调用失败；该函数按设计在“无法确认”时拒绝启动（没有默认继续），于是报错。`/bin/ps` 的删除授权弹窗来自 WorkBuddy 对被拒命令的处理，PriceRadar 从未尝试修改或删除系统文件。

佐证：同一次调用中，排在前面的 `run_lock()`（`fcntl.flock`）和 `choose_browser()`（执行 `bsk`）都已成功，说明沙箱允许文件锁和 BrowserSkill，只拦截了 `ps`。

## 二、修复（只改两个文件）

| 文件 | 改动 |
| --- | --- |
| `scripts/p10_skill_entry.py` | 新增 `collector_guard()`：macOS/Linux 上对 `artifacts/workbuddy_jobs/.collector.lock` 加非阻塞 `fcntl.flock`；拿不到锁 →「仍有一个京东采集进程在运行」；锁文件不可用或其他错误 →「无法确认……本次没有启动采集」。**不再调用 `ps`。** `cmd_run` / `cmd_resume` 改用它（resume 在拿到锁之后才改断点）。Windows 仍走原 PowerShell 检查，行为不变 |
| `scripts/p5p_fast_price_batch.py` | 启动 p5f 时，若入口持有采集锁，把这个已加锁的文件通过 `pass_fds` 交给 p5f 子进程（默认空，Windows 不传，与原调用完全相同） |

为什么这样能替代进程检查：flock 属于“打开的文件”，子进程继承后共同持有。入口被结束时，残留的 p5f 仍持有锁，新的采集会被拒绝；p5f 结束后，内核自动释放锁。进程崩溃或被强制结束也不会留下“死锁”，无需人工清理。

未改动：搜索与翻页、型号匹配、红线读取、5 SKU/批、20 元区间与 Decimal 比较、A/B/A2/C/D、暂停与恢复规则、科技风格看板（`p10_band_report.py` 与 v4.2.0 完全相同）、WorkBuddy 技能文本（沿用 v4.2.0 技能包，不需要重新导入）。

## 三、验收

| 范围 | 环境 | 结果 |
| --- | --- | --- |
| 采集锁实测：从源码提取真实 `collector_guard` 运行 | WSL Ubuntu（Linux 内核 flock，Python 3.6） | 8 / 8：空闲可获得；并发被拒并显示持有者；入口退出后释放；**入口被 SIGKILL、采集子进程仍在时继续拒绝**；子进程结束后自动释放；崩溃后无残留锁；锁目录不可写时拒绝（不默认继续）；放在 PATH 首位的“被拒绝的 ps”从未被调用 |
| 补丁实测：真实补丁包 + 从 v4.2.0 完整包提取的运行目录 | WSL（bash + Python 3.6） | 11 / 11：.command 可执行；巡检进行中（两把锁任一被占）拒绝且不改文件；程序文件被改动时拒绝；补丁文件损坏时完整回滚到 4.2.0；成功后与 v4.2.1 完整包 MANIFEST 完全一致；任务、断点、收件箱、.venv、定位文件不变；备份 4.2.0 文件；重复运行无影响；中断后重跑可完成；未安装时给出完整包指引 |
| v4.2.1 完整安装包 | Windows（Git Bash 模拟 macOS 命令 + 模拟 Application Support 安装 + Chrome/Edge） | 78 / 78（v4.2.0 的 76 项 + 版本号 + “macOS 不调用 ps、锁传给采集进程”） |
| Windows 回归 | Windows，开发脚本临时副本 | 建任务、未确认拒绝、BrowserSkill 只读检查、PowerShell 残留进程检查、未创建锁文件、`pass_fds` 为空、看板自检 |
| 隔离 | — | 开发项目 artifacts 未变；v4.0.0 Windows 与 v4.2.0 macOS 交付文件哈希未变；未访问京东 |

## 四、交付物

| 文件 | 用途 |
| --- | --- |
| `priceradar-v4.2.1-macos-patch-from-4.2.0.zip`（约 69 KB） | **已装 v4.2.0 的 Mac 用这个更新**：双击「更新到v4.2.1.command」 |
| `PriceRadar-v4.2.1-macOS-补丁更新说明.md` | 更新步骤 |
| `priceradar-v4.2.1-macos-full.zip`（约 86 MB） | 新装用（已含修复）；也可代替补丁重新安装，同样保留巡检记录 |
| `priceradar-workbuddy-skill-v4.2.0-macos.zip` | 技能包未变，沿用 |
| `SHA256SUMS-v4.2.1-macos.txt` | 校验 |

## 五、仍需 WorkBuddy Mac 实机验证

1. 在 WorkBuddy 中再次查询 B913A1S：不再出现 `ps` 授权弹窗，能进入采集。
2. 沙箱是否允许入口启动 p5f 采集子进程（同一个 `.venv/bin/python`），以及子进程继续调用 `bsk`。
3. 一个 SKU 采集完成或被暂停后，再次 `run` 能正常拿到锁。
4. WorkBuddy 中止长命令后，残留采集期间再次运行显示「仍有一个京东采集进程在运行」，采集结束后可继续。
5. 环境检查（`priceradar_tools.py doctor`）在沙箱内会尝试执行 `sysctl` 读取芯片信息、交付报告时可能执行 `open`：这两处失败不会阻断巡检（doctor 会降级显示），但 WorkBuddy 可能弹出类似授权请求，请一律拒绝涉及删除或修改系统文件的请求，并反馈给发包方。
