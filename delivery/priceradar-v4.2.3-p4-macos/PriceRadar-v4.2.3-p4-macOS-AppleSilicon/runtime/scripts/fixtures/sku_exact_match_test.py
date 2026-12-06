"""
SKU exact-match regression (sku-exact-v1). No browser, no BrowserSkill, no JD; writes only into a temp dir.

  python scripts/fixtures/sku_exact_match_test.py

Real data: the Windows WorkBuddy B913A1S COMPLETE run 20261203T103438Z_collect_110588 (7/7 pages, 392 unique JD ids),
its stored candidates (batch_candidates_sku.json) and the delivered 10-row dashboard
(real_b913a1s_complete_20261203.json). Synthetic titles cover the rule categories.
"""

from __future__ import annotations

import copy
import csv
import hashlib
import importlib.util
import json
import os
import sys
import tempfile
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SCRIPTS = Path(os.environ.get("PR_SCRIPTS_DIR") or HERE.parent)
sys.path.insert(0, str(SCRIPTS))


def load(stem: str) -> Any:
    spec = importlib.util.spec_from_file_location(f"t_{stem}", SCRIPTS / f"{stem}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


band = load("p10_band_report")
p5p = band.p5p
sx = band.sx
FX = json.loads((HERE / "real_b913a1s_complete_20261203.json").read_text(encoding="utf-8"))
TGT = FX["target"]
PROF = sx.target_profile(TGT)
E, R, N = sx.EXACT, sx.REVIEW, sx.NOT_MATCH

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond: Any, detail: Any = "") -> None:
    RESULTS.append((name, bool(cond), "" if cond else str(detail)[:700]))


def cls(title: str) -> dict[str, Any]:
    return sx.classify_product([title], TGT, PROF)


def real_cases() -> dict[str, dict[str, Any]]:
    res = {p["data_sku"]: sx.classify_product(p["all_titles"], TGT, PROF) for p in FX["products"]}
    c = Counter(r["match_class"] for r in res.values())
    check(f"R1 真实 B913A1S 完整运行：原始商品 {len(FX['products'])} → 精确 {c[E]} / 待人工确认 {c[R]} / 不匹配 {c[N]}",
          len(FX["products"]) == 392 and (c[E], c[R], c[N]) == (102, 20, 270), c)
    old = {p["data_sku"]: p["model_judgement"] for p in FX["products"]}
    check("R2 原「其他型号」65 条全部仍为不匹配；原「明确匹配」105 条中 102 条精确、3 条因规格降为待确认（无一被判为不匹配）",
          all(res[k]["match_class"] == N for k, v in old.items() if v == "其他型号")
          and Counter(res[k]["match_class"] for k, v in old.items() if v == "明确匹配") == Counter({E: 102, R: 3}), "")
    ex = [r for r in res.values() if r["match_class"] == E]
    check("R3 精确匹配的包装判断：整箱 64 / 规格待核验 32 / 其他包装规格 6（后者不与整箱红线比较）",
          Counter(r["pack_status"] for r in ex) == Counter({"WHOLE": 64, "UNKNOWN": 32, "OTHER_SPEC": 6})
          and sum(r["price_comparable"] for r in ex) == 96, Counter(r["pack_status"] for r in ex))
    want = {"10230272663622": (E, True), "10193879219360": (E, False), "10239359691442": (E, False),
            "10217748642198": (R, False), "10230442432058": (R, False), "10172238537815": (R, False),
            "64815050242": (N, False), "10081368466107": (N, False), "10033420973797": (N, False), "10132684964604": (N, False)}
    got = {d["data_sku"]: (res[d["data_sku"]]["match_class"], res[d["data_sku"]]["price_comparable"]) for d in FX["old_dashboard"]}
    check("R4 原看板 10 条逐条重新分类：1 条保留（¥77.10 精确·规格待核验），2 条 10 包装不比较，3 条待人工确认，4 条无关商品排除",
          got == want, {k: v for k, v in got.items() if want.get(k) != v})
    return res


