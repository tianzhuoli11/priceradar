# PriceRadar v4.2.3-p5 五 SKU 正式验收提示词

使用前：
1. 运行包已用「更新到v4.2.3-p5.cmd」升级，窗口最后显示「更新完成：现在是 4.2.3-p5」。
2. WorkBuddy 中已删除旧 PriceRadar 技能，导入了 `priceradar-workbuddy-skill-v4.2.3-p5-windows.zip`。
3. BrowserSkill 已启动并连接；Chrome 中京东已登录，搜索正常，没有验证页。
4. 在 WorkBuddy 对话中上传 AFH 红线 Excel，再把下面整段复制发送。

---

请用 PriceRadar 按我刚上传的 AFH 表格新建一个价格巡检任务，做 v4.2.3-p5 正式验收。

一、任务范围
- 只查这 5 个 SKU：B913A1S、B913A、B913AC、BJ02A1C、BJ00AB（建立任务时用 `--skus B913A1S,B913A,B913AC,BJ02A1C,BJ00AB`）。
- 红线价和箱规一律以我上传的表格为准，不要使用历史任务、历史报告或你记忆中的数字。建立任务后，把表格读出的每个 SKU 红线告诉我；如果与我印象中的数值（B913A1S 89、B913A 127、B913AC 100、BJ02A1C 118、BJ00AB 108）不同，只需指出差异，仍以表格为准。
- 这是一个全新任务，不要恢复或接管任何历史任务和历史采集。

二、采集设置
- 本次明确启用快速扫描和分页跳转：建立任务时加 `--scan-profile fast --nav-strategy jump`。之后的 run / resume 不要再加这两个参数。
- 建立任务后告诉我结果里的 `settings`，确认是 `scan_profile: fast`、`nav_strategy: jump`。
- 不要使用 `jump-only`。

三、执行规则
- 先执行 `PR preflight`，通过后问我确认京东正常；我回复确认后才可以加 `--confirm-jd-ok` 开始。
- 严格串行：一次只执行一条命令，等它结束再执行下一条。每段最多 4 页、约 330 秒、最长 480 秒，这些由程序控制，不要自己改参数。
- 返回 `RUN_AGAIN` 时，简短报告当前 SKU 和已确认页数，然后继续执行 `PR run --job <job_id>`（不加 `--confirm-jd-ok`），直到 5 个 SKU 都处理完。
- 遇到京东安全验证、滑块、登录、风控、持续倒计时或任何 `ASK_USER_THEN_RESUME`：立即停止，执行 `PR report --job <job_id>` 交付阶段报告，告诉我暂停原因，然后等我处理。我说「恢复本次巡检」并确认京东正常后，才执行 `PR resume --job <job_id> --confirm-jd-ok`。
- 遇到 `ASK_USER_DECIDE_RECOVERY`：照技能说明列出选项等我决定，不要替我选择历史采集，不要加 `--execute`、`--fresh-retry` 或 `--accept-fewer-pages`。
- 不要自动从第 1 页重采，不要处理验证码，不要刷新绕过，不要关闭我的 Chrome 或 BrowserSkill。

四、每次恢复后请核对
- `recovery` 里该 SKU 的 `code` 应为 `RESUME_ACTIVE_RUN`（复用原采集，从断点页继续），已确认的页面不重采。把 `message_zh` 原样告诉我。

五、全部完成后交付
1. `report_html`（网页看板）、`report_xlsx`（Excel）、`report_csv`、`report_review_csv`（待人工确认）的完整路径。
2. 每个 SKU：确认页数 / 总页数、商品数、区间候选数、待人工确认数，以及覆盖说明里的「提示」和「覆盖风险」原文。
3. 各 SKU 的 SKU 精确匹配审计文件（报告文件夹里的 `sku_match_audit_<SKU>.csv`）路径。
4. 性能统计：批次目录里的 `perf_summary.json` 和 `perf_summary.csv` 路径，以及任务目录里的 `perf_summary.json` 路径。
5. 过程记录：共执行了几次 run / resume，哪些地方暂停过、原因是什么、恢复后从第几页继续。
6. 固定提示语：本报告为京东搜索卡片价格初筛结果，仅显示低于红线 20 元以内的候选。商品实际品牌、型号、购买规格、箱规、优惠条件及到手价需人工核验。
