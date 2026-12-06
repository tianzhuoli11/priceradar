# 旧版 Mac（v4.2.0～v4.2.3）WorkBuddy 文件操作失败：根因与 p4 修复

## 现场症状（来自此前 Mac 实机反馈）

```
Brokered host rename overwrite refused by file policy: prompt
Brokered host rename source refused by file policy: prompt
PermissionError: [Errno 17] EEXIST … mkdir …/logs
```

涉及 `batch_checkpoint.json`、`access_gate.json`、`.tmp` 临时文件、批次 `logs` 目录。旧版在 WorkBuddy 内无法完成巡检（至今没有 Mac 实机京东采集成功的记录）。

## 证据与推断（已核实 / 推断分开）

已核实：

1. **腾讯官方文档《WorkBuddy Enterprise 默认权限与安全沙箱》**（cloud.tencent.com/document/product/1831/134401）：任务在自己的**工作空间**内可自由读写；对工作空间以外的写操作，默认策略为「询问（prompt）」，需要用户确认；也可以在「安全中心」按路径设置 允许 / 询问 / 拒绝 规则；「允许完全访问」是全局开关，文档不推荐。
2. 旧版把全部任务数据写在 `~/Library/Application Support/PriceRadar/runtime/artifacts`（程序目录内），**不在任何 WorkBuddy 工作空间里**。
3. 旧版每次保存断点 / 访问状态都用「写 .tmp → `os.replace` 覆盖原文件」；报错原文中的 `rename overwrite` / `rename source` 正好对应这一步的两个对象（目标文件、临时文件）。
4. Python `pathlib.Path.mkdir(exist_ok=True)`：mkdir 失败后，只要目录此时**可见**就吞掉任何 OSError。因此现场能抛出 `PermissionError EEXIST … logs`，说明代理回答“已存在”时，**进程自己看不到这个目录**。

推断（无 Mac 日志，只能由以上事实推出）：

- WorkBuddy 在 macOS 上通过“代理（brokered host）”执行进程的文件操作；工作空间外的写操作按策略 `prompt` 需要用户确认，而运行中的 Python 子进程无法弹出确认，于是被**直接拒绝**。
- 工作空间外，代理看到的文件视图与进程自身视图不一致（代理说目录已存在，进程看不到），导致 EEXIST。
- Windows 实机（p1～p4）没有出现同类报错：Windows 版 WorkBuddy 未见对该目录的代理拒绝，具体机制无法从现有材料确认。

## p4（macOS）修复

原则：不关闭任何安全机制、不绕过沙盒、不取消持久化 / 锁 / 原子写、不忽略错误；把数据放到用户明确授权的地方，并让每一次拒绝都“看得见、可恢复”。

| 修复 | 做法 | 位置 |
| --- | --- | --- |
| 1. 数据放进工作空间 | 新增**数据文件夹**（默认 `~/PriceRadarWork`，带 `.priceradar_data` 标记），安装程序创建并登记到 `data_home.txt`；技能调用行 `export PRICERADAR_DATA_DIR=…`；所有任务、断点、访问状态、报告、采集记录都写在这里。用户在 WorkBuddy 新建任务时把它选为工作空间。程序目录只读（技能以 `python -B` 运行，安装时预编译）。macOS 上没有数据文件夹时除 version 外一律拒绝（`FIX_DATA_DIR`），绝不回退写到程序目录 | `priceradar_fsio.data_dir / check_data_dir / artifacts_root`；`priceradar_tools register-data`；`install.sh`；`SKILL.md` |
| 2. 目录幂等 | `ensure_dir`：目录已可见就**不再发出 mkdir**（不再触发代理）；mkdir 失败后目录仍不可见 → `FilePolicyRefused`（不假装成功）；符号链接目录拒绝写入 | `priceradar_fsio.ensure_dir / make_new_dir`；p5p `run_batch`、p5f 运行目录、p10 任务目录 |
| 3. 原子写 | 唯一临时文件（`O_EXCL`）+ `fsync` + `os.replace` + 目录 `fsync`；二进制写入（不改换行） | `priceradar_fsio.atomic_write_bytes` |
| 4. 改名被拒时的兼容写法 | 仅在平台**拒绝改名**后、仅 POSIX：先写完整的 `<文件>.journal` 并 fsync，再原地改写原文件并 fsync、读回校验；读取时原文件损坏且日志不旧于原文件才用日志。崩溃时总能读到完整的旧内容或新内容。可用 `PRICERADAR_WRITE_FALLBACK=0` 关闭（改为直接报错） | `priceradar_fsio._journal_write / read_json` |
| 5. 拒绝可见 | 任何被拒绝的文件操作 → `FilePolicyRefused`（操作、路径、原始信息）→ 入口统一转成 `next_step: FILE_POLICY_BLOCKED`、退出码 3，技能停下并请用户检查工作空间；接管中断采集时被拒 → 自动回滚，断点逐字节不变 | `p10_skill_entry.main`、`priceradar_run_recovery` |
| 6. 进程检查不用 `ps` | 采集锁 `.collector.lock` 用 `flock`，由采集子进程继承（`pass_fds`）：入口被强杀后遗留的采集进程仍持有锁，新采集被拒绝；进程全部结束后内核自动释放。运行锁区分「被占用」和「无法确认」，两者都拒绝，绝不当作空闲 | `p10_skill_entry.run_lock / collector_guard` |
| 7. 现场自检 | `PR diagnose`：在数据文件夹 `_diagnostics` 内做真实的建目录、覆盖写、改名、独占创建、跨进程锁测试，给出 `ALL_OK / DEGRADED_JOURNAL / FAILURES`；`PR timing-probe`：测 WorkBuddy 单条命令时限 | `p10_skill_entry.cmd_diagnose / cmd_timing_probe` |

所有改动以“锚定编辑”形式在构建时作用于 Windows p4 源码的副本（源码 sha256 校验），`scripts/` 与 Windows 安装包均未修改。

## 离线验证（详见《离线测试结果》）

- **复现**：用未修改的 p4 代码 + 模拟代理（报错原文一致），重现 `Brokered host rename overwrite refused by file policy: prompt` 和 `PermissionError EEXIST … logs`（B1、B2）。
- **修复后**：同样的拒绝下，5 个 SKU 分段采集全流程完成、断点 / 访问状态反复保存全部成功、报告一致；已存在目录 0 次 mkdir（C1～C6）。
- **POSIX 内核（WSL Linux，root 与普通用户）**：真实 `rename(2)` 并发读写 0 次读到半截内容；真实 `flock` 下遗留采集进程持锁、强杀后自动释放；真实 EACCES 不被吞掉。

## 仍需 Mac 实机确认

在工作空间内 WorkBuddy 是否允许改名覆盖（期望 `diagnose = ALL_OK`）；如果仍拒绝改名，程序会以兼容写法工作（`DEGRADED_JOURNAL`），这需要在实机上确认原地改写被允许。见《待Mac实机验证事项》。
