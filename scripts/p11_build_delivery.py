"""
P11: build the deployable Windows delivery (runtime + WorkBuddy skill) — offline, no JD access.

  python scripts/p11_build_delivery.py --wheels <dir with win_amd64 wheels> [--rebuild]
  python scripts/p11_build_delivery.py --sums-only

Reads the project (scripts, config, templates, two saved p5f runs as sample) and writes ONLY:
  delivery/priceradar-v4.0.0-windows/   staging copy (unzipped)
  dist/priceradar-v4.0.0-windows-full.zip, dist/priceradar-workbuddy-skill-v4.0.0-windows.zip,
  dist/PriceRadar-v4.0.0-*.{md,html,xlsx}, dist/SHA256SUMS-v4.0.0-windows.txt
Existing v1/v2/v3 files are never touched; v4 outputs are only replaced with --rebuild.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "scripts"
PKG = ROOT / "packaging" / "windows-v4"
VERSION = "4.0.0"
TOP = "PriceRadar-v4"
STAGE_PARENT = ROOT / "delivery" / f"priceradar-v{VERSION}-windows"
STAGE = STAGE_PARENT / TOP
RT = STAGE / "runtime"
DIST = ROOT / "dist"
FULL_ZIP = DIST / f"priceradar-v{VERSION}-windows-full.zip"
SKILL_ZIP_NAME = f"priceradar-workbuddy-skill-v{VERSION}-windows.zip"
SKILL_ZIP = DIST / SKILL_ZIP_NAME
GUIDE = DIST / f"PriceRadar-v{VERSION}-Windows安装说明.md"
SAMPLE_HTML = DIST / f"PriceRadar-v{VERSION}-离线示例报告.html"
SAMPLE_REPORT_XLSX = DIST / f"PriceRadar-v{VERSION}-离线示例报告.xlsx"
SAMPLE_INPUT = DIST / f"PriceRadar-v{VERSION}-示例-商品红线监控.xlsx"
ACCEPT = DIST / f"PriceRadar-v{VERSION}-验收报告.md"
SUMS = DIST / f"SHA256SUMS-v{VERSION}-windows.txt"
V4_OUTPUTS = [FULL_ZIP, SKILL_ZIP, GUIDE, SAMPLE_HTML, SAMPLE_REPORT_XLSX, SAMPLE_INPUT]
BUILD_KIND = "release"
WIN_VERSIONS = ("4.0.0", "4.2.3")


def configure(version: str) -> None:
    """Output names per Windows build. Called from main() only, so modules importing these helpers
    (p13_build_macos) keep the 4.0.0 defaults and never parse this script's arguments."""
    global VERSION, TOP, PKG, STAGE_PARENT, STAGE, RT, FULL_ZIP, SKILL_ZIP_NAME, SKILL_ZIP, GUIDE, SAMPLE_HTML
    global SAMPLE_REPORT_XLSX, SAMPLE_INPUT, ACCEPT, SUMS, V4_OUTPUTS, BUILD_KIND
    if version not in WIN_VERSIONS:
        raise SystemExit(f"unknown Windows version {version}")
    if version == "4.0.0":
        return
    # 4.2.3: Windows test build with the same program as macOS v4.2.3 (for Windows ↔ Mac comparison runs)
    VERSION, BUILD_KIND = version, "test"
    tag = f"v{version}-windows-test"
    PKG = ROOT / "packaging" / "windows-v4.2"
    TOP = f"PriceRadar-v{version}-Win"  # short: deep job paths must stay under Windows MAX_PATH (260)
    STAGE_PARENT = ROOT / "delivery" / f"pr-v{version}-wintest"
    STAGE = STAGE_PARENT / TOP
    RT = STAGE / "runtime"
    FULL_ZIP = DIST / f"priceradar-{tag}-full.zip"
    SKILL_ZIP_NAME = f"priceradar-workbuddy-skill-{tag}.zip"
    SKILL_ZIP = DIST / SKILL_ZIP_NAME
    P = f"PriceRadar-v{version}-Windows测试版"
    GUIDE = DIST / f"{P}安装说明.md"
    SAMPLE_HTML = DIST / f"{P}-离线示例报告.html"
    SAMPLE_REPORT_XLSX = DIST / f"{P}-离线示例报告.xlsx"
    SAMPLE_INPUT = DIST / f"{P}-示例-商品红线监控.xlsx"
    ACCEPT = DIST / f"{P}-离线验收报告.md"
    SUMS = DIST / f"SHA256SUMS-{tag}.txt"
    V4_OUTPUTS = [FULL_ZIP, SKILL_ZIP, GUIDE, SAMPLE_HTML, SAMPLE_REPORT_XLSX, SAMPLE_INPUT]

