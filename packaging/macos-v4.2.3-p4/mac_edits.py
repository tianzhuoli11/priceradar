"""
macOS v4.2.3-p4 edits, applied at BUILD time to copies of the shared p4 scripts (the Windows mainline files in
scripts/ are never modified). Every edit is anchored: each old text / region anchor must occur exactly once in the
p4 source, and every source file must have exactly the p4 sha256 below — otherwise the build stops.

Kinds:
  ("replace", old, new)              old must occur exactly once
  ("region", start, end, new)        replace [start, end) — both anchors exactly once, start before end
"""

# p4 baseline: the files shipped in delivery/priceradar-v4.2.3-p4-windows-patch (identical to scripts/ on 2026-12-05)
BASE_SHA256 = {  # every closure module: the build refuses a source that is not the p4 baseline
    "p10_skill_entry.py": "e2c4d01773ac3964f29c4c82f9c0e6817e8b4ee225e8498ae870bd42a2264377",
    "p10_band_report.py": "0bf140659969296ff7098d426aa88bac66364d2d9f0df63238b270a75cb0750a",
    "priceradar_upload_input.py": "db82e1176b48d93862983daf9b41a03070a4ca1382bfffd9efd378c439df27e2",
    "priceradar_afh_import.py": "30e83c7788068383c6a237339bb0d1bbe52f075328c5bf3b67664633977612fb",
    "priceradar_excel_input.py": "687e6120bbec9af1014482b7d4ba0f6934ab8739f1972ffe2db7a5bf1defc6e2",
    "p5p_fast_price_batch.py": "4e5dd9b5534262b27fc077271b790c95ce010eb7b158eacb5eb6c09e6cee4f13",
    "p5n_card_price_screen.py": "35c6fc3834b50a96f2831bcdbd9391819942a97f40b9d7eba79c42c3c6b70cb7",
    "priceradar_model_match.py": "57de7948bcb13a85a1a03253245c21320e650f477e9e8c6e7610f1fdf709cc7a",
    "priceradar_sku_exact.py": "85c165db1a810af90bb7252653a2edc8059bea8ddafd5cf48d3858c77b5b39e8",
    "priceradar_run_recovery.py": "a727c8c3ee8d07efb969ff56d6a8f0c3bc98180ed6d2d8225930a55057c0c753",
    "p5f_collect_all_links.py": "0492e5d4d09eca407ee891b49253fdfb9c438b22087ef18dbca30338a817cf66",
    "p3a_jd_search.py": "fcc83faee5e9cb05a05dd87e1bcd4ba4aaaff7a16895dc614276fe26ee369de1",
    "priceradar_candidate_adapt.py": "e1a4ea7b67f7db4af3d73ba0699872814d481a23e2743d6e159944877ff189b9",
    "p5_bsk_runtime.py": "f7d53c6ed5c792856c481cf71b7e8c42547cd3291ec26d0a27a66cb1ebb59127",
    "p5g_bsk_search_page2_probe.py": "35fa6e098eca216895f1595c33131c70721567c6750b941ed226cc9b8fcbced3",
}

FSIO_IMPORT = '''
import sys as _pr_sys  # macOS v4.2.3-p4: shared file-operation helpers (priceradar_fsio)
from pathlib import Path as _PrPath
if str(_PrPath(__file__).resolve().parent) not in _pr_sys.path:
    _pr_sys.path.insert(0, str(_PrPath(__file__).resolve().parent))
import priceradar_fsio as fsio  # noqa: E402
'''

