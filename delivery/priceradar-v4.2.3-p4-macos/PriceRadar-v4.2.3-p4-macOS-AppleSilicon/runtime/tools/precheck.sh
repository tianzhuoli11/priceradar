#!/bin/bash
# PriceRadar v4.2.3-p4 (macOS, Apple silicon) — environment pre-check. Read-only: installs nothing, never contacts JD,
# never starts BrowserSkill. Works with the /bin/bash 3.2 that ships with macOS.
#   bash precheck.sh                  print a Chinese report
#   PRICERADAR_LIB_ONLY=1 . precheck.sh   (install.sh) load the functions only

PR_MACOS_MIN_MAJOR=11
PR_DISK_MIN_KB=700000   # .venv with the playwright driver needs about 400 MB

pr_is_mac() { [ "$(uname -s 2>/dev/null)" = "Darwin" ]; }

pr_macos_version() { sw_vers -productVersion 2>/dev/null || echo "0"; }

pr_macos_ok() {
    local major
    major="$(pr_macos_version | cut -d. -f1)"
    case "$major" in ''|*[!0-9]*) return 1 ;; esac
    [ "$major" -ge "$PR_MACOS_MIN_MAJOR" ]
}

# Hardware CPU: arm64 (Apple silicon, also when this shell runs under Rosetta) or x86_64 (Intel).
pr_hw_arch() {
    if [ "$(sysctl -n sysctl.proc_translated 2>/dev/null)" = "1" ] || [ "$(sysctl -n hw.optional.arm64 2>/dev/null)" = "1" ]; then
        echo arm64
    else
        uname -m 2>/dev/null || echo unknown
    fi
}

# Sets PR_PY, PR_PY_VER, PR_PY_MACH. Prefers 3.12, then 3.13, 3.14. Never calls /usr/bin/python3
# (Apple's Command Line Tools stub: Python 3.9, and it can pop up an installer dialog).
pr_find_python() {
    PR_PY=""; PR_PY_VER=""; PR_PY_MACH=""
    local c out v
    for c in "${PRICERADAR_PYTHON:-}" \
        "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12" \
        "/opt/homebrew/bin/python3.12" "/usr/local/bin/python3.12" "$(command -v python3.12 2>/dev/null)" \
        "/Library/Frameworks/Python.framework/Versions/3.13/bin/python3.13" \
        "/opt/homebrew/bin/python3.13" "/usr/local/bin/python3.13" "$(command -v python3.13 2>/dev/null)" \
        "/Library/Frameworks/Python.framework/Versions/3.14/bin/python3.14" \
        "/opt/homebrew/bin/python3.14" "/usr/local/bin/python3.14" "$(command -v python3.14 2>/dev/null)" \
        "$(command -v python3 2>/dev/null)"; do
        [ -n "$c" ] || continue
        [ "$c" = "/usr/bin/python3" ] && continue
        [ -x "$c" ] || continue
        out="$("$c" -c 'import sys,struct,platform
v=sys.version_info[:2]
print("%d.%d %s %d" % (v[0], v[1], platform.machine(), struct.calcsize("P")*8))
sys.exit(0 if (3,12) <= v <= (3,14) and struct.calcsize("P") == 8 else 3)' 2>/dev/null)" || continue
        v="$(echo "$out" | cut -d' ' -f1)"
        PR_PY="$c"; PR_PY_VER="$v"; PR_PY_MACH="$(echo "$out" | cut -d' ' -f2)"
        return 0
    done
    return 1
}

pr_find_browser() {
    local b
    for b in "/Applications/Google Chrome.app" "$HOME/Applications/Google Chrome.app" \
        "/Applications/Microsoft Edge.app" "$HOME/Applications/Microsoft Edge.app"; do
        [ -d "$b" ] && { echo "$b"; return 0; }
    done
    return 1
}

pr_find_bsk() {
    local b
    for b in "${BSK_EXE:-}" "$HOME/.local/bin/bsk" "$(command -v bsk 2>/dev/null)"; do
        [ -n "$b" ] && [ -x "$b" ] && { echo "$b"; return 0; }
    done
    return 1
}

pr_disk_free_kb() { df -Pk "$HOME" 2>/dev/null | awk 'NR==2 {print $4}'; }

