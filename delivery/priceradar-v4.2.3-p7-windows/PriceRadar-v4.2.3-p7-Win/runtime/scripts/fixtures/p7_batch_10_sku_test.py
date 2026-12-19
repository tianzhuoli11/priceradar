"""v4.2.3-p7: one batch holds at most 10 SKUs. Execution stays one SKU per command.

No browser, no BrowserSkill, no JD. Synthetic workbooks and saved-run stand-ins only.

  python scripts/fixtures/p7_batch_10_sku_test.py
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
from pathlib import Path

from openpyxl import Workbook

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))


def load(stem: str):
    spec = importlib.util.spec_from_file_location(stem, SCRIPTS / f"{stem}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


p10 = load("p10_skill_entry")
p5p = p10.p5p
ptr = p10.ptr

FAILS: list[str] = []
COLLECT_ROOT: Path | None = None


def check(name: str, cond: bool, detail: object = "") -> None:
    if cond:
        print(f"OK  {name}")
    else:
        FAILS.append(name)
        print(f"FAIL {name} :: {detail}")


def sku_name(i: int) -> str:
    return f"S{i:02d}"


def workbook(path: Path, n: int) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "AFH监控SKU"
    ws.append(["监控SKU", "品名", "单位", "26年新管控价"])
    for i in range(1, n + 1):
        ws.append([sku_name(i), f"测试品{sku_name(i)}", "箱", 100])
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def parsed_targets(n: int, root: Path) -> list[dict]:
    path = root / f"list_{n}.xlsx"
    workbook(path, n)
    got = p10.upload.parse_upload(path)
    if not got["ok"]:
        raise RuntimeError(got["error"])
    return got["targets"]


def split_ids(targets: list[dict]) -> list[list[str]]:
    assigned: set[str] = set()
    batches: list[list[str]] = []
    while True:
        chosen = p10.pick_next(targets, assigned, None)
        if not chosen:
            return batches
        ids = [t["business_sku"] for t in chosen]
        batches.append(ids)
        assigned.update(ids)


_RUN_SEQ = 0


def legal_run_id() -> str:
    global _RUN_SEQ
    _RUN_SEQ += 1
    return f"20261214T120000Z_collect_{_RUN_SEQ:06x}"


def enrich_for_resume(rd: Path, query: str) -> None:
    """Fill the files the real resume verifier reads. assess_run still uses coverage.json."""
    ck = json.loads((rd / "checkpoint.json").read_text(encoding="utf-8"))
    done = list(ck.get("pages_completed") or [1])
    ck.update({
        "run_id": rd.name, "query": query, "rules_version": "p5f-collect-all-v3-title",
        "mode": "COLLECT_ALL_LINKS", "backend": "bsk", "max_pages": 60,
        "pages_completed": done, "next_page_to_collect": len(done) + 1,
    })
    (rd / "checkpoint.json").write_text(json.dumps(ck, ensure_ascii=False), encoding="utf-8")
    summary, occ = [], []
    (rd / "pages").mkdir(exist_ok=True)
    for n in done:
        summary.append({"page": n, "page_load_coverage": "CONFIRMED", "raw_observed": 1,
                        "id_fingerprint": f"fp{n}", "new_global": 1})
        (rd / "pages" / f"page_{n:03d}.json").write_text(json.dumps({
            "page": n, "page_load_coverage": "CONFIRMED", "id_fingerprint": f"fp{n}",
            "url_safe": f"https://search.jd.com/Search?keyword={query}&page={n}",
            "rows": [{"jd_product_id": f"P{rd.name[-2:]}{n}"}],
        }, ensure_ascii=False), encoding="utf-8")
        occ.append({"page": n, "jd_product_id": f"P{rd.name[-2:]}{n}"})
    (rd / "pages_summary.json").write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")
    (rd / "occurrences.json").write_text(json.dumps(occ, ensure_ascii=False), encoding="utf-8")


def install_resume_verifier() -> None:
    """Same verifier as production, pointed at this test's collect root instead of the repo."""
    def verify(jd, bd, ck, tinfo, entry, run_id=None):
        rules, mode, cap = p10.p5f_identity()
        target = next(t for t in tinfo["targets"] if t["business_sku"] == entry["sku"])
        local = COLLECT_ROOT / (run_id or ptr.active_run_id(entry) or "")
        verdict = ptr.verify_run(local, purpose="resume", collect_root=COLLECT_ROOT, ck=ck, sku=entry["sku"],
                                 target=target, job_id=jd.name, batch_id=bd.name, p5f_rules=rules, p5f_mode=mode,
                                 max_pages_safety=cap, collector_running=False)
        if not verdict["ok"]:
            print("VERIFY", entry["sku"], local, [c for c in verdict.get("identity", []) + verdict.get("integrity", []) if not c.get("ok")])
        return verdict
    p10.verify_active_for_resume = verify


