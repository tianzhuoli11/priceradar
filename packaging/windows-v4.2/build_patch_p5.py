"""Build the Windows update package 4.2.3-p4 -> 4.2.3-p5 and the WorkBuddy skill ZIP.

  python packaging/windows-v4.2/build_patch_p5.py --base <installed 4.2.3-p4 runtime> [--out DIR] [--allow-dirty]

- The base runtime is only READ (hashes of the files the patch replaces, its VERSION / PRICERADAR_RUNTIME.json /
  MANIFEST.json). Nothing is written there.
- Program files come from this repository's scripts/; the update scripts and notes from packaging/windows-v4.2/patch_p5/;
  the skill from packaging/windows-v4.2/skill/.
- Refuses a dirty scripts/ or packaging/ tree unless --allow-dirty (rehearsal builds): a release package must match a commit.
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
FROM, TO = "4.2.3-p4", "4.2.3-p5"
TOP = "PriceRadar-v4.2.3-p5-Win-补丁"
PATCH_ZIP = "priceradar-v4.2.3-p5-windows-patch-from-4.2.3-p4.zip"
SKILL_ZIP = "priceradar-workbuddy-skill-v4.2.3-p5-windows.zip"
# p5 modules and offline tests that the 4.2.3-p4 runtime does not have
NEW_FILES = [
    "scripts/priceradar_paths.py",
    "scripts/priceradar_page_jump.py",
    "scripts/priceradar_perf.py",
    "scripts/priceradar_run_pointer.py",
    "scripts/fixtures/p5_fast_error_evidence_test.py",
    "scripts/fixtures/p5_page_jump_test.py",
    "scripts/fixtures/p5_perf_test.py",
    "scripts/fixtures/p5_run_pointer_test.py",
    "scripts/fixtures/p5_runtime_paths_test.py",
    "scripts/fixtures/p5_scan_profile_test.py",
    "scripts/fixtures/real_bsk060_countdown_refusal_20261206.json",
]
P5_NOTE = ("p5: safe resume after any pause (R1, run-pointer-v1 decision matrix; STOPPED_ACCESS resumes the same run), "
           "Active / Attempt run protection and verified history takeover (R2), runtime path isolation (paths-v1), "
           "optional page jump for resumes (page-jump-v2, --nav-strategy jump at plan), optional adaptive fast scan "
           "(--scan-profile fast at plan), perf statistics (pr-perf-v1), failed-page evidence, newest total-pages hint "
           "and report-only cross-day resume notes (pages-hint-v1); defaults unchanged (p4 scan, walk)")


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True, check=True).stdout.strip()


def dump_like(obj: dict, like: bytes) -> bytes:
    """JSON in the base file's style (indent 2, its line ending, UTF-8 without BOM)."""
    s = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
    if b"\r\n" in like:
        s = s.replace("\n", "\r\n")
    return s.encode("utf-8")


def bom(text: str) -> bytes:
    return b"\xef\xbb\xbf" + text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")