# ----------------------------------------------------------------------------------------------- p10_skill_entry
P10E_NEW_DIAG = r'''def cmd_diagnose(a: argparse.Namespace) -> dict[str, Any]:
    """macOS v4.2.3-p4: run the SAME file operations a WorkBuddy job uses — folders (also re-creating existing ones),
    checkpoint / access-gate rewrites, the collector's writer, exclusive lock files, renames, report files (HTML /
    Excel / CSV), the run lock across two processes — inside <data>/artifacts/workbuddy_jobs/_diagnostics/<stamp>/,
    and report every result. Never contacts JD, never calls BrowserSkill, never changes a job, a checkpoint or the
    real gate (unless --with-real-gate: rewritten with its own content and verified byte for byte)."""
    import csv as _csv
    import platform as _pf
    import shutil as _sh
    import subprocess as _sp

    ops: list[dict[str, Any]] = []

    def op(name: str, fn: Callable[[], Any], *, expect_error: str | None = None, info: bool = False) -> dict[str, Any]:
        rec: dict[str, Any] = {"op": name}
        try:
            out = fn()
            rec["ok"] = expect_error is None
            if expect_error:
                rec["note"] = f"预期 {expect_error}，但没有报错"
            if out is not None:
                rec["result"] = out
        except Exception as exc:  # noqa: BLE001 — the point is to record every failure
            rec["error"] = _op_error(exc)
            rec["ok"] = expect_error is not None and type(exc).__name__ == expect_error
        if info:
            rec["ok"], rec["info"] = True, "只记录平台行为，不计入结论"
        ops.append(rec)
        return rec

    try:
        facts: dict[str, Any] = (fsio.check_data_dir() if fsio.data_dir() is not None
                                 else {"data_dir": None, "note": "未设置 PRICERADAR_DATA_DIR：检查的是运行目录"})
    except fsio.DataDirError as exc:
        facts = {"data_dir_error": str(exc)}
    with run_lock():
        op("任务根目录 ensure_dir ×5（已存在时不再 mkdir）", lambda: all(fsio.ensure_dir(JOBS_ROOT).is_dir() for _ in range(5)))
        holder: dict[str, Path] = {}
        op("新建诊断目录 _diagnostics/<时间>（unique_dir）",
           lambda: holder.__setitem__("d", unique_dir(JOBS_ROOT / "_diagnostics", p5p.now_stamp())))
        d = holder.get("d")
        if d is None:
            failed0 = [o["op"] for o in ops if not o.get("ok")]
            return {"diagnosis": "FAILURES", "failed_ops": failed0, "jobs_root": str(JOBS_ROOT), "data": facts,
                    "ops": ops, "file_io": fsio.status(), "next_step": "ASK_USER_FIX_WORKSPACE"}
        bd = d / "batches" / "batch01"
        op("新建 input（同建任务）", lambda: str(fsio.make_new_dir(d / "input")))
        op("新建 batches/batch01", lambda: str(fsio.make_new_dir(bd)))
        op("新建 skus、logs（同新批次）", lambda: [str(fsio.make_new_dir(bd / n)) for n in ("skus", "logs")])
        op("已存在的 skus、logs 再 ensure_dir ×5（同 run_batch；v4.2.3 在此报 EEXIST）",
           lambda: all(fsio.ensure_dir(bd / n).is_dir() for n in ("skus", "logs") for _ in range(5)))
        op("平台行为：对已存在的 logs 直接 os.mkdir", lambda: os.mkdir(bd / "logs"), info=True)
        op("make_new_dir 已存在的 logs → FileExistsError（唯一目录名依赖这一点）",
           lambda: fsio.make_new_dir(bd / "logs"), expect_error="FileExistsError")
        sample = RUNTIME_SAMPLE_XLSX if RUNTIME_SAMPLE_XLSX.is_file() else None
        if sample:
            op("复制 Excel 到 input（同建任务）", lambda: str(_sh.copyfile(sample, d / "input" / "upload.xlsx")))
        ck = bd / "batch_checkpoint.json"
        for i in range(1, 9):
            op(f"写断点 batch_checkpoint.json 第 {i} 次", lambda i=i: p5p.write_json(ck, {"diagnostic": True, "write": i}))
        op("读回断点（应为第 8 次内容）", lambda: read_json(ck).get("write") == 8 or (_ for _ in ()).throw(RuntimeError("内容不对")))
        g = d / "access_gate.json"
        for i in range(1, 6):
            op(f"写访问状态 access_gate.json 第 {i} 次", lambda i=i: p5p.write_json(
                g, {"state": "BLOCKED", "reason": f"diagnostic write {i}", "at_utc": p5p.now_stamp()}))
        op("读回访问状态", lambda: read_json(g).get("reason") == "diagnostic write 5" or (_ for _ in ()).throw(RuntimeError("内容不对")))
        rd = d / "collect_run"
        op("新建采集目录与 pages", lambda: [str(fsio.make_new_dir(rd)), str(fsio.ensure_dir(rd / "pages"))])
        for i in range(1, 5):
            op(f"采集程序写 checkpoint.json 第 {i} 次", lambda i=i: p5p_p5f().write_json_atomic(
                rd / "checkpoint.json", {"diagnostic": True, "write": i}))
        lockp = rd / "collect.lock"
        op("采集锁 collect.lock 独占创建", lambda: fsio.create_exclusive(lockp, json.dumps({"acquired_at_utc": p5p.now_stamp()})))
        op("再次创建采集锁 → FileExistsError（不覆盖）", lambda: fsio.create_exclusive(lockp, "{}"), expect_error="FileExistsError")
        op("采集锁改名保留再改回（同中断接管与回滚）", lambda: (lockp.rename(rd / "collect.lock.stale_diag"),
                                                    (rd / "collect.lock.stale_diag").rename(lockp)) and None)
        op("删除采集锁（同采集正常结束）", lambda: lockp.unlink())
        op("候选文件改名归档（同重新采集）", lambda: (p5p.write_json(bd / "skus" / "cand.json", []),
                                             (bd / "skus" / "cand.json").rename(bd / "skus" / "cand.attempt1.json")) and None)
        rep = d / "reports" / p5p.now_stamp() / "report"

        def report_files() -> list[str]:
            fsio.make_new_dir(rep.parent)
            fsio.make_new_dir(rep)
            (rep / "batch_report.html").write_text("<!doctype html><title>diag</title>", encoding="utf-8")
            from openpyxl import Workbook

            wb = Workbook()
            wb.active.append(["SKU", "价格"])
            wb.save(rep / "batch_report.xlsx")
            with (rep / "batch_candidates.csv").open("w", encoding="utf-8-sig", newline="") as fh:
                _csv.writer(fh).writerow(["SKU", "价格"])
            return sorted(p.name for p in rep.iterdir())
        op("报告目录与 HTML / Excel / CSV 文件", report_files)

        def lock_cycle() -> str:
            with (d / ".diag.lock").open("a+b") as fh:
                fh.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    return "msvcrt lock/unlock"
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                return "fcntl.flock lock/unlock"
        op("文件锁加锁 / 解锁", lock_cycle)

        def cross_process() -> str:
            child = ("import sys\nfh = open(sys.argv[1], 'a+b')\ntry:\n    import fcntl\n"
                     "    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)\nexcept ImportError:\n    import msvcrt\n"
                     "    fh.seek(0)\n    try:\n        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)\n"
                     "    except OSError:\n        sys.exit(3)\nexcept OSError:\n    sys.exit(3)\nsys.exit(0)\n")
            with (d / ".diag_x.lock").open("a+b") as fh:
                fh.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                r = _sp.run([sys.executable, "-B", "-c", child, str(d / ".diag_x.lock")], capture_output=True, timeout=60)
                if os.name == "nt":
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            if r.returncode != 3:
                raise RuntimeError(f"另一个进程在锁被占用时也拿到了锁（退出码 {r.returncode}），不能保证只有一个采集")
            return "另一个进程拿不到已被占用的锁（正确）"
        op("文件锁跨进程互斥（同一时间只允许一个采集）", cross_process)
        real_gate = JOBS_ROOT / "access_gate.json"
        gate_result = "skipped (没有 --with-real-gate)"
        if getattr(a, "with_real_gate", False):
            if not real_gate.exists():
                gate_result = "skipped (真实 access_gate.json 不存在)"
            else:
                orig = real_gate.read_bytes()

                def rewrite() -> str:
                    p5p.write_json(real_gate, json.loads(orig.decode("utf-8")))
                    if real_gate.read_bytes() != orig:
                        fsio.atomic_write_bytes(real_gate, orig)
                        return "rewritten; bytes differed in formatting → original bytes restored"
                    return "rewritten with identical bytes"
                r = op("用原内容重写真实 access_gate.json（write_json）", rewrite)
                gate_result = "ok" if r.get("ok") else "FAILED"
                op("真实访问状态未改变", lambda: json.loads(orig.decode("utf-8")).get("state") == gate().get("state"))

        def no_tmp() -> bool:
            left = sorted(p.relative_to(d).as_posix() for p in d.rglob("*.tmp"))
            if left:
                raise RuntimeError(f"残留临时文件 {left}")
            return True
        op("没有残留 .tmp 临时文件", no_tmp)
    failed = [o["op"] for o in ops if not o.get("ok")]
    write_mode = fsio.mode()
    diagnosis = "FAILURES" if failed else ("ALL_OK" if write_mode == "atomic" else "DEGRADED_JOURNAL")
    sc = sys.modules.get("sitecustomize")
    env = {"platform": _pf.platform(), "python": sys.version.split()[0], "python_executable": sys.executable,
           "cwd": os.getcwd(), "sitecustomize": getattr(sc, "__file__", None) if sc else None,
           "workbuddy_env_keys": sorted(k for k in os.environ if "WORKBUDDY" in k.upper() or "CODEBUDDY" in k.upper())}
    out = {"diagnosis": diagnosis, "failed_ops": failed, "jobs_root": str(JOBS_ROOT), "data": facts,
           "diagnostic_dir": str(d), "real_gate": gate_result, "environment": env, "file_io": fsio.status(), "ops": ops,
           "next_step": {"ALL_OK": "CONTINUE", "DEGRADED_JOURNAL": "ASK_USER_FIX_WORKSPACE_OR_ACCEPT_COMPAT"}.get(
               diagnosis, "ASK_USER_FIX_WORKSPACE"),
           "note": "只在 _diagnostics 文件夹内写测试文件；没有访问京东，没有调用 BrowserSkill，没有改动任何巡检任务或断点。"}
    p5p.write_json(d / "diagnosis.json", out)
    return out


TIMING_OK_S = SEGMENT_SECONDS + p5p.SEGMENT_HARD_MARGIN_S + 30  # one `PR run` may take up to the 480 s hard limit; 30 s safety margin


def cmd_timing_probe(a: argparse.Namespace) -> dict[str, Any]:
    """macOS v4.2.3-p4: measure how long WorkBuddy lets ONE command run on this Mac (no JD, no BrowserSkill).
    Sleeps and rewrites a heartbeat file every 5 s; `--report` reads the newest probe afterwards, so a probe that
    WorkBuddy killed still tells how long it survived. Segment parameters are never changed by this command."""
    import time as _t

    root = JOBS_ROOT / "_timing"
    if a.report:
        probes = sorted(root.glob("*.json")) if root.is_dir() else []
        if not probes:
            raise Refused("还没有运行过 timing-probe")
        rec = read_json(probes[-1])
    else:
        with run_lock():
            fsio.ensure_dir(root)
            path = root / f"{p5p.now_stamp()}.json"
            target = max(10, min(int(a.seconds), 900))
            t0 = _t.time()
            rec = {"started_utc": p5p.now_stamp(), "target_s": target, "elapsed_s": 0, "beats": 0, "finished": False,
                   "pid": os.getpid()}
            p5p.write_json(path, rec)
            while _t.time() - t0 < target:
                _t.sleep(min(5.0, max(0.1, target - (_t.time() - t0))))
                rec.update(elapsed_s=round(_t.time() - t0, 1), beats=rec["beats"] + 1, last_utc=p5p.now_stamp())
                p5p.write_json(path, rec)
                print(f"timing-probe {rec['elapsed_s']} s", flush=True)
            rec["finished"] = True
            p5p.write_json(path, rec)
    ok = bool(rec.get("finished")) and float(rec.get("target_s") or 0) >= TIMING_OK_S
    if rec.get("finished") and not ok:
        verdict = "PROBE_TOO_SHORT"
    elif ok:
        verdict = "SEGMENT_BUDGET_OK"
    else:
        verdict = "COMMAND_LIMIT_TOO_SHORT" if float(rec.get("elapsed_s") or 0) < TIMING_OK_S else "PROBE_INTERRUPTED"
    return {"probe": rec, "verdict": verdict, "needed_s": TIMING_OK_S,
            "segment": {"pages": SEGMENT_PAGES, "seconds": SEGMENT_SECONDS, "hard_timeout_s": SEGMENT_SECONDS + p5p.SEGMENT_HARD_MARGIN_S},
            "message": {"SEGMENT_BUDGET_OK": f"单条命令可以运行至少 {rec.get('target_s')} 秒，分段预算（单段最长约 480 秒）适用",
                        "PROBE_TOO_SHORT": f"探测时间不足 {TIMING_OK_S} 秒，不能作为依据",
                        "COMMAND_LIMIT_TOO_SHORT": f"单条命令约 {rec.get('elapsed_s')} 秒就被中止，短于分段所需的 {TIMING_OK_S} 秒：不要开始实时采集，请把结果发给发包方",
                        "PROBE_INTERRUPTED": "探测被中止，但已超过所需时长"}[verdict]}


SELFTESTS = [  # shipped offline regressions: (file, args, result tag)
    ("mac_fileops_test.py", [], "MAC_FILEOPS_TEST"),
    ("segment_recovery_test.py", ["--quick"], "SEGMENT_RECOVERY_TEST"),
    ("sku_exact_match_test.py", [], "SKU_EXACT_MATCH_TEST"),
    ("bsk_cooperation_sync_test.py", [], "BSK_COOP_SYNC_TEST"),
    ("bsk_observation_stale_test.py", [], "BSK_OBSERVATION_STALE_TEST"),
    ("bsk_promo_modal_test.py", [], "BSK_PROMO_MODAL_TEST"),
]


def cmd_selftest(a: argparse.Namespace) -> dict[str, Any]:
    """macOS v4.2.3-p4: run the shipped offline regression tests (p1 / p2 / p3 / p4 / Mac file operations) against THIS
    runtime. Each test gets a fresh folder inside <data>/artifacts/workbuddy_jobs/_selftest/<stamp>/ for its temporary
    files and its own throw-away data folder, so it works under WorkBuddy's workspace rules and never touches a real
    job, checkpoint, gate or collection. No JD, no BrowserSkill (BSK_EXE points at a file that does not exist)."""
    import subprocess as _sp

    names = [x[0] for x in SELFTESTS]
    todo = [x for x in SELFTESTS if not a.only or x[0].startswith(a.only)]
    if not todo:
        raise Refused("没有这个自检：" + str(a.only) + "（可选：" + "、".join(names) + "）")
    base = unique_dir(JOBS_ROOT / "_selftest", p5p.now_stamp())
    results = []
    for name, args, tag in todo:
        work = fsio.make_new_dir(base / name[:-3])
        tmp, data = fsio.make_new_dir(work / "tmp"), fsio.make_new_dir(work / "data")
        env = {**os.environ, "TMPDIR": str(tmp), "TMP": str(tmp), "TEMP": str(tmp), fsio.DATA_ENV: str(data),
               "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1", "BSK_AUTO_START": "0",
               "BSK_EXE": str(work / "no-such-bsk"), "PR_SCRIPTS_DIR": str(SCRIPTS_DIR)}
        try:
            r = _sp.run([sys.executable, "-B", str(SCRIPTS_DIR / "fixtures" / name), *args], capture_output=True, text=True,
                        encoding="utf-8", errors="replace", env=env, cwd=str(work), timeout=int(a.timeout))
            out, rc = r.stdout, r.returncode
        except _sp.TimeoutExpired as exc:
            out, rc = (exc.stdout or "") if isinstance(exc.stdout, str) else "", None
        (work / "output.txt").write_text(out, encoding="utf-8")
        last = next((ln for ln in reversed(out.splitlines()) if ln.startswith(tag + " ")), "")
        got = last.split()[-1] if last else "?/?"
        passed = rc == 0 and got.split("/")[0] == got.split("/")[-1] != "?"
        results.append({"test": name, "result": f"{tag} {got}", "passed": passed, "exit_code": rc,
                        "failed": [ln[5:120] for ln in out.splitlines() if ln.startswith("FAIL ")][:10],
                        "output": str(work / "output.txt")})
    return {"selftest_dir": str(base), "results": results, "all_passed": all(x["passed"] for x in results),
            "note": "离线自检：没有访问京东，没有调用 BrowserSkill，没有改动任何巡检任务"}


def cmd_version(a: argparse.Namespace) -> dict[str, Any]:
    """Read-only: runtime version, build facts, data folder and the fixed collection limits."""
    try:
        meta = read_json(PROJECT_ROOT / "PRICERADAR_RUNTIME.json")
    except (OSError, ValueError):
        meta = {}
    try:
        ver = (PROJECT_ROOT / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        ver = "unknown"
    try:
        data: dict[str, Any] = fsio.check_data_dir()
    except fsio.DataDirError as exc:
        data = {"error": str(exc)}
    return {"version": ver, "platform": sys.platform, "runtime": str(PROJECT_ROOT), "build": meta, "data": data,
            "jobs_root": str(JOBS_ROOT), "max_skus_per_batch": MAX_BATCH, "max_pages_per_sku": MAX_PAGES,
            "segment": {"pages": SEGMENT_PAGES, "seconds": SEGMENT_SECONDS, "hard_timeout_s": SEGMENT_SECONDS + p5p.SEGMENT_HARD_MARGIN_S},
            "band_rule": "max(0, 红线 - 20) <= 搜索卡片价 < 红线（候选，不是已确认破价）"}


'''

