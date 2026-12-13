# PriceRadar 代码地图（基线 c904927 / v4.2.3-p5）

本文的路径都相对于仓库根目录 `C:\Users\tianz\Desktop\love\jasmineskill\priceradar`。函数名和常量都在 2026-12-09 从实际源码中核对过。

## 0. 运行包包含哪些脚本

正式运行包 `runtime\scripts\` 只有 18 个文件（p4 安装时核实）：
- `p10_skill_entry.py`、`p10_band_report.py`
- `p3a_jd_search.py`
- `p5_bsk_runtime.py`、`p5f_collect_all_links.py`、`p5g_bsk_search_page2_probe.py`、`p5n_card_price_screen.py`、`p5p_fast_price_batch.py`
- `priceradar_afh_import.py`、`priceradar_candidate_adapt.py`、`priceradar_excel_input.py`、`priceradar_model_match.py`、`priceradar_run_recovery.py`、`priceradar_sku_exact.py`、`priceradar_tools.py`、`priceradar_upload_input.py`
- `fixtures/`

p5 新增 4 个模块：`priceradar_paths.py`、`priceradar_page_jump.py`、`priceradar_perf.py`、`priceradar_run_pointer.py`，外加 7 个测试或数据文件。

`scripts/` 下的其他文件属于历史阶段，不进运行包：
- `p1a`～`p4e`
- `p5_bsk_detail`、`p5a`～`p5e`、`p5h`～`p5m`
- `p11_*`、`p13_*`（构建与验收脚本）
- `priceradar_take_home_prices`、`priceradar_selected_spec`、`priceradar_env_check`

`priceradar_tools.py`（`doctor` 等）的源文件在 `packaging/windows-v4.2/runtime/scripts/`。

模块之间不用 `import`，而是用 `importlib.util.spec_from_file_location` 按文件加载兄弟模块，例如 p10 的 `_load()`、p5p 的 `load_sibling()`、各模块的 `_load_paths()`。**改文件名会影响所有加载方。**

## 1. 调用链

```
WorkBuddy → p10_skill_entry.main
  plan    → create_job → upload(priceradar_upload_input) → add_batch → job.json + batch_checkpoint.json
  run     → cmd_run → collect_one → p5p.run_batch(1 SKU, segment) → p5p.p5f_collect (subprocess: p5f CLI)
               p5f.run_collect_all → p5_bsk_runtime.{start_session, establish_control, open_search,
                   collect_one_page_bsk, turn_to_next_page} / priceradar_page_jump.jump_to_page (resume)
               → p5f._finalize (checkpoint/coverage/all_candidates/card_occurrences, perf.json via priceradar_perf)
            → p5p.assess_run + screen_sku (p5n.screen) → accept_run_result / run_pointer.promotion_check
            → make_report → p10_band_report (load_wide → apply_sku_match → in_band → HTML/XLSX/CSV/JSON)
            → priceradar_perf.write_batch_summary / write_job_summary
  resume  → cmd_resume → run_recovery.inspect/adopt (被杀进程) → recovery_decisions(run_pointer.decide)
            → verify_active_for_resume → snapshot_before_resume → collect_one (p5f --resume)
  takeover→ takeover_preview(run_pointer.preview) / run_pointer.execute (journal + backup)
  status  → describe ; report → make_report
