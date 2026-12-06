"""
Offline POSIX test of a macOS patch zip (update.sh + apply_patch.py; 4.2.0 → 4.2.1, 4.2.1 → 4.2.2, …), Python 3.6+ / bash.

  python3 macos_patch_posix_test.py <base full zip> <new full zip> <patch zip> <empty work dir>

Builds a fake ~/Library/Application Support/PriceRadar from the REAL base package (runtime minus wheels, plus fake job
data and an inbox file), then runs the REAL patch. `.venv/bin/python` is the system python3 (the doctor step at the end
needs Python 3.12 and is expected to fail here; only the patch result is judged). Never contacts JD.
"""

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import time
import zipfile
from pathlib import Path


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def tree(base, skip=()):
    out = {}
    for p in sorted(Path(base).rglob("*")):
        rel = p.relative_to(base).as_posix()
        if p.is_file() and not any(rel.startswith(s) for s in skip):
            out[rel] = sha(p)
    return out


def extract(zp, dest, top_prefix=None):
    with zipfile.ZipFile(zp) as z:
        for i in z.infolist():
            name = i.filename
            if top_prefix and not name.startswith(top_prefix):
                continue
            out = Path(dest) / (name[len(top_prefix):] if top_prefix else name)
            if name.endswith("/"):
                out.mkdir(parents=True, exist_ok=True)
                continue
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(z.read(name))
            mode = (i.external_attr >> 16) & 0o777
            if mode:
                os.chmod(str(out), mode)


