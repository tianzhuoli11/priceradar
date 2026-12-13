"""p5 patch rehearsal on a full copy of the official runtime.

  python p5_rehearsal.py snap <runtime> <out.json>       full sha256 of artifacts/ + program files + history facts
  python p5_rehearsal.py cmp <a.json> <b.json>           compare two snapshots
"""
import hashlib
import json
import sys
from pathlib import Path

JOB = "20261203T125453Z_ff8bc81a"
RUNS = {"B913A1S": "20261203T130731Z_collect_3bbcf1", "B913A": "20261203T131300Z_collect_fb886d",
        "BJ02A1C": "20261206T152019Z_collect_3ac23c"}
B913AC_RUNS = ["20261205T093836Z_collect_9fa347", "20261205T095358Z_collect_78644f", "20261205T100340Z_collect_7223fd",
               "20261206T143033Z_collect_c16ba8"]


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def tree(d):
    return {p.relative_to(d).as_posix(): sha(p) for p in sorted(d.rglob("*")) if p.is_file() and "__pycache__" not in p.parts}


def digest(t):
    return hashlib.sha256(json.dumps(t, sort_keys=True).encode()).hexdigest()[:16]


def run_facts(rd):
    ck = json.loads((rd / "checkpoint.json").read_text(encoding="utf-8"))
    c = json.loads((rd / "all_candidates.json").read_text(encoding="utf-8"))
    rows = c if isinstance(c, list) else (c.get("candidates") or c.get("items") or [])
    ids = {str(r.get("product_id") or r.get("jd_product_id")) for r in rows}
    hints = []
    ps = rd / "pages_summary.json"
    if ps.exists():
        hints = [p.get("total_pages_hint") for p in json.loads(ps.read_text(encoding="utf-8"))]
    return {"status": ck.get("status"), "pages": ck.get("pages_completed"), "next": ck.get("next_page_to_collect"),
            "unique": len(ids), "total_hints": sorted({h for h in hints if h}), "digest": digest(tree(rd))}


def snap(rt, out):
    art = rt / "artifacts"
    t = tree(art)
    jd = art / "workbuddy_jobs" / JOB
    bck = json.loads((jd / "batches" / "batch01" / "batch_checkpoint.json").read_text(encoding="utf-8"))
    ents = {e["sku"]: e for e in bck["skus"]}
    hist = {}
    for sku, rid in RUNS.items():
        e = ents[sku]
        hist[sku] = {"entry": {k: e.get(k) for k in ("status", "pages_confirmed", "total_pages_hint", "p5f_run_id")},
                     "run": run_facts(art / "collect_all_runs" / rid)}
    hist["B913AC"] = {"entry": {k: ents["B913AC"].get(k) for k in ("status", "pages_confirmed", "p5f_run_id")} | {"deferred": bool(ents["B913AC"].get("deferred"))},
                      "runs": {r: run_facts(art / "collect_all_runs" / r) for r in B913AC_RUNS}}
    hist["BJ00AB"] = {"entry": {k: ents["BJ00AB"].get(k) for k in ("status", "pages_confirmed")}}
    reports = sorted(p.relative_to(art).as_posix() for p in jd.rglob("*.html"))
    prog = {k: v for k, v in tree(rt).items() if not k.startswith(("artifacts/", ".venv/", "logs/"))}
    doc = {"runtime": str(rt), "version": (rt / "VERSION").read_text(encoding="utf-8").strip(),
           "artifacts_files": len(t), "artifacts_digest": digest(t), "artifacts": t,
           "program_digest": digest(prog), "program": prog, "history": hist, "report_html": reports}
    Path(out).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: doc[k] for k in ("version", "artifacts_files", "artifacts_digest", "program_digest")}, ensure_ascii=False))
    print(json.dumps(hist, ensure_ascii=False, indent=1))
    print("report html files:", len(reports))


def cmp(a, b):
    A, B = (json.loads(Path(x).read_text(encoding="utf-8")) for x in (a, b))
    ka, kb = A["artifacts"], B["artifacts"]
    print("artifacts identical:", ka == kb, f"({len(ka)} vs {len(kb)} files)")
    for k in sorted(set(ka) | set(kb)):
        if ka.get(k) != kb.get(k):
            print("  artifacts diff:", k, "missing" if k not in kb else ("new" if k not in ka else "changed"))
    pa, pb = A["program"], B["program"]
    ch = sorted(k for k in set(pa) | set(pb) if pa.get(k) != pb.get(k))
    print("program files changed:", len(ch))
    for k in ch:
        print("  ", k, "new" if k not in pa else ("removed" if k not in pb else "changed"))
    print("history identical:", A["history"] == B["history"])


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    if sys.argv[1] == "snap":
        snap(Path(sys.argv[2]), sys.argv[3])
    else:
        cmp(sys.argv[2], sys.argv[3])
