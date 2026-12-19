"""
Run pointer protection, pause classification and safe recovery decisions (run-pointer-v1, v4.2.3-p5 R1/R2).

Real failure behind this module (job 20261203T125453Z_ff8bc81a, SKU B913AC): three PAUSED p5f runs with 9 / 10 / 8
confirmed pages existed, but every「继续」treated the BrowserSkill pause like an access stop and started a NEW run from
page 1 (fresh_retry). The last one (20261206T143033Z_collect_c16ba8) failed to navigate, and because the batch entry
was overwritten as soon as the collector returned, the SKU then pointed at an empty run: 0 pages, while 10 confirmed
pages sat in 20261205T095358Z_collect_78644f.

Model
  Active Run   the SKU entry's own result fields (status, p5f_run_id, collect.run_dir, pages_confirmed, screen …) and
               `entry["active_run"]`. Every report number (pages, products, candidates, review rows) comes from it.
  Attempt Run  a NEW p5f run started while the SKU already has confirmed pages somewhere (fresh retry, explicitly
               authorized by the user). It is recorded in `entry["attempt_runs"]` and never touches the active fields
               unless it is promoted: COMPLETE, verified, quality gates passed. Anything else keeps the Active Run.
  History      `entry["attempts"]` (legacy name): earlier active results that were replaced. Kept as evidence.

A takeover (`PR takeover`) makes ONE verified run — history, attempt or a run discovered by this SKU's owner tag —
the Active Run, on the user's explicit choice. Preview is read-only; execution is atomic (backup, rollback,
idempotent). Several valid candidates are never resolved automatically.

Crash consistency (switch journal): every change of the files behind a SKU's report (takeover, Attempt Run
promotion, a resume that archives the candidates file) first writes `recovery/switch_journal_<SKU>.json` with the
checkpoint's sha256 and backups. The checkpoint write is the commit point (it is atomic: temp file + replace). If the
process is killed in between, the next locked PriceRadar command finds the journal: checkpoint unchanged -> the
candidates side is rolled back to the committed checkpoint; checkpoint changed -> the switch had committed and only
the journal is removed. Read-only commands only report a pending journal.

Nothing here contacts JD or BrowserSkill, and no run directory is ever modified.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

RULES_VERSION = "run-pointer-v1"
# Same set as p5_bsk_runtime.CONFIRMED_PAGE_LOADS (a pager-less single page is a confirmed load).
CONFIRMED_PAGE_LOADS = frozenset({"CONFIRMED", "CONFIRMED_SINGLE_PAGE_NO_PAGER"})
RUN_ID_RE = re.compile(r"^\d{8}T\d{6}Z_collect_[0-9a-f]{6}$")

# batch-entry statuses (same strings as p5p_fast_price_batch; asserted there)
ST_PENDING, ST_COMPLETE, ST_PARTIAL, ST_STOPPED, ST_FAILED = "NOT_RUN", "COMPLETE", "PARTIAL", "STOPPED_ACCESS", "FAILED"
SEGMENT_STOP, SEGMENT_TOO_DEEP, PAGE_BUDGET = "SEGMENT_LIMIT", "SEGMENT_RESUME_TOO_DEEP", "HIT_PAGE_BUDGET"
ACCESS_STOPS = {"SEARCH_RESTRICTED", "LOGIN_REQUIRED", "VERIFICATION_REQUIRED"}
PAGE_DYNAMIC_STOPS = {"BSK_OBSERVATION_STALE", "PROMO_MODAL_TIMEOUT", "NO_PROGRESS"}
# BrowserSkill control / session / navigation (p5_bsk_runtime.BSK_CONTROL_STOP_REASONS minus the page-dynamic two)
BSK_CONTROL_STOPS = {"BSK_PERMISSION_DENIED", "BSK_SYNC_FAILED", "BSK_COOPERATION_SYNC_FAILED", "BSK_HUMAN_CONTROL", "BSK_SESSION_ENDED",
                     "BSK_TASK_TAB_CHANGED", "BSK_NAVIGATION_UNCERTAIN", "BSK_PAGE_LOAD_FAILED", "BSK_NAVIGATION_FAILED",
                     "TAB_HIDDEN", "INTERRUPTED_ADOPTED"}
FINAL_RUN_STATUSES = {"PAUSED", "PARTIAL", "DONE"}   # written by p5f's own finalize
COMPLETE_RUN_STATUSES = {"DONE"}                    # an Attempt Run may only be promoted from a finished run
RESUMABLE_RUN_STATUSES = {"PAUSED", "PARTIAL"}
OPEN_RUN_STATUSES = {"RUNNING", "INTERRUPTED"}       # killed collector; resumable only after a run-recovery-v1 adoption

# pause categories
CAT_NOT_STARTED = "NOT_STARTED"
CAT_COMPLETE = "COMPLETE"
CAT_SEGMENT = "NORMAL_SEGMENT"          # a segment end: continue with the next `PR run`
CAT_PAGE_DYNAMIC = "PAGE_DYNAMIC"       # page kept changing, promo popup, page turn not confirmed
CAT_BSK_CONTROL = "BSK_CONTROL"         # BrowserSkill control / session / navigation, hidden tab, killed collector
CAT_JD_VERIFICATION = "JD_VERIFICATION"  # JD verification, login, restriction, redirect off the search page
CAT_BUDGET = "PAGE_BUDGET"
CAT_UNRECOVERABLE = "UNRECOVERABLE"
CAT_ZH = {CAT_NOT_STARTED: "未开始", CAT_COMPLETE: "已完整覆盖", CAT_SEGMENT: "正常分段", CAT_PAGE_DYNAMIC: "普通页面动态变化",
          CAT_BSK_CONTROL: "BrowserSkill 控制类异常", CAT_JD_VERIFICATION: "京东安全验证 / 登录 / 访问限制",
          CAT_BUDGET: "达到页数上限", CAT_UNRECOVERABLE: "不可恢复（身份或数据问题）"}

# decision codes
D_START = "START_FRESH"
D_CONTINUE = "CONTINUE_SEGMENT"
D_RESUME = "RESUME_ACTIVE_RUN"
D_DONE = "ALREADY_COMPLETE"
D_DEFERRED = "DEFERRED"
D_BUDGET = "PAGE_BUDGET_REACHED"
D_WAIT_CONFIRM = "WAIT_USER_CONFIRM"
D_FRESH_AUTH = "FRESH_RETRY_AUTHORIZED"
D_CONTINUE_ATTEMPT = "CONTINUE_ATTEMPT_RUN"
B_HISTORY = "BLOCKED_HISTORY_SELECTION_REQUIRED"
B_CHECKPOINT = "BLOCKED_CHECKPOINT_INVALID"
B_IDENTITY = "BLOCKED_IDENTITY_MISMATCH"
B_NO_RUN = "BLOCKED_NO_RESUMABLE_RUN"
BLOCKED_CODES = {B_HISTORY, B_CHECKPOINT, B_IDENTITY, B_NO_RUN}

# keys that describe ONE run's verdict (p5p.assess_run). They are cleared before a new verdict is applied, so a
# field of an earlier verdict (e.g. segment_continue of the previous segment) can never survive into a later one.
VERDICT_KEYS = ("p5f_run_id", "query", "pages_confirmed", "pages_visited", "total_pages_hint", "integrity", "stop_reason",
                "incomplete_reasons", "budget_hit", "card_price_capture", "checkpoint_status", "next_page_to_collect",
                "started_at_utc", "ended_at_utc", "hidden_tab_pages", "overlap_risk_pages", "collected_unconfirmed_pages",
                "transient_ids_total", "coverage_warning", "pages_confirmed_reliable", "user_coverage_note",
                "search_keyword_input", "non_search_hosts", "search_box_check", "search_query_check",
                "bsk_control_failure", "segment_continue", "segment_too_deep", "resume_risk", "reason", "status")
RESULT_KEYS = ("screen", "p5n_report_dir", "slot_quality", "extraction_rates")
SNAPSHOT_KEYS = ("status", "reason", "p5f_run_id", "collect", "pages_confirmed", "total_pages_hint", "screen",
                 "p5n_report_dir", "finished_at_utc", "stop_reason", "next_page_to_collect")


def now_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _read(p: Path) -> Any:
    return json.loads(Path(p).read_text(encoding="utf-8"))


def _sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def money(v: Any) -> str:
    from decimal import Decimal, InvalidOperation
    try:
        return str(Decimal(str(v)).quantize(Decimal("0.01")))
    except (InvalidOperation, ValueError):
        return str(v)



def _load_paths():
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location("priceradar_paths", Path(__file__).with_name("priceradar_paths.py"))
    _m = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_m)
    return _m


rpaths = _load_paths()  # paths-v1: recorded paths resolve inside THIS runtime


# ---------------------------------------------------------------- run chain of one SKU entry


def active_run_id(entry: dict[str, Any]) -> str | None:
    rd = (entry.get("collect") or {}).get("run_dir")
    return entry.get("p5f_run_id") or (Path(rd).name if rd else None)


def active_run_dir(entry: dict[str, Any]) -> Path | None:
    rd = (entry.get("collect") or {}).get("run_dir")
    return rpaths.localize(rd) if rd else None


def chain(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """Every run this SKU entry has recorded: active first, then history (`attempts`), then attempt runs.
    One row per run id (the last record of a run wins for its pages)."""
    out: dict[str, dict[str, Any]] = {}

    def add(role: str, rec: dict[str, Any]) -> None:
        rd = (rec.get("collect") or {}).get("run_dir") or rec.get("run_dir")
        rd = str(rpaths.localize(rd)) if rd else rd
        rid = rec.get("p5f_run_id") or rec.get("run_id") or (Path(rd).name if rd else None)
        if not rid:
            return
        row = out.setdefault(rid, {"run_id": rid, "run_dir": rd, "roles": []})
        if role not in row["roles"]:
            row["roles"].append(role)
        row["run_dir"] = row["run_dir"] or rd
        row["pages_confirmed"] = int(rec.get("pages_confirmed") or 0)
        row["status"] = rec.get("status")
        row["stop_reason"] = rec.get("stop_reason")

    if entry.get("status") != ST_PENDING:
        add("active", entry)
    for a in entry.get("attempts") or []:
        add("history", a)
    for a in entry.get("attempt_runs") or []:
        add("attempt", a)
    return list(out.values())


def history_with_pages(entry: dict[str, Any]) -> list[dict[str, Any]]:
    act = active_run_id(entry)
    return [r for r in chain(entry) if r["run_id"] != act and r.get("pages_confirmed", 0) > 0]


def has_confirmed_coverage(entry: dict[str, Any]) -> bool:
    """True when any run of this SKU (active or recorded) has confirmed pages: a new run is then an Attempt Run."""
    return any(r.get("pages_confirmed", 0) > 0 for r in chain(entry))


# ---------------------------------------------------------------- R1: pause classification and decision matrix


def classify(entry: dict[str, Any]) -> tuple[str, str]:
    """(category, technical stop) of a SKU entry's current Active Run."""
    st = entry.get("status")
    stop = str(entry.get("stop_reason") or "")
    if st == ST_PENDING:
        return CAT_NOT_STARTED, ""
    if st == ST_COMPLETE:
        return CAT_COMPLETE, stop
    if entry.get("search_query_check") == "QUERY_MISMATCH" or entry.get("search_box_check") == "SEARCH_BOX_MISMATCH":
        return CAT_UNRECOVERABLE, "SEARCH_CONTEXT_MISMATCH"
    if entry.get("non_search_hosts") or stop in ACCESS_STOPS:
        return CAT_JD_VERIFICATION, stop or "NON_SEARCH_HOST"
    if stop in (SEGMENT_STOP, SEGMENT_TOO_DEEP):
        return CAT_SEGMENT, stop
    if stop == PAGE_BUDGET:
        return CAT_BUDGET, stop
    if stop in PAGE_DYNAMIC_STOPS or stop.startswith("page_turn_unconfirmed"):
        return CAT_PAGE_DYNAMIC, stop
    if stop in BSK_CONTROL_STOPS or (entry.get("collect") or {}).get("timed_out") or str(entry.get("reason") or "").startswith("采集进程"):
        return CAT_BSK_CONTROL, stop or "COLLECTOR_INTERRUPTED"
    if st == ST_FAILED:
        return CAT_BSK_CONTROL, stop or "COLLECTOR_FAILED"
    return CAT_PAGE_DYNAMIC, stop or "PARTIAL"


