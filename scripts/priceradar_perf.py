"""
v4.2.3-p5 (P5-0): collection performance statistics. Statistics only — nothing here decides coverage, candidates or
any business result, and a failure to write statistics never stops a collection.

Layers
- per page / per segment: one p5f invocation (= one WorkBuddy `PR run` segment) records every BrowserSkill command it
  issued (RecordingClient: label, category, duration, phase). `perf.json` in the p5f run dir keeps one record per
  segment, upserted by its segment key (idempotent: writing the same segment again replaces it, never duplicates),
  plus totals recomputed from all segments on every write.
- per SKU / batch / job: `perf_summary.json` + `.csv` next to the batch checkpoint (and the job), derived from the
  run dirs registered for each SKU (every attempt). Derived files: always fully rewritten (atomic).
- history: `recompute` rebuilds what the evidence of an old run allows, READ-ONLY. Exact facts are MEASURED;
  numbers rebuilt from page/turn evidence with the p4 call model are ESTIMATED; what cannot be known is UNAVAILABLE.
  An ESTIMATED number is never presented as a measured one.

  python scripts/priceradar_perf.py recompute --run-dir <p5f run dir> [--run-dir ...] --out <new folder>
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import os
import secrets
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

def _load_paths():
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location("priceradar_paths", Path(__file__).with_name("priceradar_paths.py"))
    _m = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_m)
    return _m


rpaths = _load_paths()  # paths-v1: recorded paths resolve inside THIS runtime

PERF_RULES = "pr-perf-v1"
PERF_FILE = "perf.json"
SUMMARY_FILE = "perf_summary.json"
MEASURED, ESTIMATED, DERIVED, UNAVAILABLE = "MEASURED", "ESTIMATED", "DERIVED", "UNAVAILABLE"
DIAG_HEAD, DIAG_TAIL = 25, 60          # limited diagnostic command log per segment (counts are always complete)
LEGACY_LOG_CAP = 80                    # sanitize() cut every command_log before v4.2.3-p5 at 80 entries
SCRIPTS_DIR = Path(__file__).resolve().parent
_rt: Any = None


def _runtime() -> Any:
    global _rt
    if _rt is None:
        spec = importlib.util.spec_from_file_location("priceradar_perf_rt", SCRIPTS_DIR / "p5_bsk_runtime.py")
        _rt = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_rt)
    return _rt


def utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def write_json_atomic(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(3)}.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, path)


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def summarize(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Complete counters of command entries (see p5_bsk_runtime.summarize_command_entries)."""
    rt = _runtime()
    fixed = [e if e.get("cat") else {**e, "cat": rt.command_category(str(e.get("cmd") or ""))} for e in entries]
    return rt.summarize_command_entries(fixed)


def _compact(c: dict[str, Any]) -> dict[str, Any]:
    return {"calls": c["calls"], "ms": c["ms"], "failed": c["failed"], "settled_syncs": c["settled_syncs"],
            "by_category": c["by_category"]}


def _add_counts(acc: dict[str, Any], c: dict[str, Any]) -> None:
    for k in ("calls", "ms", "failed", "settled_syncs"):
        acc[k] = acc.get(k, 0) + int(c.get(k) or 0)
    bc = acc.setdefault("by_category", {})
    for cat, b in (c.get("by_category") or {}).items():
        t = bc.setdefault(cat, {"n": 0, "ms": 0, "failed": 0})
        for k in ("n", "ms", "failed"):
            t[k] += int(b.get(k) or 0)


# ---------------------------------------------------------------- per segment (one p5f invocation)


