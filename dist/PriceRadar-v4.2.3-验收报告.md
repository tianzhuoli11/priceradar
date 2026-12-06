# PriceRadar v4.2.3 macOS 完整版 · 验收报告

**结论**：v4.2.3 是一个完整安装包，已包含 v4.2.1 与 v4.2.2 的全部修复。新装和旧版升级都只需要这一个包，不需要任何补丁。Windows 开发环境离线验收和 Linux（WSL，真实 POSIX 内核）实测全部通过；**Mac 实机尚未验证**。**WorkBuddy Mac 端文件操作兼容性待修复**（见第四节）。

## 一、交付文件（`dist/`）

| 文件 | 说明 |
| --- | --- |
| `priceradar-v4.2.3-macos-full.zip`（约 86 MB） | 完整运行包：Python 程序、Apple 芯片（arm64）与 Intel（x86_64）离线依赖、安装 / 环境检查 / BrowserSkill 启动脚本、样本与中文说明；内含技能包 |
| `priceradar-workbuddy-skill-v4.2.3-macos.zip`（约 8 KB） | Mac 版 WorkBuddy 技能（与完整包内的技能包完全相同） |
| `PriceRadar-v4.2.3-macOS安装说明.md` | 安装、升级与使用说明 |
| `PriceRadar-v4.2.3-离线示例报告.html` | 用包内运行程序离线生成的示例看板（最新深色科技模板） |
| `PriceRadar-v4.2.3-验收报告.md` | 本文件 |
| `SHA256SUMS-v4.2.3-macos.txt` | 全部交付文件的 SHA256 |

旧版本文件（v4.2.0 / v4.2.1 / v4.2.2 / Windows v4.0.0）没有被覆盖；校验和都与原记录一致。

## 二、内容核对

- **程序代码**：包内 13 个核心模块与当前项目代码逐字一致；与 v4.2.2 交付的程序文件也一致（除换行符外无差异）。
- **v4.2.1 修复**：macOS 采集锁 `fcntl.flock`（`collector_guard`，不调用 `ps`）。
- **v4.2.2 修复**：BrowserSkill 0.5 协作同步（`cooperate wait` → `sync`，最多补发一次带 context 的导航）；导航失败不进入采集循环；不误报卡位。
- **本版唯一的新改动**：安装程序 `install.sh` 在升级旧版前检查两把运行锁。巡检进行中会拒绝安装，不改动任何文件（与补丁程序的检查相同）。WorkBuddy 技能只把版本号改为 4.2.3，调用方式不变（通过 `runtime_home.txt` 找到已安装的运行程序）。
- 未改动：搜索与翻页、价格判断 `max(0, 红线 − 20) ≤ 卡片价 < 红线`、Excel 格式、每批最多 5 SKU、看板模板。没有新增自动规格核验。

## 三、离线验收结果

| 范围 | 环境 | 结果 |
| --- | --- | --- |
| 完整包验收 `p13_macos_acceptance.py --version 4.2.3`：在独立临时目录解压最终 ZIP 后检查 | Windows + Git Bash 模拟 macOS 命令 | **80 / 80** |
| 　· 包结构、Unix 权限、LF、两种芯片依赖、MANIFEST、隐私、技能包（version 4.2.3） | | 通过 |
| 　· 安装 / 预检 / BrowserSkill 启动脚本的判断逻辑（非 Mac、旧 macOS、无 Python、Rosetta、隔离位置等） | | 通过 |
| 　· Excel 解析与红线读取、5 SKU 限制、剩余 SKU 留到下一批、缺红线 / 禁售单列 | | 通过 |
| 　· 20 元区间边界（等于红线不展示，等于红线 − 20 展示）；HTML / Excel / CSV / 汇总逐条一致 | | 通过 |
| 　· 最新深色科技看板（三项统计、SKU 默认折叠、六个字段）；Chrome / Edge 桌面与手机宽度渲染 | | 通过 |
| 　· 风控暂停、暂停时拒绝继续、恢复须用户确认、断点不被改动 | | 通过 |
| 　· 开发项目 `artifacts/`、git 状态、Windows 交付文件均未改动 | | 通过 |
| 旧版升级实测 `macos_upgrade_posix_test.py`（真实 bash / mv / flock） | WSL Ubuntu | **从 v4.2.2 升级 11 / 11；从 v4.2.0 升级 11 / 11**：巡检进行中（任一把锁被占）拒绝且不改文件；依赖安装失败时自动恢复旧版本；升级后程序与新版 MANIFEST 完全一致；任务、断点、报告、收件箱 Excel 原样保留；旧程序备份为 `runtime-old-<时间>`；`runtime_home.txt` 指向新版；BrowserSkill 文件不动；使用 arm64 离线依赖 |
| 采集文件锁实测 `collector_guard_posix_test.py` | WSL | **8 / 8** |
| BrowserSkill 协作同步回归（针对完整包内的程序） | Windows，模拟 BSK | **33 / 33** |

**合计：80 + 11 + 11 + 8 + 33 = 143 项，全部通过。**

升级测试中，“Python 3.12”、依赖安装以及运行程序的 register / doctor 两步用替身代替（WSL 只有 Python 3.6）。这一项检验的是安装程序自身的文件处理；运行程序本身已在完整包验收中覆盖。

## 四、WorkBuddy Mac 端文件操作兼容性 —— 待修复

Mac 实机曾出现以下问题，**本版没有修复，也尚未确认根因**：

1. WorkBuddy 文件策略阻止覆盖 `batch_checkpoint.json`。
2. `access_gate.json` 和 `.tmp` 的原子替换被拦截。
3. 对已存在目录执行 `mkdir` 报 `EEXIST`。

代码现状（仅为事实，不是结论）：

- `batch_checkpoint.json`、`access_gate.json` 都由 `p5p_fast_price_batch.write_json()` 写入：先写 `<文件>.tmp`，再 `Path.replace()` 覆盖原文件。p5f 的 `write_json_atomic()` 也是同样方式。代码里唯一的重试只针对 Windows 的 `PermissionError`（文件被扫描程序短暂占用），不处理 WorkBuddy 的策略拦截。
- 以下 `mkdir` 在目录已存在时会报错：`p10_skill_entry.py` 第 292、293 行（`skus`、`logs`）和第 315 行（`input`）、`p10_band_report.py` 第 641 行（报告目录，有意不覆盖）、`p5f_collect_all_links.py` 第 768 行（运行目录）。`unique_dir()` 已处理 `FileExistsError`。哪一处触发了 Mac 上的 `EEXIST`，没有日志无法判断。
- 本机没有这些错误的真实日志或截图。需要 Mac 上的原始报错信息（WorkBuddy 提示原文、PriceRadar 输出、对应任务目录）才能确认根因。

本版没有为打包关闭沙箱、扩大权限或修改 WorkBuddy 的安全机制。在这些问题修复前，WorkBuddy 中暂停 / 恢复、写断点等步骤在 Mac 上仍可能被拦截。

## 五、尚未在 Mac 实机验证

- 真实 macOS 上的安装：venv、arm64 依赖、Gatekeeper 放行、在真实旧版上升级。
- WorkBuddy：技能导入与更新、沙箱中的文件写入（见第四节）、`sysctl` / `open` 是否触发授权提示。
- BrowserSkill 0.5.0 的 wait / sync / 带 context 导航的真实回复。
- 一次真实京东搜索（B913A1S），以及真正的京东验证页能否立即暂停。
- Safari 中查看看板。
