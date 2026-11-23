"""
P10: 20-yuan band layer + business report (HTML / xlsx / csv / summary).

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
    """All wide candidates, each checked against ITS OWN SKU red line."""
    out: list[dict[str, Any]] = []
    for e in ck["skus"]:
        d = batch_dir / "skus" / e["sku"]
        files = [(d / "batch_candidates_sku.json", False)]
        if e["status"] != p5p.ST_COMPLETE and d.is_dir():
            older = sorted(d.glob("batch_candidates_sku.attempt*.json"),
                           key=lambda p: int(re.sub(r"\D", "", p.name) or 0), reverse=True)
            files += [(p, True) for p in older]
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


def select_band(wide: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Default order: A/B/A2/C/D, then closest to the red line."""
    return sorted((c for c in wide if c["in_band"]),
                  key=lambda c: (p5p.TIER_ORDER[c["tier"]], c["below_by"], c["sku"], str(c["data_sku"])))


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
    """Unfinished SKU: the largest attempt, so a blocked retry does not hide what was already collected."""
    screens = [e.get("screen")]
    if e["status"] != p5p.ST_COMPLETE:
        screens += [a.get("screen") for a in e.get("attempts") or []]
    return max(int((s or {}).get("unique_products") or 0) for s in screens)


def stop_text(reason: Any) -> str:
    """Business wording for a stop; technical detail stays in summary / checkpoint."""
    s = str(reason or "")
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
        return {"cls": "ok", "label": "✓ 完整覆盖", "pages": pages, "note": note}
    if e.get("deferred"):
        return {"cls": "idle", "label": "Ⅱ 已搁置，未完整覆盖", "pages": pages, "note": "已按要求搁置，不代表没有低价商品"}
    if st == p5p.ST_PENDING:
        return {"cls": "idle", "label": "○ 未采集", "pages": pages, "note": "尚未搜索，不代表没有低价商品"}
    if st == p5p.ST_PARTIAL:
        return {"cls": "warn", "label": "! 未完整覆盖", "pages": pages, "note": "只覆盖部分页面，不代表没有其他低价商品"}
    return {"cls": "stop", "label": "× 已停止，未完整覆盖", "pages": pages, "note": "采集中途停止，不代表没有低价商品"}


def sku_infos(ck: dict[str, Any], tinfo: dict[str, Any], wide: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by = {t["business_sku"]: t for t in tinfo["targets"]}
    out = []
    for e in ck["skus"]:
        t = by.get(e["sku"], {})
        pkg = t.get("packaging") or {}
        red = Decimal(str(e["red_line"]))
        lower, upper = band_bounds(red)
        cs = [c for c in wide if c["sku"] == e["sku"]]
        n = sum(c["in_band"] for c in cs)
        bits = [f"{pkg['layers']}层" if pkg.get("layers") else "", pkg.get("spec") or "",
                f"中包 {pkg['mid']}" if pkg.get("mid") not in (None, "", "-") else "",
                f"箱规 {pkg['box']}" if pkg.get("box") else ""]
        out.append({
            "sku": e["sku"], "name": pkg.get("name") or "表中未填品名", "brand": t.get("expected_brand") or "",
            "brand_source": t.get("expected_brand_source") or ("已有配置" if t.get("expected_brand") else ""),
            "pack": " · ".join(b for b in bits if b), "unit": pkg.get("unit") or "单位未记录",
            "red": red, "lower": lower, "upper": upper, "status": e["status"], "complete": e["status"] == p5p.ST_COMPLETE,
            "products": products_seen(e), "band": n, "wide": len(cs),
            "below_band": len(cs) - n, "query": e.get("search_query") or "", **cover(e),
        })
    return out


# ---------------------------------------------------------------- tabular output

CAND_HEAD = ["审核优先级", "SKU", "商品标题", "京东店铺", "搜索卡片价格", "卡片主价", "卡片灰价", "红线价", "区间下界（含）",
             "比红线便宜", "计价单位", "价格标签", "型号匹配状态", "包装提示", "待核验标识", "来源搜索页", "商品ID", "京东商品链接",
             "是否广告", "来自上一次未完成采集", "人工审核状态"]
SKU_HEAD = ["SKU", "商品名称", "品牌", "品牌来源", "规格箱规", "计价单位", "红线价", "展示区间", "搜索词", "已采集页数",
            "已采商品", "区间候选", "低于区间未展示", "是否完整覆盖", "说明"]


def safe_cell(v: Any) -> Any:
    if v is None or isinstance(v, (int, Decimal)):
        return v
    return p5p.csv_guard(ILLEGAL_CHARACTERS_RE.sub("", str(v)))


def cand_row(c: dict[str, Any], unit: str) -> list[Any]:
    return [p5p.TIER_ZH[c["tier"]], c["sku"], c["title"], c["shop"], c["screen_min"], c["main_price"], c["gray_price"],
            c["red_line"], band_bounds(c["red_line"])[0], c["below_by"], unit, c["labels"], c["model_judgement"],
            f"{c['pack_hint']}：{c['pack_hint_detail']}", pack_flag(c), ",".join(str(p) for p in c["pages"] if p is not None),
            str(c["data_sku"]), item_url(c), "是" if c["ad_any"] else "", "是" if c["from_prior_attempt"] else "",
            c["review_status"]]


def write_csv(path: Path, rows: list[list[Any]]) -> None:
    with path.open("x", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(CAND_HEAD)
        for r in rows:
            w.writerow([f"{x:.2f}" if isinstance(x, Decimal) else safe_cell(x) for x in r])


def write_xlsx(path: Path, rows: list[list[Any]], infos: list[dict[str, Any]], meta: list[tuple[str, str]]) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_CANDS
    p5p._sheet(ws, CAND_HEAD, [[safe_cell(x) for x in r] for r in rows], link_cols=(18,),
               widths={1: 28, 3: 52, 4: 26, 14: 36, 15: 28, 18: 38})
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
        i["below_band"], i["label"], i["note"])] for i in infos], widths={2: 32, 5: 30, 8: 26, 10: 28, 14: 24, 15: 40})
    p5p._sheet(wb.create_sheet("报告说明"), ["项目", "内容"], [[k, safe_cell(v)] for k, v in meta], widths={1: 20, 2: 100})
    wb.save(path)


