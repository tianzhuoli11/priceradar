# 第三阶段 ①：单 SKU 京东实测（B913A1S）

**前提（缺一不可）**：

1. 第二阶段离线验收已通过：`diagnose` 为 `ALL_OK`，6 条 selftest 全部通过，`timing-probe` 为 `SEGMENT_BUDGET_OK`。
2. 已双击「启动BrowserSkill.command」，窗口保持打开；Chrome 扩展显示已连接。
3. 你本人已在 Chrome 中打开京东，**能正常搜索**，没有登录页、验证码或“访问受限”。
4. 在 WorkBuddy 里新建任务，工作空间选 `PriceRadarWork`；上传 AFH 红线 Excel。

**怎么用**：上传 Excel 后，把下面文字粘贴给 WorkBuddy。WorkBuddy 问「京东是否正常」时，由**你本人**看过 Chrome 再回答。采集期间不要动那个自动打开的 Chrome 窗口，不要合上电脑。

---- 复制开始 ----

请用 priceradar 技能，按我刚上传的这个 Excel，**只查 B913A1S 这一个 SKU**，看看京东有没有破价。这是这台 Mac 第一次实测，请额外遵守：

- 按技能流程执行：先 `PR diagnose`，再 `PR plan --excel '<我上传的表格>' --skus B913A1S`，然后 `PR preflight`。preflight 不通过就停下告诉我原因，不要尝试修复浏览器。
- 开始采集前必须先问我「京东现在是否能正常搜索」，得到我的明确确认后才执行带 `--confirm-jd-ok` 的 `run`。
- 采集循环严格按技能的 next_step 表执行；每次 `PR run` 后用一句话告诉我：已确认页数、下一页、本次用时。**不要修改页数上限、分段大小或任何参数，不要自己翻页或改京东链接。**
- 遇到暂停（验证码、登录、访问受限、浏览器问题、文件写入被拦截）立即停下，按技能说明告诉我原因和下一步，不要自动重试。
- 遇到 `SEGMENT_RESUME_TOO_DEEP`：这是已知限制，按技能执行 `defer` 并如实告诉我，不要设法绕过。
- 完成（或暂停）后交付报告：HTML、Excel、CSV 路径，并用 `open` 打开 HTML。

完成后另外给我一份「实测记录」，逐项列出：

1. `PR version` 的 version 和 data.data_dir；`PR diagnose` 的 diagnosis。
2. job_id；每一次 `PR run` 的：开始时间、用时（秒）、返回的 next_step、segment_progress（已确认页数 / 下一页）。
3. B913A1S 的最终状态（完整覆盖 / 分段采集中 / 暂停 / 未采集）、确认页数 / 总页数、查询商品链接数、破价候选数、待人工确认数、规格待核验数。
4. 是否出现过：WorkBuddy 权限确认弹窗、命令被中止（没有 `PRICERADAR_RESULT=` 行）、`FILE_POLICY_BLOCKED`、任何暂停原因；有的话贴原始信息。
5. `PR status --job <job_id>` 的完整 `PRICERADAR_RESULT=` 行。

最后一行写：「单 SKU 实测结论：完整覆盖 / 未完整覆盖（原因）。」

---- 复制结束 ----

## 发包方怎么判断

- B913A1S「完整覆盖」、报告三件套齐全、每次 run 都拿到 `PRICERADAR_RESULT=` 行、没有文件拦截 → 可以进行 5 SKU 批量。
- 单 SKU 实测成功后才能标记 `MAC_JD_VERIFIED`（单 SKU）；5 SKU 批量成功后再标记批量。
- 结果里的「破价候选」只是搜索卡片价格落在 `红线−20 ≤ 价格 < 红线` 的候选，需要人工核对，不是已确认的破价。
