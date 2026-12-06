"""
P10: entry point for the WorkBuddy skill (uploaded Excel → batches of ≤5 → band report).

No WorkBuddy API is used or assumed. The agent passes a local file path and reads the
PRICERADAR_RESULT=<json> line printed by every command.

  preflight                      read-only environment / browser-connection check
  plan   --excel PATH            new job + first batch (no JD access)
  run    --job ID                collect ONE SKU, then write a new report
  resume --job ID --confirm-jd-ok   after a human finished the check in Chrome
  next   --job ID                plan the next ≤5 SKUs (no JD access)
  defer  --job ID --skus A,B     set unfinished SKUs aside (no JD access)
  status [--job ID]              read-only
  report --job ID                new report from saved data (no JD access)
  replay --excel PATH --skus .. --from-batch DIR   OFFLINE validation on saved p5f runs
  diagnose [--with-real-gate]    file-operation self-test in the data folder (no JD)
  timing-probe [--seconds N] [--report]   how long one WorkBuddy command may run (no JD)
  version                        runtime / data folder facts
  selftest [--only NAME]         shipped offline regressions in an isolated folder (no JD)

macOS v4.2.3-p4: job data lives in PRICERADAR_DATA_DIR (the WorkBuddy workspace, default ~/PriceRadarWork);
the runtime folder is only read. Folders / writes / locks go through priceradar_fsio.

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
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
import priceradar_fsio as fsio  # noqa: E402  macOS v4.2.3-p4
ARTIFACTS_ROOT = fsio.artifacts_root(PROJECT_ROOT)  # <data folder>/artifacts under WorkBuddy
JOBS_ROOT = ARTIFACTS_ROOT / "workbuddy_jobs"
OFFLINE_ROOT = ARTIFACTS_ROOT / "workbuddy_offline_checks"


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

MAX_BATCH = 5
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
    fsio.ensure_dir(JOBS_ROOT)
    p5p.write_json(JOBS_ROOT / "access_gate.json", {"state": state, "reason": reason, "at_utc": p5p.now_stamp()})


@contextmanager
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
        fsio.ensure_dir(JOBS_ROOT)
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
    fsio.make_new_dir(bd / "skus")
    fsio.make_new_dir(bd / "logs")
    save_ck(bd, {
        "batch_id": bd.name, "rules_version": p5p.RULES_VERSION, "label": "WorkBuddy 价格巡检",
        "created_at_utc": p5p.now_stamp(), "mode": job["mode"], "max_pages": MAX_PAGES,
        "search_timeout_seconds": SEARCH_TIMEOUT_S, "stop_reason": None, "retry_queue": [],
        "skus": [{"sku": t["business_sku"], "status": p5p.ST_PENDING, "red_line": str(t["red_line"]),
                  "search_query": t["search_query"]} for t in chosen]})
    job["batches"].append({"id": bd.name, "skus": [t["business_sku"] for t in chosen]})
    p5p.write_json(jd / "job.json", job)


def create_job(excel: Path, *, root: Path, mode: str, skus: str | None = None, sheet: str | None = None,
               red_column: str | None = None) -> Path:
    excel = Path(excel).resolve()
    if excel.suffix.lower() != ".xlsx" or not excel.is_file():
        raise Refused("请提供已上传 .xlsx 文件的本机路径；如果拿不到路径，请用户把文件放进工作空间")
    parsed = upload.parse_upload(excel, sheet=sheet, red_column=red_column)
    if not parsed["ok"]:
        raise Refused(parsed["error"], **{k: parsed[k] for k in ("sheets", "red_columns", "excluded") if parsed.get(k)})
    chosen = pick_next(parsed["targets"], set(), skus)
    sha = parsed["afh_sha256"]
    jd = unique_dir(root, f"{p5p.now_stamp()}_{sha[:8]}")
    fsio.make_new_dir(jd / "input")
    shutil.copyfile(excel, jd / "input" / "upload.xlsx")  # the user's own file is only read
    if upload.afh.sha256_file(jd / "input" / "upload.xlsx") != sha:
        raise Refused("读取期间表格被修改，请保存并关闭后重新发送")
    job = {"job_id": jd.name, "mode": mode, "excel_name": excel.name, "excel_sha256": sha, "input_copy": "upload.xlsx",
           "sheet": parsed["sheet"], "red_column": parsed["red_column"], "targets": parsed["targets"],
           "excluded": parsed["excluded"], "counts": parsed["counts"], "batches": []}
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
    if paused:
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
    out = {
        "job_id": job["job_id"], "batch": bd.name, "mode": job["mode"], "excel_name": job["excel_name"],
        "sheet": job["sheet"], "red_column": job["red_column"], "next_step": step,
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


def live_collect(browser: str, ck: dict[str, Any], owner_tag: str | None = None) -> Any:
    return lambda t, log_dir, **kw: p5p.p5f_collect(t, browser=browser, max_pages=int(ck["max_pages"]),
                                                    timeout_s=int(ck["search_timeout_seconds"]), log_dir=log_dir,
                                                    focus_window=True,
                                                    segment_pages=int(ck.get("segment_pages") or SEGMENT_PAGES),
                                                    segment_seconds=int(ck.get("segment_seconds") or SEGMENT_SECONDS),
                                                    owner_tag=owner_tag, **kw)


def p5f_identity() -> tuple[str, str, int]:
    """p5f RULES_VERSION / MODE / MAX_PAGES_SAFETY read from its source (no collector import)."""
    src = (SCRIPTS_DIR / "p5f_collect_all_links.py").read_text(encoding="utf-8")
    get = lambda k: re.search(rf'^{k} = "?([^"\n]+)"?', src, re.M).group(1).strip()  # noqa: E731
    return get("RULES_VERSION"), get("MODE"), int(get("MAX_PAGES_SAFETY"))


def interrupted_findings(jd: Path, *, collector_running: bool | None) -> list[dict[str, Any]]:
    """Read-only: SKUs whose collector was cut off, and whether its confirmed pages can be adopted."""
    _job, bd, ck, tinfo = load_batch(jd)
    rules, mode, cap = p5f_identity()
    return recovery.inspect(bd, ck, tinfo, collect_root=fsio.artifacts_root(PROJECT_ROOT) / "collect_all_runs", p5f_rules=rules,
                            p5f_mode=mode, max_pages_safety=cap, collector_running=collector_running)


def pause_reason(e: dict[str, Any]) -> str | None:
    """Skill-level stop on top of p5p's own stops: an unexplained failure may be an undetected restriction."""
    if e["status"] == p5p.ST_FAILED and (e.get("collect") or {}).get("timed_out"):
        return f"{e['sku']}: {recovery.TIMEOUT_SUFFIX}"
    if e["status"] == p5p.ST_FAILED and "FilePolicyRefused" in str((e.get("collect") or {}).get("stderr_tail") or ""):
        return f"{e['sku']}: 文件写入被拦截（FILE_POLICY_BLOCKED），请先运行 PR diagnose"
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