# ---------------------------------------------------------------- HTML

CSS = """
:root{--bg:#f5f6f8;--card:#fff;--ink:#17202a;--mut:#5d6875;--line:#dde2e8;--low:#b42318;--focus:#1f5fbf;
--ok:#17703f;--okbg:#e7f5ec;--warn:#8a5300;--warnbg:#fff3d6;--stop:#b42318;--stopbg:#fdeceb;--idle:#4d5763;--idlebg:#eceff2}
*{box-sizing:border-box}[hidden]{display:none!important}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.6 "Microsoft YaHei","Segoe UI",system-ui,sans-serif}
main{max-width:1500px;margin:0 auto;padding:24px 20px 56px}
h1{font-size:23px;margin:0}h2{font-size:17px;margin:30px 0 10px}
.mut,.sub{color:var(--mut)}.sub{font-size:12px}
.box{border:1px solid var(--line);border-radius:8px;background:var(--card);padding:11px 15px;margin-top:14px}
.notice{background:var(--warnbg);color:var(--warn);font-size:15px;font-weight:700}
.box.stop{background:var(--stopbg);color:var(--stop)}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin-top:14px}
.kpi{border:1px solid var(--line);border-radius:8px;background:var(--card);padding:10px 14px;overflow-wrap:anywhere}
.kpi span{display:block;font-size:12px;color:var(--mut)}.kpi b{font-size:22px;line-height:1.35}.kpi b.txt{font-size:15px}
.badge{display:inline-block;border-radius:4px;padding:1px 8px;font-size:12px;white-space:nowrap}
.badge.ok{color:var(--ok);background:var(--okbg)}.badge.warn{color:var(--warn);background:var(--warnbg)}
.badge.stop{color:var(--stop);background:var(--stopbg)}.badge.idle{color:var(--idle);background:var(--idlebg)}
.skus{display:grid;grid-template-columns:repeat(auto-fill,minmax(258px,1fr));gap:10px}
button,select,input{font:inherit;color:inherit}
.sku{display:flex;flex-direction:column;justify-content:flex-start;align-items:stretch;text-align:left;background:var(--card);border:1px solid var(--line);border-radius:8px;padding:11px 13px;cursor:pointer}
.sku[aria-pressed=true]{border-color:var(--focus);box-shadow:inset 0 0 0 1px var(--focus)}
.sku .top{display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap}.sku .top b{font-size:17px}
.sku .name{display:block;margin:3px 0 6px}
.sku .line{display:flex;justify-content:space-between;gap:10px;padding:2px 0}
.sku .line span:first-child{color:var(--mut);white-space:nowrap}.sku .line span:last-child{text-align:right}
.sku small{display:block;color:var(--mut);margin-top:5px}
.tools{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-bottom:10px}
.tools select,.tools input,.tools button{padding:6px 10px;border:1px solid var(--line);border-radius:6px;background:var(--card)}
.tools input{min-width:260px}
.wrap{overflow-x:auto;border:1px solid var(--line);border-radius:8px;background:var(--card)}
table{border-collapse:collapse;width:100%}table.main{min-width:1240px}
th,td{padding:9px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{background:var(--bg);white-space:nowrap;font-size:12px}
.num{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}
.low{color:var(--low);font-weight:700;font-size:17px}
.tier{font-weight:700;border:1px solid var(--line);border-radius:4px;padding:1px 7px}
.title{min-width:260px;max-width:430px;overflow-wrap:anywhere}
a{color:var(--focus);white-space:nowrap}details{margin-top:18px}summary{cursor:pointer;font-weight:700}
@media print{.tools{display:none}.wrap{overflow:visible}}
"""