P10E_NEW_MAIN_TAIL = r'''    sub.add_parser("diagnose").add_argument("--with-real-gate", action="store_true",
                                            help="also rewrite the real access_gate.json with its own content")
    s = sub.add_parser("timing-probe")
    s.add_argument("--seconds", type=int, default=520)
    s.add_argument("--report", action="store_true")
    sub.add_parser("version")
    s = sub.add_parser("selftest")
    s.add_argument("--only")
    s.add_argument("--timeout", type=int, default=540)
    a = ap.parse_args(argv)

    try:
        # macOS: every job file lives in the data folder (the WorkBuddy workspace). The offline replay (Terminal demo)
        # and `version` may run without it; everything else refuses before touching any file.
        if sys.platform == "darwin" and a.cmd not in ("version", "replay"):
            fsio.check_data_dir()
        out = globals()[f"cmd_{a.cmd.replace('-', '_')}"](a)
        code = EXIT_HUMAN if out.get("next_step") == "ASK_USER_THEN_RESUME" else EXIT_OK
        out = {"ok": True, **out}
    except fsio.DataDirError as exc:
        code, out = EXIT_HUMAN, {"ok": False, "next_step": "FIX_DATA_DIR", "message": str(exc)}
    except fsio.FilePolicyRefused as exc:
        code, out = EXIT_HUMAN, {"ok": False, "next_step": "FILE_POLICY_BLOCKED", **exc.as_result(),
                                 "message": ("WorkBuddy 或系统拒绝了 PriceRadar 的文件操作，本次已安全停止，不要自动重试。"
                                             "请确认 WorkBuddy 任务的工作空间是 PriceRadar 数据文件夹，然后运行 PR diagnose。")}
    except PermissionError as exc:  # any other refused file operation (e.g. a rename during adoption): same safe stop
        code, out = EXIT_HUMAN, {"ok": False, "next_step": "FILE_POLICY_BLOCKED", "file_op": "unknown",
                                 "path": str(getattr(exc, "filename", "") or ""), "raw_error": f"{type(exc).__name__}: {exc}"[:400],
                                 "message": ("WorkBuddy 或系统拒绝了 PriceRadar 的文件操作，本次已安全停止，不要自动重试。"
                                             "请确认 WorkBuddy 任务的工作空间是 PriceRadar 数据文件夹，然后运行 PR diagnose。")}
    except Refused as exc:
        code, out = exc.code, {"ok": False, "message": str(exc), **exc.extra}
    except (Exception, SystemExit) as exc:  # noqa: BLE001 — p5n raises SystemExit; the agent still needs a result line
        code, out = EXIT_ERROR, {"ok": False, "message": f"程序异常 {type(exc).__name__}: {str(exc)[:200]}。不要自动重试"}
    out["file_io"] = {"write_mode": fsio.mode(), "data_dir": os.environ.get(fsio.DATA_ENV) or None}
'''