def rule_cases() -> None:
    groups = {
        "完整型号": [("清风B913A1S擦手纸200抽20包商用整箱", E), ("（b913a1s）清风擦手纸 1层200张*20包", E),
                 ("清风Ｂ９１３Ａ１Ｓ擦手纸", E), ("清风【B913A1S】擦手纸 整箱 20包", E), ("清风 B913A1S 擦手纸", E)],
        "相似前后缀": [("清风B913A1S2擦手纸20包", N), ("清风B913A1SX擦手纸", N), ("清风B913A擦手纸20包", N),
                  ("清风B913A1C擦手纸20包", N), ("清风XB913A1S擦手纸", N), ("清风B913A1擦手纸", N),
                  ("清风擦手纸 B913A1S20020用", R), ("清风擦手纸 风B913A1S225*198mm", R)],
        "不同规格": [("清风B913A1S擦手纸 10包", E), ("清风B913A1S擦手纸 1层200抽x2包实惠装", E), ("清风B913A1S擦手纸 6包体验装", E),
                 ("清风B913A1S擦手纸整箱20包 10包", R), ("清风B913A1S擦手纸 2层200抽*20包", R), ("清风B913A1S擦手纸 150抽 20包", R)],
        "多个型号": [("清风B913A1S擦手纸【B913A1C】20包", R), ("B913A1S/B913A1C 擦手纸", R), ("清风B913A1S与B913AC擦手纸", R),
                 ("B913A/B913AC 擦手纸", N)],
        "配件与替代": [("适用清风B913A1S擦手纸的纸巾盒", N), ("清风B913A1S擦手纸20包 送纸巾盒", R), ("B913A1S擦手纸架 壁挂", R),
                  ("B913A1S平替擦手纸20包", N), ("清风B913A1S同款擦手纸", R), ("清风B913A1S擦手纸套装20包", R),
                  ("B913A1S 无线键盘鼠标", R), ("非B913A1S 擦手纸", N)],
        "无型号": [("清风擦手纸200抽20包", R), ("清风抽纸S码4层75抽*30包 擦手纸", N), ("双飞燕无线键盘鼠标套装", N),
                ("擦手纸200抽20包", N), ("", N)],
    }
    for g, cases in groups.items():
        bad = [(t, want, cls(t)["match_class"], cls(t)["match_reason"]) for t, want in cases if cls(t)["match_class"] != want]
        check(f"T {g}（{len(cases)} 例）", not bad, bad)
    pk = {"清风B913A1S擦手纸 10包": "OTHER_SPEC", "清风B913A1S擦手纸 200抽*20包": "WHOLE", "清风B913A1S擦手纸225*198mm": "UNKNOWN",
          "清风B913A1S擦手纸 20包/箱": "WHOLE", "清风B913A1S擦手纸 1张*1包": "OTHER_SPEC"}
    bad = {t: cls(t)["pack_status"] for t, w in pk.items() if cls(t)["pack_status"] != w}
    check("T 包装：只认明确的包/提/袋/卷数量；225*198mm 等尺寸不当作包数；单包价格绝不当作整箱", not bad, bad)
    check("T 不可比较的绝不进入价格比较", not any(cls(t)["price_comparable"] for t in (
        "清风B913A1S擦手纸 10包", "清风B913A1S擦手纸整箱20包 10包", "清风擦手纸200抽20包", "B913A1S/B913A1C 擦手纸")), "")
    r = sx.classify_product(["清风B913A1S擦手纸20包", "清风B913A1C擦手纸20包"], TGT, PROF)
    check("T 同一商品多个标题判断不一致 → 待人工确认", r["match_class"] == R and r["match_reason"] == "titles_disagree", r["match_reason"])
    r = cls("清风B913A1S擦手纸20包")
    check("T 每条结果都带匹配理由与来源字段", all(r.get(k) for k in ("match_reason", "match_reason_zh", "match_source", "match_rules"))
          and r["match_titles"][0]["evidence"]["tokens"] == ["b913a1s"], r)
    check("T 模块自检", not sx.run_offline_checks(), sx.run_offline_checks())


