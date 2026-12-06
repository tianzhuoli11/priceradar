# PriceRadar 4.2.3 -> 4.2.3-p1 Windows patch (BrowserSkill 0.6.0 observation fix). UTF-8 with BOM for Windows PowerShell 5.1.
param([string]$Runtime = '', [switch]$NoPause)

[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = 'utf-8'
$env:BSK_AUTO_START = '0'
$Payload = $PSScriptRoot

function Done($code) {
    if (-not $NoPause) { Write-Host ""; Read-Host "按回车键关闭" | Out-Null }
    exit $code
}

Write-Host "PriceRadar 补丁：4.2.3 → 4.2.3-p1（BrowserSkill 0.6.0 页面观察失效修复）"
Write-Host "不访问京东、不启动采集、不改动巡检任务/断点/报告。"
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

$out = & $VPy -I (Join-Path $Payload 'apply_patch.py') $Runtime
$code = $LASTEXITCODE
$line = $out | Where-Object { $_ -like 'PRICERADAR_PATCH=*' } | Select-Object -Last 1
$res = $null
if ($line) { $res = ($line.Substring(17) | ConvertFrom-Json) }
if (-not $res) {
    Write-Host "补丁程序没有返回结果：" -ForegroundColor Red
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

Write-Host ""
Write-Host "正在运行离线回归测试（只用临时目录，不访问京东、不打开浏览器）……"
$t1 = @(& $VPy -I (Join-Path $Runtime 'scripts\fixtures\bsk_observation_stale_test.py'))
$c1 = $LASTEXITCODE
$t2 = @(& $VPy -I (Join-Path $Runtime 'scripts\fixtures\bsk_cooperation_sync_test.py'))
$c2 = $LASTEXITCODE
($t1 + $t2) | Where-Object { $_ -like 'FAIL *' } | ForEach-Object { Write-Host $_ -ForegroundColor Red }
$s1 = $t1 | Where-Object { $_ -like 'BSK_OBSERVATION_STALE_TEST *' } | Select-Object -Last 1
$s2 = $t2 | Where-Object { $_ -like 'BSK_COOP_SYNC_TEST *' } | Select-Object -Last 1
Write-Host "页面观察失效修复：$s1"
Write-Host "协作控制原有用例：$s2"
if ($c1 -eq 0 -and $c2 -eq 0) {
    Write-Host ""
    Write-Host "更新完成：现在是 4.2.3-p1。回到 WorkBuddy，说「继续本次巡检」即可从断点恢复。" -ForegroundColor Green
    Done 0
}
Write-Host "离线测试未全部通过，请不要开始巡检，把本窗口内容发给开发者。" -ForegroundColor Red
Done 4
