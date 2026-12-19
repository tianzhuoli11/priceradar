"""
Interrupted-collection recovery (run-recovery-v1).

A WorkBuddy command can be killed while its p5f collector is mid-run (20261203 job 20261203T125453Z_ff8bc81a,
SKU B913A: killed at ~601 s on page 13 of 16). The collector had already confirmed pages 1–12 on disk, but the
entry never wrote the SKU result: the batch checkpoint still says NOT_RUN, p5f's checkpoint says RUNNING and its
plain-file collect.lock was left behind (so even `p5f --resume` refuses).

This module finds such a run, proves it belongs to the interrupted SKU, verifies every confirmed page, and then
registers it in the batch checkpoint as a resumable PARTIAL entry — atomically, with a backup and rollback. It
never deletes a file: a stale collect.lock is renamed (kept as evidence) only after verification, and renamed back
if anything later fails. Any doubt → refuse with the reasons; nothing is changed.

The caller must hold the entry's run lock AND have proven that no collector process is running
(p10_skill_entry.collector_guard); `collector_running` must be passed explicitly.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

# Same set as p5_bsk_runtime.CONFIRMED_PAGE_LOADS.
CONFIRMED_PAGE_LOADS = frozenset({"CONFIRMED", "CONFIRMED_SINGLE_PAGE_NO_PAGER"})

def _load_paths():
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location("priceradar_paths", Path(__file__).with_name("priceradar_paths.py"))
    _m = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_m)
    return _m


rpaths = _load_paths()  # paths-v1: recorded paths resolve inside THIS runtime

RULES_VERSION = "run-recovery-v1"
INTERRUPT_SUFFIX = "采集进程中断"
TIMEOUT_SUFFIX = "采集进程超时中断"
ADOPTED_STOP = "INTERRUPTED_ADOPTED"
RUN_ID_RE = re.compile(r"^\d{8}T\d{6}Z_collect_[0-9a-f]{6}$")
OPEN_STATUSES = {"RUNNING", "INTERRUPTED"}       # never finalized by p5f
QUIET_SECONDS = 120                               # the run must have been silent this long
ST_PENDING, ST_PARTIAL, ST_FAILED, ST_COMPLETE = "NOT_RUN", "PARTIAL", "FAILED", "COMPLETE"


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _read(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8"))


def parse_time(v: Any) -> datetime | None:
    s = str(v or "").strip()
    if not s:
        return None
    try:
        if re.fullmatch(r"\d{8}T\d{6}Z", s):
            return datetime.strptime(s, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def interruption_signal(ck: dict[str, Any], sku: str) -> dict[str, Any] | None:
    """Why we believe this SKU's collector was cut off, and the owner tag of that invocation if recorded."""
    entry = next((e for e in ck["skus"] if e["sku"] == sku), None)
    if entry is None or entry.get("deferred") or entry["status"] == ST_COMPLETE:
        return None
    infl = ck.get("in_flight") if (ck.get("in_flight") or {}).get("sku") == sku else None
    hist = [h for h in ck.get("stop_history") or [] if ((h.get("in_flight") or {}).get("sku") == sku)]
    stop = str(ck.get("stop_reason") or "")
    marker = stop in (f"{sku}: {INTERRUPT_SUFFIX}", f"{sku}: {TIMEOUT_SUFFIX}")
    timed_out = entry["status"] == ST_FAILED and bool((entry.get("collect") or {}).get("timed_out"))
    if not (infl or marker or timed_out):
        return None
    tag = ((infl or {}).get("owner_tag") or (hist[-1]["in_flight"].get("owner_tag") if hist else None)
           or (entry.get("collect") or {}).get("owner_tag"))
    since = parse_time((infl or (hist[-1]["in_flight"] if hist else {})).get("at_utc"))
    return {"sku": sku, "batch_stop_marker": marker, "in_flight": bool(infl), "timed_out": timed_out,
            "owner_tag": tag, "since": since.isoformat() if since else None}


