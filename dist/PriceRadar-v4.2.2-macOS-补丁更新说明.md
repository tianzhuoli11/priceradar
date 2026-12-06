# PriceRadar v4.2.2 补丁更新说明（macOS）

适用于：已经装好 PriceRadar **v4.2.1** 的 Mac。

修复：Mac 上 BrowserSkill 0.5 打开京东搜索页时返回 “The initial task tab changed; synchronize before acting”（cooperation_sync_required），程序却继续滚动空白页，最后误报“卡位质量门禁失败”。
v4.2.2 按 BrowserSkill 官方流程先 `cooperate wait` 再 `cooperate sync`，取得控制权后最多补发一次导航；无法确认控制权或导航结果时立即安全暂停，并如实提示是 BrowserSkill 控制问题。价格筛选（红线下 20 元）、Excel 格式、每批 5 个 SKU、看板样式都没有改。

## 更新步骤（约 1 分钟）

1. 在 WorkBuddy 里确认 PriceRadar 当前没有在采集（没在跑就不用管）。
2. 双击 `priceradar-v4.2.2-macos-patch-from-4.2.1.zip` 解压。
3. 双击解压出来的「更新到v4.2.2.command」。
   - macOS 提示“无法验证开发者”时：「系统设置 → 隐私与安全性」→ 点「仍要打开」（macOS 14 及更早：按住 Control 点按文件 →「打开」）。只放行这一个文件，不需要关闭任何安全设置。
4. 看到「更新完成：现在是 v4.2.2」就好了。
5. 回到 WorkBuddy，说「继续本次巡检」（或重新上传表格查询）。开始前它会再问一次京东搜索是否正常。

## 不会改动的东西

- 京东登录（在你的 Chrome 里）、BrowserSkill 和它的连接、WorkBuddy 技能（**不需要重新导入**）。
- 巡检任务、断点、报告、收件箱里的表格（都在 `~/Library/Application Support/PriceRadar/runtime/artifacts/` 等位置，原样保留）。
- Python 运行环境（不重装依赖，不联网）。

被替换的程序文件会先备份到 `~/Library/Application Support/PriceRadar/patch-backup-4.2.1-<时间>/`；更新中出错会自动恢复原文件。

## 如果提示

| 提示 | 处理 |
| --- | --- |
| PriceRadar 正在巡检或有操作在进行 | 等当前 SKU 结束，或在 WorkBuddy 中让它停下，再双击 |
| 没有找到已安装的 PriceRadar | 这台 Mac 没装过，请用完整安装包 `priceradar-v4.2.2-macos-full.zip` 安装 |
| 已安装的程序文件被改动过 / 已安装版本不是 4.2.1 | 用完整安装包 `priceradar-v4.2.2-macos-full.zip` 双击「第1步-安装.command」重新安装（同样保留巡检记录） |
| 已经是 v4.2.2 | 不需要再更新 |
