#!/bin/bash
# PriceRadar v4.2.3-p4-macos — WorkBuddy skill → runtime path (Windows Git Bash, offline, NO JD).
#
# Takes the call line VERBATIM from the shipped SKILL.md (the line starting with PRH=), and runs it the way the
# WorkBuddy agent does, against an install made by install_sim_test.sh (HOME = that test's home). Commands:
# version, diagnose, plan (bundled sample Excel), status, report (no collection: every SKU must read 未采集),
# selftest --only sku_exact_match_test. `run` / `preflight` are NOT executed (they would start the JD flow).
#
#   bash skill_flow_sim.sh <SKILL.md> <home made by install_sim_test.sh> <work dir> <real python.exe>
# Prints PASS/FAIL lines and SKILL_FLOW_SIM n/m.

set -u
SKILL="$1"; SIMHOME="$(cd "$2" && pwd -P)"; WORK="$3"; REALPY="$4"
mkdir -p "$WORK"
PASS=0; TOTAL=0
check() { TOTAL=$((TOTAL + 1)); if [ "$2" = 0 ]; then PASS=$((PASS + 1)); echo "PASS $1"; else echo "FAIL $1 :: ${3:-}"; fi; }

LINE="$(grep -m 1 '^PRH=' "$SKILL")"
case "$LINE" in *'export PRICERADAR_DATA_DIR='*'-B "$PR/scripts/p10_skill_entry.py" <命令>') ok=0 ;; *) ok=1 ;; esac
check "S0 SKILL.md 调用行：读 runtime_home.txt / data_home.txt，导出 PRICERADAR_DATA_DIR，python -B" "$ok" "$LINE"

pr() {  # pr <label> <命令…>: the SKILL line with <命令> replaced, run like the agent does (bash -c, HOME = Mac home)
    local label="$1"; shift
    local cmdline="${LINE%<命令>}$*"
    HOME="$SIMHOME" USERPROFILE="$(cygpath -w "$SIMHOME")" BSK_EXE="$WORK/none/bsk" PYTHONIOENCODING=utf-8 \
        bash -c "$cmdline" > "$WORK/$label.out" 2>&1
    echo $? > "$WORK/$label.rc"
}
field() {  # field <label> <python expression on r> — from the PRICERADAR_RESULT line
    "$REALPY" -c 'import json,sys
r = next((json.loads(l.split("=", 1)[1]) for l in open(sys.argv[1], encoding="utf-8") if l.startswith("PRICERADAR_RESULT=")), {})
print(eval(sys.argv[2]))' "$WORK/$1.out" "$2" 2>/dev/null
}

pr version version
[ "$(field version 'r.get("version")')" = "4.2.3-p4" ] && [ "$(field version '(r["segment"]["pages"], r["segment"]["seconds"], r["segment"]["hard_timeout_s"], r["max_pages_per_sku"], r["max_skus_per_batch"])')" = "(4, 330, 480, 60, 5)" ]; r=$?
check "S1 PR version：4.2.3-p4，分段 4 页 / 330 秒 / 硬上限 480 秒，每 SKU 60 页，每批 5 个" "$r" "$(tail -3 "$WORK/version.out")"

pr diagnose diagnose
v="$(field diagnose 'r.get("diagnosis")')"
[ "$v" = "ALL_OK" ]; r=$?
check "S2 PR diagnose：数据文件夹内真实文件操作自检 $v（目录幂等、原子覆盖写、独占锁、跨进程锁）" "$r" "$(tail -c 600 "$WORK/diagnose.out")"

XL="$(cygpath -m "$SIMHOME/Library/Application Support/PriceRadar/runtime/samples/示例-商品红线监控.xlsx")"
pr plan plan --excel "'$XL'"
JOB="$(field plan 'r.get("job_id") or ""')"
[ -n "$JOB" ] && [ "$(field plan 'r.get("next_step")')" != "None" ]; r=$?
check "S3 PR plan（自带示例表）：建立任务 $JOB，不访问京东" "$r" "$(tail -c 600 "$WORK/plan.out")"
[ -d "$SIMHOME/PriceRadarWork/artifacts/workbuddy_jobs/$JOB" ]; r=$?
check "S4 任务写在数据文件夹（WorkBuddy 工作空间）内，而不是程序文件夹" "$r" "$(ls "$SIMHOME/PriceRadarWork/artifacts/workbuddy_jobs" 2>&1)"
[ ! -d "$SIMHOME/Library/Application Support/PriceRadar/runtime/artifacts/workbuddy_jobs" ]; r=$?
check "S5 程序文件夹里没有任务目录（WorkBuddy 只读程序，不在工作空间外写断点）" "$r"

pr status status --job "$JOB"
[ "$(field status 'r.get("job_id")')" = "$JOB" ]; r=$?
check "S6 PR status --job：返回任务状态（不采集）" "$r" "$(tail -c 400 "$WORK/status.out")"

pr report report --job "$JOB"
HTML="$(field report 'r.get("report_html") or ""')"
[ -n "$HTML" ] && [ -f "$HTML" ] && grep -q "未采集" "$HTML" && grep -q -- "--bg:#0B1222" "$HTML"; r=$?
check "S7 PR report（未采集任何 SKU）：深色看板生成，SKU 状态标为「未采集」（不会把 0 候选说成没有破价）" "$r" "$HTML"
fio="$(field report 'r.get("file_io", {}).get("write_mode")')"
[ "$fio" = "atomic" ]; r=$?
check "S8 结果里带文件写入方式（file_io.write_mode=$fio）" "$r"

pr selftest selftest --only sku_exact_match_test --timeout 600
[ "$(field selftest 'r.get("all_passed")')" = "True" ]; r=$?
check "S9 PR selftest --only sku_exact_match_test：在数据文件夹 _selftest 隔离目录中运行自带回归，通过" "$r" "$(tail -c 600 "$WORK/selftest.out")"

echo "SKILL_FLOW_SIM $PASS/$TOTAL"
[ "$PASS" = "$TOTAL" ]
