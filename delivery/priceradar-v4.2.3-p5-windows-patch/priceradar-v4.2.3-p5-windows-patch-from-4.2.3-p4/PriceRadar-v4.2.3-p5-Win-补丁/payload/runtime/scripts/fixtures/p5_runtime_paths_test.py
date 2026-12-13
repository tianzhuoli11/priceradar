"""paths-v1 test: a job copied from another runtime (its records name the other runtime's folders) must be resolved,
verified, resumed and reported entirely inside THIS runtime.

  * unit: priceradar_paths.localize / is_foreign / runtime_root_of
  * integration: a temporary runtime T (marker + this scripts dir + config/templates) holding a COPY of a real job and of
    every run it references (default: the C:\\PR5R test copy of job 20261203T125453Z_ff8bc81a). Inside T, in a separate
    process with a Python audit hook that FAILS any open / listdir / scandir under the source runtimes, the entry's own
    functions run: recovery decisions, interrupted findings, verify_active_for_resume, snapshot_before_resume, a resume of
    BJ02A1C through collect_one with a stand-in collector (no browser), and the report. The source runtime is only read
    during setup (copy) and its hash is compared before / after.

  set PR_TEST_TMP=C:\\PRT & python scripts/fixtures/p5_runtime_paths_test.py [--src-runtime C:\\PR5R\\runtime]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
sys.path.insert(0, str(SCRIPTS))
import priceradar_paths as rp  # noqa: E402

OFFICIAL = Path(r"C:\PR423\priceradar-v4.2.3-windows-test-full\PriceRadar-v4.2.3-Win\runtime")
JOB, SKU, RUN = "20261203T125453Z_ff8bc81a", "BJ02A1C", "20261206T152019Z_collect_3ac23c"
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond, detail="") -> None:
    RESULTS.append((name, bool(cond), "" if cond else str(detail)[:900]))
    print(f"[{len(RESULTS):02d}] {'ok ' if cond else 'BAD'} {name[:90]}", flush=True)


def tree(d: Path) -> str:
    h = {p.relative_to(d).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
         for p in sorted(d.rglob("*")) if p.is_file() and "__pycache__" not in p.parts}
    return hashlib.sha256(json.dumps(h, sort_keys=True).encode()).hexdigest()[:16]


def unit(td: Path) -> None:
    a, b = td / "rtA" / "runtime", td / "rtB" / "runtime"
    for r in (a, b):
        (r / "artifacts" / "collect_all_runs" / "X").mkdir(parents=True)
        (r / rp.RUNTIME_MARKER).write_text("{}", encoding="utf-8")
    pa = a / "artifacts" / "collect_all_runs" / "X"
    check("U1 另一运行包里的记录路径 → 映射到本运行包的同一相对路径", rp.localize(pa, home=b) == b / "artifacts" / "collect_all_runs" / "X",
          rp.localize(pa, home=b))
    check("U2 本运行包内的路径不变", rp.localize(b / "artifacts" / "x.json", home=b) == b / "artifacts" / "x.json")
    check("U3 不在任何运行包里的路径（开发目录 / 测试目录）不变", rp.localize(td / "free" / "r", home=b) == td / "free" / "r")
    check("U4 空值保持 None", rp.localize(None, home=b) is None and rp.localize("", home=b) is None)
    check("U5 is_foreign 只对其他运行包为真", rp.is_foreign(pa, home=b) and not rp.is_foreign(b / "a", home=b)
          and not rp.is_foreign(td / "free", home=b))
    missing = a / "artifacts" / "collect_all_runs" / "ONLY_IN_A"
    missing.mkdir()
    loc = rp.localize(missing, home=b)
    check("U6 只存在于另一运行包的目录：映射到本运行包（这里不存在 = 缺失），绝不回退读取另一运行包",
          loc == b / "artifacts" / "collect_all_runs" / "ONLY_IN_A" and not loc.exists(), loc)


GUARDED = r'''
import json, os, sys
from pathlib import Path
FORBID = [x.lower() for x in json.loads(os.environ["PRT_FORBID"])]
HITS = []
def hook(ev, args):
    if ev in ("open", "os.listdir", "os.scandir") and args:
        p = args[0]
        if isinstance(p, (str, bytes, os.PathLike)):
            s = os.fsdecode(p).replace("/", "\\").lower()
            if any(s.startswith(f) for f in FORBID):
                HITS.append((ev, s))
                raise PermissionError(f"paths-v1 guard: {ev} {s}")
sys.addaudithook(hook)
sys.path.insert(0, sys.argv[1])
import p10_skill_entry as pe
out = {}
jd = pe.job_dir(sys.argv[2]); sku = sys.argv[3]
job, bd, ck, tinfo = pe.load_batch(jd)
e = next(x for x in ck["skus"] if x["sku"] == sku)
out["project_root"] = str(pe.PROJECT_ROOT)
out["active_run_dir"] = str(pe.ptr.active_run_dir(e))
_lr = json.loads((bd / "latest_report.json").read_text(encoding="utf-8")) if (bd / "latest_report.json").exists() else {}
out["recorded_report_html"] = _lr.get("html")
out["described_report_html"] = pe.describe(jd).get("report_html")
d = next(x for x in pe.recovery_decisions(ck, set()) if x["sku"] == sku)
out["decision"] = {k: d.get(k) for k in ("action", "code", "blocked", "next_page")}
out["interrupted"] = pe.interrupted_findings(jd, collector_running=False)
v = pe.verify_active_for_resume(jd, bd, ck, tinfo, e)
out["verify"] = {"ok": v.get("ok"), "reasons": v.get("reasons"), "run_dir": (v.get("facts") or {}).get("run_dir")}
pe.snapshot_before_resume(bd, e)
man = sorted((bd / "pre_resume_runs").glob(f"{sku}_*.json"))[-1]
out["snapshot_run_dir"] = json.loads(man.read_text(encoding="utf-8"))["run_dir"]
# a resume of this SKU through the entry's collect_one with a stand-in collector (no browser): the run is returned
# unchanged, so the standard accept / pointer / report code runs on this runtime's copy only
seen = {}
def fake_live_collect(browser, ck_, owner_tag=None, nav_strategy=None):
    def coll(t, log_dir, **kw):
        seen.update({"sku": t["business_sku"], "resume_run_id": kw.get("resume_run_id"), "nav": nav_strategy, "log_dir": str(log_dir)})
        return {"run_dir": str(pe.PROJECT_ROOT / "artifacts" / "collect_all_runs" / kw.get("resume_run_id")), "exit_code": 0, "elapsed_s": 0.1}
    return coll
pe.live_collect = fake_live_collect
ck["retry_queue"] = [sku]; ck["stop_reason"] = None; ck.pop("in_flight", None); pe.save_ck(bd, ck)
summary = pe.collect_one(jd, "fake-browser", "jump")
out["collector_seen"] = seen
job, bd, ck, tinfo = pe.load_batch(jd)
e = next(x for x in ck["skus"] if x["sku"] == sku)
out["after"] = {"status": e.get("status"), "p5f_run_id": e.get("p5f_run_id"), "collect_run_dir": (e.get("collect") or {}).get("run_dir"),
                "active_run": e.get("active_run"), "pages_confirmed": e.get("pages_confirmed")}
rep = pe.make_report(jd)
out["report_files"] = [str(p) for p in sorted(jd.rglob("*.html"))[-6:]]
htmls = [p for p in jd.rglob("*.html") if p.stat().st_mtime >= man.stat().st_mtime]
out["new_html_mentions_foreign"] = sum(p.read_text(encoding="utf-8", errors="replace").lower().count(f.split(":")[-1].strip("\\")[:12]) for p in htmls for f in FORBID)
out["guard_hits"] = HITS
print("RESULT=" + json.dumps(out, ensure_ascii=False, default=str))
'''


def integration(td: Path, src: Path, state: Path | None = None) -> None:
    t = td / "T" / "runtime"
    (t / "artifacts" / "workbuddy_jobs").mkdir(parents=True)
    (t / "artifacts" / "collect_all_runs").mkdir(parents=True)
    shutil.copytree(SCRIPTS, t / "scripts", ignore=shutil.ignore_patterns("__pycache__", "fixtures"))
    for d in ("config", "templates"):
        if (src / d).is_dir():
            shutil.copytree(src / d, t / d)
    shutil.copy2(src / rp.RUNTIME_MARKER, t / rp.RUNTIME_MARKER)
    shutil.copytree(src / "artifacts" / "workbuddy_jobs" / JOB, t / "artifacts" / "workbuddy_jobs" / JOB)
    if state:  # the pre-L2 state of batch01 and 3ac23c (BJ02A1C PARTIAL, 4 pages): the live L2 run finished the source copy
        bd_t = t / "artifacts" / "workbuddy_jobs" / JOB / "batches" / "batch01"
        shutil.rmtree(bd_t)
        shutil.copytree(state / "batch01", bd_t)
    gate = src / "artifacts" / "workbuddy_jobs" / "access_gate.json"
    if gate.exists():
        shutil.copy2(gate, t / "artifacts" / "workbuddy_jobs" / gate.name)
    ck = json.loads((t / "artifacts" / "workbuddy_jobs" / JOB / "batches" / "batch01" / "batch_checkpoint.json").read_text(encoding="utf-8"))
    rids = set()
    for e in ck["skus"]:
        for x in [e] + list(e.get("attempts") or []):
            rd = (x.get("collect") or {}).get("run_dir")
            if rd:
                rids.add(Path(rd).name)
        if e.get("p5f_run_id"):
            rids.add(e["p5f_run_id"])
    copied = 0
    for rid in sorted(rids):
        s = src / "artifacts" / "collect_all_runs" / rid
        if state and (state / "run" / rid).is_dir():
            s = state / "run" / rid
        if s.is_dir():
            shutil.copytree(s, t / "artifacts" / "collect_all_runs" / rid)
            copied += 1
    recorded_foreign = sum(1 for e in ck["skus"] if rp.is_foreign((e.get("collect") or {}).get("run_dir"), home=t))
    check(f"I0 测试运行包 T：复制任务与它引用的 {copied} 个 run；任务记录里有 {recorded_foreign} 个 SKU 的 run 路径指向其他运行包（未改写）",
          copied >= 1 and recorded_foreign >= 1 and (t / "artifacts" / "collect_all_runs" / RUN).is_dir(), (copied, recorded_foreign))
    guard = td / "guarded.py"
    guard.write_text(GUARDED, encoding="utf-8")
    forbid = [str(OFFICIAL).lower() + "\\", str(src).lower() + "\\"]
    env = {**os.environ, "PRT_FORBID": json.dumps(forbid), "PYTHONIOENCODING": "utf-8", "BSK_AUTO_START": "0"}
    p = subprocess.run([sys.executable, "-X", "utf8", str(guard), str(t / "scripts"), JOB, SKU], capture_output=True, text=True,
                       encoding="utf-8", env=env, cwd=str(t), timeout=600)
    line = next((x for x in p.stdout.splitlines() if x.startswith("RESULT=")), None)
    if not line:
        check("I1 受保护进程运行完成", False, (p.returncode, p.stdout[-1500:], p.stderr[-2500:]))
        return
    r = json.loads(line.split("=", 1)[1])
    tt = str(t).lower()
    check("I1 入口在 T 中运行（PROJECT_ROOT = T），审计钩子没有拦截到任何对其他运行包的打开 / 列目录",
          r["project_root"].lower() == tt and not r["guard_hits"], (r["project_root"], r["guard_hits"][:5]))
    check("I2b 任务结果（status / report）里的报告路径：记录指向其他运行包时，给出的是 T 中的同一报告",
          r["described_report_html"] and str(r["described_report_html"]).lower().startswith(tt)
          and (not rp.is_foreign(r["recorded_report_html"], home=t) or str(r["recorded_report_html"]).lower() != str(r["described_report_html"]).lower()),
          (r["recorded_report_html"], r["described_report_html"]))
    check("I2 Active Run 目录解析为 T 自己的 3ac23c 副本", r["active_run_dir"].lower() == str(t / "artifacts" / "collect_all_runs" / RUN).lower(),
          r["active_run_dir"])
    check("I3 R1/R2 分支仍为 RESUME_ACTIVE_RUN（从第 5 页继续）", r["decision"]["action"] == "resume" and r["decision"]["code"] == "RESUME_ACTIVE_RUN"
          and r["decision"]["next_page"] == 5 and not r["interrupted"], r["decision"])
    check("I4 续采校验通过，校验对象是 T 的副本", r["verify"]["ok"] and str(r["verify"]["run_dir"] or "").lower().startswith(tt), r["verify"])
    check("I5 续采前哈希清单记录 T 的 run 目录", r["snapshot_run_dir"].lower().startswith(tt), r["snapshot_run_dir"])
    cs = r["collector_seen"]
    check("I6 标准 collect_one：只处理 BJ02A1C，续用同一 run（resume_run_id=3ac23c），导航方式 jump，日志写在 T",
          cs.get("sku") == SKU and cs.get("resume_run_id") == RUN and cs.get("nav") == "jump" and cs.get("log_dir", "").lower().startswith(tt), cs)
    a = r["after"]
    check("I7 结束后任务指针：仍是 3ac23c，collect.run_dir 写为 T 的路径（标准流程写回），没有新建 run",
          a["p5f_run_id"] == RUN and str(a["collect_run_dir"]).lower().startswith(tt), a)
    check("I8 报告在 T 中生成，新生成的报告不指向其他运行包", r["report_files"] and all(x.lower().startswith(tt) for x in r["report_files"])
          and r["new_html_mentions_foreign"] == 0, (r["report_files"][:3], r["new_html_mentions_foreign"]))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src-runtime", default=r"C:\PR5R\runtime")
    ap.add_argument("--state-backup", default=r"C:\PR5R\runtime\artifacts\p5_2\l2_20261208T120822Z\backup",
                    help="read-only pre-L2 copy of batch01 + 3ac23c (used when present)")
    a = ap.parse_args()
    src = Path(a.src_runtime)
    base = Path(os.environ.get("PR_TEST_TMP") or tempfile.gettempdir())
    base.mkdir(parents=True, exist_ok=True)
    td = Path(tempfile.mkdtemp(prefix="pth_", dir=base))
    try:
        unit(td)
        if (src / "artifacts" / "workbuddy_jobs" / JOB).is_dir():
            h0 = tree(src / "artifacts" / "workbuddy_jobs" / JOB), tree(src / "artifacts" / "collect_all_runs" / RUN)
            st = Path(a.state_backup) if a.state_backup and Path(a.state_backup, "batch01").is_dir() else None
            print(f"  state: {st or 'source runtime as is'}")
            integration(td, src, st)
            h1 = tree(src / "artifacts" / "workbuddy_jobs" / JOB), tree(src / "artifacts" / "collect_all_runs" / RUN)
            check("Z 源运行包只读：任务与 3ac23c 的哈希在测试前后一致", h0 == h1, (h0, h1))
        else:
            print("  (integration skipped: source job not present)")
    finally:
        shutil.rmtree(td, ignore_errors=True)
    bad = [r for r in RESULTS if not r[1]]
    for n, ok, det in RESULTS:
        print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"  :: {det}"))
    print(f"P5_RUNTIME_PATHS_TEST {len(RESULTS) - len(bad)}/{len(RESULTS)}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
