"""
P5-P: multi-SKU fast search-card price batch (BSK p5f → p5n → batch report).

Targets come from the ORIGINAL AFH sheet (read-only) — each SKU keeps its own model,
search query, red line (Decimal) and raw packaging text. The imported strict batch
(batch_input.xlsx, priceradar_excel_input) is used to cross-check and to reuse its
search query / brand. Fast mode needs only a clear single model + a valid red line;
packaging is kept for human reference and review ordering only.

Per SKU:
  p5f official CLI (BSK, --force-navigate, own run dir)  → search-context check
  → p5n.run_screen with THIS SKU's target                 → review tiers (title hints)
Batch: batch_checkpoint.json after every SKU; access restriction / browser problem stops
the whole live batch; completed SKUs are never re-collected on --resume-batch.

Card prices are search-page clues only — never a confirmed take-home price or price break.

Usage:
  python scripts/p5p_fast_price_batch.py --list-targets --afh-source <AFH.xlsx> --batch-excel <batch_input.xlsx>
  python scripts/p5p_fast_price_batch.py --run --skus B913AC,B913A1S --max-pages 2 --browser <id> \
      --afh-source <AFH.xlsx> --batch-excel <batch_input.xlsx>
  python scripts/p5p_fast_price_batch.py --offline-from B913A=<p5f_run_dir> --afh-source ... --batch-excel ...
  python scripts/p5p_fast_price_batch.py --resume-batch <batch_id> --browser <id>
  python scripts/p5p_fast_price_batch.py --self-check
"""

from __future__ import annotations

import argparse
import csv
import html
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = Path(__file__).resolve().parent
BATCH_ROOT = (PROJECT_ROOT / "artifacts" / "fast_price_batch_runs").resolve()
RULES_VERSION = "fast-batch-v1"
PY = sys.executable
COLLECTOR_PASS_FDS: tuple[int, ...] = ()  # set only while p10_skill_entry.collector_guard holds the lock (POSIX)


def load_sibling(stem: str) -> Any:
    path = SCRIPTS_DIR / f"{stem}.py"
    spec = importlib.util.spec_from_file_location(f"p5p_{stem}", path)
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPTS_DIR))
    spec.loader.exec_module(mod)
    return mod


afh = load_sibling("priceradar_afh_import")
xi = load_sibling("priceradar_excel_input")
p5n = load_sibling("p5n_card_price_screen")
sx = load_sibling("priceradar_sku_exact")  # sku-exact-v1: EXACT_MATCH / REVIEW_REQUIRED / NOT_MATCH after collection
bsk_rt = load_sibling("p5_bsk_runtime")  # BrowserSkill control stop-reason vocabulary only (no browser calls here)
perf_mod = load_sibling("priceradar_perf")  # v4.2.3-p5: derived performance summary (statistics only)
rpaths = load_sibling("priceradar_paths")  # paths-v1: recorded paths resolve inside THIS runtime
ptr = load_sibling("priceradar_run_pointer")  # v4.2.3-p5 R1/R2: pause decisions, Active / Attempt run pointer

# ---------------------------------------------------------------- statuses

ST_PENDING = "NOT_RUN"
ST_COMPLETE = "COMPLETE"
ST_PARTIAL = "PARTIAL"
ST_STOPPED = "STOPPED_ACCESS"      # login / verification / rate limit / browser authorization
ST_FAILED = "FAILED"
ST_ZH = {ST_PENDING: "未运行", ST_COMPLETE: "完成", ST_PARTIAL: "部分覆盖", ST_STOPPED: "访问受限停止", ST_FAILED: "失败"}

ELIGIBLE = "FAST_ELIGIBLE"
BANNED = "BANNED_SEPARATE"
PENDING_MODEL = "PENDING_MODEL_MAPPING"
BAD_AMOUNT = "REJECTED_INVALID_AMOUNT"
DUPLICATE = "REJECTED_DUPLICATE_MODEL"
DECISION_ZH = {
    ELIGIBLE: "可用于高速模式",
    BANNED: "禁售（单列，不进入价格筛选）",
    PENDING_MODEL: "型号待确认（单元格不是单一型号，不猜测映射）",
    BAD_AMOUNT: "红线无效",
    DUPLICATE: "型号重复",
}
ACCESS_STOP_REASONS = {"SEARCH_RESTRICTED", "LOGIN_REQUIRED", "VERIFICATION_REQUIRED"}
# v4.2.3-p4 segmented collection (p5f STOP_SEGMENT_*): a segment stop is a normal, resumable return — never an
# access stop, never a completion. SEGMENT_RESUME_TOO_DEEP = re-walking to the breakpoint would not fit one call.
SEGMENT_STOP = "SEGMENT_LIMIT"
SEGMENT_TOO_DEEP = "SEGMENT_RESUME_TOO_DEEP"
assert (ptr.ST_PENDING, ptr.ST_COMPLETE, ptr.ST_PARTIAL, ptr.ST_STOPPED, ptr.ST_FAILED, ptr.SEGMENT_STOP, ptr.SEGMENT_TOO_DEEP) == (
    ST_PENDING, ST_COMPLETE, ST_PARTIAL, ST_STOPPED, ST_FAILED, SEGMENT_STOP, SEGMENT_TOO_DEEP)
assert set(bsk_rt.BSK_CONTROL_STOP_REASONS) <= ptr.BSK_CONTROL_STOPS | ptr.PAGE_DYNAMIC_STOPS
SEGMENT_HARD_MARGIN_S = 150  # hard kill = segment budget + margin (keeps one WorkBuddy call < ~600 s)

# ---------------------------------------------------------------- targets


def build_targets(afh_source: Path, batch_excel: Path | None) -> dict[str, Any]:
    """Read-only: AFH original rows → fast-mode targets + excluded rows + strict-batch cross-check."""
    src = Path(afh_source)
    sha = afh.sha256_file(src)
    items, _non = afh.read_source_rows(src, afh.DEFAULT_SHEET)
    batch_by_sku: dict[str, dict[str, Any]] = {}
    if batch_excel:
        parsed = xi.parse_batch_excel(Path(batch_excel))
        for it in parsed.get("valid_items") or []:
            batch_by_sku[str(it["business_sku"]).upper()] = it
    sku_counts = Counter(afh._s(it["sku"]).upper() for it in items if it["section"] == "price")
    targets, excluded, crosscheck = [], [], []
    for it in items:
        raw_sku = afh._s(it["sku"])
        sku = raw_sku.upper()
        red_raw = afh._s(it["red"])
        pkg = {"category": afh._s(it["category"]), "name": afh._s(it["name"]), "layers": afh._s(it["layers"]),
               "spec": afh._s(it["spec"]), "mid": afh._s(it["mid"]), "box": afh._s(it["box"]), "unit": afh._s(it["unit"])}
        base = {"source_row": it["source_row"], "sku_cell": raw_sku, "red_line_raw": red_raw, "packaging": pkg}
        if it["section"] != "price" or afh.BANNED_TEXT in red_raw:
            excluded.append({**base, "decision": BANNED, "decision_zh": DECISION_ZH[BANNED]})
            continue
        if not afh.MODEL_TOKEN_RE.match(raw_sku):
            excluded.append({**base, "decision": PENDING_MODEL, "decision_zh": DECISION_ZH[PENDING_MODEL]})
            continue
        if sku_counts[sku] > 1:
            excluded.append({**base, "decision": DUPLICATE, "decision_zh": DECISION_ZH[DUPLICATE]})
            continue
        red = afh._amount(it["red"])
        if red is None:
            excluded.append({**base, "decision": BAD_AMOUNT, "decision_zh": DECISION_ZH[BAD_AMOUNT]})
            continue
        b = batch_by_sku.get(sku)
        if b is not None:
            b_red = Decimal(str(b["red_line"])).quantize(Decimal("0.01"))
            crosscheck.append({"sku": sku, "source_row": it["source_row"], "afh_red_line": str(red), "batch_red_line": str(b_red),
                               "batch_excel_row": b.get("excel_row"), "batch_expected_model": b.get("expected_model"),
                               "match": b_red == red and str(b.get("expected_model")).upper() == sku and b.get("excel_row") == it["source_row"]})
        targets.append({
            **base, "decision": ELIGIBLE, "decision_zh": DECISION_ZH[ELIGIBLE],
            "business_sku": sku, "expected_model": raw_sku, "red_line": red,
            "red_line_source": f"AFH原表第{it['source_row']}行（26年新管控价 {red}；sha256 {sha[:12]}…）",
            "expected_brand": (b or {}).get("expected_brand") or None,
            "search_query": (b or {}).get("search_query") or raw_sku,
            "search_query_source": "batch_input.xlsx" if b and b.get("search_query") else "型号本身（未导入严格批次）",
            "in_strict_batch": b is not None,
            "packaging_text": f"{pkg['name']}｜{pkg['layers']}层｜{pkg['spec']}｜中包/提 {pkg['mid']}｜箱规 {pkg['box']}{pkg['unit']}",
        })
    return {"afh_source": str(src), "afh_sha256": sha, "targets": targets, "excluded": excluded,
            "strict_batch_crosscheck": crosscheck, "counts": {
                "price_rows": sum(1 for it in items if it["section"] == "price"),
                "banned_rows": sum(1 for e in excluded if e["decision"] == BANNED),
                "fast_eligible": len(targets), "excluded": len(excluded)}}


# ---------------------------------------------------------------- packaging hint (ordering only)

# Pack-count units only; per-pack specs (张/抽/克/米/段) never match.
COUNT_UNIT_RE = re.compile(r"(\d+)\s*(包|卷|提|袋)")
TIMES_RE = re.compile(r"[*×xX]\s*(\d+)(?!\d)")
# 「单包销售/单包售/单包装/单拍」= sold as a single pack (20261119 B913AC「清风单包销售…(20包/箱)」 was
# ranked A). Ordering hint only: a title with both 20包 and these words becomes「包装线索矛盾」.
SMALL_WORDS = ("体验装", "试用", "便携", "旅行装", "小包装", "单包销售", "单包售", "单包装", "单拍")
HINT_WHOLE, HINT_SMALL, HINT_OTHER_COUNT, HINT_UNKNOWN = "疑似目标整箱", "标题写明小包装", "包装数量与原表不同", "包装线索不明"
HINT_CONTRADICT = "包装线索矛盾"


def packaging_hint(title: str, pkg: dict[str, Any]) -> tuple[str, str]:
    """Title-only clue against THIS SKU's own AFH box spec. Never confirms or excludes."""
    box = afh._pos_int(pkg.get("box"))
    if not box:
        return HINT_UNKNOWN, "原表箱规缺失"
    mid = afh._pos_int(pkg.get("mid"))
    targets = {box} | ({box * mid} if mid else set())
    t = title or ""
    counts = [int(m.group(1)) for m in COUNT_UNIT_RE.finditer(t)] + [int(m.group(1)) for m in TIMES_RE.finditer(t)]
    counts = [c for c in counts if 0 < c < 1000]
    hit = sorted({c for c in counts if c in targets})
    small_word = next((w for w in SMALL_WORDS if w in t), None)
    smaller = sorted({c for c in counts if c not in targets and c != mid and c < min(targets)})
    if hit and (small_word or smaller):
        return HINT_CONTRADICT, (f"标题同时含 {','.join(map(str, hit))} 与 {small_word or ''}"
                                 f"{','.join(map(str, smaller))}；原表箱规 {box}")
    if hit:
        return HINT_WHOLE, f"标题含 {','.join(map(str, hit))}，原表箱规 {box}{'×' + str(mid) if mid else ''}"
    if small_word or (counts and max(counts) < min(targets)):
        return HINT_SMALL, f"标题：{small_word or ''}{(' 数量 ' + ','.join(map(str, counts))) if counts else ''}；原表箱规 {box}"
    if counts:
        return HINT_OTHER_COUNT, f"标题数量 {','.join(map(str, counts))}，原表箱规 {box}"
    return HINT_UNKNOWN, "标题无可比包装数量"


TIER_ORDER = {"A": 1, "B": 2, "A2": 3, "C": 4, "D": 5}
TIER_ZH = {
    "A": "A 型号匹配·疑似整箱·优先审核",
    "B": "B 型号未明确·疑似整箱·次优先",
    "A2": "A2 型号匹配·包装线索不明",
    "C": "C 型号匹配·标题写小包装·低优先",
    "D": "D 型号未明确·包装线索不足·待确认",
}


def review_tier(model_judgement: str, hint: str) -> str:
    match = model_judgement == p5n.MODEL_TARGET
    if hint == HINT_WHOLE:
        return "A" if match else "B"
    if match:
        return "C" if hint == HINT_SMALL else "A2"
    return "D"


# ---------------------------------------------------------------- collection (p5f official CLI)


def p5f_collect(target: dict[str, Any], *, browser: str, max_pages: int, timeout_s: int, log_dir: Path,
                focus_window: bool = True, resume_run_id: str | None = None, segment_pages: int | None = None,
                segment_seconds: int | None = None, owner_tag: str | None = None,
                scan_profile: str | None = None, nav_strategy: str | None = None) -> dict[str, Any]:
    """Run the official p5f CLI for ONE SKU. Always --force-navigate (never borrow another SKU's tab).

    focus_window → p5f --focus-window → `bsk session start --focus`: the Agent Window opens in
    the foreground. BSK's default is background (--no-focus), which on 20261118 left B913AC's
    tab hidden (30 cards, page turn timed out). There is no mid-session "activate" command, so a
    window hidden later is detected (TAB_HIDDEN) and the batch pauses for the user.
    """
    if resume_run_id:
        # p5f breakpoint resume: confirmed pages are not re-collected (p5f walks to next_page_to_collect)
        cmd = [PY, str(SCRIPTS_DIR / "p5f_collect_all_links.py"), "--resume", resume_run_id, "--backend", "bsk",
               "--browser", browser, "--force-navigate", "--max-pages", str(max_pages), "--search-timeout-seconds", str(timeout_s)]
    else:
        cmd = [PY, str(SCRIPTS_DIR / "p5f_collect_all_links.py"), "--query", target["search_query"], "--collect-all",
               "--backend", "bsk", "--browser", browser, "--force-navigate", "--max-pages", str(max_pages),
               "--search-timeout-seconds", str(timeout_s)]
    if focus_window:
        cmd.append("--focus-window")
    if segment_pages:
        cmd += ["--segment-pages", str(int(segment_pages))]
    if segment_seconds:
        cmd += ["--segment-seconds", str(int(segment_seconds))]
    if owner_tag:
        cmd += ["--owner-tag", owner_tag]
    if scan_profile:
        # v4.2.3-p5: only a batch created with an explicit scan profile passes one; p5f checks it against the run
        # checkpoint on resume (older batches pass nothing → the checkpoint's own profile, i.e. p4)
        cmd += ["--scan-profile", str(scan_profile)]
    if nav_strategy and nav_strategy != "walk":
        # v4.2.3-p5 P5-2 EXPERIMENT (per command, explicit only): resume navigation by the pager input
        cmd += ["--nav-strategy", str(nav_strategy)]
    cfg = PROJECT_ROOT / "config" / "products" / f"{target['business_sku'].lower()}.json"
    if cfg.is_file():
        cmd += ["--business-config", str(cfg)]
    t0 = time.time()
    # COLLECTOR_PASS_FDS (macOS/Linux only, set by p10_skill_entry.collector_guard): the collector inherits the
    # collector-lock file, so it keeps holding the lock even if the entry process that started it is killed.
    hard = int(segment_seconds) + SEGMENT_HARD_MARGIN_S if segment_seconds else timeout_s + 300
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=PROJECT_ROOT,
                              env={**os.environ, "PYTHONIOENCODING": "utf-8", "BSK_AUTO_START": "0"}, timeout=hard,
                              **({"pass_fds": COLLECTOR_PASS_FDS} if COLLECTOR_PASS_FDS else {}))
    except subprocess.TimeoutExpired as exc:
        # The collector was killed by this hard limit (not by WorkBuddy): record it so the entry can pause and the
        # confirmed pages can be adopted by run-recovery (owner_tag identifies the run).
        out = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        log = log_dir / f"p5f_{target['business_sku']}_{now_stamp()}_timeout.log"
        log.write_text(f"$ {' '.join(cmd)}\n\n--- killed after {hard} s ---\n{out}\n", encoding="utf-8")
        return {"run_dir": None, "exit_code": None, "timed_out": True, "hard_timeout_s": hard, "owner_tag": owner_tag,
                "elapsed_s": round(time.time() - t0, 1), "log": str(log), "stderr_tail": f"killed after {hard} s"}
    log = log_dir / f"p5f_{target['business_sku']}.log"
    if log.exists():  # never overwrite an earlier attempt's log
        log = log_dir / f"p5f_{target['business_sku']}_{now_stamp()}{'_resume' if resume_run_id else ''}.log"
    log.write_text(f"$ {' '.join(cmd)}\n\n--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}\n", encoding="utf-8")
    m = re.findall(r"^run_dir=(.+)$", proc.stdout or "", re.M)
    return {"run_dir": m[-1].strip() if m else None, "exit_code": proc.returncode, "elapsed_s": round(time.time() - t0, 1),
            "log": str(log), "stderr_tail": (proc.stderr or "").strip()[-400:], "owner_tag": owner_tag}


