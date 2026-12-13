"""
PriceRadar 4.2.3-p5 post-update compatibility check (read-only, offline): every existing WorkBuddy job is loaded with the
NEW program files and each SKU's state and recovery decision is listed. No JD access, no BrowserSkill, nothing written:
a fingerprint (path, size, modification time) of artifacts/workbuddy_jobs and artifacts/collect_all_runs is taken
before and after and must be identical.

  python compat_check.py <runtime dir>

Prints readable lines and one line PRICERADAR_COMPAT=<json> (ASCII). Exit 0 = all jobs readable and nothing changed.
"""

import json
import os
import sys
from pathlib import Path


def fingerprint(root):
    out = {}
    if not root.is_dir():
        return out
    for dp, _dn, fn in os.walk(str(root)):
        for f in fn:
            p = Path(dp) / f
            if p.name == ".run.lock":
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            out[str(p.relative_to(root))] = (st.st_size, st.st_mtime_ns)
    return out


def main(argv):
    # `python -I` ignores PYTHONIOENCODING: write UTF-8 ourselves (update.ps1 sets the console to UTF-8)
    for st in (sys.stdout, sys.stderr):
        st.reconfigure(encoding="utf-8")
    rt = Path(argv[1]).resolve()
    sys.path.insert(0, str(rt / "scripts"))
    roots = [rt / "artifacts" / "workbuddy_jobs", rt / "artifacts" / "collect_all_runs"]
    before = [fingerprint(r) for r in roots]
    import p10_skill_entry as pe  # the installed (new) entry; PROJECT_ROOT = this runtime

    jobs, errors = [], []
    jr = rt / "artifacts" / "workbuddy_jobs"
    for jd in sorted(p for p in jr.iterdir() if p.is_dir() and (p / "job.json").is_file()) if jr.is_dir() else []:
        try:
            job, bd, ck, _t = pe.load_batch(jd)
            dec = {d.get("sku"): d for d in pe.recovery_decisions(ck, set())}
            skus = []
            for e in ck["skus"]:
                rd = pe.ptr.active_run_dir(e)
                d = dec.get(e["sku"]) or {}
                skus.append({"sku": e["sku"], "status": e["status"], "pages_confirmed": e.get("pages_confirmed"),
                             "total_pages_hint": e.get("total_pages_hint"), "deferred": bool(e.get("deferred")),
                             "active_run": pe.ptr.active_run_id(e), "run_dir_present": bool(rd and Path(rd).is_dir()),
                             "decision": d.get("code"), "blocked": bool(d.get("blocked"))})
            latest = bd / "latest_report.json"
            html = None
            if latest.is_file():
                html = (json.loads(latest.read_text(encoding="utf-8")) or {}).get("html")
            jobs.append({"job_id": job["job_id"], "batch": bd.name, "excel_name": job.get("excel_name"),
                         "settings": {"scan_profile": job.get("scan_profile") or "p4", "nav_strategy": job.get("nav_strategy") or "walk"},
                         "report_html_present": bool(html and pe.ptr.rpaths.localize(html).is_file()), "skus": skus})
        except Exception as exc:  # noqa: BLE001 — report every unreadable job, keep going
            errors.append({"job": jd.name, "error": "%s: %s" % (type(exc).__name__, exc)})
    after = [fingerprint(r) for r in roots]
    unchanged = before == after
    for j in jobs:
        print("任务 %s（%s）：报告%s" % (j["job_id"], j["excel_name"], "可打开" if j["report_html_present"] else "未生成或不在本机"))
        for s in j["skus"]:
            print("  %-10s %-15s 确认 %s 页  有效采集 %s  恢复方式 %s%s" % (
                s["sku"], s["status"], s["pages_confirmed"] if s["pages_confirmed"] is not None else "-",
                s["active_run"] or "-", s["decision"] or "-", "（已搁置）" if s["deferred"] else ""))
    for e in errors:
        print("无法读取任务 %s：%s" % (e["job"], e["error"]))
    print("任务与采集记录%s" % ("未被改动（只读检查）" if unchanged else "在检查期间发生了变化！"))
    ok = not errors and unchanged
    print("PRICERADAR_COMPAT=" + json.dumps({"ok": ok, "jobs": jobs, "errors": errors, "artifacts_unchanged": unchanged},
                                           ensure_ascii=True), flush=True)
    return 0 if ok else 5


if __name__ == "__main__":
    sys.exit(main(sys.argv))