class SegmentPerf:
    """Collects one segment's facts; ``flush`` upserts its record into <run_dir>/perf.json. Never raises."""

    def __init__(self, run_dir: Path, *, run_id: str, query: str, owner_tag: str | None, scan_profile: str,
                 fast_settle: bool | None, start_page: int, resumed: bool, backend: str, nav_strategy: str = "walk"):
        self.run_dir = Path(run_dir)
        self.key = f"{_stamp()}_{os.getpid()}_{secrets.token_hex(3)}"
        self.meta = {"run_id": run_id, "query": query, "owner_tag": owner_tag, "scan_profile": scan_profile,
                     "fast_settle": fast_settle, "start_page": start_page, "resumed": resumed, "backend": backend,
                     **({"nav_strategy": nav_strategy} if nav_strategy != "walk" else {})}
        self.started_utc = utc_iso()
        self.t0 = time.monotonic()
        self.client: Any = None
        self.pages: dict[int, dict[str, Any]] = {}
        self.turns: dict[int, dict[str, Any]] = {}
        self.walk: list[dict[str, Any]] = []
        self.jumps: list[dict[str, Any]] = []  # P5-2: pager jumps of this segment (navigation only)
        self._open: dict[str, float] = {}
        self.errors: list[str] = []

    def attach(self, client: Any) -> None:
        self.client = client

    def _phase(self, name: str) -> None:
        if self.client is not None and hasattr(self.client, "set_phase"):
            self.client.set_phase(name)

    # phases --------------------------------------------------------
    def phase(self, name: str) -> None:
        self._phase(name)

    def page_begin(self, page: int) -> None:
        self._phase(f"page:{page}")
        self._open[f"page:{page}"] = time.monotonic()

    def page_end(self, page: int, pr: dict[str, Any]) -> None:
        t = self._open.pop(f"page:{page}", None)
        fs = pr.get("fast_scan") or {}
        self.pages[page] = {
            "page": page, "wall_ms": int((time.monotonic() - t) * 1000) if t else None,
            "products": len(pr.get("rows") or []), "card_slots": len(pr.get("card_occurrences") or []),
            "load_status": pr.get("load_status"), "page_load_coverage": pr.get("page_load_coverage"),
            "scroll_passes": len(pr.get("scroll_meta") or []), "scrolls": pr.get("scroll_count"),
            "state_read_recoveries": len(pr.get("state_read_recoveries") or []),
            "scan_profile": pr.get("scan_profile") or "p4", "fast_outcome": fs.get("outcome"),
            "fast_fallback_reason": fs.get("fallback_reason"), "fast_jumps": len(fs.get("jumps") or []) or None,
            "stopped": pr.get("bsk_stop_reason") or (pr.get("restriction") or {}).get("observed_tip"),
        }
        self._phase("session")

    def turn_begin(self, page: int) -> None:
        self._phase(f"turn:{page}")
        self._open[f"turn:{page}"] = time.monotonic()

    def turn_end(self, page: int, nav: dict[str, Any]) -> None:
        t = self._open.pop(f"turn:{page}", None)
        self.turns[page] = {"from_page": page, "wall_ms": int((time.monotonic() - t) * 1000) if t else None,
                            "ok": bool(nav.get("ok")), "reason": nav.get("reason")}
        self._phase("session")

    def walk_begin(self, page: int) -> None:
        self._phase("resume_walk")
        self._open[f"walk:{page}"] = time.monotonic()

    def walk_end(self, page: int, nav: dict[str, Any]) -> None:
        t = self._open.pop(f"walk:{page}", None)
        self.walk.append({"from_page": page, "wall_ms": int((time.monotonic() - t) * 1000) if t else None,
                          "ok": bool(nav.get("ok")), "reason": nav.get("reason")})
        self._phase("session")

    def jump_begin(self, from_page: int, target_page: int) -> None:
        self._phase("resume_jump")
        self._open["jump"] = time.monotonic()

    def jump_end(self, jr: dict[str, Any]) -> None:
        t = self._open.pop("jump", None)
        self.jumps.append({"from_page": jr.get("from_page"), "target_page": jr.get("target_page"),
                           "wall_ms": int((time.monotonic() - t) * 1000) if t else None, "outcome": jr.get("outcome"),
                           "reason": jr.get("reason"), "ok": bool(jr.get("ok")), "resync_used": jr.get("resync_used")})
        self._phase("session")

    # record --------------------------------------------------------
    def record(self, *, status: Any, stop_reason: Any, final: bool, pages_completed: list[int] | None) -> dict[str, Any]:
        log = list(getattr(self.client, "log", None) or [])
        done = set(int(p) for p in (pages_completed or []))
        by_phase: dict[str, list[dict[str, Any]]] = {}
        for e in log:
            by_phase.setdefault(str(e.get("phase") or "session"), []).append(e)

        def ph(prefix: str) -> dict[str, Any]:
            ents = [e for k, v in by_phase.items() if k == prefix or k.startswith(prefix + ":") for e in v]
            return _compact(summarize(ents))

        pages = []
        for n in sorted(set(self.pages) | set(self.turns)):
            p = dict(self.pages.get(n) or {"page": n})
            p["counted"] = n in done
            p["commands"] = _compact(summarize(by_phase.get(f"page:{n}", []))) if self.client is not None else None
            if n in self.turns:
                p["turn"] = {**self.turns[n],
                             "commands": _compact(summarize(by_phase.get(f"turn:{n}", []))) if self.client is not None else None}
            pages.append(p)
        walk_cmds = ph("resume_walk") if self.client is not None else None
        rec = {
            "segment_key": self.key, "perf_rules": PERF_RULES, "source": MEASURED if self.client is not None else "NO_BSK_CLIENT",
            **self.meta, "started_at_utc": self.started_utc, "updated_at_utc": utc_iso(),
            "ended_at_utc": utc_iso() if final else None, "final": final,
            "elapsed_s": round(time.monotonic() - self.t0, 1), "status": status, "stop_reason": stop_reason,
            "totals": _compact(summarize(log)) if self.client is not None else None,
            "phases": None if self.client is None else {
                "open_search": ph("open_search"), "resume_walk": {**walk_cmds, "turns": len(self.walk),
                                                                 "wall_ms": sum(w["wall_ms"] or 0 for w in self.walk),
                                                                 "failed_turns": sum(1 for w in self.walk if not w["ok"])},
                **({"resume_jump": {**ph("resume_jump"), "jumps": len(self.jumps),
                                    "wall_ms": sum(j["wall_ms"] or 0 for j in self.jumps),
                                    "arrived": sum(1 for j in self.jumps if j["ok"]),
                                    "fallback_walk": sum(1 for j in self.jumps if j["outcome"] == "FALLBACK_WALK")}}
                   if self.jumps else {}),  # P5-2: only segments that tried a jump (walk segments unchanged)
                "pages": ph("page"), "turns": ph("turn"), "session_other": ph("session")},
            "pages": pages,
            "resume_walk_turns": self.walk,
            **({"resume_jumps": self.jumps} if self.jumps else {}),
            "diag": None if self.client is None else {
                "entries_total": len(log), "head": log[:DIAG_HEAD], "tail": log[-DIAG_TAIL:] if len(log) > DIAG_HEAD else []},
            "perf_errors": self.errors[-5:],
        }
        return rec

    def flush(self, *, status: Any, stop_reason: Any, final: bool = False,
              pages_completed: list[int] | None = None) -> None:
        try:
            upsert_segment(self.run_dir, self.record(status=status, stop_reason=stop_reason, final=final,
                                                     pages_completed=pages_completed))
        except Exception as exc:  # noqa: BLE001 — statistics must never break a collection
            self.errors.append(f"{type(exc).__name__}: {str(exc)[:200]}")


