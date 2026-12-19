# PriceRadar v4.2.3 (Windows test build) first-time installer (Windows). Saved as UTF-8 with BOM for Windows PowerShell 5.1.
# Never contacts JD, never installs or starts BrowserSkill, never touches browser data.
param([switch]$NoPause)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = 'utf-8'
$Runtime = Split-Path -Parent $PSScriptRoot
$Venv = Join-Path $Runtime '.venv'
$VPy = Join-Path $Venv 'Scripts\python.exe'
$Logs = Join-Path $Runtime 'logs'
New-Item -ItemType Directory -Force -Path $Logs | Out-Null
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path $Logs "install_$Stamp.log"
try { Start-Transcript -LiteralPath $Log -Force | Out-Null } catch {}

function Say($t) { Write-Host $t }
function Step($n, $t) { Write-Host ""; Write-Host "[$n] $t" -ForegroundColor Cyan }
function Fail($why, $fix) {
    Write-Host ""
    Write-Host "安装没有完成。" -ForegroundColor Red
    Write-Host "原因：$why" -ForegroundColor Red
    if ($fix) { Write-Host "处理方法：$fix" -ForegroundColor Yellow }
    Write-Host "安装记录：$Log"
    try { Stop-Transcript | Out-Null } catch {}
    if (-not $NoPause) { Read-Host "按回车键关闭" | Out-Null }
    exit 1
}

Say "PriceRadar $((Get-Content -LiteralPath (Join-Path $Runtime 'VERSION') -Encoding UTF8 -TotalCount 1)) 首次安装"
Say "程序位置：$Runtime"
Say "本安装只在这个文件夹里建立运行环境，不访问京东，不读取或保存任何账号、Cookie。"

Step 1 '检查安装位置'
$low = $Runtime.ToLower()
if ($low.Contains('.zip') -and $low.Contains('\temp\')) {
    Fail '你是在压缩包里直接打开的，文件还没有真正解压。' '右键压缩包 →「全部解压缩」，再进入解压出来的文件夹运行「第1步-安装」。'
}
foreach ($ch in @('&', '%', '!', '^')) {
    if ($Runtime.Contains($ch)) { Fail "文件夹路径含有符号 $ch。" '把整个 PriceRadar 文件夹移动到路径不含 & % ! ^ 的位置（中文和空格可以），再运行。' }
}
if ($Runtime.Length -gt 100) { Fail '文件夹路径太长（超过 100 个字符，巡检任务的深层文件会超出 Windows 260 字符的路径上限）。' '把整个 PriceRadar 文件夹移动到较短的位置，例如 D:\PriceRadar。' }
foreach ($f in @('scripts\p10_skill_entry.py', 'scripts\priceradar_tools.py', 'requirements.lock.txt', 'MANIFEST.json')) {
    if (-not (Test-Path -LiteralPath (Join-Path $Runtime $f))) { Fail "缺少文件 $f。" '重新下载并完整解压安装包，不要只复制其中一部分。' }
}
try {
    $probe = Join-Path $Runtime ".write_probe_$Stamp"
    [IO.File]::WriteAllText($probe, 'x'); Remove-Item -LiteralPath $probe -Force
} catch { Fail '这个文件夹不能写入。' '把 PriceRadar 文件夹放到自己有权限的位置，例如 D:\PriceRadar 或「文档」。' }
Say '  安装位置可用。'

Step 2 '查找 Python 3.12（64 位）'
function Probe-Python($exe, [string[]]$pre) {
    try {
        # No double quotes: Windows PowerShell 5.1 strips them from native-command arguments.
        $code = 'import sys,struct;print(sys.version_info[0],sys.version_info[1],struct.calcsize(chr(80))*8,sys.executable,sep=chr(124))'
        $out = & $exe @pre -c $code 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $out) { return $null }
        $p = ([string]$out).Trim().Split('|')
        $v = [version]("$($p[0]).$($p[1])")
        if ($v -ge [version]'3.12' -and $v -le [version]'3.14' -and $p[2] -eq '64') { return $p[3] }
    } catch {}
    return $null
}
$Py = $null
if (Test-Path -LiteralPath $VPy) {
    $ok = Probe-Python $VPy @()
    if ($ok) { $Py = 'existing-venv'; Say "  已有运行环境：$VPy" }
}
if (-not $Py) {
    $cands = @()
    $hasPy = [bool](Get-Command py.exe -ErrorAction SilentlyContinue)
    foreach ($v in @('3.12', '3.13', '3.14')) {  # prefer 3.12 from any source
        $n = $v.Replace('.', '')
        if ($hasPy) { $cands += ,@('py.exe', @("-$v")) }
        $cands += ,@("$env:LOCALAPPDATA\Programs\Python\Python$n\python.exe", @())
        $cands += ,@("$env:ProgramFiles\Python$n\python.exe", @())
    }
    $onPath = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($onPath -and $onPath.Source -notlike '*\WindowsApps\*') { $cands += ,@($onPath.Source, @()) }
    foreach ($c in $cands) {
        if ($c[0] -ne 'py.exe' -and -not (Test-Path -LiteralPath $c[0])) { continue }
        $found = Probe-Python $c[0] $c[1]
        if ($found) { $Py = $found; break }
    }
    if (-not $Py) {
        Fail '没有找到 64 位 Python 3.12（或 3.13 / 3.14）。' '打开 https://www.python.org/downloads/windows/ 下载「Python 3.12.x Windows installer (64-bit)」，安装时勾选「Add python.exe to PATH」，装好后重新双击「第1步-安装」。'
    }
    Say "  使用：$Py"

    Step 3 '建立独立运行环境（.venv，只在本文件夹内）'
    if (Test-Path -LiteralPath $Venv) {
        Say '  原有 .venv 不可用，重新建立。'
        Remove-Item -LiteralPath $Venv -Recurse -Force
    }
    & $Py -m venv $Venv
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $VPy)) { Fail '建立运行环境失败。' '确认 Python 安装完整（重新安装 Python 3.12 时勾选所有默认组件），再重新运行。' }
} else {
    Step 3 '运行环境已存在，跳过'
}

