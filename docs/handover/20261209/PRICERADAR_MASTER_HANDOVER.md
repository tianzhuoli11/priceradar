# PriceRadar 项目总交接报告（Claude → Cursor）

- 生成日期：2026-12-09
- 生成者：Claude（Claude Code，VS Code 扩展），本项目中最后一轮任务
- 读者：ChatGPT（规划、审查）与 Cursor（开发执行）
- 依据：本次审计实际检查的仓库、Git、运行目录、历史任务、测试与交付物。表中凡写「本次审计核实」的，都是 2026-12-09 实际读取或执行的结果；写「历史记录」的，出自当时的报告文件或 Claude 的项目记忆，本次没有重做。

配套文件（同目录）：
- `PRICERADAR_CURRENT_STATE.md`：当前状态快照
- `PRICERADAR_CODE_MAP.md`：代码地图
- `PRICERADAR_RUNBOOK.md`：命令手册
- `PRICERADAR_TEST_EVIDENCE.md`：测试与实机证据索引
- `PRICERADAR_P6_ROADMAP.md`：下一阶段路线
- `CURSOR_FIRST_PROMPT.md`：Cursor 首次提示词
- `HANDOVER_MANIFEST.json`：机器可读索引

## 状态标签

全文用这些标签，不混用：

| 标签 | 含义 |
|---|---|
| 【已提交】 | 在 Git commit 中 |
| 【离线验证】 | 离线测试、回放或模拟通过，没有访问京东 |
| 【实机验证】 | 在真实京东和 BrowserSkill 上运行过，有证据文件 |
| 【部分验证】 | 只验证了一部分场景 |
| 【未验证】 | 已开发，但没有对应验证 |
| 【未开发】 | 只讨论过，没有代码 |
| 【冻结】 | 用户决定暂停或不处理 |
| 【计划未执行】 | 有提示词或计划，没有实际执行 |

---

## 一、项目与业务目标

### 1.1 为什么做这个项目

PriceRadar 是电商「破价」监控工具。品牌方给每个 SKU 定了管控价（红线，按「每箱」计）。业务人员要定期找出京东上低于红线销售的商品，再人工确认是否真的破价。手工搜索、翻页、比价很耗时，PriceRadar 把下面这些步骤自动化：
- 搜索京东；
- 翻遍搜索结果；
- 批量读取商品卡片；
- 精确匹配 SKU；
- 按红线初筛；
- 生成报告。

最终判断仍由人完成。

### 1.2 使用对象与交付形态

- **使用者：** 业务人员，在 WorkBuddy（腾讯的桌面 AI 工作台）里用自然语言下指令。
- **交付形态：** 两件分开的东西。
  1. **独立 Runtime（运行包）**
     - 内容：Python 3.12 `.venv`、`scripts/`、模板、工具脚本。
     - 安装：Windows 用「第1步-安装.cmd」。
     - 位置：安装后写入 `%LOCALAPPDATA%\PriceRadar\runtime_home.txt`，记录运行包路径。
  2. **WorkBuddy Skill（技能包 ZIP）**
     - 核心是 `SKILL.md`，告诉 WorkBuddy 的 Agent 如何调用运行包。
     - 调用方式：`"$PR\.venv\Scripts\python.exe" "$PR\scripts\p10_skill_entry.py" <命令>`。
     - 每条命令最后输出一行 `PRICERADAR_RESULT=<json>`，Agent 读取这一行来决定下一步。
- **为什么分开：** Skill 只是说明文档，不能装 Python。Runtime 可以单独升级、回滚和诊断，二者通过 `runtime_home.txt` 和版本号 `VERSION` 对上。
- **浏览器控制：** 用 Tencent BrowserSkill（简称 BSK，CLI 是 `bsk.exe`，配合 Chrome 扩展）控制用户自己的 Chrome，京东登录态在用户的 Chrome 里。PriceRadar 不保存账号、Cookie 或登录数据。

### 1.3 AFH Excel 输入

入口：`plan --excel <上传的xlsx>`，读取规则在 [scripts/priceradar_upload_input.py](../../../scripts/priceradar_upload_input.py)，复用 [scripts/priceradar_afh_import.py](../../../scripts/priceradar_afh_import.py) 的金额、型号和禁售规则。
- **版式：** 接受 AFH 原表（工作表「AFH监控SKU」、红线列「26年新管控价」）、表头位置或列名相近的变体，以及批量模板。
- **红线：** 只来自本次上传的文件，每个 SKU 用自己的红线（Decimal）。
  - 有疑问就报告，不猜：缺失、非数字、单位或币种不清、有两个可能的红线列，都列出来不使用。
- **排除规则：**
  - 红线列写「禁售」的行，判为 `BANNED_SEPARATE`，不进入价格批次；
  - SKU 单元格不是单一完整型号，判为 `PENDING_MODEL_MAPPING`；
  - 同一型号重复，判为 `REJECTED_DUPLICATE_MODEL`；
  - 金额非法，判为 `REJECTED_INVALID_AMOUNT`。
- **箱规：** 每个 SKU 读出 `packaging`：`category`、`name`、`layers`、`spec`（如 200张/包）、`mid`（中包）、`box`（每箱包数）、`unit`。
- **原件保留：** 上传文件复制到 `job/input/upload.xlsx`，并记录 sha256；报告里的红线来源注明「第 N 行，sha256 前 12 位」。

### 1.4 批次规则

