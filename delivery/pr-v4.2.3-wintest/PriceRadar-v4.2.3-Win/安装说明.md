# PriceRadar v4.2.3 京东价格巡检 · Windows 测试版安装与使用说明

PriceRadar 帮你按一份「商品红线监控」Excel，在京东搜索每个商品，把**低于红线 20 元以内**的搜索结果整理成一份网页报告。

你需要做的只有：装一次、在 WorkBuddy 里上传表格、遇到京东验证时自己点一下。**不需要写任何命令。**

> **这是 v4.2.3 Windows 测试版**，程序与 macOS v4.2.3 相同：包含 v4.2.1 的采集锁修复和 v4.2.2 的 BrowserSkill 协作同步修复，新增一个不访问京东的「文件写入诊断」（见第三节末尾）。它用于和 Mac 对照测试，不替换正式的 v4.0.0 交付包。
>
> **和已装的 v4.0.0 并存时**：两个版本各自在自己的文件夹里，互不覆盖，巡检记录也各自保存。但 WorkBuddy 技能通过 `%LOCALAPPDATA%\PriceRadar\runtime_home.txt` 找程序，**最后一次运行「第1步-安装.cmd」的那个版本生效**。想换回 v4.0.0，就在 v4.0.0 的文件夹里再双击一次它的「第1步-安装.cmd」，并在 WorkBuddy 中换回 v4.0.0 技能。

---

## 一、准备（约 15 分钟，只做一次）

需要：

| 东西 | 说明 |
| --- | --- |
| Windows 10 / 11（64 位） | |
| Google Chrome | 日常用的那个就行，需要在里面登录京东 |
| Python 3.12（64 位） | 下面第 1 步教你装 |
| WorkBuddy | 已安装并能登录 |
| 安装包 `priceradar-v4.2.3-windows-test-full.zip` | 发包方给你的文件 |

### 第 1 步：安装 Python 3.12（已装过可跳过）

1. 打开 <https://www.python.org/downloads/windows/>，下载 **Python 3.12.x – Windows installer (64-bit)**。
2. 双击安装，**勾选最下面的「Add python.exe to PATH」**，然后点「Install Now」。
3. 装完点「Close」。

### 第 2 步：解压安装包

