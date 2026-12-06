"""
Offline POSIX test: installing a full macOS package OVER an existing older install (upgrade path of install.sh).
Python 3.6+ / bash on Linux (real mv, tar, flock). Never contacts JD, never starts BrowserSkill.

  python3 macos_upgrade_posix_test.py <old full zip> <new full zip> <empty work dir>

macOS-only commands (uname -s, sw_vers, sysctl) are shimmed, and "Python 3.12" is a shim: it answers the version probe,
runs the installer's lock check with the real python3, creates the venv marker and accepts / fails pip on request.
The runtime's own register / doctor steps are shimmed too (they need Python 3.12; covered by p13_macos_acceptance).
What is judged is install.sh's own file handling: busy refusal, backup, data carry-over, rollback, BSK untouched.
"""

import hashlib
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def tree(base, skip=()):
    out = {}
    base = Path(base)
    if not base.exists():
        return out
    for p in sorted(base.rglob("*")):
        rel = p.relative_to(base).as_posix()
        if p.is_file() and not p.is_symlink() and not any(rel.startswith(s) for s in skip):
            out[rel] = sha(p)
    return out


def extract(zp, dest, top_prefix, skip_wheels=False):
    with zipfile.ZipFile(str(zp)) as z:
        for i in z.infolist():
            if not i.filename.startswith(top_prefix) or (skip_wheels and "/runtime/wheels/" in i.filename):
                continue
            out = Path(dest) / i.filename[len(top_prefix):]
            if i.filename.endswith("/"):
                out.mkdir(parents=True, exist_ok=True)
                continue
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(z.read(i.filename))
            mode = (i.external_attr >> 16) & 0o777
            if mode:
                os.chmod(str(out), mode)


SHIM_PY = r"""#!/bin/bash
# fake "Python 3.12" for the installer
if [ "$1" = "-c" ]; then echo "3.12.7 arm64 64"; exit 0; fi
if [ "$1" = "-" ]; then shift; exec python3 - "$@"; fi
if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then mkdir -p "$3/bin" && ln -sf "$0" "$3/bin/python"; exit $?; fi
if [ "$1" = "-m" ] && [ "$2" = "pip" ]; then
    echo "pip $*" >> "$FAKE_LOG"
    [ "${FAKE_PIP_FAIL:-0}" = 1 ] && { echo "ERROR: fake pip failure"; exit 1; }
    exit 0
fi
case "$2" in
    register) rt="$(cd "$(dirname "$1")/.." && pwd -P)"; printf '%s\n' "$rt" > "$PRICERADAR_SUPPORT_DIR/runtime_home.txt"; exit 0 ;;
    doctor) echo "doctor ok (shim)"; exit 0 ;;
esac
echo "unexpected python call: $*" >&2; exit 9
"""


