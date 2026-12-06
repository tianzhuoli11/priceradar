"""
Build PriceRadar v4.2.3-p4 for macOS (Apple silicon) + its WorkBuddy skill — offline, no JD access.

  python packaging/macos-v4.2.3-p4/build_macos_p4.py [--rebuild]
  python packaging/macos-v4.2.3-p4/build_macos_p4.py --sums-only      (refresh 交付清单 / SHA256SUMS after docs)

Reads (never writes): scripts/ (the p4 baseline, sha256-checked), config/, templates/, the two saved sample runs,
packaging/macos-v4.2.3-p4/ (Mac edits, overlay modules, shell tools, skill, docs) and the arm64 wheels inside
dist/priceradar-v4.2.3-macos-full.zip (sha256-checked against that zip's MANIFEST).
Writes ONLY delivery/priceradar-v4.2.3-p4-macos/ (replaced only with --rebuild). Windows deliveries, earlier Mac
deliveries, dist/ and artifacts/ are never touched. The sample report is rendered in a short temporary folder
(Windows MAX_PATH) that is removed afterwards.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SRC = ROOT / "scripts"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


p11 = _load("p14_p11", SRC / "p11_build_delivery.py")
me = _load("p14_mac_edits", HERE / "mac_edits.py")

VERSION = "4.2.3-p4"
SKILL_VERSION = "4.2.3-p4"
TOP = "PriceRadar-v4.2.3-p4-macOS-AppleSilicon"
OUT = ROOT / "delivery" / "priceradar-v4.2.3-p4-macos"
STAGE = OUT / TOP
RT = STAGE / "runtime"
FULL_ZIP = OUT / f"{TOP}.zip"
SKILL_ZIP_NAME = "priceradar-workbuddy-skill-v4.2.3-p4-macos.zip"
SKILL_ZIP = OUT / SKILL_ZIP_NAME
DOCS = OUT / "docs"
SUMS = OUT / "SHA256SUMS.txt"
LISTING = OUT / "交付清单.json"
WHEEL_SRC_ZIP = ROOT / "dist" / "priceradar-v4.2.3-macos-full.zip"
WHEEL_SRC_TOP = "PriceRadar-v4.2.3-macOS/runtime/"
CLOSURE = list(p11.CLOSURE)  # 15 modules, same as the Windows p4 runtime
OVERLAY = ["priceradar_fsio.py", "priceradar_tools.py"]
TESTS_SHIPPED = {  # offline regressions shipped with the runtime (`PR selftest` runs them on the Mac, no JD)
    **{f"fixtures/{n}": SRC / "fixtures" / n for n in (
        "segment_recovery_test.py", "sku_exact_match_test.py", "bsk_cooperation_sync_test.py",
        "bsk_observation_stale_test.py", "bsk_promo_modal_test.py", "real_interrupted_b913a_20261203.json",
        "real_b913a1s_complete_20261203.json", "real_bsk060_observation_refusal_20261202.json",
        "real_bsk060_promo_modal_page3_20261203.json")},
    "fixtures/mac_fileops_test.py": HERE / "tests" / "mac_fileops_test.py",
}
FIXTURE_ID_SWAP = {"2636aa80": "fx0b5c01"}  # real BSK browser instance id → neutral fixture id
FIXTURE_WIN_RUNTIME = re.compile(r"^[A-Za-z]:\\(?:[^\\]+\\)*?runtime\\")  # C:\…\runtime\ (a recorded Windows runtime)
FIXTURE_MAC_DATA = "/Users/fixture/PriceRadarWork/"  # the data folder layout of the Mac build


def posix_paths(v):
    """Every string that is an absolute path under a recorded Windows runtime → the same path in a Mac data folder."""
    if isinstance(v, dict):
        return {k: posix_paths(x) for k, x in v.items()}
    if isinstance(v, list):
        return [posix_paths(x) for x in v]
    if isinstance(v, str) and FIXTURE_WIN_RUNTIME.match(v):
        return FIXTURE_MAC_DATA + FIXTURE_WIN_RUNTIME.sub("", v).replace("\\", "/")
    return v
COMMANDS = {  # top-level double-click files → runtime/tools/<script> <args>
    "安装前检查.command": ("precheck.sh", ""),
    "第1步-安装.command": ("install.sh", ""),
    "第2步-环境检查.command": ("launch.sh", "doctor"),
    "启动BrowserSkill.command": ("launch.sh", "start-bsk"),
    "打开数据文件夹.command": ("launch.sh", "open-data"),
    "打开表格收件箱.command": ("launch.sh", "open-inbox"),
    "打开最新报告.command": ("launch.sh", "open-latest"),
    "离线演示报告.command": ("launch.sh", "demo"),
    "PriceRadar状态.command": ("launch.sh", "health"),
}
EXEC_SUFFIX = {".command", ".sh"}
PKG_DOCS = ["安装说明.md", "卸载与数据说明.md"]  # inside the full zip (top level)


def write_lf(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(text.replace("\r\n", "\n").encode("utf-8"))


def sha(p: Path) -> str:
    return p11.sha256(p)


def zip_unix(src: Path, dest: Path, arc_root: str = "") -> None:
    """ZIP with Unix permissions (Archive Utility keeps them): .command/.sh 0755, files 0644, dirs 0755; UTF-8 names."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".building")
    stamp = time.localtime()[:6]
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        if arc_root:
            zi = zipfile.ZipInfo(arc_root + "/", stamp)
            zi.create_system, zi.external_attr = 3, (0o40755 << 16) | 0x10
            z.writestr(zi, b"")
        for p in sorted(src.rglob("*")):
            rel = p.relative_to(src).as_posix()
            name = f"{arc_root}/{rel}" if arc_root else rel
            if p.is_dir():
                zi = zipfile.ZipInfo(name + "/", stamp)
                zi.create_system, zi.external_attr = 3, (0o40755 << 16) | 0x10
                z.writestr(zi, b"")
            else:
                zi = zipfile.ZipInfo(name, stamp)
                zi.create_system = 3
                zi.external_attr = (0o100755 if p.suffix in EXEC_SUFFIX else 0o100644) << 16
                zi.compress_type = zipfile.ZIP_STORED if p.suffix == ".whl" else zipfile.ZIP_DEFLATED
                z.writestr(zi, p.read_bytes())
    os.replace(tmp, dest)


