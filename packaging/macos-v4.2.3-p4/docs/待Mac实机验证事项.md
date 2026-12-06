# 待 Mac 实机验证事项（v4.2.3-p4-macos）

## 当前状态

| 标记 | 状态 | 依据 |
| --- | --- | --- |
| `BUILD_COMPLETE` | **是** | 构建成功，两个 zip 与哈希见 `SHA256SUMS.txt`、`交付清单.json` |
| `OFFLINE_VERIFIED` | **是（Windows 打包机 + WSL Linux）** | 《离线测试结果》 |
| `MAC_INSTALL_VERIFIED` | 否 | 需第二阶段第 2 步 |
| `MAC_WORKBUDDY_VERIFIED` | 否 | 需第二阶段第 3～6 步 |
| `MAC_JD_VERIFIED` | 否 | 需第三阶段 |

Windows 上的离线通过不代表 Mac 实机成功。下列各项在 Windows 上**无法**验证，只能在她的 Mac（Apple M2、macOS 15.6）上确认。

## 安装（→ `MAC_INSTALL_VERIFIED`）

1. Gatekeeper：首次双击 `.command` 出现的提示与「仍要打开」路径是否与安装说明一致（macOS 15 位置在「系统设置 → 隐私与安全性」底部）。
2. python.org Python 3.12 universal2 被识别为 arm64；8 个 arm64 / universal2 离线依赖实际安装成功（打包机只校验了文件与参数，**没有在 arm64 上真正安装**）。
3. Playwright 依赖在 arm64 上导入成功（doctor「京东搜索采集模块可加载」）。
4. `~/PriceRadarWork` 创建、`data_home.txt` 写入、doctor「数据文件夹可反复写入」通过。
5. 重复安装（再次双击安装）后数据文件夹不变，生成 `runtime-old-*`。（打包机已用模拟 macOS 命令验证安装脚本逻辑。）

## WorkBuddy（→ `MAC_WORKBUDDY_VERIFIED`）

6. **关键**：工作空间选 `PriceRadarWork` 后，`PR diagnose` 是否为 `ALL_OK`（即工作空间内改名覆盖被允许）。若为 `DEGRADED_JOURNAL`：确认工作空间设置；若确实如此，需确认兼容写法（原地改写）在实机上可靠。
7. 技能调用行在 WorkBuddy 的 shell 中原样可用（`head -n 1`、`export`、带空格的 `Application Support` 路径）。
8. WorkBuddy 的工作目录（cwd）是否就是工作空间（`diagnose` 的 `cwd_is_data_dir_or_inside`，仅记录）。
9. 6 条 `PR selftest` 在 macOS + WorkBuddy 沙箱中全部通过（打包机已在 Windows 通过；POSIX 内核部分已在 WSL Linux 通过；**macOS 的 flock、APFS 行为未实测**）。
10. **分段预算**：`PR timing-probe --seconds 520` 为 `SEGMENT_BUDGET_OK`（单条命令 ≥ 510 秒）。4 页 / 330 秒 / 硬上限 480 秒的依据是 Windows WorkBuddy 约 600 秒中止的实测；Mac WorkBuddy 的时限**没有证据**，必须实测。本轮不改分段参数。
11. 是否出现 WorkBuddy 权限确认弹窗；出现时的内容与位置。

## 京东实时采集（→ `MAC_JD_VERIFIED`）

12. BrowserSkill 0.6.x 在 macOS 上的启动、扩展连接、`preflight` 通过。
13. B913A1S 单 SKU 完整覆盖：每次 `run` 都在时限内返回、`RUN_AGAIN` 循环正常、页面连续不重复（p1 严格同步、p2 弹窗等待、p3 精确匹配在 Mac Chrome 上的表现）。
14. 5 SKU 批量完整覆盖，中途中断后「继续上次巡检」正确接管（p4 接管逻辑在 Mac 上的首次实测）。
15. 报告三件套在 Mac 上用 Safari / Chrome 打开正常（深色看板、3 个统计、SKU 折叠）。

## 已知限制（本轮不修复，如实报告）

- `SEGMENT_RESUME_TOO_DEEP`：结果页很深（约第 20 页以后）时，续采需要从第 1 页翻到第 N 页，可能超过单次调用时长；程序暂停该 SKU 并说明，技能执行 `defer`。不使用未经验证的跳页方法，不改京东分页地址。
- 破价候选只是 `max(0, 红线−20) ≤ 卡片价 < 红线` 的搜索卡片候选，需人工核对。