def tune(rd: Path, *, coverage: str, integrity: str, stop: str, restricted: bool = False) -> None:
    cov = json.loads((rd / "coverage.json").read_text(encoding="utf-8"))
    cov["pages"][0]["page_load_coverage"] = coverage
    cov["completeness"]["integrity"] = integrity
    cov["completeness"]["stop_reason"] = stop
    cov["completeness"]["restricted"] = restricted
    (rd / "coverage.json").write_text(json.dumps(cov, ensure_ascii=False), encoding="utf-8")
    ck = json.loads((rd / "checkpoint.json").read_text(encoding="utf-8"))
    ck["status"] = "DONE" if integrity == "COMPLETE" else ("PAUSED" if restricted else "PARTIAL")
    ck["stop_reason"] = stop
    (rd / "checkpoint.json").write_text(json.dumps(ck, ensure_ascii=False), encoding="utf-8")


class Simulator:
    """One in-flight collect at a time. Each call writes a stand-in p5f run."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.calls: list[str] = []
        self.busy = 0
        self.n = 0
        self.plan: dict[str, dict] = {}

    def __call__(self, t: dict, log_dir: Path, **kw) -> dict:
        if self.busy:
            raise RuntimeError("concurrent collection")
        self.busy += 1
        try:
            sku = t["business_sku"]
            self.calls.append(sku)
            spec = self.plan.get(sku, {"kind": "complete"})
            self.n += 1
            kind = spec["kind"]
            name = legal_run_id()
            occ = [p5p._occ(1, f"9{self.n:04d}", f"{sku} 20包", "¥90")]
            if kind == "restricted":
                rd = p5p._fake_run(self.root, name, t["search_query"], occ,
                                   integrity="PARTIAL", stop="SEARCH_RESTRICTED", restricted=True)
                spec["run_id"] = rd.name
            elif kind == "segment":
                phase = spec.get("phase", "first")
                if phase == "first":
                    spec["phase"] = "second"
                    rd = p5p._fake_run(self.root, name, t["search_query"], occ,
                                       integrity="PARTIAL", stop="SEGMENT_LIMIT", pages=1)
                    spec["run_id"] = rd.name
                    spec["kept"] = (rd / "coverage.json").read_bytes()
                else:
                    if kw.get("resume_run_id") != spec.get("run_id"):
                        raise RuntimeError(f"segment resume run {kw.get('resume_run_id')} != {spec.get('run_id')}")
                    kept = spec.get("kept")
                    previous = self.root / spec["run_id"]
                    if kept and (previous / "coverage.json").read_bytes() != kept:
                        raise RuntimeError("segment resume rewrote the first run")
                    rd = p5p._fake_run(self.root, name, t["search_query"], occ)
            elif kind == "partial_nopager":
                rd = p5p._fake_run(self.root, name, t["search_query"], occ,
                                   integrity="PARTIAL", stop="NO_NEXT_CONTROL")
                tune(rd, coverage="UNCONFIRMED_NO_PAGER_EVIDENCE", integrity="PARTIAL", stop="NO_NEXT_CONTROL")
            elif kind == "single_ok":
                rd = p5p._fake_run(self.root, name, t["search_query"], occ,
                                   integrity="COMPLETE", stop="NO_NEXT_CONTROL")
                tune(rd, coverage="CONFIRMED_SINGLE_PAGE_NO_PAGER", integrity="COMPLETE", stop="NO_NEXT_CONTROL")
            elif kind == "pager_ok":
                rd = p5p._fake_run(self.root, name, t["search_query"], occ,
                                   integrity="COMPLETE", stop="NEXT_DISABLED")
                tune(rd, coverage="CONFIRMED", integrity="COMPLETE", stop="NEXT_DISABLED")
            else:
                expect = spec.get("expect_resume")
                if expect and kw.get("resume_run_id") != expect:
                    raise RuntimeError(f"resume run {kw.get('resume_run_id')} != {expect}")
                rd = p5p._fake_run(self.root, name, t["search_query"], occ)
            enrich_for_resume(rd, t["search_query"])
            return {"run_dir": str(rd), "exit_code": 0}
        finally:
            self.busy -= 1


def bind(sim: Simulator) -> None:
    p10.live_collect = lambda browser, ck, owner_tag=None, nav_strategy=None: sim  # noqa: ARG005


def step(jd: Path, *, resume: bool = False) -> str:
    """One WorkBuddy command: at most one SKU, using the real collect_one tail."""
    _job, _bd, ck, _t = p10.load_batch(jd)
    if not resume and (ck.get("stop_reason") or ck.get("in_flight")):
        return "blocked"
    if resume:
        queue = [e["sku"] for e in ck["skus"]
                 if p5p.resume_action(e, resume_partial=True, retry_stopped=True) in ("resume", "fresh_retry", "continue_attempt")]
        ck["stop_reason"] = None
        ck.pop("in_flight", None)
        ck["retry_queue"] = queue
        p10.save_ck(_bd, ck)
    p10.collect_one(jd, "offline-sim")
    return "ran"


def statuses(jd: Path) -> dict[str, str]:
    _j, _b, ck, _t = p10.load_batch(jd)
    return {e["sku"]: e["status"] for e in ck["skus"]}


def main() -> int:
    check("单次命令预算未随批次放大",
          p10.MAX_BATCH == 10 and p10.SEGMENT_PAGES == 4 and p10.SEGMENT_SECONDS == 330
          and p10.MAX_PAGES == 60 and p10.SEARCH_TIMEOUT_S == 900
          and p5p.SEGMENT_HARD_MARGIN_S == 150
          and p10.SEGMENT_SECONDS + p5p.SEGMENT_HARD_MARGIN_S == 480
          and p10.SEGMENT_SECONDS + p5p.SEGMENT_HARD_MARGIN_S < 600,
          (p10.MAX_BATCH, p10.SEGMENT_PAGES, p10.SEGMENT_SECONDS, p5p.SEGMENT_HARD_MARGIN_S))

    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        global COLLECT_ROOT
        COLLECT_ROOT = root / "collect_all_runs"
        COLLECT_ROOT.mkdir()
        install_resume_verifier()
        p10.JOBS_ROOT = root / "jobs"
        expect = {
            0: [],
            1: [1],
            5: [5],
            6: [6],
            9: [9],
            10: [10],
            11: [10, 1],
            19: [10, 9],
            20: [10, 10],
            21: [10, 10, 1],
            38: [10, 10, 10, 8],
        }
        check("0 个目标不会切出空批次", p10.pick_next([], set(), None) == [])
        for n, sizes in expect.items():
            if n == 0:
                continue
            targets = parsed_targets(n, root)
            order = [t["business_sku"] for t in targets]
            batches = split_ids(targets)
            flat = [s for b in batches for s in b]
            check(f"输入 {n} 切成 {sizes}", [len(b) for b in batches] == sizes and flat == order and len(flat) == len(set(flat)),
                  [len(b) for b in batches])

        # B. existing small jobs still plan; 6–10 are no longer refused; 11 explicit is refused whole
        for n in (1, 5, 6, 9, 10):
            jd = p10.create_job(root / f"list_{n}.xlsx", root=p10.JOBS_ROOT, mode="live")
            _j, _b, ck, _t = p10.load_batch(jd)
            check(f"{n} 个 SKU 可以建批", len(ck["skus"]) == n, [e["sku"] for e in ck["skus"]])
        jd11 = p10.create_job(root / "list_11.xlsx", root=p10.JOBS_ROOT, mode="live")
        job11 = json.loads((jd11 / "job.json").read_text(encoding="utf-8"))
        check("11 个 SKU 首批 10 个且剩余 1 个，没有静默丢掉",
              len(job11["batches"][0]["skus"]) == 10 and len(job11["targets"]) == 11
              and job11["batches"][0]["skus"] == [sku_name(i) for i in range(1, 11)],
              job11["batches"])
        before_dirs = {p.name for p in p10.JOBS_ROOT.iterdir()}
        refused = False
        try:
            p10.create_job(root / "list_11.xlsx", root=p10.JOBS_ROOT, mode="live",
                           skus=",".join(sku_name(i) for i in range(1, 12)))
        except p10.Refused as exc:
            refused = "1–10" in str(exc)
        check("点名 11 个 SKU 被拒绝且不截成 10 个", refused and {p.name for p in p10.JOBS_ROOT.iterdir()} == before_dirs)

        # C. ten SKUs, one command each, then the 11th starts the next batch
        sim = Simulator(COLLECT_ROOT)
        bind(sim)
        jd = p10.create_job(root / "list_11.xlsx", root=p10.JOBS_ROOT, mode="live")
        for i in range(1, 11):
            step(jd)
            got = statuses(jd)
            check(f"第 {i} 个完成后仅前 {i} 个为 COMPLETE",
                  all(got[sku_name(k)] == p5p.ST_COMPLETE for k in range(1, i + 1))
                  and all(got[sku_name(k)] == p5p.ST_PENDING for k in range(i + 1, 11))
                  and sim.calls == [sku_name(k) for k in range(1, i + 1)]
                  and sim.busy == 0,
                  (got, sim.calls))
        described = p10.cmd_next(type("A", (), {"job": jd.name, "skus": None})())
        check("第一批完成后下一批只有第 11 个",
              [row["sku"] for row in described["this_batch"]] == [sku_name(11)],
              described.get("this_batch"))
        _j, _b, ck, _t = p10.load_batch(jd)
        check("下一批顺序是 S11 且前 10 个不在这批",
              [e["sku"] for e in ck["skus"]] == [sku_name(11)] and all(e["status"] == p5p.ST_PENDING for e in ck["skus"]))

        # D. pause on 6 and on 10, segment budget, interrupt, partial, restriction, then resume
        def fresh(name: str, n: int, plans: dict[str, dict]) -> tuple[Path, Simulator]:
            path = root / f"list_{n}.xlsx"
            if not path.exists():
                workbook(path, n)
            simx = Simulator(COLLECT_ROOT)
            simx.plan = plans
            bind(simx)
            jdx = p10.create_job(path, root=p10.JOBS_ROOT, mode="live")
            return jdx, simx

        jd6, sim6 = fresh("runs_d6", 10, {sku_name(6): {"kind": "restricted"}})
        for _ in range(6):
            step(jd6)
        st = statuses(jd6)
        done_dirs = {}
        _j, bd6, ck6, _t = p10.load_batch(jd6)
        for e in ck6["skus"]:
            rd = (e.get("collect") or {}).get("run_dir")
            if rd:
                done_dirs[e["sku"]] = (Path(rd) / "coverage.json").read_bytes()
        check("第 6 个访问限制时前 5 个完成、后 4 个未运行",
              st[sku_name(6)] == p5p.ST_STOPPED and all(st[sku_name(i)] == p5p.ST_COMPLETE for i in range(1, 6))
              and all(st[sku_name(i)] == p5p.ST_PENDING for i in range(7, 11))
              and sim6.calls == [sku_name(i) for i in range(1, 7)],
              (st, sim6.calls))
        blocked = step(jd6)
        check("未授权时不会继续第 7 个", blocked == "blocked" and sim6.calls == [sku_name(i) for i in range(1, 7)])
        sim6.plan[sku_name(6)] = {"kind": "complete", "expect_resume": sim6.plan[sku_name(6)]["run_id"]}
        step(jd6, resume=True)
        st = statuses(jd6)
        _j, _b, ck6b, _t = p10.load_batch(jd6)
        check("授权后从第 6 个继续，前 5 个不重采",
              st[sku_name(6)] == p5p.ST_COMPLETE and sim6.calls[-1] == sku_name(6)
              and sim6.calls.count(sku_name(1)) == 1,
              (st[sku_name(6)], sim6.calls, ck6b.get("stop_reason")))
        for sku, blob in done_dirs.items():
            if sku == sku_name(6):
                continue
            _j, _b, ck6, _t = p10.load_batch(jd6)
            e = next(x for x in ck6["skus"] if x["sku"] == sku)
            now = (Path(e["collect"]["run_dir"]) / "coverage.json").read_bytes()
            check(f"{sku} 原采集文件在恢复后保持不变", now == blob)

        jd10, sim10 = fresh("runs_d10", 10, {sku_name(10): {"kind": "restricted"}})
        for _ in range(10):
            step(jd10)
        st = statuses(jd10)
        check("第 10 个暂停时前 9 个完成",
              st[sku_name(10)] == p5p.ST_STOPPED and all(st[sku_name(i)] == p5p.ST_COMPLETE for i in range(1, 10)),
              st)
        calls10 = list(sim10.calls)
        sim10.plan[sku_name(10)] = {"kind": "complete", "expect_resume": sim10.plan[sku_name(10)]["run_id"]}
        step(jd10, resume=True)
        check("授权后从第 10 个继续，前 9 个不重采",
              statuses(jd10)[sku_name(10)] == p5p.ST_COMPLETE
              and sim10.calls == calls10 + [sku_name(10)]
              and all(sim10.calls.count(sku_name(i)) == 1 for i in range(1, 10)),
              sim10.calls)

        jd_seg, sim_seg = fresh("runs_seg", 3, {sku_name(2): {"kind": "segment"}})
        step(jd_seg)
        step(jd_seg)
        _j, _b, ck, _t = p10.load_batch(jd_seg)
        e2 = ck["skus"][1]
        check("分段预算耗尽停在第 2 个且下一次仍是它",
              e2["status"] == p5p.ST_PARTIAL and e2.get("segment_continue") and ck.get("retry_queue") == [sku_name(2)]
              and ck["skus"][2]["status"] == p5p.ST_PENDING and not ck.get("stop_reason"),
              (e2.get("status"), ck.get("retry_queue"), ck.get("stop_reason")))
        step(jd_seg)
        st = statuses(jd_seg)
        _j, _b, ckseg, _t = p10.load_batch(jd_seg)
        check("同一 SKU 续完后才启动第 3 个",
              st[sku_name(2)] == p5p.ST_COMPLETE and sim_seg.calls[:3] == [sku_name(1), sku_name(2), sku_name(2)],
              (st, sim_seg.calls, ckseg.get("stop_reason")))
        step(jd_seg)
        check("第 3 个在续完之后启动", sim_seg.calls == [sku_name(i) for i in (1, 2, 2, 3)], sim_seg.calls)

        jd_i, sim_i = fresh("runs_int", 4, {})
        step(jd_i)
        step(jd_i)
        _j, bd, ck, _t = p10.load_batch(jd_i)
        ck["in_flight"] = {"sku": sku_name(3), "at_utc": "t", "owner_tag": "cut"}
        p10.save_ck(bd, ck)
        p10.cmd_report(type("A", (), {"job": jd_i.name})())
        _j, _b, ck, _t = p10.load_batch(jd_i)
        check("调用中断记在第 3 个且前 2 个仍完成",
              sku_name(3) in str(ck.get("stop_reason")) and "采集进程中断" in str(ck.get("stop_reason"))
              and statuses(jd_i)[sku_name(1)] == p5p.ST_COMPLETE
              and statuses(jd_i)[sku_name(3)] == p5p.ST_PENDING)
        calls_before = list(sim_i.calls)
        step(jd_i, resume=True)
        check("中断恢复后只采集第 3 个", sim_i.calls == calls_before + [sku_name(3)])

        jd_p, sim_p = fresh("runs_partial", 4, {sku_name(2): {"kind": "partial_nopager"}})
        step(jd_p)
        step(jd_p)
        st = statuses(jd_p)
        _j, _b, ck, _t = p10.load_batch(jd_p)
        check("证据不足保持 PARTIAL 且不把后面的 SKU 标完成",
              st[sku_name(2)] == p5p.ST_PARTIAL and ck["skus"][1].get("pages_confirmed") == 0
              and st[sku_name(3)] == p5p.ST_PENDING and st[sku_name(4)] == p5p.ST_PENDING
              and ck.get("stop_reason") and step(jd_p) == "blocked",
              (st, ck.get("stop_reason")))

        # E. p6 single-page behaviour inside a 10-SKU batch
        plans = {sku_name(1): {"kind": "single_ok"}, sku_name(2): {"kind": "pager_ok"},
                 sku_name(3): {"kind": "partial_nopager"}}
        jd_e, sim_e = fresh("runs_e", 10, plans)
        step(jd_e)
        step(jd_e)
        _j, _b, ck, _t = p10.load_batch(jd_e)
        check("无分页栏证据充分的单页记为确认并继续下一条",
              ck["skus"][0]["status"] == p5p.ST_COMPLETE and ck["skus"][0].get("pages_confirmed") == 1
              and not p10.pause_reason(ck["skus"][0]))
        check("有分页栏页面仍按原确认完成",
              ck["skus"][1]["status"] == p5p.ST_COMPLETE and ck["skus"][1].get("stop_reason") == "NEXT_DISABLED")
        step(jd_e)
        _j, _b, ck, _t = p10.load_batch(jd_e)
        check("证据不足的无分页栏页面保持 PARTIAL 并挡住后续 SKU",
              ck["skus"][2]["status"] == p5p.ST_PARTIAL and ck["skus"][2].get("pages_confirmed") == 0
              and ck["skus"][3]["status"] == p5p.ST_PENDING and sim_e.calls == [sku_name(i) for i in (1, 2, 3)])
        cov = json.loads((Path(ck["skus"][0]["collect"]["run_dir"]) / "coverage.json").read_text(encoding="utf-8"))
        cov2 = json.loads((Path(ck["skus"][1]["collect"]["run_dir"]) / "coverage.json").read_text(encoding="utf-8"))
        check("单页与分页页的覆盖状态没有混用",
              cov["pages"][0]["page_load_coverage"] == "CONFIRMED_SINGLE_PAGE_NO_PAGER"
              and cov2["pages"][0]["page_load_coverage"] == "CONFIRMED")

        # F. report counts for a finished 10-SKU batch and a 38-SKU task
        jd_f, sim_f = fresh("runs_f", 10, {})
        for _ in range(10):
            step(jd_f)
        summary = p10.make_report(jd_f)
        _j, _b, ck, _t = p10.load_batch(jd_f)
        same = [row["sku"] for row in summary["skus"]] == [e["sku"] for e in ck["skus"]]
        same = same and [row["status"] for row in summary["skus"]] == [e["status"] for e in ck["skus"]]
        check("10 SKU 报告与 checkpoint 的状态一致",
              summary["output_consistency"]["consistent"] and summary["sku_total"] == 10
              and summary["sku_complete"] == 10 and not summary["not_fully_covered"] and same
              and all(row["status"] == p5p.ST_COMPLETE for row in summary["skus"]),
              (summary["sku_total"], summary["sku_complete"], summary["output_consistency"]))
        text = Path(summary["paths"]["html"]).read_text(encoding="utf-8")
        body = json.loads(Path(summary["paths"]["summary"]).read_text(encoding="utf-8"))
        check("HTML、JSON 与汇总的完成数一致",
              text.count("完整覆盖") >= 10 and body["sku_complete"] == summary["sku_complete"] == 10
              and body["products_total"] == summary["products_total"])

        jd38 = p10.create_job(root / "list_38.xlsx", root=p10.JOBS_ROOT, mode="live")
        seen: list[str] = []
        batch_sizes: list[int] = []
        reports = []
        sim38 = Simulator(COLLECT_ROOT)
        bind(sim38)
        for _batch in range(4):
            for _sku in range(10):
                _j, _b, ck, _t = p10.load_batch(jd38)
                if not any(e["status"] == p5p.ST_PENDING for e in ck["skus"]):
                    break
                step(jd38)
            _j, _b, ck, _t = p10.load_batch(jd38)
            batch_sizes.append(len(ck["skus"]))
            seen.extend(e["sku"] for e in ck["skus"])
            rep = p10.make_report(jd38)
            reports.append(rep)
            if _batch < 3:
                p10.cmd_next(type("A", (), {"job": jd38.name, "skus": None})())
        check("38 个 SKU 的四批是 10+10+10+8 且顺序不重不漏",
              batch_sizes == [10, 10, 10, 8] and seen == [sku_name(i) for i in range(1, 39)]
              and sim38.calls == seen,
              batch_sizes)
        check("四批报告都与各自 checkpoint 一致且没有未运行被标完成",
              all(r["output_consistency"]["consistent"] and r["sku_complete"] == r["sku_total"]
                  and not r["not_fully_covered"] for r in reports)
              and sum(r["sku_total"] for r in reports) == 38)

    if FAILS:
        print(f"FAILED {len(FAILS)}")
        return 1
    print(f"P7_BATCH_10_SKU_TEST OK ({p10.MAX_BATCH} per batch)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
