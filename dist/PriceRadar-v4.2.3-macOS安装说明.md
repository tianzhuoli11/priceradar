# PriceRadar v4.2.3 京东价格巡检 · macOS 安装与使用说明

PriceRadar 帮你按一份「商品红线监控」Excel，在京东搜索每个商品，把**低于红线 20 元以内**的搜索结果整理成一份网页看板「PriceRadar · 京东价格监控看板」。

你需要做的只有：装一次、在 WorkBuddy 里上传表格、遇到京东验证时自己点一下。**日常使用不需要写任何命令。**

> 状态说明：本版本在 Windows 开发环境完成了离线验证，**尚未在 Mac 实机上验证**。第一次在 Mac 上安装时，请按本文操作，并把「第2步-环境检查」的结果反馈给发包方。

> **v4.2.3 完整版**：已包含 v4.2.1（Mac 文件锁，不再调用 `ps`）和 v4.2.2（BrowserSkill 0.5 协作同步，导航被拒时安全暂停）的全部修复。新装和升级都只用这一个安装包，**不需要再装任何补丁**。
>
> **已经装过旧版（v4.2.0、v4.2.1 或 v4.2.2）？** 不需要卸载，也不需要重装 Python：确认 PriceRadar 当前没有在巡检，然后按下面第 2、3 步解压新包并双击「第1步-安装.command」。安装程序会：
> - 巡检进行中时拒绝升级，不改动任何文件；
> - 把旧程序整体保存为 `~/Library/Application Support/PriceRadar/runtime-old-<时间>`（备份），新版本装好后才替换；任何一步失败都自动恢复旧版本；
> - 原样保留巡检任务、断点、报告（`artifacts/`）和收件箱里的 Excel；
> - 不动 BrowserSkill、Chrome 扩展和京东登录。
>
> 升级后在 WorkBuddy 中把 `priceradar` 技能更新为本包里的 `priceradar-workbuddy-skill-v4.2.3-macos.zip`（第 6 步）。确认新版正常后，`runtime-old-<时间>` 文件夹可以手动删除。

---

## 一、准备（约 15 分钟，只做一次）

| 需要 | 说明 |
| --- | --- |
| macOS 11 Big Sur 或更新 | Apple 芯片（M1/M2/M3/M4…）和 Intel Mac 都支持，安装时自动选择 |
| Google Chrome | 日常用的那个就行，需要在里面登录京东 |
| Python 3.12 | 下面第 1 步教你装（3.13、3.14 也可以） |
| WorkBuddy（Mac 版） | 已安装并能登录 |
| 安装包 `priceradar-v4.2.3-macos-full.zip` | 发包方给你的文件，约 90 MB |
| 磁盘空间 | 至少 700 MB |

### 第 1 步：安装 Python 3.12（已装过可跳过）

1. 打开 <https://www.python.org/downloads/macos/>，找到 **Python 3.12.x**，下载 **macOS 64-bit universal2 installer**（.pkg 文件）。
2. 双击 .pkg，一路点「继续」「安装」，输入开机密码完成安装。
3. 用 Homebrew 装的 `python@3.12` 也可以。macOS 自带的 `/usr/bin/python3` 版本太旧，不会被使用。

### 第 2 步：解压安装包

1. 在「访达」中**双击** `priceradar-v4.2.3-macos-full.zip`，会在同一位置解压出 `PriceRadar-v4.2.3-macOS` 文件夹。
2. 建议把这个文件夹拖到「文稿」里。路径中有中文和空格没关系。
3. 解压后能看到：

```
PriceRadar-v4.2.3-macOS
├─ 安装说明.md                    ← 就是本文件
├─ 第1步-安装.command
├─ 第2步-环境检查.command
├─ 启动BrowserSkill.command
├─ 打开最新报告.command
├─ 打开表格收件箱.command
├─ 离线演示报告.command
├─ 安装前检查.command
├─ WorkBuddy技能包/priceradar-workbuddy-skill-v4.2.3-macos.zip
└─ runtime/                       ← 程序本体（不用打开）
```

### 第 3 步：双击「第1步-安装.command」

会打开一个「终端」窗口，自动完成：检查 macOS 版本和芯片 → 找到 Python → 把程序复制到 `~/Library/Application Support/PriceRadar/` → 建立独立运行环境 → 安装依赖（用安装包自带、与你的芯片对应的离线文件，一般不需要联网）→ 环境检查。

