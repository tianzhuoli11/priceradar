# PriceRadar v4.2.2 macOS 修复与验收报告

**问题**：Mac M2（BrowserSkill CLI v0.5.0）首次真实查询 B913A1S。Excel、红线 ¥89、daemon、Chrome 扩展、session 均正常，但打开京东搜索页的 `navigate` 被 BrowserSkill 拒绝：`permission_denied` / `cooperation_sync_required`，“The initial task tab changed; synchronize before acting”。程序没有停下，继续滚动空白页，最后 0 个商品、0 页确认、exit_code=1，并误报“卡位质量门禁失败”，批次 PARTIAL / 已暂停。

**结论**：已修复。Windows 开发环境离线验证全部通过，补丁在 WSL（真实 POSIX 内核）实测通过；**Mac 实机尚未验证**（需要用户确认京东正常后，用 B913A1S 正式搜索一次作为现场验收）。

## 一、原因

1. **BrowserSkill 协作协议（0.5.x / 扩展协议 1.9）**。已核对官方 `cli-v0.5.0` / `ext-v0.5.0` 源码：不带控制凭证的 `navigate` 只允许作为“初始任务页的首次导航”，条件是任务页仍是 `about:blank`、没有人工保持、导航代次和所属窗口都没变（`controller.ts` 的 `bootstrap()`）。任一条件不满足，就返回本次看到的拒绝（`effect_state: none` 表示没有发出）。官方要求的处理是：`cooperate wait` → `cooperate sync` → 用返回的 `context_id`（导航这类无 DOM 目标的动作还要带 `observation_id`）再操作。v4.2.1 的 `open_search()` 发出的导航不带凭证，被拒后也没有任何同步处理。
2. **程序缺陷**：`p5f` 没有检查 `open_search()` 的 `ok`。导航失败后照常进入商品采集循环（等待卡片、滚动、读取）。
3. **误报卡位**：`p5p` 的卡位门禁在“0 页”时也判为失败（`ok = bool(pages) and …`），于是把导航失败说成了卡位膨胀。

这次 Mac 上初始任务页具体是哪一项变了（已有页面、人工操作、代次或窗口），只有完整的 `bsk_open_search.json` 能说明，当前无法确定。v4.2.2 会在导航前后保存任务页地址以及 wait / sync 的原始回复，下次能直接看出来。补充：如果只是 Chrome 新标签页（`chrome://newtab/`），BrowserSkill 自己会放行，不会报这个错。

## 二、修复

| 文件 | 函数 | 改动 |
| --- | --- | --- |
| `scripts/p5_bsk_runtime.py` | 新增 `classify_bsk_failure` | 按真实字段（`code`、`data.reason`、`data.effect_state`、`message`、`hint`、`recovery`）把 BSK 错误分类：协作同步、用户停止（`user_aborted`）、会话结束（`user_moved_tab`）、页面加载失败、权限拒绝、超时 |
| | 新增 `cooperate_wait` / `establish_control` | `cooperate wait --timeout-ms 10000` → `cooperate sync --policy strict`，**最多 2 轮**。用户仍在操作（`human` / `held` / `yielding`）、任务被停止、会话结束时立即停止，不抢控制权 |
| | 新增 `task_tab_info` / `classify_task_url` | 用只读的 `tab list --scope agent` 判断任务页现在在哪：目标搜索页 / 空白页 / 京东重定向 / 其他页面 |
| | 新增 `recover_navigation` | 已在目标搜索页（或已被京东重定向）→ 不再导航；空白页，且首次拒绝证明没有发出（`effect_state=none`）→ 带本次 `--context` + `--observation` **只导航一次**；结果不确定（`unknown` / 超时）→ 停止，不重放；用户已在该页操作过 → 不覆盖 |
| | `open_search` | 先只读核对任务页，再走官方首次导航（Windows 原路径不变）；被拒或超时时调用上述恢复；失败时返回 `ok=false` 和明确的 `stop_reason`，并保存完整证据 |
| `scripts/p5f_collect_all_links.py` | `run_collect_all` | `open_search` 失败 → **不进入采集循环、0 次滚动**。写 `bsk_control_failure.json`（原始错误、session、浏览器、恢复过程），断点为 PAUSED。登录协助后的重新导航也改走同一条安全路径 |
| | `classify_completeness` / `_finalize` | BSK 停止记为 `browserskill_control:*` 和 PAUSED，不算商品为空、末页或京东风控 |
| `scripts/p5p_fast_price_batch.py` | `assess_run` | BSK 控制失败 → 该 SKU 停止并停止整个批次，原因写明 BrowserSkill 和具体代码 |
| | `run_batch` | 0 张卡片时不跑卡位 / 提取率门禁，如实写“未采集到任何商品卡片”，不再误报卡位异常 |
| `scripts/p10_band_report.py` | `stop_text` | BrowserSkill 停止显示专门的暂停说明（只改暂停提示文字，看板结构与样式不变） |
| `scripts/p10_skill_entry.py` | `describe` | 给 WorkBuddy 的 JSON 增加 `pause_detail`（原始停止原因） |

