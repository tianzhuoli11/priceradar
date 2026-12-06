"""
P13 offline acceptance of the v4.2.0 macOS delivery — runs on the Windows development PC.

Never contacts JD and never starts BrowserSkill (every JD-capable command is refused by the entry's own gates or stops at
the browser check with BSK_EXE pointing to a missing file). What it can and cannot prove is printed with each result:
  A. package: structure, Unix permissions, LF/shebang, wheels per architecture, manifest, privacy, skill zip
  B. shell scripts: bash -n, bash 3.2 compatibility scan, and the installer / launcher decision logic under MOCKED
     macOS commands (uname, sw_vers, sysctl, python, bsk, caffeinate, curl, open) in Git Bash
  C. runtime: the package's own Python code, installed into a simulated "~/Library/Application Support/PriceRadar"
     (Chinese + spaces), driven through the exact SKILL.md one-liner under real bash: Excel → 5-SKU batch → pause /
     resume gates → reports (latest dark template) → HTML / Excel / CSV consistency → 20-yuan boundaries
  D. report rendering in Chrome and Edge (desktop + phone width)
Not provable here: a real macOS install (python venv on macOS, arm64/x86_64 wheels), the POSIX file lock and ps
check, BrowserSkill pairing, Safari, WorkBuddy import, a live JD search.

  python scripts/p13_macos_acceptance.py [--base DIR] [--skip-browser]
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
VERSION = sys.argv[sys.argv.index("--version") + 1] if "--version" in sys.argv else "4.2.0"
TAG = f"v{VERSION}-macos"
FULL_ZIP = DIST / f"priceradar-{TAG}-full.zip"
SKILL_TAG = f"v{VERSION}-macos" if VERSION in ("4.2.0", "4.2.3") else "v4.2.0-macos"  # patch releases reuse the 4.2.0 skill
SKILL_VERSION = SKILL_TAG[1:].split("-")[0]
SKILL_ZIP = DIST / f"priceradar-workbuddy-skill-{SKILL_TAG}.zip"
TOP = "PriceRadar-v4.2-macOS" if VERSION == "4.2.0" else f"PriceRadar-v{VERSION}-macOS"
WIN_WHEELS = ROOT / "delivery" / "priceradar-v4.0.0-windows" / "PriceRadar-v4" / "runtime" / "wheels"
GIT_BASH = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "usr" / "bin" / "bash.exe"  # plain MSYS bash: keeps PATH as given
CLOSURE = ["p10_skill_entry", "p10_band_report", "priceradar_upload_input", "priceradar_afh_import", "priceradar_excel_input",
           "p5p_fast_price_batch", "p5n_card_price_screen", "priceradar_model_match", "p5f_collect_all_links", "p3a_jd_search",
           "priceradar_candidate_adapt", "p5_bsk_runtime", "p5g_bsk_search_page2_probe"]
COMMANDS = ["第1步-安装.command", "第2步-环境检查.command", "启动BrowserSkill.command", "打开最新报告.command",
            "打开表格收件箱.command", "离线演示报告.command", "安装前检查.command"]
REQUIRED = ["安装说明.md", *COMMANDS, f"WorkBuddy技能包/priceradar-workbuddy-skill-{SKILL_TAG}.zip", "WorkBuddy技能包/priceradar/SKILL.md",
            "runtime/tools/install.sh", "runtime/tools/launch.sh", "runtime/tools/precheck.sh", "runtime/scripts/priceradar_tools.py",
            "runtime/requirements.lock.txt", "runtime/MANIFEST.json", "runtime/VERSION", "runtime/PRICERADAR_RUNTIME.json",
            "runtime/samples/示例-商品红线监控.xlsx", "runtime/samples/history_sample/batch_checkpoint.json",
            "runtime/samples/离线示例报告/batch_report.html", "runtime/config/products/b913a.json", "runtime/inbox/说明.txt",
            *[f"runtime/scripts/{s}.py" for s in CLOSURE]]
FORBIDDEN = [r"(^|/)\.git(/|$)", r"(^|/)\.venv(/|$)", r"__pycache__", r"\.pyc$", r"(^|/)browser_profiles(/|$)", r"(^|/)artifacts(/|$)",
             r"collect_all_runs", r"(^|/)shots(/|$)", r"\.png$", r"\.jpe?g$", r"(^|/)start\.md$", r"priceradar-project",
             r"(^|/)\.env$", r"cookie", r"(^|/)logs/.+", r"batch_summary\.json$", r"win_amd64", r"\.ps1$", r"\.cmd$", r"\.exe$",
             r"\.bat$", r"(^|/)\.DS_Store$"]
ORIG_RUNS = {"B702A": "20261119T060501Z_collect_382746", "E706A": "20261119T060339Z_collect_f7ed93"}
FOOT_NOTE = "本看板为京东搜索价格初筛结果，商品规格及实际到手价请以商品页面为准。"

results: list[dict[str, Any]] = []


def check(cid: str, area: str, name: str, ok: Any, detail: Any = "") -> bool:
    results.append({"id": cid, "area": area, "name": name, "ok": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + f"[{area}] {cid} {name} :: {str(detail)[:260]}", flush=True)
    return bool(ok)


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def tagged(text: str, prefix: str) -> dict[str, Any] | None:
    for line in reversed((text or "").splitlines()):
        if line.startswith(prefix):
            try:
                return json.loads(line[len(prefix):])
            except ValueError:
                return None
    return None


def tree(base: Path) -> dict[str, tuple[int, float]]:
    return {p.relative_to(base).as_posix(): (p.stat().st_size, p.stat().st_mtime) for p in base.rglob("*") if p.is_file()}


def bash(args: list[str], env: dict[str, str], timeout: int = 120, stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([str(GIT_BASH), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
                          timeout=timeout, input=stdin if stdin is not None else "")


def band_ok(price: Decimal | None, red: Decimal) -> bool:
    return price is not None and max(Decimal(0), red - 20) <= price < red


def dec(v: Any) -> Decimal | None:
    return None if v in (None, "") else Decimal(str(v))


def tech_template(doc: str, n_skus: int, n_band: int) -> tuple[bool, dict[str, Any]]:
    labels = re.findall(r"<span>(本次查询 SKU|查询商品链接|破价候选)</span><b>(\d+)", doc)
    heads = re.findall(r"<th[^>]*>(商品标题|红线价|实际价格|低于红线|店铺|操作)", doc)
    d = {"title": "<title>PriceRadar · 京东价格监控看板</title>" in doc, "dark_bg": "--bg:#0B1222" in doc,
         "stats": [x[0] for x in labels], "sku_groups": doc.count('<details class="sku"'), "open": doc.count("<details open"),
         "rows": doc.count(' data-cand="1"'), "footer": FOOT_NOTE in doc, "heads": sorted(set(heads)),
         "external_refs": sorted(set(re.findall(r'(?:src|href)="(https?:[^"]+)"', doc)) - set(re.findall(r'"(https://item\.jd\.com/\d+\.html)"', doc)))}
    ok = (d["title"] and d["dark_bg"] and d["stats"] == ["本次查询 SKU", "查询商品链接", "破价候选"] and d["sku_groups"] == n_skus
          and d["open"] == 0 and d["rows"] == n_band and d["footer"] and not d["external_refs"]
          and (n_band == 0 or len(d["heads"]) == 6))
    return ok, d


def verify_report(tag: str, html: Path, xlsx: Path, csvp: Path, summary: dict[str, Any]) -> dict[str, Any]:
    from openpyxl import load_workbook

    ev = json.loads(html.with_name("evidence_all_candidates.json").read_text(encoding="utf-8"))
    want = {(c["sku"], c["data_sku"]) for c in ev if band_ok(dec(c["screen_min"]), Decimal(c["red_line"]))}
    flagged = {(c["sku"], c["data_sku"]) for c in ev if c["in_band"]}
    doc = html.read_text(encoding="utf-8")
    html_rows = set(re.findall(r'<tr data-cand="1" data-sku="([^"]+)".*?item\.jd\.com/(\d+)\.html', doc, re.S))
    with csvp.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    csv_rows = {(r["SKU"], r["商品ID"]) for r in rows}
    wb = load_workbook(xlsx, read_only=True)
    xrows = list(wb.worksheets[0].iter_rows(values_only=True))
    wb.close()
    hdr = list(xrows[0])
    x_rows = {(str(r[hdr.index("SKU")]), str(r[hdr.index("商品ID")])) for r in xrows[1:] if r and r[0] is not None}
    bad = [r["商品ID"] for r in rows if not band_ok(Decimal(r["搜索卡片价格"]), Decimal(r["红线价"]))]
    diffs_ok = all(Decimal(b) == Decimal(r_) - Decimal(p) for r_, p, b in
                   re.findall(r'<td class="n" data-k="红线价">¥([0-9.]+)</td><td class="n" data-k="实际价格（搜索卡片价）"><span class="price">¥([0-9.]+)</span></td>'
                              r'<td class="n" data-k="低于红线"><span class="diff">¥([0-9.]+)</span>', doc))
    n = int(summary["candidates_band"])
    ok = (want == flagged == html_rows == csv_rows == x_rows and len(rows) == len(xrows) - 1 == n == len(want) and not bad and diffs_ok)
    check(f"{tag}_consistency", "C", f"{tag}：HTML / Excel / CSV / 汇总逐条一致、全部在区间内、差额 = 红线 − 卡片价", ok,
          {"band": len(want), "html": len(html_rows), "csv": len(rows), "xlsx": len(xrows) - 1, "summary": n, "outside": bad[:3]})
    t_ok, t = tech_template(doc, int(summary["sku_total"]), n)
    check(f"{tag}_template", "C", f"{tag}：使用最新深色科技看板模板（三项统计、SKU 默认折叠、六个字段、无外部资源）", t_ok, t)
    return {"evidence": ev}


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--base")
    ap.add_argument("--skip-browser", action="store_true")
    ap.add_argument("--version", default="4.2.0", choices=["4.2.0", "4.2.1", "4.2.2", "4.2.3"])  # read at import time
    a = ap.parse_args()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    # short base: Windows MAX_PATH (260) would otherwise be hit by job files; macOS allows 1024
    base = Path(a.base) if a.base else Path(tempfile.gettempdir()) / "PR13 验收" / stamp[4:13]
    base.mkdir(parents=True)
    dev_before = tree(ROOT / "artifacts")
    git_before = subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True, cwd=ROOT).stdout
    win_dist_before = {p.name: sha(p) for p in DIST.glob("*v4.0.0*") if p.is_file()}

    # ================================================= A. package
    with zipfile.ZipFile(FULL_ZIP) as z:
        infos = z.infolist()
        bad_crc = z.testzip()
        names = [i.filename for i in infos]
        rel = [n[len(TOP) + 1:] for n in names if n.startswith(TOP + "/")]
        check("zip_top", "A", f"完整包只有一个顶层文件夹 {TOP}", len(rel) == len(names), len(names))
        check("zip_crc", "A", "完整包 CRC 校验", bad_crc is None, bad_crc)
        forb = [n for n in rel if any(re.search(p, n, re.I) for p in FORBIDDEN)]
        check("zip_forbidden", "A", "不含 Git、虚拟环境、artifacts、截图、Profile、Cookie、Windows 程序/脚本/wheel", not forb, forb[:8])
        miss = [n for n in REQUIRED if n not in rel]
        check("zip_required", "A", "包含必需文件（7 个 .command、安装/启动/预检脚本、13 个核心模块、样本）", not miss, miss)
        check("zip_utf8", "A", "中文文件名带 UTF-8 标记", all(i.flag_bits & 0x800 for i in infos if any(ord(c) > 127 for c in i.filename)), "")
        perms = {i.filename[len(TOP) + 1:]: (i.create_system, (i.external_attr >> 16) & 0o777) for i in infos if not i.is_dir()}
        bad_perm = [n for n, (sysid, m) in perms.items()
                    if sysid != 3 or m != (0o755 if n.endswith((".command", ".sh")) else 0o644)]
        check("zip_unix_perms", "A", "压缩包记录 Unix 权限：.command / .sh 为 755，其余 644（访达解压后可直接双击）", not bad_perm,
              {"exec": sum(1 for n in perms if n.endswith((".command", ".sh"))), "bad": bad_perm[:5]})
        bad_text = []
        for n in rel:
            if n.endswith((".command", ".sh")):
                b = z.read(f"{TOP}/{n}")
                if b.startswith(b"\xef\xbb\xbf") or b"\r" in b or not b.startswith(b"#!/bin/bash\n"):
                    bad_text.append(n)
        check("shell_lf", "A", "所有 shell 脚本为 UTF-8 无 BOM、LF 换行、#!/bin/bash 开头", not bad_text, bad_text)
        mf = json.loads(z.read(f"{TOP}/runtime/MANIFEST.json"))
        rt_files = {n[len("runtime/"):] for n in rel if n.startswith("runtime/") and not n.endswith("/")} - {"MANIFEST.json"}
        non_wheel = {n for n in rt_files if not n.startswith("wheels/")}
        mf_bad = [n for n in non_wheel if n not in mf["files"] or hashlib.sha256(z.read(f"{TOP}/runtime/{n}")).hexdigest() != mf["files"][n]]
        check("manifest", "A", "MANIFEST 覆盖安装到 Mac 的全部运行文件且哈希一致（wheels 单独列出）",
              not mf_bad and set(mf["files"]) == non_wheel and set(mf["wheels"]) == {n for n in rt_files if n.startswith("wheels/")},
              {"files": len(mf["files"]), "wheels": len(mf["wheels"]), "bad": mf_bad[:5]})
        wh = {}
        for arch in ("macos-arm64", "macos-x86_64"):
            ws = sorted(n.split("/")[-1] for n in rt_files if n.startswith(f"wheels/{arch}/"))
            wh[arch] = ws
        need_pkgs = {"et_xmlfile", "greenlet", "openpyxl", "playwright", "pyee", "typing_extensions"}
        arch_ok = all({w.split("-")[0] for w in ws} == need_pkgs
                      and any(w.startswith("playwright-") and (("arm64" in w) if arch.endswith("arm64") else ("x86_64" in w)) for w in ws)
                      and {w.split("-")[2] for w in ws if w.startswith("greenlet-")} == {"cp312", "cp313", "cp314"}
                      and all(w.endswith("-any.whl") or "macosx" in w for w in ws) for arch, ws in wh.items())
        check("wheels_arch", "A", "两种芯片各有一套 macOS 依赖：playwright arm64 / x86_64，greenlet cp312–cp314 universal2，无 Windows 包",
              arch_ok, {k: [w for w in v if not w.endswith("-any.whl")] for k, v in wh.items()})
        for n in rel:
            if n.startswith("runtime/scripts/") and n.endswith(".py") and n.split("/")[-1][:-3] in CLOSURE:
                if z.read(f"{TOP}/{n}").decode("utf-8") != (ROOT / "scripts" / n.split("/")[-1]).read_text(encoding="utf-8").replace("\r\n", "\n"):
                    check("scripts_current", "A", "包内 13 个核心模块与当前项目代码完全一致（含最新看板模板）", False, n)
                    break
        else:
            check("scripts_current", "A", "包内 13 个核心模块与当前项目代码完全一致（含最新看板模板）", True, len(CLOSURE))
        inner_skill = z.read(f"{TOP}/WorkBuddy技能包/priceradar-workbuddy-skill-{SKILL_TAG}.zip")
        entry_src = z.read(f"{TOP}/runtime/scripts/p10_skill_entry.py").decode("utf-8")
        p5p_src = z.read(f"{TOP}/runtime/scripts/p5p_fast_price_batch.py").decode("utf-8")
        bsk_src = z.read(f"{TOP}/runtime/scripts/p5_bsk_runtime.py").decode("utf-8")
        p5f_src = z.read(f"{TOP}/runtime/scripts/p5f_collect_all_links.py").decode("utf-8")
        rt_version = z.read(f"{TOP}/runtime/VERSION").decode("utf-8").strip()
        sample_html = z.read(f"{TOP}/runtime/samples/离线示例报告/batch_report.html").decode("utf-8")
        z.extractall(base / "解压")
    pkg = base / "解压" / TOP
    t_ok, t = tech_template(sample_html, 2, sample_html.count(' data-cand="1"'))
    check("sample_template", "A", "包内离线示例看板是最新深色科技模板（不是 v4.0.0 旧网页）", t_ok and t["rows"] == 19, t)
    with zipfile.ZipFile(SKILL_ZIP) as z:
        sk = sorted(n for n in z.namelist() if not n.endswith("/"))
        skill_md = z.read("SKILL.md").decode("utf-8")
        skill_all = "\n".join(z.read(n).decode("utf-8") for n in sk)
    check("skill_zip", "A", "技能包第一层为 SKILL.md + references/", sk == ["SKILL.md", "references/results.md", "references/setup.md"], sk)
    fm = re.match(r"^---\n(.*?)\n---\n", skill_md, re.S)
    check("skill_frontmatter", "A", f"SKILL.md：name=priceradar、version {SKILL_VERSION}、platform macos、含示例话术",
          bool(fm and re.search(r"^name: priceradar$", fm.group(1), re.M) and f"version: {SKILL_VERSION}" in fm.group(1)
               and "platform: macos" in fm.group(1) and "按这个表帮我查一下京东有没有破价" in fm.group(1)), "")
    check("skill_same", "A", "完整包内技能包与单独技能包完全相同", hashlib.sha256(inner_skill).hexdigest() == sha(SKILL_ZIP), "")
    win_bits = [w for w in ("LOCALAPPDATA", "powershell", "PowerShell", ".exe", "Invoke-Item", ".cmd", "C:\\", "$env:") if w in skill_all]
    check("skill_no_windows", "A", "Mac 技能不含 Windows 路径、PowerShell 或 .exe 调用", not win_bits, win_bits)
    if VERSION != "4.2.0":
        check("runtime_version", "A", f"运行包版本号为 {VERSION}", rt_version == VERSION, rt_version)
        no_ps = '"ps"' not in entry_src and "Get-CimInstance" in entry_src and "def collector_guard" in entry_src
        check("no_ps_on_mac", "A", "macOS 不再调用 ps：改用采集锁（flock）并传给采集子进程；Windows 仍用原 PowerShell 检查", no_ps
              and 'fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)' in entry_src and "p5p.COLLECTOR_PASS_FDS = (fh.fileno(),)" in entry_src
              and '**({"pass_fds": COLLECTOR_PASS_FDS} if COLLECTOR_PASS_FDS else {})' in p5p_src, "")
    if VERSION not in ("4.2.0", "4.2.1"):
        check("bsk_cooperate_sync", "A", "BrowserSkill 0.5 协作同步：导航被拒后 cooperate wait → sync → 最多一次带 context 的导航；"
              "导航失败时 p5f 不进入采集循环", "def establish_control" in bsk_src and '["cooperate", "wait", "--session"' in bsk_src
              and "def recover_navigation" in bsk_src and 'if not opened.get("ok"):' in p5f_src
              and "bsk_control_failure.json" in p5f_src and "BSK_CONTROL_STOP_REASONS" in p5p_src, "")
    if VERSION == "4.2.3":
        inst_src = (pkg / "runtime" / "tools" / "install.sh").read_text(encoding="utf-8")
        check("install_upgrade_guard", "A", "安装程序升级旧版前检查两把运行锁（巡检进行中拒绝、不改文件），并保留旧程序备份与数据迁移",
              '"$DEST/artifacts/workbuddy_jobs"' in inst_src and '".run.lock", ".collector.lock"' in inst_src
              and 'OLD="$SUPPORT/runtime-old-$TS"' in inst_src and 'mv "$OLD/artifacts" "$DEST/artifacts"' in inst_src, "")
    check("skill_resume_phrase", "A", "技能同时识别「恢复本次巡检」与「恢复本次价格巡检」，恢复前须用户确认",
          "恢复本次巡检" in skill_md and "恢复本次价格巡检" in skill_md and "--confirm-jd-ok" in skill_md and "“恢复”两个字本身不等于已完成验证" in skill_md, "")
    tokens = {str(Path.home()), str(ROOT), "Desktop\\love", "Desktop/love", "C:\\Users\\", "C:/Users/", "@gmail.com", "tianz"}
    leaks = []
    for p in pkg.rglob("*"):
        if p.is_file() and p.suffix in {".py", ".md", ".txt", ".json", ".sh", ".command", ".html", ".csv"}:
            low = p.read_text(encoding="utf-8", errors="replace").lower()
            leaks += [f"{p.relative_to(pkg).as_posix()}: {t_[:10]}…" for t_ in tokens if t_.lower() in low]
    check("privacy", "A", "包内不含开发机用户名、绝对路径、邮箱（含样本数据）", not leaks, leaks[:5])

    # ================================================= B. shell scripts
    shells = sorted([*(pkg / "runtime" / "tools").glob("*.sh"), *pkg.glob("*.command")])
    syn = {p.name: bash(["-n", p.as_posix()], dict(os.environ)).returncode for p in shells}
    check("bash_syntax", "B", "全部 shell 脚本通过 bash -n 语法检查", all(v == 0 for v in syn.values()), syn)
    bash4 = re.compile(r"declare\s+-A|mapfile|readarray|\$\{[A-Za-z_]+(,,|\^\^)|\|&|&>>|coproc|local\s+-n|\$\{[A-Za-z_]+@[QEPAa]\}")
    hits = [f"{p.name}:{i + 1}" for p in shells for i, ln in enumerate(p.read_text(encoding="utf-8").splitlines())
            if bash4.search(ln) and not ln.lstrip().startswith("#")]
    check("bash32", "B", "未使用 macOS 自带 bash 3.2 不支持的语法", not hits, hits)
    wrap_bad = [c for c in COMMANDS if not re.search(r'exec /bin/bash "\$DIR/runtime/tools/(install|launch|precheck)\.sh"',
                                                     (pkg / c).read_text(encoding="utf-8"))]
    check("command_wrappers", "B", "每个 .command 用相对自身位置的路径调用 runtime/tools 脚本（支持空格和中文路径）", not wrap_bad, wrap_bad)
    no_sudo = [f"{p.name}:{i + 1}" for p in shells for i, ln in enumerate(p.read_text(encoding="utf-8").splitlines())
               if not ln.lstrip().startswith("#") and re.search(r"\bsudo\b|spctl|xattr\s+-[dcr]|--master-disable", ln)]
    check("no_gatekeeper_bypass", "B", "脚本不使用 sudo、不改 Gatekeeper（spctl）、不批量去除隔离属性", not no_sudo, no_sudo)

    shim = base / "mock bin"
    shim.mkdir()
    mock_log = base / "mock.log"

    def mk(name: str, body: str) -> None:
        (shim / name).write_bytes(("#!/bin/bash\n" + body + "\n").encode("utf-8"))

    mk("uname", 'case "$1" in -m) echo "${MOCK_UNAME_M:-arm64}";; *) echo "${MOCK_UNAME_S:-Darwin}";; esac')
    mk("sw_vers", 'echo "${MOCK_MACOS:-14.5}"')
    mk("sysctl", 'case "$2" in sysctl.proc_translated) echo "${MOCK_TRANSLATED:-0}";; hw.optional.arm64) echo "${MOCK_ARM64:-1}";; '
                 '*) echo "";; esac')
    mk("fakepy", 'echo "${MOCK_PYVER:-3.12} ${MOCK_PYMACH:-arm64} 64"; exit 0')
    mk("bsk", f'echo "bsk $*" >> "{mock_log.as_posix()}"; case "$*" in *status*) exit "${{MOCK_BSK_STATUS:-1}}";; esac; exit 0')
    mk("caffeinate", f'echo "caffeinate $*" >> "{mock_log.as_posix()}"; while [ "${{1#-}}" != "$1" ]; do shift; done; exec "$@"')
    mk("curl", f'echo "curl $*" >> "{mock_log.as_posix()}"; exit 1')
    mk("open", f'echo "open $*" >> "{mock_log.as_posix()}"')
    support_mock = base / "模拟 Support（失败安装）"

    def menv(**kw: str) -> dict[str, str]:
        e = {k: v for k, v in os.environ.items() if k.upper() not in {"PATH", "VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH"}}
        e.update({"PATH": f"{kw.pop('SHIM', str(shim))};{GIT_BASH.parent}", "HOME": str(base / "mock home"), "PRICERADAR_NO_PAUSE": "1",
                  "PRICERADAR_SUPPORT_DIR": support_mock.as_posix(), "MSYS_NO_PATHCONV": "1"})
        e.update(kw)
        return e

    (base / "mock home").mkdir()
    inst = (pkg / "第1步-安装.command").as_posix()
    r = bash([inst], menv(MOCK_UNAME_S="Linux"))
    check("mock_not_mac", "B", "模拟：非 macOS 上安装 → 明确中文失败原因", r.returncode == 1 and "这不是 macOS" in r.stdout, r.stdout[-160:])
    r = bash([inst], menv(MOCK_MACOS="10.15.7"))
    check("mock_old_macos", "B", "模拟：macOS 10.15 → 提示需要 macOS 11 并给出升级方法", r.returncode == 1 and "需要 macOS 11" in r.stdout
          and "软件更新" in r.stdout, r.stdout[-160:])
    r = bash([inst], menv())
    check("mock_no_python", "B", "模拟：找不到 Python 3.12 → 失败并给出 python.org universal2 下载指引", r.returncode == 1
          and "没有找到 Python 3.12" in r.stdout and "python.org" in r.stdout and "universal2" in r.stdout, r.stdout[-200:])
    check("mock_fail_clean", "B", "失败的安装不写技能定位文件、不留下半装的程序目录", not (support_mock / "runtime_home.txt").exists()
          and not (support_mock / "runtime").exists() and not (support_mock / ".runtime-installing").exists(),
          sorted(p.name for p in support_mock.iterdir()) if support_mock.exists() else [])
    check("mock_install_log", "B", "失败时也保存中文安装记录", any("没有找到 Python 3.12" in p.read_text(encoding="utf-8", errors="replace")
                                                              for p in (support_mock / "logs").glob("install_*.log")), "")
    tl = base / "AppTranslocation" / "X" / TOP
    shutil.copytree(pkg, tl, ignore=shutil.ignore_patterns("wheels"))
    r = bash([(tl / "第1步-安装.command").as_posix()], menv())
    check("mock_translocation", "B", "模拟：从 macOS 隔离临时位置运行 → 明确提示先把文件夹拖到「文稿」", r.returncode == 1
          and "临时隔离位置" in r.stdout, r.stdout[-160:])
    pre = (pkg / "安装前检查.command").as_posix()
    r = bash([pre], menv(PRICERADAR_PYTHON=(shim / "fakepy").as_posix()))
    check("mock_precheck_arm", "B", "模拟 Apple 芯片 + arm64 Python：安装前检查识别芯片与 Python 并判定可安装", r.returncode == 0
          and "Apple 芯片（arm64）" in r.stdout and "3.12（arm64）" in r.stdout and "可以安装" in r.stdout, r.stdout[-300:])
    r = bash([pre], menv(PRICERADAR_PYTHON=(shim / "fakepy").as_posix(), MOCK_PYMACH="x86_64"))
    check("mock_precheck_rosetta", "B", "模拟 Apple 芯片 + Intel 版 Python：提示 Rosetta 转译", "Rosetta" in r.stdout, "")
    r = bash([pre], menv(PRICERADAR_PYTHON=(shim / "fakepy").as_posix(), MOCK_ARM64="0", MOCK_UNAME_M="x86_64", MOCK_PYMACH="x86_64"))
    check("mock_precheck_intel", "B", "模拟 Intel Mac：识别为 Intel（x86_64）", r.returncode == 0 and "Intel（x86_64）" in r.stdout, "")
    r = bash([pre], menv(MOCK_TRANSLATED="1", MOCK_ARM64="0", MOCK_UNAME_M="x86_64", PRICERADAR_PYTHON=(shim / "fakepy").as_posix()))
    check("mock_precheck_rosetta_shell", "B", "模拟终端本身在 Rosetta 下运行：仍识别为 Apple 芯片", "Apple 芯片（arm64）" in r.stdout, "")
    sel = re.search(r'case "\$PR_PY_MACH" in\s+arm64\) WHEELS="\$PKG_RT/wheels/macos-arm64" ;;\s+x86_64\) WHEELS="\$PKG_RT/wheels/macos-x86_64"',
                    (pkg / "runtime" / "tools" / "install.sh").read_text(encoding="utf-8"))
    check("wheel_select", "B", "安装脚本按 Python 解释器架构选择 macos-arm64 / macos-x86_64 依赖目录", bool(sel), "")
    launch = (pkg / "启动BrowserSkill.command").as_posix()
    mock_log.write_text("", encoding="utf-8")
    r = bash([launch], menv(BSK_EXE=(shim / "bsk").as_posix(), MOCK_BSK_STATUS="0"))
    lg = mock_log.read_text(encoding="utf-8")
    check("mock_bsk_running", "B", "模拟：BrowserSkill 后台已在运行 → 只提示，不重复启动", r.returncode == 0 and "已经在运行" in r.stdout
          and "daemon start" not in lg, lg.strip().splitlines())
    mock_log.write_text("", encoding="utf-8")
    r = bash([launch], menv(BSK_EXE=(shim / "bsk").as_posix(), MOCK_BSK_STATUS="1"))
    lg = mock_log.read_text(encoding="utf-8")
    check("mock_bsk_start", "B", "模拟：后台未运行 → 在本终端前台启动一次（daemon start --foreground，caffeinate 防睡眠，不指定 Windows 端口）",
          sum(ln.startswith("bsk daemon start --foreground --daemon-idle 2h") for ln in lg.splitlines()) == 1
          and "caffeinate -di" in lg and "--port" not in lg,
          lg.strip().splitlines())
    mock_log.write_text("", encoding="utf-8")
    shim2 = base / "mock bin 无bsk"
    shutil.copytree(shim, shim2, ignore=shutil.ignore_patterns("bsk"))
    r = bash([launch], menv(BSK_EXE=(base / "不存在" / "bsk").as_posix(), SHIM=str(shim2)), stdin="n\n")
    lg = mock_log.read_text(encoding="utf-8")
    check("mock_bsk_missing", "B", "模拟：未安装 BrowserSkill → 显示官方 install.sh 命令，用户未同意时不联网安装", r.returncode == 1
          and "install.sh | sh" in r.stdout and "已跳过" in r.stdout and "curl" not in lg, r.stdout[-160:])
    r = bash([(pkg / "第2步-环境检查.command").as_posix()], menv())
    check("mock_doctor_not_installed", "B", "模拟：未安装时双击环境检查 → 提示先运行「第1步-安装」", r.returncode == 1
          and "第1步-安装.command" in r.stdout, r.stdout[-120:])

    # ================================================= C. runtime in a simulated ~/Library/Application Support
    home = base / "用户 A"
    support = home / "Library" / "Application Support" / "PriceRadar"
    rt = support / "runtime"
    shutil.copytree(pkg / "runtime", rt, ignore=shutil.ignore_patterns("wheels"))  # what install.sh copies
    base_py = getattr(sys, "_base_executable", sys.executable)
    r = subprocess.run([base_py, "-m", "venv", str(rt / ".venv")], capture_output=True, text=True)
    wpy = rt / ".venv" / "Scripts" / "python.exe"
    r2 = subprocess.run([str(wpy), "-m", "pip", "install", "--disable-pip-version-check", "--no-index", "--only-binary=:all:",
                         "--find-links", str(WIN_WHEELS), "-r", str(rt / "requirements.lock.txt")], capture_output=True, text=True)
    check("sim_venv", "C", "模拟安装：同一份 requirements.lock 离线装入独立环境（此处用 Windows 版 wheel，Mac 实机用包内 macOS wheel）",
          r.returncode == 0 and r2.returncode == 0, (r.stderr + r2.stderr)[-200:])
    (rt / ".venv" / "bin").mkdir()
    (rt / ".venv" / "bin" / "python").write_bytes(f'#!/bin/bash\nexec "{wpy.as_posix()}" "$@"\n'.encode("utf-8"))
    env = {k: v for k, v in os.environ.items() if k.upper() not in {"VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH"}}
    env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep) if p and str(ROOT).lower() not in p.lower())
    env.update({"PRICERADAR_SUPPORT_DIR": str(support), "BSK_AUTO_START": "0", "PYTHONIOENCODING": "utf-8", "HOME": home.as_posix(),
                "MSYS_NO_PATHCONV": "1"})
    tools = [str(wpy), str(rt / "scripts" / "priceradar_tools.py")]
    r = subprocess.run([*tools, "register"], capture_output=True, text=True, encoding="utf-8", env=env)
    ptr = support / "runtime_home.txt"
    check("sim_register", "C", "安装位置写入 ~/Library/Application Support/PriceRadar/runtime_home.txt",
          r.returncode == 0 and ptr.is_file() and Path(ptr.read_text(encoding="utf-8").strip()) == rt, ptr)
    ptr.write_text(rt.as_posix(), encoding="utf-8")  # bash on Windows needs '/' separators; on a Mac the path is POSIX already
    r = subprocess.run([*tools, "doctor", "--json"], capture_output=True, text=True, encoding="utf-8", env=env, timeout=300)
    doc = tagged(r.stdout, "PRICERADAR_TOOLS=") or {}
    req_fail = [c["id"] for c in doc.get("checks", []) if c["level"] == "required" and not c["ok"]]
    check("sim_doctor", "C", "macOS 版环境检查程序：基本运行项全部通过（平台项在非 Mac 上如实标为提示）", r.returncode == 0 and not req_fail
          and any(c["id"] == "macos" and c["ok"] is None for c in doc.get("checks", [])), req_fail or doc.get("platform"))

    line = next(ln for ln in skill_md.splitlines() if ln.startswith('PR="$(head -n 1 "$HOME/Library/Application Support/PriceRadar/'))

    def pr(cmd: str, **extra: str) -> tuple[int, dict[str, Any] | None, str]:
        f = base / "agent_cmd.sh"  # exactly the text an agent would type; a file avoids Windows argv re-quoting
        f.write_bytes((line.replace("<命令>", cmd) + "\n").encode("utf-8"))
        rr = bash([f.as_posix()], {**env, **extra}, timeout=600)
        return rr.returncode, tagged(rr.stdout, "PRICERADAR_RESULT="), rr.stdout + rr.stderr

    def q(p: Path) -> str:  # SKILL.md quoting rule: '…' with ' → '\''
        return "'" + str(p).replace("'", "'\\''") + "'"

    up = rt / "inbox" / "客户 it's 表（示例）.xlsx"
    shutil.copyfile(rt / "samples" / "示例-商品红线监控.xlsx", up)
    up_sha = sha(up)
    code, res, raw = pr(f"plan --excel {q(up)}")
    res = res or {}
    batch = [(x["sku"], x["red_line"]) for x in res.get("this_batch", [])]
    check("parse_batch", "C", "SKILL.md 调用行在 bash 下运行：示例表本批 5 个 SKU，红线取自本表",
          batch == [("B702A", "103.00"), ("E706A", "112.00"), ("B913A", "127.00"), ("B913AC", "100.00"), ("B913A1S", "89.00")], batch or raw[-300:])
    check("parse_remaining", "C", "超过 5 个的有效 SKU 留到后续批次", res.get("remaining_skus") == ["BJ02A1C", "Z915A"], res.get("remaining_skus"))
    check("parse_excluded", "C", "缺红线 / 单位非箱 / 禁售 3 行单列原因、不采集",
          sorted(x["sku"] for x in res.get("not_processed_rows") or []) == ["B915A", "BJ00AB", "BR40AB"], "")
    check("path_quoting", "C", "中文 + 空格 + 单引号文件名按 '\\'' 规则转义后原样识别（Application Support 路径含空格）",
          res.get("excel_name") == up.name and code == 0, res.get("excel_name"))
    check("plan_no_jd", "C", "建任务后停在“等待用户确认京东正常”，没有任何采集", res.get("next_step") == "ASK_USER_CONFIRM_JD_OK_THEN_RUN"
          and not (rt / "artifacts" / "collect_all_runs").exists(), res.get("next_step"))
    job = res.get("job_id", "")
    jd = rt / "artifacts" / "workbuddy_jobs" / job
    check("upload_copied", "C", "上传表格复制进用户数据目录内的任务目录，原文件未改", (jd / "input" / "upload.xlsx").is_file()
          and sha(jd / "input" / "upload.xlsx") == up_sha == sha(up), str(jd)[-60:])
    ckp = jd / "batches" / "batch01" / "batch_checkpoint.json"
    code, res, raw = pr(f"run --job {job}")
    check("run_needs_confirm", "C", "未经用户确认：run 被拒绝，提示先确认", code == 3 and res and res.get("next_step") == "ASK_USER_CONFIRM_JD_OK_THEN_RUN"
          and not (rt / "artifacts" / "collect_all_runs").exists(), (res or {}).get("next_step"))
    ck = json.loads(ckp.read_text(encoding="utf-8"))
    ck["stop_reason"] = "E706A: 访问限制：SEARCH_RESTRICTED"  # simulated stop, as p5p writes it after a JD restriction
    ckp.write_text(json.dumps(ck, ensure_ascii=False, indent=2), encoding="utf-8")
    code, res, raw = pr(f"status --job {job}")
    check("pause_status", "C", "风控暂停后 status 给出 ASK_USER_THEN_RESUME 和原因", res and res.get("next_step") == "ASK_USER_THEN_RESUME"
          and res.get("pause_reason"), (res or {}).get("pause_reason"))
    code, res, raw = pr(f"run --job {job} --confirm-jd-ok")
    check("pause_blocks_run", "C", "暂停中即使带确认参数 run 也被拒绝", code == 3 and res and not res.get("ok")
          and res.get("next_step") == "ASK_USER_THEN_RESUME", (res or {}).get("message"))
    code, res, raw = pr(f"report --job {job}")
    stage_html = Path((res or {}).get("report_html") or ".")
    check("pause_report", "C", "暂停时出阶段报告（最新模板、标明已暂停、未查完 SKU 带标识）", code == 3 and stage_html.is_file()
          and "已暂停" in stage_html.read_text(encoding="utf-8") and tech_template(stage_html.read_text(encoding="utf-8"), 5, 0)[0]
          and 'class="tag' in stage_html.read_text(encoding="utf-8"), str(stage_html)[-60:])
    before = sha(ckp)
    code, res, raw = pr(f"resume --job {job}")
    check("resume_needs_confirm", "C", "「恢复」未带用户确认：拒绝且断点未改", code == 3 and res and not res.get("ok") and sha(ckp) == before,
          (res or {}).get("message"))
    code, res, raw = pr(f"resume --job {job} --confirm-jd-ok", BSK_EXE=str(base / "不存在" / "bsk"))
    check("resume_entry", "C", "用户确认后恢复入口可达，在浏览器检查处停住（未装 BSK 明确提示，断点未改，未采集）",
          code == 3 and res and "BrowserSkill" in (res.get("message") or "") and sha(ckp) == before
          and not (rt / "artifacts" / "collect_all_runs").exists(), (res or {}).get("message"))
    code, res, raw = pr(f"next --job {job}")
    check("next_refused", "C", "本批未完成时“下一批”被拒绝", code == 3 and res and not res.get("ok"), (res or {}).get("message"))
    code, res, raw = pr(f"defer --job {job} --skus B702A,E706A,B913A,B913AC,B913A1S")
    code2, res2, raw2 = pr(f"next --job {job}")
    nb = [x["sku"] for x in (res2 or {}).get("this_batch", [])]
    check("next_batch", "C", "用户搁置后“下一批”取出剩余 SKU（仍 ≤ 5）", (res or {}).get("ok") and nb == ["BJ02A1C", "Z915A"], nb)
    code, res, raw = pr("status")
    check("status_list", "C", "status 列出任务及报告入口", res and any(j["job_id"] == job for j in res.get("jobs", [])), "")

    r = subprocess.run([*tools, "demo", "--quiet"], capture_output=True, text=True, encoding="utf-8", env=env, timeout=600)
    demo = tagged(r.stdout, "PRICERADAR_TOOLS=") or {}
    html = Path(demo.get("report_html") or ".")
    check("demo", "C", "离线演示生成看板（带“离线回放”标识，不访问京东）", demo.get("ok") and html.is_file()
          and "离线回放" in html.read_text(encoding="utf-8"), demo.get("summary"))
    sample = verify_report("demo", html, Path(demo["report_xlsx"]), Path(demo["report_csv"]), demo["summary"])
    with zipfile.ZipFile(FULL_ZIP) as z:
        shipped = z.read(f"{TOP}/runtime/samples/离线示例报告/batch_report.html").decode("utf-8")
    ids = lambda d: set(re.findall(r"item\.jd\.com/(\d+)\.html", d))  # noqa: E731
    check("demo_vs_shipped", "C", "新生成看板与包内离线示例候选一致", ids(html.read_text(encoding="utf-8")) == ids(shipped), len(ids(shipped)))
    orig = base / "原始采集目录副本"
    for run in ORIG_RUNS.values():
        shutil.copytree(ROOT / "artifacts" / "collect_all_runs" / run, orig / "runs" / run)
    (orig / "batch_checkpoint.json").write_text(json.dumps({"skus": [{"sku": s, "collect": {"run_dir": str(orig / "runs" / r_)}}
                                                                    for s, r_ in ORIG_RUNS.items()]}), encoding="utf-8")
    code, res, raw = pr(f"replay --excel {q(up)} --skus B702A,E706A --from-batch {q(orig)}")
    oe = json.loads(Path(res["report_html"]).with_name("evidence_all_candidates.json").read_text(encoding="utf-8"))
    key = lambda c: (c["sku"], c["data_sku"], c["screen_min"], c["in_band"], c["tier"])  # noqa: E731
    check("sample_equivalent", "C", "精简样本与原始完整采集数据得到完全相同的候选（价格、区间、A/B/A2/C/D）",
          sorted(map(key, oe)) == sorted(map(key, sample["evidence"])), {"orig": len(oe), "sample": len(sample["evidence"])})

    ev = sample["evidence"]
    pa = max(dec(c["screen_min"]) for c in ev if c["sku"] == "B702A" and c["screen_min"] is not None)
    pb = min(dec(c["screen_min"]) for c in ev if c["sku"] == "E706A" and c["screen_min"] is not None)
    from openpyxl import load_workbook

    bx = base / "边界 测试's.xlsx"
    wb = load_workbook(rt / "samples" / "示例-商品红线监控.xlsx")
    for row in wb.worksheets[0].iter_rows(min_row=2):
        if row[0].value == "B702A":
            row[8].value = float(pa)
        if row[0].value == "E706A":
            row[8].value = float(pb + 20)
    wb.save(bx)
    smp = rt / "samples" / "history_sample"
    mat = base / "样本断点"
    mat.mkdir()
    tpl = json.loads((smp / "batch_checkpoint.json").read_text(encoding="utf-8"))
    for e in tpl["skus"]:
        e["collect"]["run_dir"] = str((smp / e["collect"]["run_dir"]).resolve())
    (mat / "batch_checkpoint.json").write_text(json.dumps(tpl, ensure_ascii=False), encoding="utf-8")
    code, res, raw = pr(f"replay --excel {q(bx)} --skus B702A,E706A --from-batch {q(mat)}")
    bh = Path(res["report_html"])
    b = verify_report("boundary", bh, Path(res["report_xlsx"]), Path(res["report_csv"]), res["summary"])
    at_red = {c["data_sku"] for c in ev if c["sku"] == "B702A" and dec(c["screen_min"]) == pa}
    shown = ids(bh.read_text(encoding="utf-8"))
    eq_low = [c for c in b["evidence"] if c["sku"] == "E706A" and dec(c["screen_min"]) == pb]
    check("boundary_upper", "C", f"卡片价 = 红线（B702A 红线 {pa}）不展示", bool(at_red) and not (at_red & shown), len(at_red))
    check("boundary_lower", "C", f"卡片价 = 红线 − 20（E706A 红线 {pb + 20}，价 {pb}）展示", eq_low and all(c["in_band"] for c in eq_low), len(eq_low))
    r = subprocess.run([str(wpy), str(rt / "scripts" / "p10_band_report.py"), "--self-check"], capture_output=True, text=True, encoding="utf-8", env=env)
    check("band_selfcheck", "C", "区间自检（80/79.99/99.99/100、下界截到 0、Decimal 边界、拒绝浮点）+ 看板模板自检", r.returncode == 0 and "OK" in r.stdout, "")
    r = subprocess.run([*tools, "open-latest", "--no-open"], capture_output=True, text=True, encoding="utf-8", env=env)
    check("open_latest", "C", "「打开最新报告」能找到最新报告", r.returncode == 0 and (tagged(r.stdout, "PRICERADAR_TOOLS=") or {}).get("ok"), "")
    tampered = rt / "config" / "products" / "b913a.json"
    ob = tampered.read_bytes()
    tampered.write_bytes(ob + b" ")
    r = subprocess.run([*tools, "doctor", "--json"], capture_output=True, text=True, encoding="utf-8", env=env)
    tampered.write_bytes(ob)
    check("tamper", "C", "程序文件被改动时环境检查不通过", r.returncode == 1 and any(c["id"] == "files" and not c["ok"]
          for c in (tagged(r.stdout, "PRICERADAR_TOOLS=") or {}).get("checks", [])), "")
    leaks = [p.relative_to(rt).as_posix() for p in rt.rglob("*") if p.is_file() and p.suffix in {".json", ".html", ".csv", ".txt", ".py"}
             and ".venv" not in p.parts and str(ROOT).lower() in p.read_text(encoding="utf-8", errors="replace").lower()]
    check("no_dev_refs", "C", "安装后的运行目录（含全部生成结果）不引用开发项目路径", not leaks, leaks[:5])
    data_in_support = all(str(Path(p)).startswith(str(support)) for p in (str(jd), str(stage_html), str(html)))
    check("data_location", "C", "任务、断点、报告全部写在用户数据目录（Application Support/PriceRadar）内", data_in_support, "")

    # ================================================= D. rendering
    if not a.skip_browser:
        try:
            from playwright.sync_api import sync_playwright

            blocked: list[str] = []

            def guard(route: Any) -> None:
                if route.request.url.startswith("file:"):
                    route.continue_()
                else:
                    blocked.append(route.request.url)
                    route.abort()

            with sync_playwright() as p:
                for ch in ("chrome", "msedge"):
                    br = p.chromium.launch(channel=ch, headless=True)
                    for vw in (1440, 390):
                        pg = br.new_page(viewport={"width": vw, "height": 900})
                        pg.route("**/*", guard)
                        errs: list[str] = []
                        pg.on("pageerror", lambda e: errs.append(str(e)))
                        pg.goto((pkg / "runtime" / "samples" / "离线示例报告" / "batch_report.html").as_uri())
                        closed = pg.locator("details[open]").count() == 0 and pg.locator("tr[data-cand]:visible").count() == 0
                        pg.locator("details.sku summary").first.click()
                        pg.wait_for_timeout(350)
                        opened = pg.locator("tr[data-cand]:visible").count() > 0
                        hs = pg.evaluate("document.documentElement.scrollWidth > window.innerWidth")
                        check(f"render_{ch}_{vw}", "D", f"{ch} {vw}px：无脚本错误、无横向滚动、默认折叠、点击展开",
                              not errs and not hs and closed and opened and pg.locator(".stat").count() == 3, {"errors": errs, "hscroll": hs})
                    br.close()
            check("render_offline", "D", "看板渲染期间没有任何网络请求（离线自包含）", not blocked, blocked[:3])
        except Exception as exc:  # noqa: BLE001
            check("render", "D", "浏览器渲染测试", False, f"{type(exc).__name__}: {exc}")

    # ================================================= isolation
    dev_after = tree(ROOT / "artifacts")
    changed = sorted(k for k in set(dev_before) | set(dev_after) if dev_before.get(k) != dev_after.get(k))
    check("dev_artifacts", "E", "开发项目 artifacts 未被写入或修改（不清理、不覆盖历史采集）", not changed, changed[:5])
    git_after = subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True, cwd=ROOT).stdout
    check("dev_git", "E", "验收期间开发项目 git 状态未变化", git_before == git_after, "")
    win_after = {p.name: sha(p) for p in DIST.glob("*v4.0.0*") if p.is_file()}
    check("windows_untouched", "E", "Windows v4.0.0 交付文件未被改动", win_dist_before == win_after and len(win_after) >= 7, len(win_after))

    n_fail = sum(1 for r_ in results if not r_["ok"])
    out = {"base": str(base), "passed": len(results) - n_fail, "failed": n_fail, "results": results,
           "full_zip_sha256": sha(FULL_ZIP), "skill_zip_sha256": sha(SKILL_ZIP), "at_utc": stamp}
    (base / "acceptance_results.json").write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"\nRESULT passed={out['passed']} failed={n_fail} base={base}")
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