P10E = [
    ("replace",
     "  replay --excel PATH --skus .. --from-batch DIR   OFFLINE validation on saved p5f runs\n",
     "  replay --excel PATH --skus .. --from-batch DIR   OFFLINE validation on saved p5f runs\n"
     "  diagnose [--with-real-gate]    file-operation self-test in the data folder (no JD)\n"
     "  timing-probe [--seconds N] [--report]   how long one WorkBuddy command may run (no JD)\n"
     "  version                        runtime / data folder facts\n"
     "  selftest [--only NAME]         shipped offline regressions in an isolated folder (no JD)\n"
     "\nmacOS v4.2.3-p4: job data lives in PRICERADAR_DATA_DIR (the WorkBuddy workspace, default ~/PriceRadarWork);\n"
     "the runtime folder is only read. Folders / writes / locks go through priceradar_fsio.\n"),
    ("replace",
     'SCRIPTS_DIR = Path(__file__).resolve().parent\nPROJECT_ROOT = SCRIPTS_DIR.parent\n'
     'JOBS_ROOT = PROJECT_ROOT / "artifacts" / "workbuddy_jobs"\n'
     'OFFLINE_ROOT = PROJECT_ROOT / "artifacts" / "workbuddy_offline_checks"\n',
     'SCRIPTS_DIR = Path(__file__).resolve().parent\nPROJECT_ROOT = SCRIPTS_DIR.parent\n'
     'if str(SCRIPTS_DIR) not in sys.path:\n    sys.path.insert(0, str(SCRIPTS_DIR))\n'
     'import priceradar_fsio as fsio  # noqa: E402  macOS v4.2.3-p4\n'
     'ARTIFACTS_ROOT = fsio.artifacts_root(PROJECT_ROOT)  # <data folder>/artifacts under WorkBuddy\n'
     'JOBS_ROOT = ARTIFACTS_ROOT / "workbuddy_jobs"\n'
     'OFFLINE_ROOT = ARTIFACTS_ROOT / "workbuddy_offline_checks"\n'),
    ("region", "def read_json(path: Path) -> Any:\n",
     "# ---------------------------------------------------------------- access gate / lock\n",
     '''def read_json(path: Path) -> Any:
    return fsio.read_json(path)


def unique_dir(parent: Path, name: str) -> Path:
    fsio.ensure_dir(parent)
    n = 1
    while True:
        d = parent / (name if n == 1 else f"{name}_{n}")
        if os.path.lexists(d):  # visible already: next name without another (brokered) mkdir
            n += 1
            continue
        try:
            fsio.make_new_dir(d)
            return d
        except FileExistsError:
            n += 1


'''),
    ("replace",
     'def set_gate(state: str, reason: str) -> None:\n    JOBS_ROOT.mkdir(parents=True, exist_ok=True)\n',
     'def set_gate(state: str, reason: str) -> None:\n    fsio.ensure_dir(JOBS_ROOT)\n'),
    ("region", "@contextmanager\ndef run_lock() -> Iterator[None]:\n", "def is_running() -> bool:\n",
     '''@contextmanager
def run_lock() -> Iterator[None]:
    """OS file lock, released automatically if the process is killed (msvcrt on Windows, flock on macOS/Linux).
    macOS v4.2.3-p4: only "held by another process" means busy; any other lock error is "cannot confirm" — both
    refuse, neither is ever treated as free."""
    fsio.ensure_dir(JOBS_ROOT)
    try:
        fh = (JOBS_ROOT / ".run.lock").open("a+b")
    except OSError as exc:
        if fsio.is_policy_refusal(exc):
            raise fsio.FilePolicyRefused("open .run.lock", JOBS_ROOT / ".run.lock", exc) from None
        raise
    with fh:
        fh.seek(0)
        if os.name == "nt":
            import msvcrt

            lock = lambda: msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)  # noqa: E731
            unlock = lambda: (fh.seek(0), msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1))  # noqa: E731
            busy: tuple[int, ...] = ()
        else:
            import errno
            import fcntl

            lock = lambda: fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)  # noqa: E731
            unlock = lambda: fcntl.flock(fh.fileno(), fcntl.LOCK_UN)  # noqa: E731
            busy = (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES)
        try:
            lock()
        except OSError as exc:
            if busy and exc.errno not in busy:
                import errno as _errno

                raise Refused("无法确认是否有其他 PriceRadar 操作在进行（运行锁不可用：%s），本次没有执行"
                              % _errno.errorcode.get(exc.errno, type(exc).__name__), EXIT_HUMAN) from None
            raise Refused("已有一个 PriceRadar 操作正在进行，请等待它结束，不要重复启动", EXIT_HUMAN) from None
        try:
            yield
        finally:
            unlock()


'''),
    ("replace",
     '        JOBS_ROOT.mkdir(parents=True, exist_ok=True)\n        fh = open(str(path), "a+")\n',
     '        fsio.ensure_dir(JOBS_ROOT)\n        fh = open(str(path), "a+")\n'),
    ("replace",
     '    (bd / "skus").mkdir()\n    (bd / "logs").mkdir()\n',
     '    fsio.make_new_dir(bd / "skus")\n    fsio.make_new_dir(bd / "logs")\n'),
    ("replace", '    (jd / "input").mkdir()\n', '    fsio.make_new_dir(jd / "input")\n'),
    ("replace",
     'collect_root=PROJECT_ROOT / "artifacts" / "collect_all_runs"',
     'collect_root=fsio.artifacts_root(PROJECT_ROOT) / "collect_all_runs"'),
    ("replace",
     '    if e["status"] == p5p.ST_FAILED:\n        return f"{e[\'sku\']}: 采集异常"\n',
     '    if e["status"] == p5p.ST_FAILED and "FilePolicyRefused" in str((e.get("collect") or {}).get("stderr_tail") or ""):\n'
     '        return f"{e[\'sku\']}: 文件写入被拦截（FILE_POLICY_BLOCKED），请先运行 PR diagnose"\n'
     '    if e["status"] == p5p.ST_FAILED:\n        return f"{e[\'sku\']}: 采集异常"\n'),
    ("replace", '        dest.mkdir(exist_ok=True)\n', '        fsio.ensure_dir(dest)\n'),
    ("region", "def cmd_diagnose(a: argparse.Namespace) -> dict[str, Any]:\n", "RUNTIME_SAMPLE_XLSX = PROJECT_ROOT",
     P10E_NEW_DIAG),
    ("region", '    sub.add_parser("diagnose").add_argument("--with-real-gate", action="store_true",\n',
     "    # Non-UTF-8 console: \\u escapes keep the JSON valid and paths exact whatever the decoding.\n",
     P10E_NEW_MAIN_TAIL),
]

