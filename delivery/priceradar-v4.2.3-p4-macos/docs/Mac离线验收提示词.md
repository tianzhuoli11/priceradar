# 第二阶段：Mac 上的 WorkBuddy 离线验收（不访问京东）

**什么时候用**：在 Mac 上完成《安装说明》第 1～6 步之后（已安装、已导入技能、已在 WorkBuddy 新建任务并把 `PriceRadarWork` 选为工作空间）。BrowserSkill 开不开都可以。

**怎么用**：在这个新任务里，把下面「复制开始」到「复制结束」之间的全部文字粘贴给 WorkBuddy，发送。全程约 20～30 分钟。WorkBuddy 每次问你要不要允许某个操作时，**先截图，再点允许**（截图很重要，用来判断 WorkBuddy 的权限行为）。最后把 WorkBuddy 给出的验收表格截图（或复制文字）发给发包方。

---- 复制开始 ----

请用 priceradar 技能为这台 Mac 做一次**离线验收**。严格遵守：

- 全程**不访问京东**：不要执行 `run`、`resume`、`preflight`，不要带 `--confirm-jd-ok`，不要打开 jd.com，不要启动或操作 BrowserSkill 浏览器窗口。
- 每条命令都使用技能里规定的完整调用行（含 `export PRICERADAR_DATA_DIR=…` 和 `python -B`），不要改写成别的写法，不要加 sudo，不要修改任何系统或 WorkBuddy 设置。
- 某一步失败时**不要自行修复或绕过**，记下原始输出，继续后面的步骤，最后一起汇报。
- 每一步都记录：命令、退出码、`PRICERADAR_RESULT=` 行里的关键字段；如果 WorkBuddy 弹出过权限确认，记下弹窗内容和你点的选项。

步骤：

1. `PR version`：记录 version、platform、data.data_dir、data.cwd、data.cwd_is_data_dir_or_inside、segment（pages / seconds / hard_timeout_s）。
2. 环境检查：执行技能说明里的环境检查（`priceradar_tools.py doctor`）。记录「一、基本运行」每一项是否通过；「二、京东实时搜索」只记录，不处理。
3. `PR diagnose`：记录 diagnosis（期望 `ALL_OK`）、failed_ops、file_io.write_mode、real_gate、environment.cwd、environment.workbuddy_env_keys，以及 ops 里每一项的 op / ok / raw（如有）。
4. 旧版 Mac 报错回归（逐条执行，每条单独一个命令，不要合并）：
   - `PR selftest --only mac_fileops_test`
   - `PR selftest --only segment_recovery_test`
   - `PR selftest --only sku_exact_match_test`
   - `PR selftest --only bsk_cooperation_sync_test`
   - `PR selftest --only bsk_observation_stale_test`
   - `PR selftest --only bsk_promo_modal_test`

   每条记录 all_passed，以及 results 里的 summary（形如 `MAC_FILEOPS_TEST n/m`，n 应等于 m）；不通过时记录失败项名称和 detail 的前 300 字。注意：mac_fileops_test 里「B0 … PR_P4_SCRIPTS_DIR 未设置，跳过」属正常。
5. 命令时长探测：`PR timing-probe --seconds 520`（大约 9 分钟，期间每 5 秒输出一行）。
   - 正常结束：记录 verdict（期望 `SEGMENT_BUDGET_OK`）和 probe.elapsed_s。
   - 如果这条命令被 WorkBuddy 中止或超时（没有拿到 `PRICERADAR_RESULT=` 行）：**不要重试**，接着执行 `PR timing-probe --report`，记录 verdict 和 probe.elapsed_s。
6. 离线流程（使用安装包自带的示例表，不采集）：
   - 示例表路径：`<runtime_home.txt 里的程序路径>/samples/示例-商品红线监控.xlsx`。
   - `PR plan --excel '<示例表路径>'`：记录 job_id、本批 SKU、next_step。
   - `PR status --job <job_id>`：记录 next_step。
   - `PR report --job <job_id>`：记录 report_html / report_xlsx / report_csv 路径，然后用 `open` 打开 report_html。确认看板是深色、顶部 3 个数字，所有 SKU 显示「未采集」。
   - 这是示例任务，**不要采集**，验收结束后也不用删除。
7. 汇总：用一张表列出第 1～6 步，每步一行（步骤 / 结果 / 关键数值 / 是否通过），再单独列出：
   - 出现过的所有权限确认弹窗（内容、选项）；
   - 任何 `FILE_POLICY_BLOCKED`、`FIX_DATA_DIR`、`DEGRADED_JOURNAL`、`COMMAND_LIMIT_TOO_SHORT` 及其原始信息；
   - 你认为需要发包方处理的问题。

   最后一行写：「离线验收结论：通过 / 不通过（原因）。本次没有访问京东。」

---- 复制结束 ----

## 发包方怎么判断

| 结果 | 说明 | 状态标记 |
| --- | --- | --- |
| 第 2 步「基本运行」全部通过 | Runtime 在这台 Mac 上安装正确 | `MAC_INSTALL_VERIFIED` |
| 第 3 步 `ALL_OK`、第 4 步 6 条全部通过、第 6 步报告正常 | 在 WorkBuddy 内文件操作正常，旧版 rename / EEXIST 问题不再出现 | `MAC_WORKBUDDY_VERIFIED`（还需第 5 步） |
| 第 5 步 `SEGMENT_BUDGET_OK` | 4 页 / 330 秒 / 硬上限 480 秒的分段预算适用于这台 Mac 的 WorkBuddy | 同上 |
| 第 3 步 `DEGRADED_JOURNAL` | WorkBuddy 拒绝改名但允许原地写：程序能用兼容写法工作；先检查工作空间是否选了 PriceRadarWork | 暂不标记，先排查 |
| 第 3 步 `FAILURES` / 任何 `FILE_POLICY_BLOCKED` | 文件操作仍被拦截 | 不能进入第三阶段，见《安装失败诊断与回滚》 |
| 第 5 步 `COMMAND_LIMIT_TOO_SHORT` | WorkBuddy 单条命令时限短于 510 秒 | 不能进入第三阶段；分段参数需另行评估（本轮不改） |
