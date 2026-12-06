"""
macOS v4.2.3-p4 offline test: PriceRadar file operations under a SIMULATED WorkBuddy file broker, plus the whole p4
job flow (segments, kill, adoption) on top of it. No browser, no BrowserSkill, no JD; everything runs in temporary
folders.

  python scripts/fixtures/mac_fileops_test.py
  env PR_SCRIPTS_DIR      runtime under test (default: the scripts folder above this file)
  env PR_P4_SCRIPTS_DIR   optional: the UNPATCHED v4.2.3-p4 scripts, to reproduce the v4.2.3 Mac errors first

The broker is simulated by replacing os.mkdir / os.replace / os.rename / os.open inside this process with versions
that refuse exactly like the field messages ("Brokered host rename overwrite refused by file policy: prompt", …).
What this proves: PriceRadar's own reaction to such refusals. What it cannot prove: what WorkBuddy really refuses on
the Mac — that is `PR diagnose` on the Mac.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import hashlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SCRIPTS = Path(os.environ.get("PR_SCRIPTS_DIR") or HERE.parent)
os.environ["PR_SCRIPTS_DIR"] = str(SCRIPTS)
os.environ.pop("PRICERADAR_DATA_DIR", None)  # flows below use their own temporary runtimes
sys.path.insert(0, str(SCRIPTS))


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


seg = _load("t_mac_seg", HERE / "segment_recovery_test.py")  # its Env / make_job / drive, on the SAME modules
se, p5p, p5f, rec = seg.se, seg.p5p, seg.p5f, seg.rec
fsio = sys.modules["priceradar_fsio"]
RESULTS: list[tuple[str, bool, str]] = []
MSG = {
    "overwrite": "Brokered host rename overwrite refused by file policy: prompt",
    "source": "Brokered host rename source refused by file policy: prompt",
    "mkdir": "EEXIST: Brokered host mkdir refused by file policy: prompt",
    "write": "Brokered host overwrite refused by file policy: prompt",
}


def check(name: str, cond: Any, detail: Any = "") -> None:
    RESULTS.append((name, bool(cond), "" if cond else str(detail)[:700]))


class Broker:
    """Refuses like WorkBuddy's host-file broker. Each switch is one refusal kind seen (or plausible) on the Mac."""

    def __init__(self, *, mkdir_existing: str | None = None, rename_overwrite: bool = False, rename_any: bool = False,
                 overwrite: bool = False):
        self.mkdir_existing, self.rename_overwrite, self.rename_any, self.overwrite = (
            mkdir_existing, rename_overwrite, rename_any, overwrite)
        self.stats: Counter = Counter()

    def __enter__(self) -> "Broker":
        self.saved = (os.mkdir, os.replace, os.rename, os.open)
        r_mkdir, r_replace, r_rename, r_open = self.saved

        def mkdir(path, mode=0o777, *a, **k):
            if os.path.lexists(path):
                self.stats["mkdir_on_existing"] += 1
                if self.mkdir_existing == "refuse":
                    raise PermissionError(errno.EPERM, MSG["mkdir"], str(path))
            elif self.mkdir_existing == "phantom" and Path(path).name == "logs":
                # broker says "exists" for a folder this process cannot see (the v4.2.3 field symptom)
                self.stats["phantom"] += 1
                raise PermissionError(errno.EPERM, MSG["mkdir"], str(path))
            return r_mkdir(path, mode, *a, **k)

        def _ren(real, src, dst, *a, **k):
            if self.rename_any:
                self.stats["rename_refused"] += 1
                raise PermissionError(errno.EPERM, MSG["source"], str(src))
            if self.rename_overwrite and os.path.exists(dst):
                self.stats["rename_refused"] += 1
                raise PermissionError(errno.EPERM, MSG["overwrite"], str(dst))
            return real(src, dst, *a, **k)

        def open_(path, flags, mode=0o777, *a, **k):
            if self.overwrite and flags & os.O_TRUNC and os.path.exists(path):
                self.stats["overwrite_refused"] += 1
                raise PermissionError(errno.EPERM, MSG["write"], str(path))
            return r_open(path, flags, mode, *a, **k)

        os.mkdir = mkdir
        os.replace = lambda s, d, *a, **k: _ren(r_replace, s, d, *a, **k)
        os.rename = lambda s, d, *a, **k: _ren(r_rename, s, d, *a, **k)
        os.open = open_
        return self

    def __exit__(self, *exc: Any) -> None:
        os.mkdir, os.replace, os.rename, os.open = self.saved


