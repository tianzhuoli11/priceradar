"""
P10: 20-yuan band layer + business report (HTML / xlsx / csv / summary).
v4.2: HTML is a dashboard: 3 stats, folded SKU groups (6 fields per item), technical info in a folded batch section.

Independent report layer over a p5p batch directory:
    max(0, red_line - 20) <= screen_min < red_line      (Decimal, per SKU)

- Reads p5n's wide candidates (batch_candidates_sku.json); never edits them, the p5f
  evidence or the old wide batch reports.
- Every call writes a NEW output directory.
- The wide list is exported next to the report as evidence_all_candidates.json.
- For an unfinished SKU, candidates from archived earlier attempts stay visible (marked).

Usage:
  python scripts/p10_band_report.py --batch-dir <p5p batch dir> --out-dir <new dir> [--excel-name X.xlsx]
  python scripts/p10_band_report.py --self-check
"""

from __future__ import annotations

import argparse
import csv
import html
import importlib.util
import json
import re
import sys
import tempfile
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.worksheet.datavalidation import DataValidation

SCRIPTS_DIR = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("p10_p5p", SCRIPTS_DIR / "p5p_fast_price_batch.py")
p5p = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(p5p)

BAND_WIDTH = Decimal("20")
RULES_VERSION = "band-20-v1"
NOTICE = ("本报告为京东搜索卡片价格初筛结果，仅显示低于红线 20 元以内的候选。"
          "商品实际品牌、型号、购买规格、箱规、优惠条件及到手价需人工核验。")
MONEY_KEYS = ("red_line", "main_price", "gray_price", "screen_min", "below_by")
SHEET_CANDS = "区间候选"
SHEET_REVIEW = "待人工确认"
sx = p5p.sx  # sku-exact-v1 (priceradar_sku_exact): only EXACT_MATCH + comparable packaging reaches the board
CHINA_TZ = timezone(timedelta(hours=8))

# ---------------------------------------------------------------- band rule


def band_bounds(red: Decimal) -> tuple[Decimal, Decimal]:
    """[lower, upper): lower = max(0, red - 20); upper = red (equal is not low)."""
    if not isinstance(red, Decimal) or not red.is_finite() or red <= 0:
        raise ValueError(f"红线必须是正的 Decimal：{red!r}")
    return max(Decimal(0), red - BAND_WIDTH), red


def in_band(price: Decimal | None, red: Decimal) -> bool:
    if price is None:
        return False
    if not isinstance(price, Decimal):
        raise ValueError(f"价格必须是 Decimal：{price!r}")
    lower, upper = band_bounds(red)
    return lower <= price < upper


# ---------------------------------------------------------------- loading (read-only)


def _read_cands(path: Path) -> list[dict[str, Any]]:
    out = json.loads(path.read_text(encoding="utf-8"))
    for c in out:
        for k in MONEY_KEYS:
            c[k] = Decimal(str(c[k])) if c.get(k) not in (None, "") else None
    return out


def load_wide(batch_dir: Path, ck: dict[str, Any]) -> list[dict[str, Any]]:
    """All wide candidates, each checked against ITS OWN SKU red line.

    v4.2.3-p5 R2: only the Active Run's candidates (batch_candidates_sku.json). Archived files of earlier runs
    (batch_candidates_sku.attempt*.json) stay on disk as evidence but are never mixed into a report: products, pages,
    board rows and review rows of one SKU always come from one run."""
    out: list[dict[str, Any]] = []
    for e in ck["skus"]:
        d = batch_dir / "skus" / e["sku"]
        files = [(d / "batch_candidates_sku.json", False)]
        red, seen = Decimal(str(e["red_line"])), set()
        for path, prior in files:
            if not path.exists():
                continue
            for c in _read_cands(path):
                if c["sku"] != e["sku"] or c["red_line"] != red:
                    raise ValueError(f"{e['sku']}: 候选的 SKU/红线与批次不一致（{c['sku']} {c['red_line']} / {red}），拒绝生成报告")
                if c["data_sku"] in seen:
                    continue
                seen.add(c["data_sku"])
                c["from_prior_attempt"] = prior
                c["in_band"] = in_band(c["screen_min"], red)
                out.append(c)
    return out


def apply_sku_match(wide: list[dict[str, Any]], tinfo: dict[str, Any]) -> None:
    """(Re)classify every candidate against ITS Excel target (also older candidate files without the fields).

    Deterministic from the stored card titles; the raw candidate files are never rewritten.
    """
    by = {t.get("business_sku"): t for t in tinfo.get("targets") or []}
    profs: dict[str, Any] = {}
    for c in wide:
        t = by.get(c["sku"]) or {"business_sku": c["sku"], "expected_model": c["sku"], "packaging": {}}
        prof = profs.setdefault(c["sku"], sx.target_profile(t))
        m = sx.classify_product(c.get("all_titles") or [c.get("title") or ""], t, prof)
        c.update({k: v for k, v in m.items() if k != "match_titles"})
        c["shown"] = bool(c["in_band"] and c["price_comparable"])


def runtime_version() -> str:
    """Installed runtime version (VERSION next to scripts/), e.g. 4.2.3-p3; "dev" in the project tree."""
    try:
        return (SCRIPTS_DIR.parent / "VERSION").read_text(encoding="utf-8").strip() or "unknown"
    except OSError:
        return "dev"


def _paths() -> Any:
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location("priceradar_paths", Path(__file__).with_name("priceradar_paths.py"))
    _m = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_m)
    return _m


def sku_run_dir(batch_dir: Path, e: dict[str, Any]) -> Path | None:
    """The p5f run behind an SKU's current result: this runtime's own collect_all_runs first, else the recorded path."""
    rid = e.get("p5f_run_id")
    cands = []
    if rid:
        cands.append(Path(batch_dir).resolve().parents[3] / "collect_all_runs" / str(rid))
    if (e.get("collect") or {}).get("run_dir"):
        cands.append(_paths().localize(e["collect"]["run_dir"]))  # paths-v1: never another runtime's run
    return next((d for d in cands if (d / "coverage.json").exists()), None)


def write_full_audit(batch_dir: Path, ck: dict[str, Any], tinfo: dict[str, Any], out_dir: Path) -> dict[str, Any]:
    """Every collected product of every SKU, re-read (read-only) from its p5f run, classified with sku-exact.

    Written into this report's own folder; the raw run, candidates and checkpoint are never touched.
    """
    by = {t.get("business_sku"): t for t in tinfo.get("targets") or []}
    out: dict[str, Any] = {}
    for e in ck["skus"]:
        rd = sku_run_dir(batch_dir, e) if e["status"] != p5p.ST_PENDING else None
        if rd is None:
            out[e["sku"]] = {"status": "no_run_data"}
            continue
        t = dict(by.get(e["sku"]) or {"business_sku": e["sku"], "expected_model": e["sku"], "packaging": {}})
        t["red_line"] = Decimal(str(e["red_line"]))
        src = p5p.p5n.load_p5f_run(rd)
        sem = src.get("source_expected_model")
        if sem and p5p.p5n.mm.normalize_model_token(sem) != p5p.p5n.mm.normalize_model_token(t.get("expected_model") or ""):
            out[e["sku"]] = {"status": "run_is_for_other_model", "run_id": rd.name}
            continue
        res = p5p.p5n.screen(src["records"], src["tiles"], {**t, "expected_brand": t.get("expected_brand")})
        prof = sx.target_profile(t)
        match = {str(p["data_sku"]): sx.classify_product(p["all_titles"], t, prof) for p in res["products"]}
        # flat file names: job report folders are already deep (Windows MAX_PATH 260)
        stem = "sku_match_audit_" + re.sub(r"[^A-Za-z0-9_.-]", "_", e["sku"])
        p5p.write_sku_match_audit(out_dir, t, res["products"], match, stem=stem)
        cnt = Counter(m["match_class"] for m in match.values())
        out[e["sku"]] = {"status": "ok", "run_id": rd.name, "products": len(res["products"]),
                         sx.EXACT: cnt.get(sx.EXACT, 0), sx.REVIEW: cnt.get(sx.REVIEW, 0), sx.NOT_MATCH: cnt.get(sx.NOT_MATCH, 0),
                         "exact_price_comparable": sum(1 for m in match.values() if m["price_comparable"]),
                         "audit_csv": str(out_dir / f"{stem}.csv")}
    return out


