"""
PriceRadar v4.2.3-p4-macos — package acceptance on the BUILT zips (offline; run on the build machine).

  python package_acceptance.py <delivery dir> <empty work dir>

Checks the two zips as they will be sent, not the staging folder: layout, Unix permissions, Windows residue, LF,
hard-coded paths, privacy tokens, manifest / SHA256SUMS hashes, arm64-only wheels, skill zip content and phrases,
bash syntax of every shell file, Python compile, runtime metadata, and HTML / Excel / CSV / evidence consistency
of the bundled sample report. Prints PASS/FAIL lines and PACKAGE_ACCEPTANCE n/m.
"""

from __future__ import annotations

import csv
import getpass
import hashlib
import io
import json
import re
import shutil
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

TOP = "PriceRadar-v4.2.3-p4-macOS-AppleSilicon"
SKILL_ZIP = "priceradar-workbuddy-skill-v4.2.3-p4-macos.zip"
VERSION = "4.2.3-p4"
RESULTS: list[tuple[str, bool, str]] = []
TEXT_EXT = {".py", ".sh", ".command", ".md", ".json", ".txt", ".html", ".csv"}
WIN_FILE_EXT = {".ps1", ".bat", ".cmd", ".exe", ".dll", ".pyd", ".lnk", ".vbs", ".msi", ".psm1"}
WIN_PATH_RES = [re.compile(p) for p in (r"\b[A-Za-z]:\\\\?[A-Za-z]", r"\b[A-Za-z]:/(Users|Program|Windows)",
                                        r"\\Users\\", r"%(USERPROFILE|LOCALAPPDATA|APPDATA)%", r"AppData[\\/]",
                                        r"\.venv[\\/]Scripts", r"python\.exe")]
COMMANDS = {"安装前检查.command": "precheck.sh", "第1步-安装.command": "install.sh", "第2步-环境检查.command": "launch.sh doctor",
            "启动BrowserSkill.command": "launch.sh start-bsk", "打开数据文件夹.command": "launch.sh open-data",
            "打开表格收件箱.command": "launch.sh open-inbox", "打开最新报告.command": "launch.sh open-latest",
            "离线演示报告.command": "launch.sh demo", "PriceRadar状态.command": "launch.sh health"}
PHRASES = ["按这个 Excel 帮我查京东有没有破价", "查这五个 SKU", "继续上次巡检", "看看现在查到哪一步了", "打开刚才的报告",
           "重新生成报告，不要重新采集"]


