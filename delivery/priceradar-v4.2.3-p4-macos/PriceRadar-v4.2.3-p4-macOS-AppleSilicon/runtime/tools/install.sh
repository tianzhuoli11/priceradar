#!/bin/bash
# PriceRadar v4.2.3-p4 (macOS, Apple silicon) installer. Started by「第1步-安装.command」.
# Copies the runtime to ~/Library/Application Support/PriceRadar/runtime, builds its own .venv from the bundled
# arm64 wheels, creates / adopts the data folder (default ~/PriceRadarWork — the folder the user selects as the
# WorkBuddy workspace), registers both for the WorkBuddy skill and runs the environment check.
# Never contacts JD, never starts BrowserSkill, never uses sudo, never changes Gatekeeper or WorkBuddy settings.
# Re-running it is safe: the previous runtime is kept until the new one works; the data folder is never deleted,
# moved or overwritten.

set -u
PKG_RT="$(cd "$(dirname "$0")/.." && pwd -P)" || { echo "安装没有完成：无法确定安装包位置"; exit 1; }
VERSION="$(head -n 1 "$PKG_RT/VERSION" 2>/dev/null || echo unknown)"
SUPPORT="${PRICERADAR_SUPPORT_DIR:-$HOME/Library/Application Support/PriceRadar}"
DATA="${PRICERADAR_DATA_HOME:-$HOME/PriceRadarWork}"
DEST="$SUPPORT/runtime"
NEW="$SUPPORT/.runtime-installing"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
OLD=""

pause_end() {
    if [ "${PRICERADAR_NO_PAUSE:-}" != "1" ]; then echo ""; read -r -p "按回车键关闭" _ || true; fi
}
fail() {
    echo ""
    echo "安装没有完成：$1"
    [ -n "${2:-}" ] && echo "处理方法：$2"
    [ -n "${LOG:-}" ] && echo "安装记录：$LOG"
    pause_end
    exit 1
}
rollback() {
    rm -rf "$NEW"
    if [ -n "$OLD" ] && [ -d "$OLD" ]; then
        rm -rf "$DEST"
        mv "$OLD" "$DEST" && echo "已恢复到安装前的版本。"
    fi
}

mkdir -p "$SUPPORT/logs" 2>/dev/null || { echo "安装没有完成：无法创建 $SUPPORT"; pause_end; exit 1; }
LOG="$SUPPORT/logs/install_$TS.log"
exec > >(tee -a "$LOG") 2>&1

echo "PriceRadar $VERSION（macOS）安装"
echo "安装包位置：$PKG_RT"
echo "安装到：$DEST"
echo ""