def upsert_segment(run_dir: Path, seg: dict[str, Any]) -> dict[str, Any]:
    path = Path(run_dir) / PERF_FILE
    doc: dict[str, Any] = {}
    if path.exists():
        try:
            doc = _read(path)
            if not isinstance(doc, dict) or not isinstance(doc.get("segments"), list):
                raise ValueError("not a perf document")
        except (OSError, ValueError):
            os.replace(path, path.with_name(f"{PERF_FILE}.unreadable_{_stamp()}_{secrets.token_hex(2)}"))  # kept
            doc = {}
    old = doc
    segs = [s for s in doc.get("segments") or [] if s.get("segment_key") != seg["segment_key"]]
    segs.append(seg)
    segs.sort(key=lambda s: (str(s.get("started_at_utc")), str(s.get("segment_key"))))
    doc = {"perf_rules": PERF_RULES, "run_id": seg.get("run_id"), "query": seg.get("query"),
           "updated_at_utc": utc_iso(), "segments": segs, "totals": run_totals(segs)}
    strip = lambda d: {k: v for k, v in d.items() if k != "updated_at_utc"}  # noqa: E731
    if old and json.loads(json.dumps(strip(old))) == json.loads(json.dumps(strip(doc), default=str)):
        return old  # idempotent: the same segment written again leaves the file byte-for-byte unchanged
    write_json_atomic(path, doc)
    return doc


