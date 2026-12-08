"""
v4.2.3-p5 (P5-0) offline acceptance: performance statistics (priceradar_perf). No browser, no BrowserSkill, no JD.

  python scripts/fixtures/p5_perf_test.py

Uses the page-simulating fake of p5_scan_profile_test (JdSim) for real p5f runs in a temporary directory.
Statistics only: nothing here may change what is collected; a failure to write statistics never stops a collection.
"""

from __future__ import annotations

import copy
import csv
import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import p5_scan_profile_test as S  # noqa: E402  (shared fake + helpers; its checks are not run here)

perf = S.perf_mod
bsk = S.bsk
p5f = S.p5f
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond: Any, detail: Any = "") -> None:
    RESULTS.append((name, bool(cond), "" if cond else str(detail)[:700]))


class guard(S.guard):
    def __exit__(self, et, ev, tb) -> bool:
        if et is not None:
            import traceback
            check(f"case {self.n} 崩溃", False, "".join(traceback.format_exception(et, ev, tb))[-900:])
        return True


def tree_hash(d: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(d.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(d).as_posix().encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def seg(key: str, started: str, *, pages: list[tuple[int, bool]], calls: int, walk: int = 0) -> dict[str, Any]:
    return {"segment_key": key, "run_id": "r", "query": "q", "started_at_utc": started, "scan_profile": "p4",
            "status": "PARTIAL", "stop_reason": None, "elapsed_s": 10.0,
            "totals": {"calls": calls, "ms": calls * 10, "failed": 0, "settled_syncs": 0,
                       "by_category": {"sync": {"n": calls // 2, "ms": 0, "failed": 0}}},
            "pages": [{"page": n, "counted": c, "products": 60, "wall_ms": 1000} for n, c in pages],
            "resume_walk_turns": [{"from_page": i + 1, "wall_ms": 100, "ok": True} for i in range(walk)]}


def unit_cases(td: Path) -> None:
    with guard("U1"):
        rd = td / "u1"
        rd.mkdir()
        a = perf.upsert_segment(rd, seg("A", "2026-12-06T01:00:00Z", pages=[(1, True), (2, True), (3, False)], calls=100))
        b = perf.upsert_segment(rd, seg("B", "2026-12-06T02:00:00Z", pages=[(3, True), (4, True)], calls=60, walk=2))
        t = b["totals"]
        check("P1 跨分段汇总：第 3 页在上一段未确认、下一段确认 → 只算 1 页；命令数为两段之和；恢复翻页单列",
              t["pages_confirmed"] == [1, 2, 3, 4] and t["commands"]["calls"] == 160 and t["resume_walk"]["turns"] == 2
              and t["segments"] == 2, t)
        before = (rd / "perf.json").read_bytes()
        perf.upsert_segment(rd, seg("B", "2026-12-06T02:00:00Z", pages=[(3, True), (4, True)], calls=60, walk=2))
        check("P2 同一分段重复写入：幂等（文件逐字节不变，不重复计入）", (rd / "perf.json").read_bytes() == before, "changed")
        c = perf.upsert_segment(rd, seg("B", "2026-12-06T02:00:00Z", pages=[(3, True), (4, True), (5, True)], calls=90, walk=2))
        check("P2b 同一分段更新（续写）：替换该分段记录，不新增分段", len(c["segments"]) == 2 and c["totals"]["commands"]["calls"] == 190
              and c["totals"]["pages_confirmed"] == [1, 2, 3, 4, 5], c["totals"])
    with guard("U2"):
        rd = td / "u2"
        rd.mkdir()
        bad = b"{not json"
        (rd / "perf.json").write_bytes(bad)
        perf.upsert_segment(rd, seg("A", "2026-12-06T01:00:00Z", pages=[(1, True)], calls=10))
        kept = list(rd.glob("perf.json.unreadable_*"))
        check("P3 perf.json 损坏：原文件改名保留（内容不变），重新写出有效统计", len(kept) == 1 and kept[0].read_bytes() == bad
              and S.jl(rd / "perf.json")["totals"]["commands"]["calls"] == 10, [k.name for k in kept])
    with guard("U3"):
        blocker = td / "u3_is_a_file"
        blocker.write_text("x", encoding="utf-8")
        sp = perf.SegmentPerf(blocker / "sub", run_id="r", query="q", owner_tag=None, scan_profile="p4", fast_settle=None,
                              start_page=1, resumed=False, backend="bsk")
        raised = None
        try:
            sp.flush(status="PARTIAL", stop_reason=None)
        except Exception as e:  # noqa: BLE001
            raised = e
        check("P4 统计写入失败不抛异常（不影响采集），错误记入 perf_errors", raised is None and sp.errors, (raised, sp.errors))
    with guard("U4"):
        sim = S.JdSim(copy.deepcopy([S.make_page(1, [30, 30])]))
        sim.goto(1)
        cl = bsk.RecordingClient(sim)
        cl.set_phase("page:1")
        bsk.collect_one_page_bsk(cl, S.SID, query=S.QUERY, page_index=1, expected_page=1, log=S.quiet)
        c = cl.counters()
        check("P5 每条命令记录耗时 / 类别 / 阶段，按类别计数之和等于总调用数，等于实际发出的命令数",
              all({"ms", "cat", "phase"} <= set(e) for e in cl.log) and sum(v["n"] for v in c["by_category"].values())
              == c["calls"] == len(sim.calls) and all(e["phase"] == "page:1" for e in cl.log), c)
        cats = set(c["by_category"])
        check("P5b 类别覆盖：同步、DOM 提取、滚动、等待、被动读取各自计数", {"sync", "dom_extract", "scroll", "wait",
                                                                          "passive_read"} <= cats, sorted(cats))


def run_cases(td: Path) -> None:
    with guard("R1"):
        res, rd = S.patched_p5f(p5f, S.JdSim(copy.deepcopy(S.FOUR)), td / "runs")
        stop = S.jl(rd / "bsk_session_stop.json")
        pj = S.jl(rd / "perf.json")
        check("P6 完整计数与诊断日志分开：bsk_session_stop 的命令日志仍限 80 条，完整计数（command_counts / perf.json）不受限",
              len(stop["command_log"]) == 80 and stop["command_counts"]["calls"] == stop["command_log_entries"]
              == pj["totals"]["commands"]["calls"] > 80, (len(stop["command_log"]), stop["command_counts"]["calls"]))
        segrec = pj["segments"][0]
        ph = segrec["phases"]
        check("P7 分阶段统计：打开搜索 / 页面采集 / 翻页 / 会话 各阶段命令数之和 = 总数",
              sum((ph[k] or {}).get("calls", 0) for k in ("open_search", "pages", "turns", "session_other"))
              + (ph["resume_walk"] or {}).get("calls", 0) == segrec["totals"]["calls"], {k: (v or {}).get("calls") for k, v in ph.items()})
        pg = segrec["pages"]
        check("P8 每页记录：商品数、滚动次数、读取恢复次数、页耗时、本页命令数、翻页命令数",
              len(pg) == 4 and all(p["products"] > 0 and p["commands"]["calls"] > 0 and p["wall_ms"] is not None for p in pg)
              and sum(1 for p in pg if p.get("turn")) == 3, pg[0])
        check("P8b 诊断日志有限（头 + 尾），不影响完整计数", segrec["diag"]["entries_total"] == segrec["totals"]["calls"]
              and len(segrec["diag"]["head"]) + len(segrec["diag"]["tail"]) < segrec["totals"]["calls"], segrec["diag"]["entries_total"])

        # history: an old run (no perf.json, no command_counts, log capped at 80) recomputed READ-ONLY
        old = td / "history" / rd.name
        shutil.copytree(rd, old)
        (old / "perf.json").unlink()
        st = S.jl(old / "bsk_session_stop.json")
        st.pop("command_counts", None)
        st.pop("command_log_entries", None)
        (old / "bsk_session_stop.json").write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
        h0 = tree_hash(old)
        rc = perf.recompute_run(old)
        check("P9 历史重算只读：采集目录逐字节不变", tree_hash(old) == h0, "changed")
        check("P9b 历史标注：页面商品数/滚动为 MEASURED，调用数为 ESTIMATED，被截断的命令日志为 UNAVAILABLE（不冒充实测）",
              rc["calls_estimated_p4_model"]["source"] == perf.ESTIMATED and rc["last_segment_commands"]["source"] == perf.UNAVAILABLE
              and all(p["source"]["products/passes/scrolls"] == perf.MEASURED for p in rc["pages"])
              and rc["resume_walk"]["wall_ms"] == perf.UNAVAILABLE, rc["last_segment_commands"])
        actual = ph["pages"]["calls"] + ph["turns"]["calls"]
        est = rc["calls_estimated_p4_model"]["value"]
        err = abs(est - actual) / actual
        check(f"P10 估算模型校准：p4 调用估算 {est} vs 实测（页面+翻页）{actual}，误差 {err:.1%} ≤ 15%", err <= 0.15, (est, actual))
        print(f"INFO P10 calibration: estimated={est} measured_pages_turns={actual} error={err:.1%}")
        rc_cli = S.subprocess.run([sys.executable, "-X", "utf8", str(S.SCRIPTS / "priceradar_perf.py"), "recompute",
                                   "--run-dir", str(old), "--out", str(old / "x")], capture_output=True, text=True,
                                  encoding="utf-8")
        check("P11 recompute 拒绝把结果写进采集目录", rc_cli.returncode == 2 and not (old / "x").exists() and tree_hash(old) == h0,
              (rc_cli.returncode, rc_cli.stderr[-200:]))
        out = td / "recomputed"
        rc_cli = S.subprocess.run([sys.executable, "-X", "utf8", str(S.SCRIPTS / "priceradar_perf.py"), "recompute",
                                   "--run-dir", str(old), "--out", str(out)], capture_output=True, text=True, encoding="utf-8")
        rows = list(csv.reader((out / "recompute_summary.csv").open(encoding="utf-8-sig"))) if out.exists() else []
        check("P11b recompute 写到新目录：每个运行一份 JSON + 汇总 CSV，采集目录不变",
              rc_cli.returncode == 0 and len(rows) == 2 and (out / f"{old.name}_perf_recomputed.json").is_file()
              and tree_hash(old) == h0, (rc_cli.returncode, rc_cli.stderr[-300:]))

        # batch / job summaries derived from the registered run dirs (every attempt)
        bd = td / "job" / "batches" / "b1"
        bd.mkdir(parents=True)
        ck = {"batch_id": "b1", "skus": [
            {"sku": "B913A1S", "status": "DONE", "collect": {"run_dir": str(rd)}, "attempts": [{"collect": {"run_dir": str(rd)}}]},
            {"sku": "OLD1", "status": "DONE", "collect": {"run_dir": str(old)}}]}
        (bd / "batch_checkpoint.json").write_text(json.dumps(ck), encoding="utf-8")
        s = perf.write_batch_summary(bd, ck)
        rows = list(csv.reader((bd / "perf_summary.csv").open(encoding="utf-8-sig")))
        sk = {x["sku"]: x for x in s["skus"]}
        check("P12 批次汇总：SKU 级统计来自其采集目录（同一目录只算一次）；没有 perf.json 的旧运行标为 UNAVAILABLE，不当作 0",
              sk["B913A1S"]["commands"]["calls"] == pj["totals"]["commands"]["calls"] and sk["B913A1S"]["all_measured"]
              and not sk["OLD1"]["all_measured"] and sk["OLD1"]["runs"][0]["source"] == perf.UNAVAILABLE
              and len(rows) == 3 and not s["totals"]["all_measured"], {k: (v.get("commands") or {}).get("calls") for k, v in sk.items()})
        (td / "job" / "job.json").write_text(json.dumps({"job_id": "j1", "batches": [{"id": "b1"}]}), encoding="utf-8")
        j = perf.write_job_summary(td / "job")
        check("P13 任务汇总：由各批次汇总相加", j and j["totals"]["bsk"]["calls"] == s["totals"]["bsk"]["calls"]
              and (td / "job" / "perf_summary.json").is_file(), j and j.get("totals"))


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        unit_cases(tdp)
        run_cases(tdp)
    for name, ok, detail in RESULTS:
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  :: {detail}"))
    n_ok = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"P5_PERF_TEST {n_ok}/{len(RESULTS)}")
    return 0 if n_ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