def adopted_interrupted(entry: dict[str, Any]) -> bool:
    """The Active Run is a killed collector's run that run-recovery-v1 verified and adopted (its lock was retired)."""
    return bool(entry.get("adopted")) and (entry.get("adopted") or {}).get("run_id") == active_run_id(entry)


def run_static_check(run_dir: Path | None, *, for_resume: bool = True, allow_open: bool = False) -> dict[str, Any]:
    """Cheap read-only look at a run's own checkpoint: can p5f continue it in place?"""
    if not run_dir:
        return {"ok": False, "reasons": ["任务没有登记采集目录"]}
    rd = Path(run_dir)
    cp = rd / "checkpoint.json"
    try:
        c = _read(cp)
    except (OSError, ValueError) as exc:
        return {"ok": False, "reasons": [f"采集断点缺失或不可读（{type(exc).__name__}）"]}
    reasons = []
    done = list(c.get("pages_completed") or [])
    k = len(done)
    nxt, mx = int(c.get("next_page_to_collect") or 0), int(c.get("max_pages") or 0)
    if done != list(range(1, k + 1)):
        reasons.append(f"已确认页面不连续：{done}")
    if nxt != k + 1:
        reasons.append(f"下一页 {nxt} 与已确认页数 {k} 不衔接")
    if c.get("status") not in RESUMABLE_RUN_STATUSES | (OPEN_RUN_STATUSES if allow_open else set()):
        reasons.append(f"采集断点状态为 {c.get('status')}，不是已正常暂停的运行")
    if for_resume and (str(c.get("stop_reason")) == PAGE_BUDGET or nxt > mx):
        reasons.append("已到页数上限，没有可续采的页面")
    if (rd / "collect.lock").exists():
        reasons.append("采集目录里残留 collect.lock（运行未正常结束）")
    return {"ok": not reasons, "reasons": reasons, "pages_confirmed": k, "next_page": nxt, "max_pages": mx,
            "run_status": c.get("status"), "run_stop": c.get("stop_reason")}


