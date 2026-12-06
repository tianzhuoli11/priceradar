# PriceRadar v4.2.3 (Windows test build) double-click launcher. Saved as UTF-8 with BOM for Windows PowerShell 5.1.
param(
    [Parameter(Mandatory = $true)][ValidateSet('doctor', 'demo', 'open-latest', 'start-bsk')][string]$Action,
    [switch]$NoPause
)

[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = 'utf-8'
$env:BSK_AUTO_START = '0'
$Runtime = Split-Path -Parent $PSScriptRoot
$VPy = Join-Path $Runtime '.venv\Scripts\python.exe'
$Tools = Join-Path $Runtime 'scripts\priceradar_tools.py'

function Done($code) {
    if (-not $NoPause) { Write-Host ""; Read-Host "按回车键关闭" | Out-Null }
    exit $code
}

if ($Action -ne 'start-bsk' -and -not (Test-Path -LiteralPath $VPy)) {
    Write-Host "还没有安装运行环境。请先双击「第1步-安装.cmd」。" -ForegroundColor Yellow
    Done 1
}

switch ($Action) {
    'doctor' { & $VPy $Tools doctor; Done $LASTEXITCODE }
    'demo' {
        Write-Host "正在用安装包自带的历史样本生成离线报告（不访问京东）……"
        & $VPy $Tools demo --open; Done $LASTEXITCODE
    }
    'open-latest' { & $VPy $Tools open-latest; Done $LASTEXITCODE }
    'start-bsk' {
        $bsk = if ($env:BSK_EXE) { $env:BSK_EXE } else { Join-Path $env:USERPROFILE '.local\bin\bsk.exe' }
        if (-not (Test-Path -LiteralPath $bsk)) {
            Write-Host "没有找到 BrowserSkill：$bsk" -ForegroundColor Yellow
            Write-Host "BrowserSkill 是腾讯开源的浏览器控制工具，PriceRadar 用它在你自己的 Chrome 里搜索京东。"
            Write-Host "官方安装命令（来自 github.com/Tencent/BrowserSkill）："
            Write-Host "  irm https://raw.githubusercontent.com/Tencent/BrowserSkill/main/install.ps1 | iex"
            $ans = Read-Host "现在运行这个官方安装命令吗？需要联网。输入 Y 回车确认，其他键跳过"
            if ($ans -ne 'Y' -and $ans -ne 'y') { Write-Host "已跳过。装好后再双击本文件。"; Done 1 }
            try { Invoke-RestMethod https://raw.githubusercontent.com/Tencent/BrowserSkill/main/install.ps1 | Invoke-Expression }
            catch { Write-Host "安装失败：$($_.Exception.Message)" -ForegroundColor Red; Done 1 }
            if (-not (Test-Path -LiteralPath $bsk)) { Write-Host "安装后仍未找到 $bsk，请按 BrowserSkill 官方说明安装。" -ForegroundColor Red; Done 1 }
            Write-Host "BrowserSkill 已安装。还需要在 Chrome 中安装它的扩展并完成配对（见安装说明第 4 步）。" -ForegroundColor Green
        }
        & $bsk --json status *> $null
        if ($LASTEXITCODE -eq 0) {
            Write-Host "BrowserSkill 后台已经在运行，不需要再启动。可以关闭本窗口。" -ForegroundColor Green
            Done 0
        }
        Write-Host "正在启动 BrowserSkill 后台（端口 54100，避开 Windows 保留端口）。"
        Write-Host "巡检期间请保持本窗口打开；不用时直接关闭本窗口即可停止。" -ForegroundColor Yellow
        & $bsk daemon start --foreground --daemon-idle 2h --port 54100
        Write-Host "BrowserSkill 后台已退出（代码 $LASTEXITCODE）。"
        Done $LASTEXITCODE
    }
}