def _window(ck: dict[str, Any], sku: str) -> tuple[datetime | None, datetime | None]:
    """Legacy runs (no owner tag): created after every other SKU of this batch had ended, before the batch
    checkpoint recorded the interruption."""
    ends = [parse_time(e.get("ended_at_utc") or e.get("finished_at_utc")) for e in ck["skus"] if e["sku"] != sku]
    ends = [t for t in ends if t]
    return (max(ends) if ends else parse_time(ck.get("created_at_utc"))), parse_time(ck.get("updated_at_utc"))


def candidate_runs(collect_root: Path, ck: dict[str, Any], sku: str, signal: dict[str, Any]) -> tuple[list[Path], str]:
    entry = next(e for e in ck["skus"] if e["sku"] == sku)
    if signal.get("owner_tag"):
        out = []
        for d in sorted(collect_root.iterdir()) if collect_root.is_dir() else []:
            cp = d / "checkpoint.json"
            if d.is_dir() and RUN_ID_RE.match(d.name) and cp.exists():
                try:
                    c = _read(cp)
                except (OSError, ValueError):
                    continue
                if c.get("owner_tag") == signal["owner_tag"]:
                    out.append(d)
        return out, "owner_tag"
    rd = (entry.get("collect") or {}).get("run_dir")
    if rd:  # an already-registered run that was resumed and then killed
        return [rpaths.localize(rd)], "entry_run_dir"
    lo, hi = _window(ck, sku)
    out = []
    for d in sorted(collect_root.iterdir()) if collect_root.is_dir() else []:
        cp = d / "checkpoint.json"
        if not (d.is_dir() and RUN_ID_RE.match(d.name) and cp.exists()):
            continue
        try:
            c = _read(cp)
        except (OSError, ValueError):
            continue
        t = parse_time(c.get("created_at_utc"))
        if (c.get("query") or "") == entry.get("search_query") and t and lo and hi and lo <= t <= hi:
            out.append(d)
    return out, "legacy_time_window"


