"""
PriceRadar Windows patch applier (4.2.3-p1 -> 4.2.3-p3, cumulative: p2 promo-popup wait + p3 SKU exact match). Run by update.ps1 with the INSTALLED runtime's own Python.

  python apply_patch.py <runtime dir>

- Replaces only the program files listed in patch_manifest.json (+ adds priceradar_sku_exact.py and the p2/p3 offline test files). Never touches
  artifacts/ (jobs, checkpoints, reports, run evidence), inbox/, .venv/, logs/, BrowserSkill, Chrome or WorkBuddy.
- Refuses while a PriceRadar operation holds artifacts/workbuddy_jobs/.run.lock or a JD collector
  (p5f_collect_all_links.py) is running; holds .run.lock for the whole update.
- Refuses if the installed files are not the original 4.2.3-p1 files.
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
    jobs = rt / "artifacts" / "workbuddy_jobs"
    p = jobs / ".run.lock"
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


def main(argv):
    if os.name != "nt":
        return emit(2, message="本补丁只适用于 Windows")
    if len(argv) != 2:
        return emit(2, message="用法：apply_patch.py <运行目录>")
    rt = Path(argv[1]).resolve()
    pm = json.loads((PAYLOAD / "patch_manifest.json").read_text(encoding="utf-8"))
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
    fh, why = hold_run_lock(rt)
    if why == "busy":
        return emit(3, message="PriceRadar 正在巡检或有操作在进行，请等它结束（或在 WorkBuddy 中暂停）后再更新")
    try:
        running = collector_running()
        if running is None:
            return emit(3, message="无法确认是否还有京东采集进程在运行，本次没有更新；稍后再试")
        if running:
            return emit(3, message="仍有一个京东采集进程在运行，请等待它结束后再更新")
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
            for rel in order:
                dst = rt / rel
                if dst.is_file():
                    (backup / rel).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(str(dst), str(backup / rel))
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
        if fh is not None:
            import msvcrt
            fh.seek(0)
            try:
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            finally:
                fh.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
