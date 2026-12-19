# PriceRadar 4.2.3-p5 -> 4.2.3-p7 Windows cumulative patch. UTF-8 with BOM for Windows PowerShell 5.1.
param([string]$Runtime = '', [switch]$NoPause)

[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = 'utf-8'
$env:BSK_AUTO_START = '0'
$Payload = $PSScriptRoot

function Done($code) {
    if (-not $NoPause) { Write-Host ""; Read-Host "按回车键关闭" | Out-Null }
    exit $code
}

Write-Host "PriceRadar 更新：4.2.3-p5 → 4.2.3-p7（含 p6 无分页栏单页确认；单批次最多 10 个 SKU）"
Write-Host "不访问京东、不启动采集、不改动巡检任务、断点、报告、采集记录和收件箱。"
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
foreach ($need in @('scripts\p10_skill_entry.py', 'scripts\p5_bsk_runtime.py', 'MANIFEST.json', 'PRICERADAR_RUNTIME.json')) {
    if (-not (Test-Path -LiteralPath (Join-Path $Runtime $need))) {
        Write-Host "运行目录缺少必要文件：$need 。本次没有更新。" -ForegroundColor Yellow
        Done 2
    }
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
$ver = (Get-Content -LiteralPath (Join-Path $Runtime 'VERSION') -Encoding UTF8 -TotalCount 1).Trim()
if ($ver -ne '4.2.3-p7') {
    Write-Host "更新后版本不是 4.2.3-p7（实际：$ver）。请使用「回滚到v4.2.3-p5.cmd」。" -ForegroundColor Red
    Done 4
}

Write-Host ""
Write-Host "正在运行离线诊断（只用临时目录，不访问京东、不打开浏览器）……"
$t = @(& $VPy -I (Join-Path $Runtime 'scripts\fixtures\p7_batch_10_sku_test.py'))
$c = $LASTEXITCODE
$t | Where-Object { $_ -like 'FAIL *' } | ForEach-Object { Write-Host $_ -ForegroundColor Red }
$sum = $t | Where-Object { $_ -like 'P7_BATCH_10_SKU_TEST *' } | Select-Object -Last 1
Write-Host ("单批次 10 个 SKU：{0}" -f $(if ($sum) { $sum } else { "没有结果（退出码 $c）" }))

Write-Host ""
Write-Host "正在检查已有巡检任务能否被新版本正常读取（只读）……"
$cc = @(& $VPy -I (Join-Path $Payload 'compat_check.py') $Runtime)
$ccode = $LASTEXITCODE
$cc | Where-Object { $_ -notlike 'PRICERADAR_COMPAT=*' } | ForEach-Object { Write-Host $_ }

if ($c -eq 0 -and $ccode -eq 0) {
    Write-Host ""
    Write-Host "更新完成：现在是 4.2.3-p7。请在 WorkBuddy 中删除旧的 PriceRadar 技能，再导入 4.2.3-p7 技能包。" -ForegroundColor Green
    Done 0
}
Write-Host ""
Write-Host "离线诊断或任务兼容检查未全部通过：请不要开始巡检，把本窗口内容发给开发者。需要恢复旧版本时双击「回滚到v4.2.3-p5.cmd」。" -ForegroundColor Red
Done 4