def decide(entry: dict[str, Any], *, resume_partial: bool = True, retry_stopped: bool = True,
           allow_fresh_retry: bool = False) -> dict[str, Any]:
    """The recovery decision for one SKU entry. `action` is what run_batch may do: fresh / resume / fresh_retry / None.

    resume_partial / retry_stopped: the caller's authority (PARTIAL continuation; STOPPED / FAILED after the user
    confirmed JD search works). allow_fresh_retry: the user explicitly asked to re-collect this SKU from page 1
    (never implied by anything else)."""
    sku = entry.get("sku")
    cat, stop = classify(entry)
    act = {"run_id": active_run_id(entry), "pages_confirmed": int(entry.get("pages_confirmed") or 0),
           "next_page": entry.get("next_page_to_collect"), "status": entry.get("status"), "stop_reason": entry.get("stop_reason")}
    hist = history_with_pages(entry)
    base = {"sku": sku, "status": entry.get("status"), "category": cat, "category_zh": CAT_ZH[cat], "stop": stop,
            "active_run": act, "history_runs_with_pages": [{k: r.get(k) for k in ("run_id", "pages_confirmed", "roles")} for r in hist],
            "human_verification": cat == CAT_JD_VERIFICATION, "blocked": False, "needs_user": False}

    def out(action: str | None, code: str, msg: str, **kw: Any) -> dict[str, Any]:
        d = {**base, "action": action, "code": code, "message_zh": msg, **kw}
        d["blocked"] = code in BLOCKED_CODES and action is None
        d["needs_user"] = d["blocked"] or code == D_WAIT_CONFIRM
        return d

    if entry.get("deferred"):
        return out(None, D_DEFERRED, "已按要求搁置：不会采集；取消搁置后再按本矩阵判断")
    if cat == CAT_NOT_STARTED:
        return out("fresh", D_START, "尚未采集：正常开始（第 1 页）")
    if cat == CAT_COMPLETE:
        return out(None, D_DONE, "已完整覆盖：不会重采")
    fresh = ("fresh_retry", D_FRESH_AUTH, "用户已明确授权：新建一次采集尝试（从第 1 页）；原有效采集保留，"
             "新尝试只有完整覆盖并通过校验才会替换它") if allow_fresh_retry else None
    st = entry.get("status")
    authorized = retry_stopped if st in (ST_STOPPED, ST_FAILED) else resume_partial
    att = entry.get("attempt_in_progress")
    if att and authorized and not fresh:
        return out("continue_attempt", D_CONTINUE_ATTEMPT,
                   f"新采集尝试 {att.get('run_id')} 分段进行中（已确认 {att.get('pages_confirmed') or 0} 页）：继续这次尝试；"
                   f"原有效采集 {act['run_id']}（{act['pages_confirmed']} 页）保持不变，直到尝试完整覆盖并通过校验",
                   next_page=int(att.get("pages_confirmed") or 0) + 1)
    if fresh:
        # the user's explicit decision wins over an in-place resume; it runs as a protected Attempt Run
        return out(*fresh)
    if cat == CAT_UNRECOVERABLE:
        return out(None, B_IDENTITY, "采集结果的搜索上下文与本 SKU 不一致：不能续采，等待用户决定"
                   "（接管其他已校验的采集，或明确授权重新采集）")
    if st == ST_PARTIAL and not resume_partial:
        return out(None, D_WAIT_CONFIRM, "部分覆盖：等待继续指令")
    if st in (ST_STOPPED, ST_FAILED) and not retry_stopped:
        return out(None, D_WAIT_CONFIRM, "已暂停：需要用户确认后才能恢复"
                   + ("（先由用户本人在 Chrome 中完成京东验证 / 登录）" if cat == CAT_JD_VERIFICATION else ""))
    if act["pages_confirmed"] == 0 and hist and st != ST_PARTIAL:
        return out(None, B_HISTORY, f"当前任务指向的采集没有确认页面，但本 SKU 有 {len(hist)} 条带确认页面的历史采集："
                   "不会自动选择，也不会从第 1 页重采；请用户在接管预览中明确指定一条", candidates=len(hist))
    chk = run_static_check(active_run_dir(entry), allow_open=adopted_interrupted(entry))
    if cat == CAT_BUDGET or (not chk["ok"] and chk.get("run_stop") == PAGE_BUDGET):
        return out(None, D_BUDGET, "已到页数上限：不再续采")
    if chk["ok"]:
        nxt = chk["next_page"]
        if cat == CAT_SEGMENT and st == ST_PARTIAL:
            return out("resume", D_CONTINUE, f"正常分段：同一采集从第 {nxt} 页继续", next_page=nxt)
        tail = ("；京东验证类暂停须用户本人先完成验证并明确确认" if cat == CAT_JD_VERIFICATION else "")
        return out("resume", D_RESUME, f"{CAT_ZH[cat]}：复用原有效采集 {act['run_id']}，从第 {nxt} 页继续"
                   f"（已确认的 {chk['pages_confirmed']} 页不重采）{tail}", next_page=nxt)
    code = B_NO_RUN if not active_run_dir(entry) else B_CHECKPOINT
    return out(None, code, "原有效采集无法续采：" + "；".join(chk["reasons"]) + "。不会自动重新采集，等待用户决定"
               "（接管其他已校验的采集，或明确授权重新采集）", checkpoint_reasons=chk["reasons"])


