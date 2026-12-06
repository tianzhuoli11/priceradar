#!/bin/bash
# PriceRadar v4.2.3-p4-macos — full offline verification of a BUILT delivery (Windows Git Bash + WSL). No JD.
#
#   bash run_offline_suite.sh <repo root> <work dir (short path, empty)>
# Every test runs on copies made from the built zip / staged runtime inside <work dir>; the repository's scripts/,
# artifacts/ and the Windows runtime are only read. Logs: <work dir>/logs/*.log; summary: <work dir>/SUMMARY.txt.

set -u
ROOT="$(cd "$1" && pwd -P)"; W="$2"; mkdir -p "$W/logs"; W="$(cd "$W" && pwd -P)"
OUT="$ROOT/delivery/priceradar-v4.2.3-p4-macos"; TOP="PriceRadar-v4.2.3-p4-macOS-AppleSilicon"
T="$ROOT/packaging/macos-v4.2.3-p4/tests"
PY="$(command -v python)"; WPY="$(cygpath -m "$PY")"
SUM="$W/SUMMARY.txt"; : > "$SUM"
line() { echo "$*" | tee -a "$SUM"; }
tagline() { grep -E "^[A-Z_]+ [0-9]+/[0-9]+$" "$1" | tail -n 1; }

line "PriceRadar v4.2.3-p4-macos offline suite — $(date -u +%Y-%m-%dT%H:%M:%SZ)"
line "zip sha256: $(sha256sum "$OUT/$TOP.zip" | cut -c1-64)"
line "build machine: $(uname -s) $(uname -r | cut -c1-30); python $("$PY" -c 'import sys;print(sys.version.split()[0])')"

# 1. package acceptance (the zips)
"$PY" "$T/package_acceptance.py" "$OUT" "$W/pkg" > "$W/logs/package_acceptance.log" 2>&1
line "package_acceptance: exit=$? $(tagline "$W/logs/package_acceptance.log")"

# 2. runtime from the built zip (not from staging), wheels left out
"$PY" - "$OUT/$TOP.zip" "$W/zip" <<'PY'
import sys, zipfile
zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])
PY
RT="$W/rt"; rm -rf "$RT"; cp -r "$W/zip/$TOP/runtime" "$RT"; rm -rf "$RT/wheels"
P4="$W/p4scripts"; rm -rf "$P4"; mkdir -p "$P4"; cp "$ROOT"/scripts/*.py "$P4/"   # unmodified p4, isolated copy
cd "$RT/scripts" || exit 1
PYTHONIOENCODING=utf-8 PR_P4_SCRIPTS_DIR="$(cygpath -m "$P4")" "$PY" -B fixtures/mac_fileops_test.py > "$W/logs/mac_fileops_test.log" 2>&1
line "mac_fileops_test (Windows): exit=$? $(tagline "$W/logs/mac_fileops_test.log")"
for t in segment_recovery_test sku_exact_match_test bsk_cooperation_sync_test bsk_observation_stale_test bsk_promo_modal_test; do
    PYTHONIOENCODING=utf-8 PR_SCRIPTS_DIR="$(cygpath -m "$RT/scripts")" timeout 1500 "$PY" -B "fixtures/$t.py" > "$W/logs/$t.log" 2>&1
    line "$t: exit=$? $(tagline "$W/logs/$t.log")"
done
PYTHONIOENCODING=utf-8 "$PY" -B p10_band_report.py --self-check > "$W/logs/band_self_check.log" 2>&1
rc=$?; line "p10_band_report --self-check: exit=$rc $(grep -qx OK "$W/logs/band_self_check.log" && echo 'OK (all assertions passed)' || echo 'NOT OK')"
cd "$W" || exit 1

# 3. POSIX kernel (WSL): shipped fsio + lock functions + installer probe, as root and as an unprivileged user
WL="$(wslpath -a "$(cygpath -w "$RT")" 2>/dev/null || echo "/mnt/c${RT#/c}")"
WT="/mnt/c${T#/c}"
wsl -e bash -c "D=\$(mktemp -d /tmp/prposix.XXXXXX); mkdir -p \$D/scripts && cp '$WL'/scripts/*.py \$D/scripts/ && cp '$WL'/tools/install.sh '$WT'/posix_wsl_test.py \$D/ && chmod -R a+rwX \$D && cd \$D && echo '== root' && python3 -B posix_wsl_test.py \$D/scripts \$D/w_root \$D/install.sh; echo '== nobody'; su -s /bin/bash nobody -c \"cd \$D && python3 -B posix_wsl_test.py \$D/scripts \$D/w_nobody \$D/install.sh\"" > "$W/logs/posix_wsl_test.log" 2>&1
line "posix_wsl_test (WSL, root + nobody): $(grep -E '^POSIX_KERNEL_TEST' "$W/logs/posix_wsl_test.log" | tr '\n' ' ')"

# 4. installer simulation + skill → runtime path through the installed copy
bash "$T/install_sim_test.sh" "$W/zip/$TOP/runtime" "$W/isim" "$WPY" > "$W/logs/install_sim_test.log" 2>&1
line "install_sim_test: exit=$? $(tagline "$W/logs/install_sim_test.log")"
"$PY" - "$OUT/priceradar-workbuddy-skill-v4.2.3-p4-macos.zip" "$W/skill" <<'PY'
import sys, zipfile
zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])
PY
bash "$T/skill_flow_sim.sh" "$W/skill/SKILL.md" "$W/isim/home" "$W/sflow" "$WPY" > "$W/logs/skill_flow_sim.log" 2>&1
line "skill_flow_sim: exit=$? $(tagline "$W/logs/skill_flow_sim.log")"
line "done"
