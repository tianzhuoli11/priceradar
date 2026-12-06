"""
P5-N: offline search-card low-price screen (no browser, no JD, no network).

Input : either a p5f collect-all run dir (--p5f-run; card_occurrences.json +
        no_sku_ad_tiles.json, BSK card-price-v1; older runs without prices are read
        as「价格未知」) or a card-probe cards.json (--cards) + optional no-ID ad tiles.
Target: one business SKU — expected model + its OWN red line, from either
        --batch-excel/--sku (AFH batch input, per-SKU red line) or explicit
        --expected-model/--red-line. There is NO default red line.

Rules (card-screen-v1):
- Strict full-model boundary match via priceradar_model_match (B913AX/B913AC/B913A1S ≠ B913A).
- Prices come ONLY from the card price nodes (main = span._price_*, gray = span._gray_*),
  strict "¥<number>" text. Labels such as「已补3.61元」「每166减33」are never prices.
- Screening amount = min(main, gray) per product: a loose card clue, price basis unverified.
- Low = amount strictly below red line (== red line is NOT low).
- Buckets: P1 优先低价候选 (target model) · P2 型号待确认 (no/unclear model)
           · P3 型号证据冲突 (same ID, differing titles/classes) · other model → excluded.
- 明确其他品牌: only when the target brand is known, the title does NOT contain it, and
  the title names a listed other brand (KNOWN_OTHER_BRANDS). Kept in the full list, not in
  the default review list. Unknown brand stays 型号待确认 (never excluded by guess).
- No-ID ad tiles are listed separately with visible title/price; never given an invented ID/link.
- Nothing here is a confirmed price break. Packaging and take-home price need manual review.

Usage:
  python scripts/p5n_card_price_screen.py --cards <cards.json> [--no-id-ads <tiles.json>]
      (--batch-excel <batch_input.xlsx> --sku B913A | --expected-model B913A --red-line 127)
  python scripts/p5n_card_price_screen.py --self-check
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
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

import sys as _pr_sys  # macOS v4.2.3-p4: shared file-operation helpers (priceradar_fsio)
from pathlib import Path as _PrPath
if str(_PrPath(__file__).resolve().parent) not in _pr_sys.path:
    _pr_sys.path.insert(0, str(_PrPath(__file__).resolve().parent))
import priceradar_fsio as fsio  # noqa: E402
PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = Path(__file__).resolve().parent
OUT_ROOT = (fsio.artifacts_root(PROJECT_ROOT) / "card_price_screen_runs").resolve()  # CLI only
RULES_VERSION = "card-screen-v1"


def load_sibling(stem: str) -> Any:
    path = SCRIPTS_DIR / f"{stem}.py"
    spec = importlib.util.spec_from_file_location(f"priceradar_{stem}", path)
    if spec is None or spec.loader is None:
        raise ImportError(stem)
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPTS_DIR))
    spec.loader.exec_module(mod)
    return mod


mm = load_sibling("priceradar_model_match")

BUCKET_P1 = "优先低价候选"
BUCKET_P2 = "型号待确认低价候选"
BUCKET_P3 = "型号证据冲突候选"
BUCKET_ORDER = {BUCKET_P1: 1, BUCKET_P2: 2, BUCKET_P3: 3}
MODEL_TARGET = "明确匹配"
MODEL_OTHER = "其他型号"
MODEL_UNKNOWN = "型号信息不足"
MODEL_CONFLICT = "型号证据冲突"
REVIEW_DEFAULT = "未审核"
REVIEW_OPTIONS = ["未审核", "确认低价", "规格不符", "价格不符", "链接失效", "其他"]
CLUE_NOTE = "卡片低价线索，未核实价格口径"
DISCLAIMER = (
    "仅为京东搜索卡片展示价的低价线索：未进入详情页，未核对包装规格、已选规格、优惠条件与实际到手价，"
    "不代表已确认破价。请人工打开链接核验。"
)

BRAND_OTHER = "明确其他品牌"
# Explicit, conservative list of household-paper brands that are NOT 清风. Same-group or
# ambiguous names are deliberately absent (e.g. 唯洁雅). Extend only with evidence.
KNOWN_OTHER_BRANDS = ("心相印", "维达", "洁柔", "舒洁", "得宝", "植护", "斑布", "可心柔", "五月花", "妮飘", "Kleenex", "Tempo")
PRICE_UNKNOWN_NOTE = "价格未知：本次未取得卡片价格，不代表未破价"

PRICE_NODE_RE = re.compile(r"^[¥￥]\s*(\d+(?:\.\d{1,2})?)$")
CLASS_MAP = {
    mm.CLASS_TARGET: MODEL_TARGET,
    mm.CLASS_OTHER: MODEL_OTHER,
    mm.CLASS_MULTI: MODEL_UNKNOWN,
}


# ---------------------------------------------------------------- parsing

def parse_card_price(text: Any) -> Decimal | None:
    """Strict: only a price-node text like「¥151.85」. Anything else → None."""
    if text is None:
        return None
    s = re.sub(r"\s+", "", str(text))
    m = PRICE_NODE_RE.match(s)
    if not m:
        return None
    try:
        return Decimal(m.group(1))
    except InvalidOperation:
        return None


def fmt(d: Decimal | None) -> str:
    return "" if d is None else format(d.normalize(), "f")


def brand_check(title: str, target_brand: str | None) -> str | None:
    """Return the other brand named in the title, only when the target brand is absent."""
    if not target_brand:
        return None
    t = unicodedata.normalize("NFKC", title or "").casefold()
    if target_brand.casefold() in t:
        return None
    for b in KNOWN_OTHER_BRANDS:
        if b.casefold() in t:
            return b
    return None


def classify(title: str, expected_model: str) -> dict[str, Any]:
    r = mm.classify_title_models(title or "", expected_model=expected_model)
    return {
        "raw_class": r.get("classification"),
        "model_judgement": CLASS_MAP.get(r.get("classification"), MODEL_UNKNOWN),
        "reason": r.get("reason"),
        "tokens": [t.get("normalized") for t in r.get("observed_model_tokens") or []],
    }


# ---------------------------------------------------------------- target

def resolve_target(args: argparse.Namespace) -> dict[str, Any]:
    if args.batch_excel:
        if not args.sku:
            raise SystemExit("--batch-excel 需要同时给出 --sku")
        xi = load_sibling("priceradar_excel_input")
        parsed = xi.parse_batch_excel(Path(args.batch_excel))
        items = [i for i in parsed.get("valid_items") or [] if str(i.get("business_sku")) == args.sku]
        if len(items) != 1:
            raise SystemExit(f"批次表中 SKU {args.sku!r} 有效行数={len(items)}，必须恰好 1 行")
        it = items[0]
        red = Decimal(str(it["red_line"]))
        return {
            "business_sku": it["business_sku"], "expected_model": it["expected_model"], "red_line": red,
            "expected_brand": args.expected_brand or it.get("expected_brand") or None,
            "currency": it.get("currency"), "comparison_unit": it.get("comparison_unit"),
            "red_line_source": f"{Path(args.batch_excel).name} 第{it.get('excel_row')}行（{it.get('packaging_basis_text')}）",
            "batch_input_fingerprint": parsed.get("input_fingerprint"),
        }
    if args.expected_model and args.red_line:
        return {
            "business_sku": args.sku or args.expected_model, "expected_model": args.expected_model,
            "red_line": Decimal(str(args.red_line)), "expected_brand": args.expected_brand or None,
            "currency": "CNY", "comparison_unit": None,
            "red_line_source": "命令行 --red-line", "batch_input_fingerprint": None,
        }
    raise SystemExit("必须提供 --batch-excel + --sku，或 --expected-model + --red-line；本脚本没有默认红线")


# ---------------------------------------------------------------- inputs

def _rel(p: Path) -> str:
    try:
        return str(p.resolve().relative_to(PROJECT_ROOT))
    except ValueError:
        return str(p)


def load_cards_json(cards_path: Path, tiles_path: Path | None) -> dict[str, Any]:
    """Card-probe cards.json (P1-C format)."""
    cards = json.loads(cards_path.read_text(encoding="utf-8"))
    records = []
    for c in cards:
        records.append({
            **c,
            "price_status": "OK" if c.get("main_price_text") else "MAIN_MISSING",
            "evidence": f"{_rel(cards_path)}#record_no={c.get('record_no')}",
        })
    tiles = json.loads(tiles_path.read_text(encoding="utf-8")) if tiles_path else []
    return {"input_format": "card_probe_cards_json", "records": records, "tiles": tiles,
            "source_expected_model": None, "source_paths": [_rel(cards_path)] + ([_rel(tiles_path)] if tiles_path else [])}


def load_p5f_run(run_dir: Path) -> dict[str, Any]:
    """p5f collect-all run dir. Prefers card_occurrences.json (every card slot, card-price-v1);
    older runs fall back to occurrences.json without prices → price unknown."""
    run_dir = run_dir.resolve()
    cov_path = run_dir / "coverage.json"
    cov = json.loads(cov_path.read_text(encoding="utf-8")) if cov_path.exists() else {}
    occ_path = run_dir / "card_occurrences.json"
    occ = json.loads(occ_path.read_text(encoding="utf-8")) if occ_path.exists() else []
    if occ:
        fmt_name, src = "p5f_card_occurrences", occ_path
    else:
        src = run_dir / "occurrences.json"
        if not src.exists():
            raise SystemExit(f"p5f 运行目录缺少 card_occurrences.json / occurrences.json: {run_dir}")
        occ = json.loads(src.read_text(encoding="utf-8"))
        fmt_name = "p5f_occurrences_no_card_price"
    records = []
    transient_excluded = 0
    for i, o in enumerate(occ, 1):
        if o.get("transient_not_in_final_grid"):
            # seen on a page but absent from its final rendered grid (stale cards after a page
            # turn): kept in p5f evidence, not screened as this page's result
            transient_excluded += 1
            continue
        status = o.get("card_price_status") or "NOT_CAPTURED"
        records.append({
            "record_no": o.get("card_occurrence_no") or i,
            "data_sku": str(o.get("jd_product_id") or o.get("product_id") or ""),
            "title": o.get("title") or "",
            "main_price_text": o.get("card_price_main_text") if status == "OK" else None,
            "main_price_innertext": None,
            "gray_price_text": o.get("card_price_gray_text"),
            "label": o.get("card_price_label"),
            "shop": o.get("card_shop_name") or o.get("shop_name") or "",
            "shop_source": o.get("card_shop_source"),
            "ad_marked": bool(o.get("ad_marked")),
            "product_url": o.get("normalized_url") or "",
            "product_url_source": o.get("normalize_status") or "",
            "page": o.get("page"), "position_on_page": o.get("position_on_page"),
            "abs_y": o.get("card_abs_y"), "first_seen_round": o.get("scroll_pass"),
            "occurrence_kind": o.get("occurrence_kind"),
            "price_status": status,
            "evidence": f"{_rel(src)}#{i} page={o.get('page')} kind={o.get('occurrence_kind') or 'first_seen_per_page'}",
        })
    tiles_path = run_dir / "no_sku_ad_tiles.json"
    tiles = []
    if tiles_path.exists():
        for t in json.loads(tiles_path.read_text(encoding="utf-8")):
            tiles.append({"price_text": t.get("price_text"), "box_text": t.get("visible_text") or "",
                          "container": t.get("container"), "abs_y": t.get("abs_y"), "x": t.get("x"),
                          "title_match_data_sku": None, "page": t.get("page")})
    collection = None
    if cov:
        comp = cov.get("completeness") or {}
        collection = {
            "run_id": cov.get("run_id"), "backend": cov.get("backend"), "query": cov.get("query"),
            "started_at_utc": cov.get("started_at_utc"), "ended_at_utc": cov.get("ended_at_utc"),
            "pages_visited": cov.get("pages_visited"), "integrity": comp.get("integrity"),
            "stop_reason": comp.get("stop_reason"), "incomplete_reasons": comp.get("incomplete_reasons"),
            "total_pages_hint": comp.get("total_pages_hint_raw"), "pager_text": comp.get("pager_text_raw"),
            "end_page_evidence": comp.get("end_page_evidence"),
            "pages": [{k: p.get(k) for k in ("page", "raw_observed", "new_global", "duplicate_global", "load_status",
                                              "page_load_coverage", "page_hint", "id_fingerprint", "stop_reason_detail",
                                              "cross_page_overlap_ratio", "overlap_risk")}
                      for p in cov.get("pages") or []],
            "card_price_capture": cov.get("card_price_capture"),
        }
        try:
            from datetime import datetime as _dt
            collection["elapsed_seconds"] = round((_dt.fromisoformat(cov["ended_at_utc"]) - _dt.fromisoformat(cov["started_at_utc"])).total_seconds())
        except (KeyError, TypeError, ValueError):
            collection["elapsed_seconds"] = None
    return {"input_format": fmt_name, "records": records, "tiles": tiles, "collection": collection,
            "transient_excluded": transient_excluded,
            "source_expected_model": cov.get("expected_model"), "source_run_id": cov.get("run_id"),
            "source_query": cov.get("query"), "source_backend": cov.get("backend"),
            "source_paths": [_rel(src)] + ([_rel(tiles_path)] if tiles_path.exists() else [])}


# ---------------------------------------------------------------- screening

def screen(
    cards: list[dict[str, Any]],
    tiles: list[dict[str, Any]],
    target: dict[str, Any],
    *,
    brand_filter: bool = True,
) -> dict[str, Any]:
    model = target["expected_model"]
    red: Decimal = target["red_line"]
    target_brand = target.get("expected_brand") if brand_filter else None

    records = []
    for c in cards:
        main = parse_card_price(c.get("main_price_text"))
        gray = parse_card_price(c.get("gray_price_text"))
        cl = classify(c.get("title") or "", model)
        records.append({**c, "_main": main, "_gray": gray, "m_other_brand": brand_check(c.get("title") or "", target_brand),
                        **{f"m_{k}": v for k, v in cl.items()}})

    by_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        by_id[str(r.get("data_sku"))].append(r)

    products = []
    for sku, occ in by_id.items():
        titles = list(dict.fromkeys(o.get("title") or "" for o in occ))
        judgements = list(dict.fromkeys(o["m_model_judgement"] for o in occ))
        # Conflict = the occurrences disagree on the model judgement. Differing titles with the
        # same judgement (e.g. both explicitly B913A1S) keep that judgement; all titles are kept.
        conflict = len(judgements) > 1
        judgement = MODEL_CONFLICT if conflict else judgements[0]
        mains = [o["_main"] for o in occ if o["_main"] is not None]
        grays = [o["_gray"] for o in occ if o["_gray"] is not None]
        amounts = mains + grays
        screen_min = min(amounts) if amounts else None
        min_from = None
        if screen_min is not None:
            min_from = "主价" if screen_min in mains else "灰价"
        price_known = bool(mains)
        is_low = screen_min is not None and screen_min < red
        # Other brand only if EVERY occurrence names a listed other brand (and not the target brand);
        # a target-model title is never brand-excluded.
        brands = [o["m_other_brand"] for o in occ]
        other_brand = brands[0] if all(brands) and judgement != MODEL_TARGET else None
        bucket = None
        if is_low and not other_brand:
            if judgement == MODEL_TARGET:
                bucket = BUCKET_P1
            elif judgement == MODEL_UNKNOWN:
                bucket = BUCKET_P2
            elif judgement == MODEL_CONFLICT:
                bucket = BUCKET_P3
        first = occ[0]
        products.append({
            "data_sku": sku, "title": first.get("title") or "", "all_titles": titles,
            "shop": first.get("shop") or "", "shops": list(dict.fromkeys(o.get("shop") or "" for o in occ)),
            "main_prices": [o.get("main_price_text") for o in occ], "gray_prices": [o.get("gray_price_text") for o in occ],
            "labels": [o.get("label") for o in occ],
            "main_price": mains[0] if mains else None, "gray_price": grays[0] if grays else None,
            "screen_min": screen_min, "screen_min_from": min_from, "price_known": price_known,
            "is_low": is_low, "bucket": bucket, "model_judgement": judgement,
            "other_brand": other_brand, "brand_judgement": BRAND_OTHER if other_brand else "",
            "price_statuses": list(dict.fromkeys(o.get("price_status") or "" for o in occ)),
            "pages": list(dict.fromkeys(o.get("page") for o in occ)),
            "evidence": [o.get("evidence") for o in occ],
            "model_judgements_by_occurrence": [o["m_model_judgement"] for o in occ],
            "model_reasons": [o["m_reason"] for o in occ], "model_tokens": [o["m_tokens"] for o in occ],
            "ad_any": any(bool(o.get("ad_marked")) for o in occ),
            "occurrences": len(occ), "record_nos": [o.get("record_no") for o in occ],
            "product_url": first.get("product_url") or "", "product_url_source": first.get("product_url_source") or "",
            "review_status": REVIEW_DEFAULT,
        })
    products.sort(key=lambda p: min(int(n or 0) for n in p["record_nos"]))

    candidates = sorted(
        [p for p in products if p["bucket"]],
        key=lambda p: (BUCKET_ORDER[p["bucket"]], p["screen_min"], min(int(n or 0) for n in p["record_nos"])),
    )

    # The bottom ad strip repeats on every result page: one entry per distinct (price, visible
    # text), keeping every page it was seen on (raw count stays in summary).
    tile_groups: dict[tuple, dict[str, Any]] = {}
    for t in tiles:
        k = (t.get("price_text"), (t.get("box_text") or "")[:80])
        g = tile_groups.setdefault(k, {**t, "pages_seen": []})
        if t.get("page") not in g["pages_seen"]:
            g["pages_seen"].append(t.get("page"))
    no_id = []
    for t in tile_groups.values():
        box = t.get("box_text") or ""
        vis_title = box.split("¥")[0].split("￥")[0].strip()
        price = parse_card_price(t.get("price_text"))
        cl = classify(vis_title, model)
        low = price is not None and price < red
        ob = brand_check(vis_title, target_brand) if cl["model_judgement"] != MODEL_TARGET else None
        no_id.append({
            "visible_title": vis_title, "price_text": t.get("price_text"), "price": price,
            "box_text": box, "model_judgement": cl["model_judgement"], "model_reason": cl["reason"],
            "other_brand": ob, "page": t.get("page"), "pages_seen": [p for p in t["pages_seen"] if p is not None],
            "is_low": low, "low_signal": low and cl["model_judgement"] != MODEL_OTHER and not ob,
            "title_match_data_sku_from_probe": t.get("title_match_data_sku"),
            "evidence": t.get("container"), "abs_y": t.get("abs_y"), "x": t.get("x"),
        })

    cnt = Counter(p["bucket"] for p in candidates)
    summary = {
        "rules_version": RULES_VERSION,
        "target": {k: (str(v) if isinstance(v, Decimal) else v) for k, v in target.items()},
        "raw_card_records": len(records), "unique_products": len(products),
        "duplicate_ids": {s: len(o) for s, o in by_id.items() if len(o) > 1},
        "model_target": sum(p["model_judgement"] == MODEL_TARGET for p in products),
        "model_other": sum(p["model_judgement"] == MODEL_OTHER for p in products),
        "model_unknown": sum(p["model_judgement"] == MODEL_UNKNOWN for p in products),
        "model_conflict": sum(p["model_judgement"] == MODEL_CONFLICT for p in products),
        "candidates_total": len(candidates),
        "candidates_p1": cnt.get(BUCKET_P1, 0), "candidates_p2": cnt.get(BUCKET_P2, 0), "candidates_p3": cnt.get(BUCKET_P3, 0),
        "other_model_low_excluded": sum(1 for p in products if p["is_low"] and p["model_judgement"] == MODEL_OTHER),
        "brand_filter_active": bool(target_brand),
        "target_brand": target_brand,
        "other_brand_products": sum(1 for p in products if p["other_brand"]),
        "other_brand_low_excluded": [
            {"data_sku": p["data_sku"], "brand": p["other_brand"], "screen_min": fmt(p["screen_min"]), "title": p["title"],
             "model_judgement": p["model_judgement"]}
            for p in products if p["other_brand"] and p["is_low"] and p["model_judgement"] != MODEL_OTHER],
        "price_unknown": sum(not p["price_known"] for p in products),
        "price_unknown_reasons": dict(Counter(
            ",".join(s for s in p["price_statuses"] if s) or "UNKNOWN" for p in products if not p["price_known"])),
        "price_unknown_note": PRICE_UNKNOWN_NOTE,
        "equal_red_line_not_low": sum(1 for p in products if p["screen_min"] is not None and p["screen_min"] == red),
        "no_id_ads": len(no_id), "no_id_ads_raw_records": len(tiles),
        "no_id_ads_low_signal": sum(t["low_signal"] for t in no_id),
        "title_variant_products": sum(1 for p in products if len(p["all_titles"]) > 1),
        "no_id_ads_low_any_model": sum(t["is_low"] for t in no_id),
        "disclaimer": DISCLAIMER,
    }
    return {"records": records, "products": products, "candidates": candidates, "no_id": no_id, "summary": summary,
            "tiles_raw": list(tiles)}


# ---------------------------------------------------------------- writers

CAND_HEAD = ["分组", "商品标题", "店铺", "主价", "灰价", "初筛最低金额", "最低金额来源", "红线", "型号判断", "来源页码",
             "商品链接", "链接来源", "广告", "出现次数", "标签", "商品ID", "说明", "人工审核状态"]


def cand_row(p: dict[str, Any], red: Decimal) -> list[Any]:
    note = CLUE_NOTE
    if p["model_judgement"] == MODEL_CONFLICT:
        note += "；同一ID标题/型号不一致：" + " ‖ ".join(
            f"{t}（{j}）" for t, j in zip(p["all_titles"], p["model_judgements_by_occurrence"]))
    elif p["model_judgement"] == MODEL_UNKNOWN:
        note += "；标题型号信息不足（" + ",".join(dict.fromkeys(p["model_reasons"])) + "）"
    return [p["bucket"], p["title"], p["shop"], fmt(p["main_price"]), fmt(p["gray_price"]), fmt(p["screen_min"]),
            p["screen_min_from"] or "", fmt(red), p["model_judgement"],
            ",".join(str(x) for x in p["pages"] if x is not None), p["product_url"], p["product_url_source"],
            "是" if p["ad_any"] else "", p["occurrences"], " / ".join(x for x in p["labels"] if x) or "",
            p["data_sku"], note, p["review_status"]]


def write_csv(path: Path, res: dict[str, Any], red: Decimal) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(CAND_HEAD)
        for p in res["candidates"]:
            w.writerow(cand_row(p, red))


def _sheet(ws, head: list[str], rows: list[list[Any]], *, link_col: int | None = None, widths: dict[int, int] | None = None) -> None:
    ws.append(head)
    for c in ws[1]:
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="EDEDED")
    for r in rows:
        ws.append(r)
    if link_col:
        for row in ws.iter_rows(min_row=2, min_col=link_col, max_col=link_col):
            cell = row[0]
            if cell.value and str(cell.value).startswith("http"):
                cell.hyperlink = str(cell.value)
                cell.font = Font(color="0563C1", underline="single")
    ws.freeze_panes = "A2"
    for i, _ in enumerate(head, 1):
        ws.column_dimensions[get_column_letter(i)].width = (widths or {}).get(i, 14)
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)


def write_xlsx(path: Path, res: dict[str, Any], red: Decimal) -> None:
    s = res["summary"]
    wb = Workbook()
    ws = wb.active
    ws.title = "低价候选"
    _sheet(ws, CAND_HEAD, [cand_row(p, red) for p in res["candidates"]], link_col=11,
           widths={2: 46, 3: 22, 9: 12, 11: 36, 17: 40, 18: 12})
    dv = DataValidation(type="list", formula1='"' + ",".join(REVIEW_OPTIONS) + '"', allow_blank=False)
    ws.add_data_validation(dv)
    if res["candidates"]:
        dv.add(f"R2:R{len(res['candidates']) + 1}")

    ws2 = wb.create_sheet("无ID广告")
    _sheet(ws2, ["可见标题", "卡片价格", "型号判断", "低于红线", "低价信号", "探针标题对照ID", "出现页", "可见全文", "证据（DOM 容器）"],
           [[t["visible_title"], t["price_text"], t["model_judgement"], "是" if t["is_low"] else "",
             "⚠ 是" if t["low_signal"] else "", t["title_match_data_sku_from_probe"] or "无法关联",
             ",".join(str(p) for p in t["pages_seen"]), t["box_text"], t["evidence"]]
            for t in res["no_id"]], widths={1: 46, 8: 60, 9: 50})

    ws3 = wb.create_sheet("全部商品(去重)")
    _sheet(ws3, ["商品ID", "商品标题", "店铺", "主价", "灰价", "初筛最低金额", "低于红线", "型号判断", "品牌判断", "分组", "价格状态", "广告", "出现次数", "原始记录号", "页码", "商品链接"],
           [[p["data_sku"], " ‖ ".join(p["all_titles"]), p["shop"], fmt(p["main_price"]), fmt(p["gray_price"]), fmt(p["screen_min"]),
             "是" if p["is_low"] else "", p["model_judgement"], (f"{BRAND_OTHER}（{p['other_brand']}）" if p["other_brand"] else ""),
             p["bucket"] or "", "" if p["price_known"] else PRICE_UNKNOWN_NOTE, "是" if p["ad_any"] else "", p["occurrences"],
             ",".join(str(n) for n in p["record_nos"]), ",".join(str(x) for x in p["pages"] if x is not None), p["product_url"]]
            for p in res["products"]],
           link_col=16, widths={2: 50, 3: 22, 11: 30, 16: 36})

    ws4 = wb.create_sheet("原始卡片")
    _sheet(ws4, ["记录号", "商品ID", "同ID出现", "页码", "标题", "主价原文", "主价innerText", "标签", "灰价原文", "价格状态", "店铺", "广告", "型号判断(本条)", "型号原因", "其他品牌(本条)", "滚动轮", "页面y", "证据"],
           [[r.get("record_no"), r.get("data_sku"), r.get("occurrence_of_id") or r.get("occurrence_kind"), r.get("page"), r.get("title"), r.get("main_price_text"),
             r.get("main_price_innertext"), r.get("label"), r.get("gray_price_text"), r.get("price_status"), r.get("shop"), "是" if r.get("ad_marked") else "",
             r["m_model_judgement"], r["m_reason"], r.get("m_other_brand") or "", r.get("first_seen_round"), r.get("abs_y"), r.get("evidence")]
            for r in res["records"]],
           widths={5: 46, 18: 60})

    ws5 = wb.create_sheet("说明")
    for k, v in [("目标型号", s["target"]["expected_model"]), ("红线", f"{s['target']['red_line']} 元"), ("红线来源", s["target"]["red_line_source"]),
                 ("规则版本", RULES_VERSION), ("原始卡片数", s["raw_card_records"]), ("去重商品数", s["unique_products"]),
                 ("优先低价候选", s["candidates_p1"]), ("型号待确认低价候选", s["candidates_p2"]), ("型号证据冲突候选", s["candidates_p3"]),
                 ("明确其他品牌", s["other_brand_products"]), ("价格未知", s["price_unknown"]), ("价格未知说明", PRICE_UNKNOWN_NOTE),
                 ("无ID广告", s["no_id_ads"]), ("重要说明", DISCLAIMER)]:
        ws5.append([k, v])
    ws5.column_dimensions["A"].width = 20
    ws5.column_dimensions["B"].width = 90
    wb.save(path)


def write_html(path: Path, res: dict[str, Any], red: Decimal, meta: dict[str, Any]) -> None:
    s = res["summary"]
    e = lambda x: html.escape("" if x is None else str(x))  # noqa: E731
    bucket_cls = {BUCKET_P1: "p1", BUCKET_P2: "p2", BUCKET_P3: "p3"}

    def link(url: str, text: str) -> str:
        return f'<a href="{e(url)}" target="_blank" rel="noopener">{e(text)}</a>' if url.startswith("http") else e(text)

    crow = []
    for p in res["candidates"]:
        r = cand_row(p, red)
        crow.append(f"""<tr class="{bucket_cls[p['bucket']]}" data-cand="1">