def decision_matrix() -> list[dict[str, str]]:
    """Human-readable matrix (also printed by the regression test)."""
    return [
        {"category": CAT_NOT_STARTED, "condition": "NOT_RUN", "action": "fresh", "code": D_START},
        {"category": CAT_SEGMENT, "condition": "SEGMENT_LIMIT + 断点可续", "action": "resume（同一 run）", "code": D_CONTINUE},
        {"category": CAT_PAGE_DYNAMIC, "condition": "BSK_OBSERVATION_STALE / PROMO_MODAL_TIMEOUT / NO_PROGRESS / 翻页未确认 + 断点可续 + 用户确认",
         "action": "resume（同一 run）", "code": D_RESUME},
        {"category": CAT_BSK_CONTROL, "condition": "BSK 导航/同步/会话/人工接管/标签页/隐藏/进程中断 + 断点可续 + 用户确认",
         "action": "resume（同一 run；中断先走 run-recovery-v1 接管）", "code": D_RESUME},
        {"category": CAT_JD_VERIFICATION, "condition": "验证码/滑块/登录/访问限制/重定向；用户本人完成验证并确认",
         "action": "resume（同一 run，停止页重采）", "code": D_RESUME},
        {"category": "任意暂停", "condition": "当前 run 0 页且存在带确认页的历史 run", "action": "阻断，等待用户在接管预览中指定",
         "code": B_HISTORY},
        {"category": "任意暂停", "condition": "断点缺失/损坏/不连续/残留锁", "action": "阻断，等待用户决定", "code": B_CHECKPOINT},
        {"category": CAT_UNRECOVERABLE, "condition": "搜索上下文与 SKU 不一致", "action": "阻断，等待用户决定", "code": B_IDENTITY},
        {"category": "任意（含阻断）", "condition": "用户以 --fresh-retry 明确授权", "action": "fresh_retry = Attempt Run（不替换有效 run，除非完整覆盖并通过校验）",
         "code": D_FRESH_AUTH},
        {"category": "Attempt Run 分段中", "condition": "新尝试在分段上限处结束", "action": "continue_attempt（续同一尝试 run；有效 run 不变）",
         "code": D_CONTINUE_ATTEMPT},
        {"category": CAT_COMPLETE, "condition": "COMPLETE", "action": "不重采", "code": D_DONE},
        {"category": CAT_BUDGET, "condition": "HIT_PAGE_BUDGET", "action": "不续采", "code": D_BUDGET},
        {"category": "任意", "condition": "已搁置", "action": "不采集", "code": D_DEFERRED},
    ]


# ---------------------------------------------------------------- verification of one run (resume / takeover)


def owner_prefix(job_id: str, batch_id: str, sku: str) -> str:
    return f"{job_id}:{batch_id}:{sku}:"


def run_owner_tags(c: dict[str, Any]) -> list[str]:
    tags = [c.get("owner_tag")] + [s.get("owner_tag") for s in c.get("resume_segments") or []]
    return [t for t in tags if t]


