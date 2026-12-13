import json, hashlib, sys
from pathlib import Path
RT=Path(r"C:\PR5R\runtime"); L2=RT/"artifacts/p5_2/l2_20261208T120822Z"
RUN="20261206T152019Z_collect_3ac23c"; R=RT/"artifacts/collect_all_runs"/RUN; BK=L2/"backup/run"/RUN
sha=lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
out={}
out["pages_1_4_identical"]={f"page_00{i}": sha(R/f"pages/page_00{i}.json")==sha(BK/f"pages/page_00{i}.json") for i in range(1,5)}
out["files_changed_vs_backup"]=sorted(p.relative_to(BK).as_posix() for p in BK.rglob("*") if p.is_file() and sha(p)!=sha(R/p.relative_to(BK)))
out["files_added"]=sorted(p.relative_to(R).as_posix() for p in R.rglob("*") if p.is_file() and not (BK/p.relative_to(R)).exists())
def ids(pg):
    d=json.loads((R/f"pages/page_{pg:03d}.json").read_text(encoding="utf-8"))
    rows=d if isinstance(d,list) else next((d[k] for k in ("cards","items","products","candidates","occurrences") if isinstance(d.get(k),list)),[])
    return [str(r.get("product_id") or r.get("sku_id") or r.get("id")) for r in rows if isinstance(r,dict)], (list(d.keys()) if isinstance(d,dict) else None)
P={}
for pg in range(1,8):
    l,keys=ids(pg); P[pg]=l
    if pg==5: out["page_json_keys"]=keys
old=set().union(*(set(P[i]) for i in range(1,5)))
out["per_page"]={pg:{"cards":len(P[pg]),"unique":len(set(P[pg])),"overlap_with_p1_4":len(set(P[pg])&old)} for pg in P}
new=set().union(*(set(P[i]) for i in range(5,8)))
out["union_all"]=len(old|new); out["old_unique"]=len(old); out["new_unique_p5_7"]=len(new); out["new_not_in_old"]=len(new-old)
c=json.loads((R/"all_candidates.json").read_text(encoding="utf-8")); rows=c if isinstance(c,list) else (c.get("candidates") or c.get("items") or [])
cid=[str(r.get("product_id") or r.get("sku_id") or r.get("id")) for r in rows]
out["all_candidates_rows"]=len(rows); out["all_candidates_unique"]=len(set(cid)); out["candidates_eq_union"]=set(cid)==(old|new)
ps=json.loads((R/"pages_summary.json").read_text(encoding="utf-8")); out["pages_summary_head"]=json.dumps(ps,ensure_ascii=False)[:900]
out["coverage_head"]=json.dumps(json.loads((R/"coverage.json").read_text(encoding="utf-8")),ensure_ascii=False)[:1200]
for f in ("page_turn_005.json","page_turn_006.json"):
    out[f]=json.loads((R/f).read_text(encoding="utf-8"))
perf=json.loads((R/"perf.json").read_text(encoding="utf-8")); out["perf_keys"]=list(perf)[:40] if isinstance(perf,dict) else type(perf).__name__
out["perf_head"]=json.dumps(perf,ensure_ascii=False)[:2500]
st=json.loads((R/"bsk_session_stop.json").read_text(encoding="utf-8")); out["session_stop_head"]=json.dumps(st,ensure_ascii=False)[:1500]
runs=sorted(p.name for p in (RT/"artifacts/collect_all_runs").iterdir() if p.stat().st_mtime>L2.stat().st_mtime-60)
out["run_dirs_touched_since_baseline"]=runs
bck=json.loads((RT/"artifacts/workbuddy_jobs/20261203T125453Z_ff8bc81a/batches/batch01/batch_checkpoint.json").read_text(encoding="utf-8"))
e=next(x for x in bck["skus"] if x["sku"]=="BJ02A1C")
out["entry_after"]={k:e.get(k) for k in ("status","stop_reason","pages_confirmed","total_pages","unique_products","collect","active_run","attempt_in_progress","run_chain","segments")}
out["others_after"]=[{k:x.get(k) for k in ("sku","status","pages_confirmed")}|{"deferred":bool(x.get("deferred"))} for x in bck["skus"]]
out["batch_stop_reason"]=bck.get("stop_reason")
bb=json.loads((L2/"backup/batch01/batch_checkpoint.json").read_text(encoding="utf-8"))
out["others_unchanged"]={x["sku"]: json.dumps(x,sort_keys=True)==json.dumps(next(y for y in bck["skus"] if y["sku"]==x["sku"]),sort_keys=True) for x in bb["skus"] if x["sku"]!="BJ02A1C"}
print(json.dumps(out,ensure_ascii=False,indent=1,default=str))