def snapshot_before_resume(bd: Path, entry: dict[str, Any]) -> None:
    """p5f resumes inside its run dir and never rewrites a confirmed page. Record the sha256 of every evidence file
    first (v4.2.3-p4: a manifest instead of a full copy — the old copytree exceeded Windows MAX_PATH)."""
    run_dir = (entry.get("collect") or {}).get("run_dir")
    if run_dir and Path(run_dir).is_dir():
        rd = Path(run_dir)
        files = {str(p.relative_to(rd)).replace("\\", "/"): hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in sorted(rd.rglob("*")) if p.is_file()}
        dest = bd / "pre_resume_runs"
        fsio.ensure_dir(dest)
        p5p.write_json(dest / f"{entry['sku']}_{p5p.now_stamp()}.json",
                       {"run_id": rd.name, "run_dir": str(rd), "files": files})


def collect_one(jd: Path, browser: str) -> dict[str, Any]:
    """Exactly one SKU. The caller holds the lock and has checked gate, pause and browser."""
    job, bd, ck, tinfo = load_batch(jd)
    queue = list(ck.get("retry_queue") or [])
    entry = next((e for e in ck["skus"]
                  if not e.get("deferred") and (e["status"] == p5p.ST_PENDING or e["sku"] in queue)), None)
    if entry is None:
        return make_report(jd)
    sku = entry["sku"]
    retry = entry["status"] != p5p.ST_PENDING
    if retry and entry["status"] == p5p.ST_PARTIAL:
        snapshot_before_resume(bd, entry)
    before_pages = int(entry.get("pages_confirmed") or 0) if entry["status"] == p5p.ST_PARTIAL else 0
    owner_tag = f"{job['job_id']}:{bd.name}:{sku}:{secrets.token_hex(4)}"  # identifies the p5f run if this call is killed
    ck["in_flight"] = {"sku": sku, "at_utc": p5p.now_stamp(), "owner_tag": owner_tag}
    save_ck(bd, ck)
    make_report(jd)
    set_gate("IN_FLIGHT", f"{job['job_id']} {sku} 采集中；若中断则须再次确认")

    ck = p5p.run_batch(bd, tinfo["targets"], collector=live_collect(browser, ck, owner_tag), label=ck.get("label", ""),
                       checkpoint=ck, limit=1, resume_partial=retry, retry_stopped=retry, only={sku})
    entry = next(e for e in ck["skus"] if e["sku"] == sku)
    ck.pop("in_flight", None)
    ck["retry_queue"] = [s for s in queue if s != sku]
    if entry.get("segment_continue") and entry["status"] == p5p.ST_PARTIAL and not ck.get("stop_reason"):
        if int(entry.get("pages_confirmed") or 0) > before_pages:
            ck["retry_queue"] = [sku] + ck["retry_queue"]  # same SKU first: strictly serial, one SKU at a time
        else:
            ck["stop_reason"] = f"{sku}: 分段采集没有新增确认页面，已暂停"
    if not ck.get("stop_reason"):
        ck["stop_reason"] = pause_reason(entry)
    save_ck(bd, ck)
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
    jd = create_job(Path(a.excel), root=JOBS_ROOT, mode="live", skus=a.skus, sheet=a.sheet, red_column=a.red_column)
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
            summary = collect_one(jd, browser)
    return describe(jd, summary)