def verify_run(run_dir: Path, *, purpose: str, collect_root: Path, ck: dict[str, Any], sku: str, target: dict[str, Any],
               job_id: str, batch_id: str, p5f_rules: str, p5f_mode: str, max_pages_safety: int,
               collector_running: bool | None, slot_quality: Callable[[Path], dict[str, Any]] | None = None,
               min_extraction: float = 0.95) -> dict[str, Any]:
    """Structured read-only verification. purpose = "resume" (continue the Active Run in place), "takeover"
    (make this run the Active Run) or "promote" (an Attempt Run replaces the Active Run automatically: everything a
    takeover checks, plus the original full-coverage standard - finished run, last page reached, p5f integrity
    COMPLETE). Returns {ok, reasons, identity[], integrity[], facts}."""
    entry = next(e for e in ck["skus"] if e["sku"] == sku)
    identity: list[dict[str, Any]] = []
    integrity: list[dict[str, Any]] = []

    def chk(lst: list, name: str, ok: bool, detail: Any = "") -> bool:
        lst.append({"check": name, "ok": bool(ok), "detail": "" if ok else str(detail)})
        return bool(ok)

    facts: dict[str, Any] = {"run_id": Path(run_dir).name, "run_dir": str(run_dir)}
    if collector_running is None:
        chk(integrity, "没有正在运行的采集进程", False, "无法确认是否还有采集进程在运行")
    else:
        chk(integrity, "没有正在运行的采集进程", not collector_running, "仍有采集进程在运行")
    try:
        inside = Path(run_dir).resolve().parent == Path(collect_root).resolve()
    except OSError:
        inside = False
    if not chk(identity, "采集目录在本运行包 collect_all_runs 下且编号合法", inside and RUN_ID_RE.match(Path(run_dir).name),
               f"{run_dir}"):
        return _verdict(identity, integrity, facts)
    try:
        c = _read(Path(run_dir) / "checkpoint.json")
    except (OSError, ValueError) as exc:
        chk(integrity, "采集断点可读", False, f"{type(exc).__name__}")
        return _verdict(identity, integrity, facts)
    chk(integrity, "采集断点可读", True)
    facts["checkpoint"] = {k: c.get(k) for k in ("run_id", "status", "stop_reason", "query", "expected_model", "rules_version",
                                                 "mode", "backend", "max_pages", "scan_profile", "next_page_to_collect",
                                                 "created_at_utc", "updated_at_utc", "owner_tag")}
    chk(identity, "断点运行编号与目录名一致", c.get("run_id") == Path(run_dir).name, c.get("run_id"))
    chk(identity, "搜索词与本 SKU 一致", (c.get("query") or "") == entry.get("search_query"),
        f"采集 {c.get('query')!r}，任务 {entry.get('search_query')!r}")
    exp = target.get("expected_model")
    chk(identity, "期望型号一致", not (c.get("expected_model") and exp) or str(c["expected_model"]).upper() == str(exp).upper(),
        f"采集 {c.get('expected_model')}，任务 {exp}")
    chk(identity, "SKU 红线与表格快照一致", money(entry.get("red_line")) == money(target.get("red_line")),
        f"任务 {entry.get('red_line')}，表格 {target.get('red_line')}")
    chk(identity, "采集规则版本与模式一致", c.get("rules_version") == p5f_rules and c.get("mode") == p5f_mode,
        f"{c.get('mode')} / {c.get('rules_version')}，当前 {p5f_mode} / {p5f_rules}")
    chk(identity, "采集后端为 BrowserSkill", c.get("backend") == "bsk", c.get("backend"))
    run_prof, job_prof = c.get("scan_profile") or "p4", ck.get("scan_profile") or "p4"
    chk(identity, "扫描模式一致", run_prof == job_prof, f"采集 {run_prof}，任务 {job_prof}")
    chk(identity, "排序模式为默认排序", (c.get("sort") or "default") == (ck.get("sort") or "default"),
        f"采集 {c.get('sort')}，任务 {ck.get('sort')}")
    mx = int(c.get("max_pages") or 0)
    chk(identity, "页数上限一致", mx == int(ck.get("max_pages") or 0) and mx <= max_pages_safety,
        f"采集 {c.get('max_pages')}，任务 {ck.get('max_pages')}")
    tags = run_owner_tags(c)
    prefix = owner_prefix(job_id, batch_id, sku)
    registered = Path(run_dir).name in {r["run_id"] for r in chain(entry)}
    by_tag = any(t.startswith(prefix) for t in tags)
    foreign = [t for t in tags if not t.startswith(prefix)]
    chk(identity, "运行属于本任务本 SKU（调用标识或任务登记）", (by_tag or registered) and not foreign,
        f"调用标识 {tags}，任务登记 {registered}")
    others = set()
    for e in ck["skus"]:
        if e["sku"] != sku:
            others |= {r["run_id"] for r in chain(e)}
    chk(identity, "没有登记在其他 SKU 名下", Path(run_dir).name not in others, "该采集目录已登记在其他 SKU 名下")

    status = c.get("status")
    allowed = (RESUMABLE_RUN_STATUSES if purpose == "resume" else COMPLETE_RUN_STATUSES if purpose == "promote"
               else FINAL_RUN_STATUSES)
    if purpose == "resume" and adopted_interrupted(entry) and Path(run_dir).name == active_run_id(entry):
        allowed = allowed | OPEN_RUN_STATUSES  # verified and adopted by run-recovery-v1 (lock retired, kept as evidence)
    chk(integrity, "运行已正常结束（暂停/部分/完成）", status in allowed,
        f"状态 {status}" + ("（未正常结束：请走中断接管）" if status in ("RUNNING", "INTERRUPTED") else ""))
    chk(integrity, "没有残留 collect.lock", not (Path(run_dir) / "collect.lock").exists(), "采集目录里残留 collect.lock")
    done = list(c.get("pages_completed") or [])
    k = len(done)
    facts["pages_completed"] = done
    chk(integrity, "已确认页面从第 1 页连续", done == list(range(1, k + 1)), done)
    if purpose in ("takeover", "promote"):
        chk(integrity, "至少有 1 个确认页面", k >= 1, "没有确认页面，不值得接管")
    nxt = int(c.get("next_page_to_collect") or 0)
    chk(integrity, "断点下一页与已确认页数衔接", nxt == k + 1, f"下一页 {nxt}，已确认 {k}")
    if purpose == "resume":
        chk(integrity, "仍有可续采的页面", nxt <= mx and str(c.get("stop_reason")) != PAGE_BUDGET, "已到页数上限")
    try:
        summary = {int(p["page"]): p for p in _read(Path(run_dir) / "pages_summary.json")} if (Path(run_dir) / "pages_summary.json").exists() else {}
        occ = _read(Path(run_dir) / "occurrences.json") if (Path(run_dir) / "occurrences.json").exists() else []
        card_occ = _read(Path(run_dir) / "card_occurrences.json") if (Path(run_dir) / "card_occurrences.json").exists() else []
    except (OSError, ValueError, KeyError, TypeError) as exc:
        chk(integrity, "采集汇总文件可读", False, type(exc).__name__)
        return _verdict(identity, integrity, facts)
    # the stop page of a pause (k+1) may be in the summary as NOT confirmed evidence: p5f records a JD restriction /
    # verification page there (load_status SEARCH_RESTRICTED, 0 rows; real runs since 20261026). It is never counted.
    extra = sorted(set(summary) - set(done))
    stop_ev = [n for n in extra if n == k + 1 and summary[n].get("page_load_coverage") not in CONFIRMED_PAGE_LOADS
               and not int(summary[n].get("new_global") or 0)]
    chk(integrity, "页面汇总与已确认页面一致（停止页只能作为未确认证据）", set(done) <= set(summary) and extra == stop_ev,
        f"汇总 {sorted(summary)}，确认 {done}")
    facts["stop_page_in_summary"] = stop_ev[0] if stop_ev else None
    occ_per: dict[int, int] = {}
    for o in occ:
        occ_per[int(o.get("page") or 0)] = occ_per.get(int(o.get("page") or 0), 0) + 1
    chk(integrity, "商品记录只来自已确认页面", not set(occ_per) - set(done), sorted(set(occ_per) - set(done)))
    stray = sorted({int(o.get("page") or 0) for o in card_occ if not o.get("page_not_counted")} - set(done))
    chk(integrity, "卡片记录只来自已确认页面（停止页证据须标记不计入）", not stray, stray)
    bad_pages, new_total, hint, page_hashes, hosts, sorted_urls = [], 0, None, {}, set(), []
    hint_n = 0
    for n in done:
        pf = Path(run_dir) / "pages" / f"page_{n:03d}.json"
        try:
            pg = _read(pf)
        except (OSError, ValueError) as exc:
            bad_pages.append(f"第{n}页文件缺失或损坏（{type(exc).__name__}）")
            continue
        s = summary.get(n) or {}
        rows = pg.get("rows") or []
        if pg.get("page") != n:
            bad_pages.append(f"第{n}页文件内页码为 {pg.get('page')}")
        if pg.get("page_load_coverage") not in CONFIRMED_PAGE_LOADS or s.get("page_load_coverage") not in CONFIRMED_PAGE_LOADS:
            bad_pages.append(f"第{n}页不是 CONFIRMED")
        if pg.get("not_counted_success") or (pg.get("card_stats_last") or {}).get("document_visibility") == "hidden":
            bad_pages.append(f"第{n}页标记为不计入覆盖或标签页隐藏")
        if len(rows) != int(s.get("raw_observed") if s.get("raw_observed") is not None else -1) or occ_per.get(n, 0) != len(rows):
            bad_pages.append(f"第{n}页商品数不一致（页面 {len(rows)}，汇总 {s.get('raw_observed')}，记录 {occ_per.get(n, 0)}）")
        if pg.get("id_fingerprint") != s.get("id_fingerprint"):
            bad_pages.append(f"第{n}页商品指纹与汇总不一致")
        new_total += int(s.get("new_global") or 0)
        if isinstance(s.get("total_pages_hint"), int) and n >= hint_n:  # pages-hint-v1: the newest page's hint
            hint, hint_n = s["total_pages_hint"], n
        u = str(pg.get("url_safe") or "")
        if "//" in u:
            hosts.add(u.split("/")[2])
        if re.search(r"[?&]psort=", u):
            sorted_urls.append(n)
        page_hashes[f"page_{n:03d}.json"] = _sha(pf)
    chk(integrity, "每个确认页文件完整且与汇总一致", not bad_pages, "；".join(bad_pages[:6]))
    chk(identity, "确认页都在京东搜索页上（无验证页重定向）", not {h for h in hosts if "search.jd.com" not in h},
        sorted(hosts))
    chk(identity, "确认页没有非默认排序参数", not sorted_urls, f"第 {sorted_urls} 页带 psort")
    uniq = {str(o.get("jd_product_id")) for o in occ if o.get("jd_product_id")}
    chk(integrity, "去重商品数与各页新增合计一致", len(uniq) == new_total, f"去重 {len(uniq)}，各页新增合计 {new_total}")
    cov_ok = (Path(run_dir) / "coverage.json").exists()
    if purpose == "promote":
        try:
            comp = (_read(Path(run_dir) / "coverage.json").get("completeness") or {}) if cov_ok else {}
        except (OSError, ValueError):
            comp = {}
        chk(integrity, "采集完整结束（p5f 完整性 COMPLETE）", comp.get("integrity") == "COMPLETE",
            f"完整性 {comp.get('integrity')}，停止原因 {comp.get('stop_reason')}")
        chk(integrity, "已采到最后一页（确认页数 ≥ 页码提示的总页数）", hint is None or k >= hint, f"确认 {k} 页，共 {hint} 页")
    if purpose in ("takeover", "promote"):
        chk(integrity, "采集汇总 coverage.json 存在", cov_ok, "缺少 coverage.json")
        if slot_quality is not None and k:
            sq = slot_quality(Path(run_dir))
            chk(integrity, "卡位质量门禁通过", sq.get("ok"), [p["page"] for p in sq.get("pages") or [] if p.get("inflated")])
        if cov_ok and k:
            cap = (_read(Path(run_dir) / "coverage.json").get("card_price_capture") or {})
            n_ = int(cap.get("card_occurrences") or 0)
            pr = (int(cap.get("price_ok") or 0) / n_) if n_ else 0.0
            sr = (int(cap.get("shop_ok") or 0) / n_) if n_ else 0.0
            chk(integrity, "主价与店铺提取率 ≥95%", n_ and pr >= min_extraction and sr >= min_extraction,
                f"主价 {pr:.1%}，店铺 {sr:.1%}，卡位 {n_}")
    facts.update({"pages_confirmed": k, "unique_products": len(uniq), "next_page_to_collect": nxt, "total_pages_hint": hint,
                  "run_status": status, "stop_reason": c.get("stop_reason"), "page_file_sha256": page_hashes,
                  "owner_tags": tags})
    return _verdict(identity, integrity, facts)


