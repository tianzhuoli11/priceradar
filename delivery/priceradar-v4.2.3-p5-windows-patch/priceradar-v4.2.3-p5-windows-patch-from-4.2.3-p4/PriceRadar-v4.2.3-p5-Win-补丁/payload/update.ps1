# PriceRadar 4.2.3-p4 -> 4.2.3-p5 Windows patch (safe resume, run-pointer protection, page jump, fast scan, perf stats). UTF-8 with BOM for Windows PowerShell 5.1.
param([string]$Runtime = '', [switch]$NoPause)

[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = 'utf-8'
$env:BSK_AUTO_START = '0'
$Payload = $PSScriptRoot

function Done($code) {
    if (-not $NoPause) { Write-Host ""; Read-Host "按回车键关闭" | Out-Null }
    exit $code
}

Write-Host "PriceRadar 更新：4.2.3-p4 → 4.2.3-p5（安全断点恢复、有效采集保护、分页跳转、快速扫描、性能统计）"
Write-Host "不访问京东、不启动采集、不接管历史采集、不改动巡检任务/断点/报告/采集记录。"
Write-Host ""

if (-not $Runtime) {
    $homeTxt = Join-Path $env:LOCALAPPDATA 'PriceRadar\runtime_home.txt'
    if (Test-Path -LiteralPath $homeTxt) {
        $Runtime = (Get-Content -LiteralPath $homeTxt -Encoding UTF8 -TotalCount 1).Trim()
    }
}
if (-not $Runtime -or -not (Test-Path -LiteralPath (Join-Path $Runtime 'VERSION'))) {
    Write-Host "没有找到已安装的 PriceRadar 运行目录。请先用完整安装包安装，或在命令行用 -Runtime <runtime目录> 指定。" -ForegroundColor Yellow
    Done 2
}
$VPy = Join-Path $Runtime '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $VPy)) {
    Write-Host "运行目录里没有 Python 运行环境（.venv）。请先双击完整安装包里的「第1步-安装.cmd」。" -ForegroundColor Yellow
    Done 2
}
Write-Host "运行目录：$Runtime"
Write-Host ("当前版本：" + (Get-Content -LiteralPath (Join-Path $Runtime 'VERSION') -Encoding UTF8 -TotalCount 1))

$out = & $VPy -I (Join-Path $Payload 'apply_patch.py') $Runtime
$code = $LASTEXITCODE
$line = $out | Where-Object { $_ -like 'PRICERADAR_PATCH=*' } | Select-Object -Last 1
$res = $null
if ($line) { $res = ($line.Substring(17) | ConvertFrom-Json) }
if (-not $res) {
    Write-Host "更新程序没有返回结果：" -ForegroundColor Red
    $out | ForEach-Object { Write-Host $_ }
    Done 2
}
if (-not $res.ok) {
    Write-Host $res.message -ForegroundColor Yellow
    if ($res.files) { Write-Host ("相关文件：" + ($res.files -join ', ')) }
    Done $code
}
Write-Host $res.message -ForegroundColor Green
if ($res.backup) { Write-Host "原文件备份：$($res.backup)" }

# offline tests use a short temp folder (deep job paths + Windows MAX_PATH); removed afterwards
$tmp = Join-Path $env:SystemDrive 'PRT5'
try { New-Item -ItemType Directory -Force -Path $tmp -ErrorAction Stop | Out-Null; $env:PR_TEST_TMP = $tmp } catch { $tmp = $null }

Write-Host ""
Write-Host "正在运行离线诊断（只用临时目录，不访问京东、不打开浏览器，约 2 分钟）……"
$suites = @(
    @('分段采集与中断恢复（p1～p4 回归）', 'scripts\fixtures\segment_recovery_test.py', 'SEGMENT_RECOVERY_TEST'),
    @('性能统计（P5-0）', 'scripts\fixtures\p5_perf_test.py', 'P5_PERF_TEST'),
    @('快速扫描错误证据（P5-1）', 'scripts\fixtures\p5_fast_error_evidence_test.py', 'P5_FAST_ERROR_EVIDENCE_TEST'),
    @('分页跳转与断点续采（P5-2 / R1 / R2）', 'scripts\fixtures\p5_page_jump_test.py', 'P5_PAGE_JUMP_TEST')
)
$fail = 0
foreach ($s in $suites) {
    $t = @(& $VPy -I (Join-Path $Runtime $s[1]))
    $c = $LASTEXITCODE
    $t | Where-Object { $_ -like 'FAIL *' } | ForEach-Object { Write-Host $_ -ForegroundColor Red }
    $sum = $t | Where-Object { $_ -like "$($s[2]) *" } | Select-Object -Last 1
    if ($c -ne 0) { $fail++ }
    Write-Host ("{0}：{1}" -f $s[0], $(if ($sum) { $sum } else { "没有结果（退出码 $c）" }))
}
if ($tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue }

Write-Host ""
Write-Host "正在检查已有巡检任务能否被新版本正常读取（只读）……"
$cc = @(& $VPy -I (Join-Path $Payload 'compat_check.py') $Runtime)
$ccode = $LASTEXITCODE
$cc | Where-Object { $_ -notlike 'PRICERADAR_COMPAT=*' } | ForEach-Object { Write-Host $_ }

if ($fail -eq 0 -and $ccode -eq 0) {
    Write-Host ""
    Write-Host "更新完成：现在是 4.2.3-p5。请在 WorkBuddy 中删除旧的 PriceRadar 技能，再导入新版技能包。" -ForegroundColor Green
    Done 0
}
Write-Host ""
Write-Host "离线诊断或任务兼容检查未全部通过：请不要开始巡检，把本窗口内容发给开发者。需要恢复旧版本时双击「回滚到v4.2.3-p4.cmd」。" -ForegroundColor Red
Done 4