JS = """
(function(){
  var $ = function(id){ return document.getElementById(id); };
  var body = $('rows'), rows = Array.prototype.slice.call(body.querySelectorAll('tr[data-cand]'));
  var cards = Array.prototype.slice.call(document.querySelectorAll('button.sku'));
  var sku = $('f-sku'), q = $('f-q'), sort = $('f-sort');
  function num(r, k){ return Number(r.getAttribute('data-' + k)); }
  function cmp(a, b){
    var v = sort.value, d = 0;
    if (v === 'price-asc') d = num(a, 'price') - num(b, 'price');
    if (v === 'price-desc') d = num(b, 'price') - num(a, 'price');
    if (v === 'near') d = num(a, 'below') - num(b, 'below');
    if (v === 'far') d = num(b, 'below') - num(a, 'below');
    return d || num(a, 'ord') - num(b, 'ord');
  }
  function render(){
    var words = q.value.trim().toLowerCase().split(/\\s+/).filter(Boolean), n = 0;
    rows.sort(cmp).forEach(function(r){
      var t = r.querySelector('.ttl').textContent.toLowerCase();
      var show = (!sku.value || r.getAttribute('data-sku') === sku.value) &&
                 words.every(function(w){ return t.indexOf(w) >= 0; });
      r.hidden = !show; if (show) n++;
      body.appendChild(r);
    });
    $('shown').textContent = n;
    $('empty').hidden = n > 0;
    cards.forEach(function(c){ c.setAttribute('aria-pressed', String(c.getAttribute('data-sku') === sku.value)); });
  }
  sku.addEventListener('change', render);
  sort.addEventListener('change', render);
  q.addEventListener('input', render);
  cards.forEach(function(c){ c.addEventListener('click', function(){
    var v = c.getAttribute('data-sku'); sku.value = sku.value === v ? '' : v; render();
  }); });
  $('f-all').addEventListener('click', function(){ sku.value = ''; q.value = ''; sort.value = 'tier'; render(); });
  $('tools').hidden = false; $('nojs').hidden = true;
  render();
})();
"""