def pack_tag(c: dict[str, Any]) -> str:
    """Board-row reminder: an exact-model candidate is never a confirmed price break."""
    if c.get("pack_status") == sx.PACK_UNKNOWN:
        return "规格待核验"
    if c.get("pack_status") == sx.PACK_WHOLE:
        return "疑似整箱 · 待核验"
    return ""


def _order(c: dict[str, Any]) -> tuple:
    return (p5p.TIER_ORDER[c["tier"]], c["below_by"], c["sku"], str(c["data_sku"]))


def select_band(wide: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Board: in the band AND EXACT_MATCH with comparable packaging. Order: tier, then closest to the red line."""
    return sorted((c for c in wide if c["in_band"] and c.get("shown", True)), key=_order)


def select_review(wide: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """In the band but REVIEW_REQUIRED: audit only, never mixed into the board."""
    return sorted((c for c in wide if c["in_band"] and c.get("match_class") == sx.REVIEW), key=_order)


# ---------------------------------------------------------------- display helpers


def money(v: Any) -> str:
    return "" if v is None else f"{Decimal(str(v)):.2f}"


def item_url(c: dict[str, Any]) -> str:
    """Only a JD item link built from a numeric id; no other URL is ever made clickable."""
    sid = str(c.get("data_sku") or "")
    return f"https://item.jd.com/{sid}.html" if re.fullmatch(r"[0-9]{4,20}", sid) else ""


def pack_flag(c: dict[str, Any]) -> str:
    if c["pack_hint"] == p5p.HINT_SMALL:
        return "疑似单包或小包装，待核验"
    if c["pack_hint"] == p5p.HINT_WHOLE:
        return "标题疑似整箱，待核验"
    if c["screen_min"] * 2 < c["red_line"]:
        return "价格很低，疑似单包，待核验"
    return "规格不明确，待核验"


def to_china(raw: Any) -> datetime | None:
    if not raw:
        return None
    s = str(raw)
    try:
        if re.fullmatch(r"\d{8}T\d{6}Z", s):
            d = datetime.strptime(s, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        else:
            d = datetime.fromisoformat(s)
    except ValueError:
        return None
    return d.astimezone(CHINA_TZ) if d.tzinfo else None


def last_collected(ck: dict[str, Any]) -> str:
    times = [to_china(e.get("ended_at_utc")) for e in ck["skus"]]
    times = [t for t in times if t]
    return f"{max(times):%Y-%m-%d %H:%M}（北京时间）" if times else "尚未采集"


def products_seen(e: dict[str, Any]) -> int:
    """Products of the SKU's Active Run only (v4.2.3-p5 R2: never the maximum over other runs)."""
    return int((e.get("screen") or {}).get("unique_products") or 0)


def attempt_note(e: dict[str, Any]) -> str:
    """A failed / not-promoted Attempt Run, shown apart from the Active Run's numbers."""
    la = e.get("last_attempt")
    if not la or la.get("outcome") == "promoted":
        return ""
    return (f"；最近一次新采集尝试（{la.get('p5f_run_id') or '未建立采集目录'}）未替换原有效采集："
            f"{la.get('promotion') or la.get('reason') or la.get('status')}，以上数字仍来自原有效采集")


def stop_text(reason: Any) -> str:
    """Business wording for a stop; technical detail stays in summary / checkpoint."""
    s = str(reason or "")
    if "PROMO_MODAL_TIMEOUT" in s:  # v4.2.3-p2: an ordinary promo popup did not go away within the bounded wait
        return ("京东页面弹出了普通促销弹窗（如优惠券），在有限等待时间内没有自然消失，已安全暂停（PriceRadar 不会点击或关闭弹窗；"
                "不是京东验证限制，也不是商品为空）。请在 BrowserSkill 任务窗口确认弹窗已消失、京东搜索正常后，再继续本次巡检。")
    if "BSK_OBSERVATION_STALE" in s:  # v4.2.3-p1: control WAS obtained; the page kept changing before the read
        return ("BrowserSkill 已取得 Chrome 任务标签页的控制权，但京东页面在读取前持续变化，重新同步后仍未读到稳定页面，已安全暂停"
                "（不是京东限制，也不是商品为空）。请保持 BrowserSkill 任务窗口可见、不要操作该页面，然后继续本次巡检。")
    if "BrowserSkill" in s or "BSK_" in s:  # checked first: a browser-control stop is never a JD restriction
        return ("BrowserSkill 未取得 Chrome 任务标签页的控制权，已安全暂停（没有滚动或采集，不是京东限制）。"
                "请查看 BrowserSkill 任务窗口：若你正在操作该页面，请先操作完成再交回；然后确认京东搜索正常后再继续。")
    if "隐藏" in s or "TAB_HIDDEN" in s:
        return "京东页面窗口被隐藏或最小化，已暂停。请保持该 Chrome 窗口可见。"
    if "访问限制" in s:
        return "遇到京东访问限制或安全验证，全部自动搜索已停止。请在可见的 Chrome 中手动完成验证，并确认搜索正常。"
    if "中断" in s:
        return "上次采集进程中断，已暂停。"
    return "采集未能正常完成，为避免继续触发限制已暂停。请检查 Chrome 中的京东搜索是否正常。"


def task_state(ck: dict[str, Any]) -> tuple[str, str]:
    active = ck.get("in_flight")
    if active and not ck.get("interrupted"):
        return f"正在采集 {active['sku']}", "warn"
    if ck.get("interrupted") or ck.get("stop_reason"):
        return "已暂停", "stop"
    es = ck["skus"]
    if all(e["status"] == p5p.ST_PENDING for e in es):
        return "待开始", "idle"
    if all(e["status"] == p5p.ST_COMPLETE for e in es):
        return "本批已完成", "ok"
    if any(e["status"] == p5p.ST_PENDING and not e.get("deferred") for e in es):
        return "进行中", "warn"
    return "已结束，部分未完整覆盖", "warn"


def cover(e: dict[str, Any]) -> dict[str, str]:
    c = _cover(e)
    if e.get("resume_risk") and e["status"] != p5p.ST_PENDING:  # report-only note (pages-hint-v1)
        c = {**c, "note": c["note"] + "；提示：" + "；".join(e["resume_risk"])}
    return c


def _cover(e: dict[str, Any]) -> dict[str, str]:
    st, conf, hint = e["status"], int(e.get("pages_confirmed") or 0), e.get("total_pages_hint")
    if st == p5p.ST_PENDING:
        pages = "0 页"
    else:
        visited = int(e.get("pages_visited") or 0)
        pages = f"确认 {conf} 页 / " + (f"共 {hint} 页" if hint else "总页数未知") + (f"（访问过 {visited} 页）" if visited > conf else "")
    if st == p5p.ST_COMPLETE:
        note = "已完整覆盖"
        if e.get("overlap_risk_pages"):
            note += "（部分页面商品与前页重复较多）"
        return {"cls": "ok", "label": "✓ 完整覆盖", "pages": pages, "note": note + attempt_note(e)}
    if e.get("deferred"):
        return {"cls": "idle", "label": "Ⅱ 已搁置，未完整覆盖", "pages": pages, "note": "已按要求搁置，不代表没有低价商品" + attempt_note(e)}
    if st == p5p.ST_PENDING:
        return {"cls": "idle", "label": "○ 未采集", "pages": pages, "note": "尚未搜索，不代表没有低价商品"}
    if st == p5p.ST_PARTIAL and e.get("segment_continue"):
        return {"cls": "warn", "label": "… 分段采集中", "pages": pages,
                "note": "分段采集中：后续页面将在下一次运行继续，尚未完整覆盖"}
    if st == p5p.ST_PARTIAL:
        return {"cls": "warn", "label": "! 未完整覆盖", "pages": pages, "note": "只覆盖部分页面，不代表没有其他低价商品" + attempt_note(e)}
    return {"cls": "stop", "label": "× 已停止，未完整覆盖", "pages": pages, "note": "采集中途停止，不代表没有低价商品" + attempt_note(e)}


def sku_infos(ck: dict[str, Any], tinfo: dict[str, Any], wide: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by = {t["business_sku"]: t for t in tinfo["targets"]}
    out = []
    for e in ck["skus"]:
        t = by.get(e["sku"], {})
        pkg = t.get("packaging") or {}
        red = Decimal(str(e["red_line"]))
        lower, upper = band_bounds(red)
        cs = [c for c in wide if c["sku"] == e["sku"]]
        n = sum(bool(c["in_band"] and c.get("shown", True)) for c in cs)
        n_in = sum(c["in_band"] for c in cs)
        review = sum(bool(c["in_band"] and c.get("match_class") == sx.REVIEW) for c in cs)
        bits = [f"{pkg['layers']}层" if pkg.get("layers") else "", pkg.get("spec") or "",
                f"中包 {pkg['mid']}" if pkg.get("mid") not in (None, "", "-") else "",
                f"箱规 {pkg['box']}" if pkg.get("box") else ""]
        out.append({
            "sku": e["sku"], "name": pkg.get("name") or "表中未填品名", "brand": t.get("expected_brand") or "",
            "brand_source": t.get("expected_brand_source") or ("已有配置" if t.get("expected_brand") else ""),
            "pack": " · ".join(b for b in bits if b), "unit": pkg.get("unit") or "单位未记录",
            "red": red, "lower": lower, "upper": upper, "status": e["status"], "complete": e["status"] == p5p.ST_COMPLETE,
            "deferred": bool(e.get("deferred")), "products": products_seen(e), "band": n, "wide": len(cs),
            "below_band": len(cs) - n_in, "review": review, "band_not_exact": n_in - n - review,
            "query": e.get("search_query") or "", **cover(e),
        })
    return out


# ---------------------------------------------------------------- tabular output

CAND_HEAD = ["审核优先级", "SKU", "商品标题", "京东店铺", "搜索卡片价格", "卡片主价", "卡片灰价", "红线价", "区间下界（含）",
             "比红线便宜", "计价单位", "价格标签", "型号匹配状态", "包装提示", "待核验标识", "来源搜索页", "商品ID", "京东商品链接",
             "是否广告", "来自上一次未完成采集", "人工审核状态", "SKU匹配分层", "匹配与规格理由"]
SKU_HEAD = ["SKU", "商品名称", "品牌", "品牌来源", "规格箱规", "计价单位", "红线价", "展示区间", "搜索词", "已采集页数",
            "已采商品", "区间候选", "低于区间未展示", "是否完整覆盖", "说明", "区间内待人工确认", "区间内型号不符或规格不可比"]


def safe_cell(v: Any) -> Any:
    if v is None or isinstance(v, (int, Decimal)):
        return v
    return p5p.csv_guard(ILLEGAL_CHARACTERS_RE.sub("", str(v)))


def cand_row(c: dict[str, Any], unit: str) -> list[Any]:
    return [p5p.TIER_ZH[c["tier"]], c["sku"], c["title"], c["shop"], c["screen_min"], c["main_price"], c["gray_price"],
            c["red_line"], band_bounds(c["red_line"])[0], c["below_by"], unit, c["labels"], c["model_judgement"],
            f"{c['pack_hint']}：{c['pack_hint_detail']}", pack_flag(c), ",".join(str(p) for p in c["pages"] if p is not None),
            str(c["data_sku"]), item_url(c), "是" if c["ad_any"] else "", "是" if c["from_prior_attempt"] else "",
            c["review_status"], f"{c.get('match_class_zh', '')}（{c.get('match_class', '')}）",
            "；".join(x for x in (c.get("match_reason_zh"), c.get("price_comparable") and f"{c['pack_status_zh']}：{c.get('pack_detail')}") if x)]


def write_csv(path: Path, rows: list[list[Any]]) -> None:
    with path.open("x", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(CAND_HEAD)
        for r in rows:
            w.writerow([f"{x:.2f}" if isinstance(x, Decimal) else safe_cell(x) for x in r])


def write_xlsx(path: Path, rows: list[list[Any]], infos: list[dict[str, Any]], meta: list[tuple[str, str]],
               review_rows: list[list[Any]] | None = None) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_CANDS
    p5p._sheet(ws, CAND_HEAD, [[safe_cell(x) for x in r] for r in rows], link_cols=(18,),
               widths={1: 28, 3: 52, 4: 26, 14: 36, 15: 28, 18: 38, 22: 18, 23: 60})
    for r in ws.iter_rows(min_row=2, min_col=5, max_col=10):
        for cell in r:
            cell.number_format = "0.00"
    ws.auto_filter.ref = ws.dimensions
    dv = DataValidation(type="list", formula1='"' + ",".join(p5p.p5n.REVIEW_OPTIONS) + '"', allow_blank=False)
    ws.add_data_validation(dv)
    if rows:
        dv.add(f"U2:U{len(rows) + 1}")
    p5p._sheet(wb.create_sheet("SKU汇总"), SKU_HEAD, [[safe_cell(x) for x in (
        i["sku"], i["name"], i["brand"], i["brand_source"], i["pack"], i["unit"], i["red"],
        f"{money(i['lower'])} ≤ 价格 < {money(i['upper'])}", i["query"], i["pages"], i["products"], i["band"],
        i["below_band"], i["label"], i["note"], i["review"], i["band_not_exact"])] for i in infos],
               widths={2: 32, 5: 30, 8: 26, 10: 28, 14: 24, 15: 40})
    wr = wb.create_sheet(SHEET_REVIEW)
    p5p._sheet(wr, CAND_HEAD, [[safe_cell(x) for x in r] for r in review_rows or []], link_cols=(18,),
               widths={1: 28, 3: 52, 4: 26, 14: 36, 15: 28, 18: 38, 22: 18, 23: 60})
    p5p._sheet(wb.create_sheet("报告说明"), ["项目", "内容"], [[k, safe_cell(v)] for k, v in meta], widths={1: 20, 2: 100})
    wb.save(path)


# ---------------------------------------------------------------- HTML (v4.2 dashboard: 3 stats + folded SKU groups)

PAGE_TITLE = "PriceRadar · 京东价格监控看板"
FOOT_NOTE = "本看板为京东搜索价格初筛结果，商品规格及实际到手价请以商品页面为准。"

CSS = """
:root{color-scheme:dark;--bg:#0B1222;--bg2:#070C17;--card:#142338;--card-a:rgba(20,35,56,.72);--head:#1A2D46;
--ink:#F0F7FF;--mut:#91ACC2;--faint:#839EB6;--line:#29425A;--line-hi:#3A5D7E;--blue:#36C5F0;--cyan:#65E2DF;
--price:#F0F7FF;--save:#65E2DF;--warn:#F5C26B;--warnbg:rgba(245,194,107,.12);--stop:#FF8F8F;--stopbg:rgba(255,143,143,.12);
--idle:#A9BCCD;--idlebg:rgba(145,172,194,.14);--glow:0 0 0 1px rgba(54,197,240,.35),0 8px 28px rgba(54,197,240,.12);
--shadow:0 10px 30px rgba(0,0,0,.28);--r:14px;--ease:cubic-bezier(.2,.7,.2,1)}
*{box-sizing:border-box}[hidden]{display:none!important}
html{-webkit-text-size-adjust:100%;background:var(--bg2)}
body{margin:0;min-height:100vh;color:var(--ink);
font:14px/1.6 "Segoe UI","Microsoft YaHei UI","Microsoft YaHei","PingFang SC",system-ui,sans-serif;
background:
radial-gradient(900px 420px at 12% -8%,rgba(54,197,240,.13),transparent 70%),
radial-gradient(700px 380px at 92% 4%,rgba(101,226,223,.08),transparent 70%),
linear-gradient(rgba(54,197,240,.035) 1px,transparent 1px) 0 0/32px 32px,
linear-gradient(90deg,rgba(54,197,240,.035) 1px,transparent 1px) 0 0/32px 32px,
linear-gradient(180deg,var(--bg) 0%,var(--bg2) 100%);background-attachment:fixed}
main{max-width:1100px;margin:0 auto;padding:40px 24px 48px}
:focus-visible{outline:2px solid var(--blue);outline-offset:2px}
h1{display:flex;align-items:center;gap:14px;margin:0 0 28px;font-size:24px;font-weight:600;letter-spacing:.3px}
h1 .logo{flex:none;width:42px;height:42px;border-radius:12px;display:grid;place-items:center;
background:linear-gradient(145deg,rgba(54,197,240,.18),rgba(101,226,223,.06));border:1px solid rgba(54,197,240,.35);
box-shadow:0 0 22px rgba(54,197,240,.18)}
h1 .logo svg{width:26px;height:26px}
h1 .brand{font-weight:700;background:linear-gradient(90deg,var(--blue),var(--cyan));-webkit-background-clip:text;background-clip:text;color:transparent}
h1 .sep{color:var(--line-hi);font-weight:400}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:16px}
.stat{position:relative;display:flex;align-items:center;gap:16px;padding:20px 22px;border-radius:var(--r);
background:var(--card-a);border:1px solid var(--line);box-shadow:var(--shadow);
-webkit-backdrop-filter:blur(10px);backdrop-filter:blur(10px);transition:border-color .2s,box-shadow .2s}
.stat::before{content:"";position:absolute;inset:0 22px auto;height:1px;background:linear-gradient(90deg,transparent,rgba(54,197,240,.55),transparent)}
.stat:hover{border-color:var(--line-hi);box-shadow:var(--shadow),var(--glow)}
.stat .ic{flex:none;width:40px;height:40px;border-radius:10px;display:grid;place-items:center;color:var(--blue);
background:rgba(54,197,240,.1);border:1px solid rgba(54,197,240,.22)}
.stat .ic svg{width:20px;height:20px}
.stat span{display:block;font-size:13px;color:var(--mut)}
.stat b{display:block;font-size:32px;line-height:1.2;font-weight:600;font-variant-numeric:tabular-nums;letter-spacing:.5px}
.stat b small{font-size:13px;font-weight:400;color:var(--mut);margin-left:6px;letter-spacing:0}
.stat.hit .ic{color:var(--cyan);background:rgba(101,226,223,.1);border-color:rgba(101,226,223,.25)}
.stat.hit b{color:var(--cyan);text-shadow:0 0 18px rgba(101,226,223,.25)}
.state{margin:14px 0 0;font-size:12px;color:var(--faint);display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.tag{display:inline-block;font-size:12px;line-height:20px;padding:0 9px;border-radius:999px;white-space:nowrap;border:1px solid transparent}
.tag.warn{color:var(--warn);background:var(--warnbg);border-color:rgba(245,194,107,.28)}
.tag.stop{color:var(--stop);background:var(--stopbg);border-color:rgba(255,143,143,.28)}
.tag.idle{color:var(--idle);background:var(--idlebg);border-color:rgba(145,172,194,.25)}
.tools{display:flex;gap:10px;flex-wrap:wrap;align-items:center;justify-content:flex-end;margin:30px 0 12px;font-size:13px}
button,select,input{font:inherit;color:inherit}
.tools input,.tools select{height:34px;padding:0 12px;border:1px solid var(--line);border-radius:9px;font-size:13px;color:var(--ink);
background:rgba(20,35,56,.8);transition:border-color .15s,box-shadow .15s}
.tools input{width:240px}.tools input::placeholder{color:var(--faint)}
.tools select option{background:var(--card);color:var(--ink)}
.tools input:hover,.tools select:hover{border-color:var(--line-hi)}
.tools input:focus,.tools select:focus{outline:none;border-color:var(--blue);box-shadow:0 0 0 3px rgba(54,197,240,.2)}
.tools a{display:inline-flex;align-items:center;gap:6px;height:34px;padding:0 12px;border-radius:9px;color:var(--mut);
text-decoration:none;border:1px solid transparent;transition:color .15s,border-color .15s}
.tools a:hover{color:var(--blue);border-color:var(--line)}
.tools a svg,td a svg{width:13px;height:13px}
details.sku{border-radius:var(--r);margin:0 0 12px;overflow:hidden;background:var(--card-a);border:1px solid var(--line);
box-shadow:0 6px 18px rgba(0,0,0,.18);-webkit-backdrop-filter:blur(8px);backdrop-filter:blur(8px);
transition:border-color .2s,box-shadow .2s}
details.sku:hover{border-color:var(--line-hi)}
details.sku[open]{border-color:rgba(54,197,240,.6);box-shadow:0 0 0 1px rgba(54,197,240,.18),0 10px 30px rgba(54,197,240,.08)}
details.sku>summary{list-style:none;cursor:pointer;display:grid;grid-template-columns:minmax(120px,1.2fr) 1fr 1.3fr 84px 24px;
align-items:center;gap:12px;padding:16px 22px;user-select:none;border-radius:var(--r)}
details.sku>summary::-webkit-details-marker{display:none}
details.sku>summary:hover{background:rgba(54,197,240,.04)}
details.sku>summary:focus-visible{outline:2px solid var(--blue);outline-offset:-2px}
.code{font-size:16px;font-weight:600;letter-spacing:.6px;font-family:"Cascadia Mono","Consolas","Segoe UI",monospace}
details.sku[open] .code{color:var(--blue)}
.red,.cnt{color:var(--mut);white-space:nowrap}.red b,.cnt b{color:var(--ink);font-weight:600;font-variant-numeric:tabular-nums}
.cnt b{color:var(--cyan)}
.st{text-align:right}
.arrow{width:24px;height:24px;border-radius:7px;display:grid;place-items:center;color:var(--mut);font-size:10px;
border:1px solid var(--line);transition:color .2s,border-color .2s}
.arrow::before{content:"▼"}details.sku[open] .arrow::before{content:"▲"}
details.sku:hover .arrow{color:var(--blue);border-color:var(--line-hi)}
details.sku[open] .arrow{color:var(--blue);border-color:rgba(54,197,240,.5)}
.body{border-top:1px solid var(--line)}
details.sku[open] .body{animation:pr-in .22s var(--ease)}
@keyframes pr-in{from{opacity:0;transform:translateY(-4px)}to{opacity:1;transform:none}}
@supports (interpolate-size:allow-keywords){
details.sku{interpolate-size:allow-keywords}
details.sku::details-content{block-size:0;overflow:hidden;transition:block-size .22s var(--ease),content-visibility .22s allow-discrete}
details.sku[open]::details-content{block-size:auto}}
.none{margin:0;padding:16px 22px;color:var(--mut)}
table.list{border-collapse:collapse;width:100%;table-layout:fixed}
table.list th,table.list td{padding:11px 12px;border-bottom:1px solid rgba(41,66,90,.7);text-align:left;vertical-align:middle}
table.list tr:last-child td{border-bottom:0}
table.list th{font-size:12px;font-weight:600;color:var(--mut);background:var(--head);white-space:nowrap;letter-spacing:.3px}
table.list th small{font-weight:400;color:var(--faint)}
table.list th:first-child,table.list td:first-child{padding-left:22px}
table.list th:last-child,table.list td:last-child{padding-right:22px}
table.list tbody tr{transition:background-color .15s}
table.list tbody tr:hover{background:rgba(54,197,240,.06)}
col.c-t{width:auto}col.c-r{width:96px}col.c-p{width:132px}col.c-d{width:96px}col.c-s{width:200px}col.c-a{width:108px}
.ttl{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-weight:500;color:var(--ink)}
.n{text-align:right!important;white-space:nowrap;font-variant-numeric:tabular-nums}
td.n{color:var(--mut)}
.price{color:var(--price);font-weight:700;font-size:15px}
.diff{display:inline-block;color:var(--save);background:rgba(101,226,223,.1);border-radius:6px;padding:0 7px}
.shop{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#B5C8D8}
td a{display:inline-flex;align-items:center;gap:5px;color:var(--blue);text-decoration:none;white-space:nowrap;font-size:13px;
padding:3px 2px;border-bottom:1px solid transparent;transition:color .15s,border-color .15s}
td a:hover{color:var(--cyan);border-bottom-color:rgba(101,226,223,.5)}
#empty{text-align:center;color:var(--mut);padding:24px 0}
details.batch{margin-top:28px;font-size:13px;color:var(--mut)}
details.batch>summary{cursor:pointer;width:max-content;padding:4px 2px;border-radius:6px}
details.batch>summary:hover{color:var(--blue)}
.det{padding:12px 0 0}
.det dl{display:grid;grid-template-columns:max-content 1fr;gap:4px 16px;margin:0 0 14px}
.det dt{color:var(--mut)}.det dd{margin:0;color:var(--ink);overflow-wrap:anywhere}
.det .tbl{overflow-x:auto;border:1px solid var(--line);border-radius:10px;background:var(--card-a);margin-bottom:12px}
.det table{border-collapse:collapse;width:100%;min-width:760px;font-size:12px;color:var(--ink)}
.det th,.det td{padding:8px 10px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
.det th{background:var(--head);white-space:nowrap;font-weight:600;color:var(--mut)}
.tag.flag{margin-top:4px}
footer{margin-top:32px;padding-top:18px;border-top:1px solid rgba(41,66,90,.6);text-align:center;font-size:12px;color:var(--faint)}
@media (max-width:720px){
main{padding:24px 16px 34px}h1{font-size:18px;gap:10px;margin-bottom:20px}h1 .logo{width:36px;height:36px}
.stats{gap:8px}.stat{display:block;padding:12px}.stat .ic{display:none}.stat span{font-size:12px}.stat b{font-size:22px}
.stat b small{display:none}
.tools{justify-content:flex-start}.tools input{flex:1 1 100%;width:auto;min-width:0}.tools select{flex:1}
details.sku>summary{grid-template-columns:1fr auto 24px;gap:4px 10px;padding:13px 16px}
details.sku>summary .code{grid-column:1}details.sku>summary .cnt{grid-column:2;grid-row:1}
details.sku>summary .arrow{grid-column:3;grid-row:1}details.sku>summary .red{grid-column:1;grid-row:2;font-size:13px}
details.sku>summary .st{grid-column:2/4;grid-row:2;text-align:right}
table.list,table.list tbody,table.list tr,table.list td{display:block;width:100%}
table.list colgroup,table.list thead{display:none}
table.list tr{padding:12px 16px;border-bottom:1px solid rgba(41,66,90,.7)}table.list tr:last-child{border-bottom:0}
table.list td{border:0;padding:2px 0!important;text-align:left!important}
table.list td[data-k]{display:flex;justify-content:space-between;gap:12px}
table.list td[data-k]::before{content:attr(data-k);color:var(--faint);font-size:12px}
.ttl{white-space:normal}td.act{padding-top:8px!important}
.none{padding:12px 16px}}
@media (prefers-reduced-motion:reduce){*,*::before,*::after,details.sku::details-content{animation:none!important;transition:none!important}}
@media print{:root{color-scheme:light}html,body{background:#fff!important;color:#111}
.tools{display:none}.arrow{display:none}.stat,details.sku{background:#fff;box-shadow:none;border-color:#ccc;backdrop-filter:none}
.stat b,.stat.hit b,.cnt b,.code,.price{color:#111;text-shadow:none}h1 .brand{color:#111;background:none}
table.list th,.det th{background:#f2f2f2;color:#333}td.n,.shop,.red,.stat span{color:#333}.diff{color:#0a6;background:none}
details.sku::details-content{block-size:auto}}
"""

JS = """
(function(){
  var $ = function(id){ return document.getElementById(id); };
  var cards = Array.prototype.slice.call(document.querySelectorAll('details.sku'));
  var q = $('f-q'), sort = $('f-sort'), saved = null;
  function num(r, k){ return Number(r.getAttribute('data-' + k)); }
  function cmp(a, b){
    var v = sort.value, d = 0;
    if (v === 'price-asc') d = num(a, 'price') - num(b, 'price');
    if (v === 'price-desc') d = num(b, 'price') - num(a, 'price');
    if (v === 'far') d = num(b, 'below') - num(a, 'below');
    return d || num(a, 'ord') - num(b, 'ord');
  }
  function render(){
    var words = q.value.trim().toLowerCase().split(/\\s+/).filter(Boolean), shown = 0;
    if (words.length && !saved) saved = cards.map(function(c){ return c.open; });
    cards.forEach(function(card, idx){
      var tb = card.querySelector('tbody'), code = card.getAttribute('data-sku').toLowerCase();
      var rows = tb ? Array.prototype.slice.call(tb.querySelectorAll('tr[data-cand]')) : [];
      var codeHit = words.length > 0 && words.every(function(w){ return code.indexOf(w) >= 0; }), n = 0;
      rows.sort(cmp).forEach(function(r){
        var t = r.querySelector('.ttl').textContent.toLowerCase();
        var show = codeHit || words.every(function(w){ return t.indexOf(w) >= 0; });
        r.hidden = !show; if (show) n++;
        tb.appendChild(r);
      });
      var vis = !words.length || codeHit || n > 0;
      card.hidden = !vis; if (vis) shown++;
      card.querySelector('.cnt b').textContent = n;
      if (words.length && vis && n > 0 && !codeHit) card.open = true;
      if (!words.length && saved) card.open = saved[idx];
    });
    if (!words.length) saved = null;
    $('empty').hidden = shown > 0;
  }
  sort.addEventListener('change', render);
  q.addEventListener('input', render);
  $('tools').hidden = false;
  render();
})();
"""


_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
ICON_LOGO = ('<svg viewBox="0 0 32 32" fill="none" aria-hidden="true"><defs><linearGradient id="prg" x1="0" y1="0" x2="1" y2="1">'
             '<stop offset="0" stop-color="#36C5F0"/><stop offset="1" stop-color="#65E2DF"/></linearGradient></defs>'
             '<circle cx="16" cy="16" r="12" stroke="url(#prg)" stroke-width="1.6" opacity=".9"/>'
             '<circle cx="16" cy="16" r="7.5" stroke="url(#prg)" stroke-width="1.3" opacity=".55"/>'
             '<circle cx="16" cy="16" r="3" stroke="url(#prg)" stroke-width="1.2" opacity=".4"/>'
             '<path d="M16 16 L25.5 8.8" stroke="url(#prg)" stroke-width="1.8" stroke-linecap="round"/>'
             '<path d="M16 4 A12 12 0 0 1 25.5 8.8 L16 16 Z" fill="url(#prg)" opacity=".22"/>'
             '<circle cx="21.5" cy="12.4" r="1.6" fill="#65E2DF"/></svg>')
ICON_SKU = _SVG + '<path d="M21 8 12 3 3 8v8l9 5 9-5z"/><path d="m3 8 9 5 9-5M12 13v8"/></svg>'
ICON_LINK = _SVG + '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/></svg>'
ICON_HIT = _SVG + '<path d="M3 7h5l3 6 4-8 3 6h3"/><path d="M3 19h18"/></svg>'
ICON_EXT = _SVG + '<path d="M14 4h6v6M20 4l-9 9"/><path d="M19 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h5"/></svg>'
ICON_DL = _SVG + '<path d="M12 4v11m-5-5 5 5 5-5"/><path d="M4 20h16"/></svg>'

def short_status(i: dict[str, Any]) -> tuple[str, str]:
    """Small badge for an SKU that is not fully searched; complete SKUs get none."""
    if i["complete"]:
        return "", ""
    if i["status"] == p5p.ST_PENDING and not i["deferred"]:
        return "未查询", "idle"
    if i["status"] == p5p.ST_PARTIAL:
        return "部分采集", "warn"
    return "已暂停", "stop"


def render_html(ck: dict[str, Any], infos: list[dict[str, Any]], band: list[dict[str, Any]], tinfo: dict[str, Any],
                excel_name: str, banner: str | None) -> str:
    e_ = lambda x: html.escape("" if x is None else str(x))  # noqa: E731 — quote=True
    state, _cls = task_state(ck)
    paused = bool(ck.get("interrupted") or ck.get("stop_reason"))
    entries = {e["sku"]: e for e in ck["skus"]}
    order = {id(c): n for n, c in enumerate(band)}
    missing = [i for i in infos if not i["complete"]]
    links = sum(i["products"] for i in infos)  # valid, de-duplicated product ids per SKU (same as summary products_total)

    # ---- three stats + one short state line
    stats = (f'<div class="stat"><i class="ic">{ICON_SKU}</i><div><span>本次查询 SKU</span><b>{len(infos)}<small>个</small></b></div></div>'
             f'<div class="stat"><i class="ic">{ICON_LINK}</i><div><span>查询商品链接</span><b>{links}<small>条</small></b></div></div>'
             f'<div class="stat hit"><i class="ic">{ICON_HIT}</i><div><span>破价候选</span><b>{len(band)}<small>条</small></b></div></div>')
    st_bits = []
    if missing:
        st_bits.append(f'<span class="tag warn">部分采集</span><span>{len(missing)} 个 SKU 未查完</span>')
    ctx = [(banner or "").rstrip("。"), state if paused else "", f"最后采集 {last_collected(ck)}"]
    st_bits.append(f'<span>{e_(" · ".join(x for x in ctx if x))}</span>')
    state_html = f'<p class="state">{"".join(st_bits)}</p>'

    # ---- folded SKU groups
    cards = []
    for i in infos:
        cs = [c for c in band if c["sku"] == i["sku"]]
        label, cls = short_status(i)
        tag = f'<span class="st"><span class="tag {cls}">{e_(label)}</span></span>' if label else '<span class="st"></span>'
        trs = []
        for c in cs:
            url = item_url(c)
            diff = c["red_line"] - c["screen_min"]
            link = (f'<a href="{url}" target="_blank" rel="noopener noreferrer">查看商品{ICON_EXT}</a>' if url else "无有效链接")
            trs.append(
                f'<tr data-cand="1" data-sku="{e_(c["sku"])}" data-ord="{order[id(c)]}" '
                f'data-price="{money(c["screen_min"])}" data-below="{money(diff)}">'
                f'<td><span class="ttl" title="{e_(c["title"])}">{e_(c["title"])}</span>'
                + (f'<span class="tag warn flag">{e_(pack_tag(c))}</span>' if pack_tag(c) else "") + '</td>'
                f'<td class="n" data-k="红线价">¥{money(c["red_line"])}</td>'
                f'<td class="n" data-k="实际价格（搜索卡片价）"><span class="price">¥{money(c["screen_min"])}</span></td>'
                f'<td class="n" data-k="低于红线"><span class="diff">¥{money(diff)}</span></td>'
                f'<td class="shop" data-k="店铺" title="{e_(c["shop"])}">{e_(c["shop"]) or "店铺未采到"}</td>'
                f'<td class="act">{link}</td></tr>')
        if cs:
            body = ('<table class="list"><colgroup><col class="c-t"><col class="c-r"><col class="c-p"><col class="c-d">'
                    '<col class="c-s"><col class="c-a"></colgroup><thead><tr><th>商品标题</th><th class="n">红线价</th>'
                    '<th class="n">实际价格<small>（搜索卡片价）</small></th><th class="n">低于红线</th><th>店铺</th><th>操作</th>'
                    f'</tr></thead><tbody>{"".join(trs)}</tbody></table>')
        elif i["status"] == p5p.ST_PENDING and not i["deferred"]:
            body = '<p class="none">尚未查询，结果待采集。</p>'
        elif i["complete"]:
            body = '<p class="none">暂无符合条件的破价候选。</p>'
        elif not i["products"]:
            body = '<p class="none">尚未采到商品，结果待重新查询。</p>'
        else:
            body = '<p class="none">已采部分暂无符合条件的破价候选。</p>'
        cards.append(
            f'<details class="sku" data-sku="{e_(i["sku"])}"><summary>'
            f'<span class="code">{e_(i["sku"])}</span>'
            f'<span class="red">红线 <b>¥{money(i["red"])}</b></span>'
            f'<span class="cnt">破价候选 <b>{len(cs)}</b> 条</span>{tag}'
            f'<span class="arrow" aria-hidden="true"></span></summary>'
            f'<div class="body">{body}</div></details>')

    # ---- folded batch details (bottom): everything technical lives here
    why = stop_text("中断" if ck.get("interrupted") else ck.get("stop_reason")) if paused else ""
    binfo = [("Excel", excel_name), ("任务状态", state), ("最后采集时间", last_collected(ck)),
             ("程序版本", f"PriceRadar {runtime_version()}（SKU 匹配规则 {sx.RULES_VERSION}）"),
             ("筛选规则", "max(0, 红线 − 20) ≤ 搜索卡片价格 < 红线（含下界、不含红线价）"),
             ("商品链接口径", "各 SKU 已采集的有效京东商品 ID 去重计数，同一商品在同一 SKU 下只计 1 次，不同 SKU 分别计；"
                         "不含无商品 ID 的广告位"),
             ("破价候选口径", "搜索卡片价格落在上述区间内、且标题含独立完整目标型号（SKU 精确匹配）、包装规格可比的记录数；"
                         "只表示价格符合筛选条件，不等于已确认破价"),
             ("SKU 匹配口径", f"{sx.RULES_VERSION}：型号不一致或明确为其他商品的不展示；型号或规格有歧义的列入"
                           f"「{SHEET_REVIEW}」（Excel 工作表与 batch_review_required.csv），不计入破价候选；"
                           "标题写明其他包装规格的不与整箱红线比较。"),
             ("说明", NOTICE)]
    if paused:
        how = ("本报告为历史或离线数据，不能从这里恢复采集。" if banner
               else "处理完成后，在 WorkBuddy 输入「恢复本次价格巡检」。")
        binfo.insert(2, ("暂停原因", f"{why} {how}"))
    remaining, excluded = tinfo.get("remaining") or [], tinfo.get("excluded") or []
    if remaining:
        binfo.append(("待后续批次", "、".join(remaining) + "；在 WorkBuddy 输入「继续下一批」处理。"))
    bdl = "".join(f"<dt>{e_(k)}</dt><dd>{e_(v)}</dd>" for k, v in binfo)
    srows = []
    for i in infos:
        e = entries[i["sku"]]
        if e.get("deferred"):
            reason = (e["deferred"] or {}).get("reason") or "已按要求搁置"
        elif i["complete"] or i["status"] == p5p.ST_PENDING:
            reason = ""
        else:
            reason = stop_text(e.get("stop_reason")) if e["status"] == p5p.ST_STOPPED else "只采集了部分页面，已停止"
        srows.append(f"<tr><td>{e_(i['sku'])}</td><td>{e_(i['name'])}</td><td>{e_(i['label'].lstrip('✓!×○Ⅱ '))}</td>"
                     f"<td>{e_(i['pages'])}</td><td>{i['products']}</td><td>{i['band']}</td><td>{i['review']}</td><td>{i['below_band']}</td>"
                     f"<td>¥{money(i['lower'])} ≤ 价格 &lt; ¥{money(i['upper'])}</td><td>{e_(i['note'])}</td>"
                     f"<td>{e_(reason) or '—'}</td></tr>")
    stable = ('<div class="tbl"><table><thead><tr><th>SKU</th><th>商品名称</th><th>覆盖</th><th>采集页数</th><th>商品链接</th>'
              '<th>破价候选</th><th>待人工确认</th><th>低于区间未展示</th><th>展示区间</th><th>说明</th><th>暂停原因</th></tr></thead>'
              f'<tbody>{"".join(srows)}</tbody></table></div>')
    legend = "；".join(p5p.TIER_ZH[t] for t in p5p.TIER_ORDER)
    stable += f"<p>推荐核验顺序按审核优先级排列：{e_(legend)}。优先级只用于排序；完整字段见 Excel。</p>"
    if excluded:
        tr = "".join(f"<tr><td>{e_(x.get('source_row'))}</td><td>{e_(x.get('sku_cell'))}</td>"
                     f"<td>{e_(x.get('red_line_raw'))}</td><td>{e_(x.get('decision_zh'))}</td></tr>" for x in excluded)
        stable += (f"<p>表中未参与价格筛选的条目（{len(excluded)}）</p><div class=\"tbl\"><table>"
                   f"<thead><tr><th>表格行</th><th>SKU</th><th>红线原文</th><th>原因</th></tr></thead><tbody>{tr}</tbody></table></div>")

    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:">
<meta name="referrer" content="no-referrer">
<title>{e_(PAGE_TITLE)}</title><style>{CSS}</style></head>
<body><main>
<h1><span class="logo">{ICON_LOGO}</span><span><span class="brand">PriceRadar</span> <span class="sep">·</span> 京东价格监控看板</span></h1>
<section class="stats" aria-label="本次汇总">{stats}</section>
{state_html}
<div id="tools" class="tools" hidden>
<input id="f-q" type="search" placeholder="搜索 SKU 或商品名称" aria-label="搜索 SKU 或商品名称">
<select id="f-sort" aria-label="排序"><option value="tier">推荐核验顺序</option>
<option value="price-asc">价格从低到高</option><option value="price-desc">价格从高到低</option>
<option value="far">低于红线最多</option></select>
<a href="batch_report.xlsx" download title="同目录下的 batch_report.xlsx">{ICON_DL}导出 Excel</a>
</div>
{"".join(cards)}
<p id="empty" hidden>没有符合搜索条件的 SKU 或商品。</p>
<details class="batch"><summary>查看批次详情</summary><div class="det"><dl>{bdl}</dl>{stable}</div></details>
<footer>{e_(FOOT_NOTE)}</footer>
</main><script>{JS}</script></body></html>
"""


# ---------------------------------------------------------------- writer


def write_band_reports(batch_dir: Path, ck: dict[str, Any], tinfo: dict[str, Any], out_dir: Path, *,
                       excel_name: str, banner: str | None = None) -> dict[str, Any]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=False)  # never overwrite an earlier report
    wide = load_wide(Path(batch_dir), ck)
    apply_sku_match(wide, tinfo)
    band = select_band(wide)
    review = select_review(wide)
    infos = sku_infos(ck, tinfo, wide)
    units = {i["sku"]: i["unit"] for i in infos}
    rows = [cand_row(c, units[c["sku"]]) for c in band]
    review_rows = [cand_row(c, units[c["sku"]]) for c in review]
    state, _cls = task_state(ck)
    paths = {"html": out_dir / "batch_report.html", "xlsx": out_dir / "batch_report.xlsx", "csv": out_dir / "batch_candidates.csv",
             "summary": out_dir / "batch_summary.json", "evidence": out_dir / "evidence_all_candidates.json",
             "review_csv": out_dir / "batch_review_required.csv"}

    write_csv(paths["csv"], rows)
    write_csv(paths["review_csv"], review_rows)
    write_xlsx(paths["xlsx"], rows, infos, [
        ("报告说明", NOTICE), ("Excel", excel_name), ("任务状态", state), ("最后采集时间", last_collected(ck)),
        ("筛选规则", f"{RULES_VERSION}：max(0, 红线-20) ≤ 搜索卡片价格 < 红线"),
        ("SKU 匹配", f"{sx.RULES_VERSION}：只有精确匹配完整目标型号且包装可比的进入「{SHEET_CANDS}」；"
                     f"有歧义的在「{SHEET_REVIEW}」，需人工确认"),
        ("完整候选", "未展示的候选（含匹配分层与理由）保留在 evidence_all_candidates.json")] + ([("备注", banner)] if banner else []),
        review_rows)
    doc = render_html(ck, infos, band, tinfo, excel_name, banner)
    paths["html"].write_text(doc, encoding="utf-8")
    p5p.write_json(paths["evidence"], wide)
    full_audit = write_full_audit(Path(batch_dir), ck, tinfo, out_dir)

    with paths["csv"].open(encoding="utf-8-sig", newline="") as fh:
        csv_n = sum(1 for _ in csv.reader(fh)) - 1
    wb = load_workbook(paths["xlsx"], read_only=True)
    xlsx_n = sum(1 for r in wb[SHEET_CANDS].iter_rows(min_row=2, values_only=True) if any(v is not None for v in r))
    xlsx_r = sum(1 for r in wb[SHEET_REVIEW].iter_rows(min_row=2, values_only=True) if any(v is not None for v in r)) \
        if SHEET_REVIEW in wb.sheetnames else -1
    wb.close()
    with paths["review_csv"].open(encoding="utf-8-sig", newline="") as fh:
        csv_r = sum(1 for _ in csv.reader(fh)) - 1
    html_n = doc.count(' data-cand="1"')
    cons = {"band": len(band), "html": html_n, "xlsx": xlsx_n, "csv": csv_n, "review": len(review),
            "review_xlsx": xlsx_r, "review_csv": csv_r,
            "consistent": len(band) == html_n == xlsx_n == csv_n and len(review) == xlsx_r == csv_r}
    summary = {
        "batch_id": ck.get("batch_id"), "mode": ck.get("mode"), "band_rule": RULES_VERSION, "band_width": str(BAND_WIDTH),
        "excel_name": excel_name, "excel_sha256": tinfo.get("afh_sha256"), "notice": NOTICE,
        "generated_at_utc": p5p.now_stamp(), "task_state": state, "stop_reason": ck.get("stop_reason"),
        "paused_message": stop_text(ck.get("stop_reason")) if ck.get("stop_reason") else None,
        "last_collected": last_collected(ck),
        "sku_total": len(infos), "sku_complete": sum(i["complete"] for i in infos),
        "not_fully_covered": [i["sku"] for i in infos if not i["complete"]],
        "products_total": sum(i["products"] for i in infos),
        "runtime_version": runtime_version(), "sku_match_all": full_audit,
        "candidates_band": len(band), "candidates_wide": len(wide), "sku_match_rules": sx.RULES_VERSION,
        "review_required_band": len(review),
        "band_by_match": dict(Counter(c.get("match_class") for c in wide if c["in_band"])),
        "band_exact_not_comparable": sum(1 for c in wide if c["in_band"] and c.get("match_class") == sx.EXACT
                                         and not c.get("price_comparable")),
        "tier_counts": dict(Counter(c["tier"] for c in band)),
        "skus": [{k: i[k] for k in ("sku", "red", "lower", "upper", "status", "label", "pages", "products", "band", "wide", "below_band",
                                    "review", "band_not_exact", "note")}
                 for i in infos],
        "remaining_skus": tinfo.get("remaining") or [],
        "output_consistency": cons, "paths": {k: str(v) for k, v in paths.items()},
    }
    p5p.write_json(paths["summary"], summary)
    if not cons["consistent"]:
        raise RuntimeError(f"HTML / Excel / CSV 候选数量不一致：{cons}")
    return summary


# ---------------------------------------------------------------- self-check


def run_self_checks() -> int:
    fails: list[str] = []
    ok = lambda c, m: fails.append(m) if not c else None  # noqa: E731
    D = Decimal
    for price, want in (("80", True), ("85", True), ("99", True), ("99.99", True), ("79.99", False), ("72.8", False),
                        ("100", False), ("100.01", False)):
        ok(in_band(D(price), D(100)) is want, f"red 100: {price}")
    for sku, price, red in (("B913A1S", "79", "89"), ("B913A", "125", "127"), ("E706A", "98.8", "112"), ("B702A", "102.9", "103")):
        ok(in_band(D(price), D(red)), f"known candidate {sku} {price}")
    ok(band_bounds(D("15"))[0] == 0 and in_band(D(0), D("15")) and not in_band(D(15), D("15")), "lower bound clamps to 0")
    ok(band_bounds(D("97.90"))[0] == D("77.90") and in_band(D("77.9"), D("97.90")), "decimal boundary")
    ok(not in_band(None, D(100)), "unknown price never shown")
    for bad in ((1.0, D(100)), (D(1), 100.0)):
        try:
            in_band(*bad)
            fails.append(f"float accepted {bad}")
        except ValueError:
            pass

    def cand(sku: str, red: str, sid: str, price: str, title: str = "合成商品") -> dict[str, Any]:
        title = title if title.startswith(("!", "?")) else f"{sku} {title}"  # sku-exact-v1: board needs the full model
        title = title.lstrip("!")
        return {"sku": sku, "red_line": red, "data_sku": sid, "title": title, "all_titles": [title], "shop": "=合成店",
                "main_price": price, "gray_price": None, "labels": "", "screen_min": price, "screen_min_from": "main",
                "below_by": str(D(red) - D(price)), "bucket": "x", "model_judgement": "合成", "pack_hint": p5p.HINT_UNKNOWN,
                "pack_hint_detail": "", "tier": "D", "pages": [1], "product_url": "javascript:alert(1)", "ad_any": False,
                "review_status": p5p.p5n.REVIEW_DEFAULT}

    with tempfile.TemporaryDirectory() as td:
        bd = Path(td) / "batch"
        for sku, rows in (("AA101", [cand("AA101", "100", "10001", "90", "<script>alert(1)</script>\" 合成"),
                                   cand("AA101", "100", "10002", "79.99"),
                                   cand("AA101", "100", "10003", "88", "!AA101/AA102 合成 两个型号"),
                                   cand("AA101", "100", "10004", "87", "!合成 没有型号")]),
                          ("BB202", [cand("BB202", "50", "20001", "30"), cand("BB202", "50", "x'bad", "49.99", "=HYPERLINK(1)")])):
            (bd / "skus" / sku).mkdir(parents=True)
            (bd / "skus" / sku / "batch_candidates_sku.json").write_text(json.dumps(rows), encoding="utf-8")
        (bd / "skus" / "BB202" / "batch_candidates_sku.attempt1.json").write_text(
            json.dumps([cand("BB202", "50", "20009", "45")]), encoding="utf-8")
        ck = {"batch_id": "s", "mode": "offline", "stop_reason": "BB202: 访问限制：SEARCH_RESTRICTED", "skus": [
            {"sku": "AA101", "status": p5p.ST_COMPLETE, "red_line": "100"},
            {"sku": "BB202", "status": p5p.ST_STOPPED, "red_line": "50"}]}
        s = write_band_reports(bd, ck, {"targets": []}, Path(td) / "r", excel_name="<合成>.xlsx")
        doc = Path(s["paths"]["html"]).read_text(encoding="utf-8")
        ok(s["candidates_band"] == 3 and s["candidates_wide"] == 6,
           f"per-SKU band, only the Active Run's candidates (archived attempt file not mixed in) {s['candidates_band']}")
        ok((bd / "skus" / "BB202" / "batch_candidates_sku.attempt1.json").exists() and "20009" not in doc,
           "archived attempt candidates kept on disk, not shown")
        ok(s["review_required_band"] == 1 and s["band_by_match"].get(sx.NOT_MATCH) == 1 and s["output_consistency"]["consistent"]
           and "AA101/AA102" not in doc and "没有型号" not in doc, f"sku-exact: review/not-match kept off the board {s['band_by_match']}")
        with Path(s["paths"]["review_csv"]).open(encoding="utf-8-sig") as fh:
            ok("AA101/AA102" in fh.read(), "review row saved separately")
        ok(s["not_fully_covered"] == ["BB202"] and "1 个 SKU 未查完" in doc and "已暂停" in doc, "stage report marks coverage")
        ok("没有破价" not in doc and doc.count("<details") == 3 and "<details open" not in doc, "details folded, no no-break claim")
        ok(doc.count("<details class=\"sku\"") == 2 and "PriceRadar · 京东价格监控看板</title>" in doc and FOOT_NOTE in doc, "v4.2 layout")
        _w = load_wide(bd, ck)
        apply_sku_match(_w, {"targets": []})
        bs = select_band(_w)
        pairs = re.findall(r'data-ord="(\d+)" data-price="[0-9.]+" data-below="([0-9.]+)"', doc)
        ok(len(pairs) == len(bs) and all(D(b_) == bs[int(o_)]["below_by"] for o_, b_ in pairs), "diff = red - card price")
        ok("<script>alert" not in doc and "javascript:" not in doc, "titles escaped, only item links")
        wb = load_workbook(s["paths"]["xlsx"])
        ok(not any(c.data_type == "f" for r in wb[SHEET_CANDS].iter_rows() for c in r), "no formulas in xlsx")
        wb.close()
        try:
            write_band_reports(bd, ck, {"targets": []}, Path(td) / "r", excel_name="x")
            fails.append("overwrote an existing report dir")
        except FileExistsError:
            pass
        ck["skus"][0]["red_line"] = "127"
        try:
            load_wide(bd, ck)
            fails.append("accepted another red line")
        except ValueError:
            pass
    print("=== P10 band report self-check ===")
    if fails:
        for f in fails:
            print(f"  - {f}")
        return 1
    print("OK")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="P10 20-yuan band report (offline, read-only on the source batch)")
    ap.add_argument("--batch-dir", type=Path)
    ap.add_argument("--out-dir", type=Path)
    ap.add_argument("--excel-name")
    ap.add_argument("--banner")
    ap.add_argument("--self-check", action="store_true")
    a = ap.parse_args(argv)
    if a.self_check:
        return run_self_checks()
    if not a.batch_dir or not a.out_dir:
        ap.error("需要 --batch-dir 和 --out-dir")
    ck = json.loads((a.batch_dir / "batch_checkpoint.json").read_text(encoding="utf-8"))
    tinfo = json.loads((a.batch_dir / "targets_snapshot.json").read_text(encoding="utf-8"))
    s = write_band_reports(a.batch_dir, ck, tinfo, a.out_dir,
                           excel_name=a.excel_name or Path(tinfo.get("afh_source") or "未知").name, banner=a.banner)
    print(json.dumps({k: s[k] for k in ("candidates_band", "candidates_wide", "tier_counts", "output_consistency", "paths")},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
