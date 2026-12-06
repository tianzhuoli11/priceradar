"""
SKU exact-match layer (sku-exact-v1): decides whether a collected search card is the Excel target SKU, after
collection and before any price candidate reaches the dashboard. Pure functions, no I/O, no network.

Built on priceradar_model_match (complete-token boundary matching: B913A1S ≠ B913A1S2 / B913A1SX / B913A1C;
NFKC fullwidth→halfwidth; casefold; compatibility / negation context; joined models). This module adds:

  1. classes      EXACT_MATCH · REVIEW_REQUIRED · NOT_MATCH, one reason code + Chinese reason per title and per
                  product (a product = one JD id; all its titles must agree, otherwise REVIEW_REQUIRED);
  2. identity     accessory (纸巾盒 / 纸架 …), substitute (平替 / 替代 …), set / mixed (套装 / 组合装 …),
                  category word missing, layers / sheets-per-pack contradicting the Excel spec;
  3. suffix       B913A1S followed by ≥3 digits (B913A1S20020, B913A1S225 — seller glued a spec onto the model)
                  is REVIEW_REQUIRED, never EXACT; any other extension (B913A1S2, B913A1SX) is another model;
  4. packaging    explicit pack counts only (N包 / N提 / N袋 / N卷 / *N包) against the Excel box spec:
                  WHOLE (box count seen) · UNKNOWN (规格待核验) · OTHER_SPEC (another pack size → excluded from the
                  red-line comparison) · CONTRADICT (box count AND another size → REVIEW_REQUIRED).
Only EXACT_MATCH with WHOLE / UNKNOWN packaging is price-comparable. Nothing here confirms a price break.
A title without the complete target model is never EXACT_MATCH; it is REVIEW_REQUIRED only when it names the
Excel brand and category word without contradicting the Excel spec (may be the target, cannot be proven).
"""

from __future__ import annotations

import importlib.util
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any

RULES_VERSION = "sku-exact-v1"
EXACT, REVIEW, NOT_MATCH = "EXACT_MATCH", "REVIEW_REQUIRED", "NOT_MATCH"
CLASS_ZH = {EXACT: "精确匹配", REVIEW: "待人工确认", NOT_MATCH: "不匹配"}
PACK_WHOLE, PACK_UNKNOWN, PACK_OTHER, PACK_CONTRADICT = "WHOLE", "UNKNOWN", "OTHER_SPEC", "CONTRADICT"
PACK_ZH = {PACK_WHOLE: "疑似目标整箱规格", PACK_UNKNOWN: "规格待核验", PACK_OTHER: "其他包装规格，不与整箱红线比较",
           PACK_CONTRADICT: "包装规格矛盾"}
SOURCE = "京东搜索卡片标题"

_here = Path(__file__).resolve().parent
if "priceradar_model_match" in sys.modules:
    mm = sys.modules["priceradar_model_match"]
else:
    _spec = importlib.util.spec_from_file_location("priceradar_model_match", _here / "priceradar_model_match.py")
    mm = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(mm)

ACCESSORY_WORDS = ("纸巾盒", "擦手纸盒", "手纸盒", "抽纸盒", "纸盒子", "纸巾架", "擦手纸架", "手纸架", "纸架", "纸巾机",
                   "擦手纸机", "分配器", "取纸器", "出纸器", "挂架", "支架", "置物架", "收纳盒", "纸巾箱")
COMPAT_WORDS = ("适用", "适配", "配套", "兼容", "专用于", "可装", "可放", "用于装", "装入")
SUBSTITUTE_NOT = ("平替", "替代", "代替", "对标", "媲美", "可替换")
SUBSTITUTE_REVIEW = ("同款", "类似", "仿")
SET_WORDS = ("套装", "组合装", "套餐", "混合装", "搭配装", "礼包", "多款", "混发")
SMALL_WORDS = ("体验装", "试用", "便携", "旅行装", "小包装", "单包销售", "单包售", "单包装", "单拍")
LAYER_WORDS = {"单层": 1, "双层": 2, "三层": 3, "四层": 4, "五层": 5}

PACK_COUNT_RE = re.compile(r"(?<![\d.])(\d{1,3})\s*(?:包|提|袋|卷)")
PACK_TIMES_RE = re.compile(r"[*×xX]\s*(\d{1,3})(?=\s*(?:包|提|袋|卷|$|[\s)）】\]，,;；/]))")
LAYER_RE = re.compile(r"(?<!\d)(\d)\s*层")
SHEET_RE = re.compile(r"(?<![\d.])(\d{2,4})\s*(?:张|抽)")
CJK_RUN_RE = re.compile(r"[一-鿿]+")


def _norm(s: Any) -> str:
    return unicodedata.normalize("NFKC", str(s or "")).casefold()