def run_totals(segs: list[dict[str, Any]]) -> dict[str, Any]:
    """Totals over segments. Pages: the LAST counted attempt of each page number (a page re-collected after a
    stopped segment is one page); every attempt's commands still count in the command totals."""
    acc: dict[str, Any] = {}
    measured = [s for s in segs if s.get("totals")]
    for s in measured:
        _add_counts(acc, s["totals"])
    pages: dict[int, dict[str, Any]] = {}
    for s in segs:
        for p in s.get("pages") or []:
            if p.get("counted"):
                pages[int(p["page"])] = p
    walls = [p["wall_ms"] for p in pages.values() if p.get("wall_ms")]
    turns = [p["turn"]["wall_ms"] for p in pages.values() if (p.get("turn") or {}).get("wall_ms")]
    walk = [w for s in segs for w in (s.get("resume_walk_turns") or [])]
    jumps = [j for s in segs for j in (s.get("resume_jumps") or [])]
    fast = [p for p in pages.values() if p.get("scan_profile") == "fast"]
    return {
        "segments": len(segs), "segments_measured": len(measured),
        "commands": acc or None,
        "pages_confirmed": sorted(pages), "products_on_confirmed_pages": sum(int(p.get("products") or 0) for p in pages.values()),
        "page_wall_ms_avg": round(sum(walls) / len(walls)) if walls else None,
        "turn_wall_ms_avg": round(sum(turns) / len(turns)) if turns else None,
        "calls_per_confirmed_page": round(acc["calls"] / len(pages), 1) if acc and pages else None,
        "resume_walk": {"turns": len(walk), "wall_ms": sum(w.get("wall_ms") or 0 for w in walk),
                        "failed_turns": sum(1 for w in walk if not w.get("ok"))},
        # P5-2 (absent before): pager jumps; a fallback's 「下一页」 turns are counted in resume_walk above
        **({"resume_jump": {"jumps": len(jumps), "wall_ms": sum(j.get("wall_ms") or 0 for j in jumps),
                            "arrived": sum(1 for j in jumps if j.get("ok")),
                            "fallback_walk": sum(1 for j in jumps if j.get("outcome") == "FALLBACK_WALK"),
                            "stopped": sum(1 for j in jumps if j.get("outcome") == "STOP")}} if jumps else {}),
        "fast_pages": (
            {"confirmed_fast": sum(1 for p in fast if p.get("fast_outcome") == "CONFIRMED_FAST"),
             "fallback_p4": sum(1 for p in fast if p.get("fast_outcome") == "FALLBACK_P4"),
             **({"confirmed_single_page_no_pager": sum(
                 1 for p in fast if p.get("fast_outcome") == "CONFIRMED_SINGLE_PAGE_NO_PAGER")}
                if any(p.get("fast_outcome") == "CONFIRMED_SINGLE_PAGE_NO_PAGER" for p in fast) else {})}
            if fast else None),
        "elapsed_s": round(sum(float(s.get("elapsed_s") or 0) for s in segs), 1),
        "stops": [{"segment_key": s.get("segment_key"), "status": s.get("status"), "stop_reason": s.get("stop_reason")}
                  for s in segs],
        "scan_profiles": sorted({str(s.get("scan_profile")) for s in segs}),
    }


# ---------------------------------------------------------------- per SKU / batch / job (derived)


def _run_dirs_of(entry: dict[str, Any]) -> list[Path]:
    out: list[Path] = []
    for x in [entry] + list(entry.get("attempts") or []):
        rd = (x.get("collect") or {}).get("run_dir")
        rd = rpaths.localize(rd) if rd else None
        if rd and rd not in out:
            out.append(rd)
    return out