停止原因代码：`BSK_COOPERATION_SYNC_FAILED`、`BSK_HUMAN_CONTROL`、`BSK_SESSION_ENDED`、`BSK_TASK_TAB_CHANGED`、`BSK_NAVIGATION_UNCERTAIN`、`BSK_PAGE_LOAD_FAILED`、`BSK_PERMISSION_DENIED`、`BSK_NAVIGATION_FAILED`。京东登录 / 验证 / 风控仍按原来的 `LOGIN_REQUIRED` / `SEARCH_RESTRICTED` 处理。

没有使用 `--unverified`，没有关闭协作保护，没有改扩展设置，也没有在循环里自动重试。

未改动：价格筛选（红线下 20 元、Decimal）、Excel 输入格式、每批最多 5 SKU、翻页与采集逻辑、WorkBuddy 技能文本（沿用 v4.2.0 技能包，不需要重新导入）、看板模板与样式。

## 三、验收

| 范围 | 环境 | 结果 |
| --- | --- | --- |
| 协作同步回归 `scripts/fixtures/bsk_cooperation_sync_test.py` | Windows，模拟 BSK（拒绝 JSON 为扩展源码中的原格式） | **33 / 33**：正常导航；识别 sync_required；wait+sync 后重新取得控制权；已在目标页不重复导航；同步后补发一次导航（带 context/observation）；同步失败 / 超时 / 无 context 安全停止；用户操作 / 停止任务 / 移动标签页时停止；结果不确定不重放；**导航失败后进入采集循环 0 次、滚动 0 次**；证据完整；p5p 批次停止且不报卡位 / 访问限制；WorkBuddy 文字与看板暂停说明正确；0 卡片运行不误报卡位 |
| 同一组测试跑 v4.2.1 代码（对照） | 同上 | 0 / 22 通过（复现了“导航失败后仍进入采集循环”） |
| p5f 离线自检（含原有 BSK 翻页恢复、风控、页面完整性、去重、可见性检查） | Windows，临时目录 | 通过 |
| p5p 批次自检（含原卡位膨胀门禁） / p10 看板自检（20 元边界） | Windows | 通过 / 通过 |
| 本机 BSK CLI 0.4.1 参数解析：`cooperate wait --timeout-ms`、`tab list --scope agent` | Windows，未连接 daemon，没有导航 | 参数被接受；错误 JSON 格式与分类器一致 |
| macOS 完整包验收 `p13_macos_acceptance.py --version 4.2.2` | Windows + Git Bash 模拟 macOS 命令 | **79 / 79**（原 78 项 + 新增“协作同步代码在包内”） |
| 补丁实测 `macos_patch_posix_test.py`（4.2.1 → 4.2.2） | WSL Ubuntu（bash、Python 3.6、真实 flock） | **11 / 11**：巡检进行中拒绝；文件被改动时拒绝；补丁损坏时完整回滚到 4.2.1；成功后与 v4.2.2 完整包 MANIFEST 一致；任务、断点、收件箱、.venv 不变；有备份；重复运行无变化；中断后可续 |
| 开发项目 `artifacts/` | 哈希前后对比 | 未改动 |

## 四、交付文件

- 补丁：`dist/priceradar-v4.2.2-macos-patch-from-4.2.1.zip`（约 150 KB，替换 10 个程序 / 样本文件）
- 完整包（备用，新文件名，不覆盖旧版）：`dist/priceradar-v4.2.2-macos-full.zip`
- 说明：`dist/PriceRadar-v4.2.2-macOS-补丁更新说明.md`、`dist/PriceRadar-v4.2.2-macOS安装说明.md`
- 校验：`dist/SHA256SUMS-v4.2.2-macos.txt`

## 五、Mac 现场验收（一次 B913A1S 正式搜索）

用户确认京东正常、允许开始巡检后再进行，不额外跑其他 SKU。需要观察：

1. 是否仍出现 `cooperation_sync_required`。若出现，看 `bsk_open_search.json` 中 `evidence.recovery`：是否 wait+sync 后取得控制权并只补发了一次导航。
2. 是否打开京东搜索页并采集到商品卡片。
3. 是否生成最新的深色科技看板。
4. 遇到真正的京东验证时，是否立即暂停（`SEARCH_RESTRICTED`）。
5. 如果仍然失败：保留该次运行目录（含 `bsk_control_failure.json`），不要自动反复尝试。

尚未在 Mac 实机验证：BrowserSkill 0.5.0 的 wait / sync / 带 context 导航的真实回复，`tab list --scope agent` 在 0.5.0 的返回格式，补丁在真实 macOS 上的安装，以及 WorkBuddy 中的完整流程。