def main():
    base_zip, new_zip, patch_zip, work = [Path(x) for x in sys.argv[1:5]]
    res = []
    ok = lambda cid, cond, d="": res.append((cid, bool(cond), d))  # noqa: E731

    counter = [0]

    def fresh():
        counter[0] += 1
        sup = work / ("用户 %d" % counter[0]) / "Library" / "Application Support" / "PriceRadar"
        rt = sup / "runtime"
        extract(base_zip, str(rt), base_top + "/runtime/")
        shutil.rmtree(str(rt / "wheels"))
        (rt / ".venv" / "bin").mkdir(parents=True)
        os.symlink(sys.executable, str(rt / ".venv" / "bin" / "python"))
        jobs = rt / "artifacts" / "workbuddy_jobs" / "20261124T000000Z_deadbeef"
        (jobs / "batches" / "batch01").mkdir(parents=True)
        (jobs / "batches" / "batch01" / "batch_checkpoint.json").write_text('{"skus": [{"sku": "B913A1S"}]}', encoding="utf-8")
        (rt / "artifacts" / "workbuddy_jobs" / ".run.lock").write_text("", encoding="utf-8")
        (rt / "inbox" / "我的 表.xlsx").write_bytes(b"PK fake")
        (sup / "runtime_home.txt").write_text(str(rt), encoding="utf-8")
        return sup, rt

    pdir = work / "patch"
    extract(patch_zip, str(pdir))
    top = next(p for p in pdir.iterdir() if p.is_dir())
    cmd_file = next(top.glob("*.command"))
    pm = json.loads((top / "payload" / "patch_manifest.json").read_text(encoding="utf-8"))
    FRM, TO = pm["from"], pm["to"]
    with zipfile.ZipFile(base_zip) as z:
        base_top = next(n.split("/")[0] for n in z.namelist())
        if json.loads(z.read(base_top + "/runtime/MANIFEST.json"))["version"] != FRM:
            raise SystemExit("base zip is not version %s" % FRM)
    with zipfile.ZipFile(new_zip) as z:
        new_top = next(n.split("/")[0] for n in z.namelist())
        new_mf = json.loads(z.read(new_top + "/runtime/MANIFEST.json"))["files"]
        new_mf_bytes = z.read(new_top + "/runtime/MANIFEST.json")

    def run_update(sup, patch_top=top):
        env = dict(os.environ, PRICERADAR_SUPPORT_DIR=str(sup), PRICERADAR_NO_PAUSE="1", LANG="C.UTF-8")
        c = next(patch_top.glob("*.command"))
        r = subprocess.run(["/bin/bash", str(c)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                           universal_newlines=True, stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout

    def hold(path):
        return subprocess.Popen([sys.executable, "-c", "import fcntl,sys,time\nf=open(sys.argv[1],'a+')\n"
                                 "fcntl.flock(f.fileno(), fcntl.LOCK_EX)\nprint('H',flush=True)\ntime.sleep(30)", str(path)],
                                stdout=subprocess.PIPE, universal_newlines=True)

    ok("command_exec_bit", os.access(str(cmd_file), os.X_OK) and os.access(str(top / "payload" / "update.sh"), os.X_OK), cmd_file.name)

    # a. run lock held / collector lock held → refuse, nothing changed
    for lock in (".run.lock", ".collector.lock"):
        sup, rt = fresh()
        h = hold(rt / "artifacts" / "workbuddy_jobs" / lock)
        h.stdout.readline()
        before = tree(rt)  # after the holder created its lock file
        code, out = run_update(sup)
        h.kill(); h.wait()
        ok("busy_" + lock.strip("."), code == 1 and "正在巡检" in out and tree(rt) == before, out.strip().splitlines()[-2:])

    # b. modified install → refuse, nothing changed
    sup, rt = fresh()
    (rt / "scripts" / "p10_skill_entry.py").write_text("# changed by someone\n", encoding="utf-8")
    before = tree(rt)
    code, out = run_update(sup)
    ok("tampered_refused", code == 1 and "被改动过" in out and tree(rt) == before, out.strip().splitlines()[-2:])

    # c. corrupted payload (a file replaced late) → rollback to the base version exactly
    sup, rt = fresh()
    before = tree(rt)
    bad = work / "patch_bad"
    shutil.copytree(str(pdir), str(bad), symlinks=True)
    btop = next(p for p in bad.iterdir() if p.is_dir())
    target = btop / "payload" / "runtime" / "scripts" / "p5p_fast_price_batch.py"
    target.write_text(target.read_text(encoding="utf-8") + "\n# corrupted\n", encoding="utf-8")
    code, out = run_update(sup, btop)
    ok("rollback_on_failure", code == 1 and ("已恢复到 %s" % FRM) in out and tree(rt) == before
       and (rt / "VERSION").read_text().strip() == FRM, out.strip().splitlines()[-2:])

    # d. success
    sup, rt = fresh()
    keep = tree(rt / "artifacts")
    inbox = tree(rt / "inbox")
    venv = os.readlink(str(rt / ".venv" / "bin" / "python"))
    code, out = run_update(sup)
    pl = [ln for ln in out.splitlines() if ("已从 %s 更新到 %s" % (FRM, TO)) in ln]
    after = {rel: h for rel, h in tree(rt, skip=("artifacts/", ".venv/", "inbox/我的")).items()}
    want = dict(new_mf, **{"MANIFEST.json": hashlib.sha256(new_mf_bytes).hexdigest()})
    ok("patched_equals_new_%s" % TO, bool(pl) and after == want, sorted(set(after) ^ set(want))[:5] or
       [k for k in want if after.get(k) != want[k]][:5])
    ok("data_kept", tree(rt / "artifacts") == keep and tree(rt / "inbox") == inbox
       and os.readlink(str(rt / ".venv" / "bin" / "python")) == venv and (sup / "runtime_home.txt").read_text() == str(rt), "")
    bks = list(sup.glob("patch-backup-%s-*" % FRM))
    ok("backup_made", len(bks) == 1 and (bks[0] / "scripts" / "p10_skill_entry.py").is_file()
       and (bks[0] / "VERSION").read_text().strip() == FRM, [b.name for b in bks])
    # e. re-run → already the new version, nothing changed
    before = tree(rt)
    code, out = run_update(sup)
    ok("rerun_noop", ("已经是 %s" % TO) in out and tree(rt) == before, out.strip().splitlines()[-3:])

    # f. interrupted earlier update (one script already new, VERSION still the base) → completes
    sup, rt = fresh()
    shutil.copy2(str(top / "payload" / "runtime" / "scripts" / "p10_skill_entry.py"), str(rt / "scripts" / "p10_skill_entry.py"))
    code, out = run_update(sup)
    after = tree(rt, skip=("artifacts/", ".venv/", "inbox/我的"))
    ok("resume_interrupted", any(("已从 %s 更新到 %s" % (FRM, TO)) in ln for ln in out.splitlines()) and after == want, "")

    # g. not installed → clear message
    code, out = run_update(work / "nothing here")
    ok("not_installed", code == 1 and "没有找到已安装的 PriceRadar" in out and "full.zip" in out, "")

    for cid, good, d in res:
        print(("PASS " if good else "FAIL ") + cid + " :: " + str(d)[:220])
    print("POSIX_PATCH_RESULT passed=%d failed=%d" % (sum(g for _, g, _ in res), sum(not g for _, g, _ in res)))
    return 0 if all(g for _, g, _ in res) else 1


if __name__ == "__main__":
    sys.exit(main())