# ----------------------------------------------------------------------------------------------- p5p
P5P = [
    ("replace",
     'PROJECT_ROOT = Path(__file__).resolve().parents[1]\nSCRIPTS_DIR = Path(__file__).resolve().parent\n'
     'BATCH_ROOT = (PROJECT_ROOT / "artifacts" / "fast_price_batch_runs").resolve()\n',
     FSIO_IMPORT.lstrip("\n") +
     'PROJECT_ROOT = Path(__file__).resolve().parents[1]\nSCRIPTS_DIR = Path(__file__).resolve().parent\n'
     'BATCH_ROOT = (fsio.artifacts_root(PROJECT_ROOT) / "fast_price_batch_runs").resolve()\n'),
    ("region", "def write_json(path: Path, obj: Any) -> None:\n", "def resume_action(",
     '''def write_json(path: Path, obj: Any) -> None:
    """macOS v4.2.3-p4: unique tmp + fsync + replace (journal fallback only if the platform refuses the rename);
    a refusal is fsio.FilePolicyRefused, never ignored."""
    fsio.atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=2, default=str))


'''),
    ("replace",
     '    (batch_dir / "skus").mkdir(parents=True, exist_ok=True)\n    (batch_dir / "logs").mkdir(exist_ok=True)\n',
     '    fsio.ensure_dir(batch_dir / "skus")  # macOS: an existing folder is never re-created (v4.2.3 EEXIST on logs)\n'
     '    fsio.ensure_dir(batch_dir / "logs")\n'),
]