- 最后显示 **「安装完成：基本运行正常」** 就成功了。
- 显示 **「安装没有完成」** 时，下面会写原因和处理方法，照做后再双击一次。
- 安装记录保存在 `~/Library/Application Support/PriceRadar/logs/`。
- 安装完成后，解压出来的文件夹仍建议保留（里面的 .command 文件以后还要用）。

#### 如果 macOS 提示「无法打开，因为无法验证开发者」

这些 .command 文件没有 Apple 签名，第一次打开时 macOS 会拦截。**不需要、也不要关闭系统安全保护**，只放行这一个文件即可：

- **macOS 15 Sequoia 及更新**：点「完成」关闭提示 → 打开「系统设置 → 隐私与安全性」→ 在页面下方找到“已阻止「第1步-安装.command」”→ 点「仍要打开」→ 输入密码确认。
- **macOS 14 及更早**：在「访达」中**按住 Control 键点按**该文件 → 选「打开」→ 在弹窗中再点「打开」。
- 其他 .command 文件第一次使用时也照此放行一次。
- 也可以不双击：打开「终端」，输入 `bash `（bash 后面有一个空格），把 .command 文件拖进终端窗口，按回车。

### 第 4 步：安装 BrowserSkill 并连接 Chrome

BrowserSkill 是腾讯开源的浏览器控制工具（<https://github.com/Tencent/BrowserSkill>），PriceRadar 用它**在你自己的 Chrome 里**打开京东搜索。

1. 双击「启动BrowserSkill.command」。
   - 没装过时，会显示官方安装命令，输入 `Y` 回车即自动安装到 `~/.local/bin/bsk`（需要联网，不需要管理员密码）。
2. 在 Chrome 中安装 BrowserSkill 扩展：打开 Chrome 应用商店 <https://chromewebstore.google.com/detail/hhcmgoofomhgciiibhipgmgkgnoenaoi>，点「添加至 Chrome」。
3. 再双击一次「启动BrowserSkill.command」，看到「正在启动 BrowserSkill 后台」后，**这个终端窗口要一直开着**。不用时按 Control+C 或关掉窗口即可停止。
   - 已经在运行时，它只会提示“已经在运行”，不会重复启动。
   - 这个窗口开着时，Mac 不会自动睡眠或关闭显示器。
4. 在 Chrome 工具栏点开 BrowserSkill 扩展图标，确认显示已连接（Connected）。
5. 在这个 Chrome 里**自己登录京东**。账号、密码、验证码不要告诉任何人，也不要发到 WorkBuddy 聊天里。

### 第 5 步：双击「第2步-环境检查.command」

检查结果分三部分：

- **一、基本运行**：必须全部「通过」。
- **二、京东实时搜索**：Chrome、BrowserSkill、后台、扩展连接都「通过」才能真正巡检。
- **三、参考信息**：芯片与 Python 架构、Safari 等提示。

环境检查不访问京东，不会改动任何东西。

### 第 6 步：把技能导入 WorkBuddy

1. 打开 WorkBuddy 的技能管理，选择「上传技能」（菜单名称以 WorkBuddy 界面为准）。
2. 选择 `PriceRadar-v4.2.3-macOS/WorkBuddy技能包/priceradar-workbuddy-skill-v4.2.3-macos.zip`，**不要解压**。
3. 以前装过同名 `priceradar` 技能时，先停用或删除旧版，或在上传时选择更新。Windows 版技能不能在 Mac 上使用。
4. 确认技能 `priceradar` 已启用。

如果 WorkBuddy 提示技能包结构不对：同一文件夹里还有一个未压缩的 `priceradar` 文件夹（内容与 zip 相同），WorkBuddy 支持从文件夹导入时可以选它。仍不行请截图发给发包方，不要自己改包。

---

## 二、日常使用

### 开始巡检

1. 确认「启动BrowserSkill.command」的终端窗口开着，Chrome 里京东能正常搜索。
2. 在 WorkBuddy 里**上传你的监控表格**（.xlsx），说一句：

   > 按这个表帮我查一下京东有没有破价。

3. WorkBuddy 会告诉你：这次选了哪 5 个 SKU（每批最多 5 个）、各自红线、哪些留到下一批、哪些行因为缺红线等原因没参与。
4. 开始搜索前它会问你「京东搜索是否正常」，你看一眼 Chrome 没有验证页，回答「正常，开始」。
5. 每个 SKU 大约需要几分钟到 20 分钟。搜索期间：
   - **京东所在的 Chrome 窗口要保持可见**：不要最小化，不要被其他窗口完全挡住，不要切到别的桌面。macOS 会暂停看不见的网页，PriceRadar 检测到后会暂停巡检。
   - 不要合上 MacBook 盖子或锁屏。

