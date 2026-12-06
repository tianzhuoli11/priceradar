"""
P13: build the macOS delivery (runtime + WorkBuddy skill) — offline, no JD access.

  python scripts/p13_build_macos.py --wheels <dir with macos-arm64/ and macos-x86_64/ wheel folders> [--rebuild]
  python scripts/p13_build_macos.py --sums-only

Reads the project (scripts, config, templates, two saved p5f runs as sample, packaging/macos-v4.2) and writes ONLY:
  delivery/priceradar-v4.2.0-macos/            staging copy (unzipped)
  dist/priceradar-v4.2.0-macos-full.zip, dist/priceradar-workbuddy-skill-v4.2.0-macos.zip,
  dist/PriceRadar-v4.2.0-macOS-*.{md,html,xlsx,command}, dist/SHA256SUMS-v4.2.0-macos.txt
Windows deliveries (v1–v4.0.0) are never touched; macOS outputs are only replaced with --rebuild.
Shared helpers (module closure, sample redaction, privacy scrub) come from p11_build_delivery unchanged.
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
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "scripts"
_spec = importlib.util.spec_from_file_location("p13_p11", SRC / "p11_build_delivery.py")
p11 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(p11)

PKG = ROOT / "packaging" / "macos-v4.2"
VERSION = sys.argv[sys.argv.index("--version") + 1] if "--version" in sys.argv else "4.2.0"
if VERSION not in ("4.2.0", "4.2.1", "4.2.2", "4.2.3"):
    raise SystemExit(f"unknown macOS version {VERSION}")
TAG = f"v{VERSION}-macos"
TOP = "PriceRadar-v4.2-macOS" if VERSION == "4.2.0" else f"PriceRadar-v{VERSION}-macOS"
STAGE_PARENT = ROOT / "delivery" / f"priceradar-{TAG}"
STAGE = STAGE_PARENT / TOP
RT = STAGE / "runtime"
DIST = ROOT / "dist"
FULL_ZIP = DIST / f"priceradar-{TAG}-full.zip"
# 4.2.1 / 4.2.2 ship the very same 4.2.0 skill zip (patch releases); a full release (4.2.0, 4.2.3) builds its own skill zip
SKILL_NEW = VERSION in ("4.2.0", "4.2.3")
SKILL_TAG = f"v{VERSION}-macos" if SKILL_NEW else "v4.2.0-macos"
SKILL_ZIP_NAME = f"priceradar-workbuddy-skill-{SKILL_TAG}.zip"
SKILL_ZIP = DIST / SKILL_ZIP_NAME
PATCH_FROM = {"4.2.1": "4.2.0", "4.2.2": "4.2.1"}.get(VERSION)  # each patch updates the previous release only
BASE_FULL_ZIP = DIST / f"priceradar-v{PATCH_FROM}-macos-full.zip"  # patch base
BASE_TOP = "PriceRadar-v4.2-macOS" if PATCH_FROM == "4.2.0" else f"PriceRadar-v{PATCH_FROM}-macOS"
PATCH_ZIP = DIST / f"priceradar-{TAG}-patch-from-{PATCH_FROM}.zip"
FIX_ZH = {  # one line per release: what the patch fixes (installer guide, patch guide, update.sh banner)
    "4.2.1": "修复 WorkBuddy 中“无法确认是否还有采集进程在运行”",
    "4.2.2": "修复 BrowserSkill 0.5 打开京东搜索页时被拒绝（cooperation_sync_required）导致的采集失败",
    "4.2.3": "完整版，已包含 v4.2.1 与 v4.2.2 的全部修复",
}
UPGRADE_NOTE_423 = """
> **v4.2.3 完整版**：已包含 v4.2.1（Mac 文件锁，不再调用 `ps`）和 v4.2.2（BrowserSkill 0.5 协作同步，导航被拒时安全暂停）的全部修复。新装和升级都只用这一个安装包，**不需要再装任何补丁**。
>
> **已经装过旧版（v4.2.0、v4.2.1 或 v4.2.2）？** 不需要卸载，也不需要重装 Python：确认 PriceRadar 当前没有在巡检，然后按下面第 2、3 步解压新包并双击「第1步-安装.command」。安装程序会：
> - 巡检进行中时拒绝升级，不改动任何文件；
> - 把旧程序整体保存为 `~/Library/Application Support/PriceRadar/runtime-old-<时间>`（备份），新版本装好后才替换；任何一步失败都自动恢复旧版本；
> - 原样保留巡检任务、断点、报告（`artifacts/`）和收件箱里的 Excel；
> - 不动 BrowserSkill、Chrome 扩展和京东登录。
>
> 升级后在 WorkBuddy 中把 `priceradar` 技能更新为本包里的 `priceradar-workbuddy-skill-v4.2.3-macos.zip`（第 6 步）。确认新版正常后，`runtime-old-<时间>` 文件夹可以手动删除。
"""
FIX_DETAIL_ZH = {
    "4.2.1": ("修复：在 WorkBuddy 中开始巡检时报“无法确认是否还有采集进程在运行”（WorkBuddy 沙箱不允许运行 `ps`）。\n"
              "v4.2.1 改用文件锁防止两个采集同时进行，不再需要 `ps`。搜索、筛选、看板都没有改。"),
    "4.2.2": ("修复：Mac 上 BrowserSkill 0.5 打开京东搜索页时返回 “The initial task tab changed; synchronize before acting”"
              "（cooperation_sync_required），程序却继续滚动空白页，最后误报“卡位质量门禁失败”。\n"
              "v4.2.2 按 BrowserSkill 官方流程先 `cooperate wait` 再 `cooperate sync`，取得控制权后最多补发一次导航；"
              "无法确认控制权或导航结果时立即安全暂停，并如实提示是 BrowserSkill 控制问题。"
              "价格筛选（红线下 20 元）、Excel 格式、每批 5 个 SKU、看板样式都没有改。"),
}
PATCH_TOP = f"PriceRadar-v{VERSION}-macOS-补丁"
P = f"PriceRadar-v{VERSION}-macOS"
GUIDE = DIST / f"{P}安装说明.md"
DEPS = DIST / f"{P}-依赖说明.md"
SAMPLE_HTML = DIST / (f"PriceRadar-v{VERSION}-离线示例报告.html" if VERSION == "4.2.3" else f"{P}-离线示例报告.html")
SAMPLE_REPORT_XLSX = DIST / f"{P}-离线示例报告.xlsx"
SAMPLE_INPUT = DIST / f"{P}-示例-商品红线监控.xlsx"
PRECHECK = DIST / f"{P}-安装前检查.command"
ACCEPT = DIST / (f"PriceRadar-v{VERSION}-验收报告.md" if VERSION == "4.2.3" else f"{P}-移植与验收报告.md")
SUMS = DIST / f"SHA256SUMS-{TAG}.txt"
OUTPUTS = [FULL_ZIP, GUIDE, DEPS, SAMPLE_HTML, SAMPLE_REPORT_XLSX, SAMPLE_INPUT, PRECHECK] + (
    [SKILL_ZIP] if SKILL_NEW else [PATCH_ZIP])
SUM_FILES = OUTPUTS + ([] if SKILL_NEW else [SKILL_ZIP])  # patch releases list the reused skill zip read-only
ARCHES = {"macos-arm64": ("arm64", "universal2"), "macos-x86_64": ("x86_64", "universal2")}
COMMANDS = {  # top-level double-click files → runtime/tools/<script> <args>
    "第1步-安装.command": ("install.sh", ""),
    "第2步-环境检查.command": ("launch.sh", "doctor"),
    "启动BrowserSkill.command": ("launch.sh", "start-bsk"),
    "打开最新报告.command": ("launch.sh", "open-latest"),
    "打开表格收件箱.command": ("launch.sh", "open-inbox"),
    "离线演示报告.command": ("launch.sh", "demo"),
    "安装前检查.command": ("precheck.sh", ""),
}
EXEC_SUFFIX = {".command", ".sh"}


def write_lf(p: Path, text: str) -> None:
    p11.write_text(p, text, bom=False, crlf=False)


def check_wheels(base: Path) -> dict[str, list[Path]]:
    need = {x.split("==")[0].lower().replace("-", "_"): x.split("==")[1] for x in p11.LOCK}
    out: dict[str, list[Path]] = {}
    for sub, (arch, uni) in ARCHES.items():
        ws = sorted((base / sub).glob("*.whl"))
        names = {w.name.split("-")[0].lower(): w.name.split("-")[1] for w in ws}
        missing = sorted(k for k, v in need.items() if names.get(k) != v)
        if missing:
            raise SystemExit(f"{sub}: missing/wrong wheels {missing}")
        for w in ws:
            plat = w.stem.split("-")[-1]
            if plat != "any" and not ("macosx" in plat and (arch in plat or uni in plat)):
                raise SystemExit(f"{sub}: wheel for another platform: {w.name}")
        greens = {w.name.split("-")[2] for w in ws if w.name.startswith("greenlet-")}
        if greens != {"cp312", "cp313", "cp314"}:
            raise SystemExit(f"{sub}: greenlet must cover cp312/cp313/cp314, got {sorted(greens)}")
        out[sub] = ws
    return out


def zip_unix(src: Path, dest: Path, arc_root: str = "") -> None:
    """ZIP with Unix permissions (macOS Archive Utility keeps them): .command/.sh 0755, files 0644, dirs 0755."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".zip.tmp")
    stamp = time.localtime()[:6]
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for p in sorted(src.rglob("*")):
            rel = p.relative_to(src).as_posix()
            name = f"{arc_root}/{rel}" if arc_root else rel
            if p.is_dir():
                zi = zipfile.ZipInfo(name + "/", stamp)
                zi.create_system = 3
                zi.external_attr = (0o40755 << 16) | 0x10
                z.writestr(zi, b"")
            else:
                zi = zipfile.ZipInfo(name, stamp)
                zi.create_system = 3
                zi.external_attr = ((0o100755 if p.suffix in EXEC_SUFFIX else 0o100644) << 16)
                zi.compress_type = zipfile.ZIP_STORED if p.suffix == ".whl" else zipfile.ZIP_DEFLATED
                z.writestr(zi, p.read_bytes())
    os.replace(tmp, dest)