def sku_perf(entry: dict[str, Any]) -> dict[str, Any]:
    runs = []
    for rd in _run_dirs_of(entry):
        f = rd / PERF_FILE
        if f.is_file():
            try:
                runs.append({"run_dir": str(rd), "source": MEASURED, "totals": _read(f).get("totals")})
                continue
            except (OSError, ValueError):
                pass
        runs.append({"run_dir": str(rd), "source": UNAVAILABLE, "totals": None,
                     "note": "该运行没有性能记录（v4.2.3-p5 之前的采集；可用 recompute 只读重算）"})
    acc: dict[str, Any] = {}
    pages = products = segs = 0
    elapsed = 0.0
    walk = 0
    for r in runs:
        t = r.get("totals") or {}
        if t.get("commands"):
            _add_counts(acc, t["commands"])
        pages += len(t.get("pages_confirmed") or [])
        products += int(t.get("products_on_confirmed_pages") or 0)
        segs += int(t.get("segments") or 0)
        elapsed += float(t.get("elapsed_s") or 0)
        walk += int((t.get("resume_walk") or {}).get("turns") or 0)
    return {"sku": entry.get("sku"), "status": entry.get("status"), "stop_reason": entry.get("stop_reason"),
            "runs": runs, "all_measured": bool(runs) and all(r["source"] == MEASURED for r in runs),
            "segments": segs, "pages_confirmed": pages, "products": products, "elapsed_s": round(elapsed, 1),
            "resume_walk_turns": walk, "commands": acc or None}


SUMMARY_CSV_HEAD = ["sku", "status", "stop_reason", "all_measured", "segments", "pages_confirmed", "products",
                    "elapsed_s", "bsk_calls", "bsk_ms", "failed", "settled_syncs", "sync", "dom_extract", "scroll",
                    "turn_action", "wait", "resume_walk_turns"]


def _csv_row(s: dict[str, Any]) -> list[Any]:
    c = s.get("commands") or {}
    bc = c.get("by_category") or {}
    n = lambda k: (bc.get(k) or {}).get("n", 0)  # noqa: E731
    return [s.get("sku"), s.get("status"), s.get("stop_reason") or "", s.get("all_measured"), s.get("segments"),
            s.get("pages_confirmed"), s.get("products"), s.get("elapsed_s"), c.get("calls", ""), c.get("ms", ""),
            c.get("failed", ""), c.get("settled_syncs", ""), n("sync"), n("dom_extract"), n("scroll"), n("turn_action"),
            n("wait"), s.get("resume_walk_turns")]