如果 WorkBuddy 说找不到你上传的表格：双击「打开表格收件箱.command」，把表格拖进打开的文件夹，然后告诉 WorkBuddy 文件名。macOS 若询问是否允许 WorkBuddy 访问「下载」或「文稿」文件夹，由你决定；不允许时用收件箱方式即可。

### 看报告

- 结束后 WorkBuddy 会给出网页看板的位置，你可以点它给的链接，或者让它「打开报告」。
- 也可以随时双击「打开最新报告.command」，用默认浏览器（Safari 或 Chrome）打开最近一份报告。
- 看板顶部是三个数字：本次查询 SKU、查询商品链接、破价候选；下面每个 SKU 默认折叠，点一下展开商品明细，「查看商品」会在新标签页打开京东商品页。
- 报告旁边还有同内容的 Excel（`batch_report.xlsx`）和 CSV，看板右上角的「导出 Excel」就是它。

看板只显示：`红线 − 20 ≤ 搜索卡片价格 < 红线` 的商品。例如红线 100 元，显示 80.00 至 99.99 元。等于红线不算。

> 看板是京东**搜索卡片价格的初筛**，不是最终结论。「破价候选」只表示搜索价格符合筛选条件；商品实际规格、箱规、优惠和到手价需要你自己点开核验。

### 遇到京东验证 / 访问受限

1. WorkBuddy 会立即停下来，保存断点，先给你一份「阶段报告」，并告诉你哪些 SKU 还没查完。
2. 你在 Chrome 里**自己**完成验证（滑块、登录等），确认京东搜索恢复正常。
3. 回到 WorkBuddy 说：「已完成验证，恢复本次巡检」。
4. 已经查完的 SKU 不会重查，没查完的从断点继续。

PriceRadar 不会自动过验证码、不会自动登录、不会加购或下单。

### 继续下一批

一批结束后说「继续下一批」，WorkBuddy 会从表格中剩下的 SKU 再选最多 5 个。

---

## 三、不联网也能先看看：离线演示

双击「离线演示报告.command」，会用安装包自带的一小份**历史**采集数据和示例表格生成一份看板，并用浏览器打开。它不访问京东，看板上标明「离线回放」，价格不是实时的。

示例表格在 `~/Library/Application Support/PriceRadar/runtime/samples/示例-商品红线监控.xlsx`（「访达」中按 Command+Shift+G 输入 `~/Library/Application Support/PriceRadar` 可前往），可以照它的格式准备自己的表格：

| 必须有的列 | 例子 |
| --- | --- |
| 监控SKU（或 SKU / 商品型号） | B913A |
| 单位（必须是「箱」） | 箱 |
| 红线价 / 管控价（如「26年新管控价」） | 127 |

---

## 四、常见问题

| 现象 | 处理 |
| --- | --- |
| 「无法打开，因为无法验证开发者」 | 见第 3 步「如果 macOS 提示……」，只放行这个文件 |
| 「没有找到 Python 3.12」 | 做第 1 步 |
| 「macOS 版本……需要 macOS 11」 | 升级 macOS |
| 「离线依赖安装失败」 | 确认 Python 是 3.12～3.14；联网后重新安装，提示时输入 Y |
| 环境检查「WorkBuddy 技能能找到本程序」未通过 | 重新双击「第1步-安装.command」 |
| 「BrowserSkill 后台已运行」未通过 | 双击「启动BrowserSkill.command」，并保持终端窗口打开 |
| 「浏览器扩展已连接」未通过 | 在 Chrome 工具栏点开 BrowserSkill 扩展，确认已连接 |
| 巡检中途提示窗口被隐藏而暂停 | 把京东的 Chrome 窗口放到前面、保持可见，再说「恢复本次巡检」 |
| WorkBuddy 说找不到表格 | 双击「打开表格收件箱.command」，把表格拖进去，告诉它文件名 |
| WorkBuddy 让你输入命令 | 不需要。告诉它「请按 PriceRadar 技能操作」 |

## 五、隐私与卸载

- 安装包里**没有**任何京东账号、Cookie、浏览器数据或历史价格库。
- 你的表格、报告和断点只保存在本机 `~/Library/Application Support/PriceRadar/runtime/artifacts/`。
- 卸载：在 WorkBuddy 中删除技能，删除 `~/Library/Application Support/PriceRadar` 文件夹和解压出来的 `PriceRadar-v4.2.3-macOS` 文件夹。BrowserSkill（`~/.local/bin/bsk`、`~/.bsk`）和 Python 按各自方式卸载。