@contextlib.contextmanager
def fs_state(fallback: bool | None):
    saved = (fsio.ALLOW_JOURNAL_FALLBACK, dict(fsio._STATE), list(fsio._STATE["events"]))
    fsio.ALLOW_JOURNAL_FALLBACK = fallback
    fsio._STATE.update(mode="atomic", rename_refused=False, events=[])
    try:
        yield
    finally:
        fsio.ALLOW_JOURNAL_FALLBACK = saved[0]
        fsio._STATE.clear()
        fsio._STATE.update(saved[1])
        fsio._STATE["events"] = saved[2]


def tmp_left(d: Path) -> list[str]:
    return sorted(p.name for p in d.rglob("*.tmp"))


# ---------------------------------------------------------------- A. fsio units


def case_units(td: Path) -> None:
    d = td / "u"
    calls = Counter()
    real = os.mkdir

    def counting(path, *a, **k):
        calls["existing" if os.path.lexists(path) else "new"] += 1
        return real(path, *a, **k)
    os.mkdir = counting
    try:
        for _ in range(50):
            fsio.ensure_dir(d / "jobs" / "batch01" / "logs")
    finally:
        os.mkdir = real
    check("A1 目录幂等：同一 logs 目录 ensure_dir 50 次，只在第一次真正创建，之后不再发出 mkdir（不会再触发代理）",
          calls["existing"] == 0 and calls["new"] == 4 and (d / "jobs" / "batch01" / "logs").is_dir(), calls)

    try:
        fsio.make_new_dir(d / "jobs")
        a2 = False
    except FileExistsError:
        a2 = True
    with Broker(mkdir_existing="refuse"):
        try:
            fsio.make_new_dir(d / "jobs")
            a2b = False
        except FileExistsError:
            a2b = True
        a2c = fsio.ensure_dir(d / "jobs").is_dir()
    check("A2 新建目录遇到已存在：无论系统报 FileExistsError 还是代理报 PermissionError(EEXIST)，都按「已存在」处理（唯一目录名循环才能前进）",
          a2 and a2b and a2c, (a2, a2b, a2c))

    (d / "afile").write_text("x", encoding="utf-8")
    try:
        fsio.ensure_dir(d / "afile")
        a3 = False
    except FileExistsError:
        a3 = True
    link_ok = None
    try:
        os.symlink(str(d / "jobs"), str(d / "link"), target_is_directory=True)
        try:
            fsio.ensure_dir(d / "link")
            link_ok = False
        except NotADirectoryError:
            link_ok = True
    except (OSError, NotImplementedError):
        link_ok = "skipped (no symlink privilege on this OS)"
    check("A3 同名文件挡路 → 报错；符号链接目录 → 拒绝写入（不跟随链接写到别处）", a3 and link_ok in (True, "skipped (no symlink privilege on this OS)"),
          (a3, link_ok))

    with Broker(mkdir_existing="phantom"):
        try:
            fsio.ensure_dir(d / "b2" / "logs")
            a4 = None
        except fsio.FilePolicyRefused as exc:
            a4 = exc
    check("A4 代理对「看不见的目录」报 EEXIST（v4.2.3 现场症状）：不假装成功，报 FilePolicyRefused 并带原始信息",
          a4 is not None and "Brokered host" in a4.raw and not (d / "b2" / "logs").exists(), a4)

    ck, gate = d / "batch_checkpoint.json", d / "access_gate.json"
    for i in range(200):
        fsio.atomic_write_text(ck if i % 2 else gate, json.dumps({"i": i}))
    check("A5 断点 / 访问状态交替写 200 次：内容为最后一次、无残留临时文件、写入方式 atomic",
          json.loads(ck.read_text())["i"] == 199 and json.loads(gate.read_text())["i"] == 198 and not tmp_left(d)
          and fsio.mode() == "atomic", (tmp_left(d), fsio.mode()))

    # A6 concurrent writers + reader: never a torn read
    f = d / "shared.json"
    fsio.atomic_write_text(f, json.dumps({"w": "init", "n": -1, "pad": "x" * 4000}))
    writer = ("import sys, json; sys.path.insert(0, sys.argv[1]); import priceradar_fsio as f\n"
              "for n in range(120): f.atomic_write_text(sys.argv[2], json.dumps({'w': sys.argv[3], 'n': n, 'pad': 'x' * 4000}))\n")
    reader = ("import sys, json, time\nbad = ok = 0\nend = time.time() + 60\n"
              "while time.time() < end and ok < 400:\n"
              "    try:\n        json.loads(open(sys.argv[1], encoding='utf-8').read()); ok += 1\n"
              "    except ValueError:\n        bad += 1\n    except OSError:\n        pass\n"
              "print(ok, bad)\n")
    procs = [subprocess.Popen([sys.executable, "-B", "-c", writer, str(SCRIPTS), str(f), w]) for w in ("A", "B")]
    rd = subprocess.run([sys.executable, "-B", "-c", reader, str(f)], capture_output=True, text=True, timeout=120)
    codes = [p.wait(timeout=120) for p in procs]
    ok_n, bad_n = (int(x) for x in rd.stdout.split())
    final = json.loads(f.read_text(encoding="utf-8"))
    check("A6 两个进程同时各写 120 次、第三个进程并发读：读到的永远是完整 JSON（0 次半截内容），最后内容来自其中一次完整写入",
          codes == [0, 0] and bad_n == 0 and ok_n > 0 and final["n"] == 119 and not tmp_left(d), (codes, ok_n, bad_n, final.get("n")))

    with fs_state(True), Broker(rename_overwrite=True) as b:
        fsio.atomic_write_text(ck, json.dumps({"v": "old"}))
        for i in range(5):
            fsio.atomic_write_text(ck, json.dumps({"v": i}))
        a7 = (json.loads(ck.read_text())["v"] == 4 and fsio.mode() == "journal_fallback" and (d / (ck.name + ".journal")).exists()
              and b.stats["rename_refused"] == (10 if os.name == "nt" else 1) and not tmp_left(d))
        stats7 = dict(b.stats)
    check("A7 代理拒绝「改名覆盖」（现场报错原文）：自动改用日志写法，内容正确；只试一次改名（之后不再触发拒绝）、无残留临时文件",
          a7, (stats7, fsio._STATE))

    j = d / (ck.name + ".journal")
    j.write_text(json.dumps({"v": "new"}), encoding="utf-8")
    ck.write_text('{"v": "ne', encoding="utf-8")  # crash in the middle of the in-place rewrite
    os.utime(j, (os.path.getmtime(ck) + 1, os.path.getmtime(ck) + 1))
    torn = fsio.read_json(ck)
    ck.write_text(json.dumps({"v": "old"}), encoding="utf-8")  # crash after the journal, before the file
    before_file = fsio.read_json(ck)
    check("A8 日志写法下崩溃：文件写到一半 → 读到日志里的新内容；日志写完但文件未写 → 读到旧内容（永不读到半截状态）",
          torn == {"v": "new"} and before_file == {"v": "old"}, (torn, before_file))

    raw = ck.read_bytes()
    with fs_state(True), Broker(rename_overwrite=True, overwrite=True):
        try:
            fsio.atomic_write_text(ck, json.dumps({"v": "x"}))
            a9 = None
        except fsio.FilePolicyRefused as exc:
            a9 = exc
    check("A9 代理连原地改写也拒绝：报 FilePolicyRefused（操作、路径、原始信息），原文件逐字节不变",
          a9 is not None and ck.read_bytes() == raw and a9.as_result()["path"] and "Brokered host" in a9.raw, a9)

    with fs_state(None), Broker(rename_overwrite=True):
        os.environ[fsio.FALLBACK_ENV] = "0"
        try:
            fsio.atomic_write_text(ck, json.dumps({"v": "y"}))
            a10 = None
        except fsio.FilePolicyRefused as exc:
            a10 = exc
        finally:
            os.environ.pop(fsio.FALLBACK_ENV, None)
    check("A10 关闭兼容写法时：改名被拒直接报 FilePolicyRefused，原文件不变、临时文件已清理",
          a10 is not None and a10.op == "rename-overwrite" and ck.read_bytes() == raw and not tmp_left(d), a10)

    lk = d / "collect.lock"
    fsio.create_exclusive(lk, "first")
    try:
        fsio.create_exclusive(lk, "second")
        a11 = False
    except FileExistsError:
        a11 = True
    check("A11 采集锁独占创建：第二次创建失败（FileExistsError），第一次的内容不被覆盖", a11 and lk.read_text() == "first", lk.read_text())