<td><span class="pill {bucket_cls[p['bucket']]}">{e(p['bucket'])}</span></td>
<td>{e(p['title'])}{''.join(f'<div class=sub>另一处标题：{e(t)}</div>' for t in p['all_titles'][1:])}<div class=sub>ID {e(p['data_sku'])}{' · 广告' if p['ad_any'] else ''}{f" · 出现 {p['occurrences']} 次" if p['occurrences'] > 1 else ''}{(' · 标签：' + e(r[14])) if r[14] else ''}</div></td>
<td>{e(p['shop'])}</td><td class=num>{e(r[3])}</td><td class="num mut">{e(r[4]) or '—'}</td>
<td class="num low">{e(r[5])}<div class=sub>{e(r[6])}</div></td><td class=num>{e(r[7])}</td>
<td>{e(p['model_judgement'])}</td><td class=num>{e(r[9]) or '—'}</td><td>{link(p['product_url'], '打开商品')}<div class=sub>{e(p['product_url_source'])}</div></td>
<td>{e(p['review_status'])}</td></tr>""")
    if not crow:
        crow.append('<tr><td colspan=11 class=mut>本次没有筛出低价候选。</td></tr>')

    trow = []
    for t in res["no_id"]:
        flag = '<span class="pill warn">⚠ 低价信号</span>' if t["low_signal"] else ("低于红线（其他型号）" if t["is_low"] else "")
        trow.append(f"<tr{' class=warnrow' if t['low_signal'] else ''}><td>{e(t['visible_title'])}</td><td class=num>{e(t['price_text'])}</td>"
                    f"<td>{e(t['model_judgement'])}</td><td>{flag}</td><td>{e(t['title_match_data_sku_from_probe']) or '无法关联'}</td>"
                    f"<td class=num>{e(','.join(str(p) for p in t['pages_seen']) or '—')}</td>"
                    f"<td class=sub>{e(t['evidence'])}</td></tr>")

    prow = []
    for p in res["products"]:
        brand_txt = f"{BRAND_OTHER}（{p['other_brand']}）" if p["other_brand"] else ""
        price_txt = e(fmt(p['main_price'])) if p["price_known"] else '<span class=sub>价格未知</span>'
        prow.append(f"<tr><td><code>{e(p['data_sku'])}</code></td><td>{e(' ‖ '.join(p['all_titles']))}</td><td>{e(p['shop'])}</td>"
                    f"<td class=num>{price_txt}</td><td class='num mut'>{e(fmt(p['gray_price'])) or '—'}</td>"
                    f"<td class=num>{e(fmt(p['screen_min']))}</td><td>{e(p['model_judgement'])}</td><td>{e(brand_txt)}</td><td>{e(p['bucket'] or '')}</td>"
                    f"<td>{'是' if p['ad_any'] else ''}</td><td class=num>{p['occurrences']}</td><td>{link(p['product_url'], '链接')}</td></tr>")

    rrow = []
    for r in res["records"]:
        rrow.append(f"<tr><td class=num>{e(r.get('record_no'))}</td><td><code>{e(r.get('data_sku'))}</code> <span class=sub>{e(r.get('occurrence_of_id') or r.get('occurrence_kind'))}</span></td>"
                    f"<td class=num>{e(r.get('page'))}</td>"
                    f"<td>{e(r.get('title'))}</td><td class=num>{e(r.get('main_price_text')) or '<span class=sub>' + e(r.get('price_status')) + '</span>'}</td><td>{e(r.get('label'))}</td>"
                    f"<td class=num>{e(r.get('gray_price_text'))}</td><td>{e(r.get('shop'))}</td><td>{'是' if r.get('ad_marked') else ''}</td>"
                    f"<td>{e(r['m_model_judgement'])}</td><td class=num>{e(r.get('abs_y'))}</td></tr>")

    k = lambda v, label, cls="": f'<div class="kpi {cls}"><b>{e(v)}</b>{e(label)}</div>'  # noqa: E731

    # collection coverage (from p5f coverage.json, display only)
    recs = res["records"]
    n_rec = len(recs) or 1
    price_ok = sum(1 for r in recs if r.get("_main") is not None)
    shop_ok = sum(1 for r in recs if (r.get("shop") or "").strip())
    col = meta.get("collection") or {}
    coll_kpis, page_section = "", ""
    if col:
        pages = col.get("pages") or []
        confirmed = sum(1 for p in pages if p.get("page_load_coverage") == "CONFIRMED")
        el = col.get("elapsed_seconds")
        coll_kpis = (k(f"{len(pages)} / {col.get('total_pages_hint') or '?'}", "已采页数 / 分页提示总页数")
                     + k(confirmed, "确认覆盖页数")
                     + k(f"{price_ok / n_rec:.1%}", f"主价采集成功率（{price_ok}/{len(recs)}）")
                     + k(f"{shop_ok / n_rec:.1%}", f"店铺采集成功率（{shop_ok}/{len(recs)}）")
                     + k(f"{el // 60} 分 {el % 60} 秒" if isinstance(el, int) else "—", "总采集时间"))
        by_page: dict[Any, list] = defaultdict(list)
        for r in recs:
            by_page[r.get("page")].append(r)
        tiles_by_page = Counter(t.get("page") for t in res.get("tiles_raw") or [])
        prs = []
        for p in pages:
            rr = by_page.get(p.get("page"), [])
            ids = {r.get("data_sku") for r in rr}
            prs.append(f"<tr><td class=num>{e(p.get('page'))}</td><td>{e(p.get('page_load_coverage'))}<div class=sub>{e(p.get('load_status'))} · {e(p.get('stop_reason_detail'))}</div></td>"
                       f"<td class=num>{e(p.get('page_hint'))}</td><td class=num>{len(rr)}</td><td class=num>{len(ids)}</td>"
                       f"<td class=num>{e(p.get('new_global'))}</td><td class=num>{e(p.get('duplicate_global'))}</td>"
                       f"<td class=num>{sum(1 for r in rr if r.get('_main') is not None)}/{len(rr)}</td>"
                       f"<td class=num>{sum(1 for r in rr if (r.get('shop') or '').strip())}/{len(rr)}</td>"
                       f"<td class=num>{sum(1 for r in rr if r.get('ad_marked'))}</td><td class=num>{tiles_by_page.get(p.get('page'), 0)}</td>"
                       f"<td><code>{e(p.get('id_fingerprint'))}</code></td></tr>")
        page_section = (f"<h2>逐页覆盖（{e(col.get('integrity'))} · 停止原因 {e(col.get('stop_reason'))}）</h2>"
                        f"<div class=mut>采集运行 {e(col.get('run_id'))} · {e(col.get('started_at_utc'))} → {e(col.get('ended_at_utc'))} · "
                        f"分页文案：{e(col.get('pager_text'))} · 末页证据：{e(json.dumps(col.get('end_page_evidence'), ensure_ascii=False))} · "
                        f"未完整原因：{e(json.dumps(col.get('incomplete_reasons'), ensure_ascii=False))}</div>"
                        "<div class=wrap><table><thead><tr><th>页</th><th>覆盖</th><th>页码提示</th><th>原始卡位</th><th>本页去重</th>"
                        "<th>跨页新增</th><th>与前页重复</th><th>主价</th><th>店铺</th><th>广告卡位</th><th>无ID广告</th><th>ID 指纹</th></tr></thead>"
                        f"<tbody>{''.join(prs)}</tbody></table></div>")
    warn_banner = ""
    if s["price_unknown"]:
        warn_banner += (f'<div class="note warn">{s["price_unknown"]} 个商品没有取得卡片价格（'
                        f'{e(", ".join(f"{k}×{v}" for k, v in s["price_unknown_reasons"].items()))}）。'
                        f'<b>{e(PRICE_UNKNOWN_NOTE)}</b>；这些商品不会出现在低价候选中。</div>')
    if s["no_id_ads_low_signal"]:
        warn_banner += (f'<div class="note warn">⚠ 底部有 {s["no_id_ads_low_signal"]} 个<b>无商品ID的广告</b>卡片价格低于红线且不属于其他型号，'
                       f'无法生成链接，请在搜索页人工查找。见下方「无法关联商品」。</div>')
    doc = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(s['target']['expected_model'])} 卡片低价初筛</title>
<style>
:root{{--bg:#fafaf9;--fg:#1c1917;--mut:#78716c;--line:#e7e5e4;--card:#fff;--red:#dc2626;--p1:#b91c1c;--p1bg:#fef2f2;--p2:#b45309;--p2bg:#fffbeb;--p3:#7c3aed;--p3bg:#f5f3ff;--warnbg:#fff7ed}}
@media (prefers-color-scheme:dark){{:root{{--bg:#1c1917;--fg:#f5f5f4;--mut:#a8a29e;--line:#44403c;--card:#292524;--red:#f87171;--p1:#fca5a5;--p1bg:#3b1515;--p2:#fcd34d;--p2bg:#3a2a0c;--p3:#c4b5fd;--p3bg:#2a1f45;--warnbg:#3a240c}}}}
body{{margin:0;background:var(--bg);color:var(--fg);font:14px/1.55 system-ui,"Microsoft YaHei",sans-serif}}
main{{max-width:1320px;margin:0 auto;padding:24px 16px 48px}} h1{{font-size:22px;margin:0 0 4px}} h2{{font-size:17px;margin:32px 0 8px}}
.mut,.sub{{color:var(--mut)}} .sub{{font-size:12px}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px;margin:16px 0}}
.kpi{{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 14px}} .kpi b{{display:block;font-size:24px;line-height:1.2}}
.kpi.p1 b{{color:var(--p1)}} .kpi.p2 b{{color:var(--p2)}} .kpi.p3 b{{color:var(--p3)}}
.note{{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 16px;margin:12px 0}} .note.warn{{background:var(--warnbg);border-color:var(--p2)}}
.wrap{{overflow-x:auto;border:1px solid var(--line);border-radius:8px;background:var(--card)}}
table{{border-collapse:collapse;width:100%;min-width:1000px}} th,td{{border-bottom:1px solid var(--line);padding:8px;text-align:left;vertical-align:top}}
th{{background:var(--bg);font-weight:600;white-space:nowrap}} .num{{text-align:right;white-space:nowrap}} .low{{color:var(--red);font-weight:700}}
tr.p1{{background:var(--p1bg)}} tr.p2{{background:var(--p2bg)}} tr.p3{{background:var(--p3bg)}} tr.warnrow{{background:var(--warnbg)}}
.pill{{font-size:12px;padding:1px 8px;border-radius:99px;border:1px solid currentColor;white-space:nowrap}} .pill.p1{{color:var(--p1)}} .pill.p2{{color:var(--p2)}} .pill.p3{{color:var(--p3)}} .pill.warn{{color:var(--p2)}}
a{{color:inherit;font-weight:600}} code{{font-size:12px}} details{{margin-top:12px}} summary{{cursor:pointer;font-weight:600;padding:6px 0}}
</style></head><body><main>
<h1>{e(s['target']['expected_model'])} 搜索卡片低价初筛</h1>
<div class=mut>红线来源：{e(s['target']['red_line_source'])} · 数据（{e(meta.get('input_format'))}）：{e(meta['cards_path'])} · 生成 {e(meta['generated_at_utc'])} UTC · 规则 {RULES_VERSION}</div>
<div class=kpis>
{coll_kpis}{k(s['target']['expected_model'], '目标型号')}{k(str(s['target']['red_line']) + ' 元', '红线（严格低于才算）')}
{k(s['raw_card_records'], '原始卡片数')}{k(s['unique_products'], '去重商品数')}{k(s['model_target'], '明确匹配型号')}
{k(s['candidates_p1'], '优先低价候选', 'p1')}{k(s['candidates_p2'], '型号待确认低价候选', 'p2')}{k(s['model_conflict'], '型号证据冲突', 'p3')}
{k(s['no_id_ads'], '无 ID 广告')}{k(s['price_unknown'], '价格未知')}{k(s['other_brand_products'], '明确其他品牌')}
</div>
<div class=note>{e(DISCLAIMER)} 初筛金额取主价与灰价中较低者（{e(CLUE_NOTE)}）；「已补X元」「每满减」等减免金额不作为售价；等于红线不算低价；明确属于其他型号的商品不列入候选；{e(BRAND_OTHER + '（标题含所列其他品牌且不含目标品牌「' + str(s.get('target_brand')) + '」）保留在附表 A，不进入审核清单' if s.get('brand_filter_active') else '本次未启用品牌判断（目标品牌未知）')}。</div>
{warn_banner}
<h2>搜索卡片低价候选，待人工核验（{s['candidates_total']}）</h2>
<div class=mut>分组内按筛选金额从低到高排列：优先低价候选 → 型号待确认低价候选 → 型号证据冲突候选。</div>
<div class=wrap><table><thead><tr><th>分组</th><th>商品标题</th><th>店铺</th><th>主价</th><th>灰价</th><th>筛选金额</th><th>红线</th><th>型号判断</th><th>来源页码</th><th>商品链接</th><th>人工审核状态</th></tr></thead>
<tbody>{''.join(crow)}</tbody></table></div>
<h2>无法关联商品（无 ID 广告，{s['no_id_ads']} 个不同商品 / {s['no_id_ads_raw_records']} 条原始记录）</h2>
<div class=mut>页面底部广告条中的商品没有 data-sku 和链接，无法关联商品 ID；保留可见标题与价格，未编造 ID 或链接。同一广告条在多页重复出现时合并为一行并列出出现页。</div>
<div class=wrap><table><thead><tr><th>可见标题</th><th>卡片价格</th><th>型号判断</th><th>低价信号</th><th>按标题对照的 ID</th><th>出现页</th><th>证据</th></tr></thead><tbody>{''.join(trow) or '<tr><td colspan=7 class=mut>无</td></tr>'}</tbody></table></div>
{page_section}
<details><summary>附表 A：全部去重商品（{s['unique_products']}）</summary>
<div class=wrap><table><thead><tr><th>商品ID</th><th>标题</th><th>店铺</th><th>主价</th><th>灰价</th><th>初筛最低</th><th>型号判断</th><th>品牌判断</th><th>分组</th><th>广告</th><th>出现</th><th>链接</th></tr></thead><tbody>{''.join(prow)}</tbody></table></div></details>
<details><summary>附表 B：原始卡片记录（{s['raw_card_records']}）</summary>
<div class=wrap><table><thead><tr><th>#</th><th>商品ID</th><th>页</th><th>标题</th><th>主价原文</th><th>标签</th><th>灰价原文</th><th>店铺</th><th>广告</th><th>型号(本条)</th><th>页面y</th></tr></thead><tbody>{''.join(rrow)}</tbody></table></div></details>
</main></body></html>"""
    path.write_text(doc, encoding="utf-8")


