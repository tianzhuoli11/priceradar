"""
P10: entry point for the WorkBuddy skill (uploaded Excel → batches of ≤10 → band report).

No WorkBuddy API is used or assumed. The agent passes a local file path and reads the
PRICERADAR_RESULT=<json> line printed by every command.

  preflight                      read-only environment / browser-connection check
  plan   --excel PATH            new job + first batch (no JD access)
  run    --job ID                collect ONE SKU, then write a new report
  resume --job ID --confirm-jd-ok   after a human finished the check in Chrome (same run continues from its breakpoint;
                                 --fresh-retry SKU only on the user's explicit decision to start a new run from page 1)
  takeover --job ID --sku SKU    read-only preview of the runs that can become this SKU's Active Run
  takeover --job ID --sku SKU --run RUN_ID --execute   make the user-chosen, verified run the Active Run (no JD access)
  undefer --job ID --skus A,B    remove the deferred mark (no JD access; the run pointer is not changed)
  next   --job ID                plan the next ≤10 SKUs (no JD access)
  defer  --job ID --skus A,B     set unfinished SKUs aside (no JD access)
  status [--job ID]              read-only
  report --job ID                new report from saved data (no JD access)
  replay --excel PATH --skus .. --from-batch DIR   OFFLINE validation on saved p5f runs

One SKU per call: command time limits and background jobs are not documented for WorkBuddy.
A shared gate (access_gate.json) keeps every job off JD until a human confirms after a stop.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Iterator

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent
JOBS_ROOT = PROJECT_ROOT / "artifacts" / "workbuddy_jobs"
OFFLINE_ROOT = PROJECT_ROOT / "artifacts" / "workbuddy_offline_checks"


def _load(stem: str) -> Any:
    spec = importlib.util.spec_from_file_location(f"p10e_{stem}", SCRIPTS_DIR / f"{stem}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPTS_DIR))
    spec.loader.exec_module(mod)
    return mod


band = _load("p10_band_report")
upload = _load("priceradar_upload_input")
p5p = band.p5p
recovery = _load("priceradar_run_recovery")  # v4.2.3-p4 interrupted-collection adoption
ptr = p5p.ptr  # v4.2.3-p5 R1/R2: pause decision matrix, Active / Attempt run pointer, verified takeover

MAX_BATCH = 10
MAX_PAGES = 60
SEARCH_TIMEOUT_S = 900
JOB_ID_RE = re.compile(r"^\d{8}T\d{6}Z_[0-9a-f]{8}(?:_\d+)?$")
EXIT_OK, EXIT_ERROR, EXIT_HUMAN = 0, 2, 3
# v4.2.3-p4: one `PR run` = one bounded segment of ONE SKU, so the command returns well before WorkBuddy's ~600 s
# limit (20261203 B913A was killed at 601 s on page 13). The SKU continues with the next `PR run` (next_step RUN_AGAIN)
# from its p5f checkpoint until it is really complete; a segment is never a completion and never an access stop.
SEGMENT_PAGES = 4
SEGMENT_SECONDS = 330
OFFLINE_BANNER = "离线回放：使用历史采集数据生成，不是本次京东实时价格。"


class Refused(Exception):
    """An action that was not carried out (nothing was sent to JD)."""

    def __init__(self, message: str, code: int = EXIT_ERROR, **extra: Any):
        super().__init__(message)
        self.code, self.extra = code, extra


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def unique_dir(parent: Path, name: str) -> Path:
    parent.mkdir(parents=True, exist_ok=True)
    n = 1
    while True:
        d = parent / (name if n == 1 else f"{name}_{n}")
        try:
            d.mkdir()
            return d
        except FileExistsError:
            n += 1


# ---------------------------------------------------------------- access gate / lock


def gate() -> dict[str, Any]:
    path = JOBS_ROOT / "access_gate.json"
    if not path.exists():
        return {"state": "BLOCKED", "reason": "尚无用户确认京东搜索正常的记录"}
    try:
        g = read_json(path)
    except (OSError, ValueError):
        return {"state": "BLOCKED", "reason": "访问状态文件不可读"}
    return g if isinstance(g, dict) else {"state": "BLOCKED", "reason": "访问状态文件无效"}


def gate_open() -> bool:
    return gate().get("state") == "OPEN"


def set_gate(state: str, reason: str) -> None:
    JOBS_ROOT.mkdir(parents=True, exist_ok=True)
    p5p.write_json(JOBS_ROOT / "access_gate.json", {"state": state, "reason": reason, "at_utc": p5p.now_stamp()})


@contextmanager
def run_lock() -> Iterator[None]:
    """OS file lock, released automatically if the process is killed (msvcrt on Windows, flock on macOS/Linux)."""
    JOBS_ROOT.mkdir(parents=True, exist_ok=True)
    with (JOBS_ROOT / ".run.lock").open("a+b") as fh:
        fh.seek(0)
        if os.name == "nt":
            import msvcrt

            lock = lambda: msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)  # noqa: E731
            unlock = lambda: (fh.seek(0), msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1))  # noqa: E731
        else:
            import fcntl

            lock = lambda: fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)  # noqa: E731
            unlock = lambda: fcntl.flock(fh.fileno(), fcntl.LOCK_UN)  # noqa: E731
        try:
            lock()
        except OSError:
            raise Refused("已有一个 PriceRadar 操作正在进行，请等待它结束，不要重复启动", EXIT_HUMAN) from None
        global _RUN_LOCK_HELD
        _RUN_LOCK_HELD = True
        SWITCH_RECOVERIES.clear()  # report only what THIS command recovered
        try:
            yield
        finally:
            _RUN_LOCK_HELD = False
            unlock()


# v4.2.3-p5 R2 crash consistency: while this process holds the run lock no other PriceRadar operation runs, so a
# switch journal found then was left by a killed process and is finished here (run_pointer.recover_switches).
_RUN_LOCK_HELD = False
SWITCH_RECOVERIES: list[dict[str, Any]] = []


def is_running() -> bool:
    if not (JOBS_ROOT / ".run.lock").exists():
        return False
    try:
        with run_lock():
            return False
    except Refused:
        return True


COLLECTOR_LOCK_NAME = ".collector.lock"


@contextmanager
def collector_guard() -> Iterator[None]:
    """At most one live JD collector, also when a killed entry process left its p5f child running.

    Windows: PowerShell process check (unchanged since v4.0.0).
    macOS / Linux: a non-blocking flock on artifacts/workbuddy_jobs/.collector.lock. The p5f child inherits this
    open file (p5p.COLLECTOR_PASS_FDS → subprocess pass_fds), so the lock is held until the entry AND the collector
    have both exited: a collector orphaned by a killed entry keeps it, and the kernel releases it automatically when
    the last holder dies (no stale lock after a crash). No process listing — `ps` is not allowed in WorkBuddy's
    sandbox. Anything other than "lock acquired" refuses to start collection; it never falls through.
    (Plain syntax on purpose: the offline acceptance runs this exact function on a Python 3.6 POSIX kernel.)
    """
    if os.name == "nt":
        assert_no_collector()
        yield
        return
    import errno
    import fcntl

    path = JOBS_ROOT / COLLECTOR_LOCK_NAME
    try:
        JOBS_ROOT.mkdir(parents=True, exist_ok=True)
        fh = open(str(path), "a+")
    except OSError as exc:
        raise Refused("无法确认是否还有采集进程在运行（采集锁文件不可用：%s），本次没有启动采集" % exc.__class__.__name__) from None
    try:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                fh.seek(0)
                holder = fh.read(300).strip()
                raise Refused("仍有一个京东采集进程在运行，请等待它结束后再继续（不要重复启动）", EXIT_HUMAN,
                              collector_lock_holder=holder) from None
            raise Refused("无法确认是否还有采集进程在运行（采集锁不可用：%s），本次没有启动采集"
                          % errno.errorcode.get(exc.errno, exc.__class__.__name__)) from None
        fh.seek(0)
        fh.truncate()
        fh.write(json.dumps({"entry_pid": os.getpid(), "since_utc": p5p.now_stamp()}))
        fh.flush()
        p5p.COLLECTOR_PASS_FDS = (fh.fileno(),)
        try:
            yield
        finally:
            p5p.COLLECTOR_PASS_FDS = ()
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)  # subprocess.run has already waited for / killed the collector
    finally:
        fh.close()


def assert_no_collector() -> None:
    """Windows: a killed entry process can leave its p5f child running; never start a second one."""
    ps = ("$ErrorActionPreference='Stop'; @(Get-CimInstance Win32_Process -Filter \"Name LIKE 'python%'\" | "
          "Where-Object { $_.CommandLine -like '*p5f_collect_all_links.py*' }).Count")
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, text=True, timeout=30)
        count = int(r.stdout.strip())
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise Refused("无法确认是否还有采集进程在运行，本次没有启动采集") from None
    if count:
        raise Refused("仍有一个京东采集进程在运行，请等待它结束后再继续", EXIT_HUMAN)


def choose_browser(explicit: str | None = None) -> str:
    """Read-only `bsk browsers`. Never starts, stops or restarts the daemon."""
    rt = _load("p5_bsk_runtime")
    try:
        res = rt.BskClient().run(["browsers"], timeout=30)  # BSK_AUTO_START=0 inside
    except FileNotFoundError:
        raise Refused("未安装 BrowserSkill（bsk），无法现场采集", EXIT_HUMAN) from None
    if not res.get("ok"):
        raise Refused("BrowserSkill 未运行。请用户自己启动它，并保持窗口打开", EXIT_HUMAN)
    picked = rt.pick_browser(res.get("data"), None)
    if picked.get("selector"):
        ids = [str(picked["selector"])]
    else:
        ids = [str(o.get("id")) for o in picked.get("options") or [] if o.get("id")]
    if explicit:
        if explicit in ids:
            return explicit
        raise Refused("指定的浏览器当前没有连接", EXIT_HUMAN, browsers=ids)
    if len(ids) == 1:
        return ids[0]
    raise Refused("检测到多个已连接浏览器，请用户选择一个" if ids else "没有已连接的 Chrome（BrowserSkill 扩展未连接）",
                  EXIT_HUMAN, browsers=ids)


# ---------------------------------------------------------------- job / batch storage


def job_dir(job_id: str, root: Path | None = None) -> Path:
    if not JOB_ID_RE.match(job_id or ""):
        raise Refused("巡检编号格式不正确")
    d = (root or JOBS_ROOT) / job_id
    if not (d / "job.json").is_file():
        raise Refused("找不到这次巡检")
    return d


def load_batch(jd: Path) -> tuple[dict[str, Any], Path, dict[str, Any], dict[str, Any]]:
    """Job, current batch dir, checkpoint and targets — validated before use."""
    try:
        job = read_json(jd / "job.json")
        bd = jd / "batches" / job["batches"][-1]["id"]
        if _RUN_LOCK_HELD and ptr.pending_switches(bd):
            SWITCH_RECOVERIES.extend(ptr.recover_switches(bd, p5p.write_json))
        ck, tinfo = read_json(bd / "batch_checkpoint.json"), read_json(bd / "targets_snapshot.json")
        for t in tinfo["targets"]:
            t["red_line"] = Decimal(str(t["red_line"]))
        reds = {t["business_sku"]: t["red_line"] for t in tinfo["targets"]}
        same = reds == {e["sku"]: Decimal(str(e["red_line"])) for e in ck["skus"]}
        sha = upload.afh.sha256_file(jd / "input" / job["input_copy"])
    except (OSError, ValueError, KeyError, IndexError, ArithmeticError) as exc:
        raise Refused(f"断点数据不完整或不可读（{type(exc).__name__}），没有继续执行") from None
    if not same or not sha == job["excel_sha256"] == tinfo["afh_sha256"]:
        raise Refused("断点与本次上传表格或红线不一致，没有继续执行")
    return job, bd, ck, tinfo


def save_ck(bd: Path, ck: dict[str, Any]) -> None:
    ck["updated_at_utc"] = p5p.now_stamp()
    p5p.write_json(bd / "batch_checkpoint.json", ck)


def pick_next(all_targets: list[dict[str, Any]], assigned: set[str], skus: str | None) -> list[dict[str, Any]]:
    pool = [t for t in all_targets if t["business_sku"] not in assigned]
    if not skus:
        return pool[:MAX_BATCH]
    wanted = list(dict.fromkeys(s.strip().upper() for s in skus.split(",") if s.strip()))
    if not 1 <= len(wanted) <= MAX_BATCH:
        raise Refused(f"每批只能选 1–{MAX_BATCH} 个 SKU")
    by = {t["business_sku"]: t for t in pool}
    missing = [s for s in wanted if s not in by]
    if missing:
        raise Refused("这些 SKU 不在待处理的有效条目中：" + "、".join(missing))
    return [by[s] for s in wanted]


def add_batch(jd: Path, job: dict[str, Any], chosen: list[dict[str, Any]]) -> None:
    assigned = {s for b in job["batches"] for s in b["skus"]} | {t["business_sku"] for t in chosen}
    remaining = [t["business_sku"] for t in job["targets"] if t["business_sku"] not in assigned]
    bd = unique_dir(jd / "batches", f"batch{len(job['batches']) + 1:02d}")
    tinfo = {"afh_source": job["excel_name"], "afh_sha256": job["excel_sha256"], "targets": chosen,
             "excluded": job["excluded"], "remaining": remaining, "strict_batch_crosscheck": [], "counts": job["counts"]}
    p5p.write_json(bd / "targets_snapshot.json", tinfo)
    (bd / "skus").mkdir()
    (bd / "logs").mkdir()
    save_ck(bd, {
        "batch_id": bd.name, "rules_version": p5p.RULES_VERSION, "label": "WorkBuddy 价格巡检",
        "created_at_utc": p5p.now_stamp(), "mode": job["mode"], "max_pages": MAX_PAGES,
        "search_timeout_seconds": SEARCH_TIMEOUT_S, "stop_reason": None, "retry_queue": [],
        # v4.2.3-p5: only jobs created with an explicit scan profile carry it (older jobs: absent = p4)
        **({"scan_profile": job["scan_profile"]} if job.get("scan_profile") else {}),
        "skus": [{"sku": t["business_sku"], "status": p5p.ST_PENDING, "red_line": str(t["red_line"]),
                  "search_query": t["search_query"]} for t in chosen]})
    job["batches"].append({"id": bd.name, "skus": [t["business_sku"] for t in chosen]})
    p5p.write_json(jd / "job.json", job)


def create_job(excel: Path, *, root: Path, mode: str, skus: str | None = None, sheet: str | None = None,
               red_column: str | None = None, scan_profile: str | None = None, nav_strategy: str | None = None) -> Path:
    excel = Path(excel).resolve()
    if excel.suffix.lower() != ".xlsx" or not excel.is_file():
        raise Refused("请提供已上传 .xlsx 文件的本机路径；如果拿不到路径，请用户把文件放进工作空间")
    parsed = upload.parse_upload(excel, sheet=sheet, red_column=red_column)
    if not parsed["ok"]:
        raise Refused(parsed["error"], **{k: parsed[k] for k in ("sheets", "red_columns", "excluded") if parsed.get(k)})
    chosen = pick_next(parsed["targets"], set(), skus)
    sha = parsed["afh_sha256"]
    jd = unique_dir(root, f"{p5p.now_stamp()}_{sha[:8]}")
    (jd / "input").mkdir()
    shutil.copyfile(excel, jd / "input" / "upload.xlsx")  # the user's own file is only read
    if upload.afh.sha256_file(jd / "input" / "upload.xlsx") != sha:
        raise Refused("读取期间表格被修改，请保存并关闭后重新发送")
    job = {"job_id": jd.name, "mode": mode, "excel_name": excel.name, "excel_sha256": sha, "input_copy": "upload.xlsx",
           "sheet": parsed["sheet"], "red_column": parsed["red_column"], "targets": parsed["targets"],
           "excluded": parsed["excluded"], "counts": parsed["counts"], "batches": []}
    if scan_profile:
        job["scan_profile"] = scan_profile  # fixed for the whole job (every later batch inherits it)
    if nav_strategy in ("walk", "jump"):
        job["nav_strategy"] = nav_strategy  # v4.2.3-p5: breakpoint navigation for the whole job (absent = walk)
    add_batch(jd, job, chosen)
    return jd


# ---------------------------------------------------------------- report / result


def make_report(jd: Path) -> dict[str, Any]:
    job, bd, ck, tinfo = load_batch(jd)
    out = unique_dir(bd / "reports", p5p.now_stamp()) / "report"
    s = band.write_band_reports(bd, ck, tinfo, out, excel_name=job["excel_name"],
                                banner=OFFLINE_BANNER if job["mode"] == "offline" else None)
    p5p.write_json(bd / "latest_report.json", s["paths"])
    return s


def describe(jd: Path, summary: dict[str, Any] | None = None) -> dict[str, Any]:
    job, bd, ck, tinfo = load_batch(jd)
    if ck.get("in_flight") and not is_running():
        ck = {**ck, "interrupted": True}
    paused = bool(ck.get("stop_reason") or ck.get("interrupted"))
    todo = [e["sku"] for e in ck["skus"]
            if not e.get("deferred") and (e["status"] == p5p.ST_PENDING or e["sku"] in (ck.get("retry_queue") or []))]
    decisions = recovery_decisions(ck)
    blocked = [d for d in decisions if d["blocked"]]
    if blocked:
        step = "ASK_USER_DECIDE_RECOVERY"
    elif paused:
        step = "ASK_USER_THEN_RESUME"
    elif todo and not gate_open():
        step = "ASK_USER_CONFIRM_JD_OK_THEN_RUN"
    elif todo:
        step = "RUN_AGAIN"
    elif tinfo.get("remaining"):
        step = "REPORT_AND_OFFER_NEXT_BATCH"
    else:
        step = "REPORT_DONE"
    if job["mode"] == "offline":
        step, paused = "OFFLINE_DONE", False
    latest = read_json(bd / "latest_report.json") if (bd / "latest_report.json").exists() else {}
    # paths-v1: a report recorded by another runtime (a copied / moved runtime) is named inside THIS runtime
    latest = {k: (str(ptr.rpaths.localize(v)) if k in ("html", "xlsx", "csv", "review_csv") and v else v) for k, v in latest.items()}
    out = {
        "job_id": job["job_id"], "batch": bd.name, "mode": job["mode"], "excel_name": job["excel_name"],
        "sheet": job["sheet"], "red_column": job["red_column"], "next_step": step,
        # v4.2.3-p5: the job's collection settings (absent in older jobs = the conservative p4 defaults)
        "settings": {"scan_profile": job.get("scan_profile") or "p4", "nav_strategy": job.get("nav_strategy") or "walk"},
        "this_batch": [{"sku": e["sku"], "red_line": str(e["red_line"]), "status": band.cover(e)["label"],
                        "search_query": e.get("search_query")} for e in ck["skus"]],
        "remaining_skus": tinfo.get("remaining") or [],
        "not_processed_rows": [{"row": x["source_row"], "sku": x["sku_cell"][:40], "reason": x["decision_zh"]}
                               for x in job["excluded"]],
        "report_html": latest.get("html"), "report_xlsx": latest.get("xlsx"), "report_csv": latest.get("csv"),
        # sku-exact-v1: in-band items whose model / pack is ambiguous — listed apart, never counted as 破价候选
        "report_review_csv": latest.get("review_csv"),
    }
    seg = [{"sku": e["sku"], "pages_confirmed": e.get("pages_confirmed"), "total_pages_hint": e.get("total_pages_hint"),
            "next_page": e.get("next_page_to_collect")} for e in ck["skus"]
           if e["status"] == p5p.ST_PARTIAL and e.get("segment_continue") and e["sku"] in (ck.get("retry_queue") or [])]
    if seg:
        out["segment_progress"] = seg  # normal: the same SKU continues with the next `PR run`, not a completion
    if any(recovery.interruption_signal(ck, e["sku"]) for e in ck["skus"]):
        try:  # read-only preview; the binding check (incl. no running collector) happens inside `resume`
            out["interrupted"] = [
                {"sku": f["sku"], "state": f["state"],
                 "pages_confirmed": (f.get("facts") or {}).get("pages_confirmed"),
                 "unique_products": (f.get("facts") or {}).get("unique_products"),
                 "next_page": (f.get("facts") or {}).get("next_page_to_collect"),
                 "reasons": f.get("reasons") or []}
                for f in interrupted_findings(jd, collector_running=False)]
        except (OSError, ValueError, KeyError, Refused) as exc:
            out["interrupted"] = [{"state": "unreadable", "reasons": [f"{type(exc).__name__}"]}]
    if decisions:
        # v4.2.3-p5 R1: what `resume` would do with each unfinished SKU (blocked ones wait for the user's decision)
        out["recovery"] = [{k: d.get(k) for k in ("sku", "status", "category", "category_zh", "code", "action", "message_zh",
                                                  "next_page", "human_verification", "blocked")} for d in decisions]
    attempts = [{"sku": e["sku"], **e["last_attempt"]} for e in ck["skus"] if e.get("last_attempt")]
    if attempts:
        out["failed_attempts"] = attempts  # new runs that did NOT replace the Active Run (evidence apart from the report)
    pend = ptr.pending_switches(bd)
    if pend:  # read-only view: a switch was cut off; the next locked command finishes it (rollback or commit)
        out["pending_switches"] = pend
        out["pending_switches_zh"] = ("上一次切换有效采集时进程被中断：下一次 PriceRadar 操作会先按断点把候选文件恢复一致"
                                      "（未提交 → 回滚；已提交 → 只清理记录），然后才继续")
    if SWITCH_RECOVERIES:
        out["switch_recoveries"] = list(SWITCH_RECOVERIES)
    if paused:
        out["pause_reason"] = band.stop_text("中断" if ck.get("interrupted") else ck.get("stop_reason"))
        if ck.get("stop_reason"):
            out["pause_detail"] = ck.get("stop_reason")  # technical cause (e.g. BrowserSkill stop code) for the agent
    if summary:
        out["summary"] = {k: summary[k] for k in ("task_state", "sku_total", "sku_complete", "products_total",
                                                  "candidates_band", "not_fully_covered")}
        out["summary"]["review_required_band"] = summary.get("review_required_band", 0)
        out["summary"]["runtime_version"] = summary.get("runtime_version")
        out["summary"]["sku_match_rules"] = summary.get("sku_match_rules")
        # all collected products per SKU: products / EXACT_MATCH / REVIEW_REQUIRED / NOT_MATCH + audit CSV path
        out["summary"]["sku_match_all"] = summary.get("sku_match_all")
        out["summary"]["per_sku"] = [{k: str(i.get(k, "")) for k in ("sku", "pages", "band", "review")} for i in summary["skus"]]
    return out


# ---------------------------------------------------------------- collection


def live_collect(browser: str, ck: dict[str, Any], owner_tag: str | None = None, nav_strategy: str | None = None) -> Any:
    return lambda t, log_dir, **kw: p5p.p5f_collect(t, browser=browser, max_pages=int(ck["max_pages"]),
                                                    timeout_s=int(ck["search_timeout_seconds"]), log_dir=log_dir,
                                                    focus_window=True,
                                                    segment_pages=int(ck.get("segment_pages") or SEGMENT_PAGES),
                                                    segment_seconds=int(ck.get("segment_seconds") or SEGMENT_SECONDS),
                                                    owner_tag=owner_tag,
                                                    # only a job planned with --scan-profile passes it (old jobs: same call as before)
                                                    **({"scan_profile": ck["scan_profile"]} if ck.get("scan_profile") else {}),
                                                    # P5-2 experiment: only when this command asked for it explicitly
                                                    **({"nav_strategy": nav_strategy} if nav_strategy in ("jump", "jump-only") else {}),
                                                    **kw)


def p5f_identity() -> tuple[str, str, int]:
    """p5f RULES_VERSION / MODE / MAX_PAGES_SAFETY read from its source (no collector import)."""
    src = (SCRIPTS_DIR / "p5f_collect_all_links.py").read_text(encoding="utf-8")
    get = lambda k: re.search(rf'^{k} = "?([^"\n]+)"?', src, re.M).group(1).strip()  # noqa: E731
    return get("RULES_VERSION"), get("MODE"), int(get("MAX_PAGES_SAFETY"))


def interrupted_findings(jd: Path, *, collector_running: bool | None) -> list[dict[str, Any]]:
    """Read-only: SKUs whose collector was cut off, and whether its confirmed pages can be adopted."""
    _job, bd, ck, tinfo = load_batch(jd)
    rules, mode, cap = p5f_identity()
    return recovery.inspect(bd, ck, tinfo, collect_root=PROJECT_ROOT / "artifacts" / "collect_all_runs", p5f_rules=rules,
                            p5f_mode=mode, max_pages_safety=cap, collector_running=collector_running)


def pause_reason(e: dict[str, Any]) -> str | None:
    """Skill-level stop on top of p5p's own stops: an unexplained failure may be an undetected restriction."""
    if e["status"] == p5p.ST_FAILED and (e.get("collect") or {}).get("timed_out"):
        return f"{e['sku']}: {recovery.TIMEOUT_SUFFIX}"
    if e["status"] == p5p.ST_FAILED:
        return f"{e['sku']}: 采集异常"
    if e["status"] != p5p.ST_PARTIAL or e.get("budget_hit"):
        return None
    hint, visited = e.get("total_pages_hint"), int(e.get("pages_visited") or 0)
    if not e.get("pages_confirmed"):
        return f"{e['sku']}: 没有任何一页确认采集成功"
    if e.get("segment_continue"):
        return None  # a normal segment end: the SKU continues with the next `PR run`
    if e.get("segment_too_deep"):
        return (f"{e['sku']}: 已确认 {e.get('pages_confirmed')} 页，续采需从第1页翻到第{e.get('next_page_to_collect')}页，"
                "超出单次调用时间，已暂停，未打开浏览器")
    if str(e.get("stop_reason") or "").startswith("page_turn_unconfirmed") or (isinstance(hint, int) and hint > visited):
        return f"{e['sku']}: 翻页未完成"
    return None