# ---------------------------------------------------------------- B. reproduce the v4.2.3 field errors with the p4 code


def case_reproduce(td: Path) -> None:
    p4 = os.environ.get("PR_P4_SCRIPTS_DIR")
    if not p4:
        check("B0 复现旧版现场错误（需要未修改的 p4 程序，PR_P4_SCRIPTS_DIR 未设置，跳过）", True)
        return
    old = _load("t_old_p5p", Path(p4) / "p5p_fast_price_batch.py")
    f = td / "batch_checkpoint.json"
    f.write_text("{}", encoding="utf-8")
    with Broker(rename_overwrite=True):
        try:
            old.write_json(f, {"x": 1})
            err = None
        except PermissionError as exc:
            err = exc
    check("B1 未修改的 p4（Windows 主线写法）在代理拒绝改名覆盖时报 PermissionError，原文与 Mac 现场一致：" + MSG["overwrite"],
          err is not None and MSG["overwrite"] in str(err), err)
    bd = td / "batches" / "batch01"
    (bd / "skus").mkdir(parents=True)
    with Broker(mkdir_existing="phantom"):
        try:
            old.run_batch(bd, [], collector=None, label="x", checkpoint={"skus": []})
            err2 = None
        except PermissionError as exc:
            err2 = exc
    check("B2 未修改的 p4 在代理对 logs 报 EEXIST 时崩溃（PermissionError: EEXIST … logs，与 Mac 现场一致）",
          err2 is not None and "EEXIST" in str(err2) and "logs" in str(err2), err2)
    with fs_state(None), Broker(mkdir_existing="phantom"):
        try:
            p5p.run_batch(bd, [], collector=None, label="x", checkpoint={"skus": []})
            err3 = None
        except fsio.FilePolicyRefused as exc:
            err3 = exc
    check("B3 Mac p4 同一情况：不崩溃成未知异常，而是 FilePolicyRefused（入口转为 FILE_POLICY_BLOCKED 安全停止）",
          err3 is not None and err3.op == "mkdir", err3)