- `MAX_BATCH = 5`：每批最多 5 个 SKU（[p10_skill_entry.py:62](../../../scripts/p10_skill_entry.py#L62)）。
- 推进与搁置：`next --job` 规划下一批；`defer` / `undefer` 搁置或取消搁置未完成的 SKU。
- **单次调用只处理一个 SKU 的一个分段：**
  - 每段最多 4 页、约 330 秒（`SEGMENT_PAGES = 4`，`SEGMENT_SECONDS = 330`）；
  - 硬超时为预算加 150 秒，即 480 秒（`SEGMENT_HARD_MARGIN_S = 150`）。
  - 原因：WorkBuddy 单条命令约 600 秒会被杀（2026-12-03 B913A 在第 13 页被杀，有实证）。
- 每个 SKU 的安全页数上限 `MAX_PAGES = 60`。

### 1.5 SKU 精确匹配（sku-exact-v1）

模块 [scripts/priceradar_sku_exact.py](../../../scripts/priceradar_sku_exact.py)，建立在 [scripts/priceradar_model_match.py](../../../scripts/priceradar_model_match.py)（model-match-v1）之上。

- **完整型号边界匹配：**
  - `B913A1S ≠ B913A1S2 ≠ B913A1SX`，`B913AC ≠ B913A`；
  - 先做 NFKC 全角转半角，再忽略大小写比较；
  - 识别「适用于、兼容」等上下文。
- **三档结果：** `EXACT_MATCH`（精确匹配）、`REVIEW_REQUIRED`（待人工确认）、`NOT_MATCH`（不匹配）。每个标题和每个商品 ID 都有一个理由代码和中文理由。同一 ID 的多个标题判断不一致时，判为 REVIEW_REQUIRED。
- **身份排除：** 配件（纸巾盒、纸架等）、平替或替代、套装或混装、缺品类词、层数或张数与 Excel 规格矛盾。
- **型号后缀：** 型号后面紧跟 3 位以上数字（如 B913A1S20020，卖家把规格粘在型号后），判为 REVIEW_REQUIRED；其他后缀视为另一个型号。
- **包装判断**（只看标题中明确的「N包、N提、N袋、N卷、*N」，与 Excel 箱规比较）：

  | 结果 | 含义 |
  |---|---|
  | WHOLE | 疑似整箱 |
  | UNKNOWN | 规格待核验 |
  | OTHER_SPEC | 其他包装，不与整箱红线比较 |
  | CONTRADICT | 包装矛盾，判为 REVIEW_REQUIRED |

- **进入看板的条件：** 只有 `EXACT_MATCH`，且包装为 `WHOLE` 或 `UNKNOWN`，才可与红线比较（`price_comparable`）。

### 1.6 京东搜索卡片采集范围与字段

- **只采搜索结果列表，不进商品详情页。** 字段由 [scripts/p5_bsk_runtime.py](../../../scripts/p5_bsk_runtime.py) 一次批量读取：一次 `evaluate` 读回页面上已渲染的全部卡片。
  - `data_sku`：京东商品 ID，取自卡片的 `data-sku`；
  - 标题：来自 `div[title]`，经 2026-10-27 DOM 诊断确认不是 `a[title]`；
  - 店铺、主价（`span._price_*`）、灰价（`span._gray_*`）、价格标签文字、广告标记、所在页码与位置。
  - 商品链接只用数字 ID 拼成 `https://item.jd.com/<ID>.html`：搜索卡片里没有商品链接节点，2026-12-07 R3 只读探查已确认。
- **价格解析：** 只认严格的 `¥数字` 文本。「已补3.61元」「每166减33」这类标签不当作价格。
- **无 ID 广告位：** 单独列出标题和价格，不编造 ID 或链接。
- **去重：** 按 `data_sku` 跨页去重，保留每次出现的记录（`card_occurrences`）。跨页重叠率不低于 30% 时只标记风险，不删除数据。

### 1.7 价格筛选：实际代码逻辑

两层，都不修改：

**第一层，宽筛（p5n，card-screen-v1）**：[scripts/p5n_card_price_screen.py:282](../../../scripts/p5n_card_price_screen.py#L282) `screen()`

```text
mains  = 同一商品 ID 所有出现记录里能解析的主价
grays  = 同一商品 ID 所有出现记录里能解析的灰价
screen_min = min(mains + grays)        # 主价与灰价合在一起取最小
screen_min_from = "主价" if screen_min in mains else "灰价"
is_low = screen_min < red_line         # 等于红线不算低
```

- 低价商品按型号判断分档：P1 目标型号、P2 型号不明、P3 型号证据冲突；其他型号排除；标题明确为其他品牌的单独标出。
- p5p 在此基础上再分审核档：
  - A：型号匹配且疑似整箱；
  - B：型号不明确且疑似整箱；
  - A2：型号匹配，包装线索不明；
  - C：型号匹配，标题写小包装；
  - D：型号不明确，包装线索不足。

  分档只影响排序，见 [p5p_fast_price_batch.py:203](../../../scripts/p5p_fast_price_batch.py#L203)。

**第二层，20 元区间（p10，band-20-v1）**：[scripts/p10_band_report.py:57](../../../scripts/p10_band_report.py#L57)

```text
lower = max(0, red_line - 20)
in_band = lower <= screen_min < red_line          # Decimal；红线本身不算
shown (看板) = in_band AND price_comparable(EXACT_MATCH 且 包装 WHOLE/UNKNOWN)
review (待人工确认) = in_band AND REVIEW_REQUIRED
```

- 宽筛中低于区间下限的商品（`below_band`）不上看板，但保留在 `evidence_all_candidates.json` 里。
- **`screen_min` 的口径：** 当前用 `min(主价, 灰价)`，是一条宽松线索，不是确认的到手价。
  - 历史上讨论过只用主价、或主价与灰价分开展示，**都没有改动**。
  - 这是业务口径问题，修改需要用户决定，见问题清单 I-05。
- **优先候选与人工复核候选：**
  - 「区间候选」sheet，即看板：精确匹配、可比包装、在区间内。
  - 「待人工确认」sheet 和 `batch_review_required.csv`：在区间内，但型号或包装需要人看。
  - 两者都不等于确认破价。报告里有一句固定提示语（`NOTICE`，[p10_band_report.py:46](../../../scripts/p10_band_report.py#L46)）。

### 1.8 为什么不进商品详情页

做过，后来放弃，作为主线：
- **P2-B：** 详情页价格用自定义字体渲染，DOM 里读不到普通数字。
- **P2-C / P2-D / P4-A～D：** 改为截图加本地 OCR（RapidOCR + ONNX）读价。单商品流程跑通过一次（P4-D：`run_id=20261019T052017Z_caa0fa`，`verdict=NOT_BREAK`）。
- **放弃原因：** 每个商品都要打开详情页，太慢；访问量大，更容易触发京东风控；到手价（优惠、补贴）证据也不完整。
- **当前做法：** 只读搜索卡片做初筛，由人打开少数候选核验。详情页相关代码仍在仓库里，包括 `p2*`、`p4*`、`p5_bsk_detail.py`、`p5a`、`p5b`、`p5k` 等，但不在运行包中，也不在主线上。

### 1.9 人工确认破价的流程

1. 打开 HTML 看板，或 Excel 的「区间候选」sheet。
2. 点击商品链接，人工核对品牌、型号、规格、箱规、优惠和到手价。
3. 在 Excel 的「人工确认」下拉框里填结论。
4. 再查看「待人工确认」sheet。

程序不会自动判定任何商品为破价。

### 1.10 报告文件

报告位置：`<job>/batches/batchNN/reports/<stamp>/report/`。每次 `report` 或每段 `run` 都新建一个目录，不覆盖旧报告。

| 文件 | 内容 |
|---|---|
| `batch_report.html` | 看板：3 个统计数字，按 SKU 折叠，技术信息折叠在后面 |
| `batch_report.xlsx` | 区间候选、待人工确认等 sheet |
| `batch_candidates.csv` / `batch_review_required.csv` | 两类候选 |
| `batch_summary.json` | 汇总数字与各文件路径 |
| `evidence_all_candidates.json` | 宽筛的完整候选 |
| `sku_match_audit_<SKU>.csv/.json` | 每个 SKU 的匹配审计 |

另外：
- 批次目录下的 `latest_report.json` 指向最新报告；
- `perf_summary.json/.csv` 是性能汇总，任务目录下也有一份 `perf_summary.json`。

### 1.11 京东安全验证与人工恢复

- **京东侧的暂停：** 遇到验证页、滑块、登录页、风控提示、跳离搜索页，判为 `STOPPED_ACCESS` / JD_VERIFICATION，并全局关闭访问闸门：`artifacts/workbuddy_jobs/access_gate.json` 的 state 设为 BLOCKED。
- **恢复：** 必须由用户亲自在 Chrome 里处理，再明确说京东正常。之后 Agent 才可以执行 `resume --job ID --confirm-jd-ok`。
- **BSK 侧的暂停：** 页面持续变化、促销弹窗、隐藏标签页、会话或导航失败，判为 BSK_CONTROL / PAGE_DYNAMIC，同样需要人工确认后再恢复。
- **恢复方式：** 优先复用原 run，从断点继续（RESUME_ACTIVE_RUN）。从第 1 页重新采集（`--fresh-retry SKU`）只在用户明确要求时使用。详见第六章 P5-R1 / R2。

---

## 二、Git 仓库审计（本次审计核实）

| 项 | 实际情况 |
|---|---|
| 项目根目录 / Git 根目录 | `C:\Users\tianz\Desktop\love\jasmineskill\priceradar`（两者相同） |
| 当前分支 | `main` |
| HEAD | `c9049279f991905afe1e374358123624e52da6e2`（`c904927`，2026-12-09，`feat: release PriceRadar v4.2.3-p5 with safe resume and page jump`） |
| Tags | `v4.2.3-p5`，附注标签，指向 c904927，**只在本地**（`git ls-remote --tags origin` 没有返回远端标签） |
| 远程 | `origin https://github.com/tianzhuoli11/priceradar.git`（fetch/push） |
| 与远端同步 | `main` 比 `origin/main`（2b6ad61）**领先 1 个提交，未推送**，落后 0 |
| 其他分支 | `dev_jasmine` → f8cff60（2026-10-25 StageA），已推送；`feature/jd-union-api` → 437f7be，已推送，**分支上没有京东联盟 API 代码**，只是一个分支名 |
| 未提交修改 | 无（已跟踪文件全部干净） |
| 未跟踪文件 | `delivery/priceradar-v4.2.3-p5-windows-patch/`（36 个文件，p5 交付物）；本次新增的 `docs/handover/20261209/` |
| merge / rebase / stash | 都没有：`MERGE_HEAD`、`rebase-merge`、`rebase-apply` 不存在，`git stash list` 为空 |
| core.autocrlf | `true` |
| 已跟踪文件数 | 919 |

### 2.1 提交历史

仓库总共只有 10 个提交。用户的习惯是阶段性批量提交，所以无法列出 15 个。

| commit | 日期 | 说明 |
|---|---|---|
| c904927 | 2026-12-09 | p5 正式版（Claude 提交，27 个文件，全部是 p5 相关） |
| 2b6ad61 | 2026-12-06 | 「mac刚成功运行」（用户提交，717 个文件，含 Windows p4 补丁、macOS p4 交付、v4.2.3 Windows 测试版等）；**p5 测试的 p4 基线** |
| c8e2fd6 | 2026-11-23 | 「v4」（v4.0.0 / v4.2 相关）；正式 p4 运行包记录的 `source_commit` 是它，但同时标了 `source_scripts_uncommitted_changes: true` |
| 437f7be | 2026-11-16 | 11.17复核通过 |
| 737b474 | 2026-11-16 | E706A |
| 8235268 | 2026-11-09 | 单sku |
| 2826b7d | 2026-11-09 | 11.7开发完成 |
| ac08f09 | 2026-11-07 | 保存当前阶段开发成果 |
| f8cff60 | 2026-10-25 | StageA: 候选适配闭环（dev_jasmine） |
| 5391640 | 2026-10-24 | Initialization |

### 2.2 .gitignore

内容：`.venv/`、`browser_profiles/`、`artifacts/`、`models/`、`__pycache__/`、`*.pyc`、`.env`、`.env.*`（`!.env.example` 除外）。

- **已覆盖：** 浏览器登录数据（`browser_profiles/`）、全部采集与测试产物（`artifacts/`，包括真实 AFH Excel `artifacts/afh_source/AFH 监控品项与红线价.xlsx`）、密钥文件。
- **没有覆盖：**
  - `*.xlsx` 不在忽略列表。目前跟踪的 39 个 xlsx 都是示例、模板、合成数据或离线示例报告，文件名都不是真实 AFH 表。
  - 示例报告和 `samples/history_sample` 里有 2026-11-19 的**真实京东公开搜索结果**（商品 ID、标题、价格）。示例表的红线也可能取自真实业务。这些是否算敏感，由用户判断。
- **敏感信息扫描：** 本次对已跟踪文件做了 API Key、私钥、token 模式扫描，没有命中。
- **建议：** 不要再把 `delivery/` 里含真实数据的目录提交到公开仓库。修改 .gitignore 需要用户同意，本次没有改。

### 2.3 p5 是否真正提交

是。
- c904927 包含 p5 的全部源代码、测试和打包模板。
- 工作区的 `scripts/` 与 HEAD 完全一致（本次 `git status` 为空，已跟踪文件干净）。
- 交付目录 `delivery/priceradar-v4.2.3-p5-windows-patch/` **没有提交**：上一轮用户只授权了代码提交，生成的 ZIP 是否入库由用户决定。历史上 p1～p4 的交付目录在 2b6ad61 中被提交过。

### 2.4 可稳定回退的提交

- **p5 稳定点：** `c904927` / tag `v4.2.3-p5`。离线回归全部通过，L1/L2 实机验收由用户判定通过。正式五 SKU 实机验收尚未进行。
- **p4 代码基线：** `2b6ad61`。正式 p4 运行包是用带未提交修改的源码构建的，不能精确对应到某个提交；`p5_scan_profile_test` 把 2b6ad61 视为 p4 行为基线。

### 2.5 源代码与生成文件

| 类别 | 路径 |
|---|---|
| **必要源代码** | `scripts/*.py`（主线见 CODE_MAP）、`scripts/fixtures/*`（测试与真实回放数据）、`config/`、`templates/`、`packaging/windows-v4.2/`（Windows 运行包模板、Skill、p5 补丁构建）、`packaging/macos-v4.2.3-p4/`（Mac p4 构建源）、`packaging/macos-v4.2/`、`docs/`、`README.md`、`requirements*.txt` |
| **生成文件 / 交付物** | `delivery/**`（每个版本的交付目录，由构建脚本生成）、`dist/**`（旧版 ZIP、示例报告）、`artifacts/**`（已忽略） |
| **历史或非主线源码** | `scripts/p1a*`～`p4e*`（Playwright、详情页、OCR 时期）、`p5_bsk_detail.py`、`p5a`、`p5b`、`p5c*`、`p5d`、`p5e`、`p5h`、`p5i`、`p5j*`、`p5k`、`p5m`、`p11_*`、`p13_*`（v4 及 Mac 构建与验收） |

---

## 三、三条工作线

### 3.1 第一主线：Windows 开发环境（本次审计核实）

| 项 | 实际 |
|---|---|
| 源码 | `C:\Users\tianz\Desktop\love\jasmineskill\priceradar`，main @ c904927 |
| Python | 仓库 `.venv`：Python 3.12.4；正式运行包 `.venv` 也是 3.12.4 |
| BrowserSkill | `C:\Users\tianz\.local\bin\bsk.exe`，`bsk 0.6.0`；daemon 0.6.0，protocol 2.0；本次 `bsk --json status` 显示 ws_port **52800**，已连接 1 个浏览器（instance `2636aa80`，chrome 158，扩展 0.6.0，无版本差异），无会话 |
| Chrome | 158.0.8127.108 |
| 开发 Runtime | 仓库本身，`scripts/` 直接运行，没有 `VERSION` 文件，运行时显示为 `dev` |
| 测试 Runtime | `C:\PR5R\runtime`，VERSION 为 `4.2.3-p5r-test`，是正式 runtime 的完整副本；L1/L2、R3 探查、takeover 演练都在这里。其中 BJ02A1C 已被 L2 推进到 COMPLETE 7 页 / 369 个商品（**只在副本中**） |
| `C:\PR5L\runtime` | VERSION 为 `4.2.3-p5-test`，2026-12-06 Fast A/B 实测的副本（任务 `20261206T102942Z_ff8bc81a` 为 p4，`…102944Z_ff8bc81a` 为 fast）。**只作为证据保留**，代码已经过时，不要在上面开发 |
| 其他目录 | `C:\PR5U`、`C:\PR5V`：p5 补丁升级演练用的完整副本（含 `evidence/`）；`C:\PRS9`、`C:\PRH1`：回归沙箱；`C:\PRT`：测试临时目录；`C:\Users\tianz\prt3sbx`、`prt4sbx`：p3/p4 演练沙箱。都可以由用户手动删除（Claude 的安全设置不允许删除 C 盘根目录下的文件夹） |
| p5 新模块是否同步 | 仓库中已提交；C:\PR5R 中是 L2 时的版本（paths-v1 + page-jump-v2）；p5 补丁 payload 与 c904927 一致（build_info：`source_commit c904927`，`dirty_build false`） |
| 可以安全继续开发的基线 | `c904927`（tag `v4.2.3-p5`） |
| Cursor 应打开的目录 | `C:\Users\tianz\Desktop\love\jasmineskill\priceradar` |

### 3.2 第二线：macOS WorkBuddy

**无法直接访问 Mac。** 以下来自仓库交付物和项目记录。

| 项 | 状态 |
|---|---|
| 硬件 | 历史记录为 Apple Silicon M2（合作方的 Mac）；系统版本**未知** |
| 最近交付 | `delivery/priceradar-v4.2.3-p4-macos/`（2026-12-05）：`PriceRadar-v4.2.3-p4-macOS-AppleSilicon.zip`，sha256 `921817f1ac34da58f9559d43c085d02f6b9f7a1a61094eb78489c7659662ca12`；`priceradar-workbuddy-skill-v4.2.3-p4-macos.zip`，sha256 `e0105a4f482dde6745c677ec681b264b67d38d7b1e5ebb1772606a294a678295`；已提交在 2b6ad61 |
| 构建源 | `packaging/macos-v4.2.3-p4/`：`build_macos_p4.py`；`mac_edits.py` 在构建时对经 sha256 校验的 Windows p4 脚本副本做锚定修改；`overlay/`、`skill/`、`docs/`、`tests/` |
| 验证程度 | **只做过离线验证**：package 29、mac_fileops 27、p1～p4 回归、POSIX WSL 15、install sim 13、skill flow 10；日志在 `离线测试日志/` |
| Mac 实机证据 | 历史记录：2026-11-25 和 11-28 在 M2 上的真实运行，分别卡在 `ps` 权限和 BSK 协作同步；**仓库里没有任何 Mac 实机采集成功的证据文件**。提交 2b6ad61 的说明是「mac刚成功运行」，但具体是哪个版本、做到哪一步，**没有证据，需要用户确认** |
| 安装状态 | Mac 上实际安装的版本**未知**：p4-macos 已交付，但没有安装回报 |
| 路径 | 设计为数据目录 `~/PriceRadarWork`，由用户在 WorkBuddy 里选为工作空间，通过 `data_home.txt` 指向；运行包位置见 Mac 安装说明 |
| 冻结原因 | 2026-12-07 用户暂停 Mac 验收，集中做 Windows p5 |
| p5 移植路线 | Windows p5 正式五 SKU 验收通过后，按 p4-macos 的方式：在 `mac_edits.py` 中给 p5 改动的脚本加锚定修改，加入 4 个新模块；Mac 上要重新验证 BSK 版本（Mac 曾是 0.5.0）、分段预算（4 页 / 330 s / 480 s 在 Mac 上没有证据）以及跳页 |

### 3.3 第三线：Windows 正式 WorkBuddy 业务环境（本次只读核实）

| 项 | 实际 |
|---|---|
| Runtime 指针 | `%LOCALAPPDATA%\PriceRadar\runtime_home.txt` → `C:\PR423\priceradar-v4.2.3-windows-test-full\PriceRadar-v4.2.3-Win\runtime` |
| 安装版本 | `VERSION` = **4.2.3-p4**；PRICERADAR_RUNTIME.json 为 `build test`、`source_commit c8e2fd6`、patches p1～p4 |
| Skill 版本 | **无法从本机证据确认**：WorkBuddy 的技能存储不在可检查范围内。按用户操作记录推测为 p4 配套的 v4.2.3 Windows 技能 |
| 完整性 | 2299 个文件，摘要 `13e729ee37baf633`（排除 `__pycache__` 后对每个文件做 sha256，再对整张表做 sha256，取前 16 位），**本次审计重新计算，结果一致** |
| p5 是否已安装 | **没有**（VERSION 仍是 p4，runtime 同级目录没有 `patch-backup-4.2.3-p4-*`） |
| 数据目录 | `runtime\artifacts\`：`workbuddy_jobs\`（任务 `20261202T135421Z_ff8bc81a`、`20261203T125453Z_ff8bc81a`、`_diagnostics`）、`collect_all_runs\` |
| WorkBuddy 工作空间 | 按 Skill 说明，可以把运行目录作为工作空间；实际设置**未知** |
| 访问闸门 | `access_gate.json`：**BLOCKED**，原因是「20261203T125453Z_ff8bc81a: BJ02A1C: 分段采集没有新增确认页面，已暂停」，时间 20261206T152259Z |
| 未完成任务 | `20261203T125453Z_ff8bc81a`：B913AC 已搁置（STOPPED_ACCESS）、BJ02A1C 为 PARTIAL 4/8、BJ00AB 为 NOT_RUN，详见第八章 |
| 隔离关系 | 开发在仓库中进行，测试在 `C:\PR5R`、`C:\PR5L` 等副本上进行，与正式目录物理上分开。p5 的 paths-v1 保证副本里记录的正式路径会映射到副本自身 |

**现在禁止：** 修改正式 Runtime 的任何文件（包括安装 p5）、恢复或接管正式任务、undefer、对正式任务执行 `run` / `resume`、删除或改写正式 artifacts。这些都要用户亲自授权。

**可以安全执行：** 只读查看（`status`、读 JSON）、计算摘要、在**副本**上演练。

---

## 四、技术架构

```mermaid
flowchart TD
  U[业务人员] -->|自然语言 + 上传 AFH Excel| WB[WorkBuddy Agent]
  WB -->|读 SKILL.md 规则| SK[Skill: SKILL.md + references]
  WB -->|PowerShell 调用| EN[p10_skill_entry.py\npreflight/plan/run/resume/takeover/defer/undefer/next/status/report/diagnose]
  EN --> UP[priceradar_upload_input.py\n+ priceradar_afh_import.py\nExcel 解析/红线/箱规]
  EN --> JOB[(job.json / batches/batchNN/batch_checkpoint.json\naccess_gate.json / .run.lock / .collector.lock)]
  EN --> P5P[p5p_fast_price_batch.py\nrun_batch: 每 SKU 一个分段\nassess_run / resume_risk / 审核档]
  P5P -->|子进程 p5f 官方 CLI| P5F[p5f_collect_all_links.py\nrun_collect_all: 逐页采集/检查点/完整性]
  P5F --> BSKRT[p5_bsk_runtime.py\nBskClient / establish_control / cooperate_sync\nread_search_state / collect_one_page_bsk / turn_to_next_page]
  P5F --> JUMP[priceradar_page_jump.py\njump_to_page page-jump-v2]
  JUMP --> BSKRT
  BSKRT -->|bsk.exe CLI| BSK[BrowserSkill daemon + Chrome 扩展]
  BSK --> CH[用户 Chrome / 京东搜索页]
  P5F --> PERF[priceradar_perf.py\nperf.json / perf_summary]
  P5P --> P5N[p5n_card_price_screen.py\nscreen_min / 低价分档]
  P5P --> PTR[priceradar_run_pointer.py\nActive/Attempt Run / decide / takeover / switch journal]
  EN --> REC[priceradar_run_recovery.py\n被杀采集进程的接入]
  EN --> BAND[p10_band_report.py\nband-20-v1 + sku-exact 分类 + HTML/XLSX/CSV/JSON]
  BAND --> SX[priceradar_sku_exact.py → priceradar_model_match.py]
  PTR --> PATHS[priceradar_paths.py paths-v1]
  REC --> PATHS
  PERF --> PATHS
  INST[packaging/windows-v4.2\nbuild_patch_p5.py / apply_patch.py / update.ps1 / rollback.ps1 / compat_check.py] -.构建/升级.-> RT[(正式 Runtime 目录)]
```

### 4.1 各层职责

| # | 层 | 实际实现 |
|---|---|---|
| 1 | WorkBuddy Skill | `packaging/windows-v4.2/skill/SKILL.md`：只描述调用方法和规则，不含代码 |
| 2 | CLI 入口 | `scripts/p10_skill_entry.py` `main()`，各命令 `cmd_*` |
| 3 | Excel 解析 | `priceradar_upload_input.py` → `priceradar_afh_import.py` / `priceradar_excel_input.py` |
| 4 | 任务规划 | `create_job()`、`pick_next()`、`add_batch()`（≤5 个 SKU）；`scan_profile` 和 `nav_strategy` 存入 job.json |
| 5 | Job / Batch / SKU 调度 | `collect_one()` 每次只处理一个 SKU；`p5p.run_batch()` 写 batch_checkpoint；`.run.lock` 加 `.collector.lock`（`collector_guard`） |
| 6 | BSK 会话 | `p5_bsk_runtime.start_session`、`establish_control`、`stop_session_verified`（结果写入 `bsk_session_stop.json`） |
| 7 | 搜索与页面控制 | `open_search`（`--force-navigate` 搜索 URL `https://search.jd.com/Search?keyword=…&enc=utf-8`）、`recover_navigation`、`classify_task_url` |
| 8 | 卡片 DOM 提取 | `read_search_state` 中一次 strict `evaluate`（`--depends-on .plugin_goodsContainer`）返回全部卡片；`cards_to_rows`、`card_price_fields` |
| 9 | 滚动与完整性 | `collect_one_page_bsk`：p4 保守模式约 8 次滚动；fast 模式见 6.2。p5f `classify_completeness`：只有拿到末页证据（NEXT_DISABLED）才判 COMPLETE |
| 10 | 分页与跳页 | `turn_to_next_page`（点「下一页」）；`priceradar_page_jump.jump_to_page`（分页栏「到第 N 页」输入框加 Enter） |
| 11 | 页面检查点 | p5f run 目录：`checkpoint.json`、`pages/page_NNN.json`、`page_turn_NNN.json`、`resume_jump_NNN.json` |
| 12 | 分段运行 | p5p 把 `--max-pages` 和超时传给 p5f，段末返回 SEGMENT_LIMIT，入口返回 `next_step=RUN_AGAIN` |
| 13 | 安全暂停与恢复 | `run_pointer.classify` / `decide`；入口的 `pause_reason`、`recovery_decisions`、`verify_active_for_resume`、`snapshot_before_resume` |
| 14 | Active / Attempt Run | `run_pointer`：`entry["active_run"]`、`entry["attempt_runs"]`、`entry["attempts"]` |
| 15 | 历史 run 接管 | `run_pointer.discover`、`verify_run`、`preview`、`execute`；入口 `takeover` |
| 16 | 商品去重 | p5f `build_deduped_candidates`（按 data_sku）；p5n 按 ID 聚合出现记录 |
| 17 | SKU 匹配 | `priceradar_sku_exact`（报告时由 `p10.apply_sku_match` 对存储的标题重新分类） |
| 18 | 价格筛选 | p5n `screen()`（screen_min）→ p10 `in_band()` |
| 19 | 报告 | `p10_band_report`（业务报告）；`p5p.write_batch_reports`（批次宽报告） |
| 20 | 性能统计 | `priceradar_perf`：`SegmentPerf`、`upsert_segment`、`write_batch_summary`、`write_job_summary`、`recompute` |
| 21 | 安装与升级 | Windows：`packaging/windows-v4.2/runtime/tools/install.ps1`、`launch.ps1`；p5 补丁：`build_patch_p5.py`、`patch_p5/*`；Mac：`packaging/macos-v4.2.3-p4/` |

模块的函数、调用关系和状态字段见 `PRICERADAR_CODE_MAP.md`。

---

## 五、p1～p5 开发历史

版本号说明：
- 「P1-A、P2-B、P5-F」等是 2026 年 10 至 11 月的**开发阶段编号**（README 里有列表）；
- 「v4.2.3-p1～p5」是 2026 年 12 月**正式 Windows 运行包的补丁号**。

两套编号不是同一个东西。

### 5.1 早期（2026-10 至 11）：探索与业务闭环

| 阶段 | 问题 / 方案 | 结果 | 去留 |
|---|---|---|---|
| P1-A/B | Playwright 加系统 Chrome、独立持久 Profile `browser_profiles/jd_persistent`，手动登录后复用 | 用户实机验收通过 | Playwright 后端保留在 p5f 代码中（`--backend`），**主线已改用 BSK** |
| P2-A～D | 单商品详情页：DOM 读不到数字（自定义字体），改为区域截图 | 截图流程可用 | 已放弃作为主线（慢，风控风险高） |
| P4-A～F | 本地 OCR（RapidOCR + ONNX，`requirements-ocr.txt`）读详情价，再比价 | P4-D 单商品真实成功一次（`20261019T052017Z_caa0fa`） | 已放弃作为主线 |
| P3-A | 关键词搜索收集候选 | 本机实测可收集；历史上出现过 SEARCH_RESTRICTED | 演变为 p5f |
| P5-A～E | 搜索候选 → 详情核验 → 到手价；多 SKU Excel 批量 | 到手价证据缺口始终没有补上 | 已放弃详情核验路线 |
| P5-F | 完整搜索结果链接收集（collect-all），只采列表 | 当前主线采集器 | **主线** |
| P5-G | BSK 搜索第 2 页探查，验证翻页 | 翻页机制进入 p5_bsk_runtime | **主线** |
| P5-N / P5-P | 搜索卡片价格初筛、多 SKU 快速批次 | 当前筛选主线 | **主线** |
| P10 | WorkBuddy 入口 + 20 元区间报告 | v3 交付只有说明文档 | **主线** |
| P11 / P13 | 独立运行包（Windows v4.0.0）、macOS 运行包（v4.2.x） | 离线验收 52/52、67/67 等 | 构建脚本保留 |

**京东联盟 API：** 只有分支名 `feature/jd-union-api`。本次审计在分支和 `scripts/` 里都没找到 union API 代码，所以算**未开发**。README 明确不做「AI API 调用、Cookie/Token 导出」。

**被动读取（BSK `read` / `extract`）：** 2026-12-07/08 做过只读研究（R3-B），结论是**不得接入采集链**，见 6.5。

### 5.2 v4 系列交付

| 版本 | 日期 | 内容 | 验证 |
|---|---|---|---|
| v4.0.0 Windows | 2026-11-23 | 独立运行包 + Skill（`dist/priceradar-v4.0.0-windows-full.zip`） | 离线 52/52 |
| v4.2.0～4.2.3 macOS | 2026-11 下旬 | Mac 运行包；4.2.1 去掉 `ps`，4.2.2 加 BSK sync，4.2.3 汇总 | 离线；Mac 实机曾卡在 `ps` 和 BSK sync |
| v4.2.3 Windows 测试版 | 2026-12-02 | `dist/priceradar-v4.2.3-windows-test-full.zip`；即当前正式安装的底版 | 离线 67/67；2026-12-02 用户在 WorkBuddy 实机运行，BSK 配对、会话、导航都正常，首次 strict 整页 evaluate 被京东「购物灵感」块拒绝 |

### 5.3 v4.2.3 补丁 p1～p5（Windows）

| 补丁 | 问题 | 方案（主要模块） | 验证 | 遗留限制 |
|---|---|---|---|---|
| p1 | BSK 0.6.0 strict 观察在异步页面变化后失效 | 一次有限的 settled resync 加一次重读；`--depends-on .plugin_goodsContainer`；停止码 `BSK_OBSERVATION_STALE`；`session stop` 结果核实（`p5_bsk_runtime`） | 离线 38/38；**已装正式**；实机 run `20261203T102936Z_collect_d4e18b` 采 2 页后在第 3 页因促销弹窗倒计时暂停 | 倒计时问题留到 R3 |
| p2 | 京东普通促销弹窗（自动关闭） | 有限等待（3 s，加最多 5 s，2 轮），停止码 `PROMO_MODAL_TIMEOUT`；验证类弹窗走访问受限暂停 | 离线 33/33；p2 本身没有单独安装，随 p3 一起装 | 弹窗不消失时只能暂停 |
| p3 | 看板混入非目标型号（B、D 档） | sku-exact-v1 精确匹配层（`priceradar_sku_exact.py`），每份报告都重新生成审计 | 离线 29/29；用户 2026-12-05 安装并实机验收 | — |
| p4 | WorkBuddy 约 600 s 杀掉命令（B913A 在第 13 页被杀） | 分段采集（≤4 页 / 330 s，RUN_AGAIN）；`priceradar_run_recovery.py`（run-recovery-v1）接入被杀进程已确认的页面 | 离线 36/36；**已装正式**（当前版本）；实机：B913A 从第 13 页续采完成 16/16 | 续采靠逐页翻回断点，超过约 20 页就放不进一段（SEGMENT_RESUME_TOO_DEEP）；STOPPED_ACCESS 一律 fresh_retry，会从第 1 页重采 |
| p5 | 性能、断点安全恢复、Active 指针被覆盖、深断点、副本路径 | 见第六章 | 离线全部通过；L1/L2 实机通过（用户判定）；**未装正式** | R3 未解决；Fast 只部分实机验证；五 SKU 正式验收未做 |

---

## 六、p5 功能专项

### 6.1 P5-0：性能统计【已提交】【离线验证】【实机验证：A/B 与 L2 中真实产生了 perf.json】

- **模块：** [scripts/priceradar_perf.py](../../../scripts/priceradar_perf.py)。只做统计，写失败也不会中断采集。
- **数据结构：**
  - 每个 p5f run 目录有一个 `perf.json`，含 `segments[]` 与 `totals`。
  - 每段一条记录，按 `segment_key` 写入或覆盖（幂等）。
  - 每段记录 `pages[]`，每页包括：`page`、`wall_ms`、`products`、`card_slots`、`load_status`、`page_load_coverage`、`scroll_passes`、`scrolls`、`state_read_recoveries`、`scan_profile`、`fast_outcome`、`fast_fallback_reason`、`fast_jumps`、`stopped`、`counted`，以及按类别拆分的 `commands{calls, ms, failed, settled_syncs, by_category}`。
- **调用计数：** `RecordingClient`（`p5_bsk_runtime.py:3681`）包装 BskClient，记录每条 bsk 命令的 label、类别（session、navigation、wait、sync、passive_read、dom_extract、scroll、turn_action、screenshot 等）和耗时。
- **汇总层级：** 页 → 段 → run（totals：`calls_per_confirmed_page`、`page_wall_ms_avg`、`turn_wall_ms_avg`、`resume_walk`、`fast_pages`）→ SKU、批次（`perf_summary.json/.csv`）→ 任务（`perf_summary.json`）。
- **数据可信度分三档：**
  - `MEASURED`：实测；
  - `ESTIMATED`：用 p4 调用模型从旧证据重建，不当作实测展示；
  - `UNAVAILABLE`：无法得知，不当作 0。
- **工具：** `python scripts/priceradar_perf.py recompute --run-dir <run> --out <新目录>`，只读重建旧 run 的统计。
- **测试：** `fixtures/p5_perf_test.py`，18/18。
- **实测数据：** 见 6.2 和 6.6。

### 6.2 P5-1：Fast 自适应滚动【已提交】【离线验证】【部分实机验证】

| 项 | 内容 |
|---|---|
| p4 保守扫描 | 每页固定约 8 次滚动、9 轮读取 |
| fast | 来自审查结论 O1、O2、O4：<br>O1：直接滚到网格末尾；<br>O2：网格不再变化时，逐步下探到页面底部；<br>O4：3 秒空闲窗口确认没有新卡片。<br>拿不准时退回 p4 逐步滚动（`FALLBACK_P4`），原因写入 `fast_fallback_reason`。<br>O3（缩短观察恢复）未作为独立功能 |
| 完整性证据 | 网格卡片数稳定、到达页面底部、没有加载中提示，`page_load_coverage = CONFIRMED` |
| 默认 | **p4**。fast 只在 `plan --scan-profile fast` 时启用，并存入 job.json；也可以在 p5p 或 p5f 的命令中直接指定 |
| 实机 A/B | 2026-12-06，`C:\PR5L`，SKU B913A1S，三次都在第 4 页因倒计时暂停（BSK_OBSERVATION_STALE） |

A/B 第 1～3 页实测：

| run | 模式 | p1 | p2 | p3 |
|---|---|---|---|---|
| `20261206T105417Z_collect_bcfefb` | p4（A1） | 18.8 s / 56 次调用 | 24.0 s / 56 | 29.4 s / 56 |
| `20261206T134400Z_collect_c4fb33` | p4（A2） | 22.7 s / 61 | 21.3 s / 56 | 22.3 s / 56 |
| `20261206T135801Z_collect_6808fa` | fast（B） | **8.0 s / 28，CONFIRMED_FAST** | **13.4 s / 31，CONFIRMED_FAST** | 37.6 s / 79，**FALLBACK_P4**（`page_bottom_not_reached`，一次下探 eval 失败，BSK 错误码当时没有记录，P5 后补了 fast_error_evidence） |

- 区间候选与待人工确认数，A 和 B 完全一致（band 0，review 2）。
- 成功页的效率大约是调用减半、耗时减半到三分之二。
- **未完成：** 全量实机（多 SKU、深页、整页回退率）没有做过；第 3 页回退的确切原因没有复现。
- 相关离线测试：`p5_scan_profile_test.py`（204/204，用 JdSim 模拟真实几何）、`p5_fast_error_evidence_test.py`（23/23）。

### 6.3 P5-R1：安全断点恢复【已提交】【离线验证】【实机验证：L2 走 RESUME_ACTIVE_RUN】

- **原缺陷（p4 实证）：** STOPPED_ACCESS 的 SKU 在「继续」时总是 fresh_retry，从第 1 页新开一个 run。B913AC 因此产生 3 个各有 8～10 页的 run，以及 1 个空 run（c16ba8）。
- **新决策：** `run_pointer.classify()` 把暂停分为：
  - NOT_STARTED；
  - COMPLETE；
  - NORMAL_SEGMENT；
  - PAGE_DYNAMIC；
  - BSK_CONTROL；
  - JD_VERIFICATION；
  - PAGE_BUDGET；
  - UNRECOVERABLE（如搜索词不一致）。

  然后 `decide()` 给出决策码（`priceradar_run_pointer.py:73-81`）：

  | 决策码 | 含义 |
  |---|---|
  | START_FRESH | 新开采集 |
  | CONTINUE_SEGMENT | 继续下一段 |
  | RESUME_ACTIVE_RUN | 复用原 run，从断点继续 |
  | ALREADY_COMPLETE | 已完成，不重采 |
  | DEFERRED | 已搁置 |
  | PAGE_BUDGET_REACHED | 达到页数上限 |
  | WAIT_USER_CONFIRM | 等用户确认 |
  | FRESH_RETRY_AUTHORIZED | 用户已授权重采 |
  | CONTINUE_ATTEMPT_RUN | 继续 Attempt Run |

  入口的 `next_step` 有：`RUN_AGAIN`、`ASK_USER_THEN_RESUME`、`ASK_USER_DECIDE_RECOVERY`、`ASK_USER_CONFIRM_JD_OK_THEN_RUN`、`ASK_USER_CHOOSE_RUN`、`ASK_USER_CONFIRM_TAKEOVER`。
- **人工确认：** 访问闸门关闭后，任何 `run` 都会被拒绝，必须 `resume --confirm-jd-ok`。
- **断点保护：**
  - 恢复前 `verify_active_for_resume` 核验原 run 的身份和已确认页面；
  - `snapshot_before_resume` 把原状态备份到 `pre_resume_runs/`；
  - 已确认页面不重采；
  - 恢复时已经过时的受限停止页移到 `resume_superseded_pages.json`，作为证据保留。
- **失败证据：** `bsk_control_failure.json`、`fast_error_evidence`、`page_turn_NNN.json`、`resume_jump_NNN.json`。
- **测试：** `p5_run_pointer_test.py` 57/57（用 8 个真实 run 的副本）。
- **实机：** L2 中 BJ02A1C 判为 RESUME_ACTIVE_RUN，复用 3ac23c，从第 5 页继续。

### 6.4 P5-R2：Active Run / Attempt Run【已提交】【离线验证】【副本演练】

- **指针模型：**
  - **Active Run**：SKU 条目自身的结果字段（`status`、`p5f_run_id`、`collect.run_dir`、`pages_confirmed`、`screen` 等）加上 `entry["active_run"]`，报告里的所有数字都来自它。
  - **Attempt Run**：已有确认页面时，用户明确授权的新 run，记录在 `entry["attempt_runs"]`。
  - **History**：被替换掉的旧 Active，记录在 `entry["attempts"]`。
- **不被覆盖：** 新 run 只有在 `promotion_check` 通过时才成为 Active：COMPLETE、核验通过、质量门槛通过、页数不少于原 Active。否则 Active 不变。
  - 修复点：p4 的 `run_batch` 在收到采集器返回后，还没判断新 run 是否有效就写了 `entry["collect"]`。
- **takeover：**
  1. `discover`：在采集根目录按 owner tag 和 history 找候选。
  2. `verify_run`：核验身份（搜索词、SKU、页面连续性、没有非默认排序 `psort`）和完整性。
  3. `preview`：只读，有多个有效候选时要求用户选择。
  4. `execute`：必须带 `--run RUN_ID --execute`；页数少于当前 Active 时还要加 `--accept-fewer-pages`。
- **原子切换：** 先写 `recovery/switch_journal_<SKU>.json`（含 checkpoint 的 sha256 和备份），以 checkpoint 的原子替换作为提交点。进程在中间被杀时，下一次加锁的命令会回滚或清理（`recover_switches`）。
- **幂等：** 重复执行同一个 takeover 判为「已完成」。
- **兼容旧任务：** 历史 entry 没有 `active_run` 字段时，从原字段推导。
- **命令示例：**
  - `PR takeover --job 20261203T125453Z_ff8bc81a --sku B913AC`：只读预览；
  - `PR takeover --job … --sku B913AC --run 20261205T095358Z_collect_78644f --execute`：执行，需用户批准。
- **演练：**
  - C:\PR5R（2026-12-07）与 C:\PR5V（2026-12-09）：接管 78644f 后得到 10 页 / 561 个商品 / 下一页 11，4 个 run 目录逐字节不变；
  - C:\PR5U 上回滚后，p4 仍能读取。
- **正式环境：没有执行接管。**

### 6.5 P5-R3：动态倒计时【冻结：BLOCKED_BY_BSK_LIMITATION】【未解决】

- **现象：**
  - 京东搜索页的「购物灵感」区块里，出现每秒变化的优惠券倒计时（「00:29:55后失效」），每次进入页面都会重新出现，不是弹窗；
  - 促销弹窗中也有类似倒计时（p1 时期）。
- **BSK 拒绝的原因：**
  - BSK 0.6.0 的 strict 协作要求读取前后依赖区域不变；
  - 商品网格 `._goodsContainer_bryc4_2`（即 `.plugin_goodsContainer`）和分页栏之上只有普通 div（11 层，没有 landmark），所以依赖区域被扩大为整页；
  - 倒计时每秒改变区域的 name，于是返回 `permission_denied / cooperation_sync_required`，重新同步后仍然被拒绝。
- **已尝试：**
  1. 有限 resync：p1 的 1 次 settled resync，对倒计时无效。
  2. `--depends-on` 缩小依赖：受上面的区域扩大问题限制，无效。
  3. R3 阶段 1：真实页面只读探查（2026-12-07，`C:\PR5R\runtime\artifacts\r3_probe\20261207T112405Z\probe_report.json`）。当天**没有倒计时**，strict 读 grid 3/3、pager 2/2 成功，没法验证倒计时下的情况。
  4. R3-B：本地复现（`C:\PR5R\runtime\artifacts\r3b_local\`）。真实页面的静态副本注入 setInterval 倒计时后，strict 被拒 3/3；被动 `read` 3/3、`extract list` 2/2 读到的 30 个商品字段与 strict 完全一致。最小合成页（12 张卡片）**不能复现**，所以触发条件不只是「全是普通 div」。
  5. 给 BSK 的反馈草稿：`r3b_local/BSK_feedback_region_dependency_20261208.md`，**未提交**。按用户要求，由用户决定是否提交。
- **没有充分验证的方案：** 用被动读取替代 strict 读取（只在本地副本验证过，不能证明翻页、加载状态和风控检测同样安全）；任何修改页面以去掉倒计时的做法（违反安全边界，禁止）。
- **当前结论（用户 2026-12-08 决定）：**
  - 正式版保持安全暂停：strict 读取、保留已确认页、按 R1/R2 恢复、不自动 fresh_retry、不覆盖 Active、不无限重试；
  - 被动读取**不得接入采集链**，也不得用来跳过安全检查。
- **正式版行为：** 遇到倒计时，暂停为 BSK_OBSERVATION_STALE，归入 PAGE_DYNAMIC 或 BSK_CONTROL 类，等用户处理后用 `resume --confirm-jd-ok` 复用原 run 续采。倒计时消失前，续采仍可能再次暂停。

### 6.6 P5-2：分页直接跳转【已提交】【离线验证】【实机验证 L1/L2】

- **背景：** p4 续采时要从第 1 页逐页点「下一页」回到断点，每页约 10 s、约 20 次调用。断点超过约 20 页时，一段之内放不下。
- **页面依据：**
  - 京东分页栏有「到第 [N] 页」输入框，**没有确认按钮**，只能在输入框里按 Enter 提交；
  - 证据是 R3 探查时保存的真实页面 `C:\PR5R\runtime\artifacts\r3_probe\20261207T112405Z\page.html`；
  - 不猜 URL 参数，也不调用京东接口。
- **page-jump-v1 的 L1（2026-12-08，`C:\PR5R\runtime\artifacts\p5_2\l1_20261208T100149Z\l1_report.json`）：未通过（无结论）。**
  - 第 1 次拒绝：首次 strict sync 时页面在变化，用掉了唯一一次 resync。
  - 第 2 次拒绝：滚动到输入框时京东懒加载更多卡片，于是安全暂停。
  - Enter 一次都没有按，页面没有被改动。
- **page-jump-v2 的改动：**
  - **页面稳定性检查（SETTLE）：** 分别在首次读取前、滚动前、滚动后、Enter 后，用被动 `read` 读取 `[data-sku]` ID 列表；连续两次相同（数量、ID、顺序都相同）才算稳定，最多等 10 s。这只是「等待」，不替代 strict 读取。
  - **独立的同步额度：** 初始化阶段（第一次有效 strict 读取之前）和操作阶段各有 1 次 settled resync，不能互借，也不会重置。超出额度就 STOP，例如持续倒计时。
  - **Enter 最多 1 次：** 即使被拒绝也不重发。
  - **提交前核验：** 输入框里恰好是 N、搜索词和排序不变、仍在原页。
  - **到达确认：** 页码等于 N，网格中出现原先没有的商品 ID，不在加载中；再探查一次，确认页码、搜索词和排序。
  - **三种策略：**
    - `walk`：逐页翻页，默认；
    - `jump`：先跳页，失败时退回逐页翻页（FALLBACK_WALK，此时页面已确认没变）；
    - `jump-only`：跳页失败就暂停（`fallback_refused:*`），不逐页翻页，只用于专项测试。
- **L1 重测（2026-12-08，`…\l1_20261208T102345Z\l1_report.json`）：通过。**
  - B913A1S 从第 1 页跳到第 3 页，ARRIVED；
  - 初始化阶段被拒 1 次，由初始化 resync 恢复；操作阶段 resync 0 次；
  - fill "3" 核验通过，Enter 1 次；
  - 分页栏显示 3/8，搜索词与「综合」排序不变；
  - 网格从 60 张变为 30 张新 ID，重叠 0；
  - 共 31 次测试调用，加 2 次预检，跳页耗时 15.0 s。
- **L2（2026-12-09，`C:\PR5R\runtime\artifacts\p5_2\l2_20261208T120822Z\L2_acceptance_report.md`）：用户判定通过。**
  - BJ02A1C 的 run 3ac23c（**PR5R 副本**），策略 jump-only，RESUME_ACTIVE_RUN；
  - 从第 1 页跳到第 5 页，ARRIVED，27 次调用，12 s，两个阶段的 resync 都是 0；
  - 用 p4 扫描采集第 5～7 页；第 7 页 NEXT_DISABLED，整个 run COMPLETE，369 个商品；
  - 第 1～4 页文件逐字节不变；
  - 估算比逐页翻页节省约 16～28 s、40～50 次调用（基线为 ESTIMATED）。
- **测试：** `p5_page_jump_test.py` 81/81。
- **默认：** `walk`。`jump` 在 `plan --nav-strategy jump` 时存入任务；单条命令的 `--nav-strategy` 优先于任务设置。

### 6.7 Runtime 路径隔离（paths-v1）【已提交】【离线验证】【L2 实证】

- **问题：** checkpoint 里记录的是绝对路径（`collect.run_dir` 等）。复制出来的副本（如 C:\PR5R）会读到甚至写入正式 Runtime。
- **机制：** [scripts/priceradar_paths.py](../../../scripts/priceradar_paths.py) 的 `localize()`。
  - 记录的路径如果位于另一个运行包内（某个祖先目录含 `PRICERADAR_RUNTIME.json`），就映射到本运行包内的同一相对路径；
  - 不读原位置，也不改写记录。
  - 开发树（没有标记文件）中的路径不受影响。
- **接入点：** `priceradar_run_pointer`、`priceradar_run_recovery`、`priceradar_perf`、`p5p`，以及入口 `describe` 的报告路径（`ptr.rpaths.localize`）。
- **正式功能还是测试工具：** paths-v1 是**正式功能**，随 p5 发布。审计钩子守卫（scratchpad 中的 `l2_guard/sitecustomize.py`，fail-closed）**只是测试工具**，不在仓库或运行包里。
- **子进程：** p5p 启动 p5f 子进程时，运行包根目录和 PYTHONPATH 都会继承，所以守卫在 L2 中覆盖了子进程。
- **测试：** `p5_runtime_paths_test.py` 17/17。

### 6.8 跨日续采与报告修复（pages-hint-v1）【已提交】【离线验证】

用户的最终业务决策：
- L2 技术验收通过；日常巡检优先在短时间内连续完成；
- 不做大型 R4 快照完整性系统；不因跨日变化强制重采；BJ02A1C 不重采；
- 只保留必要的风险提示，并修复报告中历史页数与最新页数不一致的问题；
- 搜索结果的动态变化不作为 p5 交付的阻塞条件。

**已完成：**
- 总页数改用**最新**的提示：先用完整性结果里的 `total_pages_hint_raw`，没有时用最后一个显示了页数的页面，不再取最大值。改动在 `p5p.assess_run`、`run_pointer` 的 verify、`run_recovery`，各一处。
- `resume_risk()`（[p5p_fast_price_batch.py:291](../../../scripts/p5p_fast_price_batch.py#L291)）只生成报告提示：总页数提示有变化，或相邻两页采集相隔 ≥12 h（`RESUME_GAP_HOURS = 12`）时，生成中文提示，追加到覆盖说明和 `p10.cover()` 中。**不改变状态，也不影响调度。**
- 在真实 L2 数据上回放，结果为「7/7 页确认；提示：8 → 7；45 小时跨日续采」。
- p5p 自检新增 3 个用例。

---

## 七、BrowserSkill 技术交接

**事实来源：**
- 实际使用记录与代码 [scripts/p5_bsk_runtime.py](../../../scripts/p5_bsk_runtime.py)；
- 协议细节来自本机扩展的 `background.js`：`%LOCALAPPDATA%\Google\Chrome\User Data\Default\Extensions\hhcmgoofomhgciiibhipgmgkgnoenaoi\0.6.0_0`，这是本机协议的真实来源。

| 项 | 内容 |
|---|---|
| 安装位置 | `%USERPROFILE%\.local\bin\bsk.exe`（官方安装脚本 `irm https://raw.githubusercontent.com/Tencent/BrowserSkill/main/install.ps1 \| iex`，由用户自行安装） |
| 版本 | CLI、daemon、扩展都是 0.6.0，protocol 2.0（本次核实） |
| 启动 daemon | 运行包「启动BrowserSkill.cmd」→ `launch.ps1 -Action start-bsk` → `bsk daemon start --foreground --daemon-idle 2h --port 54100`（窗口要保持打开）。开发机上另有 `start.md` 用默认端口：`bsk daemon start --foreground --daemon-idle 2h` |
| 连接机制 | Chrome 扩展通过 WebSocket 连到 daemon 的 `ws_port`，CLI 通过命名管道连 daemon |
| 端口 | 默认 52800 位于 Windows Hyper-V 保留范围 52733～52832，可能出现 os error 10013，所以运行包用 54100。**本次核实：** 开发机上 daemon 实际在 52800 运行，扩展已连接。结论：端口是否被保留因机器和时间而异；daemon 端口和扩展连接的端口必须一致，否则 `browsers` 为空 |
| 检查 | `bsk --json status`（daemon 版本、ws_port、browsers、sessions、version_skew）；`bsk --json browsers`；sessions 在 status 中 |
| Agent Window | `bsk session start --browser <instance_id> --focus --name … --agent-name …`（代码 `start_session`）。BSK 会打开一个独立的任务窗口或标签页，**要保持可见**，标签页隐藏会导致 TAB_HIDDEN 暂停 |
| strict 协作 | `bsk cooperate sync --session S --policy strict [--save-full]` 返回 context（observation receipt）；之后每个动作或 `evaluate` 都带一个**未使用过的** context，并用 `--depends-on <selector>` 声明依赖；页面在 sync 之后变化，就返回 `permission_denied / cooperation_sync_required`（带 scope、part、field、observed_change） |
| 动作 | `evaluate`（读状态，`eval_json`）、`scroll`（`scroll_to_target`）、`fill`（填页码）、`press Enter --selector`、`click`（下一页）、`wait`、`navigate --force-navigate`、`screenshot` |
| passive read | `bsk read` / `extract list`：不需要 context，不消耗 receipt。**只在 page-jump-v2 的稳定性等待中使用**（读 ID 列表），不替代 strict 读取 |
| resync | 一次 settled resync = 等页面安静后再 sync。各模块的额度是固定的（p1：1 次；page-jump-v2：初始化和操作各 1 次） |
| session stop | `stop_session_verified`：stop 之后核实会话和 Agent Window 已释放，结果写入 `bsk_session_stop.json` |
| 空闲限制 | daemon 会结束空闲 5 分钟的会话（关闭 Agent Window）。`--daemon-idle 2h` 指 daemon 自身。用户准备好之后再开会话 |
| 首次 sync | 可能返回 "Page changed while synchronizing"，可以重试，计入初始化额度 |

**安全边界（硬性规定）：**
- 不关闭 strict 协作；
- 不使用 `--unverified`；
- 不修改京东页面（不注入脚本去掉倒计时）；
- 不自动处理验证码、滑块、登录；
- 不绕过访问控制；
- 不用未经验证的内部接口，不猜 URL 参数；
- 同一浏览器不并行控制（`.collector.lock`）；
- 无法确认结果的动作不重复提交（Enter 最多 1 次）；
- 人工处理后，必须重新 sync 拿到有效 context 再继续。

**故障排查：**

| 现象 | 检查 | 处理 |
|---|---|---|
| `status` 失败或连不上 | daemon 窗口是否开着 | 双击「启动BrowserSkill.cmd」，窗口保持打开 |
| `browsers` 为空 | Chrome 是否打开、扩展是否启用、端口是否一致 | 打开 Chrome；检查扩展；daemon 和扩展用同一端口 |
| os error 10013 | 端口落在 Hyper-V 保留范围 | 改用 54100 |
| `version_skew: true` | CLI 和扩展版本不同 | 由用户升级到同一版本 |
| TAB_HIDDEN | 任务标签页被切走或最小化 | 保持 Agent Window 可见，然后 `resume --confirm-jd-ok` |
| BSK_OBSERVATION_STALE | 页面持续变化（倒计时、懒加载） | 安全暂停；等页面稳定后由用户确认恢复；倒计时持续存在就是 R3 已知限制 |
| PROMO_MODAL_TIMEOUT | 促销弹窗没有自动消失 | 由用户自己决定是否手动关闭，然后恢复（程序不点弹窗） |
| BSK_NAVIGATION_FAILED | 会话失效或导航被拒 | 检查任务窗口；会话可能因 5 分钟空闲被关闭 |
| session not_found / session_idle_timeout | 会话空闲超过 5 分钟 | 重新开始（入口每段都会新开会话） |
| 京东验证页或登录 | 京东侧风控 | 用户亲自处理，然后 `resume --confirm-jd-ok` |

---

## 八、正式历史任务 `20261203T125453Z_ff8bc81a`（本次只读核实）

- **位置：** `C:\PR423\priceradar-v4.2.3-windows-test-full\PriceRadar-v4.2.3-Win\runtime\artifacts\workbuddy_jobs\20261203T125453Z_ff8bc81a\`
  - checkpoint：`batches\batch01\batch_checkpoint.json`（mtime 2026-12-07 04:22 本地时间）
  - 采集 run：`…\runtime\artifacts\collect_all_runs\<run_id>\`
  - 最新报告：`batches\batch01\reports\20261206T152323Z\report\`
- **输入：** `AFH 监控品项与红线价.xlsx`，sha256 前缀 `ff8bc81a0e13`，副本在 `input\upload.xlsx`；job.json 中 `scan_profile` 和 `nav_strategy` 都是 null（p4 时代没有这两项）。

| SKU | 红线（区间） | 箱规（Excel） | 状态 | 已确认 / 总页数 | 下一页 | 商品数 | 宽筛低价候选（P1/P2） | 看板区间 / 待确认 | Active Run |
|---|---|---|---|---|---|---|---|---|---|
| B913A1S | 89.00（69～89） | HT，清风1层200张/包*20擦手纸，1层，200张/包，20/箱 | COMPLETE | 7 / 7 | — | 394 | 105（9/96） | 1 / 3 | `20261203T130731Z_collect_3bbcf1`（NEXT_DISABLED） |
| B913A | 127.00（107～127） | HT，1层三折200张擦手纸，1层，200张/包，20/箱 | COMPLETE | 16 / 16 | — | 907 | 92（28/64） | 1 / 1 | `20261203T131300Z_collect_fb886d`（12 页被杀后由 p4 接入，从第 13 页续完） |
| B913AC | 100.00（80～100） | HT，1层三折200张擦手纸，1层，200张/包，20/箱 | STOPPED_ACCESS，**已搁置**（20261206T151912Z，用户搁置） | 0 / 未知 | — | 0（Active） | 0 | 报告显示 1 / 12* | `20261206T143033Z_collect_c16ba8`（BSK_NAVIGATION_FAILED，空 run） |
| BJ02A1C | 118.00（98～118） | JRT，原木纯品3层平纹200米珍宝卷纸，3层，200米/卷，12/箱 | PARTIAL（NO_PROGRESS `resume_cannot_advance:click_failed`） | 4 / 8 | **5** | 239 | 49（4/45） | 1 / 0 | `20261206T152019Z_collect_3ac23c` |
| BJ00AB | 108.00（88～108） | JRT，舒柔纯品3层平纹180米珍宝卷纸，3层，180米/卷，12/箱 | NOT_RUN | 0 | — | 0 | — | 0 / 0 | — |

\* 正式 p4 报告里，B913AC 显示「已搁置，确认 0 页」，但商品数为 561、区间 1、待确认 12。原因是 **p4 报告会把历史 attempt 的候选一起显示**（标为「来自早先尝试」）。p5 R2 改为只显示 Active Run 的数据。装上 p5 后重新出报告，B913AC 会显示 0，直到接管为止。这是预期变化，要提前告诉用户。

**B913AC 历史 run**（目录都在 `collect_all_runs\` 下，记录在 entry 的 `attempts`）：

| run | 确认页数 | 商品 | 停止原因 |
|---|---|---|---|
| `20261205T093836Z_collect_9fa347` | 9 | 528 | 第 10 页 BSK_OBSERVATION_STALE |
| `20261205T095358Z_collect_78644f` | **10** | **561** | 第 11 页 PROMO_MODAL_TIMEOUT |
| `20261205T100340Z_collect_7223fd` | 8 | 458 | NO_PROGRESS，然后 BSK_OBSERVATION_STALE |
| `20261206T143033Z_collect_c16ba8` | 0 | 0 | BSK_NAVIGATION_FAILED（**当前 Active**） |

- **为什么选 78644f：** 它在三个有效候选中页数最多（10 页，下一页 11），核验干净。用户 2026-12-07 选定它作为将来接管的对象，其他 run 必须保留。
- **是否已接管：** 正式环境**没有**。只在 C:\PR5R（2026-12-07）和 C:\PR5U、C:\PR5V（2026-12-09）这些副本上演练过。
- **以后的恢复方式：** 装 p5 后，由用户授权：先 `takeover` 预览，再 `--run …78644f --execute`，然后 `undefer --skus B913AC`，再 `run`。

**BJ02A1C：**

| 环境 | 状态 |
|---|---|
| **正式环境** | PARTIAL，4/8 页，239 个商品，下一页 5，Active 3ac23c（`pages_confirmed=4`）。访问闸门 BLOCKED，原因就是这个 SKU 的分段「没有新增确认页面」（p4 续采点击失败） |
| **L2 副本（C:\PR5R）** | 同一 run 复制后，在 2026-12-08/09 跳到第 5 页，采完第 5～7 页，变为 COMPLETE 7/7，369 个商品。当时京东只剩 7 页（12-06 时是 8 页）；第 5 页与 12-06 的第 1～4 页重叠 60%，属于跨日排名变化 |
| **正式 Runtime 是否受影响** | **没有**（摘要 13e729ee37baf633 不变，本次复核一致）。L2 全程开着审计守卫，守卫日志为空 |
| **以后** | 用户决定不重采。装 p5 后，正式任务的 BJ02A1C 会判为 RESUME_ACTIVE_RUN，从第 5 页继续（用的是当时的京东结果）。也可以在新的五 SKU 验收任务中重新完整采集，见第十一章 |

---

## 九、测试体系

完整命令见 RUNBOOK，证据索引见 TEST_EVIDENCE。

| 测试 | 位置 | 覆盖 | 最近结果 |
|---|---|---|---|
| p1 观察失效 | `scripts/fixtures/bsk_observation_stale_test.py` | resync、STALE 停止码、session stop | 38/38 |
| p2 促销弹窗 | `fixtures/bsk_promo_modal_test.py` | 有限等待、弹窗与验证的区分 | 33/33 |
| p3 SKU 精确匹配 | `fixtures/sku_exact_match_test.py` | sku-exact-v1、看板与待确认 | 29/29 |
| p4 分段恢复 | `fixtures/segment_recovery_test.py` | 分段、RUN_AGAIN、接入被杀进程 | 36/36 |
| 协作同步 | `fixtures/bsk_cooperation_sync_test.py` | establish_control、sync | 33/33 |
| 卡片出现记录回放 | `fixtures/card_occurrence_fix_replay.py` | 真实 run 回放 | 23/23（含 34 项集成） |
| 卡片价格集成 | `fixtures/card_price_integration_offline.py` | p3a、p5b、p5d 自检回归 | PASS |
| 模块自检 | `p5f --self-check`、`p5g`、`p5n`、`p5p`、`p10_band_report`、`priceradar_sku_exact.py`、`priceradar_model_match.py` | 各模块离线自检 | PASS |
| P5-1 扫描 | `fixtures/p5_scan_profile_test.py` | fast 与 p4（JdSim），以 2b6ad61 为 p4 基线 | 204/204（**需要 git 仓库**） |
| P5-0 性能 | `fixtures/p5_perf_test.py` | perf 结构、幂等、汇总 | 18/18 |
| R1/R2 | `fixtures/p5_run_pointer_test.py` | 决策矩阵、takeover、journal、8 个真实 run 副本 | 57/57（约 4 分钟） |
| fast 错误证据 | `fixtures/p5_fast_error_evidence_test.py` | 失败证据与 strict 不被破坏 | 23/23 |
| P5-2 跳页 | `fixtures/p5_page_jump_test.py` | v2 状态机、walk/jump/jump-only、任务设置 | 81/81 |
| 路径隔离 | `fixtures/p5_runtime_paths_test.py` | paths-v1、describe 报告路径 | 17/17 |
| 补丁升级 | `packaging/windows-v4.2/patch_p5/*` 在 C:\PR5U、C:\PR5V 演练 | 升级、诊断、兼容、幂等、接管、回滚 | 通过（证据在 `C:\PR5V\evidence\`） |
| Mac 离线套件 | `bash packaging/macos-v4.2.3-p4/tests/run_offline_suite.sh` | Mac 包 | 历史通过（2026-12-05） |

**本次审计重跑的结果**（隔离沙箱 `C:\PRH1`，源码 c904927）：见 `PRICERADAR_TEST_EVIDENCE.md` 第 1 节，以那里的实际数字为准。

**需要注意的测试问题：**
- `p5_scan_profile_test` 依赖 git 和提交 2b6ad61，在没有 `.git` 的沙箱里会少 1 项（190/191 这类结果），不是代码问题。
- `p5_runtime_paths_test` 默认读取 `C:\PR5R\runtime\artifacts\p5_2\l2_20261208T120822Z\backup`；`p5_run_pointer_test` 和 `p5_page_jump_test` 读取 C:\PR5R 中的真实 run 副本，只读。**删除 C:\PR5R 会让这三组测试无法运行。**
- 自检会在 `artifacts/` 下写入合成 run，见下文「测试写入」。回归应在沙箱里跑（RUNBOOK 中的 `regress.ps1` 方式）。
- 「只在模拟中通过、没有实机证明」的功能：
  - fast 整页的回退率；
  - fast 在深页的表现；
  - 跳页在页数 > 8 时的表现；
  - jump 失败后 FALLBACK_WALK 的实机行为；
  - takeover 在正式环境的执行；
  - 补丁在正式机器上的安装；
  - WorkBuddy 中 CIM 进程检查是否会被拦截。

**测试写入：** `p5f --self-check` 每次会在 `artifacts/collect_all_runs` 生成约 14 个合成 run。p5b、p5d 自检会写 `sku_jobs`、`batch_jobs`，并改写 `_tmp_batch_checks`、`_tmp_excel_checks` 里的 7 个 xlsx。所以要在沙箱里跑，或者测试前后对 `artifacts/` 做哈希对比。

---

## 十、Windows p5 正式交付状态（本次核实）

| # | 项 | 状态 |
|---|---|---|
| 1 | 最小报告修复 | ✅ 已完成，已提交（pages-hint-v1 + resume_risk） |
| 2 | 版本号 | ✅ payload 中 `VERSION` 和 `PRICERADAR_RUNTIME.json` 都是 4.2.3-p5（build release，source_commit c904927）；Skill 要求 4.2.3-p5 |
| 3 | 全量离线回归 | ✅ 提交前通过；本次审计在 C:\PRH1 重跑，见 TEST_EVIDENCE |
| 4 | 本地 Git commit | ✅ c904927 |
| 5 | Git tag | ✅ `v4.2.3-p5`，只在本地 |
| 6 | Windows 增量升级包 | ✅ 已生成 |
| 7 | Skill ZIP | ✅ 已生成 |
| 8 | 更新脚本 | ✅ `更新到v4.2.3-p5.cmd` → `payload/update.ps1` |
| 9 | 自动备份与回滚 | ✅ `patch-backup-4.2.3-p4-<stamp>`，`回滚到v4.2.3-p4.cmd` |
| 10 | 独立副本演练 | ✅ C:\PR5U、C:\PR5V |
| 11 | 历史任务兼容 | ✅ compat_check 只读；1151 个数据文件逐字节不变 |
| 12 | SHA256 | ✅ 见下表（本次重新计算，一致） |
| 13 | 用户安装说明 | ✅ `更新说明.md` |
| 14 | 五 SKU 验收提示词 | ✅ `五SKU正式验收提示词.md` |

交付目录：`C:\Users\tianz\Desktop\love\jasmineskill\priceradar\delivery\priceradar-v4.2.3-p5-windows-patch\`（**未跟踪，未提交**）

| 文件 | 字节 | 生成时间（本地） | SHA256 |
|---|---|---|---|
| `priceradar-v4.2.3-p5-windows-patch-from-4.2.3-p4.zip` | 303215 | 2026-12-09 02:35:42 | `4f913f4576701eab2bf4fe149882aa48aa5a6e7018d32baee65b6def2c981593` |
| `priceradar-workbuddy-skill-v4.2.3-p5-windows.zip` | 10939 | 2026-12-09 02:35:42 | `e4dfd57ba66903be3453f42eb64749d1d66de3822b9beaf8547c2251a2ad3ff3` |
| `更新说明.md` | 5524 | 2026-12-09 02:21:08 | `d6a718555d1284aee85cfc415ace12fd4c775e554d35b8df20a79905d4bd4b43` |
| `五SKU正式验收提示词.md` | 3778 | 2026-12-09 02:27:58 | `cbdd39001967daf3ccd58bf2723c9acb98b149209543a5bbf6504c57ad65f74d` |
| `SHA256SUMS.txt` / `build_info.json` | 236 / 1310 | 2026-12-09 02:35:42 | — |

**交付条件：** 具备。离线验证和副本演练都完成了。

**剩余工作（全部需要用户执行或授权）：**
1. 用户在正式机器上安装 p5，替换 Skill；
2. 正式五 SKU 实机验收；
3. 决定是否把交付目录和本交接目录提交到 Git、是否 push；
4. 正式任务中 B913AC 的接管与 BJ02A1C 的续采，是否做、何时做，由用户决定。

---

## 十一、正式五 SKU 业务验收方案（只是方案，未执行）

**提示词：** `delivery\priceradar-v4.2.3-p5-windows-patch\五SKU正式验收提示词.md`，要点：
- 新建独立任务，不恢复、不接管历史任务；
- 红线和箱规从本次上传的 AFH Excel 读取，与印象中的数值（89/127/100/118/108）不同时只指出差异；
- 建立任务时加 `--skus B913A1S,B913A,B913AC,BJ02A1C,BJ00AB --scan-profile fast --nav-strategy jump`，之后的命令不再加，也不用 `jump-only`；
- 严格串行；每段 4 页 / 330 s / 480 s 由程序控制；
- 返回 RUN_AGAIN 时继续 `PR run --job`，且不加 `--confirm-jd-ok`；
- 遇到验证码、滑块、风控、倒计时或 ASK_USER_THEN_RESUME，立即暂停并出阶段报告；用户处理后才执行 `resume --confirm-jd-ok`，并核对是否为 RESUME_ACTIVE_RUN；
- 遇到 ASK_USER_DECIDE_RECOVERY 时列出选项，由用户选择；
- 交付：HTML、XLSX、CSV、待确认 CSV、各 SKU 的 sku_match_audit、perf_summary（批次和任务）、过程记录、固定提示语。

**判定建议：**

| 结论 | 条件 |
|---|---|
| **通过** | 5 个 SKU 都到 COMPLETE（末页证据 NEXT_DISABLED）；每次暂停都由人确认后恢复，恢复为 RESUME_ACTIVE_RUN 且没有重复页；看板、待确认和审计文件齐全，数字一致；perf_summary 存在；没有自动重采、没有覆盖 Active、没有处理验证码；正式旧任务没有被改动 |
| **部分通过** | 某个 SKU 因 R3 倒计时、京东验证或 BSK 控制问题多次暂停，未能完成，但暂停、恢复、断点和报告行为都正确；fast 大量回退到 p4，但结果正确；jump 回退为逐页翻页，但页面核验正确 |
| **已知且可接受** | 倒计时引起的暂停（R3）；跨日续采提示；fast 回退；页数因京东动态变化不同；示例红线与表格不同（以表格为准） |
| **必须阻止交付** | 重复采页或漏页但被判为 COMPLETE；Active Run 被失败的 run 覆盖；未经人工确认就自动恢复或重采；Enter 重复提交或页码错位后继续采集；报告候选与审计不一致；写入了正式旧任务或其他运行包；没有暂停就绕过了验证 |

**能否默认启用：**
- **Fast：** 不建议现在默认。实机只验证了 2 页 CONFIRMED_FAST、1 页回退，需要五 SKU 验收的 perf 数据（回退率、耗时）来支持。
- **Jump：** L1/L2 证明了机制，但只覆盖 8 页以内。如果五 SKU 验收中各次续采都 ARRIVED，可以考虑让 `resume` 默认用 jump（失败时回退逐页翻页）。这需要用户决定。

**退回 p4 保守方式：**
- 新任务 `plan` 时不加这两个参数（默认就是 p4 + walk）；
- 已建任务可以在单条命令上用 `--nav-strategy walk` 覆盖；
- 要整体回退，用 `回滚到v4.2.3-p4.cmd`。

---

## 十二、p6 价格优先采集（见 `PRICERADAR_P6_ROADMAP.md`）

**结论先行：**
- 当前代码中**没有**价格排序或价格区间筛选的实现。
- 已有的只是防护：page-jump 要求排序为「综合」，否则 STOP；run_pointer 核验时拒绝带 `psort` 的 URL。
- 卡片字段本来就是一次批量读出的，所以「只读页首、页尾价格」**不能**减少 BSK 调用（2026-12-06 审查）。真正的成本在 sync、滚动和翻页。
- p6 的收益只能来自「少访问页面」，而这依赖京东排序或筛选的实际行为。这些都没有验证。

---

## 十三、已知问题与技术债

| 编号 | 描述 | 首次出现 | 影响 | 相关代码 | 证据 | 状态 | 临时办法 | 推荐 | 阻塞 p5 | 纳入 p6 | 优先级 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| I-01 | 持续倒计时使 strict 读取被拒 | 2026-12-03 弹窗；12-05/06 内联 | 采集暂停，需人工恢复 | `p5_bsk_runtime.read_search_state` | r3_probe、r3b_local、real_bsk060_countdown_refusal fixture | 冻结（BLOCKED_BY_BSK_LIMITATION） | 安全暂停加 R1 续采 | 由用户决定是否向 BSK 提交反馈；等 BSK 修复 | 否 | 否 | 高（业务影响） |
| I-02 | BSK 依赖区域在普通 div 链上扩大为整页 | 2026-12-07 | 与 I-01 同源；懒加载也会触发拒绝 | 同上，page_jump SETTLE | r3_probe probe_report | 已知 | settle 加有限 resync | 同 I-01 | 否 | 否 | 中 |
| I-03 | 页面动态加载（30→60 张卡片） | 2026-12-06 | p4 在第 2 轮读取时恢复观察约 3 s | 扫描、跳页 | perf 数据（65 次恢复中 51 次在第 2 轮） | 已缓解（fast / settle） | — | — | 否 | 否 | 低 |
| I-04 | Fast 全量实机验证不足 | 2026-12-06 | 无法决定是否默认启用 | `collect_one_page_bsk` fast 分支 | PR5L 6808fa | 部分验证 | 默认 p4 | 五 SKU 验收收集回退率 | 否 | 否 | 中 |
| I-05 | screen_min 取 min(主价, 灰价)，口径宽松 | 2026-11 | 灰价较低时会多出候选（要人工核验） | `p5n.screen` | 代码 | 业务口径，未改 | 人工核验 | 由用户决定是否改口径 | 否 | 可能 | 中 |
| I-06 | 跨日续采导致排名或页数变化 | 2026-12-09 L2 | 断点前后可能漏看商品 | `resume_risk` | L2 报告 | 已接受，只做提示 | 报告提示 | 业务上尽量当天完成 | 否 | 否 | 低 |
| I-07 | WorkBuddy 命令约 600 s 超时 | 2026-12-03 | 长采集被杀 | p4 分段 | B913A 第 13 页 | 已解决（分段 + 接入） | — | — | 否 | 否 | — |
| I-08 | 分段恢复：深断点逐页翻页放不进一段 | p4 | SEGMENT_RESUME_TOO_DEEP | `p5f`、page_jump | 设计推算 | p5 用 jump 缓解（只在 8 页内实测） | jump | 验收中验证深页 | 否 | 否 | 中 |
| I-09 | 历史路径兼容（副本、迁移） | 2026-12-08 | 副本读写正式数据 | paths-v1 | runtime_paths 测试 | 已解决 | — | — | 否 | 否 | — |
| I-10 | Mac 实机验证不足 | 2026-11-25 | Mac 线没有实机成功证据 | packaging/macos | 交付清单 | 冻结 | — | Windows 验收后移植 p5 | 否 | 否 | 中 |
| I-11 | Windows 正式五 SKU 验收未做 | — | p5 正式结论 | — | — | 待用户执行 | — | 按第十一章执行 | **是（p5 正式结论）** | 否 | 高 |
| I-12 | 价格升序或原生区间筛选：假设未验证 | 2026-12-06 讨论 | p6 收益不确定 | 无代码 | 无 | 未开发 | — | 见 P6 路线 | 否 | 是 | p6 |
| I-13 | 正式 p4 报告把历史 attempt 候选算进未完成 SKU（B913AC 显示 561 个商品，但 0 页） | p4 | 装 p5 后数字会变化，可能引起误解 | `p10.load_wide`（p5 已改） | 正式最新报告 | p5 已修 | 告知用户 | — | 否 | 否 | 低 |
| I-14 | 正式访问闸门为 BLOCKED（BJ02A1C） | 2026-12-06 | 正式任务的 run 被拒 | `access_gate.json` | 本次读取 | 等用户 | `resume --confirm-jd-ok` | 由用户决定 | 否 | 否 | 低 |
| I-15 | `p5_scan_profile_test` 依赖 git；路径、跳页、run_pointer 测试依赖 C:\PR5R | 2026-12-07 | 换机器或删除 PR5R 后测试无法运行 | fixtures | — | 已知 | 在仓库内跑；保留 PR5R | 把所需 run 副本整理为 fixtures | 否 | 可选 | 低 |
| I-16 | 运行包里的 `priceradar_tools.py` 只在 `packaging/windows-v4.2/runtime/scripts/`，不在 `scripts/` | v4.2.3 | 开发树里没有 `doctor` 命令 | 打包 | — | 已知 | — | — | 否 | 否 | 低 |
| I-17 | `.gitignore` 没有排除 `*.xlsx`；部分 delivery 和 dist 含真实公开搜索数据 | — | 推送到公开仓库有风险 | .gitignore | 本次扫描 | 由用户判断 | 不提交真实 Excel | 由用户决定 | 否 | 否 | 低 |

---

## 十四、Cursor 接手指南

详细提示词见 `CURSOR_FIRST_PROMPT.md`，要点如下。

1. **打开目录：** `C:\Users\tianz\Desktop\love\jasmineskill\priceradar`
2. **先读的文档：** 本目录 8 个文件 → `packaging/windows-v4.2/skill/SKILL.md` → `packaging/windows-v4.2/patch_p5/更新说明.md` → `README.md`（早期阶段说明，部分已过时）。
3. **先读的源码：**
   1. `scripts/p10_skill_entry.py`
   2. `p5p_fast_price_batch.py`
   3. `priceradar_run_pointer.py`
   4. `p5f_collect_all_links.py`（`run_collect_all`）
   5. `p5_bsk_runtime.py`（`read_search_state`、`collect_one_page_bsk`、`turn_to_next_page`）
   6. `priceradar_page_jump.py`
   7. `p10_band_report.py`
   8. `priceradar_sku_exact.py`
4. **确认 Git 基线：** `git rev-parse HEAD` 应为 `c9049279f991905afe1e374358123624e52da6e2`；`git tag` 中有 `v4.2.3-p5`；`git status` 只有未跟踪的 delivery 和 docs/handover。
5. **检查环境：** `.venv\Scripts\python.exe --version` 为 3.12.4；`bsk --json status` **只读**。
6. **离线测试：** 见 RUNBOOK 第 3 节，用沙箱方式运行。
7. **不能修改：** `C:\PR423\**`（正式 Runtime 和数据）、`%LOCALAPPDATA%\PriceRadar\runtime_home.txt`、`C:\PR5R`、`C:\PR5L`、`C:\PR5U`、`C:\PR5V` 中的证据目录、仓库中已提交的 `delivery/` 历史交付。
8. **不能碰的正式数据：** 任务 `20261203T125453Z_ff8bc81a`、`20261202T135421Z_ff8bc81a`、`access_gate.json`、正式 `collect_all_runs`。
9. **p6 分支：** 用户授权后执行 `git switch -c p6/price-first v4.2.3-p5`。
10. **独立测试环境：** 把正式 Runtime 完整复制到一个**短路径**的新目录（如 `C:\PR6T`，注意 MAX_PATH），把仓库的 `scripts/` 覆盖进去，并把 VERSION 改为 `*-test`。依靠 paths-v1 隔离；实机测试时加审计守卫（见 RUNBOOK 第 6 节）。
11. **BrowserSkill：** 只做只读的 `status` 和 `browsers`。开会话或访问京东都要用户授权，并由用户确认京东页面正常。
12. **提交审查：** 每轮结束提交一份报告：改了哪些文件、`git diff --stat`、测试命令与实际输出、是否触碰正式环境（附正式 Runtime 摘要前后对比）、证据路径、未完成项。由 ChatGPT 审查。

**协作约定：**
- ChatGPT 负责规划和生成提示词；Cursor 执行；用户授权实机操作和正式环境的修改。
- Cursor 不扩大范围，每轮提交真实证据，不自行进入下一阶段。
- Cursor 不修改正式 Runtime、不恢复历史业务任务、不 push。

**Cursor 接手后的第一项任务（建议）：**
- 只读复核：按 `CURSOR_FIRST_PROMPT.md` 核对 Git 基线和本交接的关键事实，在沙箱跑一次离线回归并报告结果。
- 然后等待两件事：用户完成 p5 安装和五 SKU 正式验收，或者 ChatGPT 下达 p6 阶段 0（页面只读探查方案）的提示词。

---

## 十五、本次审计无法核实的内容

- Mac 的硬件与系统版本、实际安装的版本、2b6ad61 提交说明「mac刚成功运行」的具体含义。
- WorkBuddy 中实际安装的 Skill 版本，以及 WorkBuddy 的工作空间设置。
- 正式机器上 BSK 用哪个端口启动（开发机与正式机是同一台电脑；本次 daemon 在 52800，但运行包启动器用 54100。用户平时用哪种方式启动，没有记录）。
- 远端 `origin` 的实时状态：没有执行 `git fetch`，与远端的比较基于本地记录的 `origin/main`。
- 历史早期阶段（P1～P4、P5-A～E）的实测细节，只能依据 README 和提交说明，没有逐项复现。