def recovery_decisions(ck: dict[str, Any], fresh: set[str] | None = None) -> list[dict[str, Any]]:
    """R1 decision for every unfinished SKU, as `resume` (user confirmed) would see it. Read-only."""
    out = []
    for e in ck["skus"]:
        if e["status"] == p5p.ST_COMPLETE:
            continue
        d = ptr.decide(e, resume_partial=True, retry_stopped=True, allow_fresh_retry=e["sku"] in (fresh or set()))
        if recovery.interruption_signal(ck, e["sku"]) and not e.get("deferred"):
            # a killed collector: `resume` first verifies and adopts its confirmed pages (run-recovery-v1)
            d = {**d, "action": "resume", "code": "ADOPT_INTERRUPTED", "blocked": False, "needs_user": True,
                 "message_zh": "采集进程中断：恢复时先校验并接管中断前已确认的页面（run-recovery-v1），再从断点继续"}
        out.append(d)
    return out


def verify_active_for_resume(jd: Path, bd: Path, ck: dict[str, Any], tinfo: dict[str, Any], entry: dict[str, Any],
                             run_id: str | None = None) -> dict[str, Any]:
    """Full read-only verification of the run that is about to be continued in place (the Active Run, or the Attempt
    Run in progress). The caller holds the run lock and the collector guard (no collector process)."""
    rules, mode, cap = p5f_identity()
    target = next(t for t in tinfo["targets"] if t["business_sku"] == entry["sku"])
    local = PROJECT_ROOT / "artifacts" / "collect_all_runs" / (run_id or ptr.active_run_id(entry) or "")
    return ptr.verify_run(local, purpose="resume",  # paths-v1: only this runtime's own copy is verified
                          collect_root=PROJECT_ROOT / "artifacts" / "collect_all_runs", ck=ck, sku=entry["sku"], target=target,
                          job_id=jd.name, batch_id=bd.name, p5f_rules=rules, p5f_mode=mode, max_pages_safety=cap,
                          collector_running=False)