# ---------------------------------------------------------------- C. the whole p4 flow under the broker


def flow_ok(env: Any, jd: Path, outs: list[dict[str, Any]]) -> tuple[bool, Any]:
    ck = seg.ck_of(jd)
    done = all(e["status"] == p5p.ST_COMPLETE and e["pages_confirmed"] == seg.TOTAL[e["sku"]]
               and e["screen"]["unique_products"] == seg.TOTAL[e["sku"]] * seg.IDS_PER_PAGE for e in ck["skus"])
    mids = all(o["next_step"] == "RUN_AGAIN" for o in outs[:-1]) and outs[-1]["next_step"] in ("REPORT_DONE", "REPORT_AND_OFFER_NEXT_BATCH")
    return done and mids and env.max_active == 1 and se.gate_open(), [(e["sku"], e["status"], e.get("pages_confirmed")) for e in ck["skus"]]


def report_consistent(jd: Path, summary: dict[str, Any]) -> tuple[bool, Any]:
    bd = jd / "batches" / "batch01"
    latest = json.loads((bd / "latest_report.json").read_text(encoding="utf-8"))
    html = Path(latest["html"]).read_text(encoding="utf-8")
    with open(latest["csv"], encoding="utf-8-sig") as fh:
        csv_rows = max(0, len([ln for ln in fh.read().splitlines() if ln.strip()]) - 1)
    m = re.search(r"破价候选</span><b>(\d+)<small>", html)
    html_n = int(m.group(1)) if m else -1
    ok = Path(latest["xlsx"]).is_file() and csv_rows == html_n == int(summary.get("candidates_band", -2))
    return ok, (csv_rows, html_n, summary.get("candidates_band"))