# ----------------------------------------------------------------------------------------------- p5f
P5F = [
    ("replace",
     'PROJECT_ROOT = Path(__file__).resolve().parents[1]\nSCRIPTS_DIR = Path(__file__).resolve().parent\n'
     'PROFILE_DIR = (PROJECT_ROOT / "browser_profiles" / "jd_persistent").resolve()\n'
     'COLLECT_ROOT = (PROJECT_ROOT / "artifacts" / "collect_all_runs").resolve()\n',
     FSIO_IMPORT.lstrip("\n") +
     'PROJECT_ROOT = Path(__file__).resolve().parents[1]\nSCRIPTS_DIR = Path(__file__).resolve().parent\n'
     'PROFILE_DIR = (PROJECT_ROOT / "browser_profiles" / "jd_persistent").resolve()\n'
     'COLLECT_ROOT = (fsio.artifacts_root(PROJECT_ROOT) / "collect_all_runs").resolve()\n'),
    ("region", "def write_json_atomic(path: Path, payload: Any) -> None:\n", "def write_csv(",
     '''def write_json_atomic(path: Path, payload: Any) -> None:
    fsio.atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\\n")


def read_json(path: Path) -> Any:
    return fsio.read_json(path, encoding="utf-8-sig")


'''),
    ("replace",
     'def write_csv(path: Path, rows: list[dict[str, Any]], fieldnames: list[str]) -> None:\n'
     '    path.parent.mkdir(parents=True, exist_ok=True)\n',
     'def write_csv(path: Path, rows: list[dict[str, Any]], fieldnames: list[str]) -> None:\n'
     '    fsio.ensure_dir(path.parent)\n'),
    ("region", "    def acquire(self) -> None:\n", "    def release(self) -> None:\n",
     '''    def acquire(self) -> None:
        # macOS v4.2.3-p4: exclusive create (O_EXCL) — two collectors can never both believe they hold the run.
        try:
            fsio.create_exclusive(self.path, json.dumps({"acquired_at_utc": utc_iso(), "note": "collect-all exclusive"},
                                                        ensure_ascii=False, indent=2) + "\\n")
        except FileExistsError:
            try:
                meta = read_json(self.path)
            except (OSError, json.JSONDecodeError):
                meta = {}
            raise RuntimeError(f"收集任务锁已存在: {self.path} meta={meta}") from None
        self.held = True

'''),
    ("replace",
     '        run_dir.mkdir(parents=True, exist_ok=False)\n        (run_dir / "pages").mkdir(parents=True, exist_ok=True)\n',
     '        fsio.make_new_dir(run_dir)\n        fsio.ensure_dir(run_dir / "pages")\n'),
]