def _int(v: Any) -> int | None:
    m = re.search(r"\d+", str(v or ""))
    return int(m.group(0)) if m else None


def target_profile(target: dict[str, Any]) -> dict[str, Any]:
    """What the Excel row says about the product: model, brand, category word, layers, sheets, box / mid."""
    pkg = target.get("packaging") or {}
    name = unicodedata.normalize("NFKC", str(pkg.get("name") or ""))
    runs = CJK_RUN_RE.findall(name)
    brand = target.get("expected_brand") or (runs[0] if runs and name.startswith(runs[0]) and 2 <= len(runs[0]) <= 4 else None)
    category = next((r for r in reversed(runs) if r.endswith(("纸", "巾")) and len(r) >= 2 and r != brand), None)
    box = _int(pkg.get("box"))
    mid = _int(pkg.get("mid")) if str(pkg.get("mid") or "").strip() not in ("", "-") else None
    return {"model": target.get("expected_model") or target.get("business_sku"), "brand": brand, "category": category,
            "family_char": category[-1] if category else None, "layers": _int(pkg.get("layers")),
            "sheets": _int(pkg.get("spec")), "box": box, "mid": mid,
            "pack_targets": sorted({box} | ({box * mid} if box and mid else set())) if box else []}


def _spec_conflicts(t: str, prof: dict[str, Any]) -> list[str]:
    out = []
    layers = {int(x) for x in LAYER_RE.findall(t)} | {v for k, v in LAYER_WORDS.items() if k in t}
    if prof["layers"] and layers and prof["layers"] not in layers:
        out.append(f"层数 {','.join(map(str, sorted(layers)))} ≠ 原表 {prof['layers']} 层")
    sheets = {int(x) for x in SHEET_RE.findall(t)}
    if prof["sheets"] and sheets:
        ok = {prof["sheets"]} | ({prof["sheets"] * prof["box"]} if prof["box"] else set())
        if prof["box"] and prof["mid"]:
            ok.add(prof["sheets"] * prof["box"] * prof["mid"])
        if not sheets & ok:
            out.append(f"每包张/抽数 {','.join(map(str, sorted(sheets)))} ≠ 原表 {prof['sheets']}")
    return out


def pack_assessment(titles: list[str], prof: dict[str, Any]) -> dict[str, Any]:
    """Sales unit from explicit pack counts in the card titles; never guessed, never a price."""
    if not prof["pack_targets"]:
        return {"status": PACK_UNKNOWN, "detail": "原表箱规缺失", "counts": []}
    counts: set[int] = set()
    small = None
    for t in titles:
        t = unicodedata.normalize("NFKC", t or "")
        counts |= {int(x) for x in PACK_COUNT_RE.findall(t)} | {int(x) for x in PACK_TIMES_RE.findall(t)}
        small = small or next((w for w in SMALL_WORDS if w in t), None)
    counts = {c for c in counts if 0 < c < 1000}
    targets = set(prof["pack_targets"])
    hit = sorted(counts & targets)
    others = sorted(c for c in counts if c not in targets and c != prof["mid"])
    spec = f"原表箱规 {prof['box']}" + (f"×{prof['mid']}" if prof["mid"] else "")
    if hit and (others or small):
        return {"status": PACK_CONTRADICT, "counts": sorted(counts),
                "detail": f"标题同时出现 {','.join(map(str, hit))} 与 {','.join(map(str, others))}{small or ''}；{spec}"}
    if hit:
        return {"status": PACK_WHOLE, "counts": sorted(counts), "detail": f"标题含 {','.join(map(str, hit))}；{spec}"}
    if others or small:
        return {"status": PACK_OTHER, "counts": sorted(counts),
                "detail": f"标题：{small or ''}{(' 数量 ' + ','.join(map(str, others))) if others else ''}；{spec}"}
    return {"status": PACK_UNKNOWN, "counts": [], "detail": f"标题没有可比的包装数量；{spec}"}