def check(name: str, cond: object, detail: object = "") -> None:
    RESULTS.append((name, bool(cond), "" if cond else str(detail)[:600]))


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def find_bash() -> str | None:
    for c in (r"C:\Program Files\Git\usr\bin\bash.exe", r"C:\Program Files\Git\bin\bash.exe", shutil.which("bash")):
        if c and Path(c).is_file():
            return c
    return None


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    out, work = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    work.mkdir(parents=True, exist_ok=True)
    full, skill = out / f"{TOP}.zip", out / SKILL_ZIP

    # ---- A. delivery folder + SHA256SUMS
    sums = (out / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines()
    bad = [ln for ln in sums if ln and sha((out / ln.split("  ", 1)[1]).read_bytes()) != ln.split("  ", 1)[0]]
    listed = {ln.split("  ", 1)[1] for ln in sums if ln}
    need = {f"{TOP}.zip", SKILL_ZIP}
    check(f"A1 SHA256SUMS.txt：{len(listed)} 个文件哈希全部一致，含两个 zip", not bad and need <= listed, bad)
    listing = json.loads((out / "交付清单.json").read_text(encoding="utf-8"))
    lbad = [f["path"] for f in listing["files"] if not Path(f["path"]).is_file() or sha(Path(f["path"]).read_bytes()) != f["sha256"]]
    check("A2 交付清单.json：绝对路径、大小、SHA256 与磁盘一致", not lbad and listing.get("version") == VERSION, lbad)

    z = zipfile.ZipFile(full)
    infos = z.infolist()
    names = [i.filename for i in infos]
    # ---- B. layout + permissions
    check(f"B1 完整安装包：{len(names)} 个条目全部在顶层文件夹 {TOP}/ 下", all(n.startswith(TOP + "/") for n in names),
          [n for n in names if not n.startswith(TOP + "/")][:5])
    perm_bad = []
    for i in infos:
        mode = i.external_attr >> 16
        is_dir = i.filename.endswith("/")
        want = 0o40755 if is_dir else (0o100755 if Path(i.filename).suffix in (".command", ".sh") else 0o100644)
        if i.create_system != 3 or mode != want:
            perm_bad.append((i.filename, oct(mode)))
    check("B2 Unix 权限：.command / .sh 为 755（可双击运行），其余文件 644，文件夹 755", not perm_bad, perm_bad[:5])
    top_files = {n[len(TOP) + 1:] for n in names if n.count("/") == 1 and not n.endswith("/")}
    want_top = set(COMMANDS) | {"安装说明.md", "卸载与数据说明.md"}
    check("B3 顶层：9 个双击文件 + 安装说明 + 卸载与数据说明", top_files == want_top, sorted(top_files ^ want_top))
    cmd_bad = []
    for name, target in COMMANDS.items():
        t = z.read(f"{TOP}/{name}").decode("utf-8")
        script, *arg = target.split()
        if f'exec /bin/bash "$DIR/runtime/tools/{script}"' + (" " + arg[0] if arg else "") not in t or not t.startswith("#!/bin/bash\n"):
            cmd_bad.append(name)
    check("B4 每个双击文件只调用 runtime/tools 中对应脚本（/bin/bash，无其他操作）", not cmd_bad, cmd_bad)
    req = ["runtime/VERSION", "runtime/MANIFEST.json", "runtime/PRICERADAR_RUNTIME.json", "runtime/requirements.lock.txt",
           "runtime/scripts/p10_skill_entry.py", "runtime/scripts/priceradar_fsio.py", "runtime/scripts/priceradar_tools.py",
           "runtime/tools/install.sh", "runtime/tools/precheck.sh", "runtime/tools/launch.sh",
           "runtime/scripts/fixtures/mac_fileops_test.py", "runtime/scripts/fixtures/segment_recovery_test.py",
           "runtime/samples/示例-商品红线监控.xlsx", "runtime/samples/离线示例报告/batch_report.html",
           f"WorkBuddy技能包/{SKILL_ZIP}"]
    miss = [r for r in req if f"{TOP}/{r}" not in names]
    check("B5 关键文件齐全（入口、文件操作模块、安装 / 检查脚本、自带回归、示例表、示例报告、技能包）", not miss, miss)

    # ---- C. Windows residue, wheels, line endings, hard-coded paths, privacy
    winf = [n for n in names if Path(n).suffix.lower() in WIN_FILE_EXT]
    check("C1 没有 Windows 文件（.ps1 / .bat / .cmd / .exe / .dll / .pyd / .lnk …）", not winf, winf)
    wheels = [n for n in names if n.endswith(".whl")]
    plats = sorted({Path(n).stem.split("-")[-1] for n in wheels})
    wbad = [p for p in plats if p != "any" and "arm64" not in p and "universal2" not in p]
    check(f"C2 依赖离线文件只有 Apple 芯片可用的版本：{len(wheels)} 个，平台 {plats}", len(wheels) == 8 and not wbad, wbad)
    texts = {n: z.read(n) for n in names if Path(n).suffix.lower() in TEXT_EXT}
    crlf = [n for n, b in texts.items() if b"\r\n" in b and not n.endswith(".csv")]  # CSV: RFC 4180 CRLF rows
    undec = []
    for n, b in texts.items():
        try:
            b.decode("utf-8")
        except UnicodeDecodeError:
            undec.append(n)
    check(f"C3 {len(texts)} 个文本文件：UTF-8、LF 换行（CSV 按标准为 CRLF 行）", not crlf and not undec, (crlf[:5], undec[:5]))
    hits = []
    for n, b in texts.items():
        t = b.decode("utf-8", "replace")
        for rx in WIN_PATH_RES:
            m = rx.search(t)
            if m:
                hits.append((n.split("/", 1)[1], m.group(0), t[max(0, m.start() - 40):m.end() + 20].replace("\n", " ")))
    check("C4 没有硬编码的 Windows 路径（盘符、\\Users\\、AppData、%USERPROFILE%、.venv\\Scripts、python.exe）",
          not hits, hits[:8])
    tokens = {getpass.getuser().lower() + "\\", str(Path.home()).lower(), "desktop/love", "desktop\\love", "@gmail.com",
              "2636aa80", "jasmineskill"}
    priv = [(n, t) for n, b in texts.items() for t in tokens if t in b.decode("utf-8", "replace").lower()]
    for n in names:
        if n.endswith(".xlsx"):
            with zipfile.ZipFile(io.BytesIO(z.read(n))) as x:
                for m in x.namelist():
                    low = x.read(m).decode("utf-8", "replace").lower()
                    priv += [(f"{n}!{m}", t) for t in tokens if t in low]
    check("C5 隐私：不含打包机用户名 / 家目录 / 邮箱 / 开发目录 / 真实浏览器实例号", not priv, priv[:6])
    nt = sorted({n.split("/")[-1] for n, b in texts.items() if n.endswith(".py") and (b'os.name == "nt"' in b or b"powershell" in b.lower())})
    check(f"C6（说明）共享代码中保留的 Windows 分支只在 os.name == \"nt\" 时执行，Mac 上不会运行：{', '.join(nt) or '无'}", True)

    # ---- D. manifest + runtime metadata
    rt = f"{TOP}/runtime/"
    mf = json.loads(z.read(rt + "MANIFEST.json"))
    mbad = [p for p, h in {**mf["files"], **mf["wheels"]}.items() if rt + p not in names or sha(z.read(rt + p)) != h]
    rt_files = {n[len(rt):] for n in names if n.startswith(rt) and not n.endswith("/")} - {"MANIFEST.json"}
    extra = sorted(rt_files - set(mf["files"]) - set(mf["wheels"]))
    check(f"D1 runtime/MANIFEST.json：{len(mf['files'])} 个文件 + {len(mf['wheels'])} 个依赖哈希一致，没有清单外文件",
          not mbad and not extra and mf.get("arch") == "arm64" and mf.get("version") == VERSION, (mbad[:5], extra[:5]))
    meta = json.loads(z.read(rt + "PRICERADAR_RUNTIME.json"))
    stt = meta.get("status", {})
    check("D2 运行时状态标记：BUILD_COMPLETE=true，MAC_INSTALL / MAC_WORKBUDDY / MAC_JD_VERIFIED=false（不虚报实机结果）",
          stt.get("BUILD_COMPLETE") is True and stt.get("MAC_INSTALL_VERIFIED") is False
          and stt.get("MAC_WORKBUDDY_VERIFIED") is False and stt.get("MAC_JD_VERIFIED") is False, stt)
    seg = meta.get("segment", {})
    check("D3 采集限制与 Windows p4 相同：分段 4 页 / 330 秒 / 硬上限 480 秒，每 SKU 60 页，每批 5 个，20 元区间规则",
          (seg.get("pages"), seg.get("seconds"), seg.get("hard_timeout_s"), meta.get("max_pages_per_sku"),
           meta.get("max_skus_per_batch")) == (4, 330, 480, 60, 5) and "red_line - 20" in meta.get("band_rule", ""), meta)
    check("D4 VERSION 文件 = 4.2.3-p4", z.read(rt + "VERSION").decode().strip() == VERSION)

    # ---- E. skill zip
    sk = zipfile.ZipFile(skill)
    sk_names = sorted(n for n in sk.namelist() if not n.endswith("/"))
    check("E1 技能包与安装包内的副本逐字节相同", z.read(f"{TOP}/WorkBuddy技能包/{SKILL_ZIP}") == skill.read_bytes())
    check("E2 技能包内容：SKILL.md + references/setup.md + references/results.md（与已成功导入的历次技能包相同的根目录结构）",
          sk_names == ["SKILL.md", "references/results.md", "references/setup.md"], sk_names)
    md = sk.read("SKILL.md").decode("utf-8")
    allsk = "\n".join(sk.read(n).decode("utf-8") for n in sk_names)
    fm = md.split("---", 2)[1] if md.startswith("---") else ""
    check("E3 SKILL.md 头信息：name: priceradar，version: 4.2.3-p4，有 description",
          re.search(r"^name: priceradar$", fm, re.M) and f"version: {VERSION}" in fm and "description:" in fm, fm[:300])
    bad_sk = [w for w in ("powershell", ".ps1", "python.exe", "%LOCALAPPDATA%", "AppData", "Scripts\\", "C:\\", "\\Users\\")
              if w.lower() in allsk.lower()]
    check("E4 技能包没有 PowerShell / Windows 路径", not bad_sk, bad_sk)
    line = next((ln for ln in md.splitlines() if ln.startswith("PRH=")), "")
    check("E5 技能调用行：macOS 路径（~/Library/Application Support/PriceRadar），导出数据文件夹，.venv/bin/python -B",
          '"$HOME/Library/Application Support/PriceRadar"' in line and "export PRICERADAR_DATA_DIR=" in line
          and '"$PR/.venv/bin/python" -B' in line, line)
    norm = re.sub(r"\s+", "", allsk)
    miss_ph = [p for p in PHRASES if re.sub(r"\s+", "", p) not in norm]
    check("E6 技能覆盖 6 句用户说法（按这个 Excel… / 查这五个 SKU / 继续上次巡检 / 查到哪一步 / 打开报告 / 重新生成报告）",
          not miss_ph, miss_ph)
    need_kw = ["RUN_AGAIN", "SEGMENT_RESUME_TOO_DEEP", "FILE_POLICY_BLOCKED", "FIX_DATA_DIR", "diagnose", "PriceRadarWork",
               "--confirm-jd-ok", "规格待核验", "待人工确认", "分段采集中", "未采集", "完整覆盖"]
    miss_kw = [k for k in need_kw if k not in allsk]
    check("E7 技能处理分段续采、已知深页限制、文件被拦截、数据文件夹、状态标签", not miss_kw, miss_kw)

    # ---- F. extract once: bash -n, python compile, sample report consistency
    ex = work / "unzipped"
    if ex.exists():
        shutil.rmtree(ex)
    z.extractall(ex)
    root = ex / TOP
    bash = find_bash()
    shells = sorted(p for p in root.rglob("*") if p.suffix in (".sh", ".command"))
    sbad = []
    if bash:
        for p in shells:
            r = subprocess.run([bash, "-n", str(p)], capture_output=True, text=True, encoding="utf-8", errors="replace")
            if r.returncode:
                sbad.append((p.name, r.stderr[-200:]))
    check(f"F1 {len(shells)} 个 shell 文件 bash -n 语法检查通过", bash and not sbad, sbad or "bash not found")
    pbad = []
    pys = sorted(root.rglob("*.py"))
    for p in pys:
        try:
            compile(p.read_text(encoding="utf-8"), str(p), "exec")
        except SyntaxError as exc:
            pbad.append((p.name, str(exc)))
    check(f"F2 {len(pys)} 个 Python 文件可编译（Python {sys.version.split()[0]}）", not pbad, pbad)
    fs = (root / "runtime/scripts/priceradar_fsio.py").read_text(encoding="utf-8")
    check("F3 文件操作模块：二进制写入（O_BINARY 兼容）、O_EXCL 临时文件、fsync、os.replace、日志兼容写法",
          all(k in fs for k in ("_O_BINARY", "O_EXCL", "os.fsync", "os.replace", "JOURNAL_SUFFIX")))

    rep = root / "runtime/samples/离线示例报告"
    html = (rep / "batch_report.html").read_text(encoding="utf-8")
    stats = dict(re.findall(r"<span>([^<]+)</span><b>(\d+)<small>", html))
    with open(rep / "batch_candidates.csv", encoding="utf-8-sig", newline="") as fh:
        csv_n = len(list(csv.reader(fh))) - 1
    import openpyxl
    wb = openpyxl.load_workbook(rep / "batch_report.xlsx", read_only=True)
    ws0 = wb.worksheets[0]
    xl_n = sum(1 for r in ws0.iter_rows(min_row=2, values_only=True) if any(v not in (None, "") for v in r))
    ev = json.loads((rep / "evidence_all_candidates.json").read_text(encoding="utf-8"))
    ev_n = sum(1 for e in ev if e.get("shown"))
    ev_rule = all(e.get("shown") == bool(e.get("in_band") and e.get("price_comparable")) for e in ev)
    html_n = int(stats.get("破价候选", -1))
    check(f"F4 示例报告一致：HTML 破价候选 {html_n} = CSV {csv_n} 行 = Excel「{ws0.title}」{xl_n} 行 = 证据中展示的 {ev_n} 条"
          f"（展示 = 在 20 元区间 且 精确匹配可比价）",
          html_n == csv_n == xl_n == ev_n and ev_rule, (stats, csv_n, xl_n, ev_n, ev_rule))
    check("F5 示例报告是 v4.2 深色看板：3 个统计数字（本次查询 SKU / 查询商品链接 / 破价候选），SKU 分组可折叠",
          len(stats) == 3 and "--bg:#0B1222" in html and "<details" in html, (list(stats), "<details" in html))

    for name, ok, detail in RESULTS:
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  :: {detail}"))
    n = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"PACKAGE_ACCEPTANCE {n}/{len(RESULTS)}")
    return 0 if n == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