# ----------------------------------------------------------------------------------------------- recovery
REC = [
    ("replace", "from typing import Any, Callable\n",
     "from typing import Any, Callable\n" + FSIO_IMPORT),
    ("replace", 'def _read(p: Path) -> Any:\n    return json.loads(p.read_text(encoding="utf-8"))\n',
     'def _read(p: Path) -> Any:\n    return fsio.read_json(p)\n'),
    ("replace",
     "        inside = run_dir.resolve().parent == collect_root.resolve()\n",
     "        rp = run_dir.resolve().parent  # macOS: also the same folder under another spelling (case / symlinked parent)\n"
     "        inside = rp == collect_root.resolve() or (rp.is_dir() and collect_root.is_dir() and os.path.samefile(rp, collect_root))\n"),
    ("replace", "import hashlib\nimport json\nimport re\n", "import hashlib\nimport json\nimport os\nimport re\n"),
    ("replace", "        ck_path.write_bytes(before)\n", "        fsio.atomic_write_bytes(ck_path, before)\n"),
]

# ----------------------------------------------------------------------------------------------- small modules
BSKRT = [
    ("replace", "from typing import Any\n\ndef _default_bsk() -> Path:",
     "from typing import Any\n" + FSIO_IMPORT + "\n\ndef _default_bsk() -> Path:"),
    ("replace",
     'def screenshot(client: BskClient, session_id: str, out: Path) -> str | None:\n    out.parent.mkdir(parents=True, exist_ok=True)\n',
     'def screenshot(client: BskClient, session_id: str, out: Path) -> str | None:\n    fsio.ensure_dir(out.parent)\n'),
]
P5F.append(
    ("replace",  # dev-only browser self-check: the macOS build looks for Chrome in /Applications only
     '                Path(r"C:/Program Files/Google/Chrome/Application/chrome.exe"),\n'
     '                Path(r"C:/Program Files (x86)/Google/Chrome/Application/chrome.exe"),\n'
     '                Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),\n',
     '                Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),\n'))