1. 在安装包上**右键 →「全部解压缩」**，选一个位置，例如 `D:\` 或「文档」。
   - 不要直接双击打开 zip 后运行里面的文件，那样没有真正解压。
   - 路径里可以有中文和空格，但不要有 `& % ! ^` 这几个符号。
   - 位置要**短**：最好直接解压到 `D:\` 或 `C:\PriceRadar`。程序文件夹（`…\runtime`）的完整路径超过 100 个字符时，安装会停下并提示，因为巡检任务里的深层文件会超出 Windows 260 字符的路径上限。
2. 解压后得到 `PriceRadar-v4.2.3-Win` 文件夹，里面能看到：

```
PriceRadar-v4.2.3-Win
├─ 安装说明.md                    ← 就是本文件
├─ 第1步-安装.cmd
├─ 第2步-环境检查.cmd
├─ 启动BrowserSkill.cmd
├─ 离线演示报告.cmd
├─ 打开最新报告.cmd
├─ WorkBuddy技能包\priceradar-workbuddy-skill-v4.2.3-windows-test.zip
└─ runtime\                       ← 程序本体（不用打开）
```

以后**不要移动或改名** `PriceRadar-v4.2.3-Win` 文件夹；如果移动了，再双击一次「第1步-安装.cmd」即可。

### 第 3 步：双击「第1步-安装.cmd」

会弹出一个黑色窗口，自动完成：检查位置 → 找到 Python → 建立独立运行环境 → 安装依赖（用安装包自带的离线文件，一般不需要联网）→ 环境检查。

- 最后显示绿色的 **「安装完成：基本运行正常」** 就成功了。
- 显示红色 **「安装没有完成」** 时，下面会写原因和处理方法，照做后再双击一次。
- 每次安装的记录保存在 `runtime\logs\` 里，有问题可以发给发包方。

> 如果双击后提示「Windows 已保护你的电脑」，点「更多信息」→「仍要运行」。

### 第 4 步：安装 BrowserSkill 并连接 Chrome

BrowserSkill 是腾讯开源的浏览器控制工具，PriceRadar 用它**在你自己的 Chrome 里**打开京东搜索。

1. 双击「启动BrowserSkill.cmd」。
   - 没装过时，会显示官方安装命令，输入 `Y` 回车即自动安装（需要联网）。
2. 按 BrowserSkill 官方说明（<https://github.com/Tencent/BrowserSkill>），在 Chrome 里安装它的扩展，并按扩展提示完成连接。
3. 再双击一次「启动BrowserSkill.cmd」，看到「正在启动 BrowserSkill 后台」后，**这个窗口要一直开着**。不用时直接关掉这个窗口即可。
4. 在这个 Chrome 里**自己登录京东**。账号、密码、验证码不要告诉任何人，也不要发到 WorkBuddy 聊天里。

### 第 5 步：双击「第2步-环境检查.cmd」

检查结果分三部分：

- **一、基本运行**：必须全部「通过」。
- **二、京东实时搜索**：Chrome、BrowserSkill、后台、扩展连接都「通过」才能真正巡检。
- **三、参考信息**：只是提示。

环境检查不访问京东，不会改动任何东西。

### 第 6 步：把技能导入 WorkBuddy

1. 打开 WorkBuddy 的技能管理，选择「上传技能」（菜单名称以 WorkBuddy 界面为准）。
2. 选择 `PriceRadar-v4.2.3-Win\WorkBuddy技能包\priceradar-workbuddy-skill-v4.2.3-windows-test.zip`，**不要解压**。
3. 如果以前装过 PriceRadar 旧版技能（v2 / v3），先停用或删除旧版，或在上传时选择更新。
4. 确认技能 `priceradar` 已启用。
5. 建议把 WorkBuddy 的**工作空间**设为 `PriceRadar-v4.2.3-Win\runtime` 文件夹，这样报告文件也在工作空间里，方便打开。

如果 WorkBuddy 提示技能包结构不对：同一文件夹里还有一个未压缩的 `priceradar` 文件夹（内容与 zip 相同），WorkBuddy 支持从文件夹导入时可以选它。仍不行请截图发给发包方，不要自己改包。

---

## 二、日常使用

### 开始巡检

1. 确认「启动BrowserSkill.cmd」的窗口开着，Chrome 里京东能正常搜索。
2. 在 WorkBuddy 里**上传你的监控表格**（.xlsx），说一句：

   > 按这个表查一下京东有没有破价

3. WorkBuddy 会告诉你：这次选了哪 5 个 SKU（每批最多 5 个）、各自红线、哪些留到下一批、哪些行因为缺红线等原因没参与。
4. 开始搜索前它会问你「京东搜索是否正常」，你看一眼 Chrome 没有验证页，回答「正常，开始」。
5. 每个 SKU 大约需要几分钟到 20 分钟。**搜索期间不要最小化京东窗口**，可以做别的事。

如果 WorkBuddy 说找不到你上传的表格，请把表格复制到 `PriceRadar-v4.2.3-Win\runtime\inbox` 文件夹，然后告诉它文件名。

### 看报告

- 结束后 WorkBuddy 会给出网页报告的位置，你可以点它给的链接，或者让它「打开报告」。
- 也可以随时双击「打开最新报告.cmd」，用浏览器打开最近一份报告。
- 报告旁边还有同内容的 Excel（`batch_report.xlsx`）和 CSV。

报告里只显示：`红线 − 20 ≤ 搜索卡片价格 < 红线` 的商品。例如红线 100 元，显示 80.00 至 99.99 元。等于红线不算低价。

> 报告是京东**搜索卡片价格的初筛**，不是最终结论。商品实际品牌、型号、规格、箱规、优惠和到手价需要你自己点开核验。

### 遇到京东验证 / 访问受限

1. WorkBuddy 会停下来，先给你一份「阶段报告」，并告诉你哪些 SKU 还没查完。
2. 你在 Chrome 里**自己**完成验证（滑块、登录等），确认京东搜索恢复正常。
3. 回到 WorkBuddy 说：「已完成验证，恢复本次价格巡检」。
4. 已经查完的 SKU 不会重查，没查完的从断点继续。

PriceRadar 不会自动过验证码、不会自动登录、不会加购或下单。

### 继续下一批

一批结束后说「继续下一批」，WorkBuddy 会从表格中剩下的 SKU 再选最多 5 个。

---

## 三、不联网也能先看看：离线演示

双击「离线演示报告.cmd」，会用安装包自带的一小份**历史**采集数据和示例表格生成一份报告，并用浏览器打开。它不访问京东，报告顶部会标明「离线回放」，价格不是实时的。

示例表格在 `runtime\samples\示例-商品红线监控.xlsx`，可以照它的格式准备自己的表格：

| 必须有的列 | 例子 |
| --- | --- |
| 监控SKU（或 SKU / 商品型号） | B913A |
| 单位（必须是「箱」） | 箱 |
| 红线价 / 管控价（如「26年新管控价」） | 127 |

品类、品名、层数、规格、箱规数量有就填，没有也可以。


### 文件写入诊断（不访问京东）

用于检查 WorkBuddy 是否允许 PriceRadar 在自己的任务目录里写文件：创建和重复创建目录、反复覆盖 `batch_checkpoint.json`、通过 `.tmp` 临时文件替换 `access_gate.json`。

1. 在 WorkBuddy 里说：「检查 PriceRadar 文件写入」。
2. 它会执行 `diagnose`，只在 `runtime\artifacts\workbuddy_jobs\_diagnostics\<时间>\` 里写测试文件。不访问京东，不调用 BrowserSkill，也不改动任何巡检任务。
3. 结果为 `ALL_OK` 表示全部通过；`FAILURES` 时会列出失败的步骤和原始报错（类型、errno、winerror）。完整结果在该文件夹的 `diagnosis.json` 里，可以发给发包方。
4. 想连真实的 `access_gate.json` 也测一次，就说「检查 PriceRadar 文件写入，包括真实的访问状态文件」。它会执行 `diagnose --with-real-gate`：把该文件按原内容重写一次并逐字节核对，状态不变。

不在 WorkBuddy 里、想直接对照测试时，可以在 PowerShell 中运行（`<runtime>` 换成本包 `runtime` 文件夹的完整路径）：

```powershell
& "<runtime>\.venv\Scripts\python.exe" "<runtime>\scripts\p10_skill_entry.py" diagnose
```

`_diagnostics` 文件夹只有测试文件，看完结果可以删除。

---

## 四、常见问题

| 现象 | 处理 |
| --- | --- |
| 「没有找到 64 位 Python 3.12」 | 做第 1 步，记得勾选「Add python.exe to PATH」 |
| 「你是在压缩包里直接打开的」 | 右键 zip →「全部解压缩」，用解压出来的文件夹 |
| 「依赖安装失败」 | 确认是 64 位 Python 3.12，联网后再双击「第1步-安装」 |
| 环境检查「WorkBuddy 技能能找到本程序」未通过 | 移动过文件夹，或装了多份。在要用的那份里再双击「第1步-安装」 |
| 「BrowserSkill 后台已运行」未通过 | 双击「启动BrowserSkill.cmd」，并保持窗口打开 |
| 「Chrome 扩展已连接」未通过 | 在 Chrome 工具栏点开 BrowserSkill 扩展，确认已连接 |
| WorkBuddy 说找不到表格 | 把表格放进 `runtime\inbox`，告诉它文件名 |
| WorkBuddy 让你输入命令 | 不需要。告诉它「请按 PriceRadar 技能操作」 |

## 五、隐私

- 安装包里**没有**任何京东账号、Cookie、浏览器数据或历史价格库。
- 你的表格、报告都只保存在本机 `runtime\artifacts\` 里。
- 卸载：在 WorkBuddy 中删除技能，删除 `PriceRadar-v4.2.3-Win` 文件夹，以及 `%LOCALAPPDATA%\PriceRadar` 文件夹。BrowserSkill 和 Python 按各自方式卸载。