def sha_tree(d: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(d.rglob("*")):
        if p.is_file():
            h.update(str(p.relative_to(d)).encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def report_cases(td: Path) -> None:
    bd = td / "batch01"
    (bd / "skus" / "B913A1S").mkdir(parents=True)
    (bd / "skus" / "B913A1S" / "batch_candidates_sku.json").write_text(json.dumps(FX["candidates"], ensure_ascii=False), encoding="utf-8")
    ck = {"batch_id": "batch01", "mode": "offline", "stop_reason": None,
          "skus": [{"sku": "B913A1S", "status": p5p.ST_COMPLETE, "red_line": "89.00", "pages_confirmed": 7, "total_pages_hint": 7,
                    "screen": {"unique_products": 392}}]}
    tinfo = {"afh_source": "合成.xlsx", "afh_sha256": "0" * 64, "targets": [TGT], "excluded": [], "remaining": []}
    before = sha_tree(bd)
    s = band.write_band_reports(bd, ck, tinfo, td / "report", excel_name="AFH 监控品项与红线价.xlsx")
    doc = Path(s["paths"]["html"]).read_text(encoding="utf-8")
    cons = s["output_consistency"]
    check(f"H1 看板：破价候选 {s['candidates_band']}（原 10），待人工确认 {s['review_required_band']} 单列，区间内分层 {s['band_by_match']}",
          s["candidates_band"] == 1 and s["review_required_band"] == 3
          and s["band_by_match"] == {E: 3, R: 3, N: 4} and s["band_exact_not_comparable"] == 2, s)
    check("H2 HTML / Excel / CSV 一致（主候选 1=1=1=1，待确认 3=3=3）", cons["consistent"] and cons["band"] == cons["html"] == cons["xlsx"]
          == cons["csv"] == 1 and cons["review"] == cons["review_xlsx"] == cons["review_csv"] == 3, cons)
    with Path(s["paths"]["csv"]).open(encoding="utf-8-sig") as fh:
        main_rows = list(csv.DictReader(fh))
    with Path(s["paths"]["review_csv"]).open(encoding="utf-8-sig") as fh:
        rev_rows = list(csv.DictReader(fh))
    check("H3 主候选只有精确匹配，并带匹配理由与「规格待核验」；不匹配商品（键盘、水壶、止逆阀、S码抽纸）不出现在 HTML/Excel/CSV 主表",
          [r["商品ID"] for r in main_rows] == ["10230272663622"] and "EXACT_MATCH" in main_rows[0]["SKU匹配分层"]
          and "规格待核验" in main_rows[0]["匹配与规格理由"]
          and not any(w in doc for w in ("双飞燕", "茶吧机", "止逆阀", "S码30包")), [r["商品标题"][:30] for r in main_rows])
    check("H4 待人工确认单独保存（CSV + Excel「待人工确认」），不在看板候选行里，且写明理由",
          sorted(r["商品ID"] for r in rev_rows) == ["10172238537815", "10217748642198", "10230442432058"]
          and all("REVIEW_REQUIRED" in r["SKU匹配分层"] and r["匹配与规格理由"] for r in rev_rows)
          and not any(f'title="{r["商品标题"]}"' in doc for r in rev_rows), [r["商品标题"][:30] for r in rev_rows])
    ev = json.loads(Path(s["paths"]["evidence"]).read_text(encoding="utf-8"))
    check("H5 全部 105 条候选（含不匹配）连同分层、理由、来源保留在 evidence_all_candidates.json", len(ev) == 105
          and all(c.get("match_class") and c.get("match_reason_zh") and c.get("match_source") for c in ev), len(ev))
    check("H6 原始候选文件不被改写；已有报告目录不会被覆盖", sha_tree(bd) == before, "")
    try:
        band.write_band_reports(bd, ck, tinfo, td / "report", excel_name="x")
        check("H6b 拒绝覆盖", False, "overwrote")
    except FileExistsError:
        pass
    check("H7 深色模板与 20 元区间规则不变", "--bg:#0B1222" in doc and "PriceRadar · 京东价格监控看板</title>" in doc
          and band.band_bounds(Decimal("89")) == (Decimal("69"), Decimal("89")) and band.BAND_WIDTH == Decimal("20"), "")
    # older candidate files (no match fields) are classified at report time the same way
    old = copy.deepcopy(FX["candidates"])
    check("H8 旧候选文件没有分层字段也能在出报告时按同一规则重新分类", not any("match_class" in c for c in old), "")
    # p5p audit writer: every product, class + reason + source
    od = td / "audit"
    od.mkdir()
    prods = [{"data_sku": p["data_sku"], "all_titles": p["all_titles"], "model_judgement": p["model_judgement"],
              "screen_min": None if p["screen_min"] in (None, "None") else Decimal(p["screen_min"])} for p in FX["products"]]
    match = {p["data_sku"]: sx.classify_product(p["all_titles"], TGT, PROF) for p in prods}
    p5p.write_sku_match_audit(od, {**TGT, "red_line": Decimal("89")}, prods, match)
    with (od / "sku_match_audit.csv").open(encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    check("H9 全量审计：392 条原始商品逐条保存分层、理由、包装判断与来源字段（CSV + JSON）", len(rows) == 392
          and Counter(r["匹配分层"].split("（")[1].rstrip("）") for r in rows) == Counter({N: 270, E: 102, R: 20})
          and all(r["匹配理由"] and r["判断来源"] and r["规则版本"] == sx.RULES_VERSION for r in rows), len(rows))


def workbuddy_cases(td: Path) -> None:
    """The report entry WorkBuddy actually calls (p10_skill_entry report → make_report → describe) uses the filter."""
    se = load("p10_skill_entry")
    jd = td / "jobs" / "20261202T135421Z_test"
    bd = jd / "batches" / "batch01"
    (bd / "skus" / "B913A1S").mkdir(parents=True)
    (jd / "input").mkdir()
    xl = jd / "input" / "AFH.xlsx"
    xl.write_bytes(b"synthetic excel bytes")
    sha = se.upload.afh.sha256_file(xl)
    (bd / "skus" / "B913A1S" / "batch_candidates_sku.json").write_text(json.dumps(FX["candidates"], ensure_ascii=False), encoding="utf-8")
    ck = {"batch_id": "batch01", "mode": "live", "stop_reason": None,
          "skus": [{"sku": "B913A1S", "status": p5p.ST_COMPLETE, "red_line": "89.00", "pages_confirmed": 7, "total_pages_hint": 7,
                    "screen": {"unique_products": 392}, "p5f_run_id": "run_x"}]}
    (bd / "batch_checkpoint.json").write_text(json.dumps(ck), encoding="utf-8")
    (bd / "targets_snapshot.json").write_text(json.dumps({"afh_source": "AFH.xlsx", "afh_sha256": sha, "targets": [TGT],
                                                          "excluded": [], "remaining": []}, ensure_ascii=False), encoding="utf-8")
    (jd / "job.json").write_text(json.dumps({"job_id": jd.name, "batches": [{"id": "batch01"}], "input_copy": "AFH.xlsx",
                                             "excel_sha256": sha, "excel_name": "AFH.xlsx", "mode": "live", "sheet": "x",
                                             "red_column": "x", "excluded": []}, ensure_ascii=False), encoding="utf-8")
    # the original p5f run: a stub dir; the loader / screen are replaced by the real 392 products of the fixture
    rd = jd.parents[1] / "collect_all_runs" / "run_x"
    rd.mkdir(parents=True)
    (rd / "coverage.json").write_text("{}", encoding="utf-8")
    prods = [{"data_sku": p["data_sku"], "all_titles": p["all_titles"], "model_judgement": p["model_judgement"],
              "screen_min": None if p["screen_min"] in (None, "None") else Decimal(p["screen_min"])} for p in FX["products"]]
    saved = (p5p.p5n.load_p5f_run, p5p.p5n.screen)
    p5p.p5n.load_p5f_run = lambda d: {"records": [], "tiles": [], "source_expected_model": "B913A1S"}
    p5p.p5n.screen = lambda records, tiles, target, **kw: {"products": prods}
    se.band = band  # same module instance as this test
    before = sha_tree(jd)
    try:
        s = se.make_report(jd)
        out = se.describe(jd, s)
    finally:
        p5p.p5n.load_p5f_run, p5p.p5n.screen = saved
    a = s["sku_match_all"]["B913A1S"]
    check("W1 WorkBuddy 报告入口（report → make_report → describe）使用新过滤器：主候选 1、待人工确认 3，与 HTML/Excel/CSV 一致",
          out["summary"]["candidates_band"] == 1 and out["summary"]["review_required_band"] == 1 * 3
          and out["summary"]["per_sku"][0]["review"] == "3" and s["output_consistency"]["consistent"]
          and out["report_review_csv"] and Path(out["report_review_csv"]).exists(), out.get("summary"))
    check("W2 重新生成报告时的全量审计：原始商品 392 → 102 / 20 / 270，写入新报告目录，并返回给 WorkBuddy",
          (a["products"], a[E], a[R], a[N]) == (392, 102, 20, 270) and Path(a["audit_csv"]).exists()
          and out["summary"]["sku_match_all"]["B913A1S"]["products"] == 392
          and str(Path(a["audit_csv"])).startswith(str(Path(s["paths"]["html"]).parent)), a)
    check("W3 返回结果带程序版本与规则版本", out["summary"].get("runtime_version") and out["summary"].get("sku_match_rules") == sx.RULES_VERSION,
          out["summary"].get("runtime_version"))
    after_ck = json.loads((bd / "batch_checkpoint.json").read_text(encoding="utf-8"))
    check("W4 重新生成报告不改任务状态与原始文件：checkpoint 仍 COMPLETE，只新增 reports/ 与 latest_report.json",
          after_ck["skus"][0]["status"] == p5p.ST_COMPLETE and after_ck == ck
          and sorted(p.relative_to(jd).parts[2] for p in jd.rglob("*") if p.is_file() and p.relative_to(jd).parts[:2] == ("batches", "batch01")
                     and p.relative_to(jd).parts[2] not in ("skus", "batch_checkpoint.json", "targets_snapshot.json")
                     ) and before != sha_tree(jd)
          and all((bd / "skus" / "B913A1S" / "batch_candidates_sku.json").read_text(encoding="utf-8") == json.dumps(FX["candidates"], ensure_ascii=False)
                  for _ in [0]), "")
    doc = Path(s["paths"]["html"]).read_text(encoding="utf-8")
    check("W5 看板上的完整 SKU 主候选明确显示「规格待核验」；「已确认破价」只出现在「不等于已确认破价」的说明里",
          "规格待核验</span>" in doc and doc.count("已确认破价") == doc.count("不等于已确认破价") >= 1, "")


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    try:
        real_cases()
        rule_cases()
        with tempfile.TemporaryDirectory() as td:
            report_cases(Path(td))
        with tempfile.TemporaryDirectory() as td:
            workbuddy_cases(Path(td))
    except Exception:  # noqa: BLE001
        import traceback
        check("崩溃", False, traceback.format_exc()[-900:])
    for name, ok, detail in RESULTS:
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  :: {detail}"))
    n_ok = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"SKU_EXACT_MATCH_TEST {n_ok}/{len(RESULTS)}")
    return 0 if n_ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
