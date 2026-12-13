"""
v4.2.3-p5 R1 / R2 offline acceptance: pause decisions, safe resume, Active / Attempt run pointer, verified takeover.
No browser, no BrowserSkill, no JD. Everything runs in a temporary runtime tree.

  python scripts/fixtures/p5_run_pointer_test.py [--real-runtime PATH]

Real basis (read-only source, copied into the temporary tree): job 20261203T125453Z_ff8bc81a of the installed
v4.2.3-p4 runtime (PR_REAL_RUNTIME or --real-runtime; default C:\\PR423\\...\\runtime):
  B913A1S COMPLETE 7/7 (394 products) · B913A COMPLETE 16/16 (907) · B913AC deferred, pointer on the empty run
  20261206T143033Z_collect_c16ba8 with three valid PAUSED history runs (9fa347 9 p / 78644f 10 p / 7223fd 8 p) ·
  BJ02A1C PARTIAL 4 pages, next 5 · BJ00AB NOT_RUN.
The source runtime is only read; its hash is checked by the caller (rehearsal script), and here every copied run
is hashed before / after.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("p5rp_srt", HERE / "segment_recovery_test.py")
srt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srt)
se, p5p, p5f, rec, bsk = srt.se, srt.p5p, srt.p5f, srt.rec, srt.bsk
ptr = p5p.ptr

DEFAULT_REAL = Path(r"C:\PR423\priceradar-v4.2.3-windows-test-full\PriceRadar-v4.2.3-Win\runtime")
JOB = "20261203T125453Z_ff8bc81a"
R_9FA, R_786, R_722, R_C16 = ("20261205T093836Z_collect_9fa347", "20261205T095358Z_collect_78644f",
                              "20261205T100340Z_collect_7223fd", "20261206T143033Z_collect_c16ba8")
R_BJ, R_A1S, R_A1S_OLD, R_A = "20261206T152019Z_collect_3ac23c", "20261203T130731Z_collect_3bbcf1", "20261203T130403Z_collect_a04b8c", \
    "20261203T131300Z_collect_fb886d"
REAL_RUNS = [R_9FA, R_786, R_722, R_C16, R_BJ, R_A1S, R_A1S_OLD, R_A]
RESULTS: list[tuple[str, bool, str]] = []
IDS = 5
PAGE_FILE = lambda k: k.replace("\\", "/").startswith("pages/page_")  # noqa: E731


def check(name: str, cond: Any, detail: Any = "") -> None:
    RESULTS.append((name, bool(cond), "" if cond else str(detail)[:900]))
    print(f"[{len(RESULTS):02d}] {'ok ' if cond else 'BAD'} {name[:70]}", flush=True)


def tree(d: Path) -> dict[str, str]:
    return {str(p.relative_to(d)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(Path(d).rglob("*")) if p.is_file()}


def snapshot(sku: str, page: int, y: float, total: int, hint: int | None = None) -> dict[str, Any]:
    ids = [f"9{abs(hash(sku)) % 900 + 100}{page:03d}{i}" for i in range(IDS)]
    return dict(bsk._vis_snap(ids, y, page=page), total_pages_hint=hint or total, pager_text=f"{page} 下一页 共{hint or total}页",
                next_control={"visible": True, "disabled": page >= total})


def page_fn(sku: str, total: int, restrict_at: int | None = None, hint: int | None = None):
    def fn(page_index: int, query: str) -> dict[str, Any]:
        if restrict_at is not None and page_index >= restrict_at:
            return {"page": page_index, "load_status": "SEARCH_RESTRICTED", "restriction": {"observed_tip": "访问频繁导致无法搜索"},
                    "rows": [], "pager": {}, "id_fingerprint": ""}
        cli = bsk._VisScriptedBsk([snapshot(sku, page_index, 0, total, hint), snapshot(sku, page_index, 1000, total, hint)])
        return bsk.collect_one_page_bsk(cli, "S", query=query, page_index=page_index, expected_page=page_index,
                                        log=lambda *_a, **_k: None)
    return fn


class Env(srt.Env):
    """segment_recovery_test.Env with a scripted collector per SKU (the real p5f code on the offline page path)."""

    def __init__(self, td: Path):
        super().__init__(td)
        self.plan: dict[str, dict[str, Any]] = {}
        self.nav_fail_template: Path | None = None

    def collect(self, t: dict[str, Any], *, browser: str, max_pages: int, timeout_s: int, log_dir: Path,
                focus_window: bool = True, resume_run_id: str | None = None, segment_pages: int | None = None,
                segment_seconds: int | None = None, owner_tag: str | None = None, **_kw: Any) -> dict[str, Any]:
        sku = t["business_sku"]
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        self.calls.append({"sku": sku, "resume": resume_run_id, "owner_tag": owner_tag})
        mode = self.plan.get(sku) or {"total": 8}
        try:
            if mode.get("nav_fail") and not resume_run_id:
                # a NEW run whose search-page navigation failed (shape of the real 20261206T143033Z_collect_c16ba8)
                rid = f"{p5p.now_stamp()}_collect_{os.urandom(3).hex()}"
                d = self.runs / rid
                shutil.copytree(self.nav_fail_template, d)
                c = json.loads((d / "checkpoint.json").read_text(encoding="utf-8"))
                c.update(run_id=rid, owner_tag=owner_tag)
                (d / "checkpoint.json").write_text(json.dumps(c, ensure_ascii=False), encoding="utf-8")
                cov = json.loads((d / "coverage.json").read_text(encoding="utf-8"))
                cov["run_id"] = rid
                (d / "coverage.json").write_text(json.dumps(cov, ensure_ascii=False), encoding="utf-8")
                return {"run_dir": str(d), "exit_code": 1, "owner_tag": owner_tag, "elapsed_s": 31.3}
            res = p5f.run_collect_all(query=t["search_query"], max_pages=max_pages, search_timeout_seconds=timeout_s,
                                      resume_run_id=resume_run_id, allow_browser=False,
                                      page_fn=page_fn(sku, mode["total"], mode.get("restrict_at"), mode.get("hint")), next_page_fn=srt.next_fn,
                                      backend="bsk", segment_pages=segment_pages, segment_seconds=segment_seconds,
                                      owner_tag=owner_tag)
            hook = mode.get("after_complete")
            ckp = json.loads((Path(res["run_dir"]) / "checkpoint.json").read_text(encoding="utf-8"))
            if hook and ckp.get("status") == "DONE":  # the run's final segment finished: tamper before promotion
                hook(Path(res["run_dir"]))
                mode.pop("after_complete", None)
            return {"run_dir": res["run_dir"], "exit_code": 0, "owner_tag": owner_tag, "elapsed_s": 0.0}
        finally:
            self.active -= 1

    def resume(self, job: str, discard: bool = False, fresh: str | None = None) -> dict[str, Any]:
        return se.cmd_resume(argparse.Namespace(job=job, browser=None, confirm_jd_ok=True, discard_interrupted=discard,
                                                fresh_retry=fresh))

    def takeover(self, job: str, sku: str, run: str | None = None, execute: bool = False, fewer: bool = False) -> dict[str, Any]:
        return se.cmd_takeover(argparse.Namespace(job=job, sku=sku, run=run, execute=execute, accept_fewer_pages=fewer))

    def undefer(self, job: str, skus: str) -> dict[str, Any]:
        return se.cmd_undefer(argparse.Namespace(job=job, skus=skus))

    def defer(self, job: str, skus: str) -> dict[str, Any]:
        return se.cmd_defer(argparse.Namespace(job=job, skus=skus))


def refused(fn, *a: Any, **k: Any) -> tuple[bool, str, dict]:
    try:
        fn(*a, **k)
        return False, "", {}
    except se.Refused as exc:
        return True, str(exc), exc.extra


# ---------------------------------------------------------------- real-data environment


class Real:
    def __init__(self, td: Path, src: Path):
        self.env = Env(td)
        self.src = src
        self.jd = self.env.jobs / JOB
        shutil.copytree(src / "artifacts" / "workbuddy_jobs" / JOB, self.jd)
        for r in REAL_RUNS:
            shutil.copytree(src / "artifacts" / "collect_all_runs" / r, self.env.runs / r)
        # absolute paths of the source runtime → this copy (as the delivery acceptance does for a moved runtime)
        ckp = self.bd / "batch_checkpoint.json"
        old = str(src)
        txt = ckp.read_text(encoding="utf-8")
        ckp.write_text(txt.replace(json.dumps(old)[1:-1], json.dumps(str(self.env.root))[1:-1]), encoding="utf-8")
        self.env.nav_fail_template = self.env.runs / R_C16
        se.set_gate("OPEN", "test")
        self.pristine_job = td / "pristine_job"
        shutil.copytree(self.jd, self.pristine_job)
        self.pristine_runs = td / "pristine_runs"
        shutil.copytree(self.env.runs, self.pristine_runs)
        self.runs_hash0 = {r: tree(self.env.runs / r) for r in REAL_RUNS}

    @property
    def bd(self) -> Path:
        return self.jd / "batches" / "batch01"

    def reset(self) -> None:
        shutil.rmtree(self.jd)
        shutil.copytree(self.pristine_job, self.jd)
        shutil.rmtree(self.env.runs)
        shutil.copytree(self.pristine_runs, self.env.runs)
        self.env.calls.clear()
        self.env.plan.clear()
        self.env.guard_refuse = False
        se.set_gate("OPEN", "test")

    def ck(self) -> dict[str, Any]:
        return json.loads((self.bd / "batch_checkpoint.json").read_text(encoding="utf-8"))

    def e(self, sku: str) -> dict[str, Any]:
        return next(x for x in self.ck()["skus"] if x["sku"] == sku)

    def report(self) -> dict[str, Any]:
        s = se.make_report(self.jd)
        return {i["sku"]: i for i in s["skus"]}, s


def per_sku_numbers(rep: dict[str, Any]) -> dict[str, tuple]:
    return {k: (v["products"], v["pages"], v["band"], v["review"], v["wide"]) for k, v in rep.items()}


def cand_ids(bd: Path, sku: str) -> set[str]:
    p = bd / "skus" / sku / "batch_candidates_sku.json"
    return {str(c["data_sku"]) for c in json.loads(p.read_text(encoding="utf-8"))} if p.exists() else set()


def case_real(td: Path, src: Path) -> None:
    R = Real(td / "real", src)
    env, jd = R.env, R.jd
    try:
        rep0, _ = R.report()
        base = per_sku_numbers(rep0)
        check("0 真实副本基线：B913A1S 394 / B913A 907 / BJ02A1C 239 个商品；B913AC 当前指针为空 run（0 页）",
              rep0["B913A1S"]["products"] == 394 and rep0["B913A"]["products"] == 907 and rep0["BJ02A1C"]["products"] == 239
              and R.e("B913AC")["p5f_run_id"] == R_C16 and R.e("B913AC")["pages_confirmed"] == 0,
              {k: v["products"] for k, v in rep0.items()})
        R.reset()

        # 1 / 2: three valid history runs + one empty run; never chosen automatically
        jt = tree(jd)
        out = env.takeover(jd.name, "B913AC")
        pv = out["takeover_preview"]
        c = {x["run_id"]: x for x in pv["candidates"]}
        check("1 预览列出 B913AC 的 4 条采集：3 条有效历史（9/10/8 页，528/561/458 个商品）+ 当前空 run（0 页，不可接管）",
              set(c) == {R_9FA, R_786, R_722, R_C16} and set(pv["adoptable_runs"]) == {R_9FA, R_786, R_722}
              and (c[R_9FA]["pages_confirmed"], c[R_786]["pages_confirmed"], c[R_722]["pages_confirmed"]) == (9, 10, 8)
              and (c[R_9FA]["unique_products"], c[R_786]["unique_products"], c[R_722]["unique_products"]) == (528, 561, 458)
              and not c[R_C16]["adoptable"] and any("至少有 1 个确认页面" in r for r in c[R_C16]["reasons"])
              and (c[R_786]["next_page"], c[R_786]["stop_reason"]) == (11, "PROMO_MODAL_TIMEOUT"),
              {k: (v["adoptable"], v["pages_confirmed"], v["unique_products"], v["reasons"][:2]) for k, v in c.items()})
        check("1b 预览显示当前指向、断点、停止原因、身份与完整性逐项结果，且只读（任务目录一个字节没变）",
              pv["current"]["active_run"] == R_C16 and pv["current"]["deferred"] and all(x["identity"] and x["integrity"] for x in c.values())
              and all(i["ok"] for i in c[R_786]["identity"] + c[R_786]["integrity"]) and tree(jd) == jt, pv["current"])
        ok1, msg1, _ = refused(env.takeover, jd.name, "B913AC", execute=True)
        check("2 多个有效候选：不指定 --run 时拒绝执行，不自动按页数或商品数选择", pv["selection_required"] and out["next_step"] == "ASK_USER_CHOOSE_RUN"
              and ok1 and "不会自动选择" in msg1 and tree(jd) == jt, msg1)
        env.undefer(jd.name, "B913AC")
        d = next(x for x in se.describe(jd)["recovery"] if x["sku"] == "B913AC")
        jt2 = tree(jd)
        nruns = len(list(env.runs.iterdir()))
        ok2, msg2, ex2 = refused(env.resume, jd.name)
        check("2b 取消搁置后直接恢复：B913AC 阻断（BLOCKED_HISTORY_SELECTION_REQUIRED），不新建 run、不从第 1 页重采、没有改任何文件",
              d["code"] == ptr.B_HISTORY and ok2 and ex2.get("next_step") == "ASK_USER_DECIDE_RECOVERY" and not env.calls
              and len(list(env.runs.iterdir())) == nruns and tree(jd) == jt2 and se.describe(jd)["next_step"] == "ASK_USER_DECIDE_RECOVERY",
              (d["code"], msg2))
        R.reset()

        # 3 / 4 / 6 / 16 / 17: user-chosen 78644f
        out = env.takeover(jd.name, "B913AC", run=R_786)
        pv = out["takeover_preview"]
        check("3 指定 78644f 的预览：可接管，接管后 10 页、561 个商品、断点第 11 页；仍搁置（取消搁置后从第 11 页续采）",
              pv["state"] == "ready" and pv["after"]["pages_confirmed"] == 10 and pv["after"]["unique_products"] == 561
              and pv["after"]["next_page"] == 11 and pv["after_decision"]["code"] == ptr.D_DEFERRED
              and pv["after_decision_if_undeferred"]["code"] == ptr.D_RESUME and pv["after_decision_if_undeferred"]["next_page"] == 11,
              {k: pv.get(k) for k in ("state", "after", "reasons")})
        res = env.takeover(jd.name, "B913AC", run=R_786, execute=True)
        e = R.e("B913AC")
        rep1, _ = R.report()
        check("3b 执行接管：B913AC 有效 run = 78644f，10 页、561 个商品、下一页 11；搁置标记保留；空 run 与另两条历史保留在记录里",
              res["takeover"]["taken_over"] and e["p5f_run_id"] == R_786 and e["pages_confirmed"] == 10
              and e["screen"]["unique_products"] == 561 and e["next_page_to_collect"] == 11 and e.get("deferred")
              and {a.get("p5f_run_id") for a in e["attempts"]} >= {R_9FA, R_722, R_C16}
              and all((env.runs / r).is_dir() for r in (R_9FA, R_722, R_C16)), {k: e.get(k) for k in ("p5f_run_id", "pages_confirmed", "status")})
        sc = p5p.screen_sku(next(t for t in se.load_batch(jd)[3]["targets"] if t["business_sku"] == "B913AC"), env.runs / R_786, td / "scr")
        check("17 报告统计与有效 run 一致：B913AC 商品 561、确认 10 页，候选集合 = 78644f 单独筛选的结果（不混入其他 run 的候选）",
              rep1["B913AC"]["products"] == 561 and "确认 10 页" in rep1["B913AC"]["pages"]
              and cand_ids(R.bd, "B913AC") == {str(x["data_sku"]) for x in sc["candidates"]}
              and rep1["B913AC"]["wide"] == len(sc["candidates"]), (rep1["B913AC"]["products"], rep1["B913AC"]["pages"]))
        check("6 已完成的 B913A1S、B913A 与 BJ02A1C 的统计（商品/页数/区间/待确认）不因接管改变",
              all(per_sku_numbers(rep1)[k] == base[k] for k in ("B913A1S", "B913A", "BJ02A1C", "BJ00AB")),
              {k: (per_sku_numbers(rep1)[k], base[k]) for k in ("B913A1S", "B913A", "BJ02A1C")})
        jt3 = tree(jd)
        again = env.takeover(jd.name, "B913AC", run=R_786, execute=True)
        check("15 重复执行同一接管幂等：识别为已接管，不再改任何文件", again["takeover"].get("already") and tree(jd) == jt3, again["takeover"])
        d16 = next(x for x in se.describe(jd)["recovery"] if x["sku"] == "B913AC")
        out16 = env.resume(jd.name)
        check("16a 接管后仍搁置：恢复跳过 B913AC（不采集），只续 BJ02A1C（同一 run 3ac23c，从第 5 页）",
              d16["code"] == ptr.D_DEFERRED and env.calls and all(c_["sku"] != "B913AC" for c_ in env.calls)
              and env.calls[0] == {"sku": "BJ02A1C", "resume": R_BJ, "owner_tag": env.calls[0]["owner_tag"]}, env.calls)
        bj_pages = json.loads((env.runs / R_BJ / "checkpoint.json").read_text(encoding="utf-8"))["pages_completed"]
        check("5 BJ02A1C 断点保护：复用原 run 从第 5 页续采，前 4 页文件逐字节未变",
              bj_pages[:5] == [1, 2, 3, 4, 5] and all(tree(env.runs / R_BJ).get(k) == v for k, v in R.runs_hash0[R_BJ].items()
                                                     if PAGE_FILE(k) and k[-8:-5] in ("001", "002", "003", "004")), bj_pages)
        env.calls.clear()
        u = env.undefer(jd.name, "B913AC")
        d16b = next(x for x in u["recovery"] if x["sku"] == "B913AC")
        env.plan["B913AC"] = {"total": 13}
        env.resume(jd.name)
        pages_786 = json.loads((env.runs / R_786 / "checkpoint.json").read_text(encoding="utf-8"))["pages_completed"]
        p786 = tree(env.runs / R_786)
        check("16b/4 取消搁置后：决策为复用 78644f 从第 11 页续采；实际续采调用 resume=78644f，第 1–10 页文件逐字节未变",
              d16b["code"] == ptr.D_RESUME and d16b["next_page"] == 11 and env.calls[0]["sku"] == "B913AC"
              and env.calls[0]["resume"] == R_786 and pages_786[:11] == list(range(1, 12))
              and all(p786.get(k) == v for k, v in R.runs_hash0[R_786].items() if PAGE_FILE(k) and int(k[-8:-5]) <= 10),
              (d16b["code"], env.calls[:1], pages_786[:12]))
        check("7 STOPPED_ACCESS（BrowserSkill 促销弹窗暂停）不再无条件 fresh_retry：复用原 run，没有新建采集目录",
              all(c_["resume"] for c_ in env.calls) and not [d_ for d_ in env.runs.iterdir() if d_.name not in R.runs_hash0],
              [d_.name for d_ in env.runs.iterdir()])
        stop_copies = sorted(p.name for p in (R.bd / "pre_resume_runs").glob("B913AC_*_stop_page_011.json"))
        check("7b 续采前保存了停止页（第 11 页，未确认）的原始证据与 BrowserSkill 失败记录", stop_copies
              and list((R.bd / "pre_resume_runs").glob("B913AC_*_bsk_control_failure.json")), stop_copies)
        R.reset()

        # 14: atomic failure + rollback (three injection points)
        jt = tree(jd)
        tinfo = se.load_batch(jd)[3]
        tgt = next(t for t in tinfo["targets"] if t["business_sku"] == "B913AC")
        oks = []
        for at in ("after_archive", "after_screen", "before_checkpoint"):
            pv = se.takeover_preview(jd, "B913AC", chosen=R_786, accept_fewer=False, collector_running=False)
            try:
                ptr.execute(R.bd, pv, target=tgt, write_json=p5p.write_json, stamp=f"20261207T0000{len(oks):02d}Z", fail_at=at,
                            accept_run=lambda e_, t_, rd_, c_: p5p.accept_run_result(R.bd, e_, t_, rd_, c_))
                oks.append((at, False))
            except OSError:
                oks.append((at, tree(jd) == jt))
        check("14 接管中途失败（归档后 / 筛选后 / 写断点前）全部回滚：任务目录逐字节恢复，不留半成品", all(x[1] for x in oks), oks)

        # 13: a running collector
        env.guard_refuse = True
        okc, msgc, _ = refused(env.takeover, jd.name, "B913AC", run=R_786, execute=True)
        pvc = env.takeover(jd.name, "B913AC", run=R_786)["takeover_preview"]
        check("13 有活动采集进程：拒绝执行接管；预览把每条候选标为不可接管（运行进程校验失败）；任务目录未变",
              okc and "采集进程在运行" in msgc and pvc["state"] == "refused" and tree(jd) == jt, (msgc, pvc.get("reasons")))
        env.guard_refuse = False

        # 12: corrupted / foreign history runs are refused with the exact reason; others unaffected
        r9 = env.runs / R_9FA
        (r9 / "pages" / "page_005.json").write_text('{"page": 5, "rows": [', encoding="utf-8")
        c722 = json.loads((env.runs / R_722 / "checkpoint.json").read_text(encoding="utf-8"))
        c722["query"] = "B913A"
        (env.runs / R_722 / "checkpoint.json").write_text(json.dumps(c722, ensure_ascii=False), encoding="utf-8")
        c786 = json.loads((env.runs / R_786 / "checkpoint.json").read_text(encoding="utf-8"))
        c786["scan_profile"] = "fast"
        (env.runs / R_786 / "checkpoint.json").write_text(json.dumps(c786, ensure_ascii=False), encoding="utf-8")
        pv12 = {x["run_id"]: x for x in env.takeover(jd.name, "B913AC")["takeover_preview"]["candidates"]}
        check("12 历史断点损坏 / 身份不一致：第5页损坏、搜索词不同、扫描模式不同 → 各自拒绝并写明原因",
              not pv12[R_9FA]["adoptable"] and any("第5页" in r for r in pv12[R_9FA]["reasons"])
              and not pv12[R_722]["adoptable"] and any("搜索词" in r for r in pv12[R_722]["reasons"])
              and not pv12[R_786]["adoptable"] and any("扫描模式" in r for r in pv12[R_786]["reasons"]),
              {k: v["reasons"][:2] for k, v in pv12.items()})
        R.reset()
        ckx = R.ck()
        next(x for x in ckx["skus"] if x["sku"] == "B913AC")["red_line"] = "999.00"
        p5p.write_json(R.bd / "batch_checkpoint.json", ckx)
        okr, msgr, _ = refused(env.takeover, jd.name, "B913AC", run=R_786, execute=True)
        check("12b 任务红线与表格快照不一致：整个任务拒绝接管（断点不可信）", okr and "红线" in msgr, msgr)
        R.reset()
        # active run checkpoint broken after takeover → resume blocked, no collection, no new run
        env.takeover(jd.name, "B913AC", run=R_786, execute=True)
        env.undefer(jd.name, "B913AC")
        env.defer(jd.name, "BJ02A1C")
        ps = json.loads((env.runs / R_786 / "pages_summary.json").read_text(encoding="utf-8"))
        ps[3]["id_fingerprint"] = "0" * 16
        (env.runs / R_786 / "pages_summary.json").write_text(json.dumps(ps, ensure_ascii=False), encoding="utf-8")
        nruns = len(list(env.runs.iterdir()))
        out12 = env.resume(jd.name)
        check("12c 有效 run 的页面汇总被改动：续采前完整校验失败 → 暂停并说明（不采集、不新建 run、不改指针）",
              not env.calls and len(list(env.runs.iterdir())) == nruns and R.e("B913AC")["p5f_run_id"] == R_786
              and ptr.B_CHECKPOINT in (R.ck().get("stop_reason") or "") and "指纹" in (R.ck().get("stop_reason") or ""),
              (env.calls, R.ck().get("stop_reason"), out12.get("next_step")))
        R.reset()

        # 8 / 9 / 10 / 11 / 18: Attempt Runs against the Active Run 78644f (BJ02A1C set aside so only B913AC runs)
        env.takeover(jd.name, "B913AC", run=R_786, execute=True)
        env.undefer(jd.name, "B913AC")
        env.defer(jd.name, "BJ02A1C")
        rep_a, _ = R.report()
        cand_a = (R.bd / "skus" / "B913AC" / "batch_candidates_sku.json").read_bytes()
        ids_a = cand_ids(R.bd, "B913AC")
        bad = {"--fresh-retry B913A（已完成）": "B913A", "--fresh-retry BJ02A1C（已搁置）": "BJ02A1C"}
        check("18a --fresh-retry 只接受本批未完成、未搁置的 SKU", all(refused(env.resume, jd.name, fresh=v)[0] for v in bad.values()), bad)

        def attempt_case(name: str, plan: dict[str, Any], want_promo: str) -> None:
            env.calls.clear()
            env.plan["B913AC"] = plan
            outs = [env.resume(jd.name, fresh="B913AC")]
            while outs[-1].get("next_step") == "RUN_AGAIN" and len(outs) < 10:
                outs.append(env.run(jd.name))
            e_ = R.e("B913AC")
            rep_, _ = R.report()
            la = e_.get("last_attempt") or {}
            check(name, e_["p5f_run_id"] == R_786 and e_["pages_confirmed"] == 10 and e_["screen"]["unique_products"] == 561
                  and (R.bd / "skus" / "B913AC" / "batch_candidates_sku.json").read_bytes() == cand_a
                  and per_sku_numbers(rep_)["B913AC"] == per_sku_numbers(rep_a)["B913AC"]
                  and la.get("outcome") == "kept_active" and want_promo in (la.get("promotion") or la.get("reason") or "")
                  and "原有效采集" in (R.ck().get("stop_reason") or "") and env.calls and env.calls[0]["resume"] is None
                  and any(x["sku"] == "B913AC" for x in se.describe(jd).get("failed_attempts") or [])
                  and "最近一次新采集尝试" in rep_["B913AC"]["note"],
                  {"active": e_.get("p5f_run_id"), "pages": e_.get("pages_confirmed"), "last_attempt": la,
                   "stop": R.ck().get("stop_reason"), "calls": env.calls})

        attempt_case("8 新 run 导航失败（BSK_NAVIGATION_FAILED，0 页）：有效指针仍为 78644f，10 页 / 561 商品 / 候选文件逐字节不变，失败尝试单独列出",
                     {"nav_fail": True}, "未完整覆盖")
        attempt_case("9 新 run 只确认 1 页后被京东限制：不替换，原有效 run 与报告不变", {"total": 13, "restrict_at": 2}, "未完整覆盖")
        attempt_case("10 新 run 完整结束但只有 3 页（少于原 10 页）：不静默切换到覆盖更少的 run", {"total": 3}, "少于原有效采集")
        env.calls.clear()
        env.plan["B913AC"] = {"total": 12}
        outs = [env.resume(jd.name, fresh="B913AC")]
        mid = R.e("B913AC")
        while outs[-1].get("next_step") == "RUN_AGAIN" and len(outs) < 10:
            outs.append(env.run(jd.name))
        e = R.e("B913AC")
        rep2, _ = R.report()
        new_rid = e["p5f_run_id"]
        check("11a 新尝试分段进行中（第 1–4 页）：有效 run 仍是 78644f，下一次 PR run 继续同一个尝试 run",
              mid["p5f_run_id"] == R_786 and (mid.get("attempt_in_progress") or {}).get("pages_confirmed") == 4
              and [c_["resume"] for c_ in env.calls][:3] == [None, mid["attempt_in_progress"]["run_id"], mid["attempt_in_progress"]["run_id"]],
              (mid.get("attempt_in_progress"), [c_["resume"] for c_ in env.calls]))
        check("11b 新 run 完整覆盖 12 页并通过校验后才合法切换：有效 run 变为新 run，报告 60 个商品 / 12 页；78644f 进入历史并保留",
              new_rid != R_786 and e["status"] == p5p.ST_COMPLETE and e["pages_confirmed"] == 12 and rep2["B913AC"]["products"] == 60
              and e["attempts"][-1]["p5f_run_id"] == R_786 and (env.runs / R_786).is_dir()
              and e["attempt_runs"][-1]["outcome"] == "promoted" and not e.get("attempt_in_progress") and not e.get("last_attempt")
              and bool(ids_a) and not (cand_ids(R.bd, "B913AC") & ids_a),
              {k: e.get(k) for k in ("p5f_run_id", "status", "pages_confirmed")})
        check("17b 切换后报告只来自新有效 run：B913AC 商品数 = 新 run 去重数，旧候选文件只归档不展示",
              rep2["B913AC"]["products"] == e["screen"]["unique_products"]
              and list((R.bd / "skus" / "B913AC").glob("batch_candidates_sku.attempt*.json")), rep2["B913AC"]["products"])
        R.reset()

        # 18: no fresh retry without the user's explicit authorization (p5p CLI and the entry)
        env.undefer(jd.name, "B913AC")
        e = R.e("B913AC")
        check("18 未授权时绝不 fresh_retry：B913AC（空 run + 有效历史）决策阻断；仅在 --fresh-retry 明确授权时才是新尝试",
              p5p.resume_action(e, resume_partial=True, retry_stopped=True) is None
              and p5p.resume_action(e, resume_partial=True, retry_stopped=True, allow_fresh_retry=True) == "fresh_retry", "")

        case_supplement(R, td)
        R.reset()
        check("Z 复制来的 8 个真实 run 在各场景结束复位后与源一致（测试本身不改真实数据；源目录只读）",
              all(tree(R.src / "artifacts" / "collect_all_runs" / r) == R.runs_hash0[r] for r in REAL_RUNS), "")
    finally:
        env.close()


# ---------------------------------------------------------------- R1/R2 supplement (2026-12-07): promotion standard,
# user / human-verification gates, crash consistency of an Active Run switch


class Crash(BaseException):
    """A hard kill at a named point (the job folder is snapshotted there and becomes the post-crash disk state)."""


def crash_at(R: "Real", td: Path, point: str, fn, *, when=None) -> bool:
    snap = td / "crash_snap"
    shutil.rmtree(snap, ignore_errors=True)
    hit = {"n": 0}

    def hook(name: str) -> None:
        if name == point and (when is None or when()):
            hit["n"] += 1
            shutil.copytree(R.jd, snap)
            raise Crash(point)
    ptr._CRASH_HOOK = hook
    try:
        fn()
    except Crash:
        pass
    finally:
        ptr._CRASH_HOOK = None
    if not hit["n"]:
        return False
    shutil.rmtree(R.jd)
    shutil.copytree(snap, R.jd)  # what a killed process leaves on disk
    return True


def skus_dir_view(bd: Path, sku: str) -> dict[str, str]:
    d = bd / "skus" / sku
    return {k: v for k, v in tree(d).items()} if d.is_dir() else {}


def case_supplement(R: "Real", td: Path) -> None:
    env, jd = R.env, R.jd
    runs0 = {r: tree(env.runs / r) for r in REAL_RUNS}

    # ---- S1: an Attempt Run is promoted only under the ORIGINAL full-coverage standard (not pages + rates alone)
    def setup_attempt():
        R.reset()
        env.takeover(jd.name, "B913AC", run=R_786, execute=True)
        env.undefer(jd.name, "B913AC")
        env.defer(jd.name, "BJ02A1C")

    def run_attempt_to_end(plan, tamper=None):
        env.calls.clear()
        env.plan["B913AC"] = plan
        outs = [env.resume(jd.name, fresh="B913AC")]
        while outs[-1].get("next_step") == "RUN_AGAIN" and len(outs) < 10:
            att = R.e("B913AC").get("attempt_in_progress")
            if tamper and att and att.get("pages_confirmed", 0) >= 8:
                tamper(env.runs / att["run_id"])
                tamper = None
            outs.append(env.run(jd.name))
        return outs

    setup_attempt()
    cand_a = (R.bd / "skus" / "B913AC" / "batch_candidates_sku.json").read_bytes()

    def bad_fingerprint(rd: Path) -> None:
        ps = json.loads((rd / "pages_summary.json").read_text(encoding="utf-8"))
        ps[2]["id_fingerprint"] = "0" * 16
        (rd / "pages_summary.json").write_text(json.dumps(ps, ensure_ascii=False), encoding="utf-8")
    run_attempt_to_end({"total": 12, "after_complete": bad_fingerprint})
    e = R.e("B913AC")
    last = (e.get("attempt_runs") or [{}])[-1]
    pv = last.get("promotion_verification") or {}
    check("S1 新尝试完整结束（COMPLETE、12 页 ≥ 原 10 页、提取率达标）但第 3 页指纹与汇总不一致：完整校验不通过 → 不提升，原有效 run 与候选不变",
          e["p5f_run_id"] == R_786 and e["pages_confirmed"] == 10 and last.get("status") == p5p.ST_COMPLETE
          and last.get("outcome") == "kept_active" and "未通过完整校验" in (last.get("promotion") or "") and not pv.get("ok")
          and any("指纹" in r for r in pv.get("reasons") or [])
          and (R.bd / "skus" / "B913AC" / "batch_candidates_sku.json").read_bytes() == cand_a
          and not ptr.pending_switches(R.bd), {"active": e.get("p5f_run_id"), "last": {k: last.get(k) for k in ("status", "outcome", "promotion")}})

    setup_attempt()
    run_attempt_to_end({"total": 12, "hint": 15})
    e = R.e("B913AC")
    last = (e.get("attempt_runs") or [{}])[-1]
    check("S2 新尝试在第 12 页「下一页」不可用就结束，但页码显示共 15 页：没有采到最后一页 → 不提升（不只看页数与提取率）",
          e["p5f_run_id"] == R_786 and last.get("outcome") == "kept_active" and last.get("pages_confirmed") == 12
          and ("未完整覆盖" in (last.get("promotion") or "") or "最后一页" in (last.get("promotion") or "")),
          {k: last.get(k) for k in ("status", "outcome", "promotion", "pages_confirmed")})

    setup_attempt()
    run_attempt_to_end({"total": 12})
    e = R.e("B913AC")
    last = (e.get("attempt_runs") or [{}])[-1]
    pv = last.get("promotion_verification") or {}
    names = {x["check"] for x in []}
    check("S3 完整覆盖且通过全部身份 + 完整性校验（含已采到最后一页、p5f 完整性 COMPLETE）才提升；校验结果随尝试记录保存",
          e["p5f_run_id"] != R_786 and last.get("outcome") == "promoted" and pv.get("ok") is True and pv.get("reasons") == []
          and e["attempts"][-1]["p5f_run_id"] == R_786 and not ptr.pending_switches(R.bd)
          and not list((R.bd / "recovery").glob("promote_*")), {k: last.get(k) for k in ("outcome", "promotion", "promotion_verification")})
    del names

    # ---- G: user authorization and human security-verification gates
    setup_attempt()
    env.calls.clear()
    env.plan["B913AC"] = {"total": 13, "restrict_at": 12}
    env.resume(jd.name)  # page 11 confirmed, page 12 → JD restriction (access verification)
    e = R.e("B913AC")
    d = se.describe(jd)
    rec_ = next(x for x in d.get("recovery") or [] if x["sku"] == "B913AC")
    check("G1 采集中遇到京东访问限制：立即停止本批，状态 STOPPED_ACCESS，仍是同一有效 run（78644f，已确认 11 页），下一步须用户处理",
          e["status"] == p5p.ST_STOPPED and e["p5f_run_id"] == R_786 and e["pages_confirmed"] == 11 and R.ck().get("stop_reason")
          and d["next_step"] == "ASK_USER_THEN_RESUME" and rec_["category"] == ptr.CAT_JD_VERIFICATION and rec_["human_verification"]
          and "用户本人" in rec_["message_zh"] and not se.gate_open(),
          (e["status"], e.get("p5f_run_id"), e.get("pages_confirmed"), d["next_step"], rec_))
    jt = tree(jd)
    env.calls.clear()
    okr, msgr, exr = refused(se.cmd_run, argparse.Namespace(job=jd.name, browser=None, confirm_jd_ok=False))
    okr2, msgr2, exr2 = refused(se.cmd_resume, argparse.Namespace(job=jd.name, browser=None, confirm_jd_ok=False,
                                                                  discard_interrupted=False, fresh_retry=None))
    check("G2 未经用户确认：PR run 与不带确认的 PR resume 都拒绝（ASK_USER_THEN_RESUME），没有采集调用、没有改任何文件",
          okr and okr2 and exr.get("next_step") == "ASK_USER_THEN_RESUME" and exr2.get("next_step") == "ASK_USER_THEN_RESUME"
          and "本人确认" in msgr2 and not env.calls and tree(jd) == jt, (msgr, msgr2, env.calls))
    env.calls.clear()
    env.plan["B913AC"] = {"total": 13}
    env.resume(jd.name)  # the user completed the verification and confirmed
    e = R.e("B913AC")
    check("G3 用户本人完成验证并确认后：同一 run 从停止页（第 12 页）续采，不新建采集、不从第 1 页重采（--fresh-retry 不会被隐含）",
          env.calls and env.calls[0]["resume"] == R_786 and all(c_["resume"] for c_ in env.calls) and e["p5f_run_id"] == R_786
          and json.loads((env.runs / R_786 / "checkpoint.json").read_text(encoding="utf-8"))["pages_completed"][:12] == list(range(1, 13)),
          (env.calls, e.get("p5f_run_id")))
    outs_g = [None]
    while R.e("B913AC").get("status") not in (p5p.ST_COMPLETE, p5p.ST_PARTIAL) and len(outs_g) < 8:
        outs_g.append(env.run(jd.name))
    e = R.e("B913AC")
    cov = json.loads((env.runs / R_786 / "coverage.json").read_text(encoding="utf-8"))
    pg = [int(x["page"]) for x in cov.get("pages") or []]
    sup = env.runs / R_786 / "resume_superseded_pages.json"
    sup_ = json.loads(sup.read_text(encoding="utf-8")) if sup.exists() else []
    check("G3b 访问限制停止页续采后：停止页只保留为证据（resume_superseded_pages.json），汇总每页只出现一次，"
          "run 可达 COMPLETE（不再因 pages_not_continuous 永远部分完成）",
          pg == sorted(set(pg)) and pg == list(range(1, max(pg) + 1)) and (cov.get("completeness") or {}).get("integrity") == "COMPLETE"
          and e["status"] == p5p.ST_COMPLETE and e["p5f_run_id"] == R_786 and not e.get("collected_unconfirmed_pages")
          and [int(x["page"]) for x in sup_] == [12] and sup_[0].get("page_load_coverage") != "CONFIRMED",
          (pg, (cov.get("completeness") or {}).get("incomplete_reasons"), e["status"], sup_[:1]))
    R.reset()
    env.takeover(jd.name, "B913AC", run=R_786, execute=True)
    jt = tree(jd)
    pv7 = env.takeover(jd.name, "B913AC", run=R_722)["takeover_preview"]
    okf, msgf, _ = refused(env.takeover, jd.name, "B913AC", run=R_722, execute=True)
    pv7b = env.takeover(jd.name, "B913AC", run=R_722, fewer=True)["takeover_preview"]
    check("G4 改接覆盖更少的 run（7223fd 8 页 < 当前 10 页）：没有 --accept-fewer-pages 时预览拒绝、执行拒绝；用户明确加该参数后预览才可执行",
          pv7["state"] == "refused" and any("少于" in r for r in pv7.get("reasons") or []) and okf and pv7b["state"] == "ready"
          and tree(jd) == jt, (pv7.get("state"), pv7.get("reasons"), msgf, pv7b.get("state")))
    R.reset()
    e0 = R.e("B913AC")
    dec = [ptr.decide({**e0, "deferred": None, "status": p5p.ST_STOPPED, "stop_reason": s_}, retry_stopped=False)
           for s_ in ("SEARCH_RESTRICTED", "LOGIN_REQUIRED", "VERIFICATION_REQUIRED", "BSK_HUMAN_CONTROL")]
    check("G5 验证码 / 登录 / 安全验证 / 用户正在控制标签页：用户确认前一律 WAIT_USER_CONFIRM，不采集、不新建 run",
          all(x["action"] is None and x["code"] == ptr.D_WAIT_CONFIRM and x["needs_user"] for x in dec)
          and all("用户本人" in x["message_zh"] for x in dec[:3]), [(x["code"], x["message_zh"]) for x in dec])

    # ---- C: crash (hard kill) during an Active Run switch -> consistent state, finished by the next locked command
    def check_rollback(name: str, point: str, pristine_skus: dict[str, str], pointer: str, cand: bytes | None) -> None:
        pend = ptr.pending_switches(R.bd)
        jt_ = tree(jd)
        d_ = se.describe(jd)  # read-only: reports, never repairs
        ro_ok = tree(jd) == jt_ and d_.get("pending_switches")
        out = se.cmd_report(argparse.Namespace(job=jd.name))
        recs = out.get("switch_recoveries") or []
        e_ = R.e("B913AC")
        cur = R.bd / "skus" / "B913AC" / "batch_candidates_sku.json"
        sk = {k: v for k, v in skus_dir_view(R.bd, "B913AC").items()}
        rep_, _ = R.report()
        check(f"C {name}：在「{point}」被强制结束 → 留下切换日志；只读状态只报告不修复；下一次加锁命令回滚到已提交断点"
              f"（指针 {pointer[-6:]}、候选文件逐字节恢复、没有残留归档或报告目录）",
              pend and ro_ok and recs and recs[0]["outcome"] == "rolled_back" and e_["p5f_run_id"] == pointer
              and ((cur.read_bytes() == cand) if cand is not None else not cur.exists())
              and sk == pristine_skus and not ptr.pending_switches(R.bd)
              and all(tree(env.runs / r) == runs0[r] for r in REAL_RUNS if r != R_786 or point.startswith("takeover")),
              {"pend": pend, "recs": recs, "ptr": e_.get("p5f_run_id"), "extra": sorted(set(sk) ^ set(pristine_skus))[:6]})
        del rep_

    for point in ("takeover:after_journal", "takeover:after_archive", "takeover:after_screen", "takeover:before_checkpoint"):
        R.reset()
        sk0 = skus_dir_view(R.bd, "B913AC")
        cur0 = (R.bd / "skus" / "B913AC" / "batch_candidates_sku.json")
        c0 = cur0.read_bytes() if cur0.exists() else None
        hit = crash_at(R, td, point, lambda: env.takeover(jd.name, "B913AC", run=R_786, execute=True))
        if not hit:
            check(f"C 接管崩溃点 {point} 未触发", False, point)
            continue
        check_rollback("接管 78644f", point, sk0, R_C16, c0)
    R.reset()
    hit = crash_at(R, td, "takeover:after_checkpoint", lambda: env.takeover(jd.name, "B913AC", run=R_786, execute=True))
    pend = ptr.pending_switches(R.bd)
    out = se.cmd_report(argparse.Namespace(job=jd.name))
    e = R.e("B913AC")
    rep1, _ = R.report()
    check("C 接管在断点已写入之后被强制结束：判定为已提交 → 只清理日志；指针 78644f、561 个商品、10 页，报告与候选一致",
          hit and pend and (out.get("switch_recoveries") or [{}])[0].get("outcome") == "committed" and e["p5f_run_id"] == R_786
          and rep1["B913AC"]["products"] == 561 and not ptr.pending_switches(R.bd)
          and (R.bd / "skus" / "B913AC" / "batch_candidates_sku.json").exists(), (pend, out.get("switch_recoveries"), e.get("p5f_run_id")))
    again = env.takeover(jd.name, "B913AC", run=R_786, execute=True)
    check("C 崩溃恢复后再执行同一接管：幂等（已接管，不再改动）", again["takeover"].get("already"), again["takeover"])

    # promotion of an Attempt Run, killed at each point of the switch
    for point in ("promote:after_journal", "promote:after_archive", "promote:after_accept", "switch:after_checkpoint"):
        setup_attempt()
        sk0 = skus_dir_view(R.bd, "B913AC")
        c0 = (R.bd / "skus" / "B913AC" / "batch_candidates_sku.json").read_bytes()
        promoting = lambda: any(j.get("kind") == "promote" for j in ptr.pending_switches(R.bd))  # noqa: E731
        hit = crash_at(R, td, point, lambda: run_attempt_to_end({"total": 12}),
                       when=promoting if point == "switch:after_checkpoint" else None)
        if not hit:
            check(f"C 提升崩溃点 {point} 未触发", False, point)
            continue
        if point != "switch:after_checkpoint":
            check_rollback("新尝试自动提升", point, sk0, R_786, c0)
            e = R.e("B913AC")
            check(f"C 提升在「{point}」中断并回滚后：尝试仍登记为进行中（未提交），原有效 run 78644f 的报告数字不变（561 / 10 页）",
                  e.get("attempt_in_progress") and R.report()[0]["B913AC"]["products"] == 561, e.get("attempt_in_progress"))
        else:
            out = se.cmd_report(argparse.Namespace(job=jd.name))
            e = R.e("B913AC")
            rep2, _ = R.report()
            check("C 提升在断点写入之后被强制结束：判定为已提交 → 只清理日志；新 run 为有效 run，报告商品数 = 新 run 去重数，旧候选已归档",
                  (out.get("switch_recoveries") or [{}])[0].get("outcome") == "committed" and e["p5f_run_id"] != R_786
                  and rep2["B913AC"]["products"] == e["screen"]["unique_products"] and not ptr.pending_switches(R.bd)
                  and list((R.bd / "skus" / "B913AC").glob("batch_candidates_sku.attempt*.json")),
                  (out.get("switch_recoveries"), e.get("p5f_run_id")))

    # an ordinary resume archives the candidates file before collecting: killed there -> restored, not lost
    R.reset()
    env.takeover(jd.name, "B913AC", run=R_786, execute=True)
    env.undefer(jd.name, "B913AC")
    env.defer(jd.name, "BJ02A1C")
    sk0 = skus_dir_view(R.bd, "B913AC")
    c0 = (R.bd / "skus" / "B913AC" / "batch_candidates_sku.json").read_bytes()
    env.plan["B913AC"] = {"total": 13}
    hit = crash_at(R, td, "resume:after_archive", lambda: env.resume(jd.name))
    if hit:
        check_rollback("普通续采（归档候选文件后、采集前）", "resume:after_archive", sk0, R_786, c0)
    else:
        check("C 续采崩溃点 resume:after_archive 未触发", False, "")


# ---------------------------------------------------------------- decision matrix unit cases (synthetic entries)


def case_matrix(td: Path) -> None:
    def run_with(name: str, **cp: Any) -> Path:
        d = td / name
        d.mkdir(parents=True)
        (d / "checkpoint.json").write_text(json.dumps({"status": "PAUSED", "pages_completed": [1, 2, 3], "next_page_to_collect": 4,
                                                       "max_pages": 60, **cp}), encoding="utf-8")
        return d

    good = run_with("good")
    budget = run_with("budget", stop_reason="HIT_PAGE_BUDGET", pages_completed=[1, 2, 3], next_page_to_collect=4, max_pages=3)
    broken = td / "broken"
    broken.mkdir()
    (broken / "checkpoint.json").write_text("{", encoding="utf-8")

    def E(status: str, stop: str, rd: Path | None, pages: int = 3, **kw: Any) -> dict[str, Any]:
        return {"sku": "X", "status": status, "stop_reason": stop, "p5f_run_id": rd.name if rd else None,
                "collect": {"run_dir": str(rd) if rd else None}, "pages_confirmed": pages, **kw}

    rows = [
        ("正常分段", E(p5p.ST_PARTIAL, "SEGMENT_LIMIT", run_with("seg", status="PARTIAL")), ptr.CAT_SEGMENT, ptr.D_CONTINUE, "resume"),
        ("观察失效", E(p5p.ST_STOPPED, "BSK_OBSERVATION_STALE", good), ptr.CAT_PAGE_DYNAMIC, ptr.D_RESUME, "resume"),
        ("促销弹窗超时", E(p5p.ST_STOPPED, "PROMO_MODAL_TIMEOUT", good), ptr.CAT_PAGE_DYNAMIC, ptr.D_RESUME, "resume"),
        ("翻页无进展", E(p5p.ST_PARTIAL, "NO_PROGRESS", run_with("np", status="PARTIAL")), ptr.CAT_PAGE_DYNAMIC, ptr.D_RESUME, "resume"),
        ("导航失败", E(p5p.ST_STOPPED, "BSK_NAVIGATION_FAILED", good), ptr.CAT_BSK_CONTROL, ptr.D_RESUME, "resume"),
        ("会话结束（浏览器连接中断）", E(p5p.ST_STOPPED, "BSK_SESSION_ENDED", good), ptr.CAT_BSK_CONTROL, ptr.D_RESUME, "resume"),
        ("人工接管中", E(p5p.ST_STOPPED, "BSK_HUMAN_CONTROL", good), ptr.CAT_BSK_CONTROL, ptr.D_RESUME, "resume"),
        ("京东验证（用户已处理并确认）", E(p5p.ST_STOPPED, "VERIFICATION_REQUIRED", good), ptr.CAT_JD_VERIFICATION, ptr.D_RESUME, "resume"),
        ("登录限制", E(p5p.ST_STOPPED, "LOGIN_REQUIRED", good), ptr.CAT_JD_VERIFICATION, ptr.D_RESUME, "resume"),
        ("重定向到验证页", E(p5p.ST_STOPPED, "", good, non_search_hosts=["cfe.m.jd.com"]), ptr.CAT_JD_VERIFICATION, ptr.D_RESUME, "resume"),
        ("搜索上下文不符", E(p5p.ST_FAILED, "", good, search_query_check="QUERY_MISMATCH"), ptr.CAT_UNRECOVERABLE, ptr.B_IDENTITY, None),
        ("断点损坏", E(p5p.ST_STOPPED, "BSK_OBSERVATION_STALE", broken), ptr.CAT_PAGE_DYNAMIC, ptr.B_CHECKPOINT, None),
        ("没有采集目录", E(p5p.ST_FAILED, "", None, pages=0), ptr.CAT_BSK_CONTROL, ptr.B_NO_RUN, None),
        ("页数上限", E(p5p.ST_PARTIAL, "HIT_PAGE_BUDGET", budget), ptr.CAT_BUDGET, ptr.D_BUDGET, None),
        ("空 run + 有效历史", E(p5p.ST_STOPPED, "BSK_NAVIGATION_FAILED", run_with("empty", pages_completed=[], next_page_to_collect=1), pages=0,
                              attempts=[{"p5f_run_id": "h1", "pages_confirmed": 9, "collect": {"run_dir": "x/h1"}}]),
         ptr.CAT_BSK_CONTROL, ptr.B_HISTORY, None),
        ("已完成", E(p5p.ST_COMPLETE, "NEXT_DISABLED", good), ptr.CAT_COMPLETE, ptr.D_DONE, None),
        ("已搁置", E(p5p.ST_STOPPED, "BSK_OBSERVATION_STALE", good, deferred={"at_utc": "x"}), ptr.CAT_PAGE_DYNAMIC, ptr.D_DEFERRED, None),
        ("未运行", {"sku": "X", "status": p5p.ST_PENDING}, ptr.CAT_NOT_STARTED, ptr.D_START, "fresh"),
    ]
    bad = []
    for name, e, cat, code, action in rows:
        d = ptr.decide(e)
        if (d["category"], d["code"], d["action"]) != (cat, code, action):
            bad.append((name, d["category"], d["code"], d["action"]))
    check(f"M 暂停原因 × 恢复条件 × 动作矩阵：{len(rows)} 种情形全部按矩阵判定（含验证码/登录/重定向、浏览器中断、断点损坏、身份不符、历史歧义）",
          not bad, bad)
    nc = ptr.decide(E(p5p.ST_STOPPED, "VERIFICATION_REQUIRED", good), retry_stopped=False)
    check("M2 京东验证类暂停：用户未确认时只等待（WAIT_USER_CONFIRM），并提示须用户本人完成验证",
          nc["action"] is None and nc["code"] == ptr.D_WAIT_CONFIRM and nc["human_verification"] and "本人" in nc["message_zh"], nc)
    fr = [ptr.decide(e, allow_fresh_retry=False)["action"] for _n, e, *_r in rows]
    check("M3 没有任何一种情形在未授权时得到 fresh_retry", "fresh_retry" not in fr, fr)
    lock = run_with("locked")
    (lock / "collect.lock").write_text("{}", encoding="utf-8")
    dl = ptr.decide(E(p5p.ST_STOPPED, "BSK_OBSERVATION_STALE", lock))
    check("M4 断点目录残留 collect.lock：阻断，不续采", dl["code"] == ptr.B_CHECKPOINT and "collect.lock" in dl["message_zh"], dl)


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--real-runtime", type=Path, default=Path(os.environ.get("PR_REAL_RUNTIME") or DEFAULT_REAL))
    a = ap.parse_args()
    with tempfile.TemporaryDirectory() as td:
        try:
            case_matrix(Path(td) / "m")
        except BaseException as exc:  # noqa: BLE001
            check("case_matrix 崩溃", False, "".join(traceback.format_exception(exc))[-1500:])
    src = a.real_runtime
    if (src / "artifacts" / "workbuddy_jobs" / JOB).is_dir():
        src_hash = {r: tree(src / "artifacts" / "collect_all_runs" / r) for r in REAL_RUNS}
        job_hash = tree(src / "artifacts" / "workbuddy_jobs" / JOB)
        with tempfile.TemporaryDirectory(dir=os.environ.get("PR_TEST_TMP"), ignore_cleanup_errors=True) as td:
            try:
                case_real(Path(td), src)
            except BaseException as exc:  # noqa: BLE001
                check("case_real 崩溃", False, "".join(traceback.format_exception(exc))[-2500:])
        check("源 Runtime 只读：真实任务与 8 个真实 run 的哈希在测试前后一致",
              job_hash == tree(src / "artifacts" / "workbuddy_jobs" / JOB)
              and src_hash == {r: tree(src / "artifacts" / "collect_all_runs" / r) for r in REAL_RUNS}, "")
    else:
        check(f"真实数据源不存在：{src}（用 --real-runtime 指定）", False, src)
    print("决策矩阵：")
    for r in ptr.decision_matrix():
        print(f"  {r['category']:<22} | {r['condition']} → {r['action']} [{r['code']}]")
    for name, ok, detail in RESULTS:
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  :: {detail}"))
    n_ok = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"P5_RUN_POINTER_TEST {n_ok}/{len(RESULTS)}")
    return 0 if n_ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