def case_flow(td: Path) -> None:
    # C1: every mkdir on an existing folder is refused by the broker → the whole flow must never issue one
    env = seg.Env(td / "c1")
    try:
        jd = seg.make_job(env, from_real=False)
        with fs_state(None), Broker(mkdir_existing="refuse") as b:
            outs = seg.drive(env, jd.name)
            ok, detail = flow_ok(env, jd, outs)
            n_mk = b.stats["mkdir_on_existing"]
        check("C1 5 个 SKU 分段采集全流程（14 次 PR run）中，对已存在目录的 mkdir 次数为 0（代理拒绝也不受影响），全部 COMPLETE",
              ok and n_mk == 0, (detail, n_mk))
    finally:
        env.close()

    # C2: rename-overwrite refused (the field error) → journal writes; the result must be identical to normal
    env = seg.Env(td / "c2")
    writes: Counter = Counter()
    real_w = fsio.atomic_write_bytes

    def counting(path, data):
        writes[Path(path).name] += 1
        return real_w(path, data)
    try:
        jd = seg.make_job(env, from_real=False)
        fsio.atomic_write_bytes = counting
        with fs_state(True), Broker(rename_overwrite=True) as b:
            outs = seg.drive(env, jd.name)
            ok, detail = flow_ok(env, jd, outs)
            mode = fsio.mode()
            refused = b.stats["rename_refused"]
        summ = se.cmd_report(argparse.Namespace(job=jd.name)).get("summary") or {}
        rc_ok, rc_detail = report_consistent(jd, summ)
        check("C2 代理拒绝「改名覆盖」时全流程仍完成：5 个 SKU COMPLETE、页面连续、商品不重复、访问状态 OPEN（兼容写法 journal_fallback）",
              ok and mode == "journal_fallback" and refused >= 1, (detail, mode, refused))
        n_runs = len(outs)  # each PR run saves the checkpoint and the gate at least once
        check(f"C3 断点与访问状态被反复保存（{n_runs} 次 PR run）：batch_checkpoint.json {writes['batch_checkpoint.json']} 次、"
              f"access_gate.json {writes['access_gate.json']} 次，全部成功，最终状态一致",
              writes["batch_checkpoint.json"] >= n_runs and writes["access_gate.json"] >= n_runs and json.loads(
                  (env.jobs / "access_gate.json").read_text(encoding="utf-8"))["state"] == "OPEN", dict(writes))
        check("C4 报告：HTML 顶部候选数 = CSV 行数 = 汇总 candidates_band，Excel 存在", rc_ok, rc_detail)
    finally:
        fsio.atomic_write_bytes = real_w
        env.close()

    # C5: kill mid-segment, then every rename refused: adoption must roll back and stop safely (FILE_POLICY_BLOCKED)
    env = seg.Env(td / "c5")
    try:
        jd = seg.make_job(env, from_real=False)
        env.kill["B913A1S"] = 3
        try:
            env.run(jd.name)
        except seg.Killed:
            pass
        env.report(jd.name)
        bd = jd / "batches" / "batch01"
        ck_file = bd / "batch_checkpoint.json"
        ck_before = ck_file.read_bytes()
        out_buf = io.StringIO()
        old_entry = se.cmd_resume
        with fs_state(True), Broker(rename_any=True), contextlib.redirect_stdout(out_buf):
            code = se.main(["resume", "--job", jd.name, "--confirm-jd-ok"])
        res = json.loads(next(ln for ln in out_buf.getvalue().splitlines() if ln.startswith("PRICERADAR_RESULT="))[18:])
        lock_still = any((d / "collect.lock").exists() for d in env.runs.iterdir())
        ck_same = ck_file.read_bytes() == ck_before  # the file itself (a .journal sidecar may now sit beside it)
        check("C5 中断后恢复时代理拒绝所有改名：接管失败自动回滚（断点逐字节不变、遗留锁仍在），结果为 FILE_POLICY_BLOCKED 安全停止，没有采集",
              res.get("next_step") == "FILE_POLICY_BLOCKED" and code == se.EXIT_HUMAN and lock_still and ck_same
              and len(env.calls) == 1, (res.get("next_step"), code, lock_still, ck_same, len(env.calls), res.get("message")))
        out = env.resume(jd.name)
        outs = seg.drive(env, jd.name)
        e = seg.entry_of(jd, "B913A1S")
        check("C6 平台恢复正常后再次恢复：接管已确认的 2 页，从第 3 页续采到 COMPLETE（7 页、35 个商品，不重复）",
              out["adopted_interrupted"][0]["next_page"] == 3 and e["status"] == p5p.ST_COMPLETE
              and e["screen"]["unique_products"] == 35, (out.get("adopted_interrupted"), e.get("status")))
        assert old_entry is se.cmd_resume
    finally:
        env.close()


# ---------------------------------------------------------------- D/E. locks, data folder, entry mapping


def run_main(argv: list[str], env_data: str | None, platform: str | None = None) -> tuple[int, dict[str, Any]]:
    buf = io.StringIO()
    saved_env, saved_plat = os.environ.get(fsio.DATA_ENV), sys.platform
    if env_data is None:
        os.environ.pop(fsio.DATA_ENV, None)
    else:
        os.environ[fsio.DATA_ENV] = env_data
    if platform:
        sys.platform = platform
    try:
        with contextlib.redirect_stdout(buf):
            code = se.main(argv)
    finally:
        sys.platform = saved_plat
        if saved_env is None:
            os.environ.pop(fsio.DATA_ENV, None)
        else:
            os.environ[fsio.DATA_ENV] = saved_env
    line = next(ln for ln in buf.getvalue().splitlines() if ln.startswith("PRICERADAR_RESULT="))
    return code, json.loads(line[len("PRICERADAR_RESULT="):])