def verify_run(run_dir: Path, *, collect_root: Path, ck: dict[str, Any], sku: str, target: dict[str, Any],
               p5f_rules: str, p5f_mode: str, max_pages_safety: int, collector_running: bool | None,
               now: datetime, owner_tag: str | None) -> dict[str, Any]:
    """Every check must pass. Returns {ok, reasons, facts}."""
    reasons: list[str] = []
    facts: dict[str, Any] = {"run_dir": str(run_dir)}
    entry = next(e for e in ck["skus"] if e["sku"] == sku)

    def bad(msg: str) -> None:
        reasons.append(msg)

    if collector_running is None:
        bad("无法确认是否还有采集进程在运行")
    elif collector_running:
        bad("仍有采集进程在运行，不能接管它的断点")
    try:
        inside = run_dir.resolve().parent == collect_root.resolve()
    except OSError:
        inside = False
    if not inside or not RUN_ID_RE.match(run_dir.name):
        bad("采集目录不在本运行包的 collect_all_runs 下，或目录名不是 p5f 运行编号")
        return {"ok": False, "reasons": reasons, "facts": facts}
    try:
        c = _read(run_dir / "checkpoint.json")
    except (OSError, ValueError) as exc:
        bad(f"采集断点不可读（{type(exc).__name__}）")
        return {"ok": False, "reasons": reasons, "facts": facts}
    facts["checkpoint"] = {k: c.get(k) for k in ("run_id", "status", "query", "expected_model", "rules_version", "mode",
                                                 "backend", "max_pages", "created_at_utc", "updated_at_utc",
                                                 "next_page_to_collect", "owner_tag", "session_id", "stop_reason")}
    if c.get("run_id") != run_dir.name:
        bad("采集断点里的运行编号与目录名不一致")
    if c.get("mode") != p5f_mode or c.get("rules_version") != p5f_rules:
        bad(f"采集模式或规则版本不同（{c.get('mode')} / {c.get('rules_version')}，当前 {p5f_rules}）")
    if c.get("backend") != "bsk":
        bad(f"采集后端不是 BrowserSkill（{c.get('backend')}）")
    # v4.2.3-p5: scan profile is part of the identity (absent on either side = the original p4 scan)
    run_prof, job_prof = c.get("scan_profile") or "p4", ck.get("scan_profile") or "p4"
    facts["scan_profile"] = run_prof
    if run_prof != job_prof:
        bad(f"扫描模式不一致：采集 {run_prof}，任务 {job_prof}")
    if (c.get("query") or "") != entry.get("search_query"):
        bad(f"搜索词不一致：采集 {c.get('query')!r}，任务 {entry.get('search_query')!r}")
    exp = target.get("expected_model")
    if c.get("expected_model") and exp and str(c["expected_model"]).upper() != str(exp).upper():
        bad(f"期望型号不一致：采集 {c.get('expected_model')}，任务 {exp}")
    if int(c.get("max_pages") or 0) != int(ck.get("max_pages") or 0) or int(c.get("max_pages") or 0) > max_pages_safety:
        bad(f"页数上限不一致：采集 {c.get('max_pages')}，任务 {ck.get('max_pages')}")
    if owner_tag and c.get("owner_tag") != owner_tag:
        bad("采集断点的调用标识与任务记录不一致")
    if c.get("status") not in OPEN_STATUSES:
        bad(f"采集断点状态为 {c.get('status')}，不是被中断的运行（RUNNING / INTERRUPTED）")
    if str(Decimal_str(entry.get("red_line"))) != str(Decimal_str(target.get("red_line"))):
        bad("任务红线与表格快照不一致")
    upd = parse_time(c.get("updated_at_utc"))
    if not upd or (now - upd).total_seconds() < QUIET_SECONDS:
        bad(f"采集断点在最近 {QUIET_SECONDS} 秒内仍有写入，不能判定为已中断")
    others = set()
    for e in ck["skus"]:
        if e["sku"] == sku:
            continue
        for x in [e] + list(e.get("attempts") or []):
            others |= {str(x.get("p5f_run_id") or ""), Path(str((x.get("collect") or {}).get("run_dir") or "x")).name}
    if run_dir.name in others:
        bad("该采集目录已登记在其他 SKU 名下")

    # confirmed pages: contiguous 1..k, each file intact and identical to the run's own summary / occurrences
    done = list(c.get("pages_completed") or [])
    k = len(done)
    facts["pages_completed"] = done
    if not done or done != list(range(1, k + 1)):
        bad(f"已确认页面不连续或为空：{done}")
    if int(c.get("next_page_to_collect") or 0) != k + 1:
        bad(f"下一页 {c.get('next_page_to_collect')} 与已确认页数 {k} 不衔接")
    if k >= int(c.get("max_pages") or 0):
        bad("已到页数上限，没有可续采的页面")
    try:
        summary = {int(p["page"]): p for p in _read(run_dir / "pages_summary.json")}
        occ = _read(run_dir / "occurrences.json")
        card_occ = _read(run_dir / "card_occurrences.json")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        bad(f"采集汇总文件不可读（{type(exc).__name__}）")
        return {"ok": False, "reasons": reasons, "facts": facts}
    if set(summary) != set(done):
        bad(f"页面汇总 {sorted(summary)} 与已确认页面 {done} 不一致")
    occ_per: dict[int, int] = {}
    for o in occ:
        occ_per[int(o.get("page") or 0)] = occ_per.get(int(o.get("page") or 0), 0) + 1
    if set(occ_per) - set(done):
        bad(f"商品记录里出现未确认页面 {sorted(set(occ_per) - set(done))}")
    if {int(o.get("page") or 0) for o in card_occ} - set(done):
        bad("卡片记录里出现未确认页面")
    page_hashes, new_total, hint, hint_n = {}, 0, None, 0
    for n in done:
        pf = run_dir / "pages" / f"page_{n:03d}.json"
        try:
            pg = _read(pf)
        except (OSError, ValueError) as exc:
            bad(f"第{n}页文件缺失或损坏（{type(exc).__name__}）")
            continue
        s = summary.get(n) or {}
        rows = pg.get("rows") or []
        vis = (pg.get("card_stats_last") or {}).get("document_visibility")
        if pg.get("page") != n:
            bad(f"第{n}页文件内的页码是 {pg.get('page')}")
        if (pg.get("page_load_coverage") not in CONFIRMED_PAGE_LOADS
                or s.get("page_load_coverage") not in CONFIRMED_PAGE_LOADS):
            bad(f"第{n}页不是 CONFIRMED（{pg.get('page_load_coverage')} / {s.get('page_load_coverage')}）")
        if pg.get("not_counted_success") or vis == "hidden":
            bad(f"第{n}页标记为不计入覆盖或采集时标签页隐藏")
        if len(rows) != int(s.get("raw_observed") or -1) or occ_per.get(n, 0) != len(rows):
            bad(f"第{n}页商品数不一致：页面 {len(rows)}，汇总 {s.get('raw_observed')}，记录 {occ_per.get(n, 0)}")
        if pg.get("id_fingerprint") != s.get("id_fingerprint"):
            bad(f"第{n}页商品指纹与汇总不一致")
        new_total += int(s.get("new_global") or 0)
        if isinstance(s.get("total_pages_hint"), int) and n >= hint_n:  # pages-hint-v1: the newest page's hint
            hint, hint_n = s["total_pages_hint"], n
        page_hashes[f"page_{n:03d}.json"] = _sha(pf) if pf.exists() else None
    uniq = {str(o.get("jd_product_id")) for o in occ if o.get("jd_product_id")}
    if len(uniq) != new_total:
        bad(f"去重商品数 {len(uniq)} 与各页新增合计 {new_total} 不一致")
    lock = run_dir / "collect.lock"
    facts["lock"] = None
    if lock.exists():
        try:
            lk = _read(lock)
        except (OSError, ValueError):
            lk = {}
        lt = parse_time(lk.get("acquired_at_utc"))
        starts = [parse_time(c.get("created_at_utc"))] + [parse_time(r.get("resumed_at_utc")) for r in c.get("resume_segments") or []]
        if not lt or not any(t and abs((lt - t).total_seconds()) <= 5 for t in starts):
            bad("collect.lock 的获取时间与本运行的开始或续采时间都对不上，不能判定为本运行遗留")
        facts["lock"] = {"acquired_at_utc": lk.get("acquired_at_utc"), "sha256": _sha(lock)}
    try:
        sess = _read(run_dir / "bsk_session_start.json")
    except (OSError, ValueError):
        sess = {}
    facts.update({"pages_confirmed": k, "unique_products": len(uniq), "total_pages_hint": hint,
                  "next_page_to_collect": k + 1, "page_file_sha256": page_hashes,
                  "orphan_bsk_session": sess.get("session_id"),
                  "session_stopped": (run_dir / "bsk_session_stop.json").exists()})
    return {"ok": not reasons, "reasons": reasons, "facts": facts}