def cmd_resume(a: argparse.Namespace) -> dict[str, Any]:
    with run_lock():
        jd = job_dir(a.job)
        job, bd, ck, _t = load_batch(jd)
        if job["mode"] != "live":
            raise Refused("离线回放任务不能用于现场采集")
        queue = [e["sku"] for e in ck["skus"]
                 if p5p.resume_action(e, resume_partial=True, retry_stopped=True) in ("resume", "fresh_retry")]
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
                if f["state"] in ("adoptable", "already_adopted"):
                    adopted.append(recovery.adopt(bd, f, write_json=p5p.write_json, stamp=p5p.now_stamp()))
            if adopted:
                job, bd, ck, _t = load_batch(jd)
                queue = [e["sku"] for e in ck["skus"]
                         if p5p.resume_action(e, resume_partial=True, retry_stopped=True) in ("resume", "fresh_retry")]
            ck.setdefault("stop_history", []).append(
                {"stop_reason": ck.get("stop_reason"), "in_flight": ck.get("in_flight"), "cleared_at_utc": p5p.now_stamp(),
                 "user_confirmed_jd_ok": True})
            ck["stop_reason"] = None
            ck.pop("in_flight", None)
            ck["retry_queue"] = queue
            save_ck(bd, ck)
            summary = collect_one(jd, browser)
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
    runs = {e["sku"]: Path(e["collect"]["run_dir"]) for e in src["skus"] if (e.get("collect") or {}).get("run_dir")}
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
    for name in ("run", "resume"):
        s = sub.add_parser(name)
        s.add_argument("--job", required=True)
        s.add_argument("--browser")
        s.add_argument("--confirm-jd-ok", action="store_true", help="only after the user personally confirmed")
        if name == "resume":
            s.add_argument("--discard-interrupted", action="store_true",
                           help="only on the user's explicit decision: re-collect a refused interrupted SKU from page 1")
    s = sub.add_parser("next")
    s.add_argument("--job", required=True)
    s.add_argument("--skus")
    s = sub.add_parser("defer")
    s.add_argument("--job", required=True)
    s.add_argument("--skus", required=True)
    sub.add_parser("status").add_argument("--job")
    sub.add_parser("report").add_argument("--job", required=True)
    sub.add_parser("diagnose").add_argument("--with-real-gate", action="store_true",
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
    # Non-UTF-8 console: \u escapes keep the JSON valid and paths exact whatever the decoding.
    print("PRICERADAR_RESULT=" + json.dumps(out, ensure_ascii=not console_is_utf8(), default=str), flush=True)
    return code


if __name__ == "__main__":
    os.environ["BSK_AUTO_START"] = "0"
    sys.exit(main())
