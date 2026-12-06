#!/bin/bash
# PriceRadar v4.2.3-p4-macos — installer simulation (Windows Git Bash, offline). NOT a Mac install.
#
# Runs the SHIPPED runtime/tools/install.sh of a staged package against a throw-away HOME, with stubs only for what
# needs a Mac: uname / sw_vers / sysctl, and a "python3.12" that reports its architecture as configured and wraps
# the real Windows Python 3.12 (venv creation and `pip install` from the bundled arm64 wheels are recorded and
# checked, not executed — arm64 wheels cannot be installed here). Everything else is the real installer: copy,
# swap with rollback, compileall, register, register-data, doctor, data-folder protection, re-install.
#
#   bash install_sim_test.sh <staged runtime dir> <empty work dir> <real python.exe>
# Prints PASS/FAIL lines and INSTALL_SIM_TEST n/m.

set -u
PKG_RT="$(cd "$1" && pwd -P)"; WORK="$2"; REALPY="$3"
mkdir -p "$WORK"; WORK="$(cd "$WORK" && pwd -P)"
PASS=0; TOTAL=0
check() { TOTAL=$((TOTAL + 1)); if [ "$2" = 0 ]; then PASS=$((PASS + 1)); echo "PASS $1"; else echo "FAIL $1 :: ${3:-}"; fi; }

STUBS="$WORK/stubs"; mkdir -p "$STUBS"
cat > "$STUBS/uname" <<'EOF'
#!/bin/bash
case "${1:-}" in -s) echo "${STUB_OS:-Darwin}" ;; -m) echo "${STUB_UNAME_M:-arm64}" ;; *) echo "${STUB_OS:-Darwin}" ;; esac
EOF
cat > "$STUBS/sw_vers" <<'EOF'
#!/bin/bash
echo "${STUB_MACOS:-15.6}"
EOF
cat > "$STUBS/sysctl" <<'EOF'
#!/bin/bash
case "$*" in *hw.optional.arm64*) echo "${STUB_HW_ARM64:-1}" ;; *proc_translated*) echo 0 ;; *) exit 1 ;; esac
EOF
cat > "$STUBS/open" <<'EOF'
#!/bin/bash
exit 0
EOF
# "python3.12": answers the installer's architecture probe as configured, creates a recording venv, else real Python
cat > "$STUBS/python3.12" <<EOF
#!/bin/bash
if [ "\${1:-}" = "-c" ] && [[ "\${2:-}" == *platform.machine* ]]; then echo "3.12 \${STUB_PY_MACH:-arm64} 64"; exit 0; fi
if [ "\${1:-}" = "-m" ] && [ "\${2:-}" = "venv" ]; then
    mkdir -p "\$3/bin" || exit 1
    cat > "\$3/bin/python" <<'VENV'
#!/bin/bash
if [ "\${1:-}" = "-m" ] && [ "\${2:-}" = "pip" ]; then echo "PIP \$*" >> "\$STUB_LOG"; exit 0; fi
exec "$REALPY" "\$@"
VENV
    chmod +x "\$3/bin/python"; exit 0
