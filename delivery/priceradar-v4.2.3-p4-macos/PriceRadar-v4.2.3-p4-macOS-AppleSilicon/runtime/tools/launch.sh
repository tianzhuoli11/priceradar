#!/bin/bash
# PriceRadar v4.2.3-p4 (macOS) double-click launcher:  launch.sh doctor|health|demo|open-latest|open-inbox|open-data|start-bsk
# Uses the INSTALLED runtime (found through runtime_home.txt), so it works from the unzipped folder and from the
# installed copy alike. Never contacts JD. Only start-bsk starts anything, and only BrowserSkill's own daemon,
# in this Terminal window, after checking that none is running.

set -u
export PYTHONIOENCODING=utf-8
export BSK_AUTO_START=0
ACTION="${1:-}"
SUPPORT="${PRICERADAR_SUPPORT_DIR:-$HOME/Library/Application Support/PriceRadar}"
PTR="$SUPPORT/runtime_home.txt"
DPTR="$SUPPORT/data_home.txt"
BSK_OFFICIAL="curl -fsSL https://raw.githubusercontent.com/Tencent/BrowserSkill/main/install.sh | sh"

done_() {
    if [ "${PRICERADAR_NO_PAUSE:-}" != "1" ]; then echo ""; read -r -p "按回车键关闭" _ || true; fi
    exit "$1"
}

need_runtime() {
    RT=""
    [ -f "$PTR" ] && RT="$(head -n 1 "$PTR")"
    VPY="$RT/.venv/bin/python"
    if [ -z "$RT" ] || [ ! -x "$VPY" ]; then
        echo "还没有安装运行环境。请先双击「第1步-安装.command」。"
        done_ 1
    fi
    TOOLS="$RT/scripts/priceradar_tools.py"
}

find_bsk() {
    local b
    for b in "${BSK_EXE:-}" "$HOME/.local/bin/bsk" "$(command -v bsk 2>/dev/null)"; do
        [ -n "$b" ] && [ -x "$b" ] && { echo "$b"; return 0; }
    done
    return 1
}

case "$ACTION" in
    doctor)
        need_runtime; "$VPY" -B "$TOOLS" doctor; done_ $? ;;
    health)
        need_runtime; "$VPY" -B "$TOOLS" health; done_ $? ;;
    demo)
        need_runtime
        echo "正在用安装包自带的历史样本生成离线报告（不访问京东）……"
        "$VPY" -B "$TOOLS" demo --open; done_ $? ;;
    open-latest)
        need_runtime; "$VPY" -B "$TOOLS" open-latest; done_ $? ;;
    open-inbox|open-data)
        need_runtime
        DATA=""
        [ -f "$DPTR" ] && DATA="$(head -n 1 "$DPTR")"
        if [ -z "$DATA" ] || [ ! -d "$DATA" ]; then
            echo "还没有数据文件夹。请重新双击「第1步-安装.command」。"; done_ 1
        fi
        if [ "$ACTION" = "open-inbox" ]; then
            [ -d "$DATA/inbox" ] || mkdir "$DATA/inbox"
            echo "已在「访达」中打开表格收件箱：$DATA/inbox"
            echo "WorkBuddy 找不到你上传的表格时，把 .xlsx 拖进这个文件夹，再告诉 WorkBuddy 文件名。"
            open "$DATA/inbox"
        else
            echo "已在「访达」中打开 PriceRadar 数据文件夹（WorkBuddy 工作空间）：$DATA"
            open "$DATA"
        fi
        done_ 0 ;;
    start-bsk)
        BSK="$(find_bsk)" || BSK=""
        if [ -z "$BSK" ]; then
            echo "没有找到 BrowserSkill（bsk）。"
            echo "BrowserSkill 是腾讯开源的浏览器控制工具，PriceRadar 用它在你自己的 Chrome 里搜索京东。"
            echo "官方安装命令（来自 github.com/Tencent/BrowserSkill，安装到 ~/.local/bin，不需要管理员密码）："
            echo "  $BSK_OFFICIAL"
            ans=""
            read -r -p "现在运行这个官方安装命令吗？需要联网。输入 Y 回车确认，其他键跳过：" ans || ans=""
            if [ "$ans" != "Y" ] && [ "$ans" != "y" ]; then echo "已跳过。装好后再双击本文件。"; done_ 1; fi
            curl -fsSL https://raw.githubusercontent.com/Tencent/BrowserSkill/main/install.sh | sh \
                || { echo "安装失败。请按 https://github.com/Tencent/BrowserSkill 的说明安装。"; done_ 1; }
            BSK="$(find_bsk)" || { echo "安装后仍未找到 ~/.local/bin/bsk，请按 BrowserSkill 官方说明安装。"; done_ 1; }
            echo "BrowserSkill 已安装：$BSK"
            echo "还需要在 Chrome 中安装它的扩展并确认已连接（见安装说明第 4 步）。"
        fi
        if "$BSK" --json status >/dev/null 2>&1; then
            echo "BrowserSkill 后台已经在运行，不需要再启动。可以关闭本窗口。"
            done_ 0
        fi
        echo "正在启动 BrowserSkill 后台：$BSK"
        echo "巡检期间请保持本「终端」窗口打开；不用时按 Control+C 或关闭本窗口即可停止。"
        echo "本窗口打开期间 Mac 不会自动睡眠或关闭显示器（避免京东页面被系统暂停）。"
        if command -v caffeinate >/dev/null 2>&1; then
            caffeinate -di "$BSK" daemon start --foreground --daemon-idle 2h
        else
            "$BSK" daemon start --foreground --daemon-idle 2h
        fi
        rc=$?
        echo "BrowserSkill 后台已退出（代码 $rc）。"
        done_ "$rc" ;;
    *)
        echo "用法：launch.sh doctor|health|demo|open-latest|open-inbox|open-data|start-bsk"; exit 2 ;;
esac
