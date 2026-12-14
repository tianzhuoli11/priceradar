"""Build the Windows cumulative update 4.2.3-p5 -> 4.2.3-p7, the full p7 runtime, and the WorkBuddy skill ZIP.

  python packaging/windows-v4.2/build_patch_p7.py --base <installed 4.2.3-p5 runtime> [--out DIR] [--allow-dirty]

The base runtime is only read. A release build refuses a dirty scripts/ or packaging/ tree.
The patch file list is the hash difference of scripts that exist in the p5 runtime, plus the two
offline tests the p5 runtime does not have. Historical developer scripts that were never installed
are not added.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PKG = Path(__file__).resolve().parent
FROM, TO = "4.2.3-p5", "4.2.3-p7"
TOP_PATCH = "PriceRadar-v4.2.3-p7-Win-补丁"
TOP_FULL = "PriceRadar-v4.2.3-p7-Win"
PATCH_ZIP = "priceradar-v4.2.3-p7-windows-patch-from-4.2.3-p5.zip"
FULL_ZIP = "priceradar-v4.2.3-p7-windows-full.zip"
SKILL_ZIP = "priceradar-workbuddy-skill-v4.2.3-p7-windows.zip"
# Offline tests introduced after the installed p5 runtime. Existing p5 modules that changed
# are discovered by hash, not listed here.
NEW_FILES = [
    "scripts/fixtures/p5_single_page_no_pager_test.py",
    "scripts/fixtures/p7_batch_10_sku_test.py",
]
# Must differ from the installed p5 runtime. p6 single-page files and the p7 batch cap.
REQUIRED_CHANGED = [
    "scripts/p10_skill_entry.py",
    "scripts/p5_bsk_runtime.py",
    "scripts/p5f_collect_all_links.py",
    "scripts/p5p_fast_price_batch.py",
    "scripts/priceradar_perf.py",
    "scripts/priceradar_run_pointer.py",
    "scripts/priceradar_run_recovery.py",
    "scripts/fixtures/p5_scan_profile_test.py",
]
P7_NOTE = ("p7 cumulative from p5: p6 evidence-backed single-page confirmation "
           "(CONFIRMED_SINGLE_PAGE_NO_PAGER, shared Fast/p4 conditions, run pointer and recovery, "
           "collected products kept, perf stats compatible) and p7 serial batches of at most 10 SKUs")
# Not shipped: jobs, inbox, logs, the installed venv, WorkBuddy state, historical collection samples,
# historical reports, and the real product config that cites a business workbook.
SKIP_PREFIXES = (
    "artifacts/",
    "inbox/",
    "logs/",
    ".venv/",
    ".workbuddy/",
    "samples/history_sample/",
    "samples/离线示例报告/",
    "config/products/",
)
PARENT_CMDS = (
    "启动BrowserSkill.cmd",
    "打开最新报告.cmd",
    "离线演示报告.cmd",
    "第1步-安装.cmd",
    "第2步-环境检查.cmd",
)
OFFICIAL_ROOT = Path(r"C:\PR423")


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True, check=True).stdout.strip()


def dump_like(obj: dict, like: bytes) -> bytes:
    s = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
    if b"\r\n" in like:
        s = s.replace("\n", "\r\n")
    return s.encode("utf-8")


def bom(text: str) -> bytes:
    return b"\xef\xbb\xbf" + text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")


def zip_dir(src: Path, dest: Path, *, top: str | None) -> None:
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(src.rglob("*")):
            if "__pycache__" in p.parts:
                continue
            arc = (Path(top) / p.relative_to(src)).as_posix() if top else p.relative_to(src).as_posix()
            if p.is_dir():
                z.writestr(arc + "/", b"")
            else:
                z.write(p, arc)


def guarded_out(path: Path) -> Path:
    out = path.resolve()
    if OFFICIAL_ROOT in out.parents or out == OFFICIAL_ROOT:
        raise SystemExit(f"refusing to write inside the official tree: {out}")
    if not str(out).startswith(str(REPO / "delivery")):
        raise SystemExit(f"output must stay under {REPO / 'delivery'}: {out}")
    return out


def copy_program(base: Path, dest: Path) -> None:
    """Copy the p5 program tree. dest is a new directory. base is never written."""
    for p in base.rglob("*"):
        if not p.is_file() or "__pycache__" in p.parts:
            continue
        rel = p.relative_to(base).as_posix()
        if rel.startswith(SKIP_PREFIXES) or rel == "VERSION" or rel in ("MANIFEST.json", "PRICERADAR_RUNTIME.json"):
            continue
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, target)


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True, type=Path, help="installed 4.2.3-p5 runtime (read only)")
    ap.add_argument("--out", type=Path, default=REPO / "delivery" / "priceradar-v4.2.3-p7-windows")
    ap.add_argument("--allow-dirty", action="store_true")
    a = ap.parse_args()
    base = a.base.resolve()
    if (base / "VERSION").read_text(encoding="utf-8").strip() != FROM:
        raise SystemExit(f"base runtime is not {FROM}: {base}")
    dirty = bool(git("status", "--porcelain", "--", "scripts", "packaging"))
    if dirty and not a.allow_dirty:
        raise SystemExit("scripts/ or packaging/ has uncommitted changes: commit first (or --allow-dirty for a rehearsal build)")
    commit = git("rev-parse", "HEAD")

    src = REPO / "scripts"
    changed = sorted(
        "scripts/" + p.relative_to(base / "scripts").as_posix()
        for p in (base / "scripts").rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
        and (src / p.relative_to(base / "scripts")).is_file()
        and sha(p) != sha(src / p.relative_to(base / "scripts"))
    )
    missing_req = [r for r in REQUIRED_CHANGED if r not in changed]
    if missing_req:
        raise SystemExit(f"expected p6/p7 files were not different from the p5 runtime: {missing_req}")
    clash = [r for r in NEW_FILES if (base / r).exists()]
    if clash:
        raise SystemExit(f"new files already in the base runtime: {clash}")
    missing = [r for r in NEW_FILES if not (REPO / r).is_file()]
    if missing:
        raise SystemExit(f"new files missing in the repo: {missing}")
    p10 = (REPO / "scripts" / "p10_skill_entry.py").read_text(encoding="utf-8")
    if "MAX_BATCH = 10" not in p10:
        raise SystemExit("p10_skill_entry.py does not set MAX_BATCH = 10")
    if "CONFIRMED_SINGLE_PAGE_NO_PAGER" not in (REPO / "scripts" / "p5_bsk_runtime.py").read_text(encoding="utf-8"):
        raise SystemExit("p6 single-page confirmation is missing from p5_bsk_runtime.py")
    skill = (PKG / "skill" / "SKILL.md").read_text(encoding="utf-8")
    if "version: 4.2.3-p7" not in skill or "runtime_required: 4.2.3-p7" not in skill:
        raise SystemExit("skill version does not require 4.2.3-p7")

    out = guarded_out(a.out)
    if out.exists():
        shutil.rmtree(out)
    pk = out / TOP_PATCH
    pay = pk / "payload"
    rt = pay / "runtime"
    for rel in changed + NEW_FILES:
        (rt / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / rel, rt / rel)

    vb = (base / "VERSION").read_bytes()
    (rt / "VERSION").write_bytes(vb.replace(FROM.encode(), TO.encode()))
    rb = (base / "PRICERADAR_RUNTIME.json").read_bytes()
    meta = json.loads(rb.decode("utf-8-sig"))
    meta.update({"version": TO, "build": "release", "source_commit": commit, "source_scripts_uncommitted_changes": dirty})
    meta["patches"] = list(meta.get("patches") or []) + [P7_NOTE]
    (rt / "PRICERADAR_RUNTIME.json").write_bytes(dump_like(meta, rb))
    mb = (base / "MANIFEST.json").read_bytes()
    man = json.loads(mb.decode("utf-8-sig"))
    man["version"] = TO
    for rel in changed + NEW_FILES + ["VERSION", "PRICERADAR_RUNTIME.json"]:
        man["files"][rel] = sha(rt / rel)
    (rt / "MANIFEST.json").write_bytes(dump_like(man, mb))

    meta_files = ["VERSION", "PRICERADAR_RUNTIME.json", "MANIFEST.json"]
    pm = {
        "from": FROM, "to": TO, "platform": "windows", "source_commit": commit, "dirty_build": dirty,
        "base": {rel: sha(base / rel) for rel in changed + meta_files},
        "files": {rel: sha(rt / rel) for rel in changed + NEW_FILES + meta_files},
        "new_files": NEW_FILES,
    }
    (pay / "patch_manifest.json").write_text(json.dumps(pm, ensure_ascii=False, indent=2), encoding="utf-8")
    for f in ("apply_patch.py", "compat_check.py"):
        shutil.copy2(PKG / "patch_p7" / f, pay / f)
    (pay / "update.ps1").write_bytes(bom((PKG / "patch_p7" / "update.ps1.txt").read_text(encoding="utf-8")))
    (pay / "rollback.ps1").write_bytes(bom((PKG / "patch_p7" / "rollback.ps1.txt").read_text(encoding="utf-8")))
    (pk / "更新到v4.2.3-p7.cmd").write_bytes(
        b'@echo off\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0payload\\update.ps1"\r\n')
    (pk / "回滚到v4.2.3-p5.cmd").write_bytes(
        b'@echo off\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0payload\\rollback.ps1"\r\n')
    shutil.copy2(PKG / "patch_p7" / "更新说明.md", pk / "更新说明.md")

    full = out / TOP_FULL
    full_rt = full / "runtime"
    copy_program(base, full_rt)
    for p in rt.rglob("*"):
        if p.is_file():
            dest = full_rt / p.relative_to(rt)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dest)
    (full_rt / "config" / "products").mkdir(parents=True, exist_ok=True)
    (full_rt / "config" / "products" / "README.txt").write_text(
        "本交付包不包含业务品项配置、原始监控清单和历史采集数据。\n", encoding="utf-8")
    for name in PARENT_CMDS:
        src_cmd = base.parent / name
        if not src_cmd.is_file():
            raise SystemExit(f"base package is missing {name}")
        shutil.copy2(src_cmd, full / name)
    shutil.copy2(PKG / "安装说明.md", full / "安装说明.md")
    sk = full / "WorkBuddy技能包" / "priceradar"
    shutil.copytree(PKG / "skill", sk)
    zip_dir(sk, full / "WorkBuddy技能包" / SKILL_ZIP, top=None)

    zip_dir(pk, out / PATCH_ZIP, top=TOP_PATCH)
    zip_dir(full, out / FULL_ZIP, top=TOP_FULL)
    zip_dir(sk, out / SKILL_ZIP, top=None)
    shutil.copy2(PKG / "patch_p7" / "更新说明.md", out / "更新说明.md")
    shutil.copy2(PKG / "安装说明.md", out / "安装说明.md")
    names = [PATCH_ZIP, FULL_ZIP, SKILL_ZIP, "更新说明.md", "安装说明.md"]
    sums = {n: sha(out / n) for n in names}
    (out / "SHA256SUMS.txt").write_text("".join(f"{h}  {n}\n" for n, h in sums.items()), encoding="utf-8")
    info = {
        "built_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "from": FROM, "to": TO, "source_commit": commit, "dirty_build": dirty,
        "base_runtime": str(base), "changed": changed, "new_files": NEW_FILES,
        "excluded_prefixes": list(SKIP_PREFIXES), "sha256": sums,
    }
    (out / "build_info.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"source_commit": commit, "dirty_build": dirty, "changed": changed, "new_files": NEW_FILES,
                      "sha256": sums}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