def _verdict(identity: list, integrity: list, facts: dict) -> dict[str, Any]:
    reasons = [f"{x['check']}：{x['detail']}" if x["detail"] else x["check"] for x in identity + integrity if not x["ok"]]
    return {"ok": not reasons, "reasons": reasons, "identity": identity, "integrity": integrity, "facts": facts}


# ---------------------------------------------------------------- R2: takeover preview / execution


def discover(collect_root: Path, entry: dict[str, Any], *, job_id: str, batch_id: str) -> list[dict[str, Any]]:
    """Candidate runs of ONE SKU: its recorded chain plus runs whose owner tag names this job / batch / SKU."""
    rows = {r["run_id"]: dict(r) for r in chain(entry)}
    prefix = owner_prefix(job_id, batch_id, entry["sku"])
    if Path(collect_root).is_dir():
        for d in sorted(Path(collect_root).iterdir()):
            if not (d.is_dir() and RUN_ID_RE.match(d.name)) or d.name in rows:
                continue
            try:
                c = _read(d / "checkpoint.json")
            except (OSError, ValueError):
                continue
            if any(t.startswith(prefix) for t in run_owner_tags(c)):
                rows[d.name] = {"run_id": d.name, "run_dir": str(d), "roles": ["discovered_by_owner_tag"]}
    for r in rows.values():
        if not r.get("run_dir"):
            r["run_dir"] = str(Path(collect_root) / r["run_id"])
        # this runtime's own collect_all_runs first (a moved runtime keeps working; same rule as the report)
        local = Path(collect_root) / r["run_id"]
        if local.is_dir():
            r["run_dir"] = str(local)
    return list(rows.values())


def entry_summary(entry: dict[str, Any]) -> dict[str, Any]:
    return {"status": entry.get("status"), "active_run": active_run_id(entry),
            "pages_confirmed": int(entry.get("pages_confirmed") or 0),
            "unique_products": int((entry.get("screen") or {}).get("unique_products") or 0),
            "next_page": entry.get("next_page_to_collect"), "stop_reason": entry.get("stop_reason"),
            "deferred": bool(entry.get("deferred")), "candidates_total": (entry.get("screen") or {}).get("candidates_total")}