def json_default(o: Any) -> Any:
    if isinstance(o, Decimal):
        return str(o)
    return str(o)


def verify_outputs(out: Path, res: dict[str, Any]) -> dict[str, Any]:
    n = len(res["candidates"])
    with (out / "candidates.csv").open(encoding="utf-8-sig") as fh:
        csv_n = sum(1 for _ in csv.reader(fh)) - 1
    wb = load_workbook(out / "report.xlsx", read_only=True)
    xlsx_n = sum(1 for r in wb["低价候选"].iter_rows(min_row=2, values_only=True) if any(v is not None for v in r))
    wb.close()
    html_n = (out / "report.html").read_text(encoding="utf-8").count('data-cand="1"')
    return {"candidates": n, "csv": csv_n, "xlsx": xlsx_n, "html": html_n, "consistent": n == csv_n == xlsx_n == html_n}


def run(args: argparse.Namespace) -> int:
    target = resolve_target(args)
    if bool(args.cards) == bool(args.p5f_run):
        raise SystemExit("必须且只能提供 --cards 或 --p5f-run 之一")
    if args.p5f_run:
        src = load_p5f_run(Path(args.p5f_run))
    else:
        src = load_cards_json(Path(args.cards), Path(args.no_id_ads) if args.no_id_ads else None)
    summary, _res = run_screen(target, src, Path(args.out_root).resolve() if args.out_root else OUT_ROOT,
                               brand_filter=not args.no_brand_filter)
    print(f"output: {summary['output_dir']}")
    print(json.dumps({k: summary[k] for k in ("input_format", "raw_card_records", "unique_products", "model_target", "model_other", "model_unknown",
                                               "model_conflict", "candidates_total", "candidates_p1", "candidates_p2", "candidates_p3",
                                               "other_model_low_excluded", "other_brand_products", "equal_red_line_not_low", "price_unknown",
                                               "no_id_ads", "no_id_ads_low_signal", "output_consistency")}, ensure_ascii=False))
    return 0 if summary["output_consistency"]["consistent"] else 1