OVERLAP_RISK = 0.3  # same threshold as p5f CROSS_PAGE_OVERLAP_RISK (risk flag only)
RESUME_GAP_HOURS = 12  # pages collected further apart than this = a cross-day resume (report note only)


def resume_risk(pages: list[dict[str, Any]], page_hints: list[int], total_hint: int | None) -> list[str]:
    """Report-only notes (never a status change): the total-pages hint changed during the run, or two consecutive
    pages were collected more than RESUME_GAP_HOURS apart (a resume of an old checkpoint)."""
    notes = []
    seen = list(dict.fromkeys(page_hints))
    if len(seen) > 1:
        notes.append(f"采集过程中总页数提示有变化（{' → '.join(str(h) for h in seen)} 页），按最新的 {total_hint} 页计")
    timed = []
    for p in sorted(pages, key=lambda p: int(p.get("page") or 0)):
        try:
            timed.append((int(p["page"]), datetime.fromisoformat(str(p["collected_at_utc"]).replace("Z", "+00:00"))))
        except (KeyError, TypeError, ValueError):
            continue
    gaps = [(a, b, (tb - ta).total_seconds() / 3600) for (a, ta), (b, tb) in zip(timed, timed[1:])]
    long = [g for g in gaps if g[2] >= RESUME_GAP_HOURS]
    if long:
        a, b, h = max(long, key=lambda g: g[2])
        notes.append(f"第{a}页与第{b}页的采集相隔约 {h:.0f} 小时（跨日续采），期间搜索结果和商品排名可能已变化，"
                     "前后页面可能有重复或遗漏，供人工判断")
    return notes


def warn_tail(out: dict[str, Any]) -> str:
    parts = []
    if out.get("coverage_warning"):
        parts.append(out["coverage_warning"])
    for r in out.get("overlap_risk_pages") or []:
        parts.append(f"覆盖风险：第{r['page']}页 {r['repeated_from_earlier_pages']}/{r['raw']} 个商品在前面页面已出现（{r['ratio']:.0%}），"
                     "已保留为真实出现记录，实际新增商品少于页数所示，供人工判断")
    for u in out.get("collected_unconfirmed_pages") or []:
        parts.append(f"第{u['page']}页已采集 {u['cards']} 张、末页未确认（{u['coverage']}）")
    for n in out.get("resume_risk") or []:
        parts.append(f"提示：{n}")
    if out.get("transient_ids_total"):
        parts.append(f"{out['transient_ids_total']} 个翻页后临时卡片未出现在最终列表中，未计入该页")
    return "".join(f"；{p}" for p in parts)


def assess_run(target: dict[str, Any], run_dir: Path | None, collect: dict[str, Any]) -> dict[str, Any]:
    """Coverage / access / search-context verdict for one SKU's p5f run."""
    if not run_dir or not (run_dir / "coverage.json").exists():
        return {"status": ST_STOPPED if collect.get("exit_code") == 2 else ST_FAILED,
                "reason": f"p5f 未产出 coverage.json（exit={collect.get('exit_code')}）：{collect.get('stderr_tail') or ''}",
                "batch_stop": collect.get("exit_code") == 2}
    cov = json.loads((run_dir / "coverage.json").read_text(encoding="utf-8"))
    ck = json.loads((run_dir / "checkpoint.json").read_text(encoding="utf-8")) if (run_dir / "checkpoint.json").exists() else {}
    comp = cov.get("completeness") or {}
    pages = cov.get("pages") or []
    # pages-hint-v1: the total is the NEWEST hint — the final completeness reading, else the last page that showed one
    # (20261119 E706A p4: the last page lost its pager in a failed final read → the previous page's hint still counts).
    # Not the largest ever seen: results can change between segments (20261209 BJ02A1C: 共8页 on 12-06, 共7页 on
    # 12-08 → the report said "确认 7 页 / 共 8 页").
    page_hints = [p["total_pages_hint"] for p in sorted(pages, key=lambda p: int(p.get("page") or 0))
                  if isinstance(p.get("total_pages_hint"), int)]
    raw_hint = comp.get("total_pages_hint_raw")
    total_hint = raw_hint if isinstance(raw_hint, int) else (page_hints[-1] if page_hints else None)
    out = {
        "p5f_run_id": cov.get("run_id"), "query": cov.get("query"),
        "pages_confirmed": sum(1 for p in pages if bsk_rt.page_load_is_confirmed(p.get("page_load_coverage"))),
        "pages_visited": len(pages), "total_pages_hint": total_hint,
        "integrity": comp.get("integrity"), "stop_reason": comp.get("stop_reason"),
        "incomplete_reasons": comp.get("incomplete_reasons"), "budget_hit": comp.get("budget_hit"),
        "card_price_capture": cov.get("card_price_capture"), "checkpoint_status": ck.get("status"),
        "next_page_to_collect": ck.get("next_page_to_collect"),
        "started_at_utc": cov.get("started_at_utc"), "ended_at_utc": cov.get("ended_at_utc"),
    }
    # A page collected while the tab was hidden may not have lazy-loaded all cards
    # (20261118 B913AC: hidden → 30 cards, short page, next-page wait timed out).
    hidden_pages = []
    for p in pages:
        pf = run_dir / "pages" / f"page_{int(p['page']):03d}.json"
        if pf.exists():
            cs = json.loads(pf.read_text(encoding="utf-8")).get("card_stats_last") or {}
            if cs.get("document_visibility") == "hidden":
                hidden_pages.append({"page": p["page"], "cards": cs.get("extracted")})
    out["hidden_tab_pages"] = hidden_pages
    # Cross-page overlap: a coverage RISK for human review, never a turn failure / exclusion.
    out["overlap_risk_pages"] = [
        {"page": p["page"], "raw": p.get("raw_observed"), "repeated_from_earlier_pages": p.get("duplicate_global"),
         "ratio": round(p["duplicate_global"] / p["raw_observed"], 3)}
        for p in pages
        if int(p.get("page") or 0) > 1 and p.get("raw_observed") and (p.get("duplicate_global") or 0) / p["raw_observed"] >= OVERLAP_RISK
    ]
    out["resume_risk"] = resume_risk(pages, page_hints, total_hint)
    out["collected_unconfirmed_pages"] = [
        {"page": p["page"], "cards": p.get("raw_observed"), "coverage": p.get("page_load_coverage"), "detail": p.get("stop_reason_detail")}
        for p in pages if not bsk_rt.page_load_is_confirmed(p.get("page_load_coverage"))
    ]
    out["transient_ids_total"] = 0
    for p in pages:
        pf = run_dir / "pages" / f"page_{int(p['page']):03d}.json"
        if pf.exists():
            out["transient_ids_total"] += int((json.loads(pf.read_text(encoding="utf-8")).get("page_integrity") or {}).get("transient_count") or 0)
    if hidden_pages:
        out["coverage_warning"] = ("采集时标签页处于隐藏状态（document_visibility=hidden）："
                                   + "，".join(f"第{h['page']}页 {h['cards']} 张" for h in hidden_pages)
                                   + "；懒加载可能未完成，这些页不能视为完整采集")
        out["pages_confirmed_reliable"] = out["pages_confirmed"] - len(hidden_pages)
    note_p = run_dir / "USER_COVERAGE_NOTE.json"
    if note_p.exists():
        out["user_coverage_note"] = json.loads(note_p.read_text(encoding="utf-8"))
    # search context: this run must belong to THIS SKU's query
    kw = None
    osp = run_dir / "bsk_open_search.json"
    if osp.exists():
        kw = ((json.loads(osp.read_text(encoding="utf-8")).get("state") or {}).get("search_keyword_input"))
    out["search_keyword_input"] = kw
    # BrowserSkill control failure (v4.2.2: 20261128 Mac B913A1S navigate → cooperation_sync_required): the search
    # page was never confirmed, nothing was scrolled or counted. Stop the batch with the real cause — not a JD
    # restriction, not「商品为空」, not a card-slot problem.
    bsk_stop = str(comp.get("stop_reason") or "")
    if bsk_stop in bsk_rt.BSK_CONTROL_STOP_REASONS:
        fp = run_dir / "bsk_control_failure.json"
        fail = json.loads(fp.read_text(encoding="utf-8")) if fp.exists() else {}
        err = fail.get("bsk_error") or {}
        out["bsk_control_failure"] = {"stop_reason": bsk_stop, "detail": fail.get("detail"), "bsk_code": err.get("code"),
                                      "bsk_reason": err.get("reason"), "effect_state": err.get("effect_state"),
                                      "bsk_message": err.get("message"), "session_id": fail.get("session_id"),
                                      "evidence": str(fp) if fp.exists() else None}
        scrolls = fail.get("scrolls_issued")
        done_txt = ("未滚动、未采集" if not scrolls else f"已滚动 {scrolls} 次，停止页未计入覆盖")
        return {**out, "status": ST_STOPPED, "batch_stop": True,
                "reason": (f"BrowserSkill 浏览器控制异常：{bsk_rt.BSK_CONTROL_STOP_ZH[bsk_stop]}（{bsk_stop}"
                           + (f" / {err.get('code')}:{err.get('reason')}" if err.get("code") else "") + "）"
                           + (f"；{fail.get('detail')}" if fail.get("detail") else "")
                           + f"。{done_txt}；这不是京东风控或验证页，也不是商品为空。请先检查 BrowserSkill 任务窗口，再决定是否继续")}
    # JD verification / risk page: search redirected off search.jd.com (20261119 B915A →
    # cfe.m.jd.com「验证一下，购物无忧 / 快速验证」). p5f's text-based restriction check
    # did not catch it; treat as access restriction (stop batch), never as「末页未确认」.
    hosts = []
    if osp.exists():
        hosts.append(str((json.loads(osp.read_text(encoding="utf-8")).get("state") or {}).get("host") or ""))
    for p in pages:
        pf = run_dir / "pages" / f"page_{int(p['page']):03d}.json"
        if pf.exists():
            u = str(json.loads(pf.read_text(encoding="utf-8")).get("url_safe") or "")
            if "//" in u:
                hosts.append(u.split("/")[2])
    off = sorted({h for h in hosts if h and "search.jd.com" not in h})
    out["non_search_hosts"] = off
    if off:
        return {**out, "status": ST_STOPPED, "batch_stop": True,
                "reason": f"访问限制：搜索被重定向到非搜索页 {off}（京东安全验证/风控页），该 SKU 覆盖不完整，批次停止"}
    q_ok = (cov.get("query") or "").replace(" ", "") == target["search_query"].replace(" ", "")
    kw_ok = kw is None or target["expected_model"].upper() in str(kw).upper().replace(" ", "")
    # The search box read-back is a second check; when the page gives no value it is
    # explicitly UNVERIFIED (isolation then rests on the run's own query + --force-navigate).
    out["search_box_check"] = "SEARCH_BOX_UNVERIFIED" if kw is None else ("SEARCH_BOX_OK" if kw_ok else "SEARCH_BOX_MISMATCH")
    out["search_query_check"] = "QUERY_OK" if q_ok else "QUERY_MISMATCH"
    if not q_ok or not kw_ok:
        return {**out, "status": ST_FAILED, "batch_stop": False,
                "reason": f"搜索上下文不属于本 SKU：query={cov.get('query')!r} 搜索框={kw!r}（未筛选，防止串 SKU）"}
    tab_hidden = str(comp.get("stop_reason")) == "TAB_HIDDEN" or any("tab_hidden" in f or "TAB_HIDDEN" in f for f in comp.get("page_failures") or [])
    if tab_hidden:
        return {**out, "status": ST_STOPPED, "batch_stop": True,
                "reason": (f"浏览器标签页隐藏，已暂停（{comp.get('stop_reason')} {comp.get('page_failures') or ''}）；"
                           f"隐藏页不计入覆盖。请保持 BSK 窗口可见后人工续跑：p5f --resume {cov.get('run_id')} "
                           f"--backend bsk --max-pages <原预算>{warn_tail(out)}")}
    restricted = bool(comp.get("restricted")) or str(comp.get("stop_reason")) in ACCESS_STOP_REASONS or ck.get("status") == "PAUSED"
    if restricted:
        return {**out, "status": ST_STOPPED, "batch_stop": True, "reason": f"访问限制：{comp.get('stop_reason')}"}
    notes = warn_tail(out)  # hidden-tab warning + overlap risk + collected-unconfirmed + transient
    if comp.get("integrity") == "COMPLETE" and not out.get("coverage_warning"):
        return {**out, "status": ST_COMPLETE, "batch_stop": False, "reason": notes.lstrip("；") or None}
    if str(comp.get("stop_reason")) == SEGMENT_STOP:
        hint = out.get("total_pages_hint")
        return {**out, "status": ST_PARTIAL, "batch_stop": False, "segment_continue": True,
                "reason": (f"分段采集：已确认 {out['pages_confirmed']} 页" + (f" / 共 {hint} 页" if hint else "")
                           + f"，第{out.get('next_page_to_collect')}页起下次继续（不是完成，也不是访问限制）{notes}")}
    if str(comp.get("stop_reason")) == SEGMENT_TOO_DEEP:
        return {**out, "status": ST_PARTIAL, "batch_stop": False, "segment_too_deep": True,
                "reason": (f"续采需要先从第1页翻到第{out.get('next_page_to_collect')}页，超出单次调用时间预算，"
                           f"未打开浏览器；已确认 {out['pages_confirmed']} 页保留{notes}")}
    why = "页数预算" if comp.get("budget_hit") and not comp.get("page_failures") else f"{comp.get('stop_reason')} {comp.get('page_failures') or ''}"
    return {**out, "status": ST_PARTIAL, "batch_stop": False, "reason": f"部分覆盖：{why}{notes}"}


# ---------------------------------------------------------------- screening


MIN_EXTRACTION_RATE = Decimal("0.95")
BATCH_NOTICE = "搜索卡片价格初筛结果，实际到手价与规格需人工核验。未运行或部分覆盖的 SKU 不代表没有破价。"


def slot_quality(run_dir: Path) -> dict[str, Any]:
    """Live gate for card-slot merging: per counted page, first-seen slots must equal unique ids
    (any surplus = one card counted twice across scroll passes). Repeats = real ad/organic slots."""
    occ = json.loads((run_dir / "card_occurrences.json").read_text(encoding="utf-8")) if (run_dir / "card_occurrences.json").exists() else []
    pages = []
    for pg in sorted({o.get("page") for o in occ if o.get("page") is not None}):
        x = [o for o in occ if o.get("page") == pg]
        firsts = [o for o in x if o.get("occurrence_kind") != "repeat_in_snapshot"]
        ids = {o.get("jd_product_id") for o in x}
        pages.append({"page": pg, "slots": len(x), "unique_ids": len(ids), "first_seen_slots": len(firsts),
                      "repeat_slots": len(x) - len(firsts),
                      "drift_merged_observations": sum(1 for o in x for ob in (o.get("observations") or []) if ob.get("page_shift_applied")),
                      "max_observed_shift_px": max([abs(ob.get("page_shift_applied") or 0) for o in x for ob in (o.get("observations") or [])] or [0]),
                      "inflated": len(firsts) > len(ids)})
    return {"pages": pages, "ok": bool(pages) and not any(p["inflated"] for p in pages),
            "has_observation_trace": any(o.get("observations") for o in occ)}


