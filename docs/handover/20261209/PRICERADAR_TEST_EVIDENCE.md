# PriceRadar 测试与实机证据索引

- 源码基线：c904927（tag v4.2.3-p5）
- 时间说明：文件夹和文件名里的时间戳是 **UTC**；「本地」指这台 Windows 电脑的系统时间（用户的提交时区为 +13:00）。

## 1. 本次审计重跑的离线回归（2026-12-09）

- **环境：** 隔离沙箱 `C:\PRH1`，由脚本 `regress.ps1` 把 `scripts/`、`config/`、`templates/` 复制进去，`artifacts/` 为空，再只读复制回放需要的历史输入；`PR_TEST_TMP=C:\PRT`。Python 为仓库 `.venv` 的 3.12.4。
- **结果文件：** `C:\PRH1\SUMMARY.txt`，各组日志为 `C:\PRH1\log_*.txt`。

| 套件 | 结果 | 耗时 |
|---|---|---|
| p1 observation stale | PASS 38/38 | 2 s |
| p2 promo modal | PASS 33/33 | 4 s |
| p3 sku exact | PASS 29/29 | 1 s |
| p4 segment recovery | PASS 36/36 | 29 s |
| cooperation sync | PASS 33/33 | 1 s |
| card occurrence replay | PASS 23/23（含集成 34/34） | 36 s |
| card price integration | PASS | 21 s |
| p5f self-check | PASS | 9 s |
| p5g self-check | PASS | 0 s |
| p5n self-check | PASS | 1 s |
| p5p self-check | PASS | 2 s |
| p10 band self-check | PASS | 1 s |
| sku exact module | PASS | 0 s |
| model match module | PASS | 0 s |
| p5 scan profile | 沙箱中 190/191（**已知原因**：沙箱里没有 `.git`，case 17 取不到 2b6ad61 基线）；**在仓库内单独运行 204/204 PASS**（本次 7 s） | 5 s |
| p5 perf | PASS 18/18 | 2 s |
| p5 run pointer R1/R2 | PASS 57/57 | 241 s |
| p5 fast error evidence | PASS 23/23 | 1 s |
| p5 page jump P5-2 | PASS 81/81 | 64 s |
| p5 runtime paths | PASS 17/17 | 10 s |

- **结论：** 20 组全部通过（scan_profile 按仓库内运行的结果计）。
- **审计前后：**
  - 正式 Runtime 摘要 `13e729ee37baf633` / 2299 个文件，本次重新计算一致；
  - 仓库已跟踪文件仍然干净。

## 2. 历史离线结果（未在本次重做的部分）

| 项 | 时间 | 环境 | 结果 | 证据 |
|---|---|---|---|---|
| p5 提交前全量回归 | 2026-12-09 | `C:\PRS9` | 与本次相同 | `C:\PRS9\SUMMARY.txt` |
| v4.2.3 Windows 测试版验收 | 2026-12-02 | 构建机 | 67/67 | `scripts/p11_delivery_acceptance.py --version 4.2.3` |
| v4.0.0 交付验收 | 2026-11-23 | 构建机 | 52/52 | `scripts/p11_delivery_acceptance.py` |
| macOS p4 离线套件 | 2026-12-05 | Windows + WSL 模拟 | package 29、mac_fileops 27、p1～p4 回归、POSIX 15、install sim 13、skill flow 10 | `delivery/priceradar-v4.2.3-p4-macos/离线测试日志/SUMMARY.txt` |

## 3. p5 补丁升级演练（2026-12-09，独立完整副本）