def zip_dir(src: Path, dest: Path, *, top: str | None) -> None:
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(src.rglob("*")):
            arc = (Path(top) / p.relative_to(src)).as_posix() if top else p.relative_to(src).as_posix()
            if p.is_dir():
                z.writestr(arc + "/", b"")
            else:
                z.write(p, arc)


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True, type=Path, help="installed 4.2.3-p4 runtime (read only)")
    ap.add_argument("--out", type=Path, default=REPO / "delivery" / "priceradar-v4.2.3-p5-windows-patch")
    ap.add_argument("--allow-dirty", action="store_true")
    a = ap.parse_args()
    base = a.base.resolve()
    if (base / "VERSION").read_text(encoding="utf-8").strip() != FROM:
        raise SystemExit(f"base runtime is not {FROM}: {base}")
    dirty = bool(git("status", "--porcelain", "--", "scripts", "packaging"))
    if dirty and not a.allow_dirty:
        raise SystemExit("scripts/ or packaging/ has uncommitted changes: commit first (or --allow-dirty for a rehearsal build)")
    commit = git("rev-parse", "--short", "HEAD")

    src = REPO / "scripts"
    changed = sorted(p.relative_to(base).as_posix() for p in (base / "scripts").rglob("*")
                     if p.is_file() and "__pycache__" not in p.parts
                     and (src / p.relative_to(base / "scripts")).is_file()
                     and sha(p) != sha(src / p.relative_to(base / "scripts")))
    clash = [r for r in NEW_FILES if (base / r).exists()]
    if clash:
        raise SystemExit(f"new files already in the base runtime: {clash}")
    missing = [r for r in NEW_FILES if not (REPO / r).is_file()]
    if missing:
        raise SystemExit(f"new files missing in the repo: {missing}")

    out = a.out.resolve()
    if out.exists():
        shutil.rmtree(out)
    pk = out / TOP
    pay = pk / "payload"
    rt = pay / "runtime"
    for rel in changed + NEW_FILES:
        (rt / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / rel, rt / rel)

    # version metadata, in the base files' own format
    vb = (base / "VERSION").read_bytes()
    (rt / "VERSION").write_bytes(vb.replace(FROM.encode(), TO.encode()))
    rb = (base / "PRICERADAR_RUNTIME.json").read_bytes()
    meta = json.loads(rb.decode("utf-8-sig"))
    meta.update({"version": TO, "build": "release", "source_commit": commit, "source_scripts_uncommitted_changes": dirty})
    meta["patches"] = list(meta.get("patches") or []) + [P5_NOTE]
    meta["defaults"] = {"scan_profile": "p4", "nav_strategy": "walk"}
    (rt / "PRICERADAR_RUNTIME.json").write_bytes(dump_like(meta, rb))
    mb = (base / "MANIFEST.json").read_bytes()
    man = json.loads(mb.decode("utf-8-sig"))
    man["version"] = TO
    for rel in changed + NEW_FILES + ["VERSION", "PRICERADAR_RUNTIME.json"]:
        man["files"][rel] = sha(rt / rel)
    (rt / "MANIFEST.json").write_bytes(dump_like(man, mb))

    meta_files = ["VERSION", "PRICERADAR_RUNTIME.json", "MANIFEST.json"]
    pm = {"from": FROM, "to": TO, "platform": "windows", "source_commit": commit, "dirty_build": dirty,
          "base": {rel: sha(base / rel) for rel in changed + meta_files},
          "files": {rel: sha(rt / rel) for rel in changed + NEW_FILES + meta_files},
          "new_files": NEW_FILES}
    (pay / "patch_manifest.json").write_text(json.dumps(pm, ensure_ascii=False, indent=2), encoding="utf-8")
    for f in ("apply_patch.py", "compat_check.py"):
        shutil.copy2(PKG / "patch_p5" / f, pay / f)
    (pay / "update.ps1").write_bytes(bom((PKG / "patch_p5" / "update.ps1.txt").read_text(encoding="utf-8")))
    (pay / "rollback.ps1").write_bytes(bom((PKG / "patch_p5" / "rollback.ps1.txt").read_text(encoding="utf-8")))
    (pk / "更新到v4.2.3-p5.cmd").write_bytes(
        b'@echo off\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0payload\\update.ps1"\r\n')
    (pk / "回滚到v4.2.3-p4.cmd").write_bytes(
        b'@echo off\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0payload\\rollback.ps1"\r\n')
    shutil.copy2(PKG / "patch_p5" / "更新说明.md", pk / "更新说明.md")

    # WorkBuddy skill: SKILL.md + references/ at the ZIP root (same layout as the 4.2.3 skill ZIP)
    sk = out / "WorkBuddy技能包" / "priceradar"
    shutil.copytree(PKG / "skill", sk)
    zip_dir(pk, out / PATCH_ZIP, top=TOP)
    zip_dir(sk, out / SKILL_ZIP, top=None)

    shutil.copy2(PKG / "patch_p5" / "更新说明.md", out / "更新说明.md")
    shutil.copy2(PKG / "patch_p5" / "五SKU正式验收提示词.md", out / "五SKU正式验收提示词.md")
    sums = {PATCH_ZIP: sha(out / PATCH_ZIP), SKILL_ZIP: sha(out / SKILL_ZIP)}
    (out / "SHA256SUMS.txt").write_text("".join(f"{h}  {n}\n" for n, h in sums.items()), encoding="utf-8")
    info = {"built_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "from": FROM, "to": TO,
            "source_commit": commit, "dirty_build": dirty, "base_runtime": str(base), "changed": changed,
            "new_files": NEW_FILES, "sha256": sums}
    (out / "build_info.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