# ---- 1. system
# shellcheck source=precheck.sh
PRICERADAR_LIB_ONLY=1 . "$PKG_RT/tools/precheck.sh" || fail "安装包不完整（缺少 tools/precheck.sh）" "重新解压完整安装包"
pr_is_mac || fail "这不是 macOS（$(uname -s)），本安装包只能在 Mac 上安装。" "Windows 请使用 Windows 版安装包"
pr_macos_ok || fail "macOS 版本是 $(pr_macos_version)，需要 macOS 11 Big Sur 或更新版本。" "在「系统设置 → 通用 → 软件更新」中升级 macOS"
HW="$(pr_hw_arch)"
[ "$HW" = "arm64" ] || fail "这台 Mac 是 Intel 芯片（$HW），本安装包只支持 Apple 芯片（M1/M2/M3/M4）。" "请向发包方索取 Intel 版安装包"
echo "[1/7] 系统：macOS $(pr_macos_version)，Apple 芯片（$HW）"
case "$PKG_RT" in
    */AppTranslocation/*) fail "安装包在 macOS 的临时隔离位置运行。" "用「访达」把解压出来的整个 PriceRadar 文件夹拖到「文稿」，再从那里双击「第1步-安装.command」" ;;
esac
free="$(pr_disk_free_kb)"
if [ -n "$free" ] && [ "$free" -lt "$PR_DISK_MIN_KB" ] 2>/dev/null; then
    fail "磁盘可用空间约 $((free / 1024)) MB，需要至少 700 MB。" "清理磁盘后再运行"
fi
[ -f "$PKG_RT/requirements.lock.txt" ] && [ -f "$PKG_RT/scripts/p10_skill_entry.py" ] || fail "安装包不完整。" "重新解压完整安装包，不要只复制部分文件"

# ---- 2. python
pr_find_python || fail "没有找到 Python 3.12（也可以是 3.13 / 3.14）。" \
    "打开 https://www.python.org/downloads/macos/ ，下载 Python 3.12 的「macOS 64-bit universal2 installer」并安装，然后重新双击「第1步-安装.command」"
echo "[2/7] Python：$PR_PY_VER（$PR_PY_MACH）$PR_PY"
case "$PR_PY_MACH" in
    arm64) WHEELS="$PKG_RT/wheels/macos-arm64" ;;
    *) fail "找到的 Python 是 $PR_PY_MACH 版（经 Rosetta 转译），本安装包需要 Apple 芯片原生（arm64）的 Python。" \
        "打开 https://www.python.org/downloads/macos/ ，下载 Python 3.12 的「macOS 64-bit universal2 installer」并安装，然后重新双击「第1步-安装.command」" ;;
esac
case "$DATA" in
    /*) ;;
    *) fail "数据文件夹路径不完整（$DATA）。" "不要设置 PRICERADAR_DATA_HOME，或设置为完整路径" ;;
esac
if [ -L "$DATA" ]; then fail "数据文件夹 $DATA 是替身/符号链接。" "把它改名或移走后重新运行"; fi
if [ -e "$DATA" ] && [ ! -d "$DATA" ]; then fail "$DATA 已存在且不是文件夹。" "把它改名或移走后重新运行"; fi

# ---- 2b. upgrade: refuse while PriceRadar is running — the run / collector locks of the old runtime AND of the data
# folder (nothing has been changed yet). Lock files that cannot be checked also refuse.
"$PR_PY" - "$DEST/artifacts/workbuddy_jobs" "$DATA/artifacts/workbuddy_jobs" <<'PY'
import os, sys
try:
    import fcntl
except ImportError:
    sys.exit(0)
for d in sys.argv[1:]:
    for name in (".run.lock", ".collector.lock"):
        p = os.path.join(d, name)
        if not os.path.exists(p):
            continue
        try:
            fh = open(p, "a+")
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            sys.exit(3)
        fh.close()
PY
[ "$?" = 3 ] && fail "PriceRadar 正在巡检或有操作在进行（或无法确认），本次没有改动任何文件。" \
    "等当前 SKU 结束，或先在 WorkBuddy 中让它停下，再重新双击「第1步-安装.command」"

# ---- 3. copy the runtime (no wheels, no venv, no data)
echo "[3/7] 复制程序文件"
rm -rf "$NEW"
mkdir -p "$NEW" || fail "无法写入 $SUPPORT" "确认当前用户对自己的「资源库」文件夹有写权限"
( cd "$PKG_RT" && tar -cf - --exclude ./wheels --exclude ./.venv --exclude ./artifacts --exclude ./logs . ) | ( cd "$NEW" && tar -xf - ) \
    || { rm -rf "$NEW"; fail "复制程序文件失败" "确认磁盘空间足够后重新运行"; }
if [ -d "$DEST" ]; then
    OLD="$SUPPORT/runtime-old-$TS"
    mv "$DEST" "$OLD" || { rm -rf "$NEW"; fail "无法替换旧版本（$DEST）" "关闭正在使用 PriceRadar 的 WorkBuddy 任务后重新运行"; }
fi
mv "$NEW" "$DEST" || { rollback; fail "无法放置程序文件"; }

# ---- 4. virtual environment + bundled wheels for this architecture
echo "[4/7] 建立独立运行环境（$DEST/.venv）"
"$PR_PY" -m venv "$DEST/.venv" || { rollback; fail "建立运行环境失败" "确认 Python 安装完整（python.org 安装包），然后重新运行"; }
VPY="$DEST/.venv/bin/python"
echo "[5/7] 安装依赖（使用安装包自带的 $(basename "$WHEELS") 离线文件）"
if ! "$VPY" -m pip install --disable-pip-version-check --no-index --only-binary=:all: --find-links "$WHEELS" \
        -r "$DEST/requirements.lock.txt"; then
    echo ""
    echo "离线依赖安装失败。可以改为联网安装（从 Python 官方源 pypi.org 下载同样版本的依赖，约 50 MB）。"
    ans=""
    read -r -p "现在联网安装吗？输入 Y 回车确认，其他键取消：" ans || ans=""
    if [ "$ans" = "Y" ] || [ "$ans" = "y" ]; then
        echo "改为联网安装依赖……"
        "$VPY" -m pip install --disable-pip-version-check --only-binary=:all: -r "$DEST/requirements.lock.txt" \
            || { rollback; fail "依赖安装失败（联网安装也没有成功）" "确认网络能访问 pypi.org 后重新运行"; }
    else
        rollback
        fail "依赖安装失败，已取消联网安装。" "确认 Python 是 3.12～3.14 后重新运行；或联网后重新运行并输入 Y"
    fi
fi

# ---- 6. carry over data from the previous install, register, check
if [ -n "$OLD" ] && [ -d "$OLD/artifacts" ] && [ ! -e "$DEST/artifacts" ]; then
    mv "$OLD/artifacts" "$DEST/artifacts" && echo "      已保留之前的巡检任务和报告。"
fi
# precompiled once here, so WorkBuddy's runs (python -B) never need to write into the runtime folder
"$VPY" -m compileall -q "$DEST/scripts" >/dev/null || { rollback; fail "程序预编译失败" "重新解压完整安装包后再运行"; }
"$VPY" "$DEST/scripts/priceradar_tools.py" register >/dev/null || { rollback; fail "无法记录安装位置（$SUPPORT/runtime_home.txt）"; }
echo "[6/7] 数据文件夹（WorkBuddy 工作空间）：$DATA"
"$VPY" -B "$DEST/scripts/priceradar_tools.py" register-data --dir "$DATA" || {
    fail "无法建立数据文件夹 $DATA（程序已安装，原有数据没有改动）。" "按上面一行的说明处理后，重新双击「第1步-安装.command」"; }
# spreadsheets left in an older version's inbox → the data folder's inbox (never overwrites a file already there)
if [ -n "$OLD" ] && [ -d "$OLD/inbox" ]; then
    for f in "$OLD/inbox"/*.xlsx; do [ -f "$f" ] && cp -n "$f" "$DATA/inbox/" 2>/dev/null; done
fi
echo "[7/7] 环境检查"
echo ""
"$VPY" "$DEST/scripts/priceradar_tools.py" doctor
rc=$?
echo ""
if [ "$rc" = 0 ]; then
    echo "安装完成：基本运行正常。"
else
    echo "安装完成，但环境检查有未通过项，请按上面的「处理方法」处理。"
fi
echo "程序在：$DEST"
echo "巡检数据（任务、断点、报告）在：$DATA"
[ -n "$OLD" ] && echo "旧版本保存在 $OLD ，确认新版本正常后可以删除。"
echo ""
echo "重要：在 WorkBuddy 中新建 PriceRadar 巡检任务时，请把文件夹「$(basename "$DATA")」（$DATA）选为工作空间。"
echo "下一步：双击「启动BrowserSkill.command」，然后把 WorkBuddy技能包 里的 zip 导入 WorkBuddy。"
command -v open >/dev/null 2>&1 && [ "${PRICERADAR_NO_PAUSE:-}" != "1" ] && open "$DATA" 2>/dev/null
pause_end
exit "$rc"
