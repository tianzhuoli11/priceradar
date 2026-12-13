# PriceRadar 当前状态快照（2026-12-09，本次审计核实）

## Git
- 仓库：`C:\Users\tianz\Desktop\love\jasmineskill\priceradar`，分支 `main`
- HEAD：`c9049279f991905afe1e374358123624e52da6e2`（c904927，p5 正式版）；tag `v4.2.3-p5`（**只在本地**）
- 与 `origin/main`（2b6ad61）相比**领先 1 个提交，未推送**；没有 merge、rebase、stash；已跟踪文件干净
- 未跟踪：`delivery/priceradar-v4.2.3-p5-windows-patch/`（p5 交付物），`docs/handover/20261209/`（本交接）
- 远程：`https://github.com/tianzhuoli11/priceradar.git`；另有分支 `dev_jasmine`（f8cff60）、`feature/jd-union-api`（437f7be，没有 union 代码）

## 三条工作线

| 线 | 当前状态 |
|---|---|
| ① Windows 开发 | 源码 = c904927；Python 3.12.4；bsk/daemon/扩展 0.6.0（protocol 2.0），本次 daemon 在端口 52800，扩展已连接；Chrome 158.0.8127.108；测试副本 `C:\PR5R\runtime`（4.2.3-p5r-test，L1/L2 证据），`C:\PR5L\runtime`（4.2.3-p5-test，只作 Fast A/B 证据，已过时） |
| ② macOS | 最近交付 v4.2.3-p4-macos（2026-12-05，**只做过离线验证**）；Mac 上实际安装的版本和实机结果**未知**；已冻结 |
| ③ Windows 正式 | `C:\PR423\priceradar-v4.2.3-windows-test-full\PriceRadar-v4.2.3-Win\runtime`，**4.2.3-p4**，2299 个文件，摘要 `13e729ee37baf633`（本次复核不变）；**p5 未安装**；Skill 版本无法从本机确认；访问闸门 BLOCKED（BJ02A1C） |

## 版本
- 正式安装：4.2.3-p4
- 开发：4.2.3-p5（c904927）
- 测试副本：PR5R 为 p5r-test（L2 时的代码），PR5U、PR5V 为 p5 升级演练后又回滚的副本

## 交付物（未跟踪）
`delivery\priceradar-v4.2.3-p5-windows-patch\`：

| 文件 | 字节 | SHA256 |
|---|---|---|
| `priceradar-v4.2.3-p5-windows-patch-from-4.2.3-p4.zip` | 303215 | `4f913f4576701eab2bf4fe149882aa48aa5a6e7018d32baee65b6def2c981593` |
| `priceradar-workbuddy-skill-v4.2.3-p5-windows.zip` | 10939 | `e4dfd57ba66903be3453f42eb64749d1d66de3822b9beaf8547c2251a2ad3ff3` |

另有 `更新说明.md`、`五SKU正式验收提示词.md`、`SHA256SUMS.txt`、`build_info.json`。

## 正式历史任务 `20261203T125453Z_ff8bc81a`（只读）

| SKU | 红线 | 状态 | 页数 | 商品 | Active Run |
|---|---|---|---|---|---|
| B913A1S | 89 | COMPLETE | 7/7 | 394 | 3bbcf1 |
| B913A | 127 | COMPLETE | 16/16 | 907 | fb886d |
| B913AC | 100 | STOPPED_ACCESS，**已搁置** | 0 | 0 | c16ba8（空）；历史 run 9fa347（9 页）、**78644f（10 页 / 561，已选为将来的接管对象，未接管）**、7223fd（8 页） |
| BJ02A1C | 118 | PARTIAL | 4/8，下一页 5 | 239 | 3ac23c（L2 续采只在 PR5R 副本中：7/7 / 369） |
| BJ00AB | 108 | NOT_RUN | 0 | 0 | — |

## p5 完成程度
- 代码、测试、提交、tag、补丁包、Skill ZIP、副本演练、兼容检查、SHA256、安装说明、五 SKU 提示词：**全部完成**。
- 实机：L1 和 L2 通过（用户判定）；Fast 只部分实机验证；R3 冻结（BLOCKED_BY_BSK_LIMITATION）。
- **未完成：** 用户安装 p5 到正式机器；正式五 SKU 实机验收。

## 未完成事项（都需要用户执行或授权）
1. 安装 p5 补丁到正式机器，并替换 Skill（先删除旧技能）。
2. 正式五 SKU 实机验收（提示词已准备好）。
3. 决定是否提交交付目录和交接目录，是否 push。
4. 正式任务中 B913AC 是否接管 78644f、BJ02A1C 是否从第 5 页续采、BJ00AB 是否采集。
5. 是否提交 BSK 反馈草稿（R3）。
6. Mac 线何时恢复，p5 如何移植。
7. p6 是否开始（先做阶段 0 只读探查）。

## 当前下一步
Cursor：只读复核本交接内容，并在沙箱中跑离线回归；然后等待用户完成 p5 安装和五 SKU 验收，或等待 ChatGPT 下达 p6 阶段 0 的提示词。**不主动做任何修改。**
