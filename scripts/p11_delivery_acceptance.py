"""
P11 offline acceptance of the v4 Windows delivery, in a NEW folder (Chinese + spaces in the path).

Never contacts JD and never starts BrowserSkill: every command that could reach JD is either refused by the
entry's own gates (no user confirmation) or stopped at the browser check with BSK_EXE pointing to a missing file.
This script only orchestrates; all PriceRadar code runs from the extracted package's own .venv.

  python scripts/p11_delivery_acceptance.py [--base DIR]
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
import time
import zipfile
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
VERSION = sys.argv[sys.argv.index("--version") + 1] if "--version" in sys.argv else "4.0.0"  # read at import time
if VERSION not in ("4.0.0", "4.2.3"):
    raise SystemExit(f"unknown Windows version {VERSION}")
TEST_BUILD = VERSION != "4.0.0"
WTAG = f"v{VERSION}-windows-test" if TEST_BUILD else f"v{VERSION}-windows"
FULL_ZIP = DIST / f"priceradar-{WTAG}-full.zip"
SKILL_NAME = f"priceradar-workbuddy-skill-{WTAG}.zip"
SKILL_ZIP = DIST / SKILL_NAME
TOP = f"PriceRadar-v{VERSION}-Win" if TEST_BUILD else "PriceRadar-v4"
ORIG_RUNS = {"B702A": "20261119T060501Z_collect_382746", "E706A": "20261119T060339Z_collect_f7ed93"}
FORBIDDEN = [r"(^|/)\.git(/|$)", r"(^|/)\.venv(/|$)", r"__pycache__", r"\.pyc$", r"(^|/)browser_profiles(/|$)",
             r"(^|/)artifacts(/|$)", r"collect_all_runs", r"(^|/)shots(/|$)", r"\.png$", r"\.jpe?g$", r"(^|/)start\.md$",
             r"priceradar-project", r"skill-v[123]", r"(^|/)\.env$", r"cookie", r"(^|/)logs/.+", r"batch_summary\.json$"]
REQUIRED = ["安装说明.md", "第1步-安装.cmd", "第2步-环境检查.cmd", "启动BrowserSkill.cmd", "离线演示报告.cmd", "打开最新报告.cmd",
            f"WorkBuddy技能包/{SKILL_NAME}", "WorkBuddy技能包/priceradar/SKILL.md",
            "runtime/scripts/p10_skill_entry.py", "runtime/scripts/p5f_collect_all_links.py", "runtime/scripts/priceradar_tools.py",
            "runtime/tools/install.ps1", "runtime/tools/launch.ps1", "runtime/requirements.lock.txt", "runtime/MANIFEST.json",
            "runtime/VERSION", "runtime/samples/示例-商品红线监控.xlsx", "runtime/samples/history_sample/batch_checkpoint.json",
            "runtime/samples/离线示例报告/batch_report.html", "runtime/config/products/b913a.json", "runtime/inbox/说明.txt"]

results: list[dict[str, Any]] = []


def check(cid: str, name: str, ok: bool, detail: Any = "") -> bool:
    results.append({"id": cid, "name": name, "ok": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + f"{cid} {name} :: {str(detail)[:300]}", flush=True)
    return bool(ok)


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def ps(command: str, env: dict[str, str], timeout: int = 900, stdin_null: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", command],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=timeout,
                          stdin=subprocess.DEVNULL if stdin_null else None)


def tagged(text: str, prefix: str) -> dict[str, Any] | None:
    for line in reversed(text.splitlines()):
        if line.startswith(prefix):
            return json.loads(line[len(prefix):])
    return None


def tree(base: Path) -> dict[str, tuple[int, float]]:
    return {p.relative_to(base).as_posix(): (p.stat().st_size, p.stat().st_mtime) for p in base.rglob("*") if p.is_file()}


def clean_env(fake_local: Path, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() not in {"VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH", "PROMPT"}}
    parts = [p for p in env.get("PATH", "").split(os.pathsep)
             if p and str(ROOT).lower() not in p.lower()]  # no dev project / dev .venv on PATH
    env["PATH"] = os.pathsep.join(parts)
    env["LOCALAPPDATA"] = str(fake_local)
    env["BSK_AUTO_START"] = "0"
    env.update(extra)
    return env


def money(v: Any) -> Decimal | None:
    return None if v in (None, "") else Decimal(str(v))


def band_ok(price: Decimal | None, red: Decimal) -> bool:
    return price is not None and max(Decimal(0), red - 20) <= price < red


def verify_report(tag: str, html: Path, xlsx: Path, csvp: Path, summary_band: int) -> dict[str, Any]:
    from openpyxl import load_workbook  # reader only (orchestrator side)

    ev = json.loads(html.with_name("evidence_all_candidates.json").read_text(encoding="utf-8"))
    want = {c["data_sku"] for c in ev if band_ok(money(c["screen_min"]), Decimal(c["red_line"]))}
    flagged = {c["data_sku"] for c in ev if c["in_band"]}
    doc = html.read_text(encoding="utf-8")
    html_ids = set(re.findall(r"item\.jd\.com/(\d+)\.html", doc))
    with csvp.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    csv_ids = {r["商品ID"] for r in rows}
    wb = load_workbook(xlsx, read_only=True)
    ws = wb.worksheets[0]
    xrows = list(ws.iter_rows(values_only=True))
    wb.close()
    hdr = list(xrows[0])
    xid = {str(r[hdr.index("商品ID")]) for r in xrows[1:] if r and r[0] is not None}
    bad_rows = [r["商品ID"] for r in rows
                if not band_ok(Decimal(r["搜索卡片价格"]), Decimal(r["红线价"]))
                or Decimal(r["区间下界（含）"]) != max(Decimal(0), Decimal(r["红线价"]) - 20)]
    ok = (want == flagged == html_ids == csv_ids == xid and len(rows) == len(xrows) - 1 == summary_band == len(want)
          and not bad_rows)
    detail = {"wide": len(ev), "band_recomputed": len(want), "flagged": len(flagged), "html": len(html_ids), "csv": len(rows),
              "xlsx": len(xrows) - 1, "summary": summary_band, "rows_outside_band": bad_rows[:5]}
    check(f"{tag}_consistency", f"{tag}：HTML / Excel / CSV / 汇总数量一致且全部在区间内", ok, detail)
    return {"evidence": ev, "detail": detail}


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--base")
    ap.add_argument("--version", default="4.0.0", choices=["4.0.0", "4.2.3"])
    a = ap.parse_args()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    # 4.2.3: short base — the installer now refuses runtime paths over 100 chars (Windows MAX_PATH for deep job files)
    base = Path(a.base) if a.base else (Path(tempfile.gettempdir()) / ("PR11 验收" if TEST_BUILD else "PriceRadar 验收 P11")
                                        / (stamp[4:13] if TEST_BUILD else stamp))
    base.mkdir(parents=True)
    dev_artifacts_before = tree(ROOT / "artifacts")
    git_before = subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True, cwd=ROOT).stdout

    # ------------------------------------------------ 9. ZIP structure
    with zipfile.ZipFile(FULL_ZIP) as z:
        names = z.namelist()
        infos = z.infolist()
        bad_crc = z.testzip()
    rel = [n[len(TOP) + 1:] for n in names if n.startswith(TOP + "/")]
    check("zip_top", f"完整包只有一个顶层文件夹 {TOP}", len(rel) == len(names), {"entries": len(names)})
    check("zip_crc", "完整包 CRC 校验", bad_crc is None, bad_crc)
    forb = [n for n in rel if any(re.search(p, n, re.I) for p in FORBIDDEN)]
    check("zip_forbidden", "不含 Git、虚拟环境、历史 artifacts、截图、浏览器 Profile、Cookie、旧版本包", not forb, forb[:10])
    miss = [n for n in REQUIRED if n not in rel]
    check("zip_required", "包含必需文件", not miss, miss)
    utf8 = all((i.flag_bits & 0x800) for i in infos if any(ord(ch) > 127 for ch in i.filename))
    check("zip_utf8", "中文文件名带 UTF-8 标记", utf8, "")
    runs_in_zip = {n.split("/")[4] for n in rel if n.startswith("runtime/samples/history_sample/runs/") and n.count("/") >= 5}
    check("zip_sample_min", "历史数据只含 2 个 SKU 的最小样本", runs_in_zip == set(ORIG_RUNS.values()), sorted(runs_in_zip))
    with zipfile.ZipFile(SKILL_ZIP) as z:
        sk = sorted(n for n in z.namelist() if not n.endswith("/"))
        skill_md = z.read("SKILL.md").decode("utf-8")
    check("skill_zip", "技能包第一层为 SKILL.md + references/", sk == ["SKILL.md", "references/results.md", "references/setup.md"], sk)
    fm = re.match(r"^---\n(.*?)\n---\n", skill_md, re.S)
    check("skill_frontmatter", f"SKILL.md 头部 name=priceradar、version={VERSION}、platform=windows、有 description",
          bool(fm and re.search(r"^name: priceradar$", fm.group(1), re.M) and f"version: {VERSION}" in fm.group(1)
               and "platform: windows" in fm.group(1)
               and re.search(r"^description: .{40,}", fm.group(1), re.M)), "")
    with zipfile.ZipFile(FULL_ZIP) as z:
        inner = z.read(f"{TOP}/WorkBuddy技能包/{SKILL_NAME}")
        pkg_src = {n: z.read(f"{TOP}/runtime/scripts/{n}").decode("utf-8") for n in
                   ("p5_bsk_runtime.py", "p5f_collect_all_links.py", "p5p_fast_price_batch.py", "p10_skill_entry.py")}
    check("skill_same", "完整包内的技能包与单独技能包完全相同", hashlib.sha256(inner).hexdigest() == sha(SKILL_ZIP), "")
    if TEST_BUILD:
        with zipfile.ZipFile(SKILL_ZIP) as z:
            skill_all = "\n".join(z.read(n).decode("utf-8") for n in sk)
        mac_bits = [w for w in ("/bin/bash", ".command", "open '", "open -a", "Library/Application Support", "zsh", "sudo ",
                                "$HOME/", ".venv/bin/python") if w in skill_all]
        check("skill_no_macos", "Windows 技能不含 macOS 路径或命令（bash / .command / open / Application Support）", not mac_bits, mac_bits)
        check("skill_windows_call", "技能调用行使用 %LOCALAPPDATA%\\PriceRadar\\runtime_home.txt 与 .venv\\Scripts\\python.exe",
              "$env:LOCALAPPDATA\\PriceRadar\\runtime_home.txt" in skill_md and ".venv\\Scripts\\python.exe" in skill_md
              and "PR diagnose" in skill_md and "恢复本次巡检" in skill_md, "")
        dev = {n: (ROOT / "scripts" / n).read_text(encoding="utf-8").replace("\r\n", "\n") for n in pkg_src}
        check("scripts_current", "包内核心模块与当前项目代码完全一致", all(pkg_src[n].replace("\r\n", "\n") == dev[n] for n in pkg_src),
              [n for n in pkg_src if pkg_src[n].replace("\r\n", "\n") != dev[n]])
        b, f5, p5, en = (pkg_src[k] for k in ("p5_bsk_runtime.py", "p5f_collect_all_links.py", "p5p_fast_price_batch.py",
                                              "p10_skill_entry.py"))
        check("fix_421", "含 v4.2.1 修复：macOS 采集锁 collector_guard（flock + pass_fds）；Windows 走 msvcrt 运行锁 + PowerShell 进程检查",
              "def collector_guard" in en and "p5p.COLLECTOR_PASS_FDS = (fh.fileno(),)" in en and "msvcrt.locking" in en
              and "Get-CimInstance Win32_Process" in en and '"pass_fds": COLLECTOR_PASS_FDS' in p5, "")
        check("fix_422", "含 v4.2.2 修复：BrowserSkill 协作同步（wait → sync → 最多一次带 context 导航）、导航失败不采集、不误报卡位",
              "def establish_control" in b and "def recover_navigation" in b and 'if not opened.get("ok"):' in f5
              and "bsk_control_failure.json" in f5 and "BSK_CONTROL_STOP_REASONS" in p5 and "未采集到任何商品卡片" in p5, "")

    # ------------------------------------------------ extraction A (Expand-Archive) and B (Explorer engine)
    xa = base / ("安装 位置A" if TEST_BUILD else "安装 位置A（Expand-Archive）")
    xb = base / ("解压 位置B" if TEST_BUILD else "解压 位置B（资源管理器）")
    xb.mkdir()
    env0 = {**os.environ}
    r = ps(f"Expand-Archive -LiteralPath '{FULL_ZIP}' -DestinationPath '{xa}'", env0)
    check("extract_a", "Expand-Archive 解压到中文+空格路径", r.returncode == 0 and (xa / TOP / "runtime").is_dir(), r.stderr[-300:])
    files_zip = sorted(n for n in rel if not n.endswith("/"))
    r = ps(f"$s=New-Object -ComObject Shell.Application; $s.NameSpace('{xb}').CopyHere($s.NameSpace('{FULL_ZIP}').Items(), 1556)", env0)
    deadline = time.time() + 240
    while time.time() < deadline and len([p for p in (xb / TOP).rglob("*") if p.is_file()] if (xb / TOP).exists() else []) < len(files_zip):
        time.sleep(2)
    time.sleep(3)
    got_b = sorted(p.relative_to(xb / TOP).as_posix() for p in (xb / TOP).rglob("*") if p.is_file()) if (xb / TOP).exists() else []
    check("extract_b", "Windows 资源管理器解压引擎：中文文件名正确、文件齐全", got_b == files_zip,
          {"zip": len(files_zip), "explorer": len(got_b), "diff": sorted(set(files_zip) ^ set(got_b))[:5]})
    pkg = xa / TOP
    rt = pkg / "runtime"
    with zipfile.ZipFile(FULL_ZIP) as z:
        diff = [n for n in files_zip if hashlib.sha256(z.read(f"{TOP}/{n}")).hexdigest() != sha(pkg / n)]
    check("extract_hash", "解压后每个文件与压缩包内容一致", not diff, diff[:5])

    # ------------------------------------------------ 1. install in the new folder, without the dev project
    fake_local = base / "模拟 LocalAppData"
    real_py312 = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Python" / "Python312"
    (fake_local / "Programs" / "Python").mkdir(parents=True)
    if real_py312.is_dir():
        subprocess.run(["cmd", "/c", "mklink", "/J", str(fake_local / "Programs" / "Python" / "Python312"), str(real_py312)],
                       capture_output=True)
    env = clean_env(fake_local)
    t0 = time.time()
    r = ps(f"& '{rt / 'tools' / 'install.ps1'}' -NoPause", env, timeout=900)
    log = next(iter(sorted((rt / "logs").glob("install_*.log"))), None)
    log_text = log.read_text(encoding="utf-8", errors="replace") if log else ""
    check("install", "首次安装成功（退出码 0）", r.returncode == 0 and "安装完成" in r.stdout,
          {"exit": r.returncode, "seconds": round(time.time() - t0), "tail": r.stdout[-400:]})
    check("install_offline", "依赖来自安装包自带离线文件（未联网下载）", r.returncode == 0 and "改为联网安装" not in r.stdout,
          [ln.strip() for ln in r.stdout.splitlines() if "Successfully installed" in ln])
    cfg = (rt / ".venv" / "pyvenv.cfg").read_text(encoding="utf-8") if (rt / ".venv" / "pyvenv.cfg").is_file() else ""
    check("venv_independent", "新运行环境不在开发项目中、也不引用它", bool(cfg) and str(ROOT).lower() not in cfg.lower(),
          [ln for ln in cfg.splitlines() if ln.startswith(("home", "version"))])
    pointer = fake_local / "PriceRadar" / "runtime_home.txt"
    check("pointer", "安装写入技能定位文件", pointer.is_file() and pointer.read_text(encoding="utf-8").strip() == str(rt),
          pointer.read_text(encoding="utf-8").strip() if pointer.is_file() else "missing")
    vpy = rt / ".venv" / "Scripts" / "python.exe"
    if not vpy.is_file():
        (base / "acceptance_results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nRESULT aborted: install failed, base={base}\n{r.stdout[-1500:]}")
        return 1

    # ------------------------------------------------ 1b. doctor
    r = subprocess.run([str(vpy), str(rt / "scripts" / "priceradar_tools.py"), "doctor"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env, timeout=300)
    doc = tagged(r.stdout, "PRICERADAR_TOOLS=") or {}
    req_fail = [c["id"] for c in doc.get("checks", []) if c["level"] == "required" and not c["ok"]]
    check("doctor", "环境检查：基本运行项全部通过", r.returncode == 0 and doc.get("ready_offline") and not req_fail, req_fail)
    live = {c["id"]: c["ok"] for c in doc.get("checks", []) if c["level"] == "live"}
    results.append({"id": "doctor_live", "name": "环境检查：实时搜索前提（本机现状，仅记录）", "ok": True, "detail": live})

    # ------------------------------------------------ skill one-liner (exactly as written in SKILL.md)
    line = next(ln for ln in skill_md.splitlines() if ln.startswith("[Console]::OutputEncoding") and "<命令>" in ln)

    def pr(cmd: str, **extra: str) -> tuple[int, dict[str, Any] | None, str]:
        # `; exit $LASTEXITCODE` only so this test can see the entry's own exit code (powershell -Command maps it to 1);
        # the skill itself acts on the PRICERADAR_RESULT JSON line, not on the exit code.
        rr = ps(line.replace("<命令>", cmd) + "; exit $LASTEXITCODE", clean_env(fake_local, **extra), timeout=600)
        return rr.returncode, tagged(rr.stdout, "PRICERADAR_RESULT="), rr.stdout + rr.stderr

    # ------------------------------------------------ 2 + 7. parse the sample Excel through the skill command
    up = rt / "inbox" / "客户 it's 表（示例）.xlsx"
    shutil.copyfile(rt / "samples" / "示例-商品红线监控.xlsx", up)
    up_sha = sha(up)
    q = str(up).replace("'", "''")
    code, res, raw = pr(f"plan --excel '{q}'")
    res = res or {}
    batch = [(x["sku"], x["red_line"]) for x in res.get("this_batch", [])]
    want_batch = [("B702A", "103.00"), ("E706A", "112.00"), ("B913A", "127.00"), ("B913AC", "100.00"), ("B913A1S", "89.00")]
    check("parse_batch", "示例表：本批 5 个 SKU、红线取自本表", batch == want_batch, batch)
    check("parse_remaining", "超过 5 个的有效 SKU 留到后续批次", res.get("remaining_skus") == ["BJ02A1C", "Z915A"], res.get("remaining_skus"))
    np_rows = res.get("not_processed_rows") or []
    check("parse_excluded", "缺红线 / 单位非箱 / 禁售 3 行单列原因、不采集",
          sorted(x["sku"] for x in np_rows) == ["B915A", "BJ00AB", "BR40AB"], [(x["row"], x["sku"], x["reason"]) for x in np_rows])
    check("encoding_name", "中文、空格、单引号文件名经 PowerShell 单引号转义后原样识别",
          res.get("excel_name") == up.name and code == 0, {"exit": code, "excel_name": res.get("excel_name")})
    check("plan_no_jd", "建任务后停在“等待用户确认京东正常”，没有任何采集", res.get("next_step") == "ASK_USER_CONFIRM_JD_OK_THEN_RUN"
          and not (rt / "artifacts" / "collect_all_runs").exists(), res.get("next_step"))
    job = res.get("job_id", "")
    jd = rt / "artifacts" / "workbuddy_jobs" / job
    check("upload_copied", "上传表格已复制进任务目录（原附件丢失也能续跑），原文件未改", (jd / "input" / "upload.xlsx").is_file()
          and sha(jd / "input" / "upload.xlsx") == up_sha == sha(up), "")
    check("plan_report", "建任务时生成的初始网页报告存在", bool(res.get("report_html")) and Path(res["report_html"]).is_file(),
          res.get("report_html"))

    # ------------------------------------------------ 6. pause / resume entry points (no JD)
    ckp = jd / "batches" / "batch01" / "batch_checkpoint.json"
    code, res, raw = pr(f"run --job {job}")
    check("run_needs_confirm", "未经用户确认：run 被拒绝（退出码 3），提示先确认", code == 3 and res and res.get("next_step") ==
          "ASK_USER_CONFIRM_JD_OK_THEN_RUN" and not (rt / "artifacts" / "collect_all_runs").exists(), res)
    ck = json.loads(ckp.read_text(encoding="utf-8"))
    ck["stop_reason"] = "E706A: 访问限制：SEARCH_RESTRICTED"  # simulated stop, as p5p writes it after a JD restriction
    ckp.write_text(json.dumps(ck, ensure_ascii=False, indent=2), encoding="utf-8")
    code, res, raw = pr(f"status --job {job}")
    check("pause_status", "暂停后 status 给出 ASK_USER_THEN_RESUME 和暂停原因", res and res.get("next_step") == "ASK_USER_THEN_RESUME"
          and res.get("pause_reason"), {"next": (res or {}).get("next_step"), "reason": (res or {}).get("pause_reason")})
    code, res, raw = pr(f"run --job {job} --confirm-jd-ok")
    check("pause_blocks_run", "暂停中即使带确认参数 run 也被拒绝", code == 3 and res and not res.get("ok") and res.get("next_step") ==
          "ASK_USER_THEN_RESUME", (res or {}).get("message"))
    code, res, raw = pr(f"report --job {job}")
    check("pause_report", "暂停时可出阶段报告（不访问京东）", code == 3 and res and res.get("ok") and Path(res["report_html"]).is_file()
          and "已暂停" in Path(res["report_html"]).read_text(encoding="utf-8"), (res or {}).get("report_html"))
    before = sha(ckp)
    code, res, raw = pr(f"resume --job {job}")
    check("resume_needs_confirm", "恢复未带用户确认：拒绝且断点未改", code == 3 and res and not res.get("ok") and sha(ckp) == before,
          (res or {}).get("message"))
    code, res, raw = pr(f"resume --job {job} --confirm-jd-ok", BSK_EXE=str(base / "不存在" / "bsk.exe"))
    check("resume_entry", "用户确认后的恢复入口可达；在浏览器检查处停住（未装 BSK 时明确提示，断点未改，未采集）",
          code == 3 and res and "BrowserSkill" in (res.get("message") or "") and sha(ckp) == before
          and not (rt / "artifacts" / "collect_all_runs").exists(), (res or {}).get("message"))
    code, res, raw = pr(f"next --job {job}")
    check("next_refused", "本批未完成时“下一批”被拒绝", code == 3 and res and not res.get("ok"), (res or {}).get("message"))
    code, res, raw = pr(f"defer --job {job} --skus B702A,E706A,B913A,B913AC,B913A1S")
    code2, res2, raw2 = pr(f"next --job {job}")
    nb = [x["sku"] for x in (res2 or {}).get("this_batch", [])]
    check("next_batch", "用户搁置后“下一批”取出剩余 SKU", (res or {}).get("ok") and nb == ["BJ02A1C", "Z915A"]
          and (res2 or {}).get("remaining_skus") == [], {"defer": (res or {}).get("ok"), "batch02": nb})
    code, res, raw = pr("status")
    check("status_list", "status 列出任务及报告入口", res and any(j["job_id"] == job for j in res.get("jobs", [])), len((res or {}).get("jobs", [])))

    # ------------------------------------------------ 3 + 5. offline sample → HTML, counts
    r = subprocess.run([str(vpy), str(rt / "scripts" / "priceradar_tools.py"), "demo", "--quiet"], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", env=env, timeout=600)
    demo = tagged(r.stdout, "PRICERADAR_TOOLS=") or {}
    html = Path(demo.get("report_html") or ".")
    if TEST_BUILD:
        doc_ = html.read_text(encoding="utf-8") if html.is_file() else ""
        check("demo_dark_dashboard", "离线示例是最新深色科技看板（标题、深色背景、SKU 默认折叠、三项统计）",
              "PriceRadar · 京东价格监控看板</title>" in doc_ and "--bg:#0B1222" in doc_ and "<details open" not in doc_
              and all(w in doc_ for w in ("查询 SKU", "查询商品链接", "破价候选")), "")
    check("demo", "离线示例生成网页报告（带“离线回放”标识）", demo.get("ok") and html.is_file()
          and "离线回放" in html.read_text(encoding="utf-8") and '<meta charset="utf-8">' in html.read_text(encoding="utf-8"),
          {"summary": demo.get("summary"), "html": str(html)})
    sample = verify_report("demo", html, Path(demo["report_xlsx"]), Path(demo["report_csv"]), int(demo["summary"]["candidates_band"]))
    shipped = rt / "samples" / "离线示例报告" / "batch_report.html"
    ids_new = set(re.findall(r"item\.jd\.com/(\d+)\.html", html.read_text(encoding="utf-8")))
    ids_old = set(re.findall(r"item\.jd\.com/(\d+)\.html", shipped.read_text(encoding="utf-8")))
    check("demo_vs_shipped", "新生成报告与包内离线示例报告候选一致", ids_new == ids_old, len(ids_old))

    # sample (trimmed + redacted) vs the ORIGINAL full run dirs (copied out of the dev project first)
    orig = base / "原始采集目录副本"
    for run in ORIG_RUNS.values():
        shutil.copytree(ROOT / "artifacts" / "collect_all_runs" / run, orig / "runs" / run)
    (orig / "batch_checkpoint.json").write_text(json.dumps({"skus": [{"sku": s, "collect": {"run_dir": str(orig / "runs" / r_)}}
                                                                    for s, r_ in ORIG_RUNS.items()]}), encoding="utf-8")
    code, res, raw = pr(f"replay --excel '{q}' --skus B702A,E706A --from-batch '{str(orig).replace(chr(39), chr(39) * 2)}'")
    oe = json.loads(Path(res["report_html"]).with_name("evidence_all_candidates.json").read_text(encoding="utf-8"))
    key = lambda c: (c["sku"], c["data_sku"], c["screen_min"], c["in_band"], c["tier"])  # noqa: E731
    check("sample_equivalent", "精简样本与原始完整采集数据得到完全相同的候选（价格、区间、优先级）",
          sorted(map(key, oe)) == sorted(map(key, sample["evidence"])), {"orig": len(oe), "sample": len(sample["evidence"])})

    # ------------------------------------------------ 4. boundaries on real data
    ev = sample["evidence"]
    pa = max(money(c["screen_min"]) for c in ev if c["sku"] == "B702A" and c["screen_min"] is not None)
    pb = min(money(c["screen_min"]) for c in ev if c["sku"] == "E706A" and c["screen_min"] is not None)
    from openpyxl import load_workbook

    bx = base / "边界 测试.xlsx"
    wb = load_workbook(rt / "samples" / "示例-商品红线监控.xlsx")
    ws = wb.worksheets[0]
    for row in ws.iter_rows(min_row=2):
        if row[0].value == "B702A":
            row[8].value = float(pa)  # red == an observed price → that price must NOT show
        if row[0].value == "E706A":
            row[8].value = float(pb + 20)  # red - 20 == an observed price → that price MUST show
    wb.save(bx)
    smp = rt / "samples" / "history_sample"
    mat = base / "样本断点"
    mat.mkdir()
    tpl = json.loads((smp / "batch_checkpoint.json").read_text(encoding="utf-8"))
    for e in tpl["skus"]:
        e["collect"]["run_dir"] = str((smp / e["collect"]["run_dir"]).resolve())
    (mat / "batch_checkpoint.json").write_text(json.dumps(tpl, ensure_ascii=False), encoding="utf-8")
    code, res, raw = pr(f"replay --excel '{str(bx).replace(chr(39), chr(39) * 2)}' --skus B702A,E706A --from-batch '{mat}'")
    bh = Path(res["report_html"])
    b = verify_report("boundary", bh, Path(res["report_xlsx"]), Path(res["report_csv"]), int(res["summary"]["candidates_band"]))
    at_red = {c["data_sku"] for c in ev if c["sku"] == "B702A" and money(c["screen_min"]) == pa}
    shown = set(re.findall(r"item\.jd\.com/(\d+)\.html", bh.read_text(encoding="utf-8")))
    eq_low = [c for c in b["evidence"] if c["sku"] == "E706A" and money(c["screen_min"]) == pb]
    check("boundary_upper", f"卡片价 = 红线（B702A 红线 {pa}）不展示", bool(at_red) and not (at_red & shown)
          and not any(c["sku"] == "B702A" and c["in_band"] and money(c["screen_min"]) >= pa for c in b["evidence"]),
          {"items_at_red": len(at_red), "shown": len(at_red & shown)})
    check("boundary_lower", f"卡片价 = 红线−20（E706A 红线 {pb + 20}，价 {pb}）展示", eq_low and all(c["in_band"] for c in eq_low), len(eq_low))
    r = subprocess.run([str(vpy), str(rt / "scripts" / "p10_band_report.py"), "--self-check"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env)
    check("boundary_selfcheck", "区间自检（80/79.99/99.99/100、下界截到 0、小数边界、拒绝浮点）", r.returncode == 0 and "OK" in r.stdout,
          r.stdout.strip()[-80:])

    # ------------------------------------------------ launchers, failure honesty
    r = subprocess.run(["cmd", "/c", str(pkg / "第2步-环境检查.cmd")], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env, stdin=subprocess.DEVNULL, timeout=300)
    check("cmd_doctor", "双击入口「第2步-环境检查.cmd」在中文+空格路径下运行", r.returncode == 0 and "环境检查" in r.stdout, r.returncode)
    r = subprocess.run(["cmd", "/c", str(pkg / "启动BrowserSkill.cmd")], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=clean_env(fake_local, BSK_EXE=str(base / "不存在" / "bsk.exe")),
                       stdin=subprocess.DEVNULL, timeout=120)
    check("cmd_bsk_missing", "BrowserSkill 缺失时明确提示，未经同意不安装", r.returncode == 1 and "没有找到 BrowserSkill" in r.stdout
          and "已跳过" in r.stdout, r.stdout[-200:])
    r = subprocess.run([str(vpy), str(rt / "scripts" / "priceradar_tools.py"), "open-latest", "--no-open"], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", env=env)
    check("open_latest", "「打开最新报告」能找到最新报告", r.returncode == 0 and (tagged(r.stdout, "PRICERADAR_TOOLS=") or {}).get("ok"), "")

    bad = base / "坏&路径" / TOP
    shutil.copytree(pkg, bad, ignore=shutil.ignore_patterns(".venv", "artifacts", "logs", "wheels"))
    r = ps(f"& '{bad / 'runtime' / 'tools' / 'install.ps1'}' -NoPause", clean_env(fake_local), timeout=120)
    check("fail_path", "路径含 & 时安装明确失败并说明原因", r.returncode == 1 and "安装没有完成" in r.stdout and "&" in r.stdout, r.stdout[-200:])
    if TEST_BUILD:
        longp = base / ("很长的文件夹名称" * 6) / TOP
        shutil.copytree(pkg, longp, ignore=shutil.ignore_patterns(".venv", "artifacts", "logs", "wheels"))
        r = ps(f"& '{longp / 'runtime' / 'tools' / 'install.ps1'}' -NoPause", clean_env(fake_local), timeout=120)
        check("fail_long_path", f"程序路径超过 100 字符（{len(str(longp / 'runtime'))}）时安装明确停止，避免深层任务文件超出 260 字符上限",
              r.returncode == 1 and "路径太长" in r.stdout and not (longp / "runtime" / ".venv").exists(), r.stdout[-200:])
        check("runtime_path_budget", f"本次安装位置 {len(str(rt))} 字符 ≤ 100（深层文件最长约 {len(str(rt)) + 142} 字符 < 260）",
              len(str(rt)) <= 100, str(rt))
    nopy = base / "无Python测试" / TOP
    shutil.copytree(pkg, nopy, ignore=shutil.ignore_patterns(".venv", "artifacts", "logs"))
    sysroot = os.environ.get("SystemRoot", r"C:\Windows")
    env_nopy = clean_env(base / "空 LocalAppData", PATH=f"{sysroot}\\System32;{sysroot}\\System32\\WindowsPowerShell\\v1.0",
                         ProgramFiles=str(base / "空 ProgramFiles"))
    r = ps(f"& '{nopy / 'runtime' / 'tools' / 'install.ps1'}' -NoPause", env_nopy, timeout=120)
    check("fail_python", "找不到 Python 时安装明确失败并给出下载指引", r.returncode == 1 and "没有找到 64 位 Python" in r.stdout
          and "python.org" in r.stdout, r.stdout[-200:])
    check("fail_no_pointer", "失败的安装没有写入定位文件", not (base / "空 LocalAppData" / "PriceRadar").exists(), "")
    tampered = rt / "config" / "products" / "b913a.json"
    orig_bytes = tampered.read_bytes()
    tampered.write_bytes(orig_bytes + b" ")
    r = subprocess.run([str(vpy), str(rt / "scripts" / "priceradar_tools.py"), "doctor", "--json"], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", env=env)
    tampered.write_bytes(orig_bytes)
    check("fail_tamper", "程序文件被改动时环境检查不通过", r.returncode == 1 and any(c["id"] == "files" and not c["ok"]
          for c in (tagged(r.stdout, "PRICERADAR_TOOLS=") or {}).get("checks", [])), "")

    # ------------------------------------------------ 4.2.3 test build: file operations, locks, BSK logic in the installed env
    if TEST_BUILD:
        jobs = rt / "artifacts" / "workbuddy_jobs"
        left = sorted(p.relative_to(jobs).as_posix() for p in jobs.rglob("*.tmp"))
        ckw = json.loads(ckp.read_text(encoding="utf-8"))
        check("checkpoint_updates", "plan / run / status / defer / next 多次更新断点后：断点可读、批次已推进、无 .tmp 残留",
              not left and isinstance(ckw.get("skus"), list) and (jd / "batches" / "batch02" / "batch_checkpoint.json").is_file(),
              {"tmp_left": left[:5]})
        def job_tree() -> dict[str, str]:
            return {q_.relative_to(jobs).as_posix(): sha(q_) for q_ in jobs.rglob("*")
                    if q_.is_file() and "_diagnostics" not in q_.parts and q_.name not in (".run.lock",)}
        gate_p = jobs / "access_gate.json"
        if not gate_p.exists():  # create the real gate the way the entry does (BLOCKED), so --with-real-gate has a target
            subprocess.run([str(vpy), "-c", "import sys,importlib.util as u;sys.path.insert(0,sys.argv[1]);"
                            "s=u.spec_from_file_location('e',sys.argv[1]+'/p10_skill_entry.py');m=u.module_from_spec(s);"
                            "s.loader.exec_module(m);m.set_gate('BLOCKED','验收：模拟暂停后的访问状态')", str(rt / "scripts")],
                           capture_output=True, text=True, env=env, timeout=120)
        before_jobs = job_tree()
        code, res, raw = pr("diagnose")
        res = res or {}
        check("diagnose", "诊断模式（经技能调用行）：真实任务目录下 mkdir / 重复 mkdir logs / 断点 6 次覆盖 / access_gate.json 经 .tmp 替换 / 锁 全部通过",
              code == 0 and res.get("diagnosis") == "ALL_OK" and len(res.get("ops") or []) >= 25
              and str(res.get("diagnostic_dir", "")).startswith(str(jobs)), {"failed": res.get("failed_ops"), "ops": len(res.get("ops") or [])})
        g_before = gate_p.read_bytes() if gate_p.exists() else b""
        code, res2, raw = pr("diagnose --with-real-gate")
        res2 = res2 or {}
        check("diagnose_real_gate", "诊断 --with-real-gate：真实 access_gate.json 经 .tmp 原子替换后字节不变、状态不变",
              res2.get("diagnosis") == "ALL_OK" and res2.get("real_gate") == "ok" and gate_p.read_bytes() == g_before and g_before,
              {"real_gate": res2.get("real_gate"), "failed": res2.get("failed_ops")})
        check("diagnose_keeps_jobs", "诊断不改动任何已有任务、断点或报告（_diagnostics 以外逐文件哈希一致）", job_tree() == before_jobs, "")
        dj = Path(res2.get("diagnostic_dir") or ".") / "diagnosis.json"
        check("diagnose_saved", "诊断结果保存在 diagnostic_dir/diagnosis.json（含环境信息与每步原始报错字段）", dj.is_file()
              and "environment" in json.loads(dj.read_text(encoding="utf-8")), str(dj))
        r = subprocess.run([str(vpy), "-c", "import sys,importlib.util as u;sys.path.insert(0,sys.argv[1]);"
                            "s=u.spec_from_file_location('e',sys.argv[1]+'/p10_skill_entry.py');m=u.module_from_spec(s);"
                            "s.loader.exec_module(m);m.assert_no_collector()\nwith m.run_lock():\n  print('LOCK_OK')"
                            "\nprint('BUSY', m.is_running())", str(rt / "scripts")],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=120)
        check("win_mutex", "Windows 进程互斥：PowerShell 采集进程检查可用、msvcrt 运行锁可获取并释放", r.returncode == 0
              and "LOCK_OK" in r.stdout and "BUSY False" in r.stdout, (r.stdout + r.stderr)[-300:])
        r = subprocess.run([str(vpy), str(ROOT / "scripts" / "fixtures" / "bsk_cooperation_sync_test.py")], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", env={**env, "PR_SCRIPTS_DIR": str(rt / "scripts")},
                           timeout=600)
        m_ = re.search(r"BSK_COOP_SYNC_TEST (\d+)/(\d+)", r.stdout)
        check("bsk_coop_installed", "BrowserSkill 协作同步回归（用安装后的 .venv 与包内程序运行，模拟 BSK，不访问京东）",
              bool(m_) and m_.group(1) == m_.group(2), m_.group(0) if m_ else (r.stdout + r.stderr)[-300:])

    # ------------------------------------------------ 8. no writes into the dev project
    dev_after = tree(ROOT / "artifacts")
    changed = sorted(k for k in set(dev_artifacts_before) | set(dev_after) if dev_artifacts_before.get(k) != dev_after.get(k))
    check("dev_artifacts", "开发项目 artifacts 未被写入或修改", not changed, changed[:5])
    git_after = subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True, cwd=ROOT).stdout
    check("dev_git", "验收期间开发项目 git 状态未变化", git_before == git_after, "")
    leaks = []
    for p in rt.rglob("*"):
        if p.is_file() and p.suffix in {".json", ".html", ".csv", ".txt", ".py", ".log"} and ".venv" not in p.parts:
            if str(ROOT).lower() in p.read_text(encoding="utf-8", errors="replace").lower():
                leaks.append(p.relative_to(rt).as_posix())
    leaks = [x for x in leaks if "原始采集目录副本" not in x]
    check("no_dev_refs", "安装后的运行目录（含全部生成结果）不引用开发项目路径", not leaks, leaks[:5])

    n_fail = sum(1 for r_ in results if not r_["ok"])
    out = {"base": str(base), "passed": len(results) - n_fail, "failed": n_fail, "results": results,
           "full_zip_sha256": sha(FULL_ZIP), "skill_zip_sha256": sha(SKILL_ZIP)}
    (base / "acceptance_results.json").write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"\nRESULT passed={out['passed']} failed={n_fail} base={base}")
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