def render_html(ck: dict[str, Any], infos: list[dict[str, Any]], band: list[dict[str, Any]], tinfo: dict[str, Any],
                excel_name: str, banner: str | None) -> str:
    e_ = lambda x: html.escape("" if x is None else str(x))  # noqa: E731 — quote=True
    state, state_cls = task_state(ck)
    by = {i["sku"]: i for i in infos}
    done = sum(i["complete"] for i in infos)

    kpis = [("本次上传的 Excel", e_(excel_name), "txt"), ("本批 SKU", len(infos), ""), ("已完成 SKU", f"{done} / {len(infos)}", ""),
            ("已采商品（各 SKU 去重后合计）", sum(i["products"] for i in infos), ""), ("区间内候选", len(band), ""),
            ("任务状态", f'<span class="badge {state_cls}">{e_(state)}</span>', "txt"),
            ("最后采集时间", e_(last_collected(ck)), "txt")]
    kpi_html = "".join(f'<div class="kpi"><span>{k}</span><b class="{cls}">{v}</b></div>' for k, v, cls in kpis)

    cards = []
    for i in infos:
        brand = f" · {i['brand']}" if i["brand"] else " · 品牌未填，未按品牌排除"
        cards.append(
            f'<button type="button" class="sku" data-sku="{e_(i["sku"])}" aria-pressed="false">'
            f'<span class="top"><b>{e_(i["sku"])}</b><span class="badge {i["cls"]}">{e_(i["label"])}</span></span>'
            f'<span class="name">{e_(i["name"])}{e_(brand)}</span>'
            f'<span class="line"><span>红线价</span><span><b>¥{money(i["red"])}</b> / {e_(i["unit"])}</span></span>'
            f'<span class="line"><span>展示区间</span><span>¥{money(i["lower"])} ≤ 价格 &lt; ¥{money(i["upper"])}</span></span>'
            f'<span class="line"><span>已采集页数</span><span>{e_(i["pages"])}</span></span>'
            f'<span class="line"><span>区间候选</span><span><b>{i["band"]}</b> 条</span></span>'
            f'<small>{e_(i["note"])}</small>'
            + (f'<small>{e_(i["pack"])}</small>' if i["pack"] else "")
            + (f'<small>另有 {i["below_band"]} 条低于区间，未展示，原始数据已保留</small>' if i["below_band"] else "")
            + "</button>")

    trs = []
    for n, c in enumerate(band):
        url = item_url(c)
        link = f'<a href="{url}" target="_blank" rel="noopener noreferrer">打开商品</a>' if url else "无有效链接"
        prices = []
        if c["main_price"] is not None and c["main_price"] != c["screen_min"]:
            prices.append(f"主价 ¥{money(c['main_price'])}")
        if c["gray_price"] is not None and c["gray_price"] != c["screen_min"]:
            prices.append(f"灰价 ¥{money(c['gray_price'])}")
        marks = [m for m, on in (("广告", c["ad_any"]), ("来自上一次未完成采集", c["from_prior_attempt"]),
                                 ("所在 SKU 未完整覆盖", not by[c["sku"]]["complete"])) if on]
        trs.append(
            f'<tr data-cand="1" data-sku="{e_(c["sku"])}" data-ord="{n}" data-price="{money(c["screen_min"])}" data-below="{money(c["below_by"])}">'
            f'<td><span class="tier" title="{e_(p5p.TIER_ZH[c["tier"]])}">{e_(c["tier"])}</span></td>'
            f'<td><b>{e_(c["sku"])}</b></td>'
            f'<td class="title"><span class="ttl">{e_(c["title"])}</span><div class="sub">{e_(" · ".join(marks))}</div></td>'
            f'<td>{e_(c["shop"]) or "店铺未采到"}</td>'
            f'<td class="num"><span class="low">¥{money(c["screen_min"])}</span><div class="sub">{e_(" · ".join(prices))}</div></td>'
            f'<td class="num">¥{money(c["red_line"])}</td><td class="num">¥{money(c["below_by"])}</td>'
            f'<td>{e_(c["labels"]) or "—"}</td><td>{e_(c["model_judgement"])}</td>'
            f'<td><span class="badge warn">{e_(pack_flag(c))}</span><div class="sub">{e_(c["pack_hint_detail"])}</div></td>'
            f'<td class="num">{e_(", ".join(str(p) for p in c["pages"] if p is not None))}</td><td>{link}</td></tr>')

    if not band:
        empty = ("已采范围内没有落在区间内的候选，不代表没有破价。" if done == len(infos)
                 else "目前没有区间内候选；仍有 SKU 尚未完整覆盖，不能据此判断没有低价商品。")
    else:
        empty = "没有符合当前筛选条件的候选。"

    stop_box = ""
    if ck.get("interrupted") or ck.get("stop_reason"):
        why = stop_text("中断" if ck.get("interrupted") else ck.get("stop_reason"))
        how = ("以上为当时的采集状态；本报告是历史或离线数据，不能从这里恢复采集。" if banner
               else "处理完成后，在 WorkBuddy 输入「恢复本次价格巡检」。")
        stop_box = f'<div class="box stop" role="status"><b>{e_(why)}</b> {how}</div>'
    missing = [i["sku"] for i in infos if not i["complete"]]
    missing_box = (f'<div class="box"><b>尚未完整覆盖：{e_("、".join(missing))}</b>。'
                   "本报告对这些 SKU 只是阶段性结果，不能理解为没有破价。</div>") if missing else ""
    banner_box = f'<div class="box"><b>{e_(banner)}</b></div>' if banner else ""

    extra = ""
    remaining, excluded = tinfo.get("remaining") or [], tinfo.get("excluded") or []
    if remaining:
        extra += (f"<details><summary>待后续批次处理的 SKU（{len(remaining)}）</summary>"
                  f'<p>{e_("、".join(remaining))}</p><p class="mut">在 WorkBuddy 输入「继续下一批」处理。</p></details>')
    if excluded:
        tr = "".join(f"<tr><td>{e_(x.get('source_row'))}</td><td>{e_(x.get('sku_cell'))}</td>"
                     f"<td>{e_(x.get('red_line_raw'))}</td><td>{e_(x.get('decision_zh'))}</td></tr>" for x in excluded)
        extra += (f"<details><summary>表中未参与价格筛选的条目（{len(excluded)}）</summary><div class=\"wrap\"><table>"
                  f"<thead><tr><th>表格行</th><th>SKU</th><th>红线原文</th><th>原因</th></tr></thead><tbody>{tr}</tbody></table></div></details>")

    options = "".join(f'<option value="{e_(i["sku"])}">{e_(i["sku"])}（{i["band"]}）</option>' for i in infos)
    legend = "；".join(e_(p5p.TIER_ZH[t]) for t in p5p.TIER_ORDER)
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:">
<meta name="referrer" content="no-referrer">
<title>京东价格巡检初筛报告</title><style>{CSS}</style></head>
<body><main>
<h1>京东价格巡检初筛报告</h1>
<div class="box notice">{e_(NOTICE)}</div>
{banner_box}{stop_box}{missing_box}
<div class="kpis">{kpi_html}</div>
<h2>按 SKU 查看</h2>
<div class="skus">{"".join(cards)}</div>
<h2>低价候选（待人工核验）</h2>
<div id="nojs" class="box">当前预览未运行交互脚本，以下为全部候选。需要筛选和排序时，请用 Chrome 或 Edge 打开本文件。</div>
<div id="tools" class="tools" hidden>
<button type="button" id="f-all">查看全部 SKU</button>
<select id="f-sku" aria-label="按 SKU 筛选"><option value="">全部 SKU（{len(band)}）</option>{options}</select>
<select id="f-sort" aria-label="排序"><option value="tier">默认：审核优先级，再按接近红线</option>
<option value="price-asc">价格从低到高</option><option value="price-desc">价格从高到低</option>
<option value="near">最接近红线</option><option value="far">比红线便宜最多</option></select>
<input id="f-q" type="search" placeholder="搜索商品标题" aria-label="搜索商品标题">
<span class="mut">显示 <b id="shown">{len(band)}</b> / {len(band)} 条</span>
</div>
<div class="wrap"><table class="main"><thead><tr><th>优先级</th><th>SKU</th><th>商品标题</th><th>京东店铺</th><th>搜索卡片价格</th>
<th>红线价</th><th>比红线便宜</th><th>价格标签</th><th>型号匹配状态</th><th>包装提示与核验</th><th>来源页</th><th>商品链接</th></tr></thead>
<tbody id="rows">{"".join(trs)}</tbody></table>
<p id="empty" class="mut" style="padding:0 12px" {"hidden" if band else ""}>{e_(empty)}</p></div>
<p class="sub">审核优先级只用于排序：{legend}。展示区间含下界、不含红线价。优先级和标题中的包装线索都不代表规格或破价已确认。</p>
{extra}
</main><script>{JS}</script></body></html>
"""


# ---------------------------------------------------------------- writer


def write_band_reports(batch_dir: Path, ck: dict[str, Any], tinfo: dict[str, Any], out_dir: Path, *,
                       excel_name: str, banner: str | None = None) -> dict[str, Any]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=False)  # never overwrite an earlier report
    wide = load_wide(Path(batch_dir), ck)
    band = select_band(wide)
    infos = sku_infos(ck, tinfo, wide)
    units = {i["sku"]: i["unit"] for i in infos}
    rows = [cand_row(c, units[c["sku"]]) for c in band]
    state, _cls = task_state(ck)
    paths = {"html": out_dir / "batch_report.html", "xlsx": out_dir / "batch_report.xlsx", "csv": out_dir / "batch_candidates.csv",
             "summary": out_dir / "batch_summary.json", "evidence": out_dir / "evidence_all_candidates.json"}

    write_csv(paths["csv"], rows)
    write_xlsx(paths["xlsx"], rows, infos, [
        ("报告说明", NOTICE), ("Excel", excel_name), ("任务状态", state), ("最后采集时间", last_collected(ck)),
        ("筛选规则", f"{RULES_VERSION}：max(0, 红线-20) ≤ 搜索卡片价格 < 红线"),
        ("完整候选", "未展示的候选保留在 evidence_all_candidates.json")] + ([("备注", banner)] if banner else []))
    doc = render_html(ck, infos, band, tinfo, excel_name, banner)
    paths["html"].write_text(doc, encoding="utf-8")
    p5p.write_json(paths["evidence"], wide)

    with paths["csv"].open(encoding="utf-8-sig", newline="") as fh:
        csv_n = sum(1 for _ in csv.reader(fh)) - 1
    wb = load_workbook(paths["xlsx"], read_only=True)
    xlsx_n = sum(1 for r in wb[SHEET_CANDS].iter_rows(min_row=2, values_only=True) if any(v is not None for v in r))
    wb.close()
    html_n = doc.count('<tr data-cand="1"')
    cons = {"band": len(band), "html": html_n, "xlsx": xlsx_n, "csv": csv_n,
            "consistent": len(band) == html_n == xlsx_n == csv_n}
    summary = {
        "batch_id": ck.get("batch_id"), "mode": ck.get("mode"), "band_rule": RULES_VERSION, "band_width": str(BAND_WIDTH),
        "excel_name": excel_name, "excel_sha256": tinfo.get("afh_sha256"), "notice": NOTICE,
        "generated_at_utc": p5p.now_stamp(), "task_state": state, "stop_reason": ck.get("stop_reason"),
        "paused_message": stop_text(ck.get("stop_reason")) if ck.get("stop_reason") else None,
        "last_collected": last_collected(ck),
        "sku_total": len(infos), "sku_complete": sum(i["complete"] for i in infos),
        "not_fully_covered": [i["sku"] for i in infos if not i["complete"]],
        "products_total": sum(i["products"] for i in infos),
        "candidates_band": len(band), "candidates_wide": len(wide),
        "tier_counts": dict(Counter(c["tier"] for c in band)),
        "skus": [{k: i[k] for k in ("sku", "red", "lower", "upper", "status", "label", "pages", "products", "band", "wide", "below_band")}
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
        return {"sku": sku, "red_line": red, "data_sku": sid, "title": title, "all_titles": [title], "shop": "=合成店",
                "main_price": price, "gray_price": None, "labels": "", "screen_min": price, "screen_min_from": "main",
                "below_by": str(D(red) - D(price)), "bucket": "x", "model_judgement": "合成", "pack_hint": p5p.HINT_UNKNOWN,
                "pack_hint_detail": "", "tier": "D", "pages": [1], "product_url": "javascript:alert(1)", "ad_any": False,
                "review_status": p5p.p5n.REVIEW_DEFAULT}

    with tempfile.TemporaryDirectory() as td:
        bd = Path(td) / "batch"
        for sku, rows in (("AA1", [cand("AA1", "100", "10001", "90", "<script>alert(1)</script>\" 合成"),
                                   cand("AA1", "100", "10002", "79.99")]),
                          ("BB2", [cand("BB2", "50", "20001", "30"), cand("BB2", "50", "x'bad", "49.99", "=HYPERLINK(1)")])):
            (bd / "skus" / sku).mkdir(parents=True)
            (bd / "skus" / sku / "batch_candidates_sku.json").write_text(json.dumps(rows), encoding="utf-8")
        (bd / "skus" / "BB2" / "batch_candidates_sku.attempt1.json").write_text(
            json.dumps([cand("BB2", "50", "20009", "45")]), encoding="utf-8")
        ck = {"batch_id": "s", "mode": "offline", "stop_reason": "BB2: 访问限制：SEARCH_RESTRICTED", "skus": [
            {"sku": "AA1", "status": p5p.ST_COMPLETE, "red_line": "100"},
            {"sku": "BB2", "status": p5p.ST_STOPPED, "red_line": "50"}]}
        s = write_band_reports(bd, ck, {"targets": []}, Path(td) / "r", excel_name="<合成>.xlsx")
        doc = Path(s["paths"]["html"]).read_text(encoding="utf-8")
        ok(s["candidates_band"] == 4 and s["candidates_wide"] == 5, f"per-SKU band + prior attempt kept {s['candidates_band']}")
        ok(s["not_fully_covered"] == ["BB2"] and "尚未完整覆盖：BB2" in doc and "已暂停" in doc, "stage report marks coverage")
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