def preview(*, bd: Path, ck: dict[str, Any], target: dict[str, Any], sku: str, collect_root: Path, job_id: str,
            p5f_rules: str, p5f_mode: str, max_pages_safety: int, collector_running: bool | None,
            assess: Callable[..., dict[str, Any]], slot_quality: Callable[[Path], dict[str, Any]],
            chosen: str | None = None, accept_fewer_pages: bool = False) -> dict[str, Any]:
    """Read-only takeover preview of ONE SKU. Never chooses by itself."""
    entry = next((e for e in ck["skus"] if e["sku"] == sku), None)
    if entry is None:
        raise ValueError(f"本批没有 SKU {sku}")
    act = active_run_id(entry)
    cands = []
    for r in discover(collect_root, entry, job_id=job_id, batch_id=bd.name):
        v = verify_run(Path(r["run_dir"]), purpose="takeover", collect_root=collect_root, ck=ck, sku=sku, target=target,
                       job_id=job_id, batch_id=bd.name, p5f_rules=p5f_rules, p5f_mode=p5f_mode,
                       max_pages_safety=max_pages_safety, collector_running=collector_running, slot_quality=slot_quality)
        f = v["facts"]
        row = {"run_id": r["run_id"], "run_dir": r["run_dir"], "roles": r.get("roles"), "is_active": r["run_id"] == act,
               "adoptable": v["ok"], "pages_confirmed": f.get("pages_confirmed"), "unique_products": f.get("unique_products"),
               "next_page": f.get("next_page_to_collect"), "run_status": f.get("run_status"), "stop_reason": f.get("stop_reason"),
               "total_pages_hint": f.get("total_pages_hint"), "identity": v["identity"], "integrity": v["integrity"],
               "reasons": v["reasons"]}
        if v["ok"]:
            vd = assess(target, Path(r["run_dir"]), {"run_dir": r["run_dir"], "exit_code": None, "taken_over": True})
            row["predicted_status"] = vd.get("status")
            row["predicted_reason"] = vd.get("reason")
        cands.append(row)
    adoptable = [c for c in cands if c["adoptable"] and not c["is_active"]]
    out = {"rules": RULES_VERSION, "sku": sku, "current": entry_summary(entry), "candidates": cands,
           "adoptable_runs": [c["run_id"] for c in adoptable],
           "selection_required": not chosen and len(adoptable) >= 1, "chosen": chosen, "state": "preview"}
    if chosen is None:
        out["message_zh"] = (f"{sku}：找到 {len(adoptable)} 条可接管的采集，" + ("必须由用户明确指定其中一条（不会自动按页数或商品数选择）"
                             if len(adoptable) > 1 else "仍须用户明确指定后才会接管" if adoptable else "没有可接管的采集"))
        return out
    pick = next((c for c in cands if c["run_id"] == chosen), None)
    if pick is None:
        out.update(state="refused", reasons=[f"{chosen} 不是 {sku} 的候选采集（不在任务登记里，调用标识也不属于本 SKU）"])
        return out
    if pick["is_active"] and (entry.get("takeover") or {}).get("run_id") == chosen:
        out.update(state="already_active", reasons=[], after=out["current"])
        return out
    if not pick["adoptable"]:
        out.update(state="refused", reasons=pick["reasons"])
        return out
    cur_pages = int(entry.get("pages_confirmed") or 0)
    if pick["pages_confirmed"] < cur_pages and not accept_fewer_pages:
        out.update(state="refused", reasons=[f"指定的采集只有 {pick['pages_confirmed']} 页，少于当前有效采集的 {cur_pages} 页；"
                                             "如确要切换，须再明确加上 --accept-fewer-pages"])
        return out
    after = {"status": pick.get("predicted_status"), "active_run": chosen, "pages_confirmed": pick["pages_confirmed"],
             "unique_products": pick["unique_products"], "next_page": pick["next_page"], "stop_reason": pick["stop_reason"],
             "deferred": bool(entry.get("deferred"))}
    sim = {**{k: v for k, v in entry.items() if k not in VERDICT_KEYS}, "status": after["status"], "p5f_run_id": chosen,
           "collect": {"run_dir": pick["run_dir"]}, "pages_confirmed": pick["pages_confirmed"], "stop_reason": pick["stop_reason"],
           "next_page_to_collect": pick["next_page"]}
    out.update(state="ready", target=pick, after=after, reasons=[],
               after_decision=decide(sim, resume_partial=True, retry_stopped=True),
               after_decision_if_undeferred=decide({k: v for k, v in sim.items() if k != "deferred"},
                                                   resume_partial=True, retry_stopped=True))
    return out


# ---------------------------------------------------------------- crash consistency: switch journal

_CRASH_HOOK: Callable[[str], None] | None = None  # tests only: called at each named crash point


def crash_point(name: str) -> None:
    if _CRASH_HOOK is not None:
        _CRASH_HOOK(name)


def journal_path(bd: Path, sku: str) -> Path:
    return bd / "recovery" / f"switch_journal_{sku}.json"


def begin_switch(bd: Path, *, sku: str, kind: str, from_run: str | None, to_run: str | None, stamp: str,
                 write_json: Callable[[Path, Any], None]) -> dict[str, Any]:
    """Before anything behind the SKU's report changes: backups + journal (the journal is written last)."""
    rec = bd / "recovery" / f"{kind}_{sku}_{stamp}"
    rec.mkdir(parents=True, exist_ok=False)
    before = (bd / "batch_checkpoint.json").read_bytes()
    (rec / "batch_checkpoint.before.json").write_bytes(before)
    skus_dir = bd / "skus" / sku
    skus_dir.mkdir(parents=True, exist_ok=True)
    cur = skus_dir / "batch_candidates_sku.json"
    had = cur.exists()
    if had:
        shutil.copy2(cur, rec / "batch_candidates_sku.before.json")
    j = {"rules": RULES_VERSION, "sku": sku, "kind": kind, "from_run": from_run, "to_run": to_run, "stamp": stamp,
         "rec_dir": rec.name, "checkpoint_sha256_before": hashlib.sha256(before).hexdigest(), "had_candidates": had,
         "existing": sorted(p.name for p in skus_dir.iterdir()), "started_at_utc": now_stamp()}
    write_json(journal_path(bd, sku), j)
    return {**j, "rec_path": rec, "before": before}


def end_switch(bd: Path, sku: str, *, keep_evidence: bool = False) -> None:
    """After the checkpoint commit. Resume / promotion backups are dropped (the archive file keeps the old candidates);
    a takeover keeps its recovery folder as evidence."""
    jp = journal_path(bd, sku)
    if not jp.exists():
        return
    try:
        rec = bd / "recovery" / _read(jp)["rec_dir"]
    except (OSError, ValueError, KeyError):
        rec = None
    jp.unlink()
    if rec is not None and not keep_evidence:
        shutil.rmtree(rec, ignore_errors=True)


def pending_switches(bd: Path) -> list[dict[str, Any]]:
    """Read-only: journals left by an interrupted switch."""
    out = []
    rdir = bd / "recovery"
    for jp in sorted(rdir.glob("switch_journal_*.json")) if rdir.is_dir() else []:
        try:
            j = _read(jp)
            out.append({k: j.get(k) for k in ("sku", "kind", "from_run", "to_run", "started_at_utc")})
        except (OSError, ValueError):
            out.append({"journal": jp.name, "unreadable": True})
    return out


def recover_switches(bd: Path, write_json: Callable[[Path, Any], None]) -> list[dict[str, Any]]:
    """Call ONLY while holding the PriceRadar run lock (no other switch can be in progress then): finish every
    interrupted switch so that the files behind the report match the committed checkpoint again."""
    out: list[dict[str, Any]] = []
    rdir = bd / "recovery"
    if not rdir.is_dir():
        return out
    for jp in sorted(rdir.glob("switch_journal_*.json")):
        try:
            j = _read(jp)
            rec = rdir / j["rec_dir"]
            sha_now = _sha(bd / "batch_checkpoint.json")
        except (OSError, ValueError, KeyError) as exc:
            out.append({"journal": jp.name, "outcome": "unreadable", "detail": type(exc).__name__})
            continue
        skus_dir = bd / "skus" / j["sku"]
        cur = skus_dir / "batch_candidates_sku.json"
        info = {k: j.get(k) for k in ("sku", "kind", "from_run", "to_run", "started_at_utc")}
        if sha_now != j["checkpoint_sha256_before"]:
            info["outcome"] = "committed"  # the checkpoint was written: the switch completed, only the journal was left
        else:
            removed = []
            if j.get("had_candidates"):
                tmp = cur.with_name(cur.name + ".restore")
                shutil.copy2(rec / "batch_candidates_sku.before.json", tmp)
                tmp.replace(cur)
            elif cur.exists():
                cur.unlink()
                removed.append(cur.name)
            keep = set(j.get("existing") or [])
            for p in sorted(skus_dir.iterdir()) if skus_dir.is_dir() else []:
                if p.name not in keep and p.name != cur.name:
                    shutil.rmtree(p) if p.is_dir() else p.unlink()
                    removed.append(p.name)
            info.update(outcome="rolled_back", removed=removed)
        info["recovered_at_utc"] = now_stamp()
        if rec.is_dir():
            write_json(rec / "switch_recovery.json", info)
        jp.unlink()
        out.append(info)
    return out