def snapshot_before_resume(bd: Path, entry: dict[str, Any]) -> None:
    """p5f resumes inside its run dir and never rewrites a confirmed page. Record the sha256 of every evidence file
    first (v4.2.3-p4: a manifest instead of a full copy — the old copytree exceeded Windows MAX_PATH)."""
    run_dir = ptr.active_run_dir(entry)  # paths-v1: this runtime's copy, never another runtime's run
    if run_dir and Path(run_dir).is_dir():
        rd = Path(run_dir)
        files = {str(p.relative_to(rd)).replace("\\", "/"): hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in sorted(rd.rglob("*")) if p.is_file()}
        dest = bd / "pre_resume_runs"
        dest.mkdir(exist_ok=True)
        stamp = p5p.now_stamp()
        p5p.write_json(dest / f"{entry['sku']}_{stamp}.json",
                       {"run_id": rd.name, "run_dir": str(rd), "files": files})
        # v4.2.3-p5 R1: the stop page (not confirmed) is collected again on resume and its file rewritten — keep a copy
        try:
            done = set(read_json(rd / "checkpoint.json").get("pages_completed") or [])
        except (OSError, ValueError):
            done = set()
        for pf in sorted((rd / "pages").glob("page_*.json")):
            if int(re.sub(r"\D", "", pf.stem) or 0) not in done:
                shutil.copy2(pf, dest / f"{entry['sku']}_{stamp}_stop_{pf.name}")
        if (rd / "bsk_control_failure.json").exists():
            shutil.copy2(rd / "bsk_control_failure.json", dest / f"{entry['sku']}_{stamp}_bsk_control_failure.json")


