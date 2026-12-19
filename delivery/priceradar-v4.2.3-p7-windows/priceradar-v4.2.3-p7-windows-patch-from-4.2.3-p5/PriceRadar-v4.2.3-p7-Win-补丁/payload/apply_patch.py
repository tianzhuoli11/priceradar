"""
PriceRadar Windows patch applier (4.2.3-p5 -> 4.2.3-p7). Run by update.ps1 / rollback.ps1 with the INSTALLED runtime's
own Python. The cumulative payload includes the p6 single-page confirmation and the p7 ten-SKU batch.

  python apply_patch.py <runtime dir>             update
  python apply_patch.py --rollback <runtime dir>  restore the 4.2.3-p5 program files from the newest patch backup

- Replaces only the program files listed in patch_manifest.json and adds the new offline tests. Never
  touches artifacts/ (jobs, checkpoints, reports, run evidence), inbox/, logs/, .venv/, BrowserSkill, Chrome or WorkBuddy.
- Refuses while a PriceRadar operation holds artifacts/workbuddy_jobs/.run.lock or a JD collector
  (p5f_collect_all_links.py) is running; holds .run.lock for the whole update.
- Refuses if VERSION is not 4.2.3-p5, the runtime path has no VERSION, or an installed file is neither the recorded
  p5 hash nor the new p7 hash. A checksum failure restores the backup and does not leave a partial overwrite.
- Backs up every replaced file first and restores all of them if anything fails. Running it twice is harmless.
Prints one line PRICERADAR_PATCH=<json>.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

PAYLOAD = Path(__file__).resolve().parent


def sha(p):
    h = hashlib.sha256()
    with open(str(p), "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def emit(code, **kw):
    # ASCII-only line (\\u escapes): `python -I` ignores PYTHONIOENCODING, so the console codepage (GBK) would
    # otherwise garble Chinese for PowerShell's UTF-8 decoder. ConvertFrom-Json decodes the escapes.
    print("PRICERADAR_PATCH=" + json.dumps(dict(kw, ok=code == 0), ensure_ascii=True), flush=True)
    return code


def hold_run_lock(rt):
    """Same lock p10_skill_entry.run_lock() takes (msvcrt, 1 byte, non-blocking). Returns (fh, why)."""
    p = rt / "artifacts" / "workbuddy_jobs" / ".run.lock"
    if not p.exists():
        return None, "no_lock_file"
    import msvcrt
    fh = open(str(p), "a+b")
    fh.seek(0)
    try:
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        fh.close()
        return None, "busy"
    return fh, "held"


def release(fh):
    if fh is not None:
        import msvcrt
        fh.seek(0)
        try:
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            fh.close()


def collector_running():
    """Same check as p10_skill_entry.assert_no_collector(). None = could not tell."""
    ps = ("$ErrorActionPreference='Stop'; @(Get-CimInstance Win32_Process -Filter \"Name LIKE 'python%'\" | "
          "Where-Object { $_.CommandLine -like '*p5f_collect_all_links.py*' }).Count")
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, text=True, timeout=60)
        return int(r.stdout.strip()) > 0
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def guard(rt):
    """(fh, error_code_or_None, message)."""
    fh, why = hold_run_lock(rt)
    if why == "busy":
        return None, 3, "PriceRadar 正在巡检或有操作在进行，请等它结束（或在 WorkBuddy 中暂停）后再操作"
    running = collector_running()
    if running is None:
        release(fh)
        return None, 3, "无法确认是否还有京东采集进程在运行，本次没有改动；稍后再试"
    if running:
        release(fh)
        return None, 3, "仍有一个京东采集进程在运行，请等待它结束后再操作"
    return fh, None, why


def update(rt, pm):
    try:
        cur = (rt / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return emit(2, message="没有找到已安装的 PriceRadar（%s）" % rt)
    if cur == pm["to"]:
        bad = [rel for rel, h in pm["files"].items() if not (rt / rel).is_file() or sha(rt / rel) != h]
        if not bad:
            return emit(0, message="已经是 %s，不需要更新" % pm["to"], already=True, runtime=str(rt))
        return emit(2, message="版本号已是 %s，但有 %d 个文件与补丁不一致" % (pm["to"], len(bad)), files=bad[:5])
    if cur != pm["from"]:
        return emit(2, message="已安装版本是 %s，本补丁只适用于 %s" % (cur, pm["from"]))
    fh, err, why = guard(rt)
    if err:
        return emit(err, message=why)
    try:
        # a file already at its new hash counts as done (an interrupted earlier update can simply be re-run)
        changed = [rel for rel, h in pm["base"].items()
                   if not (rt / rel).is_file() or sha(rt / rel) not in (h, pm["files"].get(rel))]
        clash = [rel for rel in pm.get("new_files", [])
                 if (rt / rel).is_file() and sha(rt / rel) != pm["files"][rel]]
        if changed or clash:
            return emit(2, message="已安装的程序文件被改动过，补丁不能安全应用", files=(changed + clash)[:5])
        backup = rt.parent / ("patch-backup-%s-%s" % (pm["from"], time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())))
        replaced = []
        order = sorted(pm["files"], key=lambda r: (r in ("VERSION", "MANIFEST.json"), r))  # version marker last
        try:
            backup.mkdir(parents=True, exist_ok=False)
            for rel in order:
                dst = rt / rel
                if dst.is_file():
                    (backup / rel).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(str(dst), str(backup / rel))
            (backup / "patch_backup.json").write_text(json.dumps({
                "from": pm["from"], "to": pm["to"], "runtime": str(rt), "at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "backed_up": [rel for rel in order if (backup / rel).is_file()], "new_files": pm.get("new_files", [])},
                ensure_ascii=False, indent=1), encoding="utf-8")
            for rel in order:
                src, dst = PAYLOAD / "runtime" / rel, rt / rel
                if sha(src) != pm["files"][rel]:
                    raise RuntimeError("补丁文件损坏：%s" % rel)
                dst.parent.mkdir(parents=True, exist_ok=True)
                tmp = dst.with_name(dst.name + ".pr-new")
                shutil.copy2(str(src), str(tmp))
                os.replace(str(tmp), str(dst))
                replaced.append(rel)
            bad = [rel for rel, h in pm["files"].items() if sha(rt / rel) != h]
            if bad:
                raise RuntimeError("更新后校验不一致：%s" % ", ".join(bad[:3]))
        except Exception as exc:  # noqa: BLE001 — restore everything, report, never leave a half update
            for rel in replaced:
                b = backup / rel
                if b.is_file():
                    shutil.copy2(str(b), str(rt / rel))
                elif (rt / rel).is_file():
                    (rt / rel).unlink()
            return emit(2, message="更新失败，已恢复到 %s：%s" % (pm["from"], exc), backup=str(backup))
        return emit(0, message="已从 %s 更新到 %s" % (pm["from"], pm["to"]), replaced=replaced, backup=str(backup),
                    runtime=str(rt), lock_check={"held": "运行锁空闲并已持有", "no_lock_file": "尚无运行锁文件"}[why],
                    collector_check="无采集进程")
    finally:
        release(fh)


def rollback(rt, pm):
    try:
        cur = (rt / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return emit(2, message="没有找到已安装的 PriceRadar（%s）" % rt)
    if cur == pm["from"]:
        bad = [rel for rel, h in pm["base"].items() if not (rt / rel).is_file() or sha(rt / rel) != h]
        left = [rel for rel in pm.get("new_files", []) if (rt / rel).is_file()]
        if not bad and not left:
            return emit(0, message="已经是 %s，不需要回滚" % pm["from"], already=True, runtime=str(rt))
    elif cur != pm["to"]:
        return emit(2, message="已安装版本是 %s，本回滚只适用于 %s" % (cur, pm["to"]))
    backups = sorted(rt.parent.glob("patch-backup-%s-*" % pm["from"]))
    backups = [b for b in backups if (b / "patch_backup.json").is_file()]
    if not backups:
        return emit(2, message="没有找到 %s 的更新备份（应在 %s 下，名为 patch-backup-%s-时间）" % (pm["from"], rt.parent, pm["from"]))
    backup = backups[-1]
    miss = [rel for rel in pm["base"] if not (backup / rel).is_file() or sha(backup / rel) != pm["base"][rel]]
    if miss:
        return emit(2, message="备份不完整或与 %s 原文件不一致，没有回滚" % pm["from"], files=miss[:5], backup=str(backup))
    # every file must still be the patch's own (or already restored): anything else was edited by hand
    edited = [rel for rel, h in pm["files"].items()
              if (rt / rel).is_file() and sha(rt / rel) not in (h, pm["base"].get(rel))]
    if edited:
        return emit(2, message="有程序文件在更新后被改动过，没有回滚", files=edited[:5])
    fh, err, why = guard(rt)
    if err:
        return emit(err, message=why)
    try:
        order = sorted(pm["base"], key=lambda r: (r in ("VERSION", "MANIFEST.json"), r))  # version marker last
        for rel in order:
            tmp = (rt / rel).with_name((rt / rel).name + ".pr-old")
            shutil.copy2(str(backup / rel), str(tmp))
            os.replace(str(tmp), str(rt / rel))
        removed = []
        for rel in pm.get("new_files", []):
            if (rt / rel).is_file():
                (rt / rel).unlink()
                removed.append(rel)
        bad = [rel for rel, h in pm["base"].items() if sha(rt / rel) != h]
        if bad:
            return emit(2, message="回滚后校验不一致：%s" % ", ".join(bad[:3]), backup=str(backup))
        return emit(0, message="已回滚到 %s（巡检任务、断点、报告和采集记录未改动）" % pm["from"], restored=order,
                    removed=removed, backup=str(backup), runtime=str(rt))
    finally:
        release(fh)


def main(argv):
    if os.name != "nt":
        return emit(2, message="本补丁只适用于 Windows")
    args = argv[1:]
    mode = "update"
    if args and args[0] == "--rollback":
        mode, args = "rollback", args[1:]
    if len(args) != 1:
        return emit(2, message="用法：apply_patch.py [--rollback] <运行目录>")
    rt = Path(args[0]).resolve()
    pm = json.loads((PAYLOAD / "patch_manifest.json").read_text(encoding="utf-8"))
    return update(rt, pm) if mode == "update" else rollback(rt, pm)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