def screen_sku(target: dict[str, Any], run_dir: Path, out_root: Path) -> dict[str, Any]:
    src = p5n.load_p5f_run(run_dir)
    p5n_target = {k: target[k] for k in ("business_sku", "expected_model", "red_line", "red_line_source", "expected_brand")}
    p5n_target.update({"currency": "CNY", "comparison_unit": target["packaging"].get("unit") or None, "batch_input_fingerprint": None})
    summary, res = p5n.run_screen(p5n_target, src, out_root)
    # sku-exact-v1: every collected product (not only the low ones) gets a class + reason; nothing is dropped from
    # the raw data, the full audit sits next to this attempt's p5n report (never overwrites an earlier attempt).
    prof = sx.target_profile(target)
    match = {str(p["data_sku"]): sx.classify_product(p["all_titles"], target, prof) for p in res["products"]}
    write_sku_match_audit(Path(summary["output_dir"]), target, res["products"], match)
    summary["sku_match"] = dict(Counter(m["match_class"] for m in match.values()))
    cands = []
    for p in res["candidates"]:
        hint, why = packaging_hint(p["title"], target["packaging"])
        tier = review_tier(p["model_judgement"], hint)
        m = match[str(p["data_sku"])]
        cands.append({**{k: v for k, v in m.items() if k != "match_titles"},
            "sku": target["business_sku"], "red_line": target["red_line"], "data_sku": p["data_sku"], "title": p["title"],
            "all_titles": p["all_titles"], "shop": p["shop"], "main_price": p["main_price"], "gray_price": p["gray_price"],
            "labels": " / ".join(x for x in p["labels"] if x), "screen_min": p["screen_min"], "screen_min_from": p["screen_min_from"],
            "below_by": target["red_line"] - p["screen_min"], "bucket": p["bucket"], "model_judgement": p["model_judgement"],
            "pack_hint": hint, "pack_hint_detail": why, "tier": tier, "pages": p["pages"], "product_url": p["product_url"],
            "ad_any": p["ad_any"], "review_status": p5n.REVIEW_DEFAULT,
        })
    cands.sort(key=lambda c: (TIER_ORDER[c["tier"]], c["screen_min"]))
    return {"summary": summary, "candidates": cands, "report_dir": summary["output_dir"]}


AUDIT_HEAD = ["SKU", "商品ID", "匹配分层", "匹配理由", "理由代码", "包装判断", "包装依据", "可与红线比较", "初筛最低金额",
              "原型号判断", "全部标题", "判断来源", "规则版本"]