def collect_one(jd: Path, browser: str, nav_strategy: str | None = None) -> dict[str, Any]:
    """Exactly one SKU. The caller holds the lock and has checked gate, pause and browser.
    nav_strategy: this command's --nav-strategy, else the job's (set at plan time), else the p4 walk."""
    job, bd, ck, tinfo = load_batch(jd)
    nav_strategy = nav_strategy or job.get("nav_strategy")
    queue = list(ck.get("retry_queue") or [])
    entry = next((e for e in ck["skus"]
                  if not e.get("deferred") and (e["status"] == p5p.ST_PENDING or e["sku"] in queue)), None)
    if entry is None:
        return make_report(jd)
    sku = entry["sku"]
    retry = entry["status"] != p5p.ST_PENDING
    fresh_ok = set(ck.get("fresh_retry_authorized") or []) & {sku}
    d = ptr.decide(entry, resume_partial=retry, retry_stopped=retry, allow_fresh_retry=bool(fresh_ok))
    if d["action"] is None:
        # blocked / nothing to do: never fall back to a new run; the user decides (takeover / --fresh-retry / defer)
        ck["retry_queue"] = [s for s in queue if s != sku]
        ck["stop_reason"] = f"{sku}: {d['code']} {d['message_zh']}" if d["blocked"] else ck.get("stop_reason")
        save_ck(bd, ck)
        return make_report(jd)
    if d["action"] in ("resume", "continue_attempt"):
        att = (entry.get("attempt_in_progress") or {}).get("run_id") if d["action"] == "continue_attempt" else None
        v = verify_active_for_resume(jd, bd, ck, tinfo, entry, run_id=att)
        if not v["ok"]:
            ck["retry_queue"] = [s for s in queue if s != sku]
            ck["stop_reason"] = (f"{sku}: {ptr.B_CHECKPOINT} {'新采集尝试' if att else '原有效采集'} {att or ptr.active_run_id(entry)} 未通过续采校验（"
                                 + "；".join(v["reasons"][:4]) + "），没有采集，等待用户决定")
            save_ck(bd, ck)
            set_gate("BLOCKED", f"{job['job_id']}: {ck['stop_reason']}")
            return make_report(jd)
    if retry and entry["status"] != p5p.ST_PENDING and d["action"] == "resume":
        snapshot_before_resume(bd, entry)
    before_pages = int(entry.get("pages_confirmed") or 0) if entry["status"] == p5p.ST_PARTIAL else 0
    before_attempt = int((entry.get("attempt_in_progress") or {}).get("pages_confirmed") or 0) if d["action"] == "continue_attempt" else 0
    owner_tag = f"{job['job_id']}:{bd.name}:{sku}:{secrets.token_hex(4)}"  # identifies the p5f run if this call is killed
    ck["in_flight"] = {"sku": sku, "at_utc": p5p.now_stamp(), "owner_tag": owner_tag}
    save_ck(bd, ck)
    make_report(jd)
    set_gate("IN_FLIGHT", f"{job['job_id']} {sku} 采集中；若中断则须再次确认")

    ck = p5p.run_batch(bd, tinfo["targets"], collector=live_collect(browser, ck, owner_tag, nav_strategy), label=ck.get("label", ""),
                       checkpoint=ck, limit=1, resume_partial=retry, retry_stopped=retry, only={sku}, fresh_retry_skus=fresh_ok,
                       verify_promotion=p5p.promotion_verifier(bd, ck, {t["business_sku"]: t for t in tinfo["targets"]},
                                                               PROJECT_ROOT / "artifacts" / "collect_all_runs"))
    if fresh_ok:  # a fresh-retry authorization is used once
        ck["fresh_retry_authorized"] = [s for s in ck.get("fresh_retry_authorized") or [] if s != sku]
    entry = next(e for e in ck["skus"] if e["sku"] == sku)
    ck.pop("in_flight", None)
    ck["retry_queue"] = [s for s in queue if s != sku]
    att = entry.get("attempt_in_progress")
    if att and not ck.get("stop_reason"):
        # an Attempt Run at a segment end: continue the SAME attempt next `PR run`; the Active Run is untouched
        if int(att.get("pages_confirmed") or 0) > before_attempt:
            ck["retry_queue"] = [sku] + ck["retry_queue"]
        else:
            ck["stop_reason"] = f"{sku}: 新采集尝试分段没有新增确认页面，已暂停（原有效采集 {ptr.active_run_id(entry)} 保持不变）"
    elif entry.get("segment_continue") and entry["status"] == p5p.ST_PARTIAL and not ck.get("stop_reason"):
        if int(entry.get("pages_confirmed") or 0) > before_pages:
            ck["retry_queue"] = [sku] + ck["retry_queue"]  # same SKU first: strictly serial, one SKU at a time
        else:
            ck["stop_reason"] = f"{sku}: 分段采集没有新增确认页面，已暂停"
    if not ck.get("stop_reason") and not att:
        ck["stop_reason"] = pause_reason(entry)
    save_ck(bd, ck)
    # v4.2.3-p5: derived statistics, only after a real collection call (never on report-only commands); never raises
    p5p.perf_mod.write_job_summary(jd)
    if ck.get("stop_reason"):
        set_gate("BLOCKED", f"{job['job_id']}: {ck['stop_reason']}")
    else:
        set_gate("OPEN", "最近一个 SKU 采集未遇到访问限制")
    return make_report(jd)