# Module closure of p10_skill_entry (+ the p5f collector it launches). Verified below.
CLOSURE = ["p10_skill_entry", "p10_band_report", "priceradar_upload_input", "priceradar_afh_import",
           "priceradar_excel_input", "p5p_fast_price_batch", "p5n_card_price_screen", "priceradar_model_match",
           "priceradar_sku_exact", "priceradar_run_recovery",
           "p5f_collect_all_links", "p3a_jd_search", "priceradar_candidate_adapt", "p5_bsk_runtime",
           "p5g_bsk_search_page2_probe"]
REF_RE = re.compile(r'''(?:_load|load_sibling)\(\s*["']([A-Za-z0-9_]+)["']|["']([A-Za-z0-9_]+)\.py["']''')
LOCK = ["playwright==1.64.0", "openpyxl==3.1.5", "et_xmlfile==2.0.0", "greenlet==3.5.6", "pyee==14.0.0",
        "typing_extensions==4.16.0"]
# Minimal historical sample: one complete SKU and one stopped by an access restriction.
SAMPLE_RUNS = {"B702A": "20261119T060501Z_collect_382746", "E706A": "20261119T060339Z_collect_f7ed93"}
RUN_FILES = ["coverage.json", "checkpoint.json", "card_occurrences.json", "no_sku_ad_tiles.json", "bsk_open_search.json",
             "USER_COVERAGE_NOTE.json"]