def write_sku_match_audit(out_dir: Path, target: dict[str, Any], products: list[dict[str, Any]],
                          match: dict[str, dict[str, Any]], stem: str = "sku_match_audit") -> None:
    """All collected products of one SKU attempt with their class, reason and source fields (audit, never a board)."""
    rows = []
    for p in products:
        m = match[str(p["data_sku"])]
        rows.append({"sku": target["business_sku"], "data_sku": str(p["data_sku"]), "screen_min": p["screen_min"],
                     "model_judgement": p["model_judgement"], "all_titles": p["all_titles"], **m})
    write_json(out_dir / f"{stem}.json", rows)
    with (out_dir / f"{stem}.csv").open("x", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(AUDIT_HEAD)
        for r in rows:
            w.writerow([csv_guard(x) for x in (
                r["sku"], r["data_sku"], r["match_class_zh"] + "（" + r["match_class"] + "）", r["match_reason_zh"],
                r["match_reason"], r["pack_status_zh"], r["pack_detail"], "是" if r["price_comparable"] else "否",
                "" if r["screen_min"] is None else f"{r['screen_min']:.2f}", r["model_judgement"],
                " ‖ ".join(r["all_titles"]), r["match_source"], r["match_rules"])])


# ---------------------------------------------------------------- batch orchestration


def now_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def write_json(path: Path, obj: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for attempt in range(10):  # Windows: a scanner may briefly hold the file (local IO only)
        try:
            tmp.replace(path)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.05 * (attempt + 1))


def resume_action(entry: dict[str, Any], *, resume_partial: bool, retry_stopped: bool,
                  allow_fresh_retry: bool = False) -> str | None:
    """What a (re)run does with one SKU entry (v4.2.3-p5 R1: priceradar_run_pointer.decide is the matrix).

    NOT_RUN → fresh collection. COMPLETE → never. PARTIAL → p5f breakpoint resume (only with resume_partial).
    STOPPED_ACCESS / FAILED (only with retry_stopped, i.e. the user confirmed) → the SAME run continues from its
    breakpoint when its checkpoint can be resumed; never an automatic new run. A new run from page 1 (fresh_retry)
    only with allow_fresh_retry (the user's explicit decision), and then as an Attempt Run that cannot replace
    confirmed coverage unless it is complete. Blocked cases (history selection, broken checkpoint, wrong search
    context) return None and are reported by decide().
    """
    return ptr.decide(entry, resume_partial=resume_partial, retry_stopped=retry_stopped,
                      allow_fresh_retry=allow_fresh_retry)["action"]


def archive_sku_candidates(batch_dir: Path, sku: str, attempt_no: int) -> None:
    p = batch_dir / "skus" / sku / "batch_candidates_sku.json"
    if p.exists():
        p.rename(p.with_name(f"batch_candidates_sku.attempt{attempt_no}.json"))


def accept_run_result(batch_dir: Path, entry: dict[str, Any], t: dict[str, Any], rd: Path | None, collect: dict[str, Any],
                      verdict: dict[str, Any] | None = None) -> dict[str, Any]:
    """Make one p5f run's result the SKU's Active Run result: verdict, screen, candidates, slot / extraction quality.

    Every field of the previous verdict is cleared first (v4.2.3-p5: a stale `segment_continue` of an earlier segment
    survived into later BrowserSkill / NO_PROGRESS verdicts). Returns {batch_stop, quality_stop} for the caller."""
    verdict = verdict if verdict is not None else assess_run(t, rd, collect)
    for k in ptr.VERDICT_KEYS + ptr.RESULT_KEYS:
        entry.pop(k, None)
    entry["collect"] = collect
    entry.update({k: v for k, v in verdict.items() if k != "batch_stop"})
    out: dict[str, Any] = {"batch_stop": f"{entry['sku']}: {verdict.get('reason')}" if verdict.get("batch_stop") else None,
                           "quality_stop": None}
    if rd and entry["status"] in (ST_COMPLETE, ST_PARTIAL, ST_STOPPED) and (rd / "coverage.json").exists():
        sc = screen_sku(t, rd, batch_dir / "skus" / t["business_sku"])
        s = sc["summary"]
        entry["p5n_report_dir"] = sc["report_dir"]
        entry["screen"] = {k: s[k] for k in ("raw_card_records", "unique_products", "model_target", "model_other", "model_unknown",
                                             "model_conflict", "candidates_total", "candidates_p1", "candidates_p2", "candidates_p3",
                                             "other_model_low_excluded", "other_brand_products", "equal_red_line_not_low",
                                             "price_unknown", "no_id_ads", "no_id_ads_raw_records", "no_id_ads_low_signal",
                                             "output_consistency")}
        entry["screen"]["sku_match"] = s.get("sku_match")
        entry["screen"]["red_line_used"] = s["target"]["red_line"]
        entry["screen"]["red_line_source"] = s["target"]["red_line_source"]
        write_json(batch_dir / "skus" / t["business_sku"] / "batch_candidates_sku.json", sc["candidates"])
    if rd and (rd / "card_occurrences.json").exists() and entry["status"] in (ST_COMPLETE, ST_PARTIAL):
        sq = slot_quality(rd)
        entry["slot_quality"] = sq
        cap = entry.get("card_price_capture") or {}
        n = int(cap.get("card_occurrences") or 0)
        pr = Decimal(cap.get("price_ok") or 0) / n if n else Decimal(0)
        sr = Decimal(cap.get("shop_ok") or 0) / n if n else Decimal(0)
        entry["extraction_rates"] = {"price": f"{pr:.4f}", "shop": f"{sr:.4f}", "slots": n}
        if not sq["pages"] or not n:
            # No card was counted at all: the slot / extraction gates have nothing to measure. Report that
            # fact (an unexplained empty run may be an undetected restriction) instead of a false 卡位 alarm.
            out["quality_stop"] = (f"{entry['sku']}: 未采集到任何商品卡片（停止原因 {entry.get('stop_reason')}），"
                                   "批次停止；不是卡位异常")
        elif not sq["ok"]:
            out["quality_stop"] = f"{entry['sku']}: 卡位质量门禁失败（首见卡位多于去重 ID：{[p for p in sq['pages'] if p['inflated']]}）"
        elif pr < MIN_EXTRACTION_RATE or sr < MIN_EXTRACTION_RATE:
            out["quality_stop"] = f"{entry['sku']}: 提取率低于 95%（主价 {pr:.1%}，店铺 {sr:.1%}）"
    return out


def active_run_record(entry: dict[str, Any], source: str) -> dict[str, Any]:
    return {"run_id": entry.get("p5f_run_id"), "since_utc": now_stamp(), "source": source,
            "pages_confirmed": entry.get("pages_confirmed"), "unique_products": (entry.get("screen") or {}).get("unique_products")}


def run_attempt(batch_dir: Path, entry: dict[str, Any], t: dict[str, Any], collect: dict[str, Any] | None,
                error: str | None, *, started_at: str, continuing: bool,
                verify_promotion: Callable[[dict[str, Any], Path], dict[str, Any]] | None = None) -> str | None:
    """v4.2.3-p5 R2: an Attempt Run (a new p5f run while this SKU already has confirmed pages). The Active Run fields are
    untouched unless the attempt is COMPLETE, clean and covers at least as much; it is then promoted (the old active
    result moves to the history `attempts`, its candidates file is archived). A segment end keeps the attempt going
    (`attempt_in_progress`): the next `PR run` continues the SAME attempt run. Returns the batch stop text."""
    runs = entry.setdefault("attempt_runs", [])
    if continuing and runs and runs[-1].get("outcome") == "in_progress":
        rec = runs[-1]
        rec.setdefault("segments", []).append({"pages_confirmed": rec.get("pages_confirmed"), "finished_at_utc": rec.get("finished_at_utc")})
    else:
        if entry.get("attempt_in_progress") and runs and runs[-1].get("outcome") == "in_progress":
            runs[-1]["outcome"] = "abandoned"  # the user started another fresh attempt instead of continuing this one
        rec = {"attempt_no": len(runs) + 1, "action": "fresh_retry", "started_at_utc": started_at}
        runs.append(rec)
    rec.update(finished_at_utc=now_stamp(), collect=collect)
    rd = Path(collect["run_dir"]) if collect and collect.get("run_dir") else None
    if error:
        rec.update(outcome="failed", status=ST_FAILED, reason=error)
        rec.setdefault("pages_confirmed", 0)
    else:
        verdict = assess_run(t, rd, collect or {})
        rec.update({k: verdict.get(k) for k in ("status", "reason", "p5f_run_id", "pages_confirmed", "stop_reason", "integrity",
                                                 "next_page_to_collect", "total_pages_hint")})
        if verdict.get("segment_continue") and verdict.get("status") == ST_PARTIAL and verdict.get("p5f_run_id"):
            rec["outcome"] = "in_progress"
            rec["promotion"] = "分段进行中：尚未完整覆盖，原有效采集保持不变"
            entry["attempt_in_progress"] = {"run_id": verdict["p5f_run_id"], "attempt_no": rec["attempt_no"],
                                            "pages_confirmed": verdict.get("pages_confirmed") or 0}
            return None
        quality: dict[str, Any] = {}
        if verdict.get("status") == ST_COMPLETE and rd and (rd / "card_occurrences.json").exists():
            sq = slot_quality(rd)
            cap = verdict.get("card_price_capture") or {}
            n = int(cap.get("card_occurrences") or 0)
            pr = Decimal(cap.get("price_ok") or 0) / n if n else Decimal(0)
            sr = Decimal(cap.get("shop_ok") or 0) / n if n else Decimal(0)
            if not sq["ok"] or not n or pr < MIN_EXTRACTION_RATE or sr < MIN_EXTRACTION_RATE:
                quality["quality_stop"] = f"卡位 {sq['ok']}，主价 {pr:.1%}，店铺 {sr:.1%}"
        promote, why = ptr.promotion_check(verdict, quality, int(entry.get("pages_confirmed") or 0))
        if promote:
            # v4.2.3-p5 R2: the original full-coverage standard, not only pages and extraction rates — the same
            # identity + integrity verification a takeover needs, plus finished run / last page / p5f COMPLETE
            vr = verify_promotion(entry, rd) if (verify_promotion and rd) else None
            rec["promotion_verification"] = {"ok": bool(vr and vr["ok"]), "reasons": (vr or {}).get("reasons") or
                                             ([] if vr else ["没有可用的完整校验"])}
            if not (vr and vr["ok"]):
                promote = False
                why = "新尝试未通过完整校验：" + "；".join(rec["promotion_verification"]["reasons"][:3])
        rec["promotion"] = why
        entry.pop("attempt_in_progress", None)
        if promote:
            ptr.begin_switch(batch_dir, sku=entry["sku"], kind="promote", from_run=ptr.active_run_id(entry),
                             to_run=verdict.get("p5f_run_id"), stamp=now_stamp(), write_json=write_json)
            ptr.crash_point("promote:after_journal")
            entry.setdefault("attempts", []).append({k: entry.get(k) for k in ptr.SNAPSHOT_KEYS})
            archive_sku_candidates(batch_dir, entry["sku"], len(entry["attempts"]))
            ptr.crash_point("promote:after_archive")
            res = accept_run_result(batch_dir, entry, t, rd, collect, verdict)
            ptr.crash_point("promote:after_accept")
            entry["active_run"] = active_run_record(entry, "attempt_promoted")
            entry["finished_at_utc"] = now_stamp()
            rec["outcome"] = "promoted"
            entry.pop("last_attempt", None)
            return res["batch_stop"] or res["quality_stop"]
        rec["outcome"] = "kept_active"
    entry.pop("attempt_in_progress", None)
    entry["last_attempt"] = {k: rec.get(k) for k in ("attempt_no", "outcome", "status", "reason", "p5f_run_id", "pages_confirmed",
                                                      "promotion", "finished_at_utc")}
    return (f"{entry['sku']}: 新采集尝试未替换原有效采集（{rec.get('promotion') or rec.get('reason')}）；"
            f"报告仍使用原有效采集 {ptr.active_run_id(entry)}（已确认 {entry.get('pages_confirmed') or 0} 页）。"
            f"新尝试：{rec.get('p5f_run_id') or '未建立采集目录'}，{rec.get('reason') or ''}")


def p5f_identity() -> tuple[str, str, int]:
    """p5f RULES_VERSION / MODE / MAX_PAGES_SAFETY read from its source (no collector import)."""
    src = (Path(__file__).resolve().parent / "p5f_collect_all_links.py").read_text(encoding="utf-8")
    get = lambda k: re.search(rf'^{k} = "?([^"\n]+)"?', src, re.M).group(1).strip()  # noqa: E731
    return get("RULES_VERSION"), get("MODE"), int(get("MAX_PAGES_SAFETY"))


def promotion_verifier(batch_dir: Path, ck: dict[str, Any], targets: dict[str, dict[str, Any]],
                       collect_root: Path | None = None) -> Callable[[dict[str, Any], Path], dict[str, Any]]:
    """ptr.verify_run(purpose="promote") for an Attempt Run of this batch (no collector runs: we are the collector)."""
    rules, mode, cap = p5f_identity()

    def verify(entry: dict[str, Any], rd: Path) -> dict[str, Any]:
        return ptr.verify_run(rd, purpose="promote", collect_root=collect_root or rd.parent, ck=ck, sku=entry["sku"],
                              target=targets[entry["sku"]], job_id=batch_dir.parent.parent.name, batch_id=batch_dir.name,
                              p5f_rules=rules, p5f_mode=mode, max_pages_safety=cap, collector_running=False,
                              slot_quality=slot_quality)
    return verify


def run_batch(batch_dir: Path, targets: list[dict[str, Any]], *, collector: Callable[[dict[str, Any], Path], dict[str, Any]] | None,
              offline_runs: dict[str, Path] | None = None, label: str, extra: dict[str, Any] | None = None,
              checkpoint: dict[str, Any] | None = None, limit: int | None = None,
              resume_partial: bool = False, retry_stopped: bool = False,
              only: set[str] | None = None, fresh_retry_skus: set[str] | None = None,
              verify_promotion: Callable[[dict[str, Any], Path], dict[str, Any]] | None = None) -> dict[str, Any]:
    """Process SKUs in order. Writes batch_checkpoint.json after every SKU. Returns checkpoint.

    limit: process at most this many NOT_RUN SKUs now (quality gate on the first SKU before the
    rest); the others stay NOT_RUN for --resume-batch.
    only: touch just these SKUs in this call (None = every SKU).
    fresh_retry_skus: SKUs the USER explicitly allowed to re-collect from page 1 in a new run (v4.2.3-p5 R1/R2).
    verify_promotion: full verification of an Attempt Run before it may replace the Active Run (default:
    ptr.verify_run(purpose="promote") with this batch's checkpoint).
    """
    (batch_dir / "skus").mkdir(parents=True, exist_ok=True)
    if (batch_dir / "batch_checkpoint.json").exists():
        ptr.recover_switches(batch_dir, write_json)  # a switch cut off by a killed process (no-op when none)
    (batch_dir / "logs").mkdir(exist_ok=True)
    ck = checkpoint or {
        "batch_id": batch_dir.name, "rules_version": RULES_VERSION, "label": label, "created_at_utc": now_stamp(),
        "mode": "offline" if offline_runs is not None else "live", **(extra or {}),
        "skus": [{"sku": t["business_sku"], "status": ST_PENDING, "red_line": str(t["red_line"]),
                  "search_query": t["search_query"]} for t in targets],
        "stop_reason": None,
    }
    by_sku = {t["business_sku"]: t for t in targets}
    write_json(batch_dir / "batch_checkpoint.json", ck)
    verify_promotion = verify_promotion or promotion_verifier(batch_dir, ck, by_sku)
    started = time.time()
    processed = 0
    for entry in ck["skus"]:
        if only is not None and entry["sku"] not in only:
            continue
        action = resume_action(entry, resume_partial=resume_partial, retry_stopped=retry_stopped,
                               allow_fresh_retry=entry["sku"] in (fresh_retry_skus or set()))
        if action is None:
            continue  # COMPLETE never re-collected; PARTIAL / STOPPED only with explicit flags; blocked → user decides
        if ck.get("stop_reason"):
            break
        if limit is not None and processed >= limit:
            break
        processed += 1
        resume_rid = None
        # Attempt Run: a new run while confirmed pages exist somewhere for this SKU — the Active Run is protected
        protect = action == "continue_attempt" or (action == "fresh_retry" and ptr.has_confirmed_coverage(entry))
        # a segment continuation is the same attempt going on: no new attempt record, no candidate archive
        segment_cont = action == "resume" and entry.get("stop_reason") == SEGMENT_STOP
        if segment_cont:
            resume_rid = entry.get("p5f_run_id")
            entry.setdefault("segments", []).append({"pages_confirmed": entry.get("pages_confirmed"),
                                                     "finished_at_utc": entry.get("finished_at_utc")})
        elif action != "fresh" and not protect:
            ptr.begin_switch(batch_dir, sku=entry["sku"], kind=action, from_run=ptr.active_run_id(entry),
                             to_run=entry.get("p5f_run_id") if action == "resume" else None, stamp=now_stamp(), write_json=write_json)
            entry.setdefault("attempts", []).append({k: entry.get(k) for k in ptr.SNAPSHOT_KEYS})
            if action == "resume":
                resume_rid = entry.get("p5f_run_id")
            archive_sku_candidates(batch_dir, entry["sku"], len(entry["attempts"]))
            ptr.crash_point(f"{action}:after_archive")
            for k in ("screen", "p5n_report_dir", "slot_quality", "extraction_rates", "user_coverage_note"):
                entry.pop(k, None)
        entry["last_action"] = action
        t = by_sku[entry["sku"]]
        if protect:
            att_started, collect, err = now_stamp(), None, None
            cont = action == "continue_attempt"
            att_rid = (entry.get("attempt_in_progress") or {}).get("run_id") if cont else None
            try:
                if offline_runs is not None:
                    rd0 = offline_runs.get(entry["sku"])
                    collect = {"run_dir": str(rd0) if rd0 else None, "exit_code": 0 if rd0 else None, "elapsed_s": 0.0, "offline": True}
                else:
                    collect = collector(t, batch_dir / "logs", **({"resume_run_id": att_rid} if att_rid else {}))
            except Exception as exc:  # noqa: BLE001 — recorded on the attempt, the Active Run stays
                err = f"{type(exc).__name__}: {str(exc)[:300]}"
            stop = run_attempt(batch_dir, entry, t, collect, err, started_at=att_started, continuing=cont,
                               verify_promotion=verify_promotion)
            if stop:
                ck["stop_reason"] = stop
            write_json(batch_dir / "batch_checkpoint.json", ck)
            ptr.crash_point("switch:after_checkpoint")
            ptr.end_switch(batch_dir, entry["sku"])
            if offline_runs is None:
                perf_mod.write_batch_summary(batch_dir, ck)
            continue
        entry["started_at_utc"] = now_stamp()
        try:
            if offline_runs is not None:
                rd = offline_runs.get(entry["sku"])
                collect = {"run_dir": str(rd) if rd else None, "exit_code": 0 if rd else None, "elapsed_s": 0.0, "offline": True}
            else:
                collect = collector(t, batch_dir / "logs", **({"resume_run_id": resume_rid} if resume_rid else {}))
            rd = Path(collect["run_dir"]) if collect.get("run_dir") else None
            res = accept_run_result(batch_dir, entry, t, rd, collect)
            if rd and (rd / "coverage.json").exists():
                entry["active_run"] = active_run_record(entry, {"resume": "resumed", "fresh": "first_run"}.get(action, action))
            if res["batch_stop"]:
                ck["stop_reason"] = res["batch_stop"]
            if res["quality_stop"]:
                ck["stop_reason"] = res["quality_stop"]
        except Exception as exc:  # noqa: BLE001 — recorded, never silently skipped
            entry["status"] = ST_FAILED
            entry["reason"] = f"{type(exc).__name__}: {str(exc)[:300]}"
        entry["finished_at_utc"] = now_stamp()
        write_json(batch_dir / "batch_checkpoint.json", ck)
        ptr.crash_point("switch:after_checkpoint")
        ptr.end_switch(batch_dir, entry["sku"])
        if offline_runs is None:
            perf_mod.write_batch_summary(batch_dir, ck)  # derived statistics; never raises, never changes ck
    ck["elapsed_s"] = round(ck.get("elapsed_s", 0) + time.time() - started, 1)
    ck["updated_at_utc"] = now_stamp()
    write_json(batch_dir / "batch_checkpoint.json", ck)
    return ck


def load_batch_candidates(batch_dir: Path, ck: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for e in ck["skus"]:
        p = batch_dir / "skus" / e["sku"] / "batch_candidates_sku.json"
        if p.exists():
            for c in json.loads(p.read_text(encoding="utf-8")):
                for k in ("red_line", "main_price", "gray_price", "screen_min", "below_by"):
                    c[k] = Decimal(c[k]) if c.get(k) not in (None, "") else None
                out.append(c)
    return out


# ---------------------------------------------------------------- batch reports

fmt = p5n.fmt
CAND_HEAD = ["SKU", "审核优先级", "商品ID", "商品标题", "店铺", "卡片主价", "灰价", "价格标签", "初筛价格", "初筛价格来源", "SKU红线",
             "低于红线金额", "包装提示", "包装提示依据", "型号判断", "分组", "来源页码", "商品链接", "广告", "人工审核状态"]


def csv_guard(v: Any) -> str:
    """CSV formula-injection guard for Excel (same rule as p3a.csv_guard)."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in {"=", "+", "-", "@"} else s


def cand_row(c: dict[str, Any]) -> list[Any]:
    return [c["sku"], TIER_ZH[c["tier"]], c["data_sku"], " ‖ ".join(c["all_titles"]), c["shop"], fmt(c["main_price"]), fmt(c["gray_price"]),
            c["labels"], fmt(c["screen_min"]), c["screen_min_from"] or "", fmt(c["red_line"]), fmt(c["below_by"]), c["pack_hint"],
            c["pack_hint_detail"], c["model_judgement"], c["bucket"], ",".join(str(x) for x in c["pages"] if x is not None),
            c["product_url"], "是" if c["ad_any"] else "", c["review_status"]]


def coverage_text(e: dict[str, Any]) -> str:
    if e["status"] == ST_PENDING:
        return "未运行"
    s = f"{e.get('pages_confirmed', 0)}/{e.get('total_pages_hint') or '?'} 页确认"
    unconf = e.get("collected_unconfirmed_pages") or []
    if unconf:
        s += "；" + "，".join(f"第{u['page']}页已采集 {u['cards']} 张、末页未确认" for u in unconf)
    if e.get("overlap_risk_pages"):
        s += "；覆盖风险：" + "，".join(f"第{r['page']}页 {r['repeated_from_earlier_pages']}/{r['raw']} 与前页重复" for r in e["overlap_risk_pages"])
    for n in e.get("resume_risk") or []:
        s += f"；提示：{n}"
    if e.get("hidden_tab_pages"):
        s += f"（其中 {len(e['hidden_tab_pages'])} 页采集时标签页隐藏，可能不完整；可靠 {e.get('pages_confirmed_reliable', 0)} 页）"
    note = (e.get("user_coverage_note") or {}).get("note_zh")
    return s + (f"（{note}）" if note else "")


DISPLAY_DONE, DISPLAY_PARTIAL, DISPLAY_END_UNCONFIRMED, DISPLAY_STOPPED, DISPLAY_NOT_RUN = (
    "采集完成", "部分覆盖", "末页未确认", "异常停止", "未运行")
DISPLAY_DEFERRED = "已搁置（待后续处理）"
STOP_ZH = {"HIT_PAGE_BUDGET": "达到页数上限", "NEXT_DISABLED": "已到末页（下一页不可用）", "NO_NEXT_CONTROL": "无分页控件",
           "page_turn_unconfirmed_state_read_refused": "翻页未确认", "TAB_HIDDEN": "窗口隐藏",
           "SEARCH_RESTRICTED": "访问限制", "LOGIN_REQUIRED": "需要登录", "NO_PROGRESS": "翻页无进展",
           **bsk_rt.BSK_CONTROL_STOP_ZH}


def display_status(e: dict[str, Any]) -> str:
    """Five display states (spec): done / partial / end-unconfirmed / abnormal stop / not run,
    plus user-deferred (an unfinished SKU set aside; never 'done' or 'no break')."""
    if e.get("deferred") and e["status"] != ST_COMPLETE:
        return DISPLAY_DEFERRED
    if e["status"] == ST_PENDING:
        return DISPLAY_NOT_RUN
    if e["status"] in (ST_STOPPED, ST_FAILED):
        return DISPLAY_STOPPED
    if e["status"] == ST_COMPLETE:
        return DISPLAY_DONE
    hint, visited = e.get("total_pages_hint"), int(e.get("pages_visited") or 0)
    if isinstance(hint, int) and hint > visited:
        return DISPLAY_PARTIAL  # earlier pages said more pages exist: not an end, pages missing
    if str(e.get("stop_reason")) == "NO_NEXT_CONTROL" or (e.get("collected_unconfirmed_pages") and not e.get("budget_hit")):
        return DISPLAY_END_UNCONFIRMED
    return DISPLAY_PARTIAL


def uncovered_text(e: dict[str, Any]) -> str:
    if e.get("deferred") and e["status"] != ST_COMPLETE:
        d = e["deferred"]
        prefix = f"已搁置（{d.get('reason') or '用户搁置'}，{d.get('at_utc')}）；原状态 {ST_ZH.get(e['status'], e['status'])}"
        rest = uncovered_text({k: v for k, v in e.items() if k != "deferred"})
        return f"{prefix}；{rest}"
    if e["status"] == ST_PENDING:
        return "未运行（未发起搜索）"
    conf, hint = int(e.get("pages_confirmed") or 0), e.get("total_pages_hint")
    why = STOP_ZH.get(str(e.get("stop_reason")), str(e.get("stop_reason") or ""))
    parts = []
    visited = int(e.get("pages_visited") or 0)
    if isinstance(hint, int) and hint > visited and str(e.get("stop_reason")) == "NO_NEXT_CONTROL":
        parts.append(f"第{visited + 1}–{hint}页未采（分页提示共 {hint} 页；第{visited}页末次状态读取未见分页控件）")
        if hint - conf > hint - visited:
            parts.append(f"另 {visited - conf} 页已采未确认")
    elif isinstance(hint, int) and hint > conf:
        parts.append(f"{hint - conf} 页未确认/未采（{why}）")
    elif e["status"] != ST_COMPLETE:
        parts.append(why or "覆盖未完整确认")
    for u in e.get("collected_unconfirmed_pages") or []:
        parts.append(f"第{u['page']}页已采 {u['cards']} 张、末页未确认")
    note = (e.get("user_coverage_note") or {}).get("note_zh")
    if note:
        parts.append(note)
    return "；".join(parts) or "—"


def sku_priority_count(batch_dir: Path, sku: str) -> int:
    p = batch_dir / "skus" / sku / "batch_candidates_sku.json"
    return sum(1 for c in json.loads(p.read_text(encoding="utf-8")) if c["tier"] in ("A", "B")) if p.exists() else 0


def sku_rows(ck: dict[str, Any], targets_by: dict[str, dict[str, Any]], batch_dir: Path | None = None) -> list[list[Any]]:
    rows = []
    for e in ck["skus"]:
        sc = e.get("screen") or {}
        t = targets_by.get(e["sku"], {})
        rows.append([e["sku"], e["red_line"], (sc.get("red_line_used") or ""), display_status(e), coverage_text(e), uncovered_text(e),
                     sc.get("unique_products", ""), sc.get("raw_card_records", ""),
                     sku_priority_count(batch_dir, e["sku"]) if batch_dir else "", sc.get("candidates_p1", ""), sc.get("candidates_p2", ""),
                     sc.get("candidates_p3", ""), sc.get("candidates_total", ""), sc.get("price_unknown", ""), ST_ZH[e["status"]],
                     e.get("reason") or "", t.get("search_query", e.get("search_query")), t.get("packaging_text", ""),
                     e.get("p5f_run_id") or "", e.get("p5n_report_dir") or ""])
    return rows


SKU_HEAD = ["SKU", "红线(原表)", "筛选实际使用红线", "采集状态", "确认页数", "未覆盖页数或原因", "去重商品", "原始卡位", "优先审核数(A+B)",
            "优先低价候选", "型号待确认候选", "冲突候选", "候选合计", "价格未知", "内部状态", "说明", "搜索词", "原表包装（仅参考）",
            "p5f运行", "单SKU报告目录"]


def _sheet(ws, head, rows, link_cols=(), widths=None):
    ws.append(head)
    for c in ws[1]:
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="EDEDED")
    for r in rows:
        ws.append(r)
    for lc in link_cols:
        for row in ws.iter_rows(min_row=2, min_col=lc, max_col=lc):
            v = row[0].value
            if v and str(v).startswith("http"):
                row[0].hyperlink = str(v)
                row[0].font = Font(color="0563C1", underline="single")
    ws.freeze_panes = "A2"
    for i in range(1, len(head) + 1):
        ws.column_dimensions[get_column_letter(i)].width = (widths or {}).get(i, 14)
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)


def write_batch_reports(batch_dir: Path, ck: dict[str, Any], tinfo: dict[str, Any]) -> dict[str, Any]:
    targets_by = {t["business_sku"]: t for t in tinfo["targets"]}
    cands = load_batch_candidates(batch_dir, ck)
    order = {e["sku"]: i for i, e in enumerate(ck["skus"])}
    cands.sort(key=lambda c: (order.get(c["sku"], 99), TIER_ORDER[c["tier"]], c["screen_min"]))
    st = Counter(e["status"] for e in ck["skus"])
    total_products = sum((e.get("screen") or {}).get("unique_products", 0) for e in ck["skus"])
    # CSV
    with (batch_dir / "batch_candidates.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(CAND_HEAD)
        for c in cands:
            w.writerow([csv_guard(x) for x in cand_row(c)])
    # XLSX
    wb = Workbook()
    ws = wb.active
    ws.title = "SKU汇总"
    _sheet(ws, SKU_HEAD, sku_rows(ck, targets_by, batch_dir), widths={4: 12, 5: 30, 6: 34, 16: 48, 18: 48, 20: 50})
    ws2 = wb.create_sheet("全部低价候选")
    _sheet(ws2, CAND_HEAD, [cand_row(c) for c in cands], link_cols=(18,), widths={2: 26, 4: 50, 5: 22, 14: 34, 18: 36})
    dv = DataValidation(type="list", formula1='"' + ",".join(p5n.REVIEW_OPTIONS) + '"', allow_blank=False)
    ws2.add_data_validation(dv)
    if cands:
        dv.add(f"T2:T{len(cands) + 1}")
    ws3 = wb.create_sheet("逐SKU覆盖")
    _sheet(ws3, ["SKU", "p5f运行", "搜索词", "搜索框关键词（核对状态）", "确认页/已访问/分页提示", "完整性", "停止原因", "未完整原因", "价格OK/卡位",
                 "店铺OK/卡位", "无ID广告(不同/原始)", "开始", "结束", "采集耗时s", "用户覆盖备注"],
           [[e["sku"], e.get("p5f_run_id"), e.get("search_query"),
             f"{e.get('search_keyword_input') or '—'}（{e.get('search_box_check') or '—'}；{e.get('search_query_check') or '—'}）",
             f"{e.get('pages_confirmed', '')}/{e.get('pages_visited', '')}/{e.get('total_pages_hint', '')}", e.get("integrity"),
             e.get("stop_reason"), json.dumps(e.get("incomplete_reasons"), ensure_ascii=False) if e.get("incomplete_reasons") else "",
             f"{(e.get('card_price_capture') or {}).get('price_ok', '')}/{(e.get('card_price_capture') or {}).get('card_occurrences', '')}",
             f"{(e.get('card_price_capture') or {}).get('shop_ok', '')}/{(e.get('card_price_capture') or {}).get('card_occurrences', '')}",
             f"{(e.get('screen') or {}).get('no_id_ads', '')}/{(e.get('screen') or {}).get('no_id_ads_raw_records', '')}",
             e.get("started_at_utc"), e.get("ended_at_utc"), (e.get("collect") or {}).get("elapsed_s"),
             (e.get("user_coverage_note") or {}).get("note_zh", "")] for e in ck["skus"]], widths={2: 34, 15: 40})
    ws4 = wb.create_sheet("未覆盖与错误")
    _sheet(ws4, ["SKU", "状态", "说明"],
           [[e["sku"], ST_ZH[e["status"]], e.get("reason") or ("批次已停止：" + ck["stop_reason"] if ck.get("stop_reason") and e["status"] == ST_PENDING else "")]
            for e in ck["skus"] if e["status"] != ST_COMPLETE] + ([["批次", "停止", ck["stop_reason"]]] if ck.get("stop_reason") else []),
           widths={3: 90})
    ws5 = wb.create_sheet("原表未纳入(禁售等)")
    _sheet(ws5, ["原表行", "SKU单元格", "红线原文", "结论", "品名", "包装"],
           [[x["source_row"], x["sku_cell"], x["red_line_raw"], x["decision_zh"], x["packaging"]["name"],
             f"{x['packaging']['layers']}层 {x['packaging']['spec']} 中包{x['packaging']['mid']} 箱规{x['packaging']['box']}{x['packaging']['unit']}"]
            for x in tinfo["excluded"]], widths={2: 30, 4: 40, 5: 40, 6: 40})
    ws6 = wb.create_sheet("说明")
    for k, v in [("批次", ck["batch_id"]), ("模式", ck["mode"]), ("标签", ck.get("label")), ("原表", tinfo["afh_source"]),
                 ("原表 sha256", tinfo["afh_sha256"]), ("规则版本", RULES_VERSION), ("提示", BATCH_NOTICE), ("重要说明", p5n.DISCLAIMER),
                 ("审核优先级", "仅按标题与该 SKU 原表箱规做排序提示，不确认规格、不排除任何候选")]:
        ws6.append([k, v])
    ws6.column_dimensions["A"].width = 16
    ws6.column_dimensions["B"].width = 100
    wb.save(batch_dir / "batch_report.xlsx")
    # HTML
    e_ = lambda x: html.escape("" if x is None else str(x))  # noqa: E731
    k = lambda v, label, cls="": f'<div class="kpi {cls}"><b>{e_(v)}</b>{e_(label)}</div>'  # noqa: E731
    sku_tr = []
    for e in ck["skus"]:
        sc = e.get("screen") or {}
        link = ""
        if e.get("p5n_report_dir"):
            rel = os.path.relpath(rpaths.localize(e["p5n_report_dir"]) / "report.html", batch_dir).replace("\\", "/")
            link = f'<a href="{e_(rel)}">单 SKU 报告</a>'
        conf_txt = "—" if e["status"] == ST_PENDING else f"{e.get('pages_confirmed', 0)} / {e.get('total_pages_hint') or '?'}"
        sku_tr.append(f"<tr class='st-{e_(e['status'])}'><td><b>{e_(e['sku'])}</b><div class=sub>{e_(e.get('search_query'))}</div></td>"
                      f"<td class=num>{e_(e['red_line'])}</td><td class=num>{e_(conf_txt)}</td><td>{e_(uncovered_text(e))}</td>"
                      f"<td class=num>{e_(sc.get('unique_products', '—'))}</td><td class=num>{e_(sc.get('candidates_total', '—'))}</td>"
                      f"<td class=num><b>{e_(sku_priority_count(batch_dir, e['sku']) if e['status'] != ST_PENDING else '—')}</b></td>"
                      f"<td><b>{e_(display_status(e))}</b><div class=sub>{e_(e.get('reason') or '')}</div></td><td>{link}</td></tr>")
    prio = sorted([c for c in cands if c["tier"] in ("A", "B")],
                  key=lambda c: (TIER_ORDER[c["tier"]], c["screen_min"] / c["red_line"] if c["red_line"] else 0))
    prio_rows = "".join(
        f"<tr class='t-{c['tier']}'><td><span class='pill t-{c['tier']}'>{e_(c['tier'])}</span></td><td><b>{e_(c['sku'])}</b></td>"
        f"<td>{e_(c['title'])}<div class=sub>{e_(c['shop'])}{(' · 标签：' + e_(c['labels'])) if c['labels'] else ''}</div></td>"
        f"<td class=num>{e_(fmt(c['main_price']))}</td><td class='num mut'>{e_(fmt(c['gray_price'])) or '—'}</td>"
        f"<td class='num low'>{e_(fmt(c['screen_min']))}</td><td class=num>{e_(fmt(c['red_line']))}</td><td class=num>{e_(fmt(c['below_by']))}</td>"
        f"<td>{e_(c['pack_hint_detail'])}</td><td>{e_(c['model_judgement'])}</td><td class=num>{e_(','.join(str(x) for x in c['pages'] if x is not None))}</td>"
        f"<td><a href='{e_(c['product_url'])}' target=_blank rel=noopener>打开商品</a></td><td>{e_(c['review_status'])}</td></tr>"
        for c in prio)
    prio_section = (f"<h2>优先审核：疑似目标整箱且低于红线（A/B，{len(prio)}）</h2>"
                    "<div class=sub>A＝型号匹配；B＝型号未写明。按初筛价占红线比例从低到高；包装仅凭标题提示，需人工核验。</div>"
                    "<div class=wrap><table><thead><tr><th>级</th><th>SKU</th><th>商品标题 / 店铺</th><th>主价</th><th>灰价</th><th>初筛价</th><th>红线</th>"
                    "<th>低于红线</th><th>包装依据</th><th>型号</th><th>页</th><th>链接</th><th>人工审核</th></tr></thead>"
                    f"<tbody>{prio_rows or '<tr><td colspan=13 class=sub>无 A/B 级候选</td></tr>'}</tbody></table></div>")
    groups = []
    for e in ck["skus"]:
        cs = [c for c in cands if c["sku"] == e["sku"]]
        if e["status"] == ST_PENDING:
            continue
        rows = []
        for c in cs:
            r = cand_row(c)
            rows.append(f"<tr class='t-{c['tier']}' data-cand='1'><td><span class='pill t-{c['tier']}'>{e_(c['tier'])}</span></td>"
                        f"<td><code>{e_(c['data_sku'])}</code></td><td>{e_(r[3])}<div class=sub>{e_(c['bucket'])}{' · 广告' if c['ad_any'] else ''}{(' · 标签：' + e_(c['labels'])) if c['labels'] else ''}</div></td>"
                        f"<td>{e_(c['shop'])}</td><td class=num>{e_(r[5])}</td><td class='num mut'>{e_(r[6]) or '—'}</td>"
                        f"<td class='num low'>{e_(r[8])}<div class=sub>{e_(r[9])}</div></td><td class=num>{e_(r[10])}</td><td class=num>{e_(r[11])}</td>"
                        f"<td>{e_(c['pack_hint'])}<div class=sub>{e_(c['pack_hint_detail'])}</div></td><td>{e_(c['model_judgement'])}</td>"
                        f"<td class=num>{e_(r[16])}</td><td><a href='{e_(c['product_url'])}' target=_blank rel=noopener>打开商品</a></td><td>{e_(c['review_status'])}</td></tr>")
        t = targets_by.get(e["sku"], {})
        groups.append(f"<h3>{e_(e['sku'])} · 红线 {e_(e['red_line'])} 元/{e_((t.get('packaging') or {}).get('unit') or '')} · {e_(coverage_text(e))} · {e_(ST_ZH[e['status']])} · 候选 {len(cs)}</h3>"
                      f"<div class=sub>原表包装（仅参考）：{e_(t.get('packaging_text'))}</div>"
                      "<div class=wrap><table><thead><tr><th>优先级</th><th>商品ID</th><th>商品标题</th><th>店铺</th><th>卡片主价</th><th>灰价</th><th>初筛价格</th>"
                      "<th>SKU红线</th><th>低于红线</th><th>包装提示</th><th>型号判断</th><th>来源页</th><th>商品链接</th><th>人工审核</th></tr></thead>"
                      f"<tbody>{''.join(rows) or '<tr><td colspan=14 class=sub>无低价候选</td></tr>'}</tbody></table></div>")
    excl = "".join(f"<tr><td class=num>{x['source_row']}</td><td>{e_(x['sku_cell'])}</td><td>{e_(x['red_line_raw'])}</td><td>{e_(x['decision_zh'])}</td><td>{e_(x['packaging']['name'])}</td></tr>"
                   for x in tinfo["excluded"])
    tiers = Counter(c["tier"] for c in cands)
    dst = Counter(display_status(e) for e in ck["skus"])
    el = ck.get("elapsed_s")
    doc = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>多 SKU 卡片低价初筛</title><style>
:root{{--bg:#fafaf9;--fg:#1c1917;--mut:#78716c;--line:#e7e5e4;--card:#fff;--red:#dc2626;--a:#b91c1c;--abg:#fef2f2;--b:#b45309;--bbg:#fffbeb;--c:#64748b;--cbg:#f8fafc}}
@media (prefers-color-scheme:dark){{:root{{--bg:#1c1917;--fg:#f5f5f4;--mut:#a8a29e;--line:#44403c;--card:#292524;--red:#f87171;--a:#fca5a5;--abg:#3b1515;--b:#fcd34d;--bbg:#3a2a0c;--c:#94a3b8;--cbg:#24272b}}}}
body{{margin:0;background:var(--bg);color:var(--fg);font:14px/1.55 system-ui,"Microsoft YaHei",sans-serif}} main{{max-width:1400px;margin:0 auto;padding:24px 16px 48px}}
h1{{font-size:22px;margin:0 0 4px}} h2{{font-size:17px;margin:28px 0 8px}} h3{{font-size:15px;margin:22px 0 4px}} .sub,.mut{{color:var(--mut)}} .sub{{font-size:12px}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px;margin:16px 0}} .kpi{{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 14px}} .kpi b{{display:block;font-size:24px;line-height:1.2}}
.note{{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 16px;margin:12px 0}} .warn{{border-color:var(--b);background:var(--bbg)}}
.wrap{{overflow-x:auto;border:1px solid var(--line);border-radius:8px;background:var(--card)}} table{{border-collapse:collapse;width:100%;min-width:1100px}}
th,td{{border-bottom:1px solid var(--line);padding:7px 8px;text-align:left;vertical-align:top}} th{{background:var(--bg);white-space:nowrap}} .num{{text-align:right;white-space:nowrap}} .low{{color:var(--red);font-weight:700}}
tr.t-A{{background:var(--abg)}} tr.t-B{{background:var(--bbg)}} tr.t-C,tr.t-D{{background:var(--cbg)}}
.pill{{font-size:12px;padding:1px 8px;border-radius:99px;border:1px solid currentColor}} .pill.t-A{{color:var(--a)}} .pill.t-B{{color:var(--b)}} .pill.t-A2{{color:var(--a)}} .pill.t-C,.pill.t-D{{color:var(--c)}}
a{{color:inherit;font-weight:600}} code{{font-size:12px}} details{{margin-top:14px}} summary{{cursor:pointer;font-weight:600}}
</style></head><body><main>
<h1>多 SKU 搜索卡片低价初筛 · {e_(ck['batch_id'])}</h1>
<div class=mut>{e_(ck.get('label'))} · 模式 {e_(ck['mode'])} · 创建 {e_(ck['created_at_utc'])} UTC · 更新 {e_(ck.get('updated_at_utc'))} · 运行耗时 {e_(el)} 秒 · 原表 sha256 {e_(tinfo['afh_sha256'][:12])}…</div>
<div class=kpis>{k(len(ck['skus']), '本批次 SKU')}{''.join(k(dst.get(x, 0), x) for x in (DISPLAY_DONE, DISPLAY_PARTIAL, DISPLAY_END_UNCONFIRMED, DISPLAY_STOPPED, DISPLAY_NOT_RUN, DISPLAY_DEFERRED))}
{k(sum(int(e.get('pages_confirmed') or 0) for e in ck['skus']), '确认采集页数')}{k(total_products, '采集去重商品')}{k(len(cands), '低价候选合计')}{k(tiers.get('A', 0), 'A 优先审核')}{k(tiers.get('B', 0), 'B 次优先')}
{k(tinfo['counts']['fast_eligible'], '原表可用于高速模式')}{k(tinfo['counts']['banned_rows'], '原表禁售（单列）')}</div>
<div class=note><b>{e_(BATCH_NOTICE)}</b> {e_(p5n.DISCLAIMER)} 每个 SKU 使用原表自己的红线；严格低于红线才列为候选；审核优先级只按标题与该 SKU 原表箱规做排序提示，不确认规格、不删除候选。部分覆盖的 SKU 不代表已全量采集。</div>
{('<div class="note warn">批次停止：' + e_(ck['stop_reason']) + '。未运行的 SKU 未对京东发起搜索。</div>') if ck.get('stop_reason') else ''}
<h2>SKU 汇总</h2><div class=wrap><table><thead><tr><th>SKU</th><th>红线</th><th>确认页 / 分页提示</th><th>未覆盖页数或原因</th><th>去重商品</th><th>低价候选</th><th>优先审核(A+B)</th><th>采集状态</th><th>报告</th></tr></thead><tbody>{''.join(sku_tr)}</tbody></table></div>
{prio_section}
<h2>按 SKU 分组的全部低价候选（{len(cands)}）</h2><div class=sub>组内按审核优先级（{' → '.join(TIER_ZH[x] for x in TIER_ORDER)}），同级按初筛价格从低到高。</div>
{''.join(groups)}
<details><summary>原表未纳入高速批次的行（{len(tinfo['excluded'])}）</summary><div class=wrap><table><thead><tr><th>原表行</th><th>SKU 单元格</th><th>红线原文</th><th>结论</th><th>品名</th></tr></thead><tbody>{excl}</tbody></table></div></details>
</main></body></html>"""
    (batch_dir / "batch_report.html").write_text(doc, encoding="utf-8")
    # consistency
    csv_n = sum(1 for _ in csv.reader((batch_dir / "batch_candidates.csv").open(encoding="utf-8-sig"))) - 1
    wbr = load_workbook(batch_dir / "batch_report.xlsx", read_only=True)
    xlsx_n = sum(1 for r in wbr["全部低价候选"].iter_rows(min_row=2, values_only=True) if any(v is not None for v in r))
    wbr.close()
    html_n = doc.count("data-cand='1'")
    per_sku_n = sum((e.get("screen") or {}).get("candidates_total", 0) for e in ck["skus"])
    cons = {"per_sku_p5n_total": per_sku_n, "batch_list": len(cands), "csv": csv_n, "xlsx": xlsx_n, "html": html_n,
            "consistent": per_sku_n == len(cands) == csv_n == xlsx_n == html_n}
    summary = {"batch_id": ck["batch_id"], "mode": ck["mode"], "label": ck.get("label"), "status_counts": dict(st),
               "stop_reason": ck.get("stop_reason"), "elapsed_s": ck.get("elapsed_s"), "total_unique_products": total_products,
               "candidates_total": len(cands), "tier_counts": dict(tiers), "output_consistency": cons,
               "afh_source": tinfo["afh_source"], "afh_sha256": tinfo["afh_sha256"], "target_counts": tinfo["counts"],
               "strict_batch_crosscheck": tinfo["strict_batch_crosscheck"],
               "display_status_counts": dict(Counter(display_status(e) for e in ck["skus"])),
               "skus": [{k2: v for k2, v in e.items() if k2 not in ("collect",)}
                        | {"collect": e.get("collect"), "display_status": display_status(e), "uncovered": uncovered_text(e),
                           "priority_ab": sku_priority_count(batch_dir, e["sku"])} for e in ck["skus"]],
               "paths": {"html": str(batch_dir / "batch_report.html"), "xlsx": str(batch_dir / "batch_report.xlsx"),
                         "csv": str(batch_dir / "batch_candidates.csv"), "checkpoint": str(batch_dir / "batch_checkpoint.json")}}
    write_json(batch_dir / "batch_summary.json", summary)
    return summary


# ---------------------------------------------------------------- CLI helpers


def select_targets(tinfo: dict[str, Any], skus: str | None) -> list[dict[str, Any]]:
    if not skus:
        raise SystemExit("必须用 --skus 明确指定本轮 SKU（逗号分隔）；没有「全部」默认值")
    wanted = [s.strip().upper() for s in skus.split(",") if s.strip()]
    by = {t["business_sku"]: t for t in tinfo["targets"]}
    excl = {x["sku_cell"].upper(): x for x in tinfo["excluded"]}
    missing = [s for s in wanted if s not in by]
    if missing:
        why = [f"{s}: {excl[s]['decision_zh']}" if s in excl else f"{s}: 原表无此 SKU" for s in missing]
        raise SystemExit("以下 SKU 不能进入高速批次：" + "；".join(why))
    return [by[s] for s in wanted]


def print_paths(summary: dict[str, Any]) -> None:
    print(f"batch_report.html = {summary['paths']['html']}")
    print(f"batch_report.xlsx = {summary['paths']['xlsx']}")
    print(f"batch_candidates.csv = {summary['paths']['csv']}")
    print(f"batch_checkpoint.json = {summary['paths']['checkpoint']}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="P5-P multi-SKU fast search-card price batch")
    ap.add_argument("--afh-source", type=str, default=None)
    ap.add_argument("--batch-excel", type=str, default=None)
    ap.add_argument("--skus", type=str, default=None)
    ap.add_argument("--list-targets", action="store_true")
    ap.add_argument("--run", action="store_true", help="live BSK collection (requires --skus, --max-pages, --browser)")
    ap.add_argument("--offline-from", type=str, default=None, help="SKU=p5f_run_dir[,SKU=dir] — no JD access")
    ap.add_argument("--resume-batch", type=str, default=None)
    ap.add_argument("--rebuild-report", type=str, default=None, help="batch_id: re-assess coverage + rewrite report (no JD, no re-screen)")
    ap.add_argument("--defer", type=str, default=None,
                    help="batch_id: OFFLINE mark --skus as deferred (skipped by --resume-batch until --undefer; evidence kept)")
    ap.add_argument("--undefer", type=str, default=None, help="batch_id: OFFLINE remove the deferred mark from --skus")
    ap.add_argument("--defer-reason", type=str, default=None)
    ap.add_argument("--browser", type=str, default=None)
    ap.add_argument("--max-pages", type=int, default=None)
    ap.add_argument("--search-timeout-seconds", type=int, default=900)
    ap.add_argument("--resume-partial", action="store_true",
                    help="with --resume-batch: continue PARTIAL SKUs from their p5f breakpoint (confirmed pages not re-collected)")
    ap.add_argument("--retry-stopped", action="store_true",
                    help="with --resume-batch: continue STOPPED_ACCESS/FAILED SKUs from their own p5f breakpoint "
                         "(v4.2.3-p5: never a new run by itself)")
    ap.add_argument("--fresh-retry", type=str, default=None,
                    help="with --resume-batch: comma-separated SKUs the user explicitly allows to re-collect from page 1 "
                         "in a NEW run (an Attempt Run: it replaces confirmed coverage only when complete)")
    ap.add_argument("--confirm-jd-ok", action="store_true",
                    help="user confirms JD search works again after an access-restriction stop (required to resume such a batch)")
    ap.add_argument("--limit-skus", type=int, default=None,
                    help="process at most N NOT_RUN SKUs in this invocation (quality gate first; rest via --resume-batch)")
    ap.add_argument("--no-focus-window", action="store_true",
                    help="do NOT pass --focus-window to p5f (Agent Window may stay in background → hidden-tab risk)")
    ap.add_argument("--label", type=str, default="")
    ap.add_argument("--out-root", type=str, default=None)
    ap.add_argument("--self-check", action="store_true")
    a = ap.parse_args(argv)
    if a.self_check:
        return run_self_checks()
    root = Path(a.out_root).resolve() if a.out_root else BATCH_ROOT

    if a.defer or a.undefer:
        # OFFLINE only: mark / unmark SKUs as deferred in the batch checkpoint, then rewrite the
        # report from existing data. No JD access, no re-assessment, no re-screening.
        bid = a.defer or a.undefer
        bd = root / bid
        ck = json.loads((bd / "batch_checkpoint.json").read_text(encoding="utf-8"))
        tinfo = json.loads((bd / "targets_snapshot.json").read_text(encoding="utf-8"))
        for t in tinfo["targets"]:
            t["red_line"] = Decimal(str(t["red_line"]))
        if not a.skus:
            raise SystemExit("--defer/--undefer 需要 --skus")
        wanted = {s.strip().upper() for s in a.skus.split(",") if s.strip()}
        by = {e["sku"]: e for e in ck["skus"]}
        unknown = wanted - set(by)
        if unknown:
            raise SystemExit(f"批次中没有这些 SKU：{sorted(unknown)}")
        for s in sorted(wanted):
            e = by[s]
            if a.defer:
                if e["status"] == ST_COMPLETE:
                    raise SystemExit(f"{s} 已采集完成，不能搁置")
                e["deferred"] = {"at_utc": now_stamp(), "reason": a.defer_reason or "用户搁置",
                                 "status_when_deferred": e["status"]}
            else:
                if e.get("deferred"):
                    e.setdefault("deferred_history", []).append({**e.pop("deferred"), "undeferred_at_utc": now_stamp()})
        write_json(bd / "batch_checkpoint.json", ck)
        s = write_batch_reports(bd, ck, tinfo)
        print(("已搁置：" if a.defer else "已取消搁置：") + ", ".join(sorted(wanted)) + "（未访问京东）")
        print("续跑计划：" + "；".join(
            f"{e['sku']}={'已搁置' if e.get('deferred') else (resume_action(e, resume_partial=True, retry_stopped=True) or '跳过（已完成）')}"
            for e in ck["skus"]))
        print_paths(s)
        return 0 if s["output_consistency"]["consistent"] else 1

    if a.rebuild_report:
        bd = root / a.rebuild_report
        ck = json.loads((bd / "batch_checkpoint.json").read_text(encoding="utf-8"))
        tinfo = json.loads((bd / "targets_snapshot.json").read_text(encoding="utf-8"))
        for t in tinfo["targets"]:
            t["red_line"] = Decimal(str(t["red_line"]))
        by = {t["business_sku"]: t for t in tinfo["targets"]}
        for e in ck["skus"]:
            rd = (e.get("collect") or {}).get("run_dir")
            if rd and e["status"] != ST_PENDING:
                v = assess_run(by[e["sku"]], rpaths.localize(rd), e.get("collect") or {})
                e.update({k: v2 for k, v2 in v.items() if k != "batch_stop"})
        stopped = [e for e in ck["skus"] if e["status"] == ST_STOPPED]
        new_stop = f"{stopped[0]['sku']}: {stopped[0].get('reason')}" if stopped else None
        if new_stop and ck.get("stop_reason") and ck["stop_reason"] != new_stop:
            ck.setdefault("stop_reason_original", ck["stop_reason"])
            ck["stop_reason"] = new_stop
        ck["report_rebuilt_at_utc"] = now_stamp()
        write_json(bd / "batch_checkpoint.json", ck)
        s = write_batch_reports(bd, ck, tinfo)
        print_paths(s)
        return 0 if s["output_consistency"]["consistent"] else 1

    if a.resume_batch:
        bd = root / a.resume_batch
        ck = json.loads((bd / "batch_checkpoint.json").read_text(encoding="utf-8"))
        tinfo = json.loads((bd / "targets_snapshot.json").read_text(encoding="utf-8"), parse_float=Decimal)
        for t in tinfo["targets"]:
            t["red_line"] = Decimal(str(t["red_line"]))
        if not a.browser:
            raise SystemExit("--resume-batch 需要 --browser")
        access_stopped = any(e["status"] == ST_STOPPED for e in ck["skus"]) or "访问限制" in str(ck.get("stop_reason") or "")
        if access_stopped and not a.confirm_jd_ok:
            raise SystemExit("批次曾因京东访问限制停止。请由用户本人在浏览器中确认京东搜索已恢复正常"
                             "（程序不处理验证码、不绕过任何限制），然后加 --confirm-jd-ok 续跑；本次未发起任何搜索。")
        if ck.get("stop_reason"):
            ck.setdefault("stop_history", []).append({"stop_reason": ck["stop_reason"], "cleared_at_utc": now_stamp()})
            ck["stop_reason"] = None
        fresh_ok = {x.strip().upper() for x in (a.fresh_retry or "").split(",") if x.strip()}
        plan = {e["sku"]: resume_action(e, resume_partial=a.resume_partial, retry_stopped=a.retry_stopped,
                                        allow_fresh_retry=e["sku"] in fresh_ok) for e in ck["skus"]}
        blocked = [d for d in (ptr.decide(e, resume_partial=a.resume_partial, retry_stopped=a.retry_stopped,
                                          allow_fresh_retry=e["sku"] in fresh_ok) for e in ck["skus"]) if d["blocked"]]
        for d in blocked:
            print(f"阻断 {d['sku']}：{d['code']} {d['message_zh']}")
        dmap = {e["sku"]: bool(e.get("deferred")) for e in ck["skus"]}
        print("续跑计划：" + "；".join(f"{s}={'已搁置' if dmap[s] else (v or '跳过')}" for s, v in plan.items()))
        sel = {e["sku"] for e in ck["skus"]}
        targets = [t for t in tinfo["targets"] if t["business_sku"] in sel]
        mp = int(ck.get("max_pages") or 0)
        tmo = int(ck.get("search_timeout_seconds") or 900)
        ck = run_batch(bd, targets, collector=lambda t, ld, **kw: p5f_collect(t, browser=a.browser, max_pages=mp, timeout_s=tmo,
                                                                                log_dir=ld, focus_window=not a.no_focus_window, **kw),
                       label=ck.get("label", ""), checkpoint=ck, limit=a.limit_skus,
                       resume_partial=a.resume_partial, retry_stopped=a.retry_stopped, fresh_retry_skus=fresh_ok)
        s = write_batch_reports(bd, ck, tinfo)
        print_paths(s)
        return 0 if s["output_consistency"]["consistent"] else 1

    if not a.afh_source:
        raise SystemExit("--afh-source 必填（原始 AFH 表，只读）")
    tinfo = build_targets(Path(a.afh_source), Path(a.batch_excel) if a.batch_excel else None)
    if a.list_targets:
        out = root / f"{now_stamp()}_targets"
        out.mkdir(parents=True, exist_ok=False)
        write_json(out / "targets_snapshot.json", tinfo)
        print(json.dumps(tinfo["counts"], ensure_ascii=False))
        print(f"targets_snapshot.json = {out / 'targets_snapshot.json'}")
        return 0
    targets = select_targets(tinfo, a.skus)
    if a.offline_from:
        runs = {}
        for part in a.offline_from.split(","):
            s, _, d = part.partition("=")
            runs[s.strip().upper()] = Path(d.strip()).resolve()
        bd = root / f"{now_stamp()}_offline"
        bd.mkdir(parents=True, exist_ok=False)
        write_json(bd / "targets_snapshot.json", tinfo)
        ck = run_batch(bd, targets, collector=None, offline_runs=runs, label=a.label or "离线：读取已有 p5f 产物（未访问京东）")
        s = write_batch_reports(bd, ck, tinfo)
        print_paths(s)
        return 0 if s["output_consistency"]["consistent"] else 1
    if a.run:
        if not a.browser or not a.max_pages:
            raise SystemExit("--run 需要 --browser 和 --max-pages")
        if a.max_pages < 1 or a.max_pages > 60:
            raise SystemExit("--max-pages 安全范围 1..60（与 p5f MAX_PAGES_SAFETY 一致）")
        bd = root / f"{now_stamp()}_live"
        bd.mkdir(parents=True, exist_ok=False)
        write_json(bd / "targets_snapshot.json", tinfo)
        extra = {"max_pages": a.max_pages, "search_timeout_seconds": a.search_timeout_seconds, "browser": a.browser,
                 "focus_window": not a.no_focus_window}
        ck = run_batch(bd, targets, collector=lambda t, ld: p5f_collect(t, browser=a.browser, max_pages=a.max_pages,
                                                                          timeout_s=a.search_timeout_seconds, log_dir=ld,
                                                                          focus_window=not a.no_focus_window),
                       label=a.label or "现场 BSK 高速批次", extra=extra, limit=a.limit_skus)
        s = write_batch_reports(bd, ck, tinfo)
        print_paths(s)
        return 0 if s["output_consistency"]["consistent"] else 1
    raise SystemExit("需要 --list-targets / --offline-from / --run / --resume-batch / --self-check 之一")


# ---------------------------------------------------------------- synthetic self-check


def _fake_run(root: Path, name: str, query: str, occ: list[dict[str, Any]], *, integrity: str = "COMPLETE", stop: str = "NEXT_DISABLED",
              restricted: bool = False, budget: bool = False, pages: int = 1, kw: str | None = None) -> Path:
    rd = root / name
    rd.mkdir(parents=True)
    cov = {"run_id": name, "query": query, "expected_model": None, "backend": "bsk", "started_at_utc": "2026-01-01T00:00:00+00:00",
           "ended_at_utc": "2026-01-01T00:00:10+00:00",
           "pages": [{"page": i + 1, "page_load_coverage": "CONFIRMED", "raw_observed": 1} for i in range(pages)],
           "completeness": {"integrity": integrity, "stop_reason": stop, "restricted": restricted, "budget_hit": budget,
                            "total_pages_hint_raw": pages + (1 if budget else 0), "page_failures": []},
           "card_price_capture": {"card_occurrences": len(occ), "price_ok": len(occ), "shop_ok": len(occ)}}
    (rd / "coverage.json").write_text(json.dumps(cov, ensure_ascii=False), encoding="utf-8")
    (rd / "checkpoint.json").write_text(json.dumps({
        "status": "PAUSED" if restricted else ("DONE" if integrity == "COMPLETE" else "PARTIAL"), "stop_reason": stop,
        "pages_completed": list(range(1, pages + 1)), "next_page_to_collect": pages + 1, "max_pages": 60}), encoding="utf-8")
    (rd / "card_occurrences.json").write_text(json.dumps(occ, ensure_ascii=False), encoding="utf-8")
    (rd / "no_sku_ad_tiles.json").write_text("[]", encoding="utf-8")
    if kw is not None:
        (rd / "bsk_open_search.json").write_text(json.dumps({"state": {"search_keyword_input": kw}}, ensure_ascii=False), encoding="utf-8")
    return rd


def _occ(i: int, sku: str, title: str, price: str, page: int = 1) -> dict[str, Any]:
    return {"card_occurrence_no": i, "jd_product_id": sku, "title": title, "normalized_url": f"https://item.jd.com/{sku}.html",
            "normalize_status": "constructed_from_data_sku", "page": page, "card_price_main_text": price, "card_price_status": "OK",
            "card_shop_name": "合成店", "card_shop_status": "OK", "card_abs_y": 100 * i}


def run_self_checks() -> int:
    fails: list[str] = []
    ok = lambda c, m: fails.append(m) if not c else None  # noqa: E731
    pk20 = {"box": "20", "mid": "-", "unit": "箱"}
    pk34 = {"box": "4", "mid": "3", "unit": "箱"}
    ok(packaging_hint("清风B913A 1层200抽*20包整箱", pk20)[0] == HINT_WHOLE, "20包 = whole for box 20")
    ok(packaging_hint("清风B913A 200抽x1包试用", pk20)[0] == HINT_SMALL, "1包试用 = small")
    ok(packaging_hint("B913A 5包", pk20)[0] == HINT_SMALL, "5包 small")
    ok(packaging_hint("清风B913A擦手纸", pk20)[0] == HINT_UNKNOWN, "no count unknown")
    ok(packaging_hint("清风B913A 40包", pk20)[0] == HINT_OTHER_COUNT, "40包 other count")
    ok(packaging_hint("200张/包 擦手纸", pk20)[0] == HINT_UNKNOWN, "per-pack spec is not a pack count")
    ok(packaging_hint("卷纸 3卷*4提", pk34)[0] == HINT_WHOLE and packaging_hint("卷纸 12卷", pk34)[0] == HINT_WHOLE, "own spec: 4提/12卷 whole for 3×4")
    ok(packaging_hint("卷纸 20包", pk34)[0] != HINT_WHOLE, "B913A's 20 not applied to another SKU")
    ok(packaging_hint("200抽20包整箱 B913A擦手纸 6包体验装", pk20)[0] == HINT_CONTRADICT, "20包 + 6包体验装 = contradictory")
    ok(packaging_hint("擦手纸 20包/箱", pk20)[0] == HINT_WHOLE and packaging_hint("擦手纸 5包/组", pk20)[0] == HINT_SMALL, "N包/箱, N包/组 counted")
    ok(review_tier(p5n.MODEL_TARGET, HINT_CONTRADICT) == "A2", "contradictory never ranked A")
    ok(packaging_hint("清风单包销售 商用擦手纸单层200张(20包/箱)B913AC", pk20)[0] == HINT_CONTRADICT,
       "单包销售 + 20包/箱 is not a whole-box hint")
    ok(review_tier(p5n.MODEL_TARGET, HINT_WHOLE) == "A" and review_tier(p5n.MODEL_UNKNOWN, HINT_WHOLE) == "B"
       and review_tier(p5n.MODEL_TARGET, HINT_SMALL) == "C" and review_tier(p5n.MODEL_UNKNOWN, HINT_SMALL) == "D"
       and review_tier(p5n.MODEL_TARGET, HINT_UNKNOWN) == "A2", "tier mapping")

    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        # synthetic AFH-like targets (labelled synthetic; no JD)
        def T(sku, red, q=None):
            return {"business_sku": sku, "expected_model": sku, "red_line": Decimal(red), "red_line_source": f"合成 {sku}",
                    "expected_brand": None, "search_query": q or sku, "packaging": pk20, "packaging_text": "合成",
                    "source_row": 0, "decision": ELIGIBLE}
        tA, tAC, tS = T("B913A", "127", "清风 B913A"), T("B913AC", "100"), T("B913A1S", "89")
        # Same three product ids in every run: price 95 — below 127/100 but not below 89.
        runA = _fake_run(td, "runA", "清风 B913A", [_occ(1, "1", "清风B913A 20包", "¥95"), _occ(2, "2", "清风B913AC 20包", "¥95"),
                                                   _occ(3, "3", "清风B913A1S 20包", "¥88"), _occ(4, "4", "清风B913A", "¥127")])
        runAC = _fake_run(td, "runAC", "B913AC", [_occ(1, "1", "清风B913A 20包", "¥95"), _occ(2, "2", "清风B913AC 20包", "¥95"),
                                                  _occ(3, "3", "清风B913A1S 20包", "¥88")], integrity="PARTIAL", stop="HIT_PAGE_BUDGET",
                          budget=True, pages=2, kw="B913AC")
        runS = _fake_run(td, "runS", "B913A1S", [_occ(1, "2", "清风B913AC 20包", "¥95"), _occ(2, "3", "清风B913A1S 20包", "¥88"),
                                                 _occ(3, "5", "清风B913A1S 5包", "¥30")])
        tinfo = {"afh_source": "synthetic", "afh_sha256": "0" * 64, "targets": [tA, tAC, tS], "excluded": [],
                 "strict_batch_crosscheck": [], "counts": {"fast_eligible": 3, "banned_rows": 0, "price_rows": 3, "excluded": 0}}
        bd = td / "batch1"
        bd.mkdir()
        ck = run_batch(bd, [tA, tAC, tS], collector=None, offline_runs={"B913A": runA, "B913AC": runAC, "B913A1S": runS}, label="合成")
        s = write_batch_reports(bd, ck, tinfo)
        e = {x["sku"]: x for x in ck["skus"]}
        cands = load_batch_candidates(bd, ck)
        by = lambda sku: {c["data_sku"]: c for c in cands if c["sku"] == sku}  # noqa: E731
        ok(e["B913A"]["screen"]["red_line_used"] == "127" and e["B913AC"]["screen"]["red_line_used"] == "100"
           and e["B913A1S"]["screen"]["red_line_used"] == "89", "each SKU used its own red line")
        ok(set(by("B913A")) == {"1"}, f"B913A: only its model below 127 ({set(by('B913A'))})")
        ok(set(by("B913AC")) == {"2"}, f"B913AC: only its model below 100 ({set(by('B913AC'))})")
        ok(set(by("B913A1S")) == {"3", "5"}, f"B913A1S: 88 & 30 below 89 ({set(by('B913A1S'))})")
        ok(all(c["red_line"] == {"B913A": 127, "B913AC": 100, "B913A1S": 89}[c["sku"]] for c in cands), "candidate red line = own SKU")
        ok(by("B913A1S")["3"]["tier"] == "A" and by("B913A1S")["5"]["tier"] == "C", "tiers: 20包 A, 5包 C")
        ok(e["B913A"]["status"] == ST_COMPLETE and e["B913AC"]["status"] == ST_PARTIAL, "complete vs partial status")
        ok(s["output_consistency"]["consistent"] and s["candidates_total"] == 4, f"html/xlsx/csv consistent {s['output_consistency']}")

        # interruption: access stop on 2nd SKU → 3rd NOT_RUN, never shown complete; resume leaves done SKUs untouched
        runR = _fake_run(td, "runR", "B913AC", [_occ(1, "2", "清风B913AC 20包", "¥95")], integrity="PARTIAL", stop="SEARCH_RESTRICTED", restricted=True)
        bd2 = td / "batch2"
        bd2.mkdir()
        calls = []

        def coll(t, ld):
            calls.append(t["business_sku"])
            return {"run_dir": str({"B913A": runA, "B913AC": runR, "B913A1S": runS}[t["business_sku"]]), "exit_code": 1}
        ck2 = run_batch(bd2, [tA, tAC, tS], collector=coll, label="合成中断")
        e2 = {x["sku"]: x["status"] for x in ck2["skus"]}
        ok(e2 == {"B913A": ST_COMPLETE, "B913AC": ST_STOPPED, "B913A1S": ST_PENDING} and calls == ["B913A", "B913AC"],
           f"access stop halts batch, remaining NOT_RUN ({e2}, calls={calls})")
        s2 = write_batch_reports(bd2, ck2, tinfo)
        ok(s2["status_counts"].get(ST_COMPLETE) == 1 and s2["status_counts"].get(ST_PENDING) == 1, "summary counts not inflated")
        ck2["stop_reason"] = None
        calls.clear()
        ck3 = run_batch(bd2, [tA, tAC, tS], collector=coll, label="合成中断", checkpoint=ck2)
        ok(calls == ["B913A1S"] and {x["sku"]: x["status"] for x in ck3["skus"]}["B913A1S"] == ST_COMPLETE,
           f"resume runs only NOT_RUN SKUs (calls={calls})")

        # --limit-skus 1: gate SKU only, rest stays NOT_RUN; resume picks up the rest
        bd5 = td / "batch5"
        bd5.mkdir()
        calls.clear()
        def coll5(t, ld):
            calls.append(t["business_sku"])
            return {"run_dir": str({"B913A": runA, "B913AC": runAC, "B913A1S": runS}[t["business_sku"]]), "exit_code": 0}
        ck5 = run_batch(bd5, [tA, tAC, tS], collector=coll5, label="合成限量", limit=1)
        ok(calls == ["B913A"] and [x["status"] for x in ck5["skus"]] == [ST_COMPLETE, ST_PENDING, ST_PENDING],
           f"limit=1 runs only the gate SKU ({calls}, {[x['status'] for x in ck5['skus']]})")
        ok(ck5["skus"][0].get("slot_quality", {}).get("ok") is True and ck5["skus"][0].get("extraction_rates", {}).get("price") == "1.0000",
           "gate SKU records slot quality + extraction rates")
        # slot inflation (one id first-seen twice on one page) stops the batch
        runI = _fake_run(td, "runI", "B913AC", [_occ(1, "2", "清风B913AC 20包", "¥95"), {**_occ(2, "2", "清风B913AC 20包", "¥95"), "card_abs_y": 144}], kw="B913AC")
        bd6 = td / "batch6"
        bd6.mkdir()
        ck6 = run_batch(bd6, [tAC, tS], collector=None, offline_runs={"B913AC": runI, "B913A1S": runS}, label="合成膨胀")
        ok(ck6.get("stop_reason") and "卡位质量门禁" in ck6["stop_reason"] and ck6["skus"][1]["status"] == ST_PENDING,
           f"slot inflation stops batch ({ck6.get('stop_reason')})")
        # extraction rate < 95% stops the batch
        runL = _fake_run(td, "runL", "B913AC", [_occ(i, str(100 + i), "清风B913AC", "¥95") for i in range(1, 11)], kw="B913AC")
        cov_l = json.loads((runL / "coverage.json").read_text(encoding="utf-8"))
        cov_l["card_price_capture"] = {"card_occurrences": 10, "price_ok": 10, "shop_ok": 9}
        (runL / "coverage.json").write_text(json.dumps(cov_l), encoding="utf-8")
        bd7 = td / "batch7"
        bd7.mkdir()
        ck7 = run_batch(bd7, [tAC, tS], collector=None, offline_runs={"B913AC": runL, "B913A1S": runS}, label="合成低提取率")
        ok(ck7.get("stop_reason") and "95%" in ck7["stop_reason"] and ck7["skus"][1]["status"] == ST_PENDING,
           f"shop rate 90% stops batch ({ck7.get('stop_reason')})")

        # search-context mismatch → FAILED, not screened
        runX = _fake_run(td, "runX", "B913AC", [_occ(1, "1", "清风B913A", "¥10")], kw="清风 B913A")
        bd3 = td / "batch3"
        bd3.mkdir()
        ck4 = run_batch(bd3, [tAC], collector=None, offline_runs={"B913AC": runX}, label="合成串页")
        ok(ck4["skus"][0]["status"] == ST_FAILED and "screen" not in ck4["skus"][0], "foreign search context refused")

        # a page collected in a hidden tab is never reported as complete
        runH = _fake_run(td, "runH", "B913AC", [_occ(1, "2", "清风B913AC 20包", "¥95")], kw="B913AC")
        (runH / "pages").mkdir()
        (runH / "pages" / "page_001.json").write_text(json.dumps({"card_stats_last": {"document_visibility": "hidden", "extracted": 30}}), encoding="utf-8")
        vH = assess_run(tAC, runH, {})
        ok(vH["status"] == ST_PARTIAL and vH.get("pages_confirmed_reliable") == 0 and "隐藏" in vH["reason"],
           f"hidden-tab page downgrades COMPLETE → PARTIAL ({vH['status']})")

        # p5f ↔ p5p consistency on a REAL p5f run (synthetic pages) where page 2 was hidden
        p5f = load_sibling("p5f_collect_all_links")
        bsk_rt = p5f.bsk_rt
        saved = p5f.COLLECT_ROOT
        p5f.COLLECT_ROOT = td / "p5f_runs"
        p5f.COLLECT_ROOT.mkdir()
        try:
            def pg(page_index, query):
                ids = [f"{page_index}{i}" for i in range(3)]
                snaps = ([bsk_rt._vis_snap(ids[:1], 0, page=2), bsk_rt._vis_snap(ids, 500, vis="hidden", page=2)] if page_index == 2
                         else [bsk_rt._vis_snap(ids, 0, page=1), bsk_rt._vis_snap(ids, 1000, page=1)])
                return bsk_rt.collect_one_page_bsk(bsk_rt._VisScriptedBsk(snaps), "S", query=query, page_index=page_index,
                                                   expected_page=page_index, log=lambda *_a, **_k: None)
            r = p5f.run_collect_all(query="B913AC", max_pages=2, page_fn=pg, allow_browser=False, backend="bsk",
                                    next_page_fn=lambda from_page, pager: {"ok": True, "page_after": from_page + 1, "ids_changed": True})
        finally:
            p5f.COLLECT_ROOT = saved
        vT = assess_run(tAC, Path(r["run_dir"]), {})
        covT = json.loads((Path(r["run_dir"]) / "coverage.json").read_text(encoding="utf-8"))
        ok(vT["status"] == ST_STOPPED and vT.get("batch_stop") and "隐藏" in vT["reason"] and "--resume" in vT["reason"],
           f"TAB_HIDDEN → batch stop + resume hint ({vT['status']}: {vT.get('reason')})")
        ok(vT["pages_confirmed"] == len(covT["pages"]) == 1, f"p5p pages_confirmed == p5f counted pages ({vT['pages_confirmed']})")

        # overlap risk + collected-but-unconfirmed single page are explained, never hidden
        runO = _fake_run(td, "runO", "B913AC", [_occ(1, "2", "清风B913AC 20包", "¥95")], kw="B913AC", pages=2)
        covO = json.loads((runO / "coverage.json").read_text(encoding="utf-8"))
        covO["pages"] = [{"page": 1, "page_load_coverage": "CONFIRMED", "raw_observed": 60, "duplicate_global": 0},
                         {"page": 2, "page_load_coverage": "CONFIRMED", "raw_observed": 60, "duplicate_global": 30}]
        (runO / "coverage.json").write_text(json.dumps(covO), encoding="utf-8")
        vO = assess_run(tAC, runO, {})
        ok(vO["status"] == ST_COMPLETE and vO["overlap_risk_pages"] and "覆盖风险" in (vO["reason"] or ""),
           f"overlap risk explained without changing status ({vO['status']}: {vO.get('reason')})")
        # pages-hint-v1: the newest total-pages hint counts; a cross-day resume / changed total = report note only
        def _hint_run(name, hints, times):
            r = _fake_run(td, name, "B913AC", [_occ(1, "2", "清风B913AC 20包", "¥95")], kw="B913AC", pages=len(hints))
            cv = json.loads((r / "coverage.json").read_text(encoding="utf-8"))
            cv["pages"] = [{"page": i + 1, "page_load_coverage": "CONFIRMED", "raw_observed": 60, "duplicate_global": 0,
                            "total_pages_hint": h, "collected_at_utc": t} for i, (h, t) in enumerate(zip(hints, times))]
            cv.setdefault("completeness", {})["total_pages_hint_raw"] = hints[-1]
            (r / "coverage.json").write_text(json.dumps(cv), encoding="utf-8")
            return assess_run(tAC, r, {})
        d6, d8 = "2026-12-06T15:2%d:00+00:00", "2026-12-08T12:1%d:00+00:00"
        vR = _hint_run("runHintX", [8, 8, 8, 8, 7, 7, 7], [d6 % i for i in range(4)] + [d8 % i for i in range(3)])
        ok(vR["status"] == ST_COMPLETE and vR["total_pages_hint"] == 7 and len(vR["resume_risk"]) == 2
           and "8 → 7" in vR["resume_risk"][0] and "跨日续采" in vR["resume_risk"][1] and "提示：" in (vR["reason"] or "")
           and "7/7 页确认" in coverage_text(vR) and "跨日续采" in coverage_text(vR),
           f"BJ02A1C 12-06/12-08: 共 7 页 (not the stale 8), status unchanged, 2 notes ({vR['total_pages_hint']}, {vR.get('resume_risk')})")
        vE = _hint_run("runHintE", [7, 7, None], [d8 % i for i in range(3)])
        ok(vE["total_pages_hint"] == 7 and vE["resume_risk"] == [],
           f"E706A: last page without a pager keeps the previous hint, no note ({vE['total_pages_hint']}, {vE['resume_risk']})")
        vN = _hint_run("runHintN", [3, 3, 3], [d8 % i for i in range(3)])
        ok(vN["total_pages_hint"] == 3 and vN["resume_risk"] == [] and "提示" not in (vN["reason"] or ""),
           "same-session run with a steady total: no note")
        runU = _fake_run(td, "runU", "B913AC1MS", [_occ(1, "9", "B913AC1MS", "¥29.8")], integrity="PARTIAL", stop="NO_NEXT_CONTROL")
        covU = json.loads((runU / "coverage.json").read_text(encoding="utf-8"))
        covU["pages"] = [{"page": 1, "page_load_coverage": "UNCONFIRMED_NO_PAGER_EVIDENCE", "raw_observed": 30,
                          "stop_reason_detail": "bottom_idle_without_pager"}]
        (runU / "coverage.json").write_text(json.dumps(covU), encoding="utf-8")
        vU = assess_run(T("B913AC1MS", "97.90"), runU, {})
        ok(vU["status"] == ST_PARTIAL and "已采集 30 张、末页未确认" in vU["reason"]
           and "已采集 30 张、末页未确认" in coverage_text({**vU, "status": ST_PARTIAL}),
           f"single page without pager = collected, end unconfirmed ({vU.get('reason')})")

        # search redirected to a JD verification host → access stop, not「末页未确认」
        runV = _fake_run(td, "runV", "B915A", [], integrity="PARTIAL", stop="NO_NEXT_CONTROL")
        (runV / "bsk_open_search.json").write_text(json.dumps({"state": {"host": "cfe.m.jd.com", "search_keyword_input": None}}), encoding="utf-8")
        vV = assess_run(T("B915A", "99"), runV, {})
        ok(vV["status"] == ST_STOPPED and vV.get("batch_stop") and "cfe.m.jd.com" in vV["reason"],
           f"verification redirect = access stop ({vV['status']}: {vV.get('reason')})")

        # five display states are distinguished
        ok(display_status({"status": ST_COMPLETE}) == DISPLAY_DONE
           and display_status({"status": ST_PARTIAL, "stop_reason": "HIT_PAGE_BUDGET", "budget_hit": True}) == DISPLAY_PARTIAL
           and display_status({**vU, "status": ST_PARTIAL}) == DISPLAY_END_UNCONFIRMED
           and display_status({"status": ST_STOPPED}) == DISPLAY_STOPPED and display_status({"status": ST_FAILED}) == DISPLAY_STOPPED
           and display_status({"status": ST_PENDING}) == DISPLAY_NOT_RUN, "display states")
        ok("未运行" in uncovered_text({"status": ST_PENDING}) and "2 页未确认" in uncovered_text(
            {"status": ST_PARTIAL, "pages_confirmed": 2, "total_pages_hint": 4, "stop_reason": "HIT_PAGE_BUDGET"}), "uncovered text")
        h = (bd / "batch_report.html").read_text(encoding="utf-8")
        ok("优先审核：疑似目标整箱" in h and "未覆盖页数或原因" in h and h.count("data-cand='1'") == s["candidates_total"],
           "priority section present and not double-counted")

        # resume semantics (v4.2.3-p5 R1): COMPLETE never; PARTIAL → p5f resume (flag); STOPPED with a resumable
        # breakpoint → the SAME run continues (flag + user confirmation), never a new run by itself; NOT_RUN → fresh
        bd8 = td / "batch8"
        bd8.mkdir()
        runP = _fake_run(td, "runP", "B913A1S", [_occ(1, "3", "清风B913A1S 20包", "¥88")], integrity="PARTIAL", stop="NO_NEXT_CONTROL")
        (runP / "checkpoint.json").write_text(json.dumps({"status": "PARTIAL", "stop_reason": "NO_NEXT_CONTROL", "next_page_to_collect": 5,
                                                          "pages_completed": [1, 2, 3, 4], "max_pages": 60}), encoding="utf-8")
        tZ = T("Z915A", "95")
        ck8 = run_batch(bd8, [tA, tS, tAC, tZ], collector=None,
                        offline_runs={"B913A": runA, "B913A1S": runP, "B913AC": runR, "Z915A": runS}, label="合成续跑", limit=3)
        ok([x["status"] for x in ck8["skus"]] == [ST_COMPLETE, ST_PARTIAL, ST_STOPPED, ST_PENDING], f"setup {[x['status'] for x in ck8['skus']]}")
        plan = {x["sku"]: resume_action(x, resume_partial=False, retry_stopped=False) for x in ck8["skus"]}
        ok(plan == {"B913A": None, "B913A1S": None, "B913AC": None, "Z915A": "fresh"}, f"default resume = NOT_RUN only {plan}")
        plan2 = {x["sku"]: resume_action(x, resume_partial=True, retry_stopped=True) for x in ck8["skus"]}
        ok(plan2 == {"B913A": None, "B913A1S": "resume", "B913AC": "resume", "Z915A": "fresh"}, f"full resume plan {plan2}")
        ok(resume_action(ck8["skus"][2], resume_partial=True, retry_stopped=True) == "resume"
           and resume_action(ck8["skus"][2], resume_partial=True, retry_stopped=True, allow_fresh_retry=True) == "fresh_retry",
           "resumable breakpoint → same run by default; a new run only on the user's explicit fresh-retry decision")
        ck8["stop_reason"] = None
        seen_calls = []

        def coll8(t, ld, resume_run_id=None):
            seen_calls.append((t["business_sku"], resume_run_id))
            return {"run_dir": str({"B913A1S": runP, "B913AC": runAC, "Z915A": runS}[t["business_sku"]]), "exit_code": 0}
        ck9 = run_batch(bd8, [tA, tS, tAC, tZ], collector=coll8, label="合成续跑", checkpoint=ck8, resume_partial=True, retry_stopped=True)
        ok(seen_calls == [("B913A1S", "runP"), ("B913AC", "runR"), ("Z915A", None)],
           f"completed untouched, partial and stopped resumed by run id, nothing re-collected from page 1 ({seen_calls})")
        e9 = {x["sku"]: x for x in ck9["skus"]}
        ok(len(e9["B913AC"].get("attempts") or []) == 1 and e9["B913AC"]["status"] == ST_PARTIAL
           and (bd8 / "skus" / "B913AC" / "batch_candidates_sku.attempt1.json").exists()
           and e9["B913A"].get("attempts") is None, "attempt history kept, completed SKU untouched")
        ok(write_batch_reports(bd8, ck9, {**tinfo, "targets": [tA, tS, tAC, tZ]})["output_consistency"]["consistent"],
           "report consistent after resume")
        # resume after an access stop requires explicit user confirmation and sends nothing
        (bd8 / "targets_snapshot.json").write_text(json.dumps({**tinfo, "targets": [tA, tS, tAC, tZ]}, default=str), encoding="utf-8")
        ck9["skus"][2]["status"] = ST_STOPPED
        write_json(bd8 / "batch_checkpoint.json", ck9)
        try:
            main(["--resume-batch", "batch8", "--browser", "x", "--out-root", str(td)])
            fails.append("resume after access stop must require --confirm-jd-ok")
        except SystemExit as exc:
            ok("--confirm-jd-ok" in str(exc), f"confirm gate message ({exc})")

        # v4.2.3-p5 R2: a fresh retry of a SKU with confirmed pages is an Attempt Run; the Active Run stays unless the
        # attempt is COMPLETE and covers at least as much
        bd11 = td / "batch11"
        bd11.mkdir()
        runQ = _fake_run(td, "runQ", "B913AC", [_occ(1, "2", "清风B913AC 20包", "¥95"), _occ(2, "7", "清风B913AC 20包", "¥90", page=2)],
                         integrity="PARTIAL", stop="BSK_OBSERVATION_STALE", pages=2)
        (runQ / "checkpoint.json").write_text(json.dumps({"status": "PAUSED", "stop_reason": "BSK_OBSERVATION_STALE",
                                                          "pages_completed": [1, 2], "next_page_to_collect": 3, "max_pages": 60}),
                                              encoding="utf-8")
        ck11 = run_batch(bd11, [tAC], collector=None, offline_runs={"B913AC": runQ}, label="合成尝试")
        e11 = ck11["skus"][0]
        ok(e11["status"] == ST_STOPPED and e11["pages_confirmed"] == 2, f"attempt setup {e11['status']} {e11.get('pages_confirmed')}")
        ok(resume_action(e11, resume_partial=True, retry_stopped=True) == "resume"
           and resume_action(e11, resume_partial=True, retry_stopped=False) is None, "BSK pause → same-run resume, only when confirmed")
        cand11 = (bd11 / "skus" / "B913AC" / "batch_candidates_sku.json").read_bytes()
        (runQ / "collect.lock").write_text("{}", encoding="utf-8")  # breakpoint not resumable → only an explicit fresh retry
        d11 = ptr.decide(e11)
        ok(d11["blocked"] and d11["action"] is None and resume_action(e11, resume_partial=True, retry_stopped=True) is None,
           f"broken breakpoint blocks, never an automatic fresh retry ({d11['code']})")
        ck11["stop_reason"] = None
        runE = _fake_run(td, "runE", "B913AC", [], integrity="PARTIAL", stop="BSK_NAVIGATION_FAILED", pages=0)
        ck11 = run_batch(bd11, [tAC], collector=None, offline_runs={"B913AC": runE}, label="合成尝试", checkpoint=ck11,
                         retry_stopped=True, fresh_retry_skus={"B913AC"})
        e11 = ck11["skus"][0]
        ok(e11["p5f_run_id"] == "runQ" and e11["pages_confirmed"] == 2 and e11["status"] == ST_STOPPED
           and (bd11 / "skus" / "B913AC" / "batch_candidates_sku.json").read_bytes() == cand11
           and e11["attempt_runs"][-1]["outcome"] == "kept_active" and "原有效采集" in (ck11.get("stop_reason") or ""),
           f"failed attempt keeps the Active Run, its candidates and pages ({e11.get('p5f_run_id')}, {ck11.get('stop_reason')})")
        ck11["stop_reason"] = None
        runF = _fake_run(td, "runF", "B913AC", [_occ(1, "2", "清风B913AC 20包", "¥95")], integrity="PARTIAL", stop="NO_PROGRESS", pages=1)
        ck11 = run_batch(bd11, [tAC], collector=None, offline_runs={"B913AC": runF}, label="合成尝试", checkpoint=ck11,
                         retry_stopped=True, fresh_retry_skus={"B913AC"})
        e11 = ck11["skus"][0]
        ok(e11["p5f_run_id"] == "runQ" and len(e11["attempt_runs"]) == 2 and e11["attempt_runs"][-1]["pages_confirmed"] == 1,
           "attempt with fewer pages never replaces the Active Run")
        ck11["stop_reason"] = None
        ck11 = run_batch(bd11, [tAC], collector=None, offline_runs={"B913AC": runAC}, label="合成尝试", checkpoint=ck11,
                         retry_stopped=True, fresh_retry_skus={"B913AC"})
        e11 = ck11["skus"][0]
        ok(e11["p5f_run_id"] == "runQ" and "未完整覆盖" in e11["attempt_runs"][-1]["promotion"],
           "an incomplete (page-budget) attempt is not promoted")
        ck11["stop_reason"] = None
        runFew = _fake_run(td, "runFew", "B913AC", [_occ(1, "2", "清风B913AC 20包", "¥95")], pages=1)
        ck11 = run_batch(bd11, [tAC], collector=None, offline_runs={"B913AC": runFew}, label="合成尝试", checkpoint=ck11,
                         retry_stopped=True, fresh_retry_skus={"B913AC"})
        e11 = ck11["skus"][0]
        ok(e11["p5f_run_id"] == "runQ" and "少于原有效采集" in e11["attempt_runs"][-1]["promotion"],
           "a COMPLETE attempt with fewer pages than the Active Run is not promoted by itself")
        ck11["stop_reason"] = None
        runC = _fake_run(td, "runC", "B913AC", [_occ(1, "2", "清风B913AC 20包", "¥95"), _occ(2, "8", "清风B913AC 20包", "¥91", page=2)],
                         pages=2)
        # COMPLETE, enough pages, quality gates pass — but the full promote verification (page files, summaries,
        # identity…) fails on this synthetic run: the Active Run must stay
        cand_q = (bd11 / "skus" / "B913AC" / "batch_candidates_sku.json").read_bytes()
        ck11 = run_batch(bd11, [tAC], collector=None, offline_runs={"B913AC": runC}, label="合成尝试", checkpoint=ck11,
                         retry_stopped=True, fresh_retry_skus={"B913AC"})
        e11 = ck11["skus"][0]
        pv11 = e11["attempt_runs"][-1].get("promotion_verification") or {}
        ok(e11["p5f_run_id"] == "runQ" and e11["attempt_runs"][-1]["outcome"] == "kept_active"
           and "未通过完整校验" in e11["attempt_runs"][-1]["promotion"] and not pv11.get("ok") and pv11.get("reasons")
           and (bd11 / "skus" / "B913AC" / "batch_candidates_sku.json").read_bytes() == cand_q
           and not (list((bd11 / "recovery").glob("switch_journal_*")) if (bd11 / "recovery").exists() else []),
           f"COMPLETE attempt that fails the full verification is not promoted ({e11['attempt_runs'][-1].get('promotion')})")
        ck11["stop_reason"] = None
        ck11 = run_batch(bd11, [tAC], collector=None, offline_runs={"B913AC": runC}, label="合成尝试", checkpoint=ck11,
                         retry_stopped=True, fresh_retry_skus={"B913AC"},
                         verify_promotion=lambda _e, _rd: {"ok": True, "reasons": []})  # synthetic run: verifier stubbed
        e11 = ck11["skus"][0]
        ok(e11["p5f_run_id"] == "runC" and e11["status"] == ST_COMPLETE and e11["attempt_runs"][-1]["outcome"] == "promoted"
           and e11["attempts"][-1]["p5f_run_id"] == "runQ" and (bd11 / "skus" / "B913AC" / "batch_candidates_sku.attempt1.json").exists()
           and not list((bd11 / "recovery").glob("switch_journal_*")) and not list((bd11 / "recovery").glob("promote_*")),
           f"complete attempt is promoted, old active kept as history ({e11.get('p5f_run_id')} {e11.get('status')})")

        # deferred SKU: skipped by resume (any flags), shown as deferred, evidence untouched; undefer restores
        bd10 = td / "batch10"
        bd10.mkdir()
        ck10 = run_batch(bd10, [tA, tS, tAC, tZ], collector=None,
                         offline_runs={"B913A": runA, "B913A1S": runP, "B913AC": runR, "Z915A": runS}, label="合成搁置", limit=3)
        ck10["stop_reason"] = None
        write_json(bd10 / "batch_checkpoint.json", ck10)
        (bd10 / "targets_snapshot.json").write_text(json.dumps({**tinfo, "targets": [tA, tS, tAC, tZ]}, default=str), encoding="utf-8")
        before = json.dumps(next(x for x in ck10["skus"] if x["sku"] == "B913A1S"), default=str, sort_keys=True)
        ok(main(["--defer", "batch10", "--skus", "B913A1S", "--defer-reason", "合成", "--out-root", str(td)]) == 0, "defer runs offline")
        ckd = json.loads((bd10 / "batch_checkpoint.json").read_text(encoding="utf-8"))
        ed = next(x for x in ckd["skus"] if x["sku"] == "B913A1S")
        ok(ed["deferred"]["status_when_deferred"] == ST_PARTIAL and ed["status"] == ST_PARTIAL
           and json.dumps({k: v for k, v in ed.items() if k != "deferred"}, default=str, sort_keys=True) == before,
           "defer keeps status and every evidence field")
        ok(resume_action(ed, resume_partial=True, retry_stopped=True) is None and display_status(ed) == DISPLAY_DEFERRED
           and "已搁置" in uncovered_text(ed), "deferred SKU skipped and shown as deferred")
        calls10 = []
        ckr = run_batch(bd10, [tA, tS, tAC, tZ], collector=lambda t, ld, **kw: (calls10.append((t["business_sku"], kw.get("resume_run_id")))
                        or {"run_dir": str({"B913AC": runAC, "Z915A": runS}[t["business_sku"]]), "exit_code": 0}),
                        label="合成搁置", checkpoint=ckd, resume_partial=True, retry_stopped=True)
        ok(calls10 == [("B913AC", "runR"), ("Z915A", None)], f"resume skips deferred, keeps order ({calls10})")
        s10 = write_batch_reports(bd10, ckr, {**tinfo, "targets": [tA, tS, tAC, tZ]})
        ok(s10["output_consistency"]["consistent"] and s10["display_status_counts"].get(DISPLAY_DEFERRED) == 1,
           f"report shows deferred ({s10['display_status_counts']})")
        try:
            main(["--defer", "batch10", "--skus", "B913A", "--out-root", str(td)])
            fails.append("a COMPLETE SKU must not be deferrable")
        except SystemExit:
            pass
        write_json(bd10 / "batch_checkpoint.json", ckr)
        ok(main(["--undefer", "batch10", "--skus", "B913A1S", "--out-root", str(td)]) == 0, "undefer runs offline")
        eu = next(x for x in json.loads((bd10 / "batch_checkpoint.json").read_text(encoding="utf-8"))["skus"] if x["sku"] == "B913A1S")
        ok("deferred" not in eu and eu.get("deferred_history") and resume_action(eu, resume_partial=True, retry_stopped=False) == "resume",
           "undefer restores resume eligibility, history kept")

        # missing red line can never reach screening
        try:
            p5n.run_screen({**tA, "red_line": "127"}, p5n.load_p5f_run(runA), td / "x")
            fails.append("non-Decimal red line must be refused")
        except SystemExit:
            pass
        try:
            select_targets(tinfo, None)
            fails.append("--skus must be explicit")
        except SystemExit:
            pass

    if fails:
        print("SELF-CHECK FAIL:")
        for f in fails:
            print(" -", f)
        return 1
    print(f"SELF-CHECK OK ({RULES_VERSION})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