def mac_scripts() -> dict[str, str]:
    """name → Mac source text: p4 baseline (sha-checked) + anchored edits + overlay modules."""
    out: dict[str, str] = {}
    for stem in CLOSURE:
        name = f"{stem}.py"
        src = SRC / name
        want = me.BASE_SHA256.get(name)
        if not want or sha(src) != want:
            raise SystemExit(f"{name} is not the v4.2.3-p4 baseline (sha256 {sha(src)[:16]}…): refusing to build")
        out[name] = me.apply(name, src.read_text(encoding="utf-8"))
    for name in OVERLAY:
        out[name] = (HERE / "overlay" / "scripts" / name).read_text(encoding="utf-8")
    for name, text in out.items():
        compile(text, name, "exec")
    # closure (same traversal as p11.verify_closure, on the Mac texts) + the fsio import added by the Mac edits
    seen, todo = set(), ["p10_skill_entry", "p5f_collect_all_links", "priceradar_tools"]
    while todo:
        s = todo.pop()
        if s in seen:
            continue
        seen.add(s)
        if f"fixtures/{s}.py" in TESTS_SHIPPED:  # named by `selftest`; shipped under fixtures/, run as a subprocess
            continue
        if f"{s}.py" not in out:
            raise SystemExit(f"module closure incomplete: {s}.py is loaded but not shipped")
        txt = out[f"{s}.py"]
        todo += [m.group(1) or m.group(2) for m in p11.REF_RE.finditer(txt)]
        if "import priceradar_fsio" in txt:
            todo.append("priceradar_fsio")
    seen -= {Path(k).stem for k in TESTS_SHIPPED}
    if seen != {n[:-3] for n in out}:
        raise SystemExit(f"module closure mismatch: unused={sorted({n[:-3] for n in out} - seen)}")
    return out


