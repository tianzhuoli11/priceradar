"""
PriceRadar macOS patch applier (@FROM@ → @TO@). Run by update.sh with the INSTALLED runtime's own Python.

  python apply_patch.py <runtime dir>

- Only replaces the program files listed in patch_manifest.json; never touches artifacts/ (jobs, checkpoints,
  reports), inbox/, .venv/, logs, BrowserSkill, Chrome or WorkBuddy.
- Refuses while a PriceRadar operation or a JD collector is running (holds both locks during the update).
- Refuses if the installed files are not the original @FROM@ files (then use the full installer).
- Backs up every replaced file first and restores them if anything fails. Running it twice is harmless.
Prints one line PRICERADAR_PATCH=<json>. Plain Python 3.6+ syntax on purpose (tested on a POSIX 3.6 kernel too).
"""

import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

PAYLOAD = Path(__file__).resolve().parent
LOCKS = (".run.lock", ".collector.lock")


def sha(p):
    h = hashlib.sha256()
    with open(str(p), "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def emit(code, **kw):
    print("PRICERADAR_PATCH=" + json.dumps(dict(kw, ok=code == 0), ensure_ascii=False), flush=True)
    return code


def hold_locks(rt):
    """Take both PriceRadar locks without waiting; keep them for the whole update."""
    try:
        import fcntl
    except ImportError:  # not macOS/Linux
        return None, "非 macOS/Linux，无法检查运行锁"
    held = []
    jobs = rt / "artifacts" / "workbuddy_jobs"
    for name in LOCKS:
        p = jobs / name
        if not p.exists():
            continue
        fh = open(str(p), "a+")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            for h in held:
                h.close()
            return None, "busy"
        held.append(fh)
    return held, ""


def main(argv):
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
    held, why = hold_locks(rt)
    if held is None and why == "busy":
        return emit(3, message="PriceRadar 正在巡检或有操作在进行，请等它结束（或在 WorkBuddy 中暂停）后再更新")
    try:
        # a file already at its new hash counts as done (an interrupted earlier update can simply be re-run)
        changed = [rel for rel, h in pm["base"].items()
                   if not (rt / rel).is_file() or sha(rt / rel) not in (h, pm["files"].get(rel))]
        if changed:
            return emit(2, message="已安装的程序文件被改动过，补丁不能安全应用", files=changed[:5])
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
                else:
                    (rt / rel).unlink()
            return emit(2, message="更新失败，已恢复到 %s：%s" % (pm["from"], exc), backup=str(backup))
        return emit(0, message="已从 %s 更新到 %s" % (pm["from"], pm["to"]), replaced=replaced, backup=str(backup),
                    runtime=str(rt), lock_check=why or "两把运行锁均空闲")
    finally:
        for h in held or []:
            h.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