REDACT_KEYS = {"browser_instance", "session_id"}
SAMPLE_ROWS = [  # header + rows in the AFH layout; red lines as in the project's own self-checks / fixtures
    ("B702A", "NK", "1层50张230餐巾纸", 1, "50张/包", "-", 96, "箱", 103),
    ("E706A", "NK", "唯洁雅2层50张230餐巾纸", 2, "50张/包", "-", 72, "箱", 112),
    ("B913A", "HT", "1层三折200张擦手纸", 1, "200张/包", "-", 20, "箱", 127),
    ("B913AC", "HT", "1层三折200张擦手纸", 1, "200张/包", "-", 20, "箱", 100),
    ("B913A1S", "HT", "清风1层200张/包*20擦手纸B913A1S", 1, "200张/包", "-", 20, "箱", 89),
    ("BJ02A1C", "JRT", "原木纯品3层平纹200米珍宝卷纸", 3, "200米/卷", "-", 12, "箱", 118),
    ("Z915A", "HT", "（自然宣言）1层200张/包*20擦手纸", 1, "200张/包", "-", 20, "箱", 95),
    ("BJ00AB", "JRT", "舒柔纯品3层平纹180米珍宝卷纸", 3, "180米/卷", "-", 12, "箱", None),
    ("B915A", "HT", "质韧纯品1层200张/包*20包", 1, "200张/包", "-", 20, "包", 99),
    ("BR40AB", "IF", "3层100抽/包*6*4抽取式面巾纸", 3, "100抽/包", 6, 4, "箱", "不允许线上售卖"),
]
HEADER = ("监控SKU", "品类", "品名", "层数", "单包抽数/克重", "中包/提入数", "箱规数量", "单位", "26年新管控价")
CMD_FILES = {
    "第1步-安装.cmd": r'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0runtime\tools\install.ps1"',
    "第2步-环境检查.cmd": r'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0runtime\tools\launch.ps1" -Action doctor',
    "启动BrowserSkill.cmd": r'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0runtime\tools\launch.ps1" -Action start-bsk',
    "离线演示报告.cmd": r'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0runtime\tools\launch.ps1" -Action demo',
    "打开最新报告.cmd": r'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0runtime\tools\launch.ps1" -Action open-latest',
}
TEXT_EXT = {".py", ".md", ".txt", ".json", ".ps1", ".cmd", ".html", ".csv"}


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_text(p: Path, text: str, *, bom: bool = False, crlf: bool = False) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    text = text.replace("\r\n", "\n")
    if crlf:
        text = text.replace("\n", "\r\n")
    p.write_bytes((b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8"))


def verify_closure() -> None:
    seen, todo = set(), ["p10_skill_entry", "p5f_collect_all_links"]
    while todo:
        s = todo.pop()
        if s in seen:
            continue
        seen.add(s)
        txt = (SRC / f"{s}.py").read_text(encoding="utf-8")
        todo += [m.group(1) or m.group(2) for m in REF_RE.finditer(txt)]
    if seen != set(CLOSURE):
        raise SystemExit(f"module closure changed: extra={sorted(seen - set(CLOSURE))} missing={sorted(set(CLOSURE) - seen)}")


def redact(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: ("redacted-sample" if k in REDACT_KEYS and obj[k] else redact(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    if isinstance(obj, str) and str(ROOT).lower() in obj.lower():  # e.g. pager_screenshot (screenshots are not shipped)
        i = obj.lower().index(str(ROOT).lower())
        return obj[:i] + "<采集机本地路径，已删除>" + obj[i + len(str(ROOT)):].replace(str(ROOT), "")
    return obj


def build_sample_excel(path: Path) -> None:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "监控SKU示例"
    ws.append(HEADER)
    for r in SAMPLE_ROWS:
        ws.append(list(r))
    for col, w in zip("ABCDEFGHI", (12, 8, 34, 6, 14, 12, 10, 6, 14)):
        ws.column_dimensions[col].width = w
    note = wb.create_sheet("说明")
    for line in ("这是 PriceRadar 的示例表格，红线为演示用数值，请换成你自己的监控清单。",
                 "必须有的列：监控SKU（或 SKU / 商品型号）、单位（必须是「箱」）、红线价或管控价（如「26年新管控价」）。",
                 "品类、品名、层数、规格、箱规数量有就填。",
                 "最后三行演示不会被采集的情况：缺红线、单位不是「箱」、禁售条目。",
                 "每批最多 10 个 SKU，其余留到下一批。"):
        note.append([line])
    note.column_dimensions["A"].width = 100
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def copy_sample_runs(dst: Path) -> list[str]:
    ids: list[str] = []
    skus = []
    for sku, run in SAMPLE_RUNS.items():
        src = ROOT / "artifacts" / "collect_all_runs" / run
        out = dst / "runs" / run
        (out / "pages").mkdir(parents=True)
        for name in RUN_FILES:
            if (src / name).is_file():
                data = json.loads((src / name).read_text(encoding="utf-8"))
                for k in REDACT_KEYS:
                    if isinstance(data, dict) and isinstance(data.get(k), str) and data[k]:
                        ids.append(data[k])
                write_text(out / name, json.dumps(redact(data), ensure_ascii=False, indent=2))
        for pf in sorted((src / "pages").glob("page_*.json")):
            write_text(out / "pages" / pf.name, json.dumps(redact(json.loads(pf.read_text(encoding="utf-8"))),
                                                           ensure_ascii=False, indent=2))
        skus.append({"sku": sku, "collect": {"run_dir": f"runs/{run}"}})
    write_text(dst / "batch_checkpoint.json", json.dumps(
        {"note": "离线样本：2026-11-19 京东搜索卡片的历史采集（已删去截图与本机标识），只用于演示和验收，不是实时价格。",
         "skus": skus}, ensure_ascii=False, indent=2))
    return ids


def scrub_tokens(extra: list[str]) -> list[str]:
    toks = {str(Path.home()), str(ROOT), "Desktop\\love", "Desktop/love", getpass.getuser() + "\\", "C:\\Users\\",
            "C:\\\\Users\\\\", "@gmail.com"}
    return sorted({t for t in toks | set(extra) if t and len(t) >= 4}, key=len, reverse=True)


def scrub_check(base: Path, tokens: list[str]) -> list[str]:
    hits = []
    for p in base.rglob("*"):
        if not p.is_file():
            continue
        blobs: list[tuple[str, str]] = []
        if p.suffix.lower() in TEXT_EXT:
            blobs.append((str(p), p.read_text(encoding="utf-8", errors="replace")))
        elif p.suffix.lower() == ".xlsx":
            with zipfile.ZipFile(p) as z:
                blobs += [(f"{p}!{n}", z.read(n).decode("utf-8", "replace")) for n in z.namelist() if n.endswith(".xml")]
        for where, text in blobs:
            low = text.lower()
            for t in tokens:
                if t.lower() in low:
                    hits.append(f"{where}: {t[:12]}…")
    return hits


def zip_dir(src: Path, dest: Path, arc_root: str = "") -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".zip.tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for p in sorted(src.rglob("*")):
            rel = p.relative_to(src).as_posix()
            name = f"{arc_root}/{rel}" if arc_root else rel
            if p.is_dir():
                z.writestr(name + "/", b"")
            else:
                z.write(p, name)
    os.replace(tmp, dest)


def write_sums() -> None:
    files = [p for p in V4_OUTPUTS + [ACCEPT] if p.is_file()]
    write_text(SUMS, "".join(f"{sha256(p)}  {p.name}\n" for p in files))


def build(a: argparse.Namespace) -> None:
    verify_closure()
    wheels = sorted(Path(a.wheels).glob("*.whl"))
    need = {re.split(r"==", x)[0].lower().replace("-", "_") for x in LOCK}
    have = {w.name.split("-")[0].lower() for w in wheels}
    if need - have:
        raise SystemExit(f"missing wheels: {sorted(need - have)}")
    existing = [p for p in V4_OUTPUTS if p.exists()] + ([STAGE_PARENT] if STAGE_PARENT.exists() else [])
    if existing and not a.rebuild:
        raise SystemExit("v4 outputs already exist (use --rebuild to replace v4 only): " + ", ".join(map(str, existing)))
    if STAGE_PARENT.exists():
        shutil.rmtree(STAGE_PARENT)

    # runtime: code, data, tools
    for stem in CLOSURE:
        shutil.copy2(SRC / f"{stem}.py", (RT / "scripts").mkdir(parents=True, exist_ok=True) or RT / "scripts" / f"{stem}.py")
    shutil.copy2(PKG / "runtime" / "scripts" / "priceradar_tools.py", RT / "scripts" / "priceradar_tools.py")
    (RT / "scripts" / "fixtures").mkdir()
    shutil.copy2(SRC / "fixtures" / "start_bsk_daemon.ps1", RT / "scripts" / "fixtures" / "start_bsk_daemon.ps1")
    (RT / "config" / "products").mkdir(parents=True)
    shutil.copy2(ROOT / "config" / "products" / "b913a.json", RT / "config" / "products" / "b913a.json")
    (RT / "templates").mkdir()
    shutil.copy2(ROOT / "templates" / "batch_sku_input_template.xlsx", RT / "templates" / "batch_sku_input_template.xlsx")
    for name in ("install.ps1", "launch.ps1"):
        write_text(RT / "tools" / name, (PKG / "runtime" / "tools" / name).read_text(encoding="utf-8"), bom=True, crlf=True)
    write_text(RT / "requirements.lock.txt", "\n".join(LOCK) + "\n")
    (RT / "wheels").mkdir()
    for w in wheels:
        shutil.copy2(w, RT / "wheels" / w.name)
    write_text(RT / "VERSION", VERSION + "\n")
    write_text(RT / "inbox" / "说明.txt", "WorkBuddy 找不到你上传的表格时，把 .xlsx 复制到这个文件夹，再告诉 WorkBuddy 文件名。\n"
                                         "开始巡检后表格会被复制到任务目录，这里的文件可以删除。\n", crlf=True)
    write_text(RT / "README.md", "# PriceRadar 运行目录\n\n这是程序本体，请不要改动其中的文件。使用方法见上一层的《安装说明.md》。\n\n"
                                 "- `scripts\\`：程序\n- `samples\\`：示例表格、离线样本与示例报告\n"
                                 "- `inbox\\`：放表格\n- `artifacts\\`：巡检任务与报告（首次运行后出现）\n"
                                 "- `logs\\`：安装与环境检查记录\n", crlf=True)
    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, cwd=ROOT).stdout.strip()
        dirty = bool(subprocess.run(["git", "status", "--porcelain", "--", "scripts"], capture_output=True, text=True,
                                    cwd=ROOT).stdout.strip())
    except OSError:
        commit, dirty = "unknown", True
    write_text(RT / "PRICERADAR_RUNTIME.json", json.dumps(
        {"name": "PriceRadar runtime", "version": VERSION, "platform": "windows", "build": BUILD_KIND, "python": "3.12–3.14 (64-bit)",
         "entry": "scripts/p10_skill_entry.py", "band_rule": "max(0, red_line - 20) <= card_price < red_line",
         "source_commit": commit, "source_scripts_uncommitted_changes": dirty}, ensure_ascii=False, indent=2))

    # samples
    build_sample_excel(RT / "samples" / "示例-商品红线监控.xlsx")
    ids = copy_sample_runs(RT / "samples" / "history_sample")

    # sample report: generated by the STAGED runtime (its own scripts, its own artifacts dir)
    r = subprocess.run([sys.executable, str(RT / "scripts" / "priceradar_tools.py"), "demo", "--quiet"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(RT),
                       env={**os.environ, "BSK_AUTO_START": "0", "PYTHONIOENCODING": "utf-8"}, timeout=600)
    line = next((x for x in reversed(r.stdout.splitlines()) if x.startswith("PRICERADAR_TOOLS=")), None)
    res = json.loads(line.split("=", 1)[1]) if line else {}
    if not res.get("ok"):
        raise SystemExit(f"sample demo failed: {r.stdout[-800:]} {r.stderr[-800:]}")
    rep = RT / "samples" / "离线示例报告"
    rep.mkdir()
    for key, name in (("report_html", "batch_report.html"), ("report_xlsx", "batch_report.xlsx"),
                      ("report_csv", "batch_candidates.csv")):
        shutil.copy2(res[key], rep / name)
    shutil.copy2(Path(res["report_html"]).with_name("evidence_all_candidates.json"), rep / "evidence_all_candidates.json")
    for d in (RT / "artifacts", RT / "logs"):
        shutil.rmtree(d, ignore_errors=True)
    for d in list(RT.rglob("__pycache__")):
        shutil.rmtree(d)

    # manifest over every runtime file
    files = {p.relative_to(RT).as_posix(): sha256(p) for p in sorted(RT.rglob("*")) if p.is_file()}
    write_text(RT / "MANIFEST.json", json.dumps({"version": VERSION, "files": files}, ensure_ascii=False, indent=2))

    # skill (zip at root: SKILL.md + references/) and an unzipped copy as fallback
    sk = STAGE / "WorkBuddy技能包"
    for p in (PKG / "skill").rglob("*.md"):
        write_text(sk / "priceradar" / p.relative_to(PKG / "skill"), p.read_text(encoding="utf-8"))
    zip_dir(sk / "priceradar", sk / SKILL_ZIP_NAME)

    # top level
    write_text(STAGE / "安装说明.md", (PKG / "安装说明.md").read_text(encoding="utf-8"), crlf=True)
    for name, cmd in CMD_FILES.items():
        write_text(STAGE / name, f"@echo off\n{cmd}\n", crlf=True)

    hits = scrub_check(STAGE, scrub_tokens(ids))
    if hits:
        raise SystemExit("privacy scrub failed:\n" + "\n".join(hits[:30]))

    zip_dir(STAGE, FULL_ZIP, TOP)
    shutil.copy2(sk / SKILL_ZIP_NAME, SKILL_ZIP)
    shutil.copy2(STAGE / "安装说明.md", GUIDE)
    shutil.copy2(rep / "batch_report.html", SAMPLE_HTML)
    shutil.copy2(rep / "batch_report.xlsx", SAMPLE_REPORT_XLSX)
    shutil.copy2(RT / "samples" / "示例-商品红线监控.xlsx", SAMPLE_INPUT)
    write_sums()
    print(json.dumps({"ok": True, "stage": str(STAGE), "full_zip": str(FULL_ZIP), "full_zip_bytes": FULL_ZIP.stat().st_size,
                      "skill_zip": str(SKILL_ZIP), "runtime_files": len(files), "demo_summary": res.get("summary"),
                      "source_commit": commit, "scripts_dirty": dirty}, ensure_ascii=False, indent=2))


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", default="4.0.0", choices=list(WIN_VERSIONS))
    ap.add_argument("--wheels")
    ap.add_argument("--rebuild", action="store_true")
    ap.add_argument("--sums-only", action="store_true")
    a = ap.parse_args()
    configure(a.version)
    if a.sums_only:
        write_sums()
        print(SUMS.read_text(encoding="utf-8"))
        return 0
    if not a.wheels:
        ap.error("--wheels is required")
    build(a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