def classify_title(title: str, prof: dict[str, Any]) -> dict[str, Any]:
    """One title → (class, reason code, Chinese reason, evidence). Conservative: unsure → REVIEW_REQUIRED."""
    t = unicodedata.normalize("NFKC", title or "")
    exp = mm.normalize_model_token(prof["model"] or "")
    r = mm.classify_title_models(t, expected_model=prof["model"] or "")
    toks = r.get("observed_model_tokens") or []
    prod = [x["normalized"] for x in toks if x["context_kind"] == "product"]
    others = sorted({x for x in prod if x != exp})
    glued = [x for x in others if x.startswith(exp) and x[len(exp):].isdigit() and len(x) - len(exp) >= 3]
    ext_other = [x for x in others if x not in glued]
    ev = {"title": title, "tokens": prod, "matcher": r.get("reason"), "rules": [mm.RULES_VERSION, RULES_VERSION]}

    def out(cls: str, code: str, zh: str, **kw: Any) -> dict[str, Any]:
        return {"class": cls, "reason": code, "reason_zh": zh, "evidence": {**ev, **kw}}

    if not exp:
        return out(REVIEW, "target_model_missing", "原表没有完整型号")
    if not t.strip():
        return out(NOT_MATCH, "empty_title", "标题为空")
    has_target = exp in prod
    if has_target:
        if r["classification"] == mm.CLASS_MULTI or ext_other or glued:
            if glued and not ext_other and not r.get("multi_joins"):
                return out(REVIEW, "model_glued_suffix", f"型号后紧跟数字（{','.join(glued)}），疑似规格粘连或版本后缀", others=others)
            return out(REVIEW, "multiple_models", f"标题同时出现目标型号与其他型号（{','.join(others) or '连写型号'}）", others=others)
        n = _norm(t)
        acc = next((w for w in ACCESSORY_WORDS if w in n), None)
        if acc:
            if any(w in n for w in COMPAT_WORDS):
                return out(NOT_MATCH, "accessory_for_target", f"标题表明是配件（{acc}），仅适用于该型号")
            return out(REVIEW, "accessory_word", f"标题含配件字样（{acc}），可能是配件或赠品")
        sub = next((w for w in SUBSTITUTE_NOT if w in n), None)
        if sub:
            return out(NOT_MATCH, "substitute", f"标题表明是替代品（{sub}）")
        sub = next((w for w in SUBSTITUTE_REVIEW if w in n), None)
        if sub:
            return out(REVIEW, "substitute_ambiguous", f"标题含「{sub}」，商品身份待确认")
        st = next((w for w in SET_WORDS if w in n), None)
        if st:
            return out(REVIEW, "set_or_mixed", f"标题含「{st}」，可能是组合或混合套装")
        if prof["family_char"] and prof["family_char"] not in t:
            return out(REVIEW, "category_missing", f"标题没有「{prof['family_char']}」字样，品类待确认")
        conf = _spec_conflicts(t, prof)
        if conf:
            return out(REVIEW, "spec_conflict", "型号一致但规格与原表不同：" + "；".join(conf), conflicts=conf)
        return out(EXACT, "standalone_full_model", f"标题含独立完整型号 {prof['model']}")
    if others:
        pref = [x for x in others if x.startswith(exp)]
        if glued and not ext_other:
            return out(REVIEW, "model_glued_suffix", f"只出现 {','.join(glued)}：疑似目标型号后粘连规格数字", others=others)
        if pref:
            return out(NOT_MATCH, "other_model_extension", f"型号为 {','.join(pref)}，不是 {prof['model']}", others=others)
        return out(NOT_MATCH, "other_model", f"标题型号为 {','.join(others)}，不是 {prof['model']}", others=others)
    if r.get("reason") == "expected_only_in_compat_or_negation":
        return out(NOT_MATCH, "compat_or_negation_only", "目标型号只出现在「适用 / 非」等描述中，不是商品本身")
    if r.get("reason") == "multi_model_join_ambiguous":
        return out(REVIEW, "multiple_models", "标题含连写的多个型号，无法确认", others=others)
    if prof["brand"] and prof["category"] and prof["brand"] in t and prof["category"] in t and not _spec_conflicts(t, prof):
        return out(REVIEW, "no_model_same_brand_category",
                   f"标题没有型号，但品牌「{prof['brand']}」与品类「{prof['category']}」和原表一致，可能是目标商品")
    return out(NOT_MATCH, "no_target_model", f"标题没有出现完整型号 {prof['model']}")


def classify_product(titles: list[str], target: dict[str, Any], prof: dict[str, Any] | None = None) -> dict[str, Any]:
    """All titles of one JD product id → one decision with reasons and source fields."""
    prof = prof or target_profile(target)
    titles = [t for t in dict.fromkeys(titles or []) if t is not None] or [""]
    per = [classify_title(t, prof) for t in titles]
    classes = {p["class"] for p in per}
    if classes == {EXACT}:
        cls, code, zh = EXACT, per[0]["reason"], per[0]["reason_zh"]
    elif classes == {NOT_MATCH}:
        cls, code, zh = NOT_MATCH, per[0]["reason"], per[0]["reason_zh"]
    elif EXACT in classes and NOT_MATCH in classes and REVIEW not in classes:
        cls, code, zh = REVIEW, "titles_disagree", "同一商品的多个标题判断不一致"
    else:
        p = next(p for p in per if p["class"] == REVIEW)
        cls, code, zh = REVIEW, p["reason"], p["reason_zh"]
    pack = pack_assessment(titles, prof) if cls == EXACT else {"status": None, "detail": "", "counts": []}
    if cls == EXACT and pack["status"] == PACK_CONTRADICT:
        cls, code, zh = REVIEW, "pack_contradiction", "型号精确匹配，但包装规格矛盾：" + pack["detail"]
    comparable = cls == EXACT and pack["status"] in (PACK_WHOLE, PACK_UNKNOWN)
    if cls == EXACT and not comparable:
        zh = zh + "；" + PACK_ZH[pack["status"]] + "（" + pack["detail"] + "）"
    return {"match_class": cls, "match_class_zh": CLASS_ZH[cls], "match_reason": code, "match_reason_zh": zh,
            "match_source": SOURCE, "match_rules": RULES_VERSION, "pack_status": pack["status"],
            "pack_status_zh": PACK_ZH.get(pack["status"], ""), "pack_detail": pack["detail"],
            "price_comparable": comparable, "match_titles": per}


