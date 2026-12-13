# PriceRadar 命令手册（Windows，v4.2.3-p5）

所有命令都基于实际使用过的接口。**标「需授权」的命令必须先得到用户明确同意。** 默认 shell 是 PowerShell 5.1。

## 0. 常用变量

```powershell
$REPO = 'C:\Users\tianz\Desktop\love\jasmineskill\priceradar'
$PY   = "$REPO\.venv\Scripts\python.exe"            # Python 3.12.4
$BSK  = "$env:USERPROFILE\.local\bin\bsk.exe"       # bsk 0.6.0
# 正式运行包（只读！）
$PROD = (Get-Content -LiteralPath "$env:LOCALAPPDATA\PriceRadar\runtime_home.txt" -Encoding UTF8 -TotalCount 1).Trim()
```

## 1. 只读状态检查（随时可以执行）

```powershell
cd $REPO; git rev-parse HEAD; git status --short; git tag -n1; git rev-list --left-right --count main...origin/main
Get-Content "$PROD\VERSION"; Get-Content "$PROD\PRICERADAR_RUNTIME.json"
Get-Content "$PROD\artifacts\workbuddy_jobs\access_gate.json"
& $BSK --version; & $BSK --json status        # 看 daemon_version / ws_port / browsers / sessions
& $BSK --json browsers
```

**正式 Runtime 完整性摘要**（应为 `2299 13e729ee37baf633`，直到用户安装 p5）：

```powershell
& $PY -I -c "import hashlib,json,sys;from pathlib import Path;d=Path(sys.argv[1]);t={p.relative_to(d).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(d.rglob('*')) if p.is_file() and '__pycache__' not in p.parts};print(len(t),hashlib.sha256(json.dumps(t,sort_keys=True).encode()).hexdigest()[:16])" $PROD
```

## 2. 启动 BrowserSkill（用户操作，或经用户同意）

- 正式运行包：双击 `C:\PR423\priceradar-v4.2.3-windows-test-full\PriceRadar-v4.2.3-Win\启动BrowserSkill.cmd`，它执行 `bsk daemon start --foreground --daemon-idle 2h --port 54100`，窗口要保持打开。
- 开发机记录（`start.md`）：`& $BSK daemon start --foreground --daemon-idle 2h`，使用默认端口 52800。
- 判断是否可用：`bsk --json status` 中 `browsers` 不为空，且 `version_skew=false`。故障排查见 MASTER 第七章。

## 3. 离线测试

**推荐：在沙箱中运行全套，不污染仓库的 artifacts/。**

脚本副本：`docs\handover\20261209\scratch_tools\regress.ps1`。用法：`powershell -File regress.ps1 -Sandbox C:\PRH2`。**它会先删除已存在的同名目录**，所以要传一个新目录；`PATH` 中的 `python` 要指向仓库 `.venv`。它的逻辑如下：
1. 新建一个**新的**短路径目录（例如 `C:\PRH2`）；
2. 用 robocopy 复制 `scripts/`、`config/`、`templates/`（排除 `__pycache__`），建一个空的 `artifacts/`；
3. 再复制回放所需的历史输入：

```
artifacts/afh_source
artifacts/batch_inputs/afh_import_20261116T033038Z
artifacts/collect_all_runs/20261119T044711Z_collect_f9ea74
artifacts/collect_all_runs/20261118T092219Z_collect_33eb7a
artifacts/collect_all_runs/20261027T052248Z_collect_134737
artifacts/fast_price_visibility_tests/20261119T044700Z
artifacts/fast_price_batch_runs/20261118T100422Z_live
artifacts/card_price_probes/20261118T080343Z_bsk_fullpage
artifacts/card_price_screen_runs/20261118T081748Z_b913a
```

4. 设置 `$env:PYTHONIOENCODING='utf-8'; $env:PR_TEST_TMP='C:\PRT'`，在沙箱根目录逐个运行（`python -X utf8 <file> [args]`）：

```
scripts\fixtures\bsk_observation_stale_test.py        # p1  38
scripts\fixtures\bsk_promo_modal_test.py              # p2  33
scripts\fixtures\sku_exact_match_test.py              # p3  29
scripts\fixtures\segment_recovery_test.py             # p4  36
scripts\fixtures\bsk_cooperation_sync_test.py         # 33
scripts\fixtures\card_occurrence_fix_replay.py        # 23
scripts\fixtures\card_price_integration_offline.py
scripts\p5f_collect_all_links.py --self-check
scripts\p5g_bsk_search_page2_probe.py --self-check
scripts\p5n_card_price_screen.py --self-check
scripts\p5p_fast_price_batch.py --self-check
scripts\p10_band_report.py --self-check
scripts\priceradar_sku_exact.py
scripts\priceradar_model_match.py
scripts\fixtures\p5_perf_test.py                      # 18
scripts\fixtures\p5_run_pointer_test.py               # 57（约 4 分钟；读 C:\PR5R 的 run 副本）
scripts\fixtures\p5_fast_error_evidence_test.py       # 23
scripts\fixtures\p5_page_jump_test.py                 # 81（约 1 分钟）
scripts\fixtures\p5_runtime_paths_test.py             # 17（默认读 PR5R 的 L2 备份）
```

`p5_scan_profile_test.py` 必须在**仓库内**运行，因为它需要 git：

```powershell
cd $REPO; $env:PYTHONIOENCODING='utf-8'; $env:PR_TEST_TMP='C:\PRT'
& $PY -X utf8 scripts\fixtures\p5_scan_profile_test.py      # 期望 P5_SCAN_PROFILE_TEST 204/204
```