def Decimal_str(v: Any) -> str:
    from decimal import Decimal, InvalidOperation
    try:
        return str(Decimal(str(v)).quantize(Decimal("0.01")))
    except (InvalidOperation, ValueError):
        return str(v)


def inspect(bd: Path, ck: dict[str, Any], tinfo: dict[str, Any], *, collect_root: Path, p5f_rules: str, p5f_mode: str,
            max_pages_safety: int, collector_running: bool | None, now: datetime | None = None) -> list[dict[str, Any]]:
    """Read-only: one finding per interrupted SKU (adoptable or refused with reasons)."""
    now = now or datetime.now(timezone.utc)
    by = {t["business_sku"]: t for t in tinfo["targets"]}
    out = []
    for e in ck["skus"]:
        sig = interruption_signal(ck, e["sku"])
        if not sig:
            continue
        if e.get("adopted") and e["status"] == ST_PARTIAL and e.get("p5f_run_id") == e["adopted"].get("run_id") \
                and not (rpaths.localize(str((e.get("collect") or {}).get("run_dir") or "x")) / "collect.lock").exists():
            out.append({"sku": e["sku"], "state": "already_adopted", "run_id": e["p5f_run_id"], "signal": sig})
            continue
        runs, how = candidate_runs(collect_root, ck, e["sku"], sig)
        f = {"sku": e["sku"], "signal": sig, "match": how, "candidates": [r.name for r in runs]}
        if len(runs) != 1:
            out.append({**f, "state": "refused", "reasons": [f"找到 {len(runs)} 个可能属于 {e['sku']} 的采集目录，必须恰好 1 个"]})
            continue
        v = verify_run(runs[0], collect_root=collect_root, ck=ck, sku=e["sku"], target=by[e["sku"]], p5f_rules=p5f_rules,
                       p5f_mode=p5f_mode, max_pages_safety=max_pages_safety, collector_running=collector_running,
                       now=now, owner_tag=sig.get("owner_tag"))
        out.append({**f, "state": "adoptable" if v["ok"] else "refused", "reasons": v["reasons"], "facts": v["facts"],
                    "run_dir": str(runs[0])})
    return out