# ---------------------------------------------------------------- commands


def cmd_preflight(a: argparse.Namespace) -> dict[str, Any]:
    browser = choose_browser(a.browser)
    return {"ok": True, "browser": browser, "access_confirmed": gate_open(),
            "message": "BrowserSkill 与浏览器已连接（未访问京东）"}


def cmd_plan(a: argparse.Namespace) -> dict[str, Any]:
    jd = create_job(Path(a.excel), root=JOBS_ROOT, mode="live", skus=a.skus, sheet=a.sheet, red_column=a.red_column,
                    scan_profile=getattr(a, "scan_profile", None), nav_strategy=getattr(a, "nav_strategy", None))
    return describe(jd, make_report(jd))


def cmd_run(a: argparse.Namespace) -> dict[str, Any]:
    with run_lock():
        jd = job_dir(a.job)
        job, _bd, ck, _t = load_batch(jd)
        if job["mode"] != "live":
            raise Refused("离线回放任务不能用于现场采集")
        if ck.get("stop_reason") or ck.get("in_flight"):
            raise Refused("本次巡检已暂停。请用户确认处理完成后使用恢复", EXIT_HUMAN, next_step="ASK_USER_THEN_RESUME")
        if not any(not e.get("deferred") and (e["status"] == p5p.ST_PENDING or e["sku"] in (ck.get("retry_queue") or []))
                   for e in ck["skus"]):
            summary = make_report(jd)
            return describe(jd, summary)
        if not gate_open() and not a.confirm_jd_ok:
            raise Refused("开始前需要用户确认：在可见 Chrome 中京东搜索正常、没有验证页。未发起任何搜索",
                          EXIT_HUMAN, next_step="ASK_USER_CONFIRM_JD_OK_THEN_RUN")
        browser = choose_browser(a.browser)
        with collector_guard():
            summary = collect_one(jd, browser, getattr(a, "nav_strategy", None))
    return describe(jd, summary)


