# PriceRadar v4.0.0 Windows 交付包 · 离线验收报告

- 日期：2026-11-23
- 范围：交付包结构、独立目录安装、Excel 解析、离线报告、20 元区间边界、暂停/恢复入口、路径与编码、隐私
- **本轮没有访问京东，没有运行新的商品搜索，没有启动 BrowserSkill 后台。**
- **本机未安装 WorkBuddy：技能导入、附件路径、命令超时、HTML 预览均未做平台端到端验收。**

## 结论

| 项目 | 结果 |
| --- | --- |
| 离线验收（52 项） | **全部通过** |
| 平台端到端（WorkBuddy 导入 → 上传表格 → 京东实时搜索） | **未验证，待接收端实机确认** |

## 交付物

| 文件 | 大小 | 用途 |
| --- | --- | --- |
| `priceradar-v4.0.0-windows-full.zip` | 40,159,784 字节（38.3 MB） | 完整 Windows 部署包（运行包 + 技能包 + 说明 + 示例） |
| `priceradar-workbuddy-skill-v4.0.0-windows.zip` | 6,909 字节 | WorkBuddy 技能导入包（与完整包内的副本相同） |
| `PriceRadar-v4.0.0-Windows安装说明.md` | 8,766 字节 | 中文安装使用说明（与包内《安装说明.md》相同） |
| `PriceRadar-v4.0.0-示例-商品红线监控.xlsx` | 6,687 字节 | 示例输入表格 |
| `PriceRadar-v4.0.0-离线示例报告.html` / `.xlsx` | 27,632 / 12,433 字节 | 离线示例报告（历史数据回放，非实时价格） |
| `SHA256SUMS-v4.0.0-windows.txt` | — | 以上文件与本报告的 SHA256 |

v1、v2、v3 的所有文件均未改动。

## 包结构

```
PriceRadar-v4/
├─ 安装说明.md
├─ 第1步-安装.cmd            首次安装（建 .venv、离线装依赖、登记位置、环境检查）
├─ 第2步-环境检查.cmd        只读检查，不访问京东、不启动 BrowserSkill
├─ 启动BrowserSkill.cmd      缺失时显示官方安装命令，用户输入 Y 才安装；已装则在 54100 端口前台启动
├─ 离线演示报告.cmd          用自带样本生成报告并打开
├─ 打开最新报告.cmd
├─ WorkBuddy技能包/
│  ├─ priceradar-workbuddy-skill-v4.0.0-windows.zip   第一层：SKILL.md、references/
│  └─ priceradar/                                      同内容未压缩副本（导入方式不符时备用）
└─ runtime/                   程序目录（建议设为 WorkBuddy 工作空间）
   ├─ scripts/  13 个巡检模块（与开发项目当前文件逐字节相同）+ priceradar_tools.py
   ├─ tools/    install.ps1、launch.ps1（UTF-8 BOM，兼容 Windows PowerShell 5.1）
   ├─ wheels/   离线依赖 8 个（playwright 1.64.0、openpyxl 3.1.5 等，支持 64 位 Python 3.12–3.14）
   ├─ config/products/b913a.json、templates/batch_sku_input_template.xlsx
   ├─ samples/  示例表格、2 个 SKU 的最小历史样本（B702A 完整、E706A 访问受限）、离线示例报告
   ├─ inbox/    拿不到附件路径时放表格
   └─ requirements.lock.txt、MANIFEST.json（57 个文件的 SHA256）、VERSION、PRICERADAR_RUNTIME.json
```

不含：`.git`、`.venv`、`artifacts/`、历史 483 条采集数据、截图、`browser_profiles`、Cookie、`start.md`、旧版本包、`__pycache__`。
历史样本已删去截图、本机路径、BrowserSkill 实例号和会话号；构建时对全部文件（含 xlsx 内部 XML）做了用户名 / 本机路径 / 邮箱扫描，未命中。

## 独立目录验收