```

## 2. 关键模块

### 2.1 `scripts/p10_skill_entry.py`：WorkBuddy 入口

- **职责：**
  - 命令分发；
  - 加锁：`run_lock` 防止同一任务并发运行，`collector_guard` 和 `.collector.lock` 防止并行控制浏览器；
  - 全局访问闸门：`gate`、`set_gate`、`access_gate.json`；
  - 输出 `PRICERADAR_RESULT=` 行。
- **命令：** `preflight`、`plan`、`run`、`resume`、`takeover`、`undefer`、`next`、`defer`、`status`、`report`、`replay`、`diagnose`（`main()`，第 1036 行起）。
- **常量：**

  | 常量 | 值 |
  |---|---|
  | `MAX_BATCH` | 5 |
  | `MAX_PAGES` | 60 |
  | `SEGMENT_PAGES` | 4 |
  | `SEGMENT_SECONDS` | 330 |
  | `SEARCH_TIMEOUT_S` | 900 |
  | `JOB_ID_RE` | `^\d{8}T\d{6}Z_[0-9a-f]{8}(?:_\d+)?$` |

- **主要函数：**

  | 函数 | 作用 |
  |---|---|
  | `create_job(excel, root, mode, skus, sheet, scan_profile, nav_strategy)` | 建立任务；`job["scan_profile"]` 和 `job["nav_strategy"]` 在 p5 存入 |
  | `describe(jd)` | 返回 `settings`、各 SKU 状态、`recovery`、`latest` 报告路径（p5 中路径经过 localize） |
  | `collect_one(jd, browser, nav_strategy)` | 一次只处理一个 SKU 的一个分段 |
  | `pause_reason`、`recovery_decisions` | 恢复决策 |
  | `verify_active_for_resume`、`snapshot_before_resume` | R1 的恢复前核验与备份 |
  | `takeover_preview`、`cmd_takeover`、`cmd_undefer`、`cmd_defer`、`cmd_next` | 接管与批次管理 |
  | `cmd_diagnose` | 写诊断文件到 `artifacts/workbuddy_jobs/_diagnostics/` |

- **退出码：** `next_step` 为 `ASK_USER_*` 时返回 `EXIT_HUMAN`。
- **输入：** Excel 路径和命令参数。**输出：** job 目录与 `PRICERADAR_RESULT` JSON（含 `next_step`、`recovery`、`settings`、`latest`、`summary`）。
- **容易牵连：** `SKILL.md` 里的命令和 `next_step` 语义、p5 补丁中的 `compat_check.py`（调用 describe）、`p5_page_jump_test` 和 `p5_runtime_paths_test`。

### 2.2 `scripts/p5p_fast_price_batch.py`：批次调度与 SKU 评估

- **状态常量：** `NOT_RUN`、`COMPLETE`、`PARTIAL`、`STOPPED_ACCESS`、`FAILED`；`SEGMENT_LIMIT`、`SEGMENT_RESUME_TOO_DEEP`；`SEGMENT_HARD_MARGIN_S = 150`；`OVERLAP_RISK = 0.3`；`RESUME_GAP_HOURS = 12`。
- **主要函数：**

  | 函数 | 作用 |
  |---|---|
  | `build_targets` | 从 AFH 构建目标（命令行用法） |
  | `p5f_collect` | 以子进程启动 p5f，传入 `--max-pages`、超时、`--scan-profile`、`--nav-strategy`、`--resume`、owner tag |
  | `assess_run` | 读 p5f run，得出状态、页数、`total_pages_hint`（p5：取最新的提示）、重叠风险、`resume_risk` |
  | `screen_sku` | 调用 p5n |
  | `write_sku_match_audit` | 写每个 SKU 的匹配审计 |
  | `resume_action` | 决定续采方式 |
  | `accept_run_result`、`run_attempt`、`promotion_verifier` | R2 的结果接收与晋升 |
  | `run_batch` | 批次主循环 |
  | `write_batch_reports` | 批次宽报告 |
  | `coverage_text`、`display_status` | 覆盖说明与状态显示 |

- **审核档：** `TIER_ORDER` A、B、A2、C、D；`packaging_hint` 只用于排序。

### 2.3 `scripts/p5f_collect_all_links.py`：单 SKU 全量采集器（子进程）

- **函数：**
  - `run_collect_all`（第 716 行）：主流程，含 BSK 后端、resume、跳页接入；
  - `classify_completeness`：COMPLETE 只在拿到末页证据（NEXT_DISABLED）时成立；
  - `build_deduped_candidates`、`card_price_capture_stats`、`_finalize`；
  - `CollectLock`：run 目录内的 `collect.lock`；
  - `run_offline_self_checks`。
- **run 目录：** `artifacts/collect_all_runs/<UTC>_collect_<6hex>/`，包含：
  - `checkpoint.json`：`status`、`stop_reason`、`integrity`、`pages_completed`、`next_page_to_collect`、`owner_tag`、`resume_segments[]`（含 `nav_strategy`）、`query`、`expected_model`、`max_pages`、`session_id`；
  - `pages/page_NNN.json`：`rows`、`card_occurrences`、`pager`、`page_load_coverage`、`load_status`、`id_fingerprint`、`restriction`、`state_read_*`、`scroll_*` 等；
  - `page_turn_NNN.json`、`resume_turn_NNN.json`、`resume_jump_NNN.json`；
  - `coverage.json`、`pages_summary.json`；
  - `all_candidates.*`、`card_occurrences.*`、`occurrences.*`、`no_sku_ad_tiles.json`；
  - `perf.json`；
  - `bsk_*.json`（prereq、browser_selection、session_start/stop、open_search、control_failure）；
  - `report.html`、`shots/`。
- **默认后端：** Playwright（`browser_profiles/jd_persistent`），正式链路由 p5p 传入 `--backend bsk`。

### 2.4 `scripts/p5_bsk_runtime.py`：BrowserSkill 封装（约 3900 行）

- `BskClient`：调用 `bsk.exe --json …`。`RecordingClient` 在它外面计数，给 perf 用。
- **连接与会话：** `check_prereqs`、`pick_browser`、`start_session`、`establish_control`、`cooperate_wait`、`stop_session_verified`。
- **协作：** `cooperate_sync`、`run_page_action`（带 context 的动作）、`eval_json`、`observe_page`、`is_sync_required_error`、`_effect_state`。
- **读取：** `read_search_state`（strict evaluate，`--depends-on`，加有限 resync）、`pager_from_state`、`cards_to_rows`、`card_price_fields`、`merge_card_occurrences`、`risk_tip_from_state`。
- **页面：** `open_search`、`recover_navigation`、`classify_task_url`、`classify_page_interference`（区分促销弹窗和验证页）、`wait_grid_and_page`。
- **滚动：** `collect_one_page_bsk`（p4 与 fast 两种模式；`fast_grid_checks`、`grid_fingerprint`）、`scroll_to_target`。
- **翻页：** `click_next_page`、`turn_to_next_page`。
- **失败：** `classify_bsk_failure`、`fast_error_evidence`。
- **改动风险：** 这是所有实机行为的核心。任何改动都会影响 p1～p5 全部 BSK 测试，以及 `p5_scan_profile_test` 的 JdSim。

### 2.5 `scripts/priceradar_page_jump.py`：P5-2 跳页（page-jump-v2）

- `jump_to_page(rt, client, session_id, *, query, from_page, target_page, expected_sort, max_pages_safety, wait_s, …)`，由 `_Jump` 类实现状态机：

  ```
  SETTLE-0 → PRECHECK → SETTLE-1 → FILL → VERIFY → SUBMIT → ARRIVAL → CONFIRM
  ```

- **结果：** `ARRIVED`、`ALREADY_AT_TARGET`、`FALLBACK_WALK`、`STOP`（附 reason，如 `sort_changed`、`grid_unsettled`）。
- **常量：** `DEFAULT_SORT = ("综合",)`；`SETTLE_WINDOW_MS` 为 10 s。
- **调用方：** p5f 在 resume 时，根据 `nav_strategy` 为 jump 或 jump-only 调用；证据写入 `resume_jump_NNN.json`。

### 2.6 `scripts/priceradar_run_pointer.py`：R1/R2（run-pointer-v1）

- **分类：** `classify(entry)` 返回 `CAT_*`（第 60～67 行）。
- **决策：** `decide(entry, …)` 返回 `D_*`：`START_FRESH`、`CONTINUE_SEGMENT`、`RESUME_ACTIVE_RUN`、`ALREADY_COMPLETE`、`DEFERRED`、`PAGE_BUDGET_REACHED`、`WAIT_USER_CONFIRM`、`FRESH_RETRY_AUTHORIZED`、`CONTINUE_ATTEMPT_RUN`。`decision_matrix()` 给出可读的决策表。
- **指针：** `active_run_id`、`active_run_dir`、`chain`、`history_with_pages`、`has_confirmed_coverage`。
- **核验：** `run_static_check`；`verify_run(run_dir, purpose, collect_root, ck, sku, target, …)` 检查身份（搜索词、SKU、owner、URL 不带 `psort`）和完整性（页面连续、哈希），结果由 `_verdict` 汇总。
- **接管：** `discover`、`preview`、`execute`；`promotion_check`。
- **事务：** `begin_switch`、`end_switch`、`pending_switches`、`recover_switches`；`crash_point(name)` 供测试注入崩溃。
- **状态字段（batch_checkpoint 中的 SKU entry）：**
  - `active_run{run_id, since_utc, source, pages_confirmed, unique_products}`；
  - `attempt_runs[]`、`attempts[]`；
  - `status`、`pages_confirmed`、`total_pages_hint`、`next_page_to_collect`、`p5f_run_id`、`collect{run_dir…}`、`screen{…}`；
  - `deferred{at_utc, reason, status_when_deferred}`；
  - `segments`、`stop_reason`、`reason`、`integrity`、`overlap_risk_pages`。

### 2.7 `scripts/priceradar_run_recovery.py`：p4 接入被杀进程（run-recovery-v1）

- `interruption_signal`、`candidate_runs`、`verify_run`、`inspect`、`adopt`：把被杀采集进程已确认的页面接入为可续采的 PARTIAL。只把 `collect.lock` 改名保留，不删除任何文件。

### 2.8 `scripts/priceradar_perf.py`：P5-0

- `SegmentPerf`、`upsert_segment`、`run_totals`、`sku_perf`、`write_batch_summary`、`write_job_summary`、`recompute_run`、`estimate_page_calls`、`estimate_turn_calls`。

### 2.9 `scripts/priceradar_paths.py`：paths-v1

- `localize(recorded, home=None)`、`is_foreign`、`runtime_root_of`。
- 标记文件为 `PRICERADAR_RUNTIME.json`；`HOME` 是本文件往上两级的目录。

### 2.10 匹配与筛选

- `scripts/priceradar_model_match.py`（model-match-v1）：完整型号边界匹配。
- `scripts/priceradar_sku_exact.py`（sku-exact-v1）：`target_profile`、`classify_product`；常量 `EXACT`、`REVIEW`、`NOT_MATCH`、`PACK_*`。
- `scripts/p5n_card_price_screen.py`（card-screen-v1）：`screen()` 计算 screen_min 和分档；`parse_card_price`、`classify`、`brand_check`。
- `scripts/p10_band_report.py`（band-20-v1）：
  - 区间计算：`band_bounds`、`in_band`；
  - 数据装载与匹配：`load_wide`（p5 只读 Active Run 的候选）、`apply_sku_match`；
  - 报告内容：`item_url`、`pack_flag`、`cover()`（追加 resume_risk 提示）；
  - 运行包版本：`runtime_version()`。

### 2.11 输入

- `scripts/priceradar_upload_input.py`：读取上传的 xlsx（AFH 及其变体、批量模板），`MAX_FILE_BYTES` 10 MB，在前 `HEADER_SEARCH_ROWS = 15` 行里找表头。
- `scripts/priceradar_afh_import.py`：红线列「26年新管控价」、禁售、金额与型号规则。
- `scripts/priceradar_excel_input.py`：批量模板校验。

### 2.12 打包与升级

**Windows：**
- `packaging/windows-v4.2/runtime/tools/install.ps1`、`launch.ps1`：安装，启动 BSK（端口 54100）。
- `packaging/windows-v4.2/skill/`：`SKILL.md` 和 `references/setup.md`、`results.md`。
- `packaging/windows-v4.2/build_patch_p5.py`：参数 `--base <已安装 p4 runtime> [--out] [--allow-dirty]`。
  - 工作区不干净时拒绝构建；
  - `NEW_FILES` 有 11 个；
  - 写入 VERSION、PRICERADAR_RUNTIME.json、MANIFEST.json、patch_manifest，然后生成两个 ZIP、SHA256SUMS 和 build_info。
- `packaging/windows-v4.2/patch_p5/`：
  - `apply_patch.py`：更新模式，以及 `--rollback` 模式；
  - `compat_check.py`：只读兼容检查；
  - `update.ps1.txt`、`rollback.ps1.txt`：构建时加 BOM 和 CRLF；
  - `更新说明.md`、`五SKU正式验收提示词.md`。
- 旧版构建：`scripts/p11_build_delivery.py`（全量 Windows 包）、`scripts/p11_delivery_acceptance.py`。

**macOS：** `packaging/macos-v4.2.3-p4/build_macos_p4.py`、`mac_edits.py`、`overlay/`、`tests/run_offline_suite.sh`；旧版为 `scripts/p13_build_macos.py`。

### 2.13 `SKILL.md`（`packaging/windows-v4.2/skill/SKILL.md`）

- 调用方式：从 `runtime_home.txt` 读取 `$PR`，用 `$PR\.venv\Scripts\python.exe` 运行入口。
- 版本检查：`$PR\VERSION` 必须是 4.2.3-p5。
- 采集设置：Fast 和 Jump 只在用户明确要求时，在 plan 阶段加上。
- 规则：分段语义；RUN_AGAIN 时不加 confirm；恢复码表；takeover 先预览，用户确认后才执行；fresh-retry 只在明确要求时用；defer/undefer。
- 「绝对不做」清单。

## 3. 主要数据文件

| 文件 | 位置 | 关键字段 |
|---|---|---|
| job.json | `artifacts/workbuddy_jobs/<job>/` | `job_id`、`mode`、`excel_name`、`excel_sha256`、`input_copy`、`sheet`、`red_column`、`targets[]`、`excluded[]`、`counts`、`batches`、（p5）`scan_profile`、`nav_strategy` |
| batch_checkpoint.json | `<job>/batches/batchNN/` | `batch_id`、`rules_version`、`mode`、`max_pages`、`stop_reason`、`stop_history[]`、`retry_queue`、`skus[]`（见 2.6） |
| targets_snapshot.json | 同上 | 每个 SKU 的红线、packaging、search_query |
| latest_report.json | 同上 | `html`、`xlsx`、`csv`、`summary`、`evidence`、`review_csv` |
| recovery/switch_journal_<SKU>.json | 同上 | R2 事务记录 |
| pre_resume_runs/ | 同上 | R1 恢复前的快照 |
| perf_summary.json/.csv | 批次目录与任务目录 | P5-0 |
| access_gate.json | `artifacts/workbuddy_jobs/` | `state`（OPEN 或 BLOCKED）、`reason`、`at_utc` |
| runtime_home.txt | `%LOCALAPPDATA%\PriceRadar\` | 运行包路径 |
| PRICERADAR_RUNTIME.json / VERSION / MANIFEST.json | 运行包根目录 | 版本、补丁、来源提交 |

## 4. 修改时的牵连提示

- **改 `screen_min` 或区间：** 影响 p5n、p10、p5p 的排序，`card_price_integration`、`p10` 自检，以及报告的固定提示语。这是业务规则，必须由用户授权。
- **改 entry 字段：** 影响 `run_pointer.chain` 和 `classify`、`p10.load_wide`、`priceradar_perf.sku_perf`、`compat_check.py`、旧任务兼容。
- **改 p5f 的 checkpoint：** 影响 run_pointer 和 run_recovery 的 `verify_run`、`priceradar_perf.recompute_run`，以及 8 个真实 run 副本的测试。
- **加排序或筛选（p6）：** 至少要动 `open_search` 的 URL 和点击、page_jump 的 `expected_sort`、run_pointer 的 `psort` 核验、checkpoint 中新增的排序或筛选字段、resume 时的一致性检查、报告中的口径说明。