def cmd_resume(a: argparse.Namespace) -> dict[str, Any]:
    with run_lock():
        jd = job_dir(a.job)
        job, bd, ck, _t = load_batch(jd)
        if job["mode"] != "live":
            raise Refused("离线回放任务不能用于现场采集")
        fresh = {x.strip().upper() for x in (getattr(a, "fresh_retry", None) or "").split(",") if x.strip()}
        by = {e["sku"]: e for e in ck["skus"]}
        if fresh - set(by) or any(by[x]["status"] == p5p.ST_COMPLETE or by[x].get("deferred") for x in fresh & set(by)):
            raise Refused("--fresh-retry 只能用于本批中未完成、未搁置的 SKU")
        queue = [e["sku"] for e in ck["skus"]
                 if p5p.resume_action(e, resume_partial=True, retry_stopped=True, allow_fresh_retry=e["sku"] in fresh)
                 in ("resume", "fresh_retry", "continue_attempt")]
        interrupted_skus = {e["sku"] for e in ck["skus"] if recovery.interruption_signal(ck, e["sku"])}
        blocked = [d for d in recovery_decisions(ck, fresh) if d["blocked"] and d["sku"] not in interrupted_skus]
        if blocked:
            raise Refused("有 SKU 的恢复需要用户先做决定（没有访问京东，没有改动任何文件）："
                          + "；".join(f"{d['sku']}：{d['message_zh']}" for d in blocked), EXIT_HUMAN,
                          next_step="ASK_USER_DECIDE_RECOVERY", recovery=blocked)
        pending = [e for e in ck["skus"] if e["status"] == p5p.ST_PENDING and not e.get("deferred")]
        if not queue and not pending:
            if ck.get("stop_reason") or ck.get("in_flight"):
                ck.setdefault("stop_history", []).append({"stop_reason": ck.get("stop_reason"), "cleared_at_utc": p5p.now_stamp()})
                ck["stop_reason"] = None
                ck.pop("in_flight", None)
                save_ck(bd, ck)
            summary = make_report(jd)
            return {**describe(jd, summary), "message": "本批没有可恢复的 SKU，未访问京东"}
        if not a.confirm_jd_ok:
            raise Refused("恢复前需要用户本人确认：已在 Chrome 中完成验证且京东搜索正常。未发起任何搜索",
                          EXIT_HUMAN, next_step="ASK_USER_THEN_RESUME")
        browser = choose_browser(a.browser)
        with collector_guard():  # before the checkpoint is touched: a refused resume changes nothing
            # v4.2.3-p4: a collector cut off mid-run (WorkBuddy timeout) left confirmed pages that the batch
            # checkpoint never registered. Verify and adopt them so the SKU continues from its next page.
            adopted = []
            for f in interrupted_findings(jd, collector_running=False):
                if f["state"] == "refused" and not a.discard_interrupted:
                    raise Refused(f"{f['sku']} 的中断采集无法自动接入断点，没有继续执行：" + "；".join(f.get("reasons") or []),
                                  EXIT_HUMAN, interrupted=f, next_step="ASK_USER_THEN_RESUME")
                if f["state"] == "refused":
                    fresh.add(f["sku"])  # --discard-interrupted = the user's explicit decision to re-collect from page 1
                if f["state"] in ("adoptable", "already_adopted"):
                    adopted.append(recovery.adopt(bd, f, write_json=p5p.write_json, stamp=p5p.now_stamp()))
            job, bd, ck, _t = load_batch(jd)
            queue = [e["sku"] for e in ck["skus"]
                     if p5p.resume_action(e, resume_partial=True, retry_stopped=True, allow_fresh_retry=e["sku"] in fresh)
                     in ("resume", "fresh_retry", "continue_attempt")]
            ck.setdefault("stop_history", []).append(
                {"stop_reason": ck.get("stop_reason"), "in_flight": ck.get("in_flight"), "cleared_at_utc": p5p.now_stamp(),
                 "user_confirmed_jd_ok": True})
            ck["stop_reason"] = None
            ck.pop("in_flight", None)
            ck["retry_queue"] = queue
            if fresh:
                ck["fresh_retry_authorized"] = sorted(fresh & set(queue))
                ck.setdefault("fresh_retry_history", []).append({"skus": sorted(fresh), "at_utc": p5p.now_stamp()})
            save_ck(bd, ck)
            summary = collect_one(jd, browser, getattr(a, "nav_strategy", None))
    out = describe(jd, summary)
    if adopted:
        out["adopted_interrupted"] = adopted
    return out


def cmd_next(a: argparse.Namespace) -> dict[str, Any]:
    with run_lock():
        jd = job_dir(a.job)
        job, _bd, ck, _t = load_batch(jd)
        open_skus = [e for e in ck["skus"] if e["status"] != p5p.ST_COMPLETE and not e.get("deferred")]
        paused = bool(ck.get("stop_reason") or ck.get("in_flight"))
        if any(e["status"] == p5p.ST_PENDING for e in open_skus) or (paused and open_skus):
            raise Refused("本批还没有处理完：请先继续或恢复本批，或由用户决定搁置剩余 SKU", EXIT_HUMAN,
                          unfinished=[e["sku"] for e in open_skus])
        chosen = pick_next(job["targets"], {s for b in job["batches"] for s in b["skus"]}, a.skus)
        if not chosen:
            return {**describe(jd), "message": "表中有效 SKU 已全部分批，没有下一批"}
        add_batch(jd, job, chosen)
        summary = make_report(jd)
    return describe(jd, summary)


def cmd_defer(a: argparse.Namespace) -> dict[str, Any]:
    with run_lock():
        jd = job_dir(a.job)
        _job, bd, ck, _t = load_batch(jd)
        wanted = {s.strip().upper() for s in a.skus.split(",") if s.strip()}
        by = {e["sku"]: e for e in ck["skus"]}
        if not wanted <= set(by) or any(by[s]["status"] == p5p.ST_COMPLETE for s in wanted & set(by)):
            raise Refused("只能搁置本批中尚未完成的 SKU")
        for s in wanted:
            by[s]["deferred"] = {"at_utc": p5p.now_stamp(), "reason": "用户搁置", "status_when_deferred": by[s]["status"]}
        ck["retry_queue"] = [s for s in ck.get("retry_queue") or [] if s not in wanted]
        save_ck(bd, ck)
        summary = make_report(jd)
    return describe(jd, summary)


def cmd_undefer(a: argparse.Namespace) -> dict[str, Any]:
    """Remove the deferred mark only. The run pointer, status and evidence are unchanged; what a later `resume` would
    do is shown in `recovery` (a SKU whose Active Run has no pages but valid history stays blocked until a takeover)."""
    with run_lock():
        jd = job_dir(a.job)
        _job, bd, ck, _t = load_batch(jd)
        wanted = {s.strip().upper() for s in a.skus.split(",") if s.strip()}
        by = {e["sku"]: e for e in ck["skus"]}
        if not wanted or not wanted <= set(by) or any(not by[s].get("deferred") for s in wanted):
            raise Refused("只能取消本批中已搁置 SKU 的搁置标记")
        for s in wanted:
            by[s].setdefault("deferred_history", []).append({**by[s].pop("deferred"), "undeferred_at_utc": p5p.now_stamp()})
        save_ck(bd, ck)
        summary = make_report(jd)
    return {**describe(jd, summary), "undeferred": sorted(wanted)}


def collector_state() -> bool | None:
    """True = a collector runs, False = none, None = cannot tell (read-only check)."""
    try:
        with collector_guard():
            return False
    except Refused as exc:
        return True if exc.code == EXIT_HUMAN else None


def takeover_preview(jd: Path, sku: str, *, chosen: str | None, accept_fewer: bool, collector_running: bool | None) -> dict[str, Any]:
    _job, bd, ck, tinfo = load_batch(jd)
    target = next((t for t in tinfo["targets"] if t["business_sku"] == sku), None)
    if target is None:
        raise Refused(f"本批没有 SKU {sku}")
    rules, mode, cap = p5f_identity()
    return ptr.preview(bd=bd, ck=ck, target=target, sku=sku, collect_root=PROJECT_ROOT / "artifacts" / "collect_all_runs",
                       job_id=jd.name, p5f_rules=rules, p5f_mode=mode, max_pages_safety=cap, collector_running=collector_running,
                       assess=p5p.assess_run, slot_quality=p5p.slot_quality, chosen=chosen, accept_fewer_pages=accept_fewer)