def wheels() -> dict[str, bytes]:
    with zipfile.ZipFile(WHEEL_SRC_ZIP) as z:
        mf = json.loads(z.read(WHEEL_SRC_TOP + "MANIFEST.json"))
        out = {}
        for rel, digest in mf["wheels"].items():
            if not rel.startswith("wheels/macos-arm64/"):
                continue
            b = z.read(WHEEL_SRC_TOP + rel)
            if hashlib.sha256(b).hexdigest() != digest:
                raise SystemExit(f"wheel hash mismatch: {rel}")
            out[Path(rel).name] = b
    need = {x.split("==")[0].lower().replace("-", "_"): x.split("==")[1] for x in p11.LOCK}
    have = {n.split("-")[0].lower(): n.split("-")[1] for n in out}
    bad = sorted(k for k, v in need.items() if have.get(k) != v)
    plats = sorted({n[:-4].split("-")[-1] for n in out})
    if bad or any(p != "any" and "arm64" not in p and "universal2" not in p for p in plats):
        raise SystemExit(f"arm64 wheel set wrong: missing {bad}, platforms {plats}")
    greens = {n.split("-")[2] for n in out if n.startswith("greenlet-")}
    if greens != {"cp312", "cp313", "cp314"}:
        raise SystemExit(f"greenlet wheels {greens}")
    return out


def git_facts() -> tuple[str, bool]:
    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, cwd=ROOT).stdout.strip()
        dirty = bool(subprocess.run(["git", "status", "--porcelain", "--", "scripts", "packaging/macos-v4.2.3-p4"],
                                    capture_output=True, text=True, cwd=ROOT).stdout.strip())
        return commit or "unknown", dirty
    except OSError:
        return "unknown", True