def deps_doc(wheels: dict[str, list[Path]]) -> str:
    rows = []
    for sub, ws in wheels.items():
        for w in ws:
            rows.append(f"| {sub} | `{w.name}` | {w.stat().st_size / 1e6:.1f} MB | `{p11.sha256(w)[:16]}…` |")
    return f"""# PriceRadar v{VERSION} macOS 依赖说明

## 运行环境

| 项目 | 要求 |
| --- | --- |
| macOS | 11 Big Sur 或更新（playwright 的 arm64 包与 greenlet 包要求 macOS 11+） |
| 芯片 | Apple 芯片（arm64）或 Intel（x86_64）；安装时按 **Python 解释器的架构** 自动选择对应依赖 |
| Python | 3.12（推荐，python.org universal2 安装包或 Homebrew `python@3.12`）；3.13、3.14 也可。不使用 macOS 自带的 `/usr/bin/python3` |
| 浏览器 | Google Chrome（BrowserSkill 官方支持 Chrome / Microsoft Edge，基于 Chromium 125+）；Safari 只用于查看报告 |
| BrowserSkill | 腾讯官方 CLI，安装到 `~/.local/bin/bsk`（官方 install.sh 按 `uname -m` 选择 aarch64/x86_64-apple-darwin） |

## Python 依赖（固定版本，与 Windows v4.0.0 相同）

`requirements.lock.txt`：{", ".join(p11.LOCK)}

| 目录 | 文件 | 大小 | SHA256 |
| --- | --- | --- | --- |
{chr(10).join(rows)}

说明：

- `playwright` 是平台相关的二进制包（内含 Node 驱动），arm64 与 x86_64 各一份，不能使用 Windows 的 `win_amd64` 包。
- `greenlet` 为 universal2 包，按 Python 小版本提供 cp312 / cp313 / cp314 三份。
- 其余依赖为纯 Python 包（`py3-none-any`），两种架构通用。
- 依赖文件来自 PyPI 官方源（pip download，`--only-binary=:all:`，按 macOS 平台标签下载），SHA256 见上表与 `runtime/MANIFEST.json`。

## 离线安装与联网安装

- **离线安装（默认）**：「第1步-安装.command」执行 `pip install --no-index --only-binary=:all: --find-links runtime/wheels/<架构>`，不需要联网。条件：Python 3.12～3.14、64 位、架构为 arm64 或 x86_64、macOS 11+。
- **联网安装（离线失败时，经用户输入 Y 同意）**：从 pypi.org 安装同样固定版本的依赖，约 50 MB。条件：能访问 pypi.org。
- **BrowserSkill** 不在安装包里，需联网用官方命令安装（「启动BrowserSkill.command」会在用户同意后执行）。Chrome 扩展从 Chrome 应用商店安装。
- 安装过程不使用 sudo，不修改 macOS 安全设置（Gatekeeper），不安装 Python 本身。
"""