整套约 8 分钟。PowerShell 的工具超时要设到 15 分钟，或者放到后台运行。**不要无限等待。**

## 4. 业务命令（WorkBuddy 中由 Agent 执行，这里给出等价写法）

```powershell
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$PR = (Get-Content -LiteralPath "$env:LOCALAPPDATA\PriceRadar\runtime_home.txt" -Encoding UTF8 -TotalCount 1).Trim()
function PR { & "$PR\.venv\Scripts\python.exe" "$PR\scripts\p10_skill_entry.py" @args }
```

| 目的 | 命令 | 是否访问京东 |
|---|---|---|
| 环境预检 | `PR preflight` | 否（只连 BSK） |
| 诊断 | `PR diagnose` | 否 |
| 建立任务 | `PR plan --excel <xlsx> --skus A,B,... [--scan-profile fast] [--nav-strategy jump]` | 否 |
| 采集一段 | `PR run --job <ID> [--confirm-jd-ok]`（第一次以及闸门打开时需要用户确认） | **是（需授权）** |
| 暂停后恢复 | `PR resume --job <ID> --confirm-jd-ok` | **是（需授权，且用户亲自确认京东正常）** |
| 明确要求重采 | `PR resume --job <ID> --confirm-jd-ok --fresh-retry SKU` | **是（只在用户明确要求时）** |
| 接管预览 | `PR takeover --job <ID> --sku SKU` | 否（只读） |
| 执行接管 | `PR takeover --job <ID> --sku SKU --run <RUN> --execute [--accept-fewer-pages]` | 否（**需授权**） |
| 搁置或取消 | `PR defer --job <ID> --skus A` / `PR undefer --job <ID> --skus A` | 否（**需授权**） |
| 下一批 | `PR next --job <ID>` | 否 |
| 状态 | `PR status [--job <ID>]` | 否（只读） |
| 重新出报告 | `PR report --job <ID>` | 否（会新建报告目录） |
| 离线回放 | `PR replay --excel <xlsx> --skus .. --from-batch <dir>` | 否 |

**`next_step` 的处理：**

| next_step | 处理 |
|---|---|
| `RUN_AGAIN` | 再执行 `PR run --job`，不加 confirm |
| `ASK_USER_THEN_RESUME` | 停下，等用户处理后再 resume |
| `ASK_USER_DECIDE_RECOVERY` | 列出选项，由用户选择 |
| `ASK_USER_CHOOSE_RUN` / `ASK_USER_CONFIRM_TAKEOVER` | 接管流程，等用户选择或确认 |
| `ASK_USER_CONFIRM_JD_OK_THEN_RUN` | 等用户确认京东正常后再 run |

**单独的工具：**
- 性能重建（只读）：`& $PY scripts\priceradar_perf.py recompute --run-dir <run> --out <新目录>`

## 5. 升级与回滚（正式机器，**需用户本人操作**）

1. 确认没有正在进行的巡检。
2. 解压 `delivery\priceradar-v4.2.3-p5-windows-patch\priceradar-v4.2.3-p5-windows-patch-from-4.2.3-p4.zip`，双击「更新到v4.2.3-p5.cmd」。最后一行显示绿色的「更新完成：现在是 4.2.3-p5」即成功；失败时退出码为 4，并提示回滚。
3. 在 WorkBuddy 中**先删除旧 PriceRadar 技能**，再导入 `priceradar-workbuddy-skill-v4.2.3-p5-windows.zip`。
4. 回滚：双击「回滚到v4.2.3-p4.cmd」。它使用 runtime 同级目录中最新的 `patch-backup-4.2.3-p4-<stamp>`，只恢复程序文件，不动数据。

**重新构建补丁**（开发机；工作区必须干净）：

```powershell
& $PY packaging\windows-v4.2\build_patch_p5.py --base <一份已安装的 p4 runtime 副本> [--out <dir>]
```

## 6. 建立独立测试环境（副本）

1. 用 robocopy 把正式运行包（**整个 `PriceRadar-v4.2.3-Win` 目录**）复制到一个**新的短路径**，例如 `C:\PR6T`。注意 MAX_PATH：任务报告文件比运行目录深约 142 个字符。
2. 修改副本的 `VERSION` 和 `PRICERADAR_RUNTIME.json` 中的版本，标为 `*-test`。
3. 把仓库的 `scripts/` 覆盖到副本的 `runtime\scripts\`。
4. 在副本目录下直接运行副本的 python 和入口，**不要修改** `runtime_home.txt`。paths-v1 会把记录的正式路径映射到副本自身。
5. 实机测试时，最好加审计守卫，并先做阳性对照：
   - 用 `sitecustomize.py` 的审计钩子拦截任何以正式 Runtime 路径开头的 `open`、`os.*`，fail-closed；
   - 通过 PYTHONPATH 注入；
   - `python -I` 会忽略 PYTHONPATH，所以不能用 `-I` 运行被守卫的进程；
   - 脚本在 `docs\handover\20261209\scratch_tools\l2_guard\`；先运行 `l2_guard_check.py` 做阳性对照。
6. 测试前后都计算正式 Runtime 的摘要（见第 1 节）。

## 7. 禁止事项（每次都要检查）

- 不修改 `C:\PR423\**` 和 `runtime_home.txt`；
- 不对正式任务执行 run、resume、takeover、undefer；
- 不使用 `--unverified`，不猜 URL，不注入页面脚本；
- 不自动处理验证码，不自动 fresh-retry；
- 不 `git push`，不 force push；
- 不删除历史数据或证据目录。