def render_sample(rt: Path) -> dict:
    """Run the STAGED runtime's offline demo in a short temp copy (Windows MAX_PATH), return the result line."""
    base = Path(os.environ.get("PRICERADAR_SHORT_TMP") or Path.home())
    tmp = Path(tempfile.mkdtemp(prefix="prm4b_", dir=base))
    try:
        work = tmp / "rt"
        shutil.copytree(rt, work, ignore=shutil.ignore_patterns("wheels"))
        env = {k: v for k, v in os.environ.items() if k != "PRICERADAR_DATA_DIR"}
        env.update(BSK_AUTO_START="0", PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
        r = subprocess.run([sys.executable, str(work / "scripts" / "priceradar_tools.py"), "demo", "--quiet"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(work), env=env, timeout=900)
        line = next((x for x in reversed(r.stdout.splitlines()) if x.startswith("PRICERADAR_TOOLS=")), "PRICERADAR_TOOLS={}")
        res = json.loads(line.split("=", 1)[1])
        if not res.get("ok"):
            raise SystemExit(f"sample demo failed: {r.stdout[-800:]} {r.stderr[-800:]}")
        doc = Path(res["report_html"]).read_text(encoding="utf-8")
        if "PriceRadar · 京东价格监控看板</title>" not in doc or "--bg:#0B1222" not in doc:
            raise SystemExit("sample report is not the v4.2 dark dashboard template")
        rep = rt / "samples" / "离线示例报告"
        rep.mkdir(parents=True)
        src_dir = Path(res["report_html"]).parent
        for key, name in (("report_html", "batch_report.html"), ("report_xlsx", "batch_report.xlsx"),
                          ("report_csv", "batch_candidates.csv")):
            if name.endswith(".html"):  # rendered on the build PC: LF like a report written on the Mac
                write_lf(rep / name, Path(res[key]).read_text(encoding="utf-8"))
            else:
                shutil.copy2(res[key], rep / name)
        shutil.copy2(src_dir / "evidence_all_candidates.json", rep / "evidence_all_candidates.json")
        return res
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def build(a: argparse.Namespace) -> None:
    if OUT.exists():
        if not a.rebuild:
            raise SystemExit(f"{OUT} exists (use --rebuild to replace this macOS p4 delivery only)")
        shutil.rmtree(OUT)
    scripts = mac_scripts()
    whl = wheels()
    commit, dirty = git_facts()
    built = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    for name, text in scripts.items():
        write_lf(RT / "scripts" / name, text)
    for rel, src in TESTS_SHIPPED.items():
        (RT / "scripts" / rel).parent.mkdir(parents=True, exist_ok=True)
        # the real-run fixtures carry the dev machine's BrowserSkill instance id: swap it for one neutral id in
        # EVERY shipped fixture (tests compare it only with itself); dev fixtures are not touched
        b = src.read_bytes()
        for real, neutral in FIXTURE_ID_SWAP.items():
            b = b.replace(real.encode(), neutral.encode())
        if src.suffix == ".json":  # recorded on the Windows test PC: its absolute paths → the same layout on a Mac
            b = json.dumps(posix_paths(json.loads(b.decode("utf-8"))), ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
        write_lf(RT / "scripts" / rel, b.decode("utf-8"))
    (RT / "config" / "products").mkdir(parents=True)
    write_lf(RT / "config" / "products" / "b913a.json", (ROOT / "config" / "products" / "b913a.json").read_text(encoding="utf-8"))
    (RT / "templates").mkdir()
    shutil.copy2(ROOT / "templates" / "batch_sku_input_template.xlsx", RT / "templates" / "batch_sku_input_template.xlsx")
    for sh in ("precheck.sh", "install.sh", "launch.sh"):
        write_lf(RT / "tools" / sh, (HERE / "runtime" / "tools" / sh).read_text(encoding="utf-8"))
    write_lf(RT / "requirements.lock.txt", "\n".join(p11.LOCK) + "\n")
    for n, b in whl.items():
        (RT / "wheels" / "macos-arm64").mkdir(parents=True, exist_ok=True)
        (RT / "wheels" / "macos-arm64" / n).write_bytes(b)
    write_lf(RT / "VERSION", VERSION + "\n")
    write_lf(RT / "README.md", "# PriceRadar 运行目录（macOS · Apple 芯片）\n\n这是程序本体，请不要改动其中的文件。使用方法见上一层的《安装说明.md》。\n\n"
                               "安装后实际运行的是 `~/Library/Application Support/PriceRadar/runtime` 中的副本；"
                               "巡检数据保存在数据文件夹（默认 `~/PriceRadarWork`）。\n\n"
                               "- `scripts/`：程序（`scripts/fixtures/` 是离线自检）\n- `tools/`：安装、环境检查与启动脚本\n"
                               "- `wheels/macos-arm64/`：Apple 芯片离线依赖（只在安装时使用）\n- `samples/`：示例表格、离线样本与示例看板\n")
    write_lf(RT / "PRICERADAR_RUNTIME.json", json.dumps({
        "name": "PriceRadar runtime", "version": VERSION, "platform": "macos", "arch": ["arm64"],
        "target": "Apple M2 · macOS 15.6 · WorkBuddy · Google Chrome · BrowserSkill", "macos_min": "11.0",
        "python": "3.12–3.14 (arm64)", "entry": "scripts/p10_skill_entry.py", "build_date_utc": built,
        "band_rule": "max(0, red_line - 20) <= card_price < red_line", "sku_match_rules": "sku-exact-v1",
        "segment": {"pages": 4, "seconds": 330, "hard_timeout_s": 480}, "max_pages_per_sku": 60, "max_skus_per_batch": 5,
        "data_folder": "PRICERADAR_DATA_DIR (installer default ~/PriceRadarWork = WorkBuddy workspace)",
        "status": {"BUILD_COMPLETE": True, "OFFLINE_VERIFIED": "see docs/离线测试结果.md", "MAC_INSTALL_VERIFIED": False,
                   "MAC_WORKBUDDY_VERIFIED": False, "MAC_JD_VERIFIED": False},
        "source": {"baseline": "v4.2.3-p4 (Windows patch 2026-12-05)", "commit": commit, "uncommitted_changes": dirty,
                   "mac_edits": "packaging/macos-v4.2.3-p4/mac_edits.py"}}, ensure_ascii=False, indent=2))

    p11.build_sample_excel(RT / "samples" / "示例-商品红线监控.xlsx")
    ids = p11.copy_sample_runs(RT / "samples" / "history_sample")
    res = render_sample(RT)
    for d in list(RT.rglob("__pycache__")):
        shutil.rmtree(d)

    files = {p.relative_to(RT).as_posix(): sha(p) for p in sorted(RT.rglob("*"))
             if p.is_file() and not p.relative_to(RT).as_posix().startswith("wheels/")}
    wheel_sums = {p.relative_to(RT).as_posix(): sha(p) for p in sorted((RT / "wheels").rglob("*.whl"))}
    write_lf(RT / "MANIFEST.json", json.dumps({"version": VERSION, "platform": "macos", "arch": "arm64", "build_date_utc": built,
                                               "files": files, "wheels": wheel_sums}, ensure_ascii=False, indent=2))

    sk = STAGE / "WorkBuddy技能包"
    for p in sorted((HERE / "skill").rglob("*.md")):
        write_lf(sk / "priceradar" / p.relative_to(HERE / "skill"), p.read_text(encoding="utf-8"))
    if f"\n  version: {SKILL_VERSION}\n" not in (sk / "priceradar" / "SKILL.md").read_text(encoding="utf-8"):
        raise SystemExit("SKILL.md version line")
    zip_unix(sk / "priceradar", sk / SKILL_ZIP_NAME)

    for name in PKG_DOCS:
        write_lf(STAGE / name, (HERE / "docs" / name).read_text(encoding="utf-8"))
    for name, (script, arg) in COMMANDS.items():
        write_lf(STAGE / name, "#!/bin/bash\n# PriceRadar：在「访达」中双击运行。\n"
                               'DIR="$(cd "$(dirname "$0")" && pwd -P)" || exit 1\n'
                               f'exec /bin/bash "$DIR/runtime/tools/{script}"{" " + arg if arg else ""}\n')

    hits = p11.scrub_check(STAGE, p11.scrub_tokens(ids))
    if hits:
        raise SystemExit("privacy scrub failed:\n" + "\n".join(hits[:30]))
    zip_unix(STAGE, FULL_ZIP, TOP)
    shutil.copy2(sk / SKILL_ZIP_NAME, SKILL_ZIP)
    DOCS.mkdir(parents=True, exist_ok=True)
    for p in sorted((HERE / "docs").glob("*.md")):
        write_lf(DOCS / p.name, p.read_text(encoding="utf-8"))
    write_sums()
    print(json.dumps({"ok": True, "out": str(OUT), "full_zip": str(FULL_ZIP), "full_zip_bytes": FULL_ZIP.stat().st_size,
                      "skill_zip": str(SKILL_ZIP), "runtime_files": len(files), "wheels": len(wheel_sums),
                      "demo_summary": res.get("summary"), "build_date_utc": built, "commit": commit, "uncommitted": dirty},
                     ensure_ascii=False, indent=2))


def write_sums() -> None:
    items = [p for p in sorted(OUT.rglob("*")) if p.is_file() and p not in (SUMS, LISTING) and TOP not in p.relative_to(OUT).parts]
    write_lf(SUMS, "".join(f"{sha(p)}  {p.relative_to(OUT).as_posix()}\n" for p in items))
    rt_version = (RT / "VERSION").read_text(encoding="utf-8").strip() if (RT / "VERSION").exists() else None
    meta = json.loads((RT / "PRICERADAR_RUNTIME.json").read_text(encoding="utf-8")) if (RT / "PRICERADAR_RUNTIME.json").exists() else {}
    write_lf(LISTING, json.dumps({
        "product": "PriceRadar", "version": rt_version, "platform": "macOS · Apple silicon (arm64)",
        "build_date_utc": meta.get("build_date_utc"),
        "status": meta.get("status"),
        "files": [{"path": str(p.resolve()), "bytes": p.stat().st_size, "sha256": sha(p)} for p in items],
        "staging_folder_unzipped": str(STAGE.resolve())}, ensure_ascii=False, indent=2))


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--rebuild", action="store_true")
    ap.add_argument("--sums-only", action="store_true")
    a = ap.parse_args()
    if a.sums_only:  # after the reports are written: refresh docs/ (not the zips) and the sums
        for name in PKG_DOCS:  # these are inside the full zip: they must not drift from it
            if (HERE / "docs" / name).read_bytes().replace(b"\r\n", b"\n") != (STAGE / name).read_bytes():
                raise SystemExit(f"{name} changed after the build: rebuild with --rebuild instead")
        DOCS.mkdir(parents=True, exist_ok=True)
        for p in sorted((HERE / "docs").glob("*.md")):
            write_lf(DOCS / p.name, p.read_text(encoding="utf-8"))
        write_sums()
        print(SUMS.read_text(encoding="utf-8"))
        return 0
    build(a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