pr_precheck_report() {
    local bad=0 hw b bsk free
    echo "PriceRadar v4.2.3-p4（macOS · Apple 芯片）安装前检查（只读：不安装任何东西，不访问京东）"
    echo ""
    if ! pr_is_mac; then
        echo "  [未通过] 系统：这不是 macOS（$(uname -s 2>/dev/null)）。本安装包只能在 Mac 上使用。"
        return 1
    fi
    if pr_macos_ok; then echo "  [通过] macOS 版本：$(pr_macos_version)"
    else echo "  [未通过] macOS 版本：$(pr_macos_version)，需要 macOS 11 或更新版本"; bad=1; fi
    hw="$(pr_hw_arch)"
    case "$hw" in
        arm64) echo "  [通过] 芯片：Apple 芯片（arm64）" ;;
        x86_64) echo "  [未通过] 芯片：Intel（x86_64）。本安装包只支持 Apple 芯片（M1/M2/M3/M4）"; bad=1 ;;
        *) echo "  [未通过] 芯片：无法识别（$hw）"; bad=1 ;;
    esac
    if pr_find_python; then
        echo "  [通过] Python：$PR_PY_VER（$PR_PY_MACH）$PR_PY"
        if [ "$PR_PY_MACH" != "arm64" ]; then
            echo "  [未通过] 这个 Python 是 $PR_PY_MACH 版（Rosetta 转译），本安装包需要 arm64 原生 Python"
            echo "         → 处理方法：安装 python.org 的 Python 3.12「macOS 64-bit universal2 installer」"
            bad=1
        fi
    else
        echo "  [未通过] Python 3.12：没有找到 Python 3.12～3.14"
        echo "         → 处理方法：打开 https://www.python.org/downloads/macos/ ，下载 Python 3.12 的"
        echo "           「macOS 64-bit universal2 installer」并安装，然后重新运行。"
        bad=1
    fi
    free="$(pr_disk_free_kb)"
    if [ -n "$free" ] && [ "$free" -lt "$PR_DISK_MIN_KB" ] 2>/dev/null; then
        echo "  [未通过] 磁盘空间：可用约 $((free / 1024)) MB，需要至少 700 MB"; bad=1
    else
        echo "  [通过] 磁盘空间：可用约 $(( ${free:-0} / 1024 )) MB"
    fi
    if b="$(pr_find_browser)"; then echo "  [通过] 浏览器：$b"
    else echo "  [提示] 没有找到 Google Chrome（或 Microsoft Edge）。实时巡检需要 Chrome：https://www.google.com/chrome/"; fi
    if [ -L "${PRICERADAR_DATA_HOME:-$HOME/PriceRadarWork}" ]; then
        echo "  [未通过] 数据文件夹 ${PRICERADAR_DATA_HOME:-$HOME/PriceRadarWork} 是替身/符号链接，请改名后再安装"; bad=1
    elif [ -d "${PRICERADAR_DATA_HOME:-$HOME/PriceRadarWork}" ]; then
        echo "  [通过] 数据文件夹已存在（重复安装会原样保留其中的任务和报告）：${PRICERADAR_DATA_HOME:-$HOME/PriceRadarWork}"
    else
        echo "  [通过] 数据文件夹将新建：${PRICERADAR_DATA_HOME:-$HOME/PriceRadarWork}"
    fi
    if bsk="$(pr_find_bsk)"; then echo "  [通过] BrowserSkill：$bsk（$("$bsk" --version 2>/dev/null | head -n 1)）"
    else echo "  [提示] 还没有安装 BrowserSkill。安装后双击「启动BrowserSkill.command」会引导安装。"; fi
    echo ""
    if [ "$bad" = 0 ]; then echo "结论：可以安装。"; else echo "结论：请先处理上面的「未通过」项。"; fi
    return "$bad"
}

if [ "${PRICERADAR_LIB_ONLY:-}" != "1" ]; then
    pr_precheck_report
    rc=$?
    if [ "${PRICERADAR_NO_PAUSE:-}" != "1" ]; then echo ""; read -r -p "按回车键关闭" _ || true; fi
    exit "$rc"
fi