- 验收目录：`%TEMP%\PriceRadar 验收 P11\20261123T004952Z\安装 位置A（Expand-Archive）\`（含中文、空格、全角括号）
- 运行环境中移除了开发项目 `.venv` 及项目路径；`LOCALAPPDATA` 指向临时模拟目录，未写入本机真实定位文件。
- 新 `.venv` 基于系统 Python 3.12.4 建立，`pyvenv.cfg` 不引用开发项目。

| # | 要求 | 验收项 | 结果 |
| --- | --- | --- | --- |
| 9 | ZIP 结构与清单 | 单一顶层目录；CRC；禁止内容；必需文件；中文名 UTF-8 标记；样本仅 2 个 SKU；技能包第一层 SKILL.md；SKILL.md 头部；内外技能包一致 | 通过 |
| 9 | 解压 | Expand-Archive、Windows 资源管理器解压引擎（Shell.Application）各解压一次：68 个文件齐全，中文名正确，逐文件哈希一致 | 通过 |
| 1 | 模块与依赖齐全 | 首次安装 16 秒完成，依赖全部来自离线 wheels；环境检查「基本运行」全部通过：文件完整（MANIFEST）、路径、Python、.venv、依赖版本、可写、示例、定位文件、入口 `status`、采集模块 `p5f --help` 可加载、区间自检 | 通过 |
| 2 | 示例 Excel 解析 | 经 SKILL.md 中的原样命令行 `plan`：本批 B702A 103、E706A 112、B913A 127、B913AC 100、B913A1S 89；BJ02A1C、Z915A 留后续批次；缺红线、单位为「包」、禁售 3 行单列原因 | 通过 |
| 3 | 历史样本生成 HTML | 离线演示：416 个商品，19 个区间候选，E706A 标为未完整覆盖，页面带「离线回放」标识 | 通过 |
| 3 | 样本精简无损 | 精简样本与原始完整采集目录（复制出来后）回放的 167 个宽候选逐条一致（价格、是否在区间、优先级） | 通过 |
| 4 | 20 元边界 | 真实数据：B702A 红线设为已观测价 102.9 → 该商品不展示；E706A 红线设为 25.78 → 价 5.78（= 红线−20）展示；区间自检（80 / 79.99 / 99.99 / 100、下界截到 0、小数、拒绝浮点）通过 | 通过 |
| 5 | HTML / Excel / CSV 数量一致 | 离线示例 19 = 19 = 19 = 汇总 19；边界测试 12 = 12 = 12 = 12；每行均满足 `max(0, 红线−20) ≤ 价 < 红线`，区间下界列正确 | 通过 |
| 6 | 暂停与恢复入口 | 未确认时 `run` 拒绝（退出码 3）；模拟访问限制后 `status` 给出 ASK_USER_THEN_RESUME 和原因；暂停中 `run --confirm-jd-ok` 拒绝；`report` 出阶段报告；`resume` 未确认时拒绝且断点不变；确认后 `resume` 到达浏览器检查（BrowserSkill 指向不存在路径时明确提示，断点不变，未采集）；未完成时 `next` 拒绝；`defer` 后 `next` 取出剩余 2 个 SKU；`status` 列出任务 | 通过 |
| 7 | 中文路径、空格、编码 | 安装目录含中文、空格；表格名 `客户 it's 表（示例）.xlsx` 经单引号转义后原样识别；双击入口 `.cmd` 在该路径运行正常；HTML 为 UTF-8，CSV 带 BOM | 通过 |
| 8 | 不写入开发项目 | 开发项目 `artifacts/` 42,589 个文件验收前后大小与修改时间完全一致；git 状态不变；安装后运行目录及全部生成结果不引用开发项目路径 | 通过 |
| — | 失败如实报告 | 路径含 `&`：安装失败并说明原因；无 Python：安装失败并给出下载地址，且不写定位文件；程序文件被改：环境检查不通过；BrowserSkill 缺失：明确提示，未经同意不安装 | 通过 |

本机现状（仅记录）：Chrome 已安装；BrowserSkill 0.4.1 已安装；后台未运行（本轮未启动）。

## 必须在 WorkBuddy 实机上确认

1. 「上传技能」能否直接接受本技能 zip（第一层 SKILL.md）；不接受时改用未压缩的 `priceradar` 文件夹。
2. 技能是否在「上传表格 + 查破价」时被触发；WorkBuddy 是否用 PowerShell 执行 SKILL.md 的命令行，权限确认如何弹出。
3. 上传附件在本机的实际路径是否出现在对话中；拿不到时 `inbox` 回退是否顺畅。
4. 单次命令最长约 20 分钟是否会被平台超时中止（中止后按「暂停」流程处理，已离线验证）。
5. `report_html` 能否在 WorkBuddy 内预览或点击打开；不能时用 `Invoke-Item` 或「打开最新报告.cmd」。
6. BrowserSkill 官方安装脚本、Chrome 扩展安装与连接，以及端口 54100 在接收端是否可用。
7. 一次真实京东搜索（需用户本人确认京东搜索正常后进行）。

## 其他说明

- 打包的 13 个巡检模块来自开发项目**当前工作区**（基于提交 437f7be；其中 `p5_bsk_runtime.py`、`p5f_collect_all_links.py` 有未提交修改，`p10_*`、`p5n`、`p5p`、`priceradar_upload_input.py` 尚未纳入 git）。与 P10 离线验收时使用的是同一批文件。
- 搜索算法、型号匹配、红线比较未修改。新增的只有 `priceradar_tools.py`（环境检查 / 登记 / 离线演示 / 打开报告）和安装、启动脚本。
- 复现：`.venv\Scripts\python.exe scripts\p11_build_delivery.py --wheels <wheels目录> --rebuild`，`.venv\Scripts\python.exe scripts\p11_delivery_acceptance.py`。