| 项 | 结果 | 证据 |
|---|---|---|
| 预演练 | 升级、接管、回滚 | `C:\PR5U\evidence\`（update_console、rollback_console、snap_*.json） |
| 最终 ZIP 演练 | 版本检查通过 → 备份 `patch-backup-4.2.3-p4-20261208T133621Z` → 诊断 segment_recovery 36/36、perf 18/18、fast_error 23/23、page_jump 81/81 → compat_check 列出各 SKU 正确的状态 → 1151 个数据文件逐字节不变，20 个程序文件有变化 → 第二次执行提示「已经是 4.2.3-p5」→ 全程约 98 s | `C:\PR5V\evidence\update_console.txt`、`snap_before.json`、`snap_after_update.json` |
| 接管演练 | B913AC 接管 78644f：10 页 / 561 / 下一页 11；4 个 run 目录不变 | `C:\PR5V\evidence\snap_after_takeover.json` |
| 回滚 | 程序摘要恢复为 p4 的 `b30ca530452bac61`；p4 能读取回滚后的任务；再次回滚提示无需回滚 | `C:\PR5V\evidence\snap_after_rollback.json`、`C:\PR5U\evidence\rollback_console.txt` |

## 4. 实机验证（真实京东 + BSK 0.6.0）

所有实机测试都由用户授权，并由用户确认京东页面正常。

| 项 | 时间（UTC） | 环境 | 结果 | 证据路径 |
|---|---|---|---|---|
| v4.2.3 首次 WorkBuddy 实跑 | 2026-12-02 | 正式 | BSK 配对、会话、导航正常；strict 整页 evaluate 被拒（「购物灵感」块） | 正式任务 `20261202T135421Z_ff8bc81a`，run `20261202T140718Z_collect_b93620` |
| p1 实跑 | 2026-12-03 | 正式 | B913A1S 采 2 页后，第 3 页因促销弹窗倒计时暂停；fresh_retry 后 7/7 完成 | run `20261203T102936Z_collect_d4e18b`、`…103438Z_collect_110588` |
| p3/p4 正式任务 | 2026-12-03～06 | 正式 | B913A1S 7/7；B913A 16/16（第 12 页被杀，p4 接入后从第 13 页续完）；B913AC 4 次 run 均未完成；BJ02A1C 4/8 | 正式 `20261203T125453Z_ff8bc81a`，见 MASTER 第八章 |
| **P5-1 Fast A/B** | 2026-12-06 | `C:\PR5L` | p4 两次与 fast 一次，第 1～3 页对比；fast 第 1～2 页 CONFIRMED_FAST（8.0 s/28 次调用、13.4 s/31），第 3 页 FALLBACK_P4；三次都在第 4 页因倒计时暂停；候选结果相同 | `C:\PR5L\runtime\artifacts\collect_all_runs\20261206T105417Z_collect_bcfefb`（A1）、`…134400Z_collect_c4fb33`（A2）、`…135801Z_collect_6808fa`（B），各自的 `perf.json`；控制台输出 `C:\PR5L\A_seg1.txt`、`A_seg2.txt`、`B_seg1.txt`；任务 `C:\PR5L\runtime\artifacts\workbuddy_jobs\20261206T102942Z_ff8bc81a`（A）、`…102944Z_ff8bc81a`（B） |
| R3 只读探查 | 2026-12-07 | `C:\PR5R` | 当天没有倒计时；strict grid 3/3、pager 2/2；结构上没有独立的合法区域 | `C:\PR5R\runtime\artifacts\r3_probe\20261207T112405Z\probe_report.json`、`page.html`、`sync_*.json`；`r3_probe\ledger.json` |
| R3-B 本地复现（离线，不访问京东） | 2026-12-08 | 127.0.0.1 | 注入倒计时后 strict 被拒 3/3；passive read 3/3、extract 2/2，字段相同；最小合成页不能复现 | `C:\PR5R\runtime\artifacts\r3b_local\`（`r3b_local_report_run3_valid.json`、`run4_extract.json`、`BSK_feedback_region_dependency_20261208.md`） |
| **P5-2 L1（v1）** | 2026-12-08 10:01 | `C:\PR5R` | **未通过（无结论）**：第 2 次被拒（懒加载）后安全暂停，Enter 没有按 | `C:\PR5R\runtime\artifacts\p5_2\l1_20261208T100149Z\l1_report.json`、`ledger.json`、`calls/` |
| **P5-2 L1（v2）** | 2026-12-08 11:23 | `C:\PR5R` | **通过**：第 1 页跳到第 3 页 ARRIVED，31 次调用加 2 次预检，15.0 s | `C:\PR5R\runtime\artifacts\p5_2\l1_20261208T102345Z\l1_report.json`、`jump_result.json`、`ledger.json` |
| **P5-2 L2** | 2026-12-08 12:08～12:12 | `C:\PR5R`（守卫开启） | **通过（用户判定）**：BJ02A1C 的 3ac23c，RESUME_ACTIVE_RUN，第 1 页跳到第 5 页 ARRIVED（27 次调用，12 s），采第 5～7 页后 COMPLETE，369 个商品；正式 Runtime 不变 | `C:\PR5R\runtime\artifacts\p5_2\l2_20261208T120822Z\L2_acceptance_report.md`、`snapshot_before.json`、`snapshot_after.json`、`l2_console.log`、`guard_control.log`、`backup/`；run 目录 `C:\PR5R\runtime\artifacts\collect_all_runs\20261206T152019Z_collect_3ac23c\resume_jump_005.json`、`perf.json`、`bsk_session_stop.json` |
| R1/R2 takeover 副本演练（离线，不访问京东） | 2026-12-07 | `C:\PR5R` | 78644f：10 页 / 561 / 下一页 11 | `C:\PR5R\runtime\artifacts\workbuddy_jobs\20261203T125453Z_ff8bc81a\batches\batch01\recovery\` |
| P5-2 实机计划 | 2026-12-08 | — | L1/L2 的计划文件 | `C:\PR5R\runtime\artifacts\p5_2\P5-2_live_test_plan_20261208.md` |

**测试工具：** L1、L2、R3 的探查脚本和 L2 守卫在 Claude 的 scratchpad 中：`l1_jump.py`、`r3_probe.py`、`r3b_local.py`、`l2_prep.py`、`l2_verify.py`、`l2_guard/sitecustomize.py`、`l2_guard_check.py`。scratchpad 路径为 `C:\Users\tianz\AppData\Local\Temp\claude\s\739854021833\scratchpad\`，重启或清理后可能丢失。本次已把这些脚本复制到交接目录的 `scratch_tools/`（另附 `README.md` 说明），它们不属于产品代码。

## 5. 只在模拟中通过、没有实机证明的内容

- fast 在多 SKU、深页上的表现，整页回退率；
- jump 在页数大于 8、断点大于 20 时的表现；`jump` 失败后的 FALLBACK_WALK；
- 倒计时期间的任何恢复（R3）；
- takeover 在正式环境执行，补丁在正式机器上安装；
- WorkBuddy 沙箱中的 CIM 进程检查（`Get-CimInstance`）；
- Mac 上的一切 p4/p5 行为。

## 6. 过期或依赖环境的测试

- `p5_scan_profile_test.py`：需要 git 和提交 2b6ad61；可用环境变量 `PR_BASELINE_REF` 覆盖基线。
- `p5_runtime_paths_test.py`：默认参数 `--state-backup C:\PR5R\runtime\artifacts\p5_2\l2_20261208T120822Z\backup`。
- `p5_run_pointer_test.py`、`p5_page_jump_test.py`：读取 `C:\PR5R` 中 8 个真实 run 的副本（只读）。
- README 中 P1～P5-E 的命令是早期阶段的，有些依赖 Playwright 登录 Profile，**不属于当前回归**。
