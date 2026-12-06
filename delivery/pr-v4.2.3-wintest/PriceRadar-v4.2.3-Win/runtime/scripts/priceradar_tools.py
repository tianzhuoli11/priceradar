"""
PriceRadar v4 runtime helper (Windows). Never contacts JD and never starts BrowserSkill.

  doctor [--json]        environment / dependency / file-integrity check (read-only except logs\\)
  register               remember this runtime folder for the WorkBuddy skill
                         (%LOCALAPPDATA%\\PriceRadar\\runtime_home.txt)
  demo [--open]          offline sample report from bundled historical data (no JD access)
  open-latest            open the newest HTML report in the default browser

Every command prints one machine-readable line: PRICERADAR_TOOLS=<json>.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import struct
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RUNTIME = Path(__file__).resolve().parents[1]
SCRIPTS = RUNTIME / "scripts"
ENTRY = SCRIPTS / "p10_skill_entry.py"
COLLECTOR = SCRIPTS / "p5f_collect_all_links.py"
BAND = SCRIPTS / "p10_band_report.py"
SAMPLE_XLSX = RUNTIME / "samples" / "示例-商品红线监控.xlsx"
SAMPLE_CK = RUNTIME / "samples" / "history_sample" / "batch_checkpoint.json"
REQUIRED_PKGS = {"openpyxl": "3.1.5", "playwright": "1.64.0"}
PY_MIN, PY_MAX = (3, 12), (3, 14)
BSK_PORT_HINT = 54100
CREATE_NO_WINDOW = 0x08000000


def now_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def pointer_file() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "PriceRadar" / "runtime_home.txt"


def version() -> str:
    try:
        return (RUNTIME / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return "unknown"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run(cmd: list[str], timeout: int = 60, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                          env=env, cwd=str(RUNTIME), creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)


def result_line(text: str, prefix: str = "PRICERADAR_RESULT=") -> dict[str, Any] | None:
    for line in reversed((text or "").splitlines()):
        if line.startswith(prefix):
            try:
                return json.loads(line[len(prefix):])
            except ValueError:
                return None
    return None


def emit(payload: dict[str, Any]) -> None:
    print("PRICERADAR_TOOLS=" + json.dumps(payload, ensure_ascii=False, default=str), flush=True)


# ---------------------------------------------------------------- doctor


class Checks:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []

    def add(self, cid: str, name: str, ok: bool | None, level: str, detail: str = "", fix: str = "") -> bool:
        """level: required (offline use), live (JD search), info (not checkable / advisory)."""
        self.items.append({"id": cid, "name": name, "ok": ok, "level": level, "detail": detail, "fix": fix})
        return bool(ok)


def check_manifest(c: Checks) -> None:
    mf = RUNTIME / "MANIFEST.json"
    if not mf.is_file():
        c.add("files", "程序文件完整", False, "required", "缺少 MANIFEST.json", "重新解压完整安装包")
        return
    try:
        files = json.loads(mf.read_text(encoding="utf-8"))["files"]
    except (OSError, ValueError, KeyError):
        c.add("files", "程序文件完整", False, "required", "MANIFEST.json 无法读取", "重新解压完整安装包")
        return
    missing, changed = [], []
    for rel, digest in files.items():
        p = RUNTIME / rel
        if not p.is_file():
            missing.append(rel)
        elif sha256(p) != digest:
            changed.append(rel)
    detail = f"{len(files)} 个文件"
    if missing:
        detail += f"；缺少 {len(missing)} 个：" + "、".join(missing[:5])
    if changed:
        detail += f"；被改动 {len(changed)} 个：" + "、".join(changed[:5])
    c.add("files", "程序文件完整", not missing and not changed, "required", detail,
          "" if not missing and not changed else "重新解压完整安装包到一个新文件夹，不要只复制部分文件")


def check_path(c: Checks) -> None:
    s = str(RUNTIME)
    bad = [ch for ch in "&%!^" if ch in s]
    low = s.lower()
    in_zip = ".zip" in low and "\\temp\\" in low
    ok = not bad and not in_zip and len(s) <= 100  # deep job files add ~150 chars; Windows MAX_PATH is 260
    detail = s
    fix = ""
    if in_zip:
        fix = "看起来是在压缩包里直接打开的。请先右键压缩包 →「全部解压缩」，再运行解压后的文件"
    elif bad:
        fix = "文件夹路径含有 " + " ".join(bad) + " 符号，请换一个不含这些符号的文件夹（中文和空格可以）"
    elif len(s) > 100:
        fix = "文件夹路径太长，请解压到较短的位置，例如 D:\\PriceRadar"
    c.add("path", "安装位置可用", ok, "required", detail, fix)


def check_python(c: Checks) -> None:
    v = sys.version_info[:2]
    bits = struct.calcsize("P") * 8
    in_venv = Path(sys.prefix).resolve() == (RUNTIME / ".venv").resolve()
    ok = PY_MIN <= v <= PY_MAX and bits == 64
    c.add("python", "Python 版本", ok, "required", f"{platform.python_version()}（{bits} 位）",
          "" if ok else "请安装 64 位 Python 3.12，再重新运行「第1步-安装」")
    c.add("venv", "独立运行环境（.venv）", in_venv, "required", sys.prefix,
          "" if in_venv else "请先运行「第1步-安装」，不要用其他 Python 运行本程序")


def check_packages(c: Checks) -> None:
    from importlib import metadata

    for name, want in REQUIRED_PKGS.items():
        try:
            got = metadata.version(name)
        except metadata.PackageNotFoundError:
            got = None
        c.add(f"pkg_{name}", f"依赖 {name}", got == want, "required", f"需要 {want}，当前 {got or '未安装'}",
              "" if got == want else "重新运行「第1步-安装」")


def check_chain(c: Checks) -> None:
    env = {**os.environ, "BSK_AUTO_START": "0", "PYTHONIOENCODING": "utf-8"}
    try:
        r = run([sys.executable, str(ENTRY), "status"], timeout=60, env=env)
        res = result_line(r.stdout)
        ok = bool(res and res.get("ok"))
        c.add("entry", "巡检入口可以启动", ok, "required",
              "status 正常" if ok else (r.stderr or r.stdout)[-300:], "" if ok else "重新解压安装包并运行「第1步-安装」")
    except (OSError, subprocess.TimeoutExpired) as exc:
        c.add("entry", "巡检入口可以启动", False, "required", type(exc).__name__, "重新运行「第1步-安装」")
    try:
        r = run([sys.executable, str(COLLECTOR), "--help"], timeout=60, env=env)
        c.add("collector", "京东搜索采集模块可加载", r.returncode == 0, "required",
              "已加载（未访问京东）" if r.returncode == 0 else (r.stderr or r.stdout)[-300:],
              "" if r.returncode == 0 else "重新运行「第1步-安装」")
    except (OSError, subprocess.TimeoutExpired) as exc:
        c.add("collector", "京东搜索采集模块可加载", False, "required", type(exc).__name__, "重新运行「第1步-安装」")
    try:
        r = run([sys.executable, str(BAND), "--self-check"], timeout=120, env=env)
        ok = r.returncode == 0 and "OK" in r.stdout
        c.add("band", "20 元区间计算自检", ok, "required", "通过" if ok else (r.stdout + r.stderr)[-300:],
              "" if ok else "请把本窗口截图发给发包方")
    except (OSError, subprocess.TimeoutExpired) as exc:
        c.add("band", "20 元区间计算自检", False, "required", type(exc).__name__, "请把本窗口截图发给发包方")


def check_writable(c: Checks) -> None:
    d = RUNTIME / "artifacts"
    try:
        d.mkdir(exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".write_test_", dir=d)
        os.close(fd)
        os.remove(name)
        c.add("writable", "结果文件夹可写", True, "required", str(d))
    except OSError as exc:
        c.add("writable", "结果文件夹可写", False, "required", f"{d}：{exc}",
              "请把安装包解压到自己有写权限的位置（例如 D:\\PriceRadar 或「文档」）")


def check_pointer(c: Checks) -> None:
    p = pointer_file()
    try:
        got = p.read_text(encoding="utf-8-sig").strip()
    except OSError:
        got = ""
    same = bool(got) and os.path.normcase(os.path.abspath(got)) == os.path.normcase(str(RUNTIME))
    c.add("pointer", "WorkBuddy 技能能找到本程序", same, "required",
          f"{p} → {got or '（不存在）'}",
          "" if same else "重新运行本文件夹里的「第1步-安装」（以最后一次安装的位置为准）")


def check_samples(c: Checks) -> None:
    ok = SAMPLE_XLSX.is_file() and SAMPLE_CK.is_file()
    c.add("samples", "示例表格与离线样本", ok, "required", str(SAMPLE_XLSX.parent), "" if ok else "重新解压完整安装包")


def find_chrome() -> str | None:
    cands = []
    for env in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        if os.environ.get(env):
            cands.append(Path(os.environ[env]) / "Google" / "Chrome" / "Application" / "chrome.exe")
    for p in cands:
        if p.is_file():
            return str(p)
    try:
        import winreg

        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe") as k:
                    v = winreg.QueryValue(k, None)
                    if v and Path(v).is_file():
                        return v
            except OSError:
                continue
    except ImportError:
        pass
    return None


def bsk_exe() -> Path:
    return Path(os.environ.get("BSK_EXE") or (Path.home() / ".local" / "bin" / "bsk.exe"))


def check_live(c: Checks) -> None:
    chrome = find_chrome()
    c.add("chrome", "Google Chrome", bool(chrome), "live", chrome or "未找到", "" if chrome else "安装 Google Chrome")
    exe = bsk_exe()
    if not exe.is_file():
        c.add("bsk", "BrowserSkill（bsk.exe）", False, "live", f"{exe} 不存在",
              "双击「启动BrowserSkill.cmd」，按提示安装 BrowserSkill")
        c.add("bsk_daemon", "BrowserSkill 后台已运行", None, "live", "未安装，跳过")
        c.add("bsk_browser", "Chrome 扩展已连接", None, "live", "未安装，跳过")
        return
    env = {**os.environ, "BSK_AUTO_START": "0"}  # read-only: never auto-start the daemon
    try:
        ver = run([str(exe), "--version"], timeout=20, env=env).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        ver = "无法读取版本"
    c.add("bsk", "BrowserSkill（bsk.exe）", True, "live", f"{exe}（{ver}）")
    try:
        st = run([str(exe), "--json", "status"], timeout=20, env=env)
        running = st.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        running = False
    c.add("bsk_daemon", "BrowserSkill 后台已运行", running, "live", "运行中" if running else "未运行",
          "" if running else "双击「启动BrowserSkill.cmd」，并保持那个窗口打开")
    if not running:
        c.add("bsk_browser", "Chrome 扩展已连接", None, "live", "后台未运行，跳过")
        return
    n = 0
    try:
        br = run([str(exe), "--json", "browsers"], timeout=20, env=env)
        data = json.loads(br.stdout) if br.stdout.strip() else None
        items = data if isinstance(data, list) else next(
            (data[k] for k in ("browsers", "items", "connected") if isinstance(data, dict) and isinstance(data.get(k), list)), [])
        n = len(items)
    except (OSError, ValueError, subprocess.TimeoutExpired, StopIteration):
        n = 0
    c.add("bsk_browser", "Chrome 扩展已连接", n >= 1, "live", f"已连接 {n} 个浏览器",
          "" if n == 1 else ("有多个浏览器，开始巡检时会请你选一个" if n > 1 else
                             "在 Chrome 中打开 BrowserSkill 扩展并完成配对/连接"))
    if n > 1:
        c.items[-1]["ok"] = True


def check_info(c: Checks) -> None:
    home = Path.home() / ".workbuddy"
    skill = home / "skills" / "priceradar" / "SKILL.md"
    ver = None
    if skill.is_file():
        for line in skill.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip().startswith("version:"):
                ver = line.split(":", 1)[1].strip()
                break
    detail = (f"在 {skill} 找到技能，版本 {ver or '未知'}" if skill.is_file() else
              "未在常见位置找到（WorkBuddy 未公开技能保存位置，以 WorkBuddy 界面「已安装技能」为准）")
    c.add("workbuddy_skill", "WorkBuddy 技能（仅供参考）", None, "info", detail)
    c.add("no_profile", "未携带浏览器登录数据", not (RUNTIME / "browser_profiles").exists(), "info",
          "本程序不保存京东账号、Cookie 或浏览器 Profile")


def cmd_doctor(a: argparse.Namespace) -> int:
    c = Checks()
    check_manifest(c)
    check_path(c)
    check_python(c)
    check_packages(c)
    check_writable(c)
    check_samples(c)
    check_pointer(c)
    check_chain(c)
    check_live(c)
    check_info(c)
    req_ok = all(i["ok"] for i in c.items if i["level"] == "required")
    live_ok = req_ok and all(i["ok"] for i in c.items if i["level"] == "live")
    payload = {"ok": req_ok, "version": version(), "runtime": str(RUNTIME), "ready_offline": req_ok,
               "ready_for_live_search": live_ok, "checks": c.items, "checked_at_utc": now_stamp(),
               "note": "环境检查没有访问京东，也没有启动 BrowserSkill"}
    logs = RUNTIME / "logs"
    try:
        logs.mkdir(exist_ok=True)
        (logs / f"doctor_{now_stamp()}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
    if not a.json:
        mark = {True: "[通过]", False: "[未通过]", None: "[提示]"}
        print(f"PriceRadar {version()} 环境检查（不访问京东，不启动 BrowserSkill）")
        print(f"程序位置：{RUNTIME}\n")
        titles = {"required": "一、基本运行（离线功能必须全部通过）", "live": "二、京东实时搜索（巡检前需要）", "info": "三、参考信息"}
        for level in ("required", "live", "info"):
            print(titles[level])
            for i in (x for x in c.items if x["level"] == level):
                print(f"  {mark[i['ok']]} {i['name']}：{i['detail']}")
                if i["fix"] and i["ok"] is not True:
                    print(f"         → 处理方法：{i['fix']}")
            print()
        print("结论：" + ("基本运行正常。" if req_ok else "基本运行有问题，请先按上面的「处理方法」处理。")
              + ("京东实时搜索的前提也已满足。" if live_ok else "京东实时搜索的前提尚未全部满足（见第二部分）。"))
    emit(payload)
    return 0 if req_ok else 1


# ---------------------------------------------------------------- register


def cmd_register(_a: argparse.Namespace) -> int:
    p = pointer_file()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(str(RUNTIME), encoding="utf-8")
        os.replace(tmp, p)
    except OSError as exc:
        emit({"ok": False, "message": f"无法写入 {p}：{exc}"})
        return 1
    emit({"ok": True, "pointer": str(p), "runtime": str(RUNTIME)})
    return 0


# ---------------------------------------------------------------- demo / open


def open_file(path: str) -> None:
    os.startfile(path)  # type: ignore[attr-defined]  # Windows default browser / app


def cmd_demo(a: argparse.Namespace) -> int:
    tpl = json.loads(SAMPLE_CK.read_text(encoding="utf-8"))
    for e in tpl["skus"]:
        rd = (SAMPLE_CK.parent / e["collect"]["run_dir"]).resolve()
        if not (rd / "coverage.json").is_file():
            emit({"ok": False, "message": f"离线样本不完整：{rd}"})
            return 2
        e["collect"]["run_dir"] = str(rd)
    base = RUNTIME / "artifacts" / "offline_demo_inputs"
    base.mkdir(parents=True, exist_ok=True)
    d = Path(tempfile.mkdtemp(prefix=now_stamp() + "_", dir=base))
    (d / "batch_checkpoint.json").write_text(json.dumps(tpl, ensure_ascii=False, indent=2), encoding="utf-8")
    skus = ",".join(e["sku"] for e in tpl["skus"])
    env = {**os.environ, "BSK_AUTO_START": "0", "PYTHONIOENCODING": "utf-8"}
    r = run([sys.executable, str(ENTRY), "replay", "--excel", str(SAMPLE_XLSX), "--skus", skus, "--from-batch", str(d)],
            timeout=600, env=env)
    res = result_line(r.stdout)
    if not res or not res.get("ok"):
        emit({"ok": False, "message": "离线演示失败", "detail": res or (r.stderr or r.stdout)[-500:]})
        return 2
    s = res.get("summary") or {}
    if not a.quiet:
        print("离线演示完成（使用安装包自带的历史采集样本，没有访问京东，不是实时价格）")
        print(f"  示例表格：{SAMPLE_XLSX.name}")
        print(f"  本批 SKU：{skus}；表中其余有效 SKU 留在后续批次：{'、'.join(res.get('remaining_skus') or []) or '无'}")
        print(f"  已采商品 {s.get('products_total')} 个，红线下 20 元以内候选 {s.get('candidates_band')} 个，"
              f"未完整覆盖：{'、'.join(s.get('not_fully_covered') or []) or '无'}")
        print(f"  网页报告：{res.get('report_html')}")
        print(f"  Excel：{res.get('report_xlsx')}")
    if a.open and res.get("report_html"):
        open_file(res["report_html"])
    emit({"ok": True, "job_id": res.get("job_id"), "report_html": res.get("report_html"),
          "report_xlsx": res.get("report_xlsx"), "report_csv": res.get("report_csv"), "summary": s,
          "remaining_skus": res.get("remaining_skus"), "not_processed_rows": res.get("not_processed_rows")})
    return 0


def cmd_open_latest(a: argparse.Namespace) -> int:
    best: tuple[float, str] | None = None
    for root in (RUNTIME / "artifacts" / "workbuddy_jobs", RUNTIME / "artifacts" / "workbuddy_offline_checks"):
        for lr in root.glob("*/batches/*/latest_report.json"):
            try:
                html = json.loads(lr.read_text(encoding="utf-8")).get("html")
            except (OSError, ValueError):
                continue
            if html and Path(html).is_file():
                t = Path(html).stat().st_mtime
                if best is None or t > best[0]:
                    best = (t, html)
    if not best:
        print("还没有任何报告。可以先运行「离线演示报告」，或在 WorkBuddy 中上传表格开始巡检。")
        emit({"ok": False, "message": "没有报告"})
        return 1
    print(f"打开最新报告：{best[1]}")
    if not a.no_open:
        open_file(best[1])
    emit({"ok": True, "report_html": best[1]})
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="PriceRadar v4 runtime helper")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor").add_argument("--json", action="store_true")
    sub.add_parser("register")
    s = sub.add_parser("demo")
    s.add_argument("--open", action="store_true")
    s.add_argument("--quiet", action="store_true")
    sub.add_parser("open-latest").add_argument("--no-open", action="store_true")
    a = ap.parse_args(argv)
    return {"doctor": cmd_doctor, "register": cmd_register, "demo": cmd_demo, "open-latest": cmd_open_latest}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