def cmd_takeover(a: argparse.Namespace) -> dict[str, Any]:
    """R2: read-only preview (default) or execution of a user-chosen, verified run as the SKU's Active Run."""
    sku = (a.sku or "").strip().upper()
    with run_lock():
        jd = job_dir(a.job)
        job, bd, ck, tinfo = load_batch(jd)
        if not a.execute:
            pv = takeover_preview(jd, sku, chosen=a.run, accept_fewer=a.accept_fewer_pages, collector_running=collector_state())
            return {"job_id": job["job_id"], "batch": bd.name, "takeover_preview": pv, "read_only": True,
                    "next_step": "ASK_USER_CHOOSE_RUN" if pv.get("selection_required") else (
                        "ASK_USER_CONFIRM_TAKEOVER" if pv.get("state") == "ready" else "ASK_USER_DECIDE_RECOVERY")}
        if not a.run:
            raise Refused("执行接管必须用 --run 明确指定一条采集；不会自动选择", EXIT_HUMAN, next_step="ASK_USER_CHOOSE_RUN")
        if ck.get("in_flight"):
            raise Refused("本批记录了一个未结束的采集，请先用 report / resume 处理中断，再接管", EXIT_HUMAN)
        target = next((t for t in tinfo["targets"] if t["business_sku"] == sku), None)
        with collector_guard():  # refuses while any collector runs; nothing is changed then
            pv = takeover_preview(jd, sku, chosen=a.run, accept_fewer=a.accept_fewer_pages, collector_running=False)
            if pv.get("state") not in ("ready", "already_active"):
                raise Refused(f"{sku} 不能接管 {a.run}：" + "；".join(pv.get("reasons") or []), EXIT_HUMAN,
                              takeover_preview=pv, next_step="ASK_USER_DECIDE_RECOVERY")
            res = ptr.execute(bd, pv, target=target, write_json=p5p.write_json, stamp=p5p.now_stamp(),
                              accept_run=lambda e, t, rd, collect: p5p.accept_run_result(bd, e, t, rd, collect))
        summary = None if res.get("already") else make_report(jd)  # idempotent repeat: nothing is written at all
    return {**describe(jd, summary), "takeover": res}


def cmd_status(a: argparse.Namespace) -> dict[str, Any]:
    if a.job:
        return describe(job_dir(a.job))
    jobs = []
    if JOBS_ROOT.is_dir():
        for d in sorted((p for p in JOBS_ROOT.iterdir() if p.is_dir() and JOB_ID_RE.match(p.name)), reverse=True):
            try:
                s = describe(d)
            except Refused:
                continue
            jobs.append({k: s[k] for k in ("job_id", "excel_name", "batch", "next_step", "report_html")})
            if len(jobs) == 10:
                break
    return {"ok": True, "jobs": jobs, "access_confirmed": gate_open()}


def cmd_report(a: argparse.Namespace) -> dict[str, Any]:
    with run_lock():
        jd = job_dir(a.job)
        _job, bd, ck, _t = load_batch(jd)
        if ck.get("in_flight"):  # the lock is ours, so that collection is no longer running
            ck["stop_reason"] = ck.get("stop_reason") or f"{ck['in_flight']['sku']}: {recovery.INTERRUPT_SUFFIX}"
            # keep the in-flight record (owner tag) — run-recovery needs it to find the cut-off run
            ck.setdefault("stop_history", []).append({"stop_reason": ck["stop_reason"], "in_flight": ck["in_flight"],
                                                     "detected_at_utc": p5p.now_stamp()})
            ck.pop("in_flight")
            save_ck(bd, ck)
        summary = make_report(jd)
    return describe(jd, summary)


def cmd_replay(a: argparse.Namespace) -> dict[str, Any]:
    """OFFLINE: same parse → screen → band report chain, fed with saved p5f runs."""
    src = read_json(Path(a.from_batch) / "batch_checkpoint.json")
    runs = {e["sku"]: ptr.active_run_dir(e) for e in src["skus"] if (e.get("collect") or {}).get("run_dir")}
    jd = create_job(Path(a.excel), root=OFFLINE_ROOT, mode="offline", skus=a.skus, sheet=a.sheet, red_column=a.red_column)
    _job, bd, ck, tinfo = load_batch(jd)
    first_stop = None
    for e in list(ck["skus"]):
        if e["sku"] not in runs:
            continue
        ck["stop_reason"] = None  # replaying saved evidence: show every SKU's saved result
        ck = p5p.run_batch(bd, tinfo["targets"], collector=None, offline_runs=runs, label=OFFLINE_BANNER,
                           checkpoint=ck, only={e["sku"]})
        first_stop = first_stop or ck.get("stop_reason")
    ck["stop_reason"] = first_stop
    save_ck(bd, ck)
    return describe(jd, make_report(jd))


# ---------------------------------------------------------------- file-operation diagnosis (no JD, no BrowserSkill)


def _op_error(exc: BaseException) -> dict[str, Any]:
    return {"type": type(exc).__name__, "errno": getattr(exc, "errno", None), "winerror": getattr(exc, "winerror", None),
            "strerror": getattr(exc, "strerror", None), "message": str(exc)[:300]}


def cmd_diagnose(a: argparse.Namespace) -> dict[str, Any]:
    """Run the SAME file operations PriceRadar uses for jobs / checkpoints / the access gate, inside the real task root
    (artifacts/workbuddy_jobs/_diagnostics/<stamp>/), and report every result. Never contacts JD, never calls
    BrowserSkill, never changes a job, a checkpoint or the gate state. With --with-real-gate the real access_gate.json
    is rewritten through the normal write path with its own content and verified byte for byte (restored if not)."""
    import platform as _pf
    import shutil as _sh

    ops: list[dict[str, Any]] = []

    def op(name: str, fn: Callable[[], Any], *, expect_error: str | None = None) -> Any:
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
            if rec["ok"]:
                rec["note"] = f"按 Python 规则应报 {expect_error}（正常）"
        ops.append(rec)
        return rec

    with run_lock():
        op("mkdir JOBS_ROOT (parents, exist_ok)", lambda: JOBS_ROOT.mkdir(parents=True, exist_ok=True))
        holder: dict[str, Path] = {}
        op("unique_dir _diagnostics/<stamp>", lambda: holder.__setitem__("d", unique_dir(JOBS_ROOT / "_diagnostics",
                                                                                          p5p.now_stamp())))
        d = holder.get("d")
        if d is None:
            return {"diagnosis": "FAILED_EARLY", "jobs_root": str(JOBS_ROOT), "ops": ops}
        bd = d / "batches" / "batch01"
        # directory layout exactly as create_job / add_batch / run_batch make it
        op("mkdir input (plain, like create_job)", lambda: (d / "input").mkdir())
        op("mkdir batches/batch01 (parents)", lambda: bd.mkdir(parents=True))
        op("mkdir skus (plain, like add_batch)", lambda: (bd / "skus").mkdir())
        op("mkdir logs (plain, like add_batch)", lambda: (bd / "logs").mkdir())
        op("mkdir skus again (parents, exist_ok, like run_batch)", lambda: (bd / "skus").mkdir(parents=True, exist_ok=True))
        op("mkdir logs again (exist_ok, like run_batch)", lambda: (bd / "logs").mkdir(exist_ok=True))
        op("mkdir logs again (plain)", lambda: (bd / "logs").mkdir(), expect_error="FileExistsError")
        op("logs is_dir after repeats", lambda: (bd / "logs").is_dir())
        sample = RUNTIME_SAMPLE_XLSX if RUNTIME_SAMPLE_XLSX.is_file() else None
        if sample:
            op("copy Excel into input (shutil.copy2, like plan)", lambda: str(_sh.copy2(sample, d / "input" / sample.name)))
        # checkpoint: created once, then overwritten repeatedly through p5p.write_json (.tmp + replace)
        ck = bd / "batch_checkpoint.json"
        for i in range(1, 7):
            op(f"write_json batch_checkpoint.json #{i}", lambda i=i: p5p.write_json(ck, {"diagnostic": True, "write": i}))
        op("read back batch_checkpoint.json", lambda: read_json(ck).get("write"))
        # access gate: the same file name and write path as set_gate(), in the diagnostic folder
        g = d / "access_gate.json"
        for i in range(1, 4):
            op(f"write_json access_gate.json #{i}", lambda i=i: p5p.write_json(
                g, {"state": "BLOCKED", "reason": f"diagnostic write {i}", "at_utc": p5p.now_stamp()}))
        op("read back access_gate.json", lambda: read_json(g).get("reason"))
        # p5f's checkpoint writer (same .tmp + replace pattern)
        rd = d / "collect_run"
        for i in range(1, 4):
            op(f"p5f write_json_atomic checkpoint.json #{i}", lambda i=i: p5p_p5f().write_json_atomic(
                rd / "checkpoint.json", {"diagnostic": True, "write": i}))
        # report folder: never overwrites an earlier report
        rep = d / "reports" / p5p.now_stamp()
        op("mkdir report dir (parents, exist_ok=False)", lambda: rep.mkdir(parents=True, exist_ok=False))
        op("write report html", lambda: (rep / "batch_report.html").write_text("<!doctype html><title>diag</title>",
                                                                               encoding="utf-8") and None)
        # lock file in the diagnostic folder: same lock calls as run_lock / collector_guard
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
        op("lock file lock/unlock", lock_cycle)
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
                        real_gate.write_bytes(orig)
                        return "rewritten; bytes differed in formatting → original bytes restored"
                    return "rewritten with identical bytes"
                r = op("rewrite REAL access_gate.json with its own content (write_json)", rewrite)
                gate_result = "ok" if r.get("ok") else "FAILED"
                op("real gate state unchanged", lambda: json.loads(orig.decode("utf-8")).get("state") == gate().get("state"))
        def no_tmp() -> bool:
            left = sorted(p.relative_to(d).as_posix() for p in d.rglob("*.tmp"))
            if left:
                raise RuntimeError(f"残留临时文件 {left}")
            return True
        op("no .tmp left behind", no_tmp)
    failed = [o["op"] for o in ops if not o.get("ok")]
    sc = sys.modules.get("sitecustomize")
    env = {"platform": _pf.platform(), "python": sys.version.split()[0], "python_executable": sys.executable,
           "cwd": os.getcwd(), "sitecustomize": getattr(sc, "__file__", None) if sc else None,
           "workbuddy_env_keys": sorted(k for k in os.environ if "WORKBUDDY" in k.upper() or "CODEBUDDY" in k.upper())}
    out = {"diagnosis": "ALL_OK" if not failed else "FAILURES", "failed_ops": failed, "jobs_root": str(JOBS_ROOT),
           "diagnostic_dir": str(d), "real_gate": gate_result, "environment": env, "ops": ops,
           "note": "只在 _diagnostics 文件夹内写测试文件；没有访问京东，没有调用 BrowserSkill，没有改动任何巡检任务或断点。"}
    p5p.write_json(d / "diagnosis.json", out)
    return out