Step 4 '安装依赖（优先使用安装包自带的离线文件）'
$Lock = Join-Path $Runtime 'requirements.lock.txt'
$Wheels = Join-Path $Runtime 'wheels'
& $VPy -m pip install --disable-pip-version-check --no-input --no-index --find-links $Wheels -r $Lock
if ($LASTEXITCODE -ne 0) {
    Say '  离线安装没有成功，改为联网安装（需要能访问 pypi.org）……'
    & $VPy -m pip install --disable-pip-version-check --no-input -r $Lock
    if ($LASTEXITCODE -ne 0) { Fail '依赖安装失败（离线文件不适用于当前 Python，且联网下载也失败）。' '确认使用的是 64 位 Python 3.12 并能上网后重新运行；仍失败请把安装记录发给发包方。' }
}
Say '  依赖已安装。'

Step 5 '让 WorkBuddy 技能能找到本程序'
& $VPy (Join-Path $Runtime 'scripts\priceradar_tools.py') register
if ($LASTEXITCODE -ne 0) { Fail '无法写入位置记录文件。' '确认当前 Windows 用户可以写入自己的 AppData 文件夹。' }

Step 6 '环境检查'
& $VPy (Join-Path $Runtime 'scripts\priceradar_tools.py') doctor
$doctor = $LASTEXITCODE
try { Stop-Transcript | Out-Null } catch {}
Write-Host ""
if ($doctor -ne 0) {
    Write-Host "安装步骤已执行，但环境检查有未通过的项目，请按上面的「处理方法」处理。" -ForegroundColor Yellow
    Write-Host "安装记录：$Log"
    if (-not $NoPause) { Read-Host "按回车键关闭" | Out-Null }
    exit 1
}
Write-Host "安装完成：基本运行正常。" -ForegroundColor Green
Write-Host "接下来："
Write-Host "  1. 在 WorkBuddy 的技能管理中「上传技能」，选择「WorkBuddy技能包」文件夹里的 zip 文件（不要解压）。"
Write-Host "  2. 把 WorkBuddy 的工作空间设为：$Runtime"
Write-Host "  3. 需要实时搜索京东前，双击「启动BrowserSkill.cmd」，并保持那个窗口打开。"
Write-Host "  可以先双击「离线演示报告.cmd」看看报告长什么样（不访问京东）。"
Write-Host "安装记录：$Log"
if (-not $NoPause) { Read-Host "按回车键关闭" | Out-Null }
exit 0
