"""
P10: user-uploaded price-monitoring .xlsx → fast-mode targets (read-only, offline).

Accepts the AFH layout, close variants of it (header position / common header names) and the
existing batch template. Red lines come from THIS file only. Nothing is guessed: a missing or
non-numeric red line, an unclear unit, currency or SKU, or two possible red-line columns is
reported instead of being used.

Reuses priceradar_afh_import (amount / model / banned rules) and priceradar_excel_input
(validation of the batch template).
"""

from __future__ import annotations

import importlib.util
import re
import unicodedata
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

SCRIPTS_DIR = Path(__file__).resolve().parent


def _load(stem: str) -> Any:
    spec = importlib.util.spec_from_file_location(f"upload_{stem}", SCRIPTS_DIR / f"{stem}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


afh = _load("priceradar_afh_import")
xi = _load("priceradar_excel_input")

MAX_FILE_BYTES = 10 * 1024 * 1024
HEADER_SEARCH_ROWS = 15
MAX_QUERY_LEN = 50
UNIT_OK = "箱"
CURRENCY_OK = {"CNY", "RMB", "人民币", "元", "¥"}

# normalised header names, in priority order
ALIASES: dict[str, tuple[str, ...]] = {
    "model": ("期望型号", "商品型号", "产品型号", "型号"),
    "sku": ("监控SKU", "业务SKU", "SKU/商品型号", "SKU/型号", "SKU型号", "监控型号", "SKU"),
    "category": ("品类",),
    "name": ("品名", "商品名称", "产品名称", "商品名"),
    "brand": ("品牌",),
    "layers": ("层数",),
    "spec": ("单包抽数/克重", "规格", "目标规格文案", "张/抽数"),
    "mid": ("中包/提入数",),
    "box": ("箱规数量", "箱规", "每箱包数"),
    "unit": ("计价单位", "比较单位", "单位"),
    "currency": ("币种",),
    "enabled": ("启用(Y/N)", "启用"),
    "kind": ("行类型(BUSINESS/TEST)",),
    "query": ("搜索词",),
}
RED_HEADER_RE = re.compile(r"^(?:\d{2,4}年)?(?:新)?(?:管控价|红线)(?:价|价格|金额)?(?:\((?P<u>[^)]*)\))?$")
RED_HEADER_UNITS = {"": None, "元": None, "人民币": None, "CNY": None, "元/箱": "箱", "人民币/箱": "箱", "CNY/箱": "箱"}
BOX_RE = re.compile(r"^(\d+)(?:包|卷|提|袋)?(?:/箱)?$")


def norm(v: Any) -> str:
    """Header key: NFKC, no whitespace / required-mark, upper-case ASCII."""
    return re.sub(r"[\s*]+", "", unicodedata.normalize("NFKC", afh._s(v))).upper()


def find_header(rows: list[tuple[Any, ...]]) -> dict[str, Any] | None:
    for i, row in enumerate(rows[:HEADER_SEARCH_ROWS]):
        names = [norm(c) for c in row]
        reds = [j for j, n in enumerate(names) if RED_HEADER_RE.match(n)]
        cols: dict[str, int] = {}
        for key, aliases in ALIASES.items():
            hit = next((a for a in aliases if a in names), None)
            if hit is not None:
                cols[key] = names.index(hit)
        if reds and ("sku" in cols or "model" in cols):
            return {"index": i, "cols": cols, "reds": reds, "names": names, "raw": [afh._s(c) for c in row]}
    return None


def fail(message: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "error": message, "targets": [], "excluded": [], **extra}


def strict_amount(v: Any) -> Decimal | None:
    """afh._amount, but an amount finer than one fen is rejected instead of rounded."""
    d = afh._amount(v)
    if d is None:
        return None
    if isinstance(v, float):
        return d if abs(Decimal(repr(v)) - d) < Decimal("0.000001") else None
    return d if Decimal(afh._s(v).replace(",", "")) == d else None


def parse_upload(path: Path, *, sheet: str | None = None, red_column: str | None = None) -> dict[str, Any]:
    path = Path(path)
    if path.suffix.lower() != ".xlsx":
        return fail("只支持 .xlsx 表格，请另存为 .xlsx 后再上传")
    if not path.is_file():
        return fail("找不到上传的表格文件")
    if path.stat().st_size > MAX_FILE_BYTES:
        return fail("表格超过 10MB，请只保留监控清单后再上传")
    try:
        wb = load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 — any unreadable workbook is an input error
        return fail(f"表格无法读取（{type(exc).__name__}），请确认是有效的 .xlsx")
    try:
        if sheet and sheet not in wb.sheetnames:
            return fail("指定的工作表不存在", sheets=wb.sheetnames)
        found = []
        for name in [sheet] if sheet else wb.sheetnames:
            ws = wb[name]
            if hasattr(ws, "reset_dimensions"):
                ws.reset_dimensions()  # files from some editors store a wrong used range
            rows = list(ws.iter_rows(values_only=True))
            h = find_header(rows)
            if h:
                found.append((name, rows, h))
    finally:
        wb.close()
    if not found:
        return fail("没有找到同时含「SKU/型号」和「红线/管控价」列的表头，不猜测列含义")
    if len(found) > 1:
        return fail("多个工作表都像监控清单，请指定使用哪一个", sheets=[f[0] for f in found])
    sheet_name, rows, h = found[0]
    cols, reds = h["cols"], h["reds"]
    if red_column:
        reds = [j for j in reds if h["names"][j] == norm(red_column)]
    if len(reds) != 1:
        return fail("红线列不唯一或不存在，请指定列名，不猜测使用哪一列",
                    red_columns=[h["raw"][j] for j in h["reds"]])
    red_col = reds[0]
    red_unit_key = RED_HEADER_RE.match(h["names"][red_col]).group("u") or ""

    template_errors: dict[int, str] = {}
    if sheet_name == "输入" and h["index"] == 0 and "currency" in cols and "model" in cols and "sku" in cols:
        checked = xi.parse_batch_excel(path)
        template_errors = {r["excel_row"]: "；".join(r["errors"]) for r in checked.get("rejected") or []}

    sha = afh.sha256_file(path)
    configs = afh.registered_configs()
    candidates: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    banned_section = False
    key_col = cols.get("model", cols.get("sku"))

    for n, row in enumerate(rows[h["index"] + 1:], start=h["index"] + 2):
        val = lambda key: row[cols[key]] if key in cols and cols[key] < len(row) else None  # noqa: E731
        texts = [afh._s(c) for c in row]
        filled = [j for j, t in enumerate(texts) if t]
        if not filled:
            continue
        if key_col < len(row) and red_col < len(row) and norm(row[key_col]) == h["names"][key_col] \
                and norm(row[red_col]) == h["names"][red_col]:
            continue  # repeated header
        if len(filled) == 1 and not afh.MODEL_TOKEN_RE.match(texts[filled[0]]):
            note = texts[filled[0]]
            if afh.BANNED_TEXT[:2] in note or "不得上架" in note:
                banned_section = True
            continue

        sku_cell, model_cell = afh._s(val("sku")), afh._s(val("model"))
        raw_sku = model_cell or sku_cell
        red_value = row[red_col] if red_col < len(row) else None
        red_raw = afh._s(red_value)
        box = afh._s(val("box"))
        m_box = BOX_RE.match(box.replace(" ", ""))
        pkg = {"category": afh._s(val("category")), "name": afh._s(val("name")), "layers": afh._s(val("layers")),
               "spec": afh._s(val("spec")), "mid": afh._s(val("mid")), "box": m_box.group(1) if m_box else box,
               "unit": afh._s(val("unit")) or RED_HEADER_UNITS.get(red_unit_key) or ""}
        base = {"source_row": n, "sku_cell": raw_sku, "red_line_raw": red_raw, "packaging": pkg}

        def reject(code: str, why: str) -> None:
            excluded.append({**base, "decision": code, "decision_zh": why})

        if afh._s(val("enabled")).upper() in {"N", "NO", "FALSE", "0", "否", "停用"}:
            reject("DISABLED", "表中标为停用")
            continue
        if banned_section or afh.BANNED_TEXT in red_raw:
            reject("BANNED_SEPARATE", "禁售条目：单列，不进入价格筛选")
            continue
        if afh._s(val("kind")).lower() == "test":
            reject("TEST_ROW", "测试行，不进入采集")
            continue
        if not raw_sku:
            reject("MISSING_SKU", "缺少 SKU / 型号")
            continue
        if not afh.MODEL_TOKEN_RE.match(raw_sku):
            reject("PENDING_MODEL_MAPPING", "SKU 有歧义：不是单一完整型号，不猜测映射")
            continue
        if sku_cell and model_cell and sku_cell.upper() != model_cell.upper():
            reject("PENDING_MODEL_MAPPING", "SKU 列与型号列不一致，需确认")
            continue
        if n in template_errors:
            reject("TEMPLATE_INVALID", template_errors[n])
            continue
        if not red_raw:
            reject("MISSING_RED_LINE", "红线缺失（或公式没有计算结果），不猜测金额")
            continue
        red = strict_amount(red_value)
        if red is None:
            reject("REJECTED_INVALID_AMOUNT", "红线不是有效的人民币金额（正数、最多两位小数）")
            continue
        currency = norm(val("currency"))
        if red_unit_key not in RED_HEADER_UNITS or (currency and currency not in CURRENCY_OK):
            reject("UNCLEAR_CURRENCY", "红线币种或计价方式不明确")
            continue
        header_unit = RED_HEADER_UNITS[red_unit_key]
        if not pkg["unit"]:
            reject("MISSING_UNIT", "计价单位缺失，不猜测")
            continue
        if pkg["unit"] != UNIT_OK or (header_unit and header_unit != pkg["unit"]):
            reject("UNCLEAR_UNIT", "计价单位不明确或不是「箱」，不换算、不猜测")
            continue

        # Brand / query only. A red line is never taken from a product config.
        cfg = configs.get(raw_sku.upper())
        brand, brand_src = afh._s(val("brand")), "本次表格"
        if not brand:
            brand = afh._s((cfg or {}).get("expected_brand"))
            brand_src = f"已登记配置 {cfg['_path']}" if brand else ""
        query, query_src = afh._s(val("query")), "本次表格搜索词"
        if not query:
            query, query_src = (f"{brand} {raw_sku}", f"品牌（{brand_src}）+ 型号") if brand else (raw_sku, "型号本身")
        if len(query) > MAX_QUERY_LEN or query.startswith("-") or not query.isprintable() or raw_sku.upper() not in query.upper():
            reject("INVALID_QUERY", "搜索词或品牌无效（须含完整型号、不超过 50 字、不含控制字符）")
            continue

        candidates.append({
            **base, "decision": "FAST_ELIGIBLE", "decision_zh": "可用于高速模式",
            "business_sku": raw_sku.upper(), "expected_model": raw_sku, "red_line": red,
            "red_line_source": f"本次上传表格「{sheet_name}」第{n}行（{h['raw'][red_col]} {red}；sha256 {sha[:12]}…）",
            "expected_brand": brand or None, "expected_brand_source": brand_src or None,
            "search_query": query, "search_query_source": query_src, "in_strict_batch": False,
            "packaging_text": f"{pkg['name']}｜{pkg['layers']}层｜{pkg['spec']}｜中包/提 {pkg['mid']}｜箱规 {pkg['box']}{pkg['unit']}",
        })

    seen = Counter(t["business_sku"] for t in candidates)
    targets = []
    for t in candidates:
        if seen[t["business_sku"]] > 1:
            excluded.append({k: t[k] for k in ("source_row", "sku_cell", "red_line_raw", "packaging")}
                            | {"decision": "REJECTED_DUPLICATE_MODEL", "decision_zh": "型号在表中重复，需确认使用哪一行"})
        else:
            targets.append(t)
    excluded.sort(key=lambda x: x["source_row"])
    result = {"afh_sha256": sha, "sheet": sheet_name, "red_column": h["raw"][red_col], "targets": targets,
              "excluded": excluded, "strict_batch_crosscheck": [],
              "counts": {"valid": len(targets), "excluded": len(excluded), "fast_eligible": len(targets),
                         "banned_rows": sum(x["decision"] == "BANNED_SEPARATE" for x in excluded)}}
    if not targets:
        return {**result, "ok": False, "error": "表中没有可以巡检的有效 SKU"}
    return {**result, "ok": True}