def main():
    old_zip, new_zip, work = [Path(x).resolve() for x in sys.argv[1:4]]
    res = []
    ok = lambda cid, cond, d="": res.append((cid, bool(cond), d))  # noqa: E731
    shim = work / "shim"
    shim.mkdir(parents=True)
    for name, body in {"uname": 'case "$1" in -m) echo arm64;; *) echo Darwin;; esac',
                       "sw_vers": "echo 14.5", "sysctl": 'case "$2" in hw.optional.arm64) echo 1;; *) echo 0;; esac'}.items():
        (shim / name).write_text("#!/bin/bash\n" + body + "\n")
        os.chmod(str(shim / name), 0o755)
    (shim / "py312").write_text(SHIM_PY)
    os.chmod(str(shim / "py312"), 0o755)

    with zipfile.ZipFile(str(new_zip)) as z:
        new_top = z.namelist()[0].split("/")[0]
        new_mf = json.loads(z.read(new_top + "/runtime/MANIFEST.json"))
    with zipfile.ZipFile(str(old_zip)) as z:
        old_top = z.namelist()[0].split("/")[0]
        old_ver = json.loads(z.read(old_top + "/runtime/MANIFEST.json"))["version"]
    pkg = work / "解压 新版"
    extract(new_zip, str(pkg / new_top), new_top + "/")
    inst = pkg / new_top / "第1步-安装.command"
    counter = [0]

    def fresh_old():
        """An existing older install with job data, an inbox Excel, a venv, BrowserSkill and a Chrome profile."""
        counter[0] += 1
        home = work / ("用户 %d" % counter[0])
        sup = home / "Library" / "Application Support" / "PriceRadar"
        rt = sup / "runtime"
        extract(old_zip, str(rt), old_top + "/runtime/", skip_wheels=True)
        (rt / ".venv" / "bin").mkdir(parents=True)
        (rt / ".venv" / "bin" / "python").write_text("old venv marker")
        jobs = rt / "artifacts" / "workbuddy_jobs"
        (jobs / "20261128T000000Z_cafe" / "batches" / "batch01").mkdir(parents=True)
        (jobs / "20261128T000000Z_cafe" / "batches" / "batch01" / "batch_checkpoint.json").write_text('{"skus":[{"sku":"B913A1S"}]}')
        (jobs / "20261128T000000Z_cafe" / "input").mkdir(parents=True)
        (jobs / "20261128T000000Z_cafe" / "input" / "用户表格.xlsx").write_bytes(b"PK user excel")
        (jobs / "access_gate.json").write_text('{"state":"BLOCKED"}')
        (jobs / ".run.lock").write_text("")
        (jobs / ".collector.lock").write_text("")
        (rt / "artifacts" / "collect_all_runs" / "20261128T000001Z_collect_x").mkdir(parents=True)
        (rt / "artifacts" / "collect_all_runs" / "20261128T000001Z_collect_x" / "checkpoint.json").write_text('{"status":"PAUSED"}')
        (rt / "inbox" / "我的 表.xlsx").write_bytes(b"PK inbox excel")
        (sup / "runtime_home.txt").write_text(str(rt) + "\n")
        bsk = home / ".local" / "bin"
        bsk.mkdir(parents=True)
        (bsk / "bsk").write_text("fake bsk")
        (home / ".bsk").mkdir()
        (home / ".bsk" / "pairing.json").write_text("{}")
        return home, sup, rt

    def run(home, sup, **extra):
        env = dict(os.environ, PATH=str(shim) + ":" + os.environ.get("PATH", ""), HOME=str(home), LANG="C.UTF-8",
                   PRICERADAR_SUPPORT_DIR=str(sup), PRICERADAR_PYTHON=str(shim / "py312"), PRICERADAR_NO_PAUSE="1",
                   FAKE_LOG=str(work / "fake.log"))
        env.update(extra)
        r = subprocess.run(["/bin/bash", str(inst)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                           universal_newlines=True, input="n\n")
        return r.returncode, r.stdout

    def hold(path):
        return subprocess.Popen([sys.executable, "-c", "import fcntl,sys,time\nf=open(sys.argv[1],'a+')\n"
                                 "fcntl.flock(f.fileno(), fcntl.LOCK_EX)\nprint('H',flush=True)\ntime.sleep(60)", str(path)],
                                stdout=subprocess.PIPE, universal_newlines=True)

    # a. collection / operation running → refuse, nothing changed
    for lock in (".run.lock", ".collector.lock"):
        home, sup, rt = fresh_old()
        h = hold(rt / "artifacts" / "workbuddy_jobs" / lock)
        h.stdout.readline()
        before = tree(rt)
        code, out = run(home, sup)
        h.kill()
        h.wait()
        ok("busy_" + lock.strip(".") + "_refused", code == 1 and "正在巡检" in out and tree(rt) == before
           and not list(sup.glob("runtime-old-*")) and not (sup / ".runtime-installing").exists(),
           out.strip().splitlines()[-2:])

    # b. dependency step fails → automatic rollback to the old install, data intact
    home, sup, rt = fresh_old()
    before = tree(rt)
    code, out = run(home, sup, FAKE_PIP_FAIL="1")
    ok("failure_rollback", code == 1 and "已恢复到安装前的版本" in out and tree(rt) == before
       and (rt / "VERSION").read_text().strip() == old_ver and not (sup / ".runtime-installing").exists()
       and not list(sup.glob("runtime-old-*")), out.strip().splitlines()[-3:])

    # c. successful upgrade
    home, sup, rt = fresh_old()
    data_before = tree(rt / "artifacts")
    inbox_before = sha(rt / "inbox" / "我的 表.xlsx")
    old_prog = tree(rt, skip=("artifacts/", ".venv/", "inbox/我的"))
    bsk_before = tree(home / ".local") , tree(home / ".bsk")
    code, out = run(home, sup)
    prog = tree(rt, skip=("artifacts/", ".venv/", "inbox/我的", "MANIFEST.json"))
    want = {k: v for k, v in new_mf["files"].items()}
    ok("upgrade_ok", code == 0 and "安装完成" in out and (rt / "VERSION").read_text().strip() == new_mf["version"],
       out.strip().splitlines()[-4:])
    ok("program_equals_new_manifest", prog == want, sorted(set(prog) ^ set(want))[:5] or [k for k in want if prog.get(k) != want[k]][:5])
    ok("jobs_checkpoints_reports_kept", tree(rt / "artifacts") == data_before, "")
    ok("inbox_excel_kept", sha(rt / "inbox" / "我的 表.xlsx") == inbox_before, "")
    olds = list(sup.glob("runtime-old-*"))
    ok("old_program_backed_up", len(olds) == 1 and (olds[0] / "VERSION").read_text().strip() == old_ver
       and tree(olds[0], skip=("artifacts/", ".venv/", "inbox/我的")) == old_prog, [p.name for p in olds])
    ok("runtime_home_points_to_new", (sup / "runtime_home.txt").read_text().strip() == str(rt.resolve()), "")
    ok("browserskill_untouched", (tree(home / ".local"), tree(home / ".bsk")) == bsk_before, "")
    log = (work / "fake.log").read_text() if (work / "fake.log").exists() else ""
    ok("offline_arm64_wheels", "--no-index" in log and "macos-arm64" in log, log.strip().splitlines()[-1:])

    for cid, good, d in res:
        print(("PASS " if good else "FAIL ") + cid + " :: " + str(d)[:220])
    print("POSIX_UPGRADE_RESULT passed=%d failed=%d (%s -> %s)" % (sum(g for _, g, _ in res), sum(not g for _, g, _ in res),
                                                                 old_ver, new_mf["version"]))
    return 0 if all(g for _, g, _ in res) else 1


if __name__ == "__main__":
    sys.exit(main())