def adopt(bd: Path, finding: dict[str, Any], *, write_json: Callable[[Path, Any], None],
          stamp: str, fail_after_lock: bool = False) -> dict[str, Any]:
    """Register ONE verified finding. Atomic: backup → retire lock (rename) → write checkpoint; rollback on error."""
    if finding.get("state") == "already_adopted":
        return {"sku": finding["sku"], "adopted": False, "already": True, "run_id": finding.get("run_id")}
    if finding.get("state") != "adoptable":
        raise ValueError("只能接管已通过校验的中断采集")
    run_dir = Path(finding["run_dir"])
    ck_path = bd / "batch_checkpoint.json"
    before = ck_path.read_bytes()
    rec_dir = bd / "recovery" / f"{finding['sku']}_{stamp}"
    rec_dir.mkdir(parents=True, exist_ok=False)
    (rec_dir / "batch_checkpoint.before.json").write_bytes(before)
    lock, retired = run_dir / "collect.lock", None
    try:
        if lock.exists():
            retired = run_dir / f"collect.lock.stale_{stamp}"
            lock.rename(retired)  # kept as evidence; never deleted
        if fail_after_lock:
            raise OSError("simulated failure after lock retirement")
        ck = json.loads(before.decode("utf-8"))
        e = next(x for x in ck["skus"] if x["sku"] == finding["sku"])
        f = finding["facts"]
        if e["status"] != ST_PENDING or e.get("collect"):
            e.setdefault("attempts", []).append({k: e.get(k) for k in ("status", "reason", "p5f_run_id", "collect", "pages_confirmed",
                                                                         "total_pages_hint", "screen", "p5n_report_dir",
                                                                         "finished_at_utc")})
        e.update({
            "status": ST_PARTIAL, "p5f_run_id": run_dir.name,
            "collect": {"run_dir": str(run_dir), "exit_code": None, "interrupted": True, "adopted_by": RULES_VERSION,
                        "owner_tag": finding["signal"].get("owner_tag")},
            "pages_confirmed": f["pages_confirmed"], "pages_visited": f["pages_confirmed"],
            "total_pages_hint": f.get("total_pages_hint"), "next_page_to_collect": f["next_page_to_collect"],
            "budget_hit": False, "stop_reason": ADOPTED_STOP, "last_action": "adopt_interrupted",
            "reason": (f"采集进程在第{f['next_page_to_collect']}页中断；已确认的第1–{f['pages_confirmed']}页"
                       f"（{f['unique_products']} 个商品）经校验后接入断点，将从第{f['next_page_to_collect']}页继续"),
            "adopted": {"rules": RULES_VERSION, "run_id": run_dir.name, "at_utc": stamp, "match": finding["match"],
                        "evidence": str(rec_dir / "evidence.json"), "retired_lock": str(retired) if retired else None},
        })
        for k in ("screen", "p5n_report_dir", "slot_quality", "extraction_rates"):
            e.pop(k, None)
        write_json(rec_dir / "evidence.json", {"rules": RULES_VERSION, "finding": finding, "retired_lock": str(retired) if retired else None})
        write_json(ck_path, ck)
    except Exception:
        if retired is not None and retired.exists() and not lock.exists():
            retired.rename(lock)
        ck_path.write_bytes(before)
        shutil.rmtree(rec_dir, ignore_errors=True)
        raise
    return {"sku": finding["sku"], "adopted": True, "run_id": run_dir.name, "pages_confirmed": finding["facts"]["pages_confirmed"],
            "next_page": finding["facts"]["next_page_to_collect"], "evidence": str(rec_dir / "evidence.json"),
            "retired_lock": str(retired) if retired else None}
