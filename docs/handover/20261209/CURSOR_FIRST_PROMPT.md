# 给新 Cursor Agent 的首次提示词

> 使用方法：在 Cursor 中打开文件夹 `C:\Users\tianz\Desktop\love\jasmineskill\priceradar`，新建一个 Agent 聊天，把横线以下全部内容发送过去。

---

你将接手 PriceRadar 项目的开发执行。之前的开发者是 Claude，它已经离开。规划、审查和提示词由 ChatGPT 负责；实机操作和正式环境的修改只由用户授权。

**本轮只做阅读和只读核查，不修改任何文件，不提交，不访问京东，不启动 BrowserSkill 会话。**

## 一、先阅读（按顺序）

1. `docs/handover/20261209/PRICERADAR_CURRENT_STATE.md`
2. `docs/handover/20261209/PRICERADAR_MASTER_HANDOVER.md`（全文）
3. `docs/handover/20261209/PRICERADAR_CODE_MAP.md`
4. `docs/handover/20261209/PRICERADAR_RUNBOOK.md`
5. `docs/handover/20261209/PRICERADAR_TEST_EVIDENCE.md`
6. `docs/handover/20261209/PRICERADAR_P6_ROADMAP.md`
7. `packaging/windows-v4.2/skill/SKILL.md`
8. 源码，按顺序：
   1. `scripts/p10_skill_entry.py`
   2. `scripts/p5p_fast_price_batch.py`
   3. `scripts/priceradar_run_pointer.py`
   4. `scripts/p5f_collect_all_links.py` 中的 `run_collect_all`
   5. `scripts/p5_bsk_runtime.py` 中的 `read_search_state`、`collect_one_page_bsk`、`turn_to_next_page`
   6. `scripts/priceradar_page_jump.py`
   7. `scripts/p10_band_report.py`
   8. `scripts/priceradar_sku_exact.py`
   9. `scripts/p5n_card_price_screen.py` 中的 `screen`

## 二、只读核查（报告每一项的实际输出）

1. `git rev-parse HEAD` 应为 `c9049279f991905afe1e374358123624e52da6e2`；`git tag -n1` 中有 `v4.2.3-p5`；`git status --short` 只有未跟踪的 `delivery/priceradar-v4.2.3-p5-windows-patch/` 和 `docs/handover/`；`git rev-list --left-right --count main...origin/main` 应为 `1 0`。
2. `.venv\Scripts\python.exe --version` 应为 3.12.4。
3. 正式 Runtime **只读**：
   - `%LOCALAPPDATA%\PriceRadar\runtime_home.txt` 指向的目录中，`VERSION` 应为 4.2.3-p4；
   - 用 RUNBOOK 第 1 节的命令计算摘要，应为 `2299 13e729ee37baf633`。
   - 如果不一致，说明用户可能已经安装了 p5，请如实报告，不要做任何处理。
4. `bsk --version` 和 `bsk --json status`：只读，不启动会话。
5. 按 RUNBOOK 第 3 节在一个**新的**沙箱目录（如 `C:\PRH2`）运行离线回归，`p5_scan_profile_test.py` 在仓库内运行。工具超时设为 15 分钟，或者放到后台并在完成时汇报，不要无限等待。期望全部通过（scan_profile 在仓库内 204/204）。
6. 对照交接文档，指出你发现的不一致、过时或可疑的地方。

## 三、项目硬约束（始终有效）

- **不修改正式 Runtime**：`C:\PR423\**`、`runtime_home.txt`。不对正式任务 `20261203T125453Z_ff8bc81a` / `20261202T135421Z_ff8bc81a` 执行 run、resume、takeover、undefer、defer。
- **不删除** `C:\PR5R`、`C:\PR5L`、`C:\PR5U`、`C:\PR5V` 和任何 artifacts 或证据目录。部分测试依赖 C:\PR5R。
- **不访问京东、不启动 BSK 会话**，除非提示词明确授权，并且用户亲自确认京东正常。
- **浏览器操作：**
  - 不使用 `--unverified`，不关闭 strict 协作，不修改页面，不注入脚本，不猜 URL 参数，不调用未经验证的接口；
  - 不自动处理验证码、滑块或登录；
  - 不并行控制浏览器；结果无法确认的动作（如 Enter）不重复提交。
- **采集与恢复：** 不自动 fresh-retry，不覆盖 Active Run，不替用户选择历史 run。
- **业务规则不改：**
  - 红线只从上传的 Excel 读取；
  - `screen_min = min(主价, 灰价)`；
  - 区间为 `[max(0, 红线-20), 红线)`；
  - 只有 sku-exact-v1 的 EXACT_MATCH 且包装可比才上看板。
- **R3 倒计时冻结：** 被动读取不得接入采集链。
- **Git：** 不 push，不 force push，不改远程；提交需要明确授权；开发 p6 前先建分支（授权后：`git switch -c p6/price-first v4.2.3-p5`）。
- **不擅自扩大范围**，不自行进入下一阶段。

## 四、协作约定

- 每轮按 ChatGPT 的提示词执行。完成后提交报告，内容包括：
  - 实际改动的文件与 `git diff --stat`；
  - 运行过的测试命令和**原始结果数字**；
  - 正式 Runtime 摘要的前后对比；
  - 证据路径；
  - 未完成项；
  - 需要用户决定的问题。
- 区分「已完成、离线验证、实机验证、部分验证、未验证」，**不要把计划或模拟结果写成已完成**。
- 回答和报告用中文；代码标识符、命令和路径保持原样。

## 五、本轮交付

用中文提交一份「接手核查报告」：上面第二节每一项的实际结果，加上你对交接文档的疑问清单。然后停止，等待下一个提示词。