def write_batch_summary(batch_dir: Path, ck: dict[str, Any]) -> dict[str, Any] | None:
    """Derived: rewritten from the run dirs each time. Returns the summary, or None if it could not be written."""
    try:
        skus = [sku_perf(e) for e in ck.get("skus") or []]
        acc: dict[str, Any] = {}
        for s in skus:
            if s.get("commands"):
                _add_counts(acc, s["commands"])
        doc = {"perf_rules": PERF_RULES, "batch_id": ck.get("batch_id"), "scan_profile": ck.get("scan_profile") or "p4",
               "updated_at_utc": utc_iso(), "skus": skus,
               "totals": {"bsk": acc or None, "elapsed_s": round(sum(s["elapsed_s"] for s in skus), 1),
                          "pages_confirmed": sum(s["pages_confirmed"] for s in skus),
                          "products": sum(s["products"] for s in skus),
                          "all_measured": all(s["all_measured"] for s in skus if s["runs"])}}
        write_json_atomic(Path(batch_dir) / SUMMARY_FILE, doc)
        tmp = Path(batch_dir) / f".perf_summary.{os.getpid()}.csv.tmp"
        with tmp.open("w", encoding="utf-8-sig", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(SUMMARY_CSV_HEAD)
            for s in skus:
                w.writerow(_csv_row(s))
        os.replace(tmp, Path(batch_dir) / "perf_summary.csv")
        return doc
    except Exception:  # noqa: BLE001 — statistics must never break a batch
        return None


def write_job_summary(job_dir: Path) -> dict[str, Any] | None:
    try:
        job = _read(Path(job_dir) / "job.json")
        batches = []
        acc: dict[str, Any] = {}
        for b in job.get("batches") or []:
            bd = Path(job_dir) / "batches" / b["id"]
            ck = _read(bd / "batch_checkpoint.json")
            s = write_batch_summary(bd, ck)
            if s:
                batches.append({"batch_id": b["id"], "totals": s["totals"]})
                if (s["totals"] or {}).get("bsk"):
                    _add_counts(acc, s["totals"]["bsk"])
        doc = {"perf_rules": PERF_RULES, "job_id": job.get("job_id"), "updated_at_utc": utc_iso(), "batches": batches,
               "totals": {"bsk": acc or None, "elapsed_s": round(sum(b["totals"]["elapsed_s"] for b in batches), 1),
                          "pages_confirmed": sum(b["totals"]["pages_confirmed"] for b in batches),
                          "products": sum(b["totals"]["products"] for b in batches)}}
        write_json_atomic(Path(job_dir) / SUMMARY_FILE, doc)
        return doc
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- history (read-only recompute)


def _est_read_calls(recovery: dict[str, Any] | None) -> int:
    """p4 call model of one read_search_state recovery (v4.2.3-p1/p2 code): each wait = 1 wait-ms; each settled
    resync = cooperate wait + cooperate sync --settle + tab list; each recovery read = 1 evaluate."""
    if not recovery:
        return 0
    waits = len(recovery.get("waits_ms") or [])
    resyncs = sum(1 for e in (recovery.get("timeline") or []) if e.get("stage") == "page_state")
    return waits + 3 * resyncs + int(recovery.get("recovery_reads") or 0)


def estimate_page_calls(page: dict[str, Any]) -> int:
    """p4 call model of collect_one_page_bsk (ESTIMATED): wait-for-element + wait-ms + dependency read; each pass
    sync + evaluate; each scroll sync + evaluate + wait-ms; tail SCROLL_TO_NEXT (2) + wait + EXTRACT (2); recoveries."""
    passes = len(page.get("scroll_meta") or [])
    scrolls = int(page.get("scroll_count") or 0)
    tail = 5 if page.get("load_status") not in ("EXTRACTION_FAILED", "PAGE_TAB_HIDDEN") else 0
    rec = sum(_est_read_calls(r) for r in page.get("state_read_recoveries") or [])
    return 3 + 2 * passes + 3 * scrolls + tail + rec + 1  # + screenshot


def estimate_turn_calls(turn: dict[str, Any]) -> int:
    """p4 call model of turn_to_next_page from its saved stages (ESTIMATED)."""
    n = 2  # pre-turn EXTRACT (sync + evaluate)
    cost = {"scroll_to_next": 3, "mark_next": 2, "resync_settle": 1, "mark_next_after_resync": 1,
            "click_native": 4, "click_native_after_resync": 1, "verify_after_click_error": 2, "click_js_fallback": 2}
    for s in ((turn.get("click") or {}).get("stages") or []):
        n += 0 if s.get("skipped") else cost.get(s.get("stage"), 1)
    rs = ((turn.get("wait") or {}).get("read_stats") or turn.get("read_stats") or {})
    # a successful turn file keeps no read_stats: at least the one confirming read happened (lower bound)
    reads = int(rs.get("reads") or (1 if turn.get("ok") else 0))
    # wait-for-element; each read = sync + evaluate, except a read on a settled-resync receipt (evaluate only, the
    # settle itself being the other call) — 2 per read either way; wait-ms after every read but the last
    n += 1 + 2 * reads + max(0, reads - 1)
    return n


def recompute_run(run_dir: Path) -> dict[str, Any]:
    """Read-only. Never writes into run_dir."""
    rd = Path(run_dir)
    cp = _read(rd / "checkpoint.json")
    pages = []
    for pf in sorted((rd / "pages").glob("page_*.json")):
        p = _read(pf)
        pages.append({"page": p.get("page"), "products": len(p.get("rows") or []),
                      "load_status": p.get("load_status"), "page_load_coverage": p.get("page_load_coverage"),
                      "scroll_passes": len(p.get("scroll_meta") or []), "scrolls": p.get("scroll_count"),
                      "state_read_recoveries": len(p.get("state_read_recoveries") or []),
                      "collected_at_utc": p.get("collected_at_utc"),
                      "est_collect_calls": estimate_page_calls(p), "source": {"products/passes/scrolls": MEASURED,
                                                                              "est_collect_calls": ESTIMATED}})
    turns = {}
    for tf in sorted(rd.glob("page_turn_*.json")):
        t = _read(tf)
        turns[int(tf.stem.rsplit("_", 1)[1])] = {"ok": t.get("ok"), "est_calls": estimate_turn_calls(t)}
    times = []
    for a, b in zip(pages, pages[1:]):
        try:
            d = (datetime.fromisoformat(str(b["collected_at_utc"])) - datetime.fromisoformat(str(a["collected_at_utc"])))
            if 0 < d.total_seconds() < 600:
                times.append(d.total_seconds())
        except (TypeError, ValueError):
            pass
    segs = cp.get("resume_segments") or []
    walk_turns = sum(max(0, int(s.get("from_page") or 1) - 1) for s in segs)
    stop = rd / "bsk_session_stop.json"
    last_seg = {"source": UNAVAILABLE}
    if stop.is_file():
        s = _read(stop)
        if isinstance(s.get("command_counts"), dict):
            last_seg = {"source": MEASURED, "counts": s["command_counts"], "note": "v4.2.3-p5 完整计数（最后一段）"}
        else:
            log = s.get("command_log") or []
            last_seg = ({"source": MEASURED, "counts": _compact(summarize(log)), "note": "最后一段命令记录完整（未达 80 条上限）"}
                        if len(log) < LEGACY_LOG_CAP else
                        {"source": UNAVAILABLE, "logged_entries": len(log),
                         "note": f"最后一段命令记录被截断在 {LEGACY_LOG_CAP} 条，且每段覆盖上一段：精确调用数不可得"})
    est_total = sum(p["est_collect_calls"] for p in pages) + sum(t["est_calls"] for t in turns.values())
    return {
        "perf_rules": PERF_RULES, "recomputed_at_utc": utc_iso(), "run_id": rd.name, "query": cp.get("query"),
        "status": cp.get("status"), "stop_reason": cp.get("stop_reason"), "pages_completed": cp.get("pages_completed"),
        "pages": pages, "turns": turns,
        "page_cycle_s_avg": {"value": round(sum(times) / len(times), 1) if times else None, "source": DERIVED,
                             "note": "相邻两页 collected_at 之差（含翻页），跨分段间隔已排除"},
        "resume_walk": {"segments": len(segs), "turns": walk_turns, "source": DERIVED,
                        "note": "由每段起始页推算（假设翻页定位都完成）；耗时不可得", "wall_ms": UNAVAILABLE},
        "calls_estimated_p4_model": {"value": est_total, "source": ESTIMATED,
                                     "note": "按 p4 代码调用模型从页面/翻页证据重建；未含打开搜索与续采定位翻页"},
        "last_segment_commands": last_seg,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="PriceRadar perf statistics (read-only recompute of old runs)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("recompute")
    r.add_argument("--run-dir", action="append", required=True, type=Path)
    r.add_argument("--out", required=True, type=Path, help="a NEW folder; never inside a run dir")
    a = ap.parse_args(argv)
    out = a.out.resolve()
    for rd in a.run_dir:
        if rd.resolve() == out or rd.resolve() in out.parents:
            print("拒绝：--out 不能位于采集目录内（历史证据只读）", file=sys.stderr)
            return 2
    out.mkdir(parents=True, exist_ok=False)
    rows = []
    for rd in a.run_dir:
        res = recompute_run(rd)
        write_json_atomic(out / f"{rd.name}_perf_recomputed.json", res)
        ls = res["last_segment_commands"]
        rows.append([res["run_id"], res["query"], res["status"], len(res["pages"]),
                     sum(p["products"] for p in res["pages"]), res["page_cycle_s_avg"]["value"],
                     res["resume_walk"]["turns"], res["calls_estimated_p4_model"]["value"], ls["source"],
                     (ls.get("counts") or {}).get("calls", "")])
    with (out / "recompute_summary.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["run_id", "query", "status", "pages", "products", "page_cycle_s_avg(DERIVED)",
                    "resume_walk_turns(DERIVED)", "calls_p4_model(ESTIMATED)", "last_segment_source", "last_segment_calls"])
        w.writerows(rows)
    print(f"out={out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
