# 第三阶段 ②：5 个 SKU 批量巡检

**前提**：单 SKU 实测（B913A1S）已完整覆盖，并已把实测记录发给发包方确认。BrowserSkill 窗口开着，Chrome 扩展已连接，你本人确认京东搜索正常。在 WorkBuddy 新建任务，工作空间选 `PriceRadarWork`，上传 AFH 红线 Excel。

**怎么用**：上传 Excel 后，把下面文字粘贴给 WorkBuddy。5 个 SKU 可能需要较长时间（每个 SKU 会分成若干段、每段几分钟），期间可以去做别的事，但不要关 BrowserSkill 窗口、不要动自动打开的 Chrome 窗口、不要合上电脑。如果中途 WorkBuddy 停了，直接说「继续上次巡检」。

---- 复制开始 ----

请用 priceradar 技能，按我刚上传的这个 Excel 帮我查京东有没有破价。这一批查表里的前 5 个 SKU（如果我在下面写了 SKU，就只查我写的这几个，最多 5 个）：

（可选）SKU：

要求：

- 按技能流程执行：`PR diagnose` → `PR plan --excel '<我上传的表格>'`（我写了 SKU 就加 `--skus`）→ 告诉我本批是哪 5 个 SKU 和它们的红线价 → `PR preflight` → 问我京东是否正常，我确认后才开始。
- 严格按 next_step 表循环 `PR run`，每个 SKU 串行、一段一段地采；每次 run 后用一句话告诉我进度（哪个 SKU、已确认页数 / 下一页）。不要修改任何参数，不要自己翻页或改京东链接。
- 任何暂停都停下来按技能告诉我原因；`SEGMENT_RESUME_TOO_DEEP` 按已知限制 `defer`，如实告诉我。
- 结束后交付报告（HTML / Excel / CSV / 待核验 CSV），用 `open` 打开 HTML，并按技能的固定说法总结：每个 SKU 的覆盖状态、候选数、待人工确认数；没有完整覆盖的 SKU 要逐个点名，不能说成「没有破价」。

完成后另外给我一份「批量记录」：job_id；每个 SKU 的最终状态、确认页数 / 总页数、商品链接数、候选数、待人工确认数、规格待核验数、用了几次 run；总用时；出现过的暂停、权限弹窗、命令中止、`FILE_POLICY_BLOCKED`（附原始信息）；最后 `PR status --job <job_id>` 的完整 `PRICERADAR_RESULT=` 行。

---- 复制结束 ----

## 之后的批次

表格超过 5 个 SKU 时，本批完成后对 WorkBuddy 说「继续下一批」。每一批开始前 WorkBuddy 都会再问一次京东是否正常。