def _next_archive(skus_dir: Path, n: int) -> Path:
    p = skus_dir / f"batch_candidates_sku.attempt{n}.json"
    while p.exists():
        n += 1
        p = skus_dir / f"batch_candidates_sku.attempt{n}.json"
    return p


def execute(bd: Path, pv: dict[str, Any], *, target: dict[str, Any], write_json: Callable[[Path, Any], None],
            accept_run: Callable[[dict[str, Any], dict[str, Any], Path, dict[str, Any]], dict[str, Any]],
            stamp: str, fail_at: str | None = None) -> dict[str, Any]:
    """Make the previewed run the Active Run. Atomic: backup → archive candidates → screen → checkpoint; any error →
    checkpoint restored byte for byte, candidates file restored, files created by this call removed."""
    if pv.get("state") == "already_active":
        return {"sku": pv["sku"], "taken_over": False, "already": True, "run_id": pv["chosen"]}
    if pv.get("state") != "ready":
        raise ValueError("只能执行已通过校验、由用户明确指定的接管：" + "；".join(pv.get("reasons") or []))
    sku, pick = pv["sku"], pv["target"]
    ck_path = bd / "batch_checkpoint.json"
    before = ck_path.read_bytes()
    ck = json.loads(before.decode("utf-8"))
    e = next(x for x in ck["skus"] if x["sku"] == sku)
    if entry_summary(e) != pv["current"]:
        raise ValueError("预览之后任务状态已变化，请重新预览")
    jr = begin_switch(bd, sku=sku, kind="takeover", from_run=pv["current"]["active_run"], to_run=pick["run_id"], stamp=stamp,
                      write_json=write_json)
    rec_dir = jr["rec_path"]
    skus_dir = bd / "skus" / sku
    cur = skus_dir / "batch_candidates_sku.json"
    had_cur = jr["had_candidates"]
    existing = set(jr["existing"])
    archived = None
    try:
        crash_point("takeover:after_journal")
        prev = {k: e.get(k) for k in SNAPSHOT_KEYS}
        if e["status"] != ST_PENDING:
            e.setdefault("attempts", []).append({**prev, "replaced_by_takeover": pick["run_id"], "replaced_at_utc": stamp})
            if had_cur:
                archived = _next_archive(skus_dir, len(e["attempts"]))
                cur.rename(archived)
        crash_point("takeover:after_archive")
        if fail_at == "after_archive":
            raise OSError("simulated failure after archiving the candidates file")
        for k in VERDICT_KEYS + RESULT_KEYS:
            e.pop(k, None)
        collect = {"run_dir": pick["run_dir"], "exit_code": None, "taken_over_by": RULES_VERSION}
        res = accept_run(e, target, Path(pick["run_dir"]), collect)
        crash_point("takeover:after_screen")
        if fail_at == "after_screen":
            raise OSError("simulated failure after screening")
        if res.get("quality_stop"):
            raise ValueError(f"接管后的质量门禁未通过：{res['quality_stop']}")
        e["active_run"] = {"run_id": pick["run_id"], "since_utc": stamp, "source": "takeover",
                           "pages_confirmed": e.get("pages_confirmed"), "unique_products": (e.get("screen") or {}).get("unique_products")}
        e["takeover"] = {"rules": RULES_VERSION, "run_id": pick["run_id"], "at_utc": stamp, "previous_run_id": pv["current"]["active_run"],
                         "previous": pv["current"], "evidence": str(rec_dir / "evidence.json"),
                         "archived_candidates": str(archived) if archived else None}
        e["last_action"] = "takeover"
        write_json(rec_dir / "evidence.json", {"rules": RULES_VERSION, "preview": pv, "stamp": stamp})
        crash_point("takeover:before_checkpoint")
        if fail_at == "before_checkpoint":
            raise OSError("simulated failure before the checkpoint write")
        write_json(ck_path, ck)
        crash_point("takeover:after_checkpoint")
        end_switch(bd, sku, keep_evidence=True)
    except BaseException:
        ck_path.write_bytes(before)
        if cur.exists() and not had_cur:
            cur.unlink()
        if had_cur:
            if archived is not None and archived.exists():
                if cur.exists():
                    cur.unlink()
                archived.rename(cur)
            elif not cur.exists():
                shutil.copy2(rec_dir / "batch_candidates_sku.before.json", cur)
        for p in skus_dir.iterdir():
            if p.name not in existing and p.name != cur.name:
                shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink()
        journal_path(bd, sku).unlink(missing_ok=True)
        shutil.rmtree(rec_dir, ignore_errors=True)
        raise
    return {"sku": sku, "taken_over": True, "run_id": pick["run_id"], "pages_confirmed": e.get("pages_confirmed"),
            "unique_products": (e.get("screen") or {}).get("unique_products"), "next_page": e.get("next_page_to_collect"),
            "status": e.get("status"), "evidence": str(rec_dir / "evidence.json"),
            "previous_run_id": pv["current"]["active_run"]}


# ---------------------------------------------------------------- Attempt Run promotion rule


def promotion_check(verdict: dict[str, Any], quality: dict[str, Any], active_pages: int) -> tuple[bool, str]:
    """An Attempt Run replaces the Active Run only when it is COMPLETE, clean and covers at least as much."""
    if verdict.get("status") != ST_COMPLETE:
        return False, f"新尝试未完整覆盖（{verdict.get('status')}，确认 {verdict.get('pages_confirmed') or 0} 页）"
    if verdict.get("coverage_warning"):
        return False, "新尝试有覆盖警告（标签页隐藏等）"
    if quality.get("quality_stop"):
        return False, f"新尝试质量门禁未通过：{quality['quality_stop']}"
    if int(verdict.get("pages_confirmed") or 0) < active_pages:
        return False, f"新尝试确认 {verdict.get('pages_confirmed')} 页，少于原有效采集 {active_pages} 页"
    return True, "新尝试完整覆盖并通过校验"