def run_screen(target: dict[str, Any], src: dict[str, Any], out_root: Path, *,
               brand_filter: bool = True) -> tuple[dict[str, Any], dict[str, Any]]:
    """Screen one SKU's loaded input with ITS OWN target; write HTML/XLSX/CSV/summary.json."""
    # Cross-SKU guard: a collection made for another model must not be screened with this red line.
    sem = src.get("source_expected_model")
    if sem and mm.normalize_model_token(sem) != mm.normalize_model_token(target["expected_model"]):
        raise SystemExit(f"拒绝：采集数据的 expected_model={sem!r} 与目标 {target['expected_model']!r} 不一致（防止跨 SKU 红线串用）")
    if not isinstance(target.get("red_line"), Decimal):
        raise SystemExit("红线必须为 Decimal；本脚本没有默认红线")
    res = screen(src["records"], src["tiles"], target, brand_filter=brand_filter)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = Path(out_root) / f"{ts}_{str(target['business_sku']).lower()}"
    n = 1
    while out.exists():  # same SKU screened twice within one second: never overwrite, never fail
        n += 1
        out = Path(out_root) / f"{ts}_{str(target['business_sku']).lower()}_{n}"
    out.mkdir(parents=True, exist_ok=False)
    meta = {"generated_at_utc": ts, "cards_path": " + ".join(src["source_paths"]), "input_format": src["input_format"],
            "source_run_id": src.get("source_run_id"), "source_expected_model": sem, "source_backend": src.get("source_backend"),
            "collection": src.get("collection")}
    red = target["red_line"]
    write_csv(out / "candidates.csv", res, red)
    write_xlsx(out / "report.xlsx", res, red)
    write_html(out / "report.html", res, red, meta)
    summary = {**res["summary"], **meta, "output_dir": str(out)}
    summary["output_consistency"] = verify_outputs(out, res)
    summary["candidates_preview"] = [
        {"bucket": p["bucket"], "data_sku": p["data_sku"], "title": p["title"], "shop": p["shop"], "main": fmt(p["main_price"]),
         "gray": fmt(p["gray_price"]), "screen_min": fmt(p["screen_min"]), "model": p["model_judgement"], "url": p["product_url"]}
        for p in res["candidates"]]
    summary["conflict_products"] = [
        {"data_sku": p["data_sku"], "titles": p["all_titles"], "judgements": p["model_judgements_by_occurrence"],
         "reasons": p["model_reasons"], "record_nos": p["record_nos"], "bucket": p["bucket"]}
        for p in res["products"] if p["model_judgement"] == MODEL_CONFLICT]
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=json_default), encoding="utf-8")
    return summary, res


