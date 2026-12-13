"""P5-2 L2 preparation (read-only on the job/run; writes only under artifacts/p5_2/l2_<stamp>/): baseline hashes, a full
backup copy of the BJ02A1C run 3ac23c and of the job's batch01 folder, and the R1/R2 decision preview exactly as
`PR resume --job … --nav-strategy jump --confirm-jd-ok` would compute it (no BSK, no JD)."""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

RT = Path(r"C:\PR5R\runtime")
OFFICIAL = Path(r"C:\PR423\priceradar-v4.2.3-windows-test-full\PriceRadar-v4.2.3-Win\runtime")
JOB = "20261203T125453Z_ff8bc81a"
RUN = "20261206T152019Z_collect_3ac23c"
SKU = "BJ02A1C"
sys.path.insert(0, str(RT / "scripts"))


def tree(d: Path) -> dict[str, str]:
    return {p.relative_to(d).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(d.rglob("*")) if p.is_file() and "__pycache__" not in p.parts}


def digest(t: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(t, sort_keys=True).encode()).hexdigest()[:16]


def snapshot() -> dict:
    run = RT / "artifacts" / "collect_all_runs" / RUN
    jobd = RT / "artifacts" / "workbuddy_jobs" / JOB
    bd = jobd / "batches" / "batch01"
    rt_ = tree(run)
    ck = json.loads((run / "checkpoint.json").read_text(encoding="utf-8"))
    cands = json.loads((run / "all_candidates.json").read_text(encoding="utf-8"))
    rows = cands if isinstance(cands, list) else (cands.get("candidates") or cands.get("items") or [])
    bck = json.loads((bd / "batch_checkpoint.json").read_text(encoding="utf-8"))
    e = next(x for x in bck["skus"] if x["sku"] == SKU)
    key = [k for k in ("first_four_pages",)]
    return {
        "run_dir_files": len(rt_), "run_dir_digest": digest(rt_),
        "key_files": {k: rt_[k] for k in sorted(rt_) if k.startswith("pages/page_00") or k in (
            "checkpoint.json", "pages_summary.json", "all_candidates.json", "all_candidates.csv", "coverage.json",
            "occurrences.json", "card_occurrences.json")},
        "run_checkpoint": {k: ck.get(k) for k in ("run_id", "status", "pages_completed", "next_page_to_collect", "stop_reason",
                                                  "integrity", "resume_segments", "max_pages")},
        "all_candidates_rows": len(rows),
        "unique_product_ids": len({str(r.get("product_id") or r.get("sku_id") or r.get("id")) for r in rows if isinstance(r, dict)}),
        "batch_dir_digest": digest(tree(bd)),
        "batch_checkpoint_sha": hashlib.sha256((bd / "batch_checkpoint.json").read_bytes()).hexdigest(),
        "entry": {k: e.get(k) for k in ("sku", "status", "stop_reason", "pages_confirmed", "unique_products", "collect",
                                        "active_run", "attempt_in_progress", "deferred", "candidates", "red_line")},
        "batch_stop_reason": bck.get("stop_reason"),
        "other_skus": [{k: x.get(k) for k in ("sku", "status")} | {"deferred": bool(x.get("deferred"))} for x in bck["skus"]],
        "latest_report": json.loads((jobd / "latest_report.json").read_text(encoding="utf-8")) if (jobd / "latest_report.json").exists() else None,
    }


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    import p10_skill_entry as pe  # the test runtime's entry (PROJECT_ROOT = C:\PR5R\runtime)
    assert Path(pe.PROJECT_ROOT).resolve() == RT.resolve(), pe.PROJECT_ROOT
    mode = sys.argv[1] if len(sys.argv) > 1 else "before"
    base = RT / "artifacts" / "p5_2"
    if mode == "before":
        d = base / ("l2_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
        d.mkdir(parents=True)
        (base / "l2_current.txt").write_text(str(d), encoding="utf-8")
    else:
        d = Path((base / "l2_current.txt").read_text(encoding="utf-8").strip())
    snap = snapshot()
    import os
    if os.environ.get("PR_L2_FORBID"):  # under the isolation guard: the official runtime is not touched at all
        snap["official_runtime"] = "not read (isolation guard active)"
    else:
        ot = tree(OFFICIAL)
        snap["official_runtime"] = {"files": len(ot), "digest": digest(ot)}
    if mode == "before":
        shutil.copytree(RT / "artifacts" / "collect_all_runs" / RUN, d / "backup" / "run" / RUN)
        shutil.copytree(RT / "artifacts" / "workbuddy_jobs" / JOB / "batches" / "batch01", d / "backup" / "batch01")
        jd = pe.job_dir(JOB)
        _job, bd, ck, tinfo = pe.load_batch(jd)
        e = next(x for x in ck["skus"] if x["sku"] == SKU)
        decs = pe.recovery_decisions(ck, set())
        snap["decision_preview"] = next((x for x in decs if x.get("sku") == SKU), decs)
        snap["all_decisions"] = [{k: x.get(k) for k in ("sku", "action", "code", "blocked")} for x in decs]
        snap["interrupted_findings"] = pe.interrupted_findings(jd, collector_running=False)
        v = pe.verify_active_for_resume(jd, bd, ck, tinfo, e)
        snap["verify_active_for_resume"] = {"ok": v.get("ok"), "reasons": v.get("reasons"), "run_dir": (v.get("facts") or {}).get("run_dir")}
        snap["active_run_dir_resolved"] = str(pe.ptr.active_run_dir(e))
        snap["recorded_run_dir"] = (e.get("collect") or {}).get("run_dir")
        snap["recorded_is_foreign"] = pe.ptr.rpaths.is_foreign((e.get("collect") or {}).get("run_dir"))
        snap["active_run_id"] = pe.ptr.active_run_id(e)
        snap["gate"] = json.loads((RT / "artifacts" / "workbuddy_jobs" / "access_gate.json").read_text(encoding="utf-8"))
    (d / f"snapshot_{mode}.json").write_text(json.dumps(snap, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(json.dumps(snap, ensure_ascii=False, indent=1, default=str)[:6000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