def case_entry(td: Path) -> None:
    env = seg.Env(td / "e")
    try:
        code, res = run_main(["status"], None, "darwin")
        check("E1 macOS 上没有数据文件夹（PRICERADAR_DATA_DIR）时：任何巡检命令先拒绝（FIX_DATA_DIR），不写任何文件",
              res.get("next_step") == "FIX_DATA_DIR" and code == se.EXIT_HUMAN, res)
        nd = td / "nodata"
        nd.mkdir()
        code, res = run_main(["status"], str(nd), "darwin")
        check("E2 数据文件夹缺少安装程序的标记：拒绝（避免写进用户的其他文件夹）", res.get("next_step") == "FIX_DATA_DIR"
              and "标记" in res.get("message", ""), res)
        (nd / fsio.MARKER).write_text("{}", encoding="utf-8")
        code, res = run_main(["status"], str(nd), "darwin")
        check("E3 正确的数据文件夹：status 正常，结果里带写入方式", res.get("ok") and res["file_io"]["write_mode"] == "atomic", res)
        code, res = run_main(["version"], None, "darwin")
        check("E4 version 不需要数据文件夹也能回答（版本、分段 4 页 / 330 秒 / 硬上限 480 秒、每 SKU 60 页、每批 5 个）",
              res.get("ok") and res["segment"] == {"pages": 4, "seconds": 330, "hard_timeout_s": 480}
              and res["max_pages_per_sku"] == 60 and res["max_skus_per_batch"] == 5, res)

        saved = se.cmd_status
        se.cmd_status = lambda a: (_ for _ in ()).throw(fsio.FilePolicyRefused("rename-overwrite", "/x/batch_checkpoint.json",
                                                                               PermissionError(1, MSG["overwrite"])))
        try:
            code, res = run_main(["status"], None)
        finally:
            se.cmd_status = saved
        check("E5 任何被拒绝的文件操作 → next_step FILE_POLICY_BLOCKED（附操作、路径、原始信息），退出码 3，不当作程序异常",
              res.get("next_step") == "FILE_POLICY_BLOCKED" and code == se.EXIT_HUMAN and MSG["overwrite"] in res.get("raw_error", ""), res)

        # run lock: held → busy; another lock error → "cannot confirm"; both refuse
        with se.run_lock():
            try:
                with se.run_lock():
                    pass
                d1 = None
            except se.Refused as exc:
                d1 = str(exc)
        check("D1 运行锁被占用时第二个操作被拒绝（不会两个 PriceRadar 操作同时进行）", d1 and "正在进行" in d1, d1)
        if os.name != "nt":
            import fcntl

            real = fcntl.flock

            def bad_flock(fd, op):
                if op & fcntl.LOCK_EX:
                    raise OSError(errno.ENOTSUP, "Operation not supported")
                return real(fd, op)
            fcntl.flock = bad_flock
            try:
                try:
                    with se.run_lock():
                        pass
                    d2 = None
                except se.Refused as exc:
                    d2 = str(exc)
                running = se.is_running()
            finally:
                fcntl.flock = real
            check("D2 锁状态无法确认（如网络盘不支持文件锁）：拒绝执行并如实说明，且视为「可能仍在运行」（不会误判中断）",
                  d2 and "无法确认" in d2 and running is True, (d2, running))
        else:
            check("D2 锁状态无法确认（POSIX 专项，在 WSL / Mac 上运行；Windows 跳过）", True)
    finally:
        env.close()


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    for case in (case_units, case_reproduce, case_flow, case_entry):
        with tempfile.TemporaryDirectory() as td:
            try:
                case(Path(td))
            except BaseException as exc:  # noqa: BLE001
                import traceback
                check(f"{case.__name__} 崩溃", False, f"{type(exc).__name__}: {exc} || "
                      + "".join(traceback.format_exception(exc))[-600:])
    for name, ok, detail in RESULTS:
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  :: {detail}"))
    n_ok = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"MAC_FILEOPS_TEST {n_ok}/{len(RESULTS)}")
    return 0 if n_ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