# ---------------------------------------------------------------- self-check

def run_self_checks() -> int:
    fails: list[str] = []
    ok = lambda cond, msg: fails.append(msg) if not cond else None  # noqa: E731
    ok(parse_card_price("¥151.85") == Decimal("151.85"), "price 151.85")
    ok(parse_card_price("¥ 151 . 85") == Decimal("151.85"), "split innerText joined")
    ok(parse_card_price("已补3.61元") is None, "subsidy label is not a price")
    ok(parse_card_price("每166减33") is None, "full-reduction label is not a price")
    ok(parse_card_price(None) is None and parse_card_price("") is None, "empty price")
    ok(classify("清风擦手纸 B913A", "B913A")["model_judgement"] == MODEL_TARGET, "B913A target")
    for other in ("B913AX", "B913AC", "B913A1S"):
        ok(classify(f"清风擦手纸{other}", "B913A")["model_judgement"] == MODEL_OTHER, f"{other} not target")
    ok(classify("清风擦手纸1层200抽*20包", "B913A")["model_judgement"] == MODEL_UNKNOWN, "no model → unknown")

    T = {"business_sku": "B913A", "expected_model": "B913A", "red_line": Decimal("127"), "red_line_source": "selfcheck"}

    def card(no, sku, title, main, gray=None, label=None, ad=False):
        return {"record_no": no, "data_sku": sku, "title": title, "main_price_text": main, "gray_price_text": gray, "label": label,
                "shop": "店", "ad_marked": ad, "product_url": f"https://item.jd.com/{sku}.html", "product_url_source": "constructed_from_data_sku"}

    cards = [
        card(1, "1001", "清风 B913A 擦手纸", "¥127"),                       # equal → not low
        card(2, "1002", "清风B913A擦手纸", "¥126.99"),                      # P1
        card(3, "1003", "清风擦手纸1层200抽", "¥120"),                      # P2
        card(4, "1004", "清风擦手纸B913AX", "¥80"),                         # other → excluded
        card(5, "1005", "清风擦手纸1层200张20包", "¥160", "¥190", "到手价"),
        card(6, "1005", "清风擦手纸政企B913AX", "¥160", "¥190", "到手价", ad=True),  # conflict, not low
        card(7, "1006", "清风擦手纸", "¥130", "¥125", "新人价"),            # gray lower → P2 via gray
        card(8, "1007", "清风B913A", None),                                # price unknown
        card(9, "1008", "清风擦手纸1层", "¥100"),
        card(10, "1008", "清风擦手纸 B913A1S", "¥100", ad=True),           # conflict + low → P3
        card(11, "1009", "清风B913A", "¥151.85", None, "已补3.61元"),       # label must not become price
    ]
    tiles = [{"box_text": "清风 商用擦手纸B913A ¥ 129 到手价 ¥156", "price_text": "¥120"},
             {"box_text": "清风B913A1S擦手纸 ¥ 89", "price_text": "¥89"}]
    r = screen(cards, tiles, T)
    s = r["summary"]
    by = {p["data_sku"]: p for p in r["products"]}
    ok(s["raw_card_records"] == 11 and s["unique_products"] == 9, "dedupe 11→9")
    ok(by["1001"]["bucket"] is None and s["equal_red_line_not_low"] == 1, "127 == red line not low")
    ok(by["1002"]["bucket"] == BUCKET_P1, "126.99 target → P1")
    ok(by["1003"]["bucket"] == BUCKET_P2, "unknown low → P2")
    ok(by["1004"]["bucket"] is None and s["other_model_low_excluded"] == 1, "other model excluded")
    ok(by["1005"]["model_judgement"] == MODEL_CONFLICT and len(by["1005"]["all_titles"]) == 2, "conflict keeps both titles")
    ok(by["1005"]["bucket"] is None, "conflict not low stays out")
    ok(by["1006"]["bucket"] == BUCKET_P2 and by["1006"]["screen_min_from"] == "灰价", "gray lower used as clue")
    ok(not by["1007"]["price_known"] and s["price_unknown"] == 1 and by["1007"]["bucket"] is None, "price unknown counted")
    ok(by["1008"]["bucket"] == BUCKET_P3, "conflict low → P3")
    ok(by["1009"]["screen_min"] == Decimal("151.85") and by["1009"]["bucket"] is None, "subsidy label ignored")
    ok([p["bucket"] for p in r["candidates"]] == [BUCKET_P1, BUCKET_P2, BUCKET_P2, BUCKET_P3], "candidate order P1→P2→P3")
    ok(s["no_id_ads"] == 2 and s["no_id_ads_low_signal"] == 1 and s["no_id_ads_low_any_model"] == 2, "no-id ads counted, low signal flagged")
    ok(all(t.get("visible_title") and "data_sku" not in t for t in r["no_id"]), "no invented ID for no-id ads")

    # differing titles, same explicit other model on both → stays OTHER (excluded), titles kept
    rv = screen([card(1, "5001", "清风B913A1S擦手纸200抽*20包", "¥89"),
                 card(2, "5001", "清风B913A1S擦手纸商用整箱", "¥89", ad=True)],
                [{"box_text": "清风B913A ¥ 99", "price_text": "¥99", "page": 1},
                 {"box_text": "清风B913A ¥ 99", "price_text": "¥99", "page": 2}], T)
    pv = rv["products"][0]
    ok(pv["model_judgement"] == MODEL_OTHER and pv["bucket"] is None and len(pv["all_titles"]) == 2,
       "title variants with same other-model judgement stay excluded")
    ok(rv["summary"]["no_id_ads"] == 1 and rv["summary"]["no_id_ads_raw_records"] == 2
       and rv["no_id"][0]["pages_seen"] == [1, 2], "no-id tile repeated across pages merged with pages_seen")

    # red line is mandatory
    try:
        resolve_target(argparse.Namespace(batch_excel=None, sku=None, expected_model="B913A", red_line=None, expected_brand=None))
        fails.append("missing red line must fail")
    except SystemExit:
        pass

    # brand: only explicit other brand without target brand; unknown brand stays P2; target model never excluded
    TB = {**T, "expected_brand": "清风"}
    bc = [card(1, "2001", "心相印抽纸 3层150抽*24包", "¥43.9"),
          card(2, "2002", "擦手纸抽取式200张厨房公共", "¥95"),
          card(3, "2003", "清风 心相印同款擦手纸", "¥90"),
          card(4, "2004", "心相印 B913A", "¥90")]
    rb = screen(bc, [], TB)
    bb = {p["data_sku"]: p for p in rb["products"]}
    ok(bb["2001"]["other_brand"] == "心相印" and bb["2001"]["bucket"] is None, "explicit other brand excluded from review list")
    ok(bb["2002"]["bucket"] == BUCKET_P2 and not bb["2002"]["other_brand"], "no brand info → stays P2")
    ok(bb["2003"]["bucket"] == BUCKET_P2 and not bb["2003"]["other_brand"], "target brand present → not other brand")
    ok(bb["2004"]["bucket"] == BUCKET_P1, "target-model title never brand-excluded")
    ok(len(rb["summary"]["other_brand_low_excluded"]) == 1, "other-brand low exclusions listed")
    rb_off = screen(bc, [], TB, brand_filter=False)
    ok({p["data_sku"]: p["bucket"] for p in rb_off["products"]}["2001"] == BUCKET_P2, "brand filter off → P2")

    # p5f run dir mapping (new format) + old format without prices + cross-SKU guard
    with tempfile.TemporaryDirectory() as td:
        rd = Path(td) / "run_new"
        rd.mkdir()
        (rd / "coverage.json").write_text(json.dumps({"run_id": "R", "expected_model": "B913A", "backend": "bsk"}), encoding="utf-8")
        occ = [
            {"card_occurrence_no": 1, "jd_product_id": "3001", "title": "清风B913A", "normalized_url": "https://item.jd.com/3001.html",
             "normalize_status": "constructed_from_data_sku", "page": 1, "position_on_page": 1, "ad_marked": False,
             "card_price_main_text": "¥120", "card_price_gray_text": "¥130", "card_price_label": "到手价", "card_price_status": "OK",
             "card_shop_name": "店A", "card_shop_status": "OK", "card_abs_y": 400, "occurrence_kind": "first_in_snapshot"},
            {"card_occurrence_no": 2, "jd_product_id": "3001", "title": "清风B913AX 政企", "normalized_url": "https://item.jd.com/3001.html",
             "normalize_status": "constructed_from_data_sku", "page": 1, "position_on_page": None, "ad_marked": True,
             "card_price_main_text": "¥120", "card_price_status": "OK", "card_shop_name": "店A", "card_abs_y": 2000,
             "occurrence_kind": "repeat_in_snapshot"},
            {"card_occurrence_no": 3, "jd_product_id": "3002", "title": "清风B913A", "normalized_url": "https://item.jd.com/3002.html",
             "page": 2, "card_price_main_text": None, "card_price_status": "MAIN_NODE_MISSING", "card_abs_y": 500},
        ]
        (rd / "card_occurrences.json").write_text(json.dumps(occ, ensure_ascii=False), encoding="utf-8")
        (rd / "no_sku_ad_tiles.json").write_text(json.dumps([{"price_text": "¥99", "visible_text": "清风B913A ¥ 99", "page": 1}], ensure_ascii=False), encoding="utf-8")
        src = load_p5f_run(rd)
        ok(src["input_format"] == "p5f_card_occurrences" and len(src["records"]) == 3, "p5f new format read")
        r5 = screen(src["records"], src["tiles"], T)
        b5 = {p["data_sku"]: p for p in r5["products"]}
        ok(b5["3001"]["model_judgement"] == MODEL_CONFLICT and b5["3001"]["bucket"] == BUCKET_P3, "p5f repeat slot keeps conflict → P3")
        ok(b5["3001"]["shop"] == "店A" and b5["3001"]["labels"][0] == "到手价", "p5f shop/label mapped")
        ok(not b5["3002"]["price_known"] and b5["3002"]["bucket"] is None, "p5f missing price node → unknown")
        ok(r5["summary"]["no_id_ads_low_signal"] == 1, "p5f no-id tile low signal")

        ro = Path(td) / "run_old"
        ro.mkdir()
        (ro / "coverage.json").write_text(json.dumps({"run_id": "O", "expected_model": "B913A"}), encoding="utf-8")
        (ro / "occurrences.json").write_text(json.dumps([{"jd_product_id": "4001", "title": "清风B913A", "normalized_url": "u", "page": 1}]), encoding="utf-8")
        so = load_p5f_run(ro)
        r6 = screen(so["records"], so["tiles"], T)
        ok(so["input_format"] == "p5f_occurrences_no_card_price" and r6["summary"]["price_unknown"] == 1
           and r6["summary"]["candidates_total"] == 0 and "NOT_CAPTURED" in r6["summary"]["price_unknown_reasons"], "old p5f → price unknown, no candidate")

        (rd / "coverage.json").write_text(json.dumps({"run_id": "R", "expected_model": "B913AC"}), encoding="utf-8")
        try:
            run(argparse.Namespace(batch_excel=None, sku="B913A", expected_model="B913A", red_line="127", expected_brand=None,
                                   cards=None, p5f_run=str(rd), no_id_ads=None, out_root=td, no_brand_filter=False))
            fails.append("cross-SKU p5f run must be refused")
        except SystemExit:
            pass

    with tempfile.TemporaryDirectory() as td:
        out = Path(td)
        write_csv(out / "candidates.csv", r, T["red_line"])
        write_xlsx(out / "report.xlsx", r, T["red_line"])
        write_html(out / "report.html", r, T["red_line"], {"cards_path": "selfcheck", "generated_at_utc": "selfcheck"})
        v = verify_outputs(out, r)
        ok(v["consistent"] and v["candidates"] == 4, f"outputs consistent {v}")
        ok("<script" not in (out / "report.html").read_text(encoding="utf-8").lower(), "html has no script")

    if fails:
        print("SELF-CHECK FAIL:")
        for f in fails:
            print(" -", f)
        return 1
    print("SELF-CHECK OK (card-screen-v1)")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="P5-N offline search-card low-price screen")
    p.add_argument("--cards", type=str, help="card-probe cards.json (search-card records)")
    p.add_argument("--no-id-ads", type=str, default=None, help="no-ID ad tiles json (with --cards)")
    p.add_argument("--p5f-run", type=str, default=None, help="p5f collect-all run dir (card_occurrences.json)")
    p.add_argument("--expected-brand", type=str, default=None, help="override target brand (default: batch 品牌)")
    p.add_argument("--no-brand-filter", action="store_true", help="disable 明确其他品牌 classification")
    p.add_argument("--batch-excel", type=str, default=None, help="AFH batch_input.xlsx (per-SKU red line)")
    p.add_argument("--sku", type=str, default=None, help="business SKU row in --batch-excel")
    p.add_argument("--expected-model", type=str, default=None)
    p.add_argument("--red-line", type=str, default=None)
    p.add_argument("--out-root", type=str, default=None)
    p.add_argument("--self-check", action="store_true")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.self_check:
        return run_self_checks()
    if not args.cards and not args.p5f_run:
        raise SystemExit("--cards 或 --p5f-run 必填")
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