def run_offline_checks() -> list[str]:
    tgt = {"business_sku": "B913A1S", "expected_model": "B913A1S", "expected_brand": None,
           "packaging": {"name": "清风1层200张/包*20擦手纸B913A1S", "layers": "1", "spec": "200张/包", "mid": "-", "box": "20"}}
    prof = target_profile(tgt)
    fails = []
    if (prof["brand"], prof["category"], prof["box"], prof["layers"], prof["sheets"]) != ("清风", "擦手纸", 20, 1, 200):
        fails.append(f"profile {prof}")
    cases = [
        ("清风B913A1S擦手纸200抽20包商用整箱", EXACT, PACK_WHOLE), ("（b913a1s）清风擦手纸 1层200张*20包", EXACT, PACK_WHOLE),
        ("清风Ｂ９１３Ａ１Ｓ擦手纸", EXACT, PACK_UNKNOWN), ("清风【B913A1S】擦手纸 整箱", EXACT, PACK_UNKNOWN),
        ("清风B913A1S2擦手纸20包", NOT_MATCH, None), ("清风B913A1SX擦手纸", NOT_MATCH, None), ("清风B913A擦手纸20包", NOT_MATCH, None),
        ("清风B913A1C擦手纸20包", NOT_MATCH, None), ("XB913A1S擦手纸", NOT_MATCH, None),
        ("清风B913A1S擦手纸 B913A1S20020用", REVIEW, None), ("清风擦手纸 风B913A1S225*198mm", REVIEW, None),
        ("清风B913A1S擦手纸【B913A1C】20包", REVIEW, None), ("B913A1S/B913A1C 擦手纸", REVIEW, None),
        ("适用清风B913A1S擦手纸的纸巾盒", NOT_MATCH, None), ("清风B913A1S擦手纸20包 送纸巾盒", REVIEW, None),
        ("B913A1S平替擦手纸20包", NOT_MATCH, None), ("清风B913A1S擦手纸套装20包", REVIEW, None),
        ("B913A1S 无线键盘鼠标", REVIEW, None), ("清风B913A1S擦手纸 3层200抽20包", REVIEW, None),
        ("清风B913A1S擦手纸 10包", EXACT, PACK_OTHER), ("清风B913A1S擦手纸 1层200抽x2包实惠装", EXACT, PACK_OTHER),
        ("清风B913A1S擦手纸 6包体验装", EXACT, PACK_OTHER), ("清风B913A1S擦手纸整箱20包 10包", REVIEW, None),
        ("清风B913A1S擦手纸225*198mm 200抽", EXACT, PACK_UNKNOWN),
        ("清风擦手纸200抽20包", REVIEW, None), ("清风抽纸S码4层75抽*30包 擦手纸", NOT_MATCH, None),
        ("双飞燕无线键盘鼠标套装", NOT_MATCH, None), ("", NOT_MATCH, None), ("非B913A1S 擦手纸", NOT_MATCH, None),
    ]
    for title, cls, pack in cases:
        r = classify_product([title], tgt, prof)
        if r["match_class"] != cls or (pack and r["pack_status"] != pack):
            fails.append(f"{title!r}: want {cls}/{pack} got {r['match_class']}/{r['pack_status']} ({r['match_reason']})")
    two = classify_product(["清风B913A1S擦手纸20包", "清风B913A1C擦手纸20包"], tgt, prof)
    if two["match_class"] != REVIEW:
        fails.append(f"titles disagreeing must be REVIEW: {two['match_class']}")
    for title in ("清风B913A1S擦手纸 10包", "清风B913A1S擦手纸整箱20包 10包", "清风擦手纸200抽20包"):
        if classify_product([title], tgt, prof)["price_comparable"]:
            fails.append(f"must not be price-comparable: {title}")
    return fails


if __name__ == "__main__":
    f = run_offline_checks()
    print("OK " + RULES_VERSION if not f else "FAILED\n - " + "\n - ".join(f))
    raise SystemExit(1 if f else 0)
