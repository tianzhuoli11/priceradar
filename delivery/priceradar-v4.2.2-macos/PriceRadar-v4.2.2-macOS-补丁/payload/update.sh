#!/bin/bash
# PriceRadar macOS patch 4.2.1 → 4.2.2. Started by「更新到v4.2.2.command」.
# Replaces only the changed program files of the installed runtime (~/Library/Application Support/PriceRadar/runtime).
# Keeps .venv, jobs / checkpoints / reports (artifacts/), inbox, BrowserSkill, Chrome login and the WorkBuddy skill.
# Never contacts JD, never starts BrowserSkill, never uses sudo, never changes macOS security settings.

set -u
PAYLOAD="$(cd "$(dirname "$0")" && pwd -P)" || { echo "更新没有完成：无法确定补丁位置"; exit 1; }
SUPPORT="${PRICERADAR_SUPPORT_DIR:-$HOME/Library/Application Support/PriceRadar}"
PTR="$SUPPORT/runtime_home.txt"

pause_end() {
    if [ "${PRICERADAR_NO_PAUSE:-}" != "1" ]; then echo ""; read -r -p "按回车键关闭" _ || true; fi
}
fail() {
    echo ""
    echo "更新没有完成：$1"
    [ -n "${2:-}" ] && echo "处理方法：$2"
    pause_end
    exit 1
}

echo "PriceRadar 补丁 v4.2.2（macOS）：修复 BrowserSkill 0.5 打开京东搜索页时被拒绝（cooperation_sync_required）导致的采集失败"
echo ""
[ -f "$PTR" ] || fail "没有找到已安装的 PriceRadar（$PTR 不存在）。" "这是更新补丁。没有装过的话，请用完整安装包 priceradar-v4.2.2-macos-full.zip 安装"
RT="$(head -n 1 "$PTR")"
VPY="$RT/.venv/bin/python"
[ -x "$VPY" ] || fail "已安装的运行环境不完整（$VPY）。" "用完整安装包 priceradar-v4.2.2-macos-full.zip 重新安装（会保留巡检记录）"
echo "已安装位置：$RT"
echo "当前版本：$(head -n 1 "$RT/VERSION" 2>/dev/null || echo 未知)"
echo ""

out="$("$VPY" "$PAYLOAD/apply_patch.py" "$RT")"
rc=$?
msg="$(echo "$out" | sed -n 's/^PRICERADAR_PATCH=.*"message": "\([^"]*\)".*/\1/p' | tail -n 1)"
echo "${msg:-$out}"
case "$rc" in
    0) ;;
    3) fail "PriceRadar 正在巡检或有操作在进行。" "等当前 SKU 结束，或先在 WorkBuddy 中让它停下，再双击本文件" ;;
    *) fail "${msg:-补丁程序没有正常结束}" "截图发给发包方；也可以改用完整安装包 priceradar-v4.2.2-macos-full.zip 重新安装（会保留巡检记录）" ;;
esac

echo ""
echo "环境检查（不访问京东，不启动 BrowserSkill）："
"$VPY" "$RT/scripts/priceradar_tools.py" doctor
drc=$?
echo ""
if [ "$drc" = 0 ]; then
    echo "更新完成：现在是 v$(head -n 1 "$RT/VERSION")。"
    echo "不需要重新导入 WorkBuddy 技能，不需要重新连接 BrowserSkill，京东登录、巡检记录和报告都保留。"
    echo "回到 WorkBuddy，说「继续本次巡检」（或重新上传表格查询）；开始前它会再问一次京东搜索是否正常。"
else
    echo "补丁已应用，但环境检查有未通过项，请按上面的「处理方法」处理。"
fi
pause_end
exit "$drc"
