"""
OFFLINE FIX VERIFICATION — card-slot merge (p5_bsk_runtime.merge_card_occurrences).
No JD, no browser. Historical runs are COPIED, never modified.

For each counted page of a historical p5f run, the per-pass snapshots are rebuilt from the
page file's merged card_occurrences (first scroll_pass + scroll_passes_seen; later passes use
the first-seen y — the old 40px rule guarantees they were within 40px of it), then re-merged
with the current merge function. The copy's card_occurrences.json is rewritten exactly the
way p5f.process_page_result does (model tags + page + card_occurrence_no), and screened again
through p5p/p5n to compare products and candidates field by field with the original result.

Usage: python scripts/fixtures/card_occurrence_fix_replay.py
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
RUNS = ROOT / "artifacts" / "collect_all_runs"
AFH = ROOT / "artifacts" / "afh_source" / "AFH 监控品项与红线价.xlsx"
BATCH = ROOT / "artifacts" / "batch_inputs" / "afh_import_20261116T033038Z" / "batch_input.xlsx"
CASES = [
    {"sku": "B913AC", "run": "20261119T044711Z_collect_f9ea74",
     "orig_candidates": ROOT / "artifacts/fast_price_visibility_tests/20261119T044700Z/live/20261119T044710Z_live/skus/B913AC/batch_candidates_sku.json"},
    {"sku": "B913A", "run": "20261118T092219Z_collect_33eb7a",
     "orig_candidates": ROOT / "artifacts/fast_price_visibility_tests/20261119T044700Z/offline_b913a_history/20261119T044701Z_offline/skus/B913A/batch_candidates_sku.json"},
]
LIVE_BATCHES = [ROOT / "artifacts/fast_price_batch_runs/20261118T100422Z_live",
                ROOT / "artifacts/fast_price_visibility_tests/20261119T044700Z/live/20261119T044710Z_live"]
PY = sys.executable


def load(stem: str) -> Any:
    spec = importlib.util.spec_from_file_location(f"fx_{stem}", SCRIPTS / f"{stem}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPTS))
    spec.loader.exec_module(mod)
    return mod


MERGE_KEYS = ("occurrence_no", "scroll_passes_seen", "observations", "card_abs_y_last")


def rebuild_snapshots(page_occ: list[dict[str, Any]]) -> dict[int, list[dict[str, Any]]]:
    snaps: dict[int, list[dict[str, Any]]] = {}
    for r in page_occ:
        passes = r.get("scroll_passes_seen") or [r.get("scroll_pass")]
        base = {k: v for k, v in r.items() if k not in MERGE_KEYS}
        for p in passes:
            if isinstance(p, int):
                snaps.setdefault(p, []).append({**base, "scroll_pass": p})
    for p in snaps:
        snaps[p].sort(key=lambda o: (o.get("card_abs_y") or 0))
    return dict(sorted(snaps.items()))


def main() -> int:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = ROOT / "artifacts" / "card_occurrence_fix_tests" / ts
    out.mkdir(parents=True, exist_ok=False)
    rt = load("p5_bsk_runtime")
    p5f = load("p5f_collect_all_links")
    p5p = load("p5p_fast_price_batch")
    tinfo = p5p.build_targets(AFH, BATCH)
    checks: list[dict[str, Any]] = []

    def check(name, cond, detail=None, section="real_history_replay"):
        checks.append({"section": section, "name": name, "pass": bool(cond), "detail": detail})

    counts: dict[str, Any] = {"nature": "OFFLINE FIX VERIFICATION — replay of historical p5f evidence, not a JD collection", "runs": {}}
    for case in CASES:
        src = RUNS / case["run"]
        cov = json.loads((src / "coverage.json").read_text(encoding="utf-8"))
        per_page, new_all = [], []
        for p in cov["pages"]:
            pf = json.loads((src / "pages" / f"page_{int(p['page']):03d}.json").read_text(encoding="utf-8"))
            old = pf.get("card_occurrences") or []
            snaps = rebuild_snapshots(old)
            acc: list[dict[str, Any]] = []
            for _p, snap in snaps.items():
                rt.merge_card_occurrences(acc, snap)
            max_snapshot = max((len(s) for s in snaps.values()), default=0)
            ids = {o["jd_product_id"] for o in old}
            repeats = sum(1 for o in old if o.get("occurrence_kind") == "repeat_in_snapshot")
            per_page.append({"page": p["page"], "slots_before": len(old), "slots_after": len(acc), "unique_ids": len(ids),
                             "largest_single_snapshot": max_snapshot, "repeat_in_snapshot_before": repeats,
                             "repeat_in_snapshot_after": sum(1 for o in acc if o.get("occurrence_kind") == "repeat_in_snapshot"),
                             "drift_merges": sum(1 for o in acc for ob in (o.get("observations") or []) if ob.get("page_shift_applied")),
                             "snapshot_passes": list(snaps)})
            # same as p5f.process_page_result: own model tag per slot, page, running number
            for co in p5f.apply_model_tags(acc, cov.get("expected_model")):
                new_all.append({**co, "page": p["page"], "source": "search_serp_collect_all", "card_occurrence_no": len(new_all) + 1})
        # copy run → rewrite only card_occurrences.json + capture stats in the COPY
        dst = out / "replay_runs" / f"{case['run']}__offline_fix"
        shutil.copytree(src, dst)
        tiles = json.loads((src / "no_sku_ad_tiles.json").read_text(encoding="utf-8"))
        (dst / "card_occurrences.json").write_text(json.dumps(new_all, ensure_ascii=False, indent=1), encoding="utf-8")
        cov2 = dict(cov)
        cov2["card_price_capture"] = p5f.card_price_capture_stats(new_all, tiles)
        cov2["offline_fix_replay"] = {"source_run": case["run"], "note": "离线修复验证：card_occurrences 由历史证据按新合并规则重算，非京东现场采集"}
        (dst / "coverage.json").write_text(json.dumps(cov2, ensure_ascii=False, indent=1), encoding="utf-8")
        (dst / "OFFLINE_FIX_REPLAY.txt").write_text(f"离线修复验证副本，源：artifacts/collect_all_runs/{case['run']}（未修改）。不是新的京东采集。\n", encoding="utf-8")
        before = json.loads((src / "card_occurrences.json").read_text(encoding="utf-8"))
        cap_b, cap_a = cov["card_price_capture"], cov2["card_price_capture"]
        # screen the copy through p5p (offline) and compare with the original result
        bd = out / "screen" / case["sku"]
        bd.mkdir(parents=True)
        targets = p5p.select_targets(tinfo, case["sku"])
        ck = p5p.run_batch(bd, targets, collector=None, offline_runs={case["sku"]: dst}, label=f"离线修复验证：{case['sku']}（非现场）")
        summ = p5p.write_batch_reports(bd, ck, tinfo)
        e = ck["skus"][0]
        new_c = json.loads((bd / "skus" / case["sku"] / "batch_candidates_sku.json").read_text(encoding="utf-8"))
        old_c = json.loads(case["orig_candidates"].read_text(encoding="utf-8"))
        key = lambda c: (c["data_sku"], str(c["screen_min"]), str(c["main_price"]), str(c["gray_price"]), c["shop"],  # noqa: E731
                         c["model_judgement"], c["bucket"], c["tier"], c["pack_hint"], tuple(c["all_titles"]), bool(c["ad_any"]))
        # original product-level summary of the original screen
        orig_sum = json.loads(next((case["orig_candidates"].parent.glob("*/summary.json"))).read_text(encoding="utf-8"))
        new_sum = json.loads((Path(e["p5n_report_dir"]) / "summary.json").read_text(encoding="utf-8"))
        same_keys = ("unique_products", "model_target", "model_other", "model_unknown", "model_conflict", "candidates_total",
                     "candidates_p1", "candidates_p2", "candidates_p3", "other_model_low_excluded", "other_brand_products",
                     "equal_red_line_not_low", "price_unknown", "no_id_ads", "no_id_ads_raw_records")
        diff = {k: (orig_sum[k], new_sum[k]) for k in same_keys if orig_sum[k] != new_sum[k]}
        counts["runs"][case["sku"]] = {
            "source_run": case["run"], "replay_copy": str(dst.relative_to(ROOT)),
            "slots_before": len(before), "slots_after": len(new_all), "per_page": per_page,
            "unique_ids_before": len({o["jd_product_id"] for o in before}), "unique_ids_after": len({o["jd_product_id"] for o in new_all}),
            "price_ok_before": cap_b["price_ok"], "price_ok_after": cap_a["price_ok"], "shop_ok_before": cap_b["shop_ok"], "shop_ok_after": cap_a["shop_ok"],
            "screen_before": {k: orig_sum[k] for k in same_keys}, "screen_after": {k: new_sum[k] for k in same_keys},
            "raw_card_records_before": orig_sum["raw_card_records"], "raw_card_records_after": new_sum["raw_card_records"],
            "screen_diff": diff, "batch_report_dir": str(bd.relative_to(ROOT)), "output_consistency": summ["output_consistency"],
        }
        r = counts["runs"][case["sku"]]
        check(f"{case['sku']}: every page after-merge slots == largest single snapshot",
              all(pp["slots_after"] == pp["largest_single_snapshot"] for pp in per_page),
              [(pp["page"], pp["slots_before"], pp["slots_after"], pp["largest_single_snapshot"]) for pp in per_page])
        check(f"{case['sku']}: genuine same-id repeats kept", all(pp["repeat_in_snapshot_after"] == pp["repeat_in_snapshot_before"] for pp in per_page))
        check(f"{case['sku']}: unique ids unchanged", r["unique_ids_before"] == r["unique_ids_after"], (r["unique_ids_before"], r["unique_ids_after"]))
        check(f"{case['sku']}: screening summary unchanged except raw slot count", not diff, diff)
        check(f"{case['sku']}: candidate list identical field by field", sorted(map(key, old_c)) == sorted(map(key, new_c)), (len(old_c), len(new_c)))
        check(f"{case['sku']}: price/shop OK rate unchanged (100% before → after)",
              cap_b["price_ok"] / max(1, cap_b["card_occurrences"]) == cap_a["price_ok"] / max(1, cap_a["card_occurrences"])
              and cap_b["shop_ok"] / max(1, cap_b["card_occurrences"]) == cap_a["shop_ok"] / max(1, cap_a["card_occurrences"]),
              (cap_b, cap_a))
        check(f"{case['sku']}: HTML/Excel/CSV consistent", summ["output_consistency"]["consistent"], summ["output_consistency"])
        cross = {o["jd_product_id"] for o in new_all if o["page"] == 1} & {o["jd_product_id"] for o in new_all if o["page"] == 2}
        check(f"{case['sku']}: cross-page occurrences kept per page", all(sum(1 for o in new_all if o["jd_product_id"] == i and o["page"] == pg) >= 1
                                                                          for i in cross for pg in (1, 2)), sorted(cross)[:5])

    # search terms (read-only): target query vs run evidence
    terms = []
    for b in LIVE_BATCHES:
        ck = json.loads((b / "batch_checkpoint.json").read_text(encoding="utf-8"))
        for e in ck["skus"]:
            rd = (e.get("collect") or {}).get("run_dir")
            cov = json.loads((Path(rd) / "coverage.json").read_text(encoding="utf-8")) if rd else {}
            osp = Path(rd) / "bsk_open_search.json" if rd else None
            kw = ((json.loads(osp.read_text(encoding="utf-8")).get("state") or {}).get("search_keyword_input")) if osp and osp.exists() else None
            log = (b / "logs" / f"p5f_{e['sku']}.log")
            cmd_q = None
            if log.exists():
                first = log.read_text(encoding="utf-8").splitlines()[0]
                parts = first.split()
                cmd_q = parts[parts.index("--query") + 1] if "--query" in parts else None
            terms.append({"batch": b.name, "sku": e["sku"], "target_search_query": e.get("search_query"), "p5f_cli_query": cmd_q,
                          "coverage_query": cov.get("query"), "search_keyword_input": kw,
                          "search_box_check": "SEARCH_BOX_UNVERIFIED" if kw is None else "READ",
                          "query_consistent": e.get("search_query") == cov.get("query") == (cmd_q or e.get("search_query"))})
    counts["search_terms"] = terms
    check("search terms: target = p5f CLI = coverage query for every SKU", all(t["query_consistent"] for t in terms),
          [(t["sku"], t["target_search_query"], t["coverage_query"]) for t in terms], section="search_terms")
    check("search box read-back explicitly UNVERIFIED (not claimed verified)", all(t["search_box_check"] == "SEARCH_BOX_UNVERIFIED" for t in terms),
          [t["search_keyword_input"] for t in terms], section="search_terms")

    # regressions (synthetic self-checks + integration replay)
    reg = []
    for name, cmd in [("p5f --self-check", [PY, str(SCRIPTS / "p5f_collect_all_links.py"), "--self-check"]),
                      ("p5p --self-check", [PY, str(SCRIPTS / "p5p_fast_price_batch.py"), "--self-check"]),
                      ("p5n --self-check", [PY, str(SCRIPTS / "p5n_card_price_screen.py"), "--self-check"]),
                      ("priceradar_model_match", [PY, str(SCRIPTS / "priceradar_model_match.py")]),
                      ("integration replay (34)", [PY, str(SCRIPTS / "fixtures" / "card_price_integration_offline.py")])]:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=ROOT, timeout=900,
                           env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"})
        tail = [ln for ln in (p.stdout or "").splitlines() if ln.strip()][-1:] or [""]
        if name.startswith("integration"):
            tail = [ln for ln in p.stdout.splitlines() if ln.startswith("checks ")] or tail
        reg.append({"name": name, "exit": p.returncode, "tail": tail[0][:200]})
        check(name, p.returncode == 0, tail[0][:200], section="regression")
    (out / "regression_results.json").write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")
    counts["checks_total"], counts["checks_passed"] = len(checks), sum(c["pass"] for c in checks)
    counts["checks"] = checks
    (out / "before_after_counts.json").write_text(json.dumps(counts, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"out={out}")
    for c in checks:
        print(("PASS " if c["pass"] else "FAIL ") + f"[{c['section']}] {c['name']} :: {json.dumps(c['detail'], ensure_ascii=False, default=str)[:220]}")
    print(f"checks {counts['checks_passed']}/{counts['checks_total']}")
    return 0 if counts["checks_passed"] == counts["checks_total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