P5G = [
    ("replace", 'PROJECT_ROOT = Path(__file__).resolve().parents[1]\nOUT_ROOT = (PROJECT_ROOT / "artifacts" / "bsk_search_probes").resolve()\n',
     FSIO_IMPORT.lstrip("\n") +
     'PROJECT_ROOT = Path(__file__).resolve().parents[1]\nOUT_ROOT = (fsio.artifacts_root(PROJECT_ROOT) / "bsk_search_probes").resolve()\n'),
    ("region", "def write_json(path: Path, payload: Any) -> None:\n", "def sanitize(",
     '''def write_json(path: Path, payload: Any) -> None:
    fsio.atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\\n")


'''),
]
P3A = [
    ("replace",
     'PROJECT_ROOT = Path(__file__).resolve().parents[1]\nPROFILE_DIR = (PROJECT_ROOT / "browser_profiles" / "jd_persistent").resolve()\n'
     'SEARCH_ROOT = (PROJECT_ROOT / "artifacts" / "search_runs").resolve()\n',
     FSIO_IMPORT.lstrip("\n") +
     'PROJECT_ROOT = Path(__file__).resolve().parents[1]\nPROFILE_DIR = (PROJECT_ROOT / "browser_profiles" / "jd_persistent").resolve()\n'
     'SEARCH_ROOT = (fsio.artifacts_root(PROJECT_ROOT) / "search_runs").resolve()\n'),
    ("replace", "        out_dir = Path(out_dir).resolve()\n        out_dir.mkdir(parents=True, exist_ok=True)\n",
     "        out_dir = Path(out_dir).resolve()\n        fsio.ensure_dir(out_dir)\n"),
]

P5N = [
    ("replace",
     'PROJECT_ROOT = Path(__file__).resolve().parents[1]\n',
     FSIO_IMPORT.lstrip("\n") + 'PROJECT_ROOT = Path(__file__).resolve().parents[1]\n'),
    ("replace",
     'OUT_ROOT = (PROJECT_ROOT / "artifacts" / "card_price_screen_runs").resolve()\n',
     'OUT_ROOT = (fsio.artifacts_root(PROJECT_ROOT) / "card_price_screen_runs").resolve()  # CLI only\n'),
]

EDITS = {
    "p5n_card_price_screen.py": P5N,
    "p10_skill_entry.py": P10E,
    "p5p_fast_price_batch.py": P5P,
    "p5f_collect_all_links.py": P5F,
    "priceradar_run_recovery.py": REC,
    "p5_bsk_runtime.py": BSKRT,
    "p5g_bsk_search_page2_probe.py": P5G,
    "p3a_jd_search.py": P3A,
}


def apply(name, text):
    """Apply EDITS[name] to text; raises ValueError naming the edit that does not apply cleanly."""
    for i, e in enumerate(EDITS.get(name, [])):
        if e[0] == "replace":
            _, old, new = e
            n = text.count(old)
            if n != 1:
                raise ValueError("%s edit #%d: old text occurs %d times: %r" % (name, i, n, old[:80]))
            text = text.replace(old, new)
        elif e[0] == "region":
            _, start, end, new = e
            for a in (start, end):
                if text.count(a) != 1:
                    raise ValueError("%s edit #%d: anchor occurs %d times: %r" % (name, i, text.count(a), a[:80]))
            s, t = text.index(start), text.index(end)
            if t <= s:
                raise ValueError("%s edit #%d: end anchor before start" % (name, i))
            text = text[:s] + new + text[t:]
        else:
            raise ValueError("unknown edit kind %r" % (e[0],))
    return text