RUNTIME_SAMPLE_XLSX = PROJECT_ROOT / "samples" / "示例-商品红线监控.xlsx"


_P5F: list[Any] = []


def p5p_p5f() -> Any:
    if not _P5F:
        _P5F.append(_load("p5f_collect_all_links"))
    return _P5F[0]


def console_is_utf8() -> bool:
    """Windows PowerShell decodes our output with the console code page (936 on Chinese Windows).
    macOS / Linux shells read UTF-8 (stdout is reconfigured to UTF-8 in main)."""
    if os.name != "nt":
        return True
    try:
        import ctypes

        return ctypes.windll.kernel32.GetConsoleOutputCP() == 65001
    except (AttributeError, OSError):
        return False


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="PriceRadar WorkBuddy skill entry")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("preflight")
    s.add_argument("--browser")
    for name in ("plan", "replay"):
        s = sub.add_parser(name)
        s.add_argument("--excel", required=True)
        s.add_argument("--skus", required=name == "replay")
        s.add_argument("--sheet")
        s.add_argument("--red-column")
        if name == "replay":
            s.add_argument("--from-batch", required=True)
        else:
            # v4.2.3-p5: new job only; default (omitted) = the conservative p4 settings. Never changes an existing job.
            s.add_argument("--scan-profile", choices=["p4", "fast"], default=None,
                           help="fast = adaptive scrolling (any doubt → the p4 scan); omitted = p4")
            s.add_argument("--nav-strategy", choices=["walk", "jump"], default=None,
                           help="jump = a resumed segment reaches its breakpoint by the pager 「到第 N 页」 (verified; "
                                "unavailable → the walk when it fits, else a safe pause); omitted = walk")
    for name in ("run", "resume"):
        s = sub.add_parser(name)
        s.add_argument("--job", required=True)
        s.add_argument("--browser")
        s.add_argument("--confirm-jd-ok", action="store_true", help="only after the user personally confirmed")
        s.add_argument("--nav-strategy", choices=["walk", "jump", "jump-only"], default=None,
                       help="this command only (overrides the job's setting): jump = reach a breakpoint by the pager "
                            "「到第 N 页」 (verified fallback to the walk); jump-only = jump, and a failed jump pauses (never walks: "
                            "special tests only); omitted = the job's setting (default walk)")
        if name == "resume":
            s.add_argument("--discard-interrupted", action="store_true",
                           help="only on the user's explicit decision: re-collect a refused interrupted SKU from page 1")
            s.add_argument("--fresh-retry", help="comma-separated SKUs: only on the user's explicit decision to start a NEW run "
                                                 "from page 1 (an Attempt Run; the Active Run stays unless the attempt is complete)")
    s = sub.add_parser("next")
    s.add_argument("--job", required=True)
    s.add_argument("--skus")
    for name in ("defer", "undefer"):
        s = sub.add_parser(name)
        s.add_argument("--job", required=True)
        s.add_argument("--skus", required=True)
    s = sub.add_parser("takeover")
    s.add_argument("--job", required=True)
    s.add_argument("--sku", required=True)
    s.add_argument("--run", help="the run the USER chose (from the preview)")
    s.add_argument("--execute", action="store_true", help="only after the user confirmed the preview")
    s.add_argument("--accept-fewer-pages", action="store_true",
                   help="only on the user's explicit decision: switch to a run with fewer confirmed pages")
    sub.add_parser("status").add_argument("--job")
    sub.add_parser("report").add_argument("--job", required=True)
    sub.add_parser("diagnose").add_argument("--with-real-gate", action="store_true",
                                            help="also rewrite the real access_gate.json with its own content")
    a = ap.parse_args(argv)

    try:
        out = globals()[f"cmd_{a.cmd}"](a)
        code = EXIT_HUMAN if out.get("next_step") in ("ASK_USER_THEN_RESUME", "ASK_USER_DECIDE_RECOVERY",
                                                       "ASK_USER_CHOOSE_RUN", "ASK_USER_CONFIRM_TAKEOVER") else EXIT_OK
        out = {"ok": True, **out}
    except Refused as exc:
        code, out = exc.code, {"ok": False, "message": str(exc), **exc.extra}
    except (Exception, SystemExit) as exc:  # noqa: BLE001 — p5n raises SystemExit; the agent still needs a result line
        code, out = EXIT_ERROR, {"ok": False, "message": f"程序异常 {type(exc).__name__}: {str(exc)[:200]}。不要自动重试"}
    # Non-UTF-8 console: \u escapes keep the JSON valid and paths exact whatever the decoding.
    print("PRICERADAR_RESULT=" + json.dumps(out, ensure_ascii=not console_is_utf8(), default=str), flush=True)
    return code


if __name__ == "__main__":
    os.environ["BSK_AUTO_START"] = "0"
    sys.exit(main())