fi
exec "$REALPY" "\$@"
EOF
chmod +x "$STUBS"/*

run_install() {  # $1 = label; env STUB_* tune the simulated Mac
    HOME="$WORK/home" USERPROFILE="$(cygpath -w "$WORK/home")" PATH="$STUBS:$PATH" PRICERADAR_NO_PAUSE=1 \
        PRICERADAR_PYTHON="$STUBS/python3.12" PRICERADAR_SUPPORT_DIR="$WORK/home/Library/Application Support/PriceRadar" \
        PRICERADAR_DATA_HOME="${DATA_OVERRIDE:-$WORK/home/PriceRadarWork}" STUB_LOG="$WORK/stub.log" \
        BSK_EXE="$WORK/none/bsk" PYTHONIOENCODING=utf-8 \
        bash "$PKG_RT/tools/install.sh" > "$WORK/$1.out" 2>&1 < /dev/null
    echo $?
}
tree_hash() { ( cd "$1" 2>/dev/null && find . -type f ! -path "*/__pycache__/*" -print0 | sort -z | xargs -0 sha256sum ) | sha256sum | cut -c1-16; }

H="$WORK/home"; SUP="$H/Library/Application Support/PriceRadar"; DATA="$H/PriceRadarWork"
mkdir -p "$H"

# ---- I1 fresh install
rc=$(run_install fresh)
grep -q "\[6/7\]" "$WORK/fresh.out" && grep -q "\[7/7\]" "$WORK/fresh.out"; steps=$?
[ -f "$SUP/runtime/scripts/p10_skill_entry.py" ] && [ -x "$SUP/runtime/.venv/bin/python" ] && [ ! -d "$SUP/runtime/wheels" ]; placed=$?
[ "$(head -n 1 "$SUP/data_home.txt" 2>/dev/null | tr '\\' '/')" = "$(cygpath -m "$DATA")" ]; dptr=$?
[ -f "$DATA/.priceradar_data" ] && [ -d "$DATA/artifacts" ] && [ -d "$DATA/inbox" ] && [ -f "$DATA/说明.txt" ]; dfold=$?
grep -q -- "--no-index --only-binary=:all: --find-links .*wheels/macos-arm64" "$WORK/stub.log"; pip=$?
ls "$SUP/runtime/scripts/__pycache__/"*.pyc >/dev/null 2>&1; pyc=$?
check "I1 全新安装：7 步走完（doctor 退出码 $rc，模拟机上浏览器 / BrowserSkill 不存在属预期）" "$((steps))" "$(tail -5 "$WORK/fresh.out")"
check "I2 程序装到 资源库/PriceRadar/runtime（含独立 .venv，不含 wheels）" "$placed"
check "I3 数据文件夹 ~/PriceRadarWork 建立：标记、artifacts、inbox、说明.txt；data_home.txt 指向它" "$((dfold + dptr))" "$(cat "$SUP/data_home.txt" 2>&1)"
check "I4 依赖只从安装包自带的 arm64 离线文件安装（--no-index --only-binary --find-links wheels/macos-arm64）" "$pip" "$(cat "$WORK/stub.log" 2>&1)"
check "I5 安装时预编译（WorkBuddy 以 python -B 运行，不需要写入程序文件夹）" "$pyc"
grep -q "PriceRadarWork" "$WORK/fresh.out" && grep -q "选为工作空间" "$WORK/fresh.out"; msg=$?
check "I6 安装结束提示：把 PriceRadarWork 选为 WorkBuddy 工作空间" "$msg"

# ---- I7 re-install: task data byte-identical, previous runtime kept, user inbox file kept
J="$DATA/artifacts/workbuddy_jobs/20261205T000000Z_simjob/batches/batch01"
mkdir -p "$J/reports" && echo '{"skus": [{"sku": "B913A1S", "status": "PARTIAL"}]}' > "$J/batch_checkpoint.json"
echo '{"state": "OPEN"}' > "$DATA/artifacts/workbuddy_jobs/access_gate.json"
echo "<html>r</html>" > "$J/reports/batch_report.html"; echo "x" > "$DATA/inbox/红线表.xlsx"
before=$(tree_hash "$DATA")
sleep 1
rc2=$(run_install reinstall)
after=$(tree_hash "$DATA")
old=$(ls -d "$SUP"/runtime-old-* 2>/dev/null | head -n 1)
[ "$before" = "$after" ]; same=$?
[ -n "$old" ] && [ -f "$old/scripts/p10_skill_entry.py" ] && [ -f "$SUP/runtime/scripts/p10_skill_entry.py" ]; kept=$?
check "I7 重复安装：数据文件夹（任务断点、访问状态、报告、收件箱）逐字节不变" "$same" "$before vs $after"
check "I8 重复安装：旧程序保存为 runtime-old-<时间>，新程序就位" "$kept" "$old"

# ---- I9 re-install refused while PriceRadar is running is checked on POSIX (WSL) by posix_wsl_test's companion
#      below (the lock probe needs fcntl); here: the probe runs and is harmless on a free lock (I7 passed).

# ---- I10 Intel Mac → refused before anything changes
rt_before=$(tree_hash "$SUP/runtime")
rc3=$(STUB_HW_ARM64=0 STUB_UNAME_M=x86_64 run_install intel)
grep -q "Intel 芯片" "$WORK/intel.out" && [ "$rc3" = 1 ] && [ "$(tree_hash "$SUP/runtime")" = "$rt_before" ]; r=$?
check "I10 Intel Mac：拒绝安装（中文说明），程序与数据不变" "$r" "$(tail -3 "$WORK/intel.out")"

# ---- I11 Rosetta (x86_64) Python on Apple silicon → refused
rc4=$(STUB_PY_MACH=x86_64 run_install rosetta)
grep -q "Rosetta" "$WORK/rosetta.out" && [ "$rc4" = 1 ] && [ "$(tree_hash "$SUP/runtime")" = "$rt_before" ]; r=$?
check "I11 Rosetta 转译的 x86_64 Python：拒绝安装（中文说明），程序不变" "$r" "$(tail -3 "$WORK/rosetta.out")"

# ---- I12 not macOS / too old macOS
rc5=$(STUB_OS=Linux run_install notmac); rc6=$(STUB_MACOS=10.15.7 run_install oldmac)
grep -q "这不是 macOS" "$WORK/notmac.out" && grep -q "需要 macOS 11" "$WORK/oldmac.out" && [ "$rc5" = 1 ] && [ "$rc6" = 1 ]; r=$?
check "I12 非 macOS / macOS 10.15：拒绝安装（中文说明）" "$r"

# ---- I13 data folder path is a file / a user's own non-empty folder → refused, nothing of theirs touched
echo "not a folder" > "$H/IsAFile"
rc7=$(DATA_OVERRIDE="$H/IsAFile" run_install datafile)
mkdir -p "$H/MyStuff" && echo "我的文件" > "$H/MyStuff/notes.txt"; mine=$(tree_hash "$H/MyStuff")
rc8=$(DATA_OVERRIDE="$H/MyStuff" run_install datauser)
grep -q "已存在且不是文件夹" "$WORK/datafile.out" && grep -q "里面有其他文件" "$WORK/datauser.out" \
    && [ "$(cat "$H/IsAFile")" = "not a folder" ] && [ "$(tree_hash "$H/MyStuff")" = "$mine" ] && [ ! -e "$H/MyStuff/.priceradar_data" ]; r=$?
check "I13 数据文件夹是文件 / 是用户自己的非空文件夹：拒绝（中文说明），不写入、不改动用户文件" "$r" "$rc7 $rc8 $(tail -3 "$WORK/datauser.out")"

# ---- I14 every install wrote a log
n=$(ls "$SUP/logs"/install_*.log 2>/dev/null | wc -l)
check "I14 每次安装都留有安装记录（logs/install_*.log：$n 份）" "$([ "$n" -ge 2 ]; echo $?)"

echo "INSTALL_SIM_TEST $PASS/$TOTAL"
[ "$PASS" = "$TOTAL" ]