def build(a: argparse.Namespace) -> None:
    p11.verify_closure()
    wheels = check_wheels(Path(a.wheels))
    existing = [p for p in OUTPUTS if p.exists()] + ([STAGE_PARENT] if STAGE_PARENT.exists() else [])
    if existing and not a.rebuild:
        raise SystemExit("macOS outputs already exist (use --rebuild to replace macOS v4.2 only): " + ", ".join(map(str, existing)))
    if STAGE_PARENT.exists():
        shutil.rmtree(STAGE_PARENT)

    # runtime: code (LF), data, tools
    (RT / "scripts").mkdir(parents=True)
    for stem in p11.CLOSURE:
        write_lf(RT / "scripts" / f"{stem}.py", (SRC / f"{stem}.py").read_text(encoding="utf-8"))
    write_lf(RT / "scripts" / "priceradar_tools.py", (PKG / "runtime" / "scripts" / "priceradar_tools.py").read_text(encoding="utf-8"))
    (RT / "config" / "products").mkdir(parents=True)
    shutil.copy2(ROOT / "config" / "products" / "b913a.json", RT / "config" / "products" / "b913a.json")
    (RT / "templates").mkdir()
    shutil.copy2(ROOT / "templates" / "batch_sku_input_template.xlsx", RT / "templates" / "batch_sku_input_template.xlsx")
    for sh in ("precheck.sh", "install.sh", "launch.sh"):
        write_lf(RT / "tools" / sh, (PKG / "runtime" / "tools" / sh).read_text(encoding="utf-8"))
    write_lf(RT / "requirements.lock.txt", "\n".join(p11.LOCK) + "\n")
    for sub, ws in wheels.items():
        (RT / "wheels" / sub).mkdir(parents=True)
        for w in ws:
            shutil.copy2(w, RT / "wheels" / sub / w.name)
    write_lf(RT / "VERSION", VERSION + "\n")
    write_lf(RT / "inbox" / "说明.txt", "WorkBuddy 找不到你上传的表格时，把 .xlsx 拖进这个文件夹，再告诉 WorkBuddy 文件名。\n"
                                       "开始巡检后表格会被复制到任务目录，这里的文件可以删除。\n")
    write_lf(RT / "README.md", "# PriceRadar 运行目录（macOS）\n\n这是程序本体，请不要改动其中的文件。使用方法见上一层的《安装说明.md》。\n\n"
                               "安装后实际运行的是 `~/Library/Application Support/PriceRadar/runtime` 中的副本。\n\n"
                               "- `scripts/`：程序\n- `tools/`：安装、环境检查与启动脚本\n- `wheels/`：两种芯片的离线依赖（只在安装时使用）\n"
                               "- `samples/`：示例表格、离线样本与示例看板\n- `inbox/`：放表格\n")
    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, cwd=ROOT).stdout.strip()
        dirty = bool(subprocess.run(["git", "status", "--porcelain", "--", "scripts", "packaging/macos-v4.2"],
                                    capture_output=True, text=True, cwd=ROOT).stdout.strip())
    except OSError:
        commit, dirty = "unknown", True
    write_lf(RT / "PRICERADAR_RUNTIME.json", json.dumps(
        {"name": "PriceRadar runtime", "version": VERSION, "platform": "macos", "arch": ["arm64", "x86_64"],
         "macos_min": "11.0", "python": "3.12–3.14 (64-bit)", "entry": "scripts/p10_skill_entry.py",
         "band_rule": "max(0, red_line - 20) <= card_price < red_line", "report_template": "p10_band_report v4.2 dark dashboard",
         "verified_on_mac": False, "source_commit": commit, "source_uncommitted_changes": dirty}, ensure_ascii=False, indent=2))

    # samples (same minimal redacted history as the Windows v4 package)
    p11.build_sample_excel(RT / "samples" / "示例-商品红线监控.xlsx")
    ids = p11.copy_sample_runs(RT / "samples" / "history_sample")

    # sample report: generated by the STAGED runtime with the latest p10_band_report template
    r = subprocess.run([sys.executable, str(RT / "scripts" / "priceradar_tools.py"), "demo", "--quiet"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(RT),
                       env={**os.environ, "BSK_AUTO_START": "0", "PYTHONIOENCODING": "utf-8"}, timeout=600)
    res = p11.json.loads(next((x for x in reversed(r.stdout.splitlines()) if x.startswith("PRICERADAR_TOOLS=")), "PRICERADAR_TOOLS={}")
                         .split("=", 1)[1])
    if not res.get("ok"):
        raise SystemExit(f"sample demo failed: {r.stdout[-800:]} {r.stderr[-800:]}")
    doc = Path(res["report_html"]).read_text(encoding="utf-8")
    if "PriceRadar · 京东价格监控看板</title>" not in doc or "--bg:#0B1222" not in doc or "<details open" in doc:
        raise SystemExit("sample report is not the v4.2 dark dashboard template")
    rep = RT / "samples" / "离线示例报告"
    rep.mkdir()
    for key, name in (("report_html", "batch_report.html"), ("report_xlsx", "batch_report.xlsx"), ("report_csv", "batch_candidates.csv")):
        shutil.copy2(res[key], rep / name)
    shutil.copy2(Path(res["report_html"]).with_name("evidence_all_candidates.json"), rep / "evidence_all_candidates.json")
    for d in (RT / "artifacts", RT / "logs"):
        shutil.rmtree(d, ignore_errors=True)
    for d in list(RT.rglob("__pycache__")):
        shutil.rmtree(d)

    # manifest over every runtime file that is copied to the Mac install (wheels are install-time only)
    files = {p.relative_to(RT).as_posix(): p11.sha256(p) for p in sorted(RT.rglob("*"))
             if p.is_file() and not p.relative_to(RT).as_posix().startswith("wheels/")}
    wheel_sums = {p.relative_to(RT).as_posix(): p11.sha256(p) for p in sorted((RT / "wheels").rglob("*.whl"))}
    write_lf(RT / "MANIFEST.json", json.dumps({"version": VERSION, "platform": "macos", "files": files, "wheels": wheel_sums},
                                              ensure_ascii=False, indent=2))

    # skill (zip root: SKILL.md + references/) and an unzipped copy
    sk = STAGE / "WorkBuddy技能包"
    for p in (PKG / "skill").rglob("*.md"):
        txt = p.read_text(encoding="utf-8")
        if SKILL_NEW and p.name == "SKILL.md":
            if txt.count("\n  version: 4.2.0\n") != 1:
                raise SystemExit("SKILL.md version line not found")
            txt = txt.replace("\n  version: 4.2.0\n", f"\n  version: {VERSION}\n")
        write_lf(sk / "priceradar" / p.relative_to(PKG / "skill"), txt)
    if SKILL_NEW:
        zip_unix(sk / "priceradar", sk / SKILL_ZIP_NAME)
    else:  # same skill as 4.2.0: ship those exact bytes (no re-import needed), after proving the text is unchanged
        with zipfile.ZipFile(SKILL_ZIP) as z:
            for n in z.namelist():
                if not n.endswith("/") and z.read(n) != (sk / "priceradar" / n).read_bytes():
                    raise SystemExit(f"skill text changed since 4.2.0 ({n}): bump the skill version instead")
        shutil.copy2(SKILL_ZIP, sk / SKILL_ZIP_NAME)

    # top level
    guide = (PKG / "安装说明.md").read_text(encoding="utf-8")
    if VERSION != "4.2.0":
        guide = (guide.replace("priceradar-v4.2.0-macos-full.zip", FULL_ZIP.name).replace("PriceRadar-v4.2-macOS", TOP)
                 .replace("# PriceRadar v4.2 京东价格巡检", f"# PriceRadar v{VERSION} 京东价格巡检", 1)
                 .replace("priceradar-workbuddy-skill-v4.2.0-macos.zip", SKILL_ZIP_NAME))
    if VERSION == "4.2.3":
        guide = guide.replace("\n---\n", UPGRADE_NOTE_423 + "\n---\n", 1)
    elif VERSION != "4.2.0":
        guide = guide.replace("\n---\n", f"\n> v{VERSION}：{FIX_ZH[VERSION]}。"
                                         f"已装 v{PATCH_FROM} 的 Mac 请用补丁包更新，见《补丁更新说明》"
                                         + ("；更早的版本请用本完整安装包重新安装（保留巡检记录）" if PATCH_FROM != "4.2.0" else "")
                                         + "。\n\n---\n", 1)
    write_lf(STAGE / "安装说明.md", guide)
    for name, (script, arg) in COMMANDS.items():
        write_lf(STAGE / name, "#!/bin/bash\n# PriceRadar：在「访达」中双击运行。\n"
                               'DIR="$(cd "$(dirname "$0")" && pwd -P)" || exit 1\n'
                               f'exec /bin/bash "$DIR/runtime/tools/{script}"{" " + arg if arg else ""}\n')

    hits = p11.scrub_check(STAGE, p11.scrub_tokens(ids))
    if hits:
        raise SystemExit("privacy scrub failed:\n" + "\n".join(hits[:30]))

    zip_unix(STAGE, FULL_ZIP, TOP)
    if SKILL_NEW:
        shutil.copy2(sk / SKILL_ZIP_NAME, SKILL_ZIP)
    else:
        build_patch(ids)
    shutil.copy2(STAGE / "安装说明.md", GUIDE)
    write_lf(DEPS, deps_doc(wheels))
    shutil.copy2(rep / "batch_report.html", SAMPLE_HTML)
    shutil.copy2(rep / "batch_report.xlsx", SAMPLE_REPORT_XLSX)
    shutil.copy2(RT / "samples" / "示例-商品红线监控.xlsx", SAMPLE_INPUT)
    shutil.copy2(RT / "tools" / "precheck.sh", PRECHECK)
    write_sums()
    print(json.dumps({"ok": True, "stage": str(STAGE), "full_zip": str(FULL_ZIP), "full_zip_bytes": FULL_ZIP.stat().st_size,
                      "skill_zip": str(SKILL_ZIP), "skill_zip_bytes": SKILL_ZIP.stat().st_size, "runtime_files": len(files),
                      "wheels": len(wheel_sums), "demo_summary": res.get("summary"), "source_commit": commit,
                      "uncommitted": dirty}, ensure_ascii=False, indent=2))


PATCH_GUIDE = """# PriceRadar v{to} 补丁更新说明（macOS）

适用于：已经装好 PriceRadar **v{frm}** 的 Mac。

{fix}

## 更新步骤（约 1 分钟）

1. 在 WorkBuddy 里确认 PriceRadar 当前没有在采集（没在跑就不用管）。
2. 双击 `priceradar-v{to}-macos-patch-from-{frm}.zip` 解压。
3. 双击解压出来的「更新到v{to}.command」。
   - macOS 提示“无法验证开发者”时：「系统设置 → 隐私与安全性」→ 点「仍要打开」（macOS 14 及更早：按住 Control 点按文件 →「打开」）。只放行这一个文件，不需要关闭任何安全设置。
4. 看到「更新完成：现在是 v{to}」就好了。
5. 回到 WorkBuddy，说「继续本次巡检」（或重新上传表格查询）。开始前它会再问一次京东搜索是否正常。

## 不会改动的东西

- 京东登录（在你的 Chrome 里）、BrowserSkill 和它的连接、WorkBuddy 技能（**不需要重新导入**）。
- 巡检任务、断点、报告、收件箱里的表格（都在 `~/Library/Application Support/PriceRadar/runtime/artifacts/` 等位置，原样保留）。
- Python 运行环境（不重装依赖，不联网）。

被替换的程序文件会先备份到 `~/Library/Application Support/PriceRadar/patch-backup-{frm}-<时间>/`；更新中出错会自动恢复原文件。

## 如果提示

| 提示 | 处理 |
| --- | --- |
| PriceRadar 正在巡检或有操作在进行 | 等当前 SKU 结束，或在 WorkBuddy 中让它停下，再双击 |
| 没有找到已安装的 PriceRadar | 这台 Mac 没装过，请用完整安装包 `priceradar-v{to}-macos-full.zip` 安装 |
| 已安装的程序文件被改动过 / 已安装版本不是 {frm} | 用完整安装包 `priceradar-v{to}-macos-full.zip` 双击「第1步-安装.command」重新安装（同样保留巡检记录） |
| 已经是 v{to} | 不需要再更新 |
"""


def build_patch(ids: list[str]) -> None:
    """Small PATCH_FROM → VERSION patch: only runtime files whose hash differs from the PATCH_FROM full zip's MANIFEST."""
    with zipfile.ZipFile(BASE_FULL_ZIP) as z:
        base_mf_bytes = z.read(f"{BASE_TOP}/runtime/MANIFEST.json")
    if json.loads(base_mf_bytes)["version"] != PATCH_FROM:
        raise SystemExit(f"patch base is not {PATCH_FROM}: {BASE_FULL_ZIP}")
    base = json.loads(base_mf_bytes)["files"]
    new = json.loads((RT / "MANIFEST.json").read_text(encoding="utf-8"))["files"]
    removed = sorted(set(base) - set(new))
    if removed:
        raise SystemExit(f"patch cannot remove files: {removed}")
    files = {rel: h for rel, h in new.items() if base.get(rel) != h}
    files["MANIFEST.json"] = p11.sha256(RT / "MANIFEST.json")
    base_h = {rel: base[rel] for rel in files if rel in base}
    base_h["MANIFEST.json"] = hashlib.sha256(base_mf_bytes).hexdigest()
    pst = STAGE_PARENT / PATCH_TOP
    if pst.exists():
        shutil.rmtree(pst)
    pay = pst / "payload"
    for rel in files:
        (pay / "runtime" / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(RT / rel, pay / "runtime" / rel)
    write_lf(pay / "patch_manifest.json", json.dumps({"from": PATCH_FROM, "to": VERSION, "base": base_h, "files": files},
                                                      ensure_ascii=False, indent=2))
    for name in ("apply_patch.py", "update.sh"):
        txt = (PKG / "patch" / name).read_text(encoding="utf-8")
        txt = txt.replace("@FROM@", PATCH_FROM).replace("@TO@", VERSION).replace("@FIX@", FIX_ZH[VERSION])
        if re.search(r"@(FROM|TO|FIX)@", txt):
            raise SystemExit(f"unfilled placeholder in {name}")
        write_lf(pay / name, txt)
    write_lf(pst / f"更新到v{VERSION}.command", "#!/bin/bash\n# PriceRadar 补丁：在「访达」中双击运行。\n"
                                                'DIR="$(cd "$(dirname "$0")" && pwd -P)" || exit 1\n'
                                                'exec /bin/bash "$DIR/payload/update.sh"\n')
    write_lf(pst / "更新说明.md", PATCH_GUIDE.format(to=VERSION, frm=PATCH_FROM, fix=FIX_DETAIL_ZH[VERSION]))
    hits = p11.scrub_check(pst, p11.scrub_tokens(ids))
    if hits:
        raise SystemExit("privacy scrub failed (patch):\n" + "\n".join(hits[:30]))
    zip_unix(pst, PATCH_ZIP, PATCH_TOP)
    write_lf(DIST / f"{P}-补丁更新说明.md", PATCH_GUIDE.format(to=VERSION, frm=PATCH_FROM, fix=FIX_DETAIL_ZH[VERSION]))
    print(json.dumps({"patch_zip": str(PATCH_ZIP), "patch_bytes": PATCH_ZIP.stat().st_size, "patch_files": sorted(files)},
                     ensure_ascii=False, indent=2))


def write_sums() -> None:
    files = [p for p in SUM_FILES + [ACCEPT, DIST / f"{P}-补丁更新说明.md", DIST / f"{P}-修复与验收报告.md"] if p.is_file()]
    write_lf(SUMS, "".join(f"{p11.sha256(p)}  {p.name}\n" for p in files))


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", default="4.2.0", choices=["4.2.0", "4.2.1", "4.2.2", "4.2.3"])  # read at import time (output names)
    ap.add_argument("--wheels")
    ap.add_argument("--rebuild", action="store_true")
    ap.add_argument("--sums-only", action="store_true")
    a = ap.parse_args()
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
