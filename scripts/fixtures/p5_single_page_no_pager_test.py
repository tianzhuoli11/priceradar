"""
P5-R4 offline: a normal single search page with no pager bar can be confirmed, and only with
positive evidence. No browser, no BrowserSkill, no JD.

  python scripts/fixtures/p5_single_page_no_pager_test.py

Happy-path pages use JdSim (pager mode "absent", slash widget 1/1, load_more_control null).
Historical ZJ02A7R / VJ02A2L / E706A fields are reconstructed. A saved page that never recorded
load_more_control stays unconfirmed; the test does not loosen that rule.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import p5_scan_profile_test as sim  # noqa: E402

bsk = sim.bsk
p5f = sim.p5f
p5p = sim.p5p
band = sim.band
ptr = sim.load("priceradar_run_pointer")
recovery = sim.load("priceradar_run_recovery")
skill = sim.load("p10_skill_entry")

SINGLE = bsk.PAGE_LOAD_SINGLE_PAGE_NO_PAGER
CONFIRMED = bsk.PAGE_LOAD_CONFIRMED
FAILS: list[str] = []
TABLE: list[dict[str, Any]] = []

# Field-level copies of the 2026-12-11 official reads (investigation + page JSON). Not a byte copy.
ZJ_QUERY = "自然宣言 ZJ02A7R"
ZJ_IDS = ["10208069429530", "10237363477013"]
ZJ_URL = "https://search.jd.com/Search?keyword=%E8%87%AA%E7%84%B6%E5%AE%A3%E8%A8%80%20ZJ02A7R&enc=utf-8"
VJ_QUERY = "唯洁雅 VJ02A2L"
VJ_URL = "https://search.jd.com/Search?keyword=%E5%94%AF%E6%B4%81%E9%9B%85%20VJ02A2L&enc=utf-8"
PROD = Path(r"C:\PR423\priceradar-v4.2.3-windows-test-full\PriceRadar-v4.2.3-Win\runtime\artifacts\collect_all_runs")
REAL_PAGES = {
    "ZJ02A7R": PROD / "20261211T125926Z_collect_cd093e" / "pages" / "page_001.json",
    "VJ02A2L": PROD / "20261211T122906Z_collect_2568b8" / "pages" / "page_001.json",
    "E706A": PROD / "20261211T122107Z_collect_4346d7" / "pages" / "page_002.json",
}


def check(name: str, cond: bool, detail: Any = None) -> None:
    if cond:
        print(f"OK  {name}")
    else:
        print(f"FAIL {name} :: {detail}")
        FAILS.append(name)


def ids_of(res: dict[str, Any]) -> list[str]:
    return [str(r.get("jd_product_id") or "") for r in res.get("rows") or []]


def run_both(pages: list[dict[str, Any]], *, page: int = 1, **sim_kw: Any):
    rp, _, _ = sim.run_page(bsk, "p4", pages, page=page, **sim_kw)
    rf, _, _ = sim.run_page(bsk, "fast", pages, page=page, **sim_kw)
    return rp, rf


def note(name: str, rp: dict[str, Any], rf: dict[str, Any]) -> None:
    fs = rf.get("fast_scan") or {}
    row = {
        "scenario": name,
        "p4_coverage": rp.get("page_load_coverage"),
        "fast_coverage": rf.get("page_load_coverage"),
        "fast_outcome": fs.get("outcome"),
        "p4_reads": len(rp.get("scroll_meta") or []),
        "fast_reads": len(rf.get("scroll_meta") or []),
        "p4_scrolls": rp.get("scroll_count"),
        "fast_scrolls": rf.get("scroll_count"),
        "p4_products": len(ids_of(rp)),
        "fast_products": len(ids_of(rf)),
    }
    TABLE.append(row)
    print(
        f"    p4 {row['p4_coverage']} reads={row['p4_reads']} scrolls={row['p4_scrolls']} n={row['p4_products']}"
        f" | fast {row['fast_outcome']} reads={row['fast_reads']} scrolls={row['fast_scrolls']} n={row['fast_products']}"
    )


def agree_class(rp: dict[str, Any], rf: dict[str, Any]) -> bool:
    """Same confirmation class: both the new status, both the pager CONFIRMED, or both unconfirmed."""
    a, b = rp.get("page_load_coverage"), rf.get("page_load_coverage")
    if a == SINGLE or b == SINGLE:
        return a == b == SINGLE
    if a == CONFIRMED or b == CONFIRMED:
        return a == b == CONFIRMED
    return not bsk.page_load_is_confirmed(a) and not bsk.page_load_is_confirmed(b)


def absent(n: int, **kw: Any) -> list[dict[str, Any]]:
    return [sim.make_page(1, [n], dup=False, pager="absent", **kw)]


def expect_single(name: str, n: int, pages: list[dict[str, Any]] | None = None, **sim_kw: Any) -> None:
    rp, rf = run_both(pages or absent(n), **sim_kw)
    note(name, rp, rf)
    check(f"{name}：Fast 与 p4 都确认为单页无分页栏", rp.get("page_load_coverage") == SINGLE and rf.get("page_load_coverage") == SINGLE
          and (rf.get("fast_scan") or {}).get("outcome") == SINGLE, (rp.get("page_load_coverage"), rf.get("page_load_coverage"),
                                                                    (rf.get("fast_scan") or {}).get("outcome"),
                                                                    (rf.get("fast_scan") or {}).get("fallback_reason")))
    check(f"{name}：{n} 个商品都保留", len(ids_of(rp)) == n and set(ids_of(rp)) == set(ids_of(rf)),
          (len(ids_of(rp)), len(ids_of(rf))))
    check(f"{name}：Fast 读取少于历史 10 次、滚动少于历史 9 次",
          len(rf.get("scroll_meta") or []) < 10 and int(rf.get("scroll_count") or 0) < 9,
          (len(rf.get("scroll_meta") or []), rf.get("scroll_count")))
    check(f"{name}：证据写入结果且 Fast 未回退 p4",
          bool(rp.get("single_page_evidence")) and bool(rf.get("single_page_evidence"))
          and (rf.get("fast_scan") or {}).get("outcome") != "FALLBACK_P4",
          rf.get("stop_reason_detail"))


def expect_not(name: str, pages: list[dict[str, Any]], *, page: int = 1, keep: int | None = None,
               empty: bool = False, coverage: str | None = None, **sim_kw: Any) -> None:
    rp, rf = run_both(pages, page=page, **sim_kw)
    note(name, rp, rf)
    check(f"{name}：Fast 与 p4 确认类别一致", agree_class(rp, rf),
          (rp.get("page_load_coverage"), rf.get("page_load_coverage"), (rf.get("fast_scan") or {}).get("outcome")))
    check(f"{name}：未当成单页无分页栏确认", rp.get("page_load_coverage") != SINGLE and rf.get("page_load_coverage") != SINGLE,
          (rp.get("page_load_coverage"), rf.get("page_load_coverage")))
    if coverage:
        check(f"{name}：覆盖状态为 {coverage}", rp.get("page_load_coverage") == coverage and rf.get("page_load_coverage") == coverage,
              (rp.get("page_load_coverage"), rf.get("page_load_coverage")))
    if empty:
        check(f"{name}：没有留下商品", ids_of(rp) == [] and ids_of(rf) == [], (len(ids_of(rp)), len(ids_of(rf))))
    if keep is not None:
        check(f"{name}：已读到的 {keep} 个商品仍在", len(ids_of(rp)) == keep and set(ids_of(rp)) == set(ids_of(rf)),
              (len(ids_of(rp)), len(ids_of(rf))))


def card(pid: str, y: int) -> dict[str, Any]:
    return {"jd_product_id": pid, "product_id": pid, "title": f"商品 {pid}", "card_price_status": "OK",
            "card_price_main_text": "¥10.00", "card_abs_y": y}


def grid_state(query: str, url: str, pids: list[str], *, y: int, ymax: int, load_more: Any = None,
               include_load_more: bool = True, include_sources: bool = True, page_source: str = "slash_widget",
               cur: int = 1, tot: int = 1, pager_text: str | None = None, next_control: dict[str, Any] | None = None,
               next_candidates: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    cards = [card(pid, 384 + (i // 6) * 432) for i, pid in enumerate(pids)]
    state: dict[str, Any] = {
        "url": url, "host": "search.jd.com", "search_keyword_input": None,
        "data_sku_count": len(cards), "unique_ids": list(pids), "cards": cards, "duplicate_cards": [],
        "no_sku_tiles": [],
        "card_stats": {"extracted": len(cards), "visible_now": len(cards), "animation_pending": 0,
                       "document_visibility": "visible", "has_focus": True, "with_title": len(cards), "hidden_skipped": 0},
        "pager_text": pager_text, "current_page_hint": cur, "total_pages_hint": tot, "page_source": page_source,
        "next_control": next_control, "next_candidates": next_candidates or [],
        "loading_hint": False, "restriction_tip": None, "scroll_host": "document",
        "scroll_y": y, "scroll_max": ymax, "pager_near_bottom": False,
    }
    if include_sources:
        state["page_sources"] = [{"kind": "slash_widget", "cur": cur, "tot": tot, "text": f"{cur} / {tot}",
                                  "className": "_pagination_"}]
    if include_load_more:
        state["load_more_control"] = load_more
    return state


def assess(state: dict[str, Any], query: str, *, page_index: int = 1, bottom_reads: int = 2, **kw: Any) -> dict[str, Any]:
    ids = {str(x) for x in state.get("unique_ids") or []}
    return bsk.single_page_no_pager_assessment(
        state, query=query, page_index=page_index, seen_ids=kw.pop("seen_ids", ids),
        bottom_stable_reads=bottom_reads, grid_cleared=False, scroll_error_count=0,
        saw_pager=False, saw_multipage_hint=False, reference_slots=None, **kw,
    )


def replay_saved(label: str, path: Path, query: str, url: str, expect_n: int) -> None:
    """Raw saved page JSON has no load_more_control. That alone keeps the historical read unconfirmed."""
    if not path.exists():
        check(f"{label} 原始文件可读（只读核对）", False, str(path))
        return
    page = json.loads(path.read_text(encoding="utf-8"))
    meta = page.get("scroll_meta") or []
    counts = [m.get("raw_rows") for m in meta]
    check(f"{label} 历史文件每轮读取都是 {expect_n} 个商品", bool(counts) and set(counts) == {expect_n}, counts[:12])
    check(f"{label} 历史覆盖是 UNCONFIRMED_NO_PAGER_EVIDENCE",
          page.get("page_load_coverage") == "UNCONFIRMED_NO_PAGER_EVIDENCE", page.get("page_load_coverage"))
    pager = page.get("pager") or {}
    check(f"{label} 历史分页为 slash_widget 1/1 且无下一页控件",
          page.get("page_source") == "slash_widget" and pager.get("status") == "NOT_FOUND"
          and pager.get("current_page_hint") == 1 and pager.get("total_pages_hint") == 1
          and not pager.get("pager_text"), pager)
    last = meta[-1] if meta else {}
    pids = [str(r.get("jd_product_id")) for r in page.get("rows") or []]
    raw = grid_state(query, url, pids, y=int(last.get("scroll_y") or 0), ymax=int(last.get("scroll_max") or 1),
                     include_load_more=False, include_sources=False)
    raw["page_source"] = page.get("page_source")
    got = assess(raw, query)
    check(f"{label} 原始存档缺少 load_more 观察，回放保持未确认", not got["ok"] and "load_more_not_observed" in got["blockers"],
          got["blockers"])
    live = grid_state(query, url, pids, y=int(last.get("scroll_y") or 0), ymax=int(last.get("scroll_max") or 1),
                      load_more=None)
    # The open-search shot was at the top. Only a bottom read can confirm.
    if int(last.get("scroll_y") or 0) < int(last.get("scroll_max") or 1) - 48:
        check(f"{label} 未到底的读取不能确认", not assess(live, query)["ok"], assess(live, query)["blockers"])
    else:
        ok = assess(live, query)
        check(f"{label} 补上新采集器会写出的 load_more=null 与 1/1 文本后，底部稳定网格可以确认",
              ok["ok"] and ok["evidence"]["product_ids"] == expect_n, ok["blockers"])


def main() -> int:
    check("三处已确认页集合一致",
          bsk.CONFIRMED_PAGE_LOADS == ptr.CONFIRMED_PAGE_LOADS == recovery.CONFIRMED_PAGE_LOADS
          == frozenset({CONFIRMED, SINGLE}),
          (bsk.CONFIRMED_PAGE_LOADS, ptr.CONFIRMED_PAGE_LOADS, recovery.CONFIRMED_PAGE_LOADS))

    for n in (1, 2, 3, 5, 10, 36, 60):
        expect_single(f"{n} 个商品，真实单页，无分页栏", n)

    expect_pager_like = [sim.make_page(1, [5], last=True, dup=False)]
    rp, rf = run_both(expect_pager_like)
    note("5 个商品，禁用分页栏", rp, rf)
    check("少量商品且有禁用分页栏：仍走 CONFIRMED / CONFIRMED_FAST",
          rp.get("page_load_coverage") == CONFIRMED and rf.get("page_load_coverage") == CONFIRMED
          and (rf.get("fast_scan") or {}).get("outcome") == "CONFIRMED_FAST"
          and not rp.get("single_page_evidence"),
          (rp.get("page_load_coverage"), (rf.get("fast_scan") or {}).get("outcome")))
    check("禁用分页栏页保留 5 个商品", len(ids_of(rf)) == 5, len(ids_of(rf)))

    expect_not("多页中途分页栏暂时消失", [sim.make_page(1, [10], dup=False, pager="early_only", hint_total=3)])
    expect_not("分页栏延迟加载后按普通页确认", [sim.make_page(1, [12], dup=False, pager="late", hint_total=2)],
               coverage=CONFIRMED)
    # late pager must be the pager confirmation, not the new status (coverage=CONFIRMED already required)
    rp, rf = run_both([sim.make_page(1, [12], dup=False, pager="late", hint_total=2)])
    check("延迟出现的分页栏：Fast 为 CONFIRMED_FAST", (rf.get("fast_scan") or {}).get("outcome") == "CONFIRMED_FAST",
          (rf.get("fast_scan") or {}).get("outcome"))

    expect_not("商品懒加载尚未完成", [sim.make_page(1, [6, 6], dup=False, pager="absent", delays=[0, 999999], loading_visible=True)],
               keep=6)
    # The opening wait is 500ms, so the swap has to land after the first read and before the
    # bottom pair. mutate_model off: the change is observed, not turned into a refused read.
    expect_not("商品数量稳定但 ID 集合变化",
               [sim.make_page(1, [6], dup=False, pager="absent", swap={"after_ms": 2000, "ks": [0, 1]})],
               keep=6, mutate_model=False)
    rp, rf = run_both([sim.make_page(1, [6], dup=False, pager="absent", swap={"after_ms": 2000, "ks": [0, 1]})],
                      mutate_model=False)
    check("ID 变化被记进瞬态证据，数量相同也不能确认",
          int((rp.get("page_integrity") or {}).get("transient_count") or 0) > 0
          and int((rf.get("page_integrity") or {}).get("transient_count") or 0) > 0
          and rp.get("page_load_coverage") != SINGLE,
          ((rp.get("page_integrity") or {}).get("transient_count"), (rf.get("page_integrity") or {}).get("transient_count"),
           rp.get("page_load_coverage")))
    expect_not("搜索结果存在加载更多控件", [sim.make_page(1, [5], dup=False, pager="absent", load_more=True)], keep=5)
    expect_not("无限滚动尚未结束", [sim.make_page(1, [6, 6], dup=False, pager="absent", load_more=True, delays=[0, 999999],
                                              loading_visible=True)], keep=6)
    expect_not("真实 0 商品页面", [sim.make_page(1, [0], dup=False, pager="absent")], empty=True)
    expect_not("DOM 提取失败返回 0 商品", absent(4), empty=True, refuse_extract=set(range(40)))
    expect_not("已有商品后出现暂时空读取", absent(2), keep=2, blank_reads={1})
    for kind in ("captcha", "login", "slider"):
        expect_not(f"访问限制 {kind}", absent(4), coverage="FAILED_RESTRICTED", risk_at_extract={0: kind})

    expect_not("默认 1/1 但缺少真实末页证据",
               [sim.make_page(1, [2], dup=False, pager="absent", page_source="unknown", hint_cur=1, hint_total=1)], keep=2)

    bare = p5f.classify_completeness(
        stop_reason="NO_NEXT_CONTROL", pages_visited=[1], page_failures=[], budget_hit=False, restricted=False,
        page_loads_all_confirmed=True,
        last_pager={"status": "NOT_FOUND", "current_page_hint": 1, "total_pages_hint": 1,
                    "page_source": "unknown", "pager_text": None})
    check("无 slash 也无分页文本的 1/1 不是末页证据", bare["integrity"] == "PARTIAL" and not bare["pagination_reached_end"], bare)
    backed = p5f.classify_completeness(
        stop_reason="NO_NEXT_CONTROL", pages_visited=[1], page_failures=[], budget_hit=False, restricted=False,
        page_loads_all_confirmed=True,
        last_pager={"status": "NOT_FOUND", "current_page_hint": 1, "total_pages_hint": 1,
                    "page_source": "slash_widget", "pager_text": None})
    check("slash_widget 1/1 且每页已确认时完整性为 COMPLETE", backed["integrity"] == "COMPLETE" and backed["pagination_reached_end"], backed)
    unconfirmed_load = p5f.classify_completeness(
        stop_reason="NO_NEXT_CONTROL", pages_visited=[1], page_failures=[], budget_hit=False, restricted=False,
        page_loads_all_confirmed=False,
        last_pager={"status": "NOT_FOUND", "current_page_hint": 1, "total_pages_hint": 1,
                    "page_source": "slash_widget", "pager_text": None})
    check("末页提示成立但页面未确认时仍是 PARTIAL", unconfirmed_load["integrity"] == "PARTIAL"
          and "page_load_unconfirmed" in unconfirmed_load["incomplete_reasons"], unconfirmed_load)

    # E706A page 2: 5 products, disabled next, hints 2/2. Must stay the pager path.
    e_pages = [sim.make_page(2, [5], last=True, dup=False)]
    rp, rf = run_both(e_pages, page=2)
    note("E706A 第2页对照（5 个商品，禁用下一页）", rp, rf)
    check("E706A 对照：CONFIRMED_FAST，不是新状态",
          rf.get("page_load_coverage") == CONFIRMED and (rf.get("fast_scan") or {}).get("outcome") == "CONFIRMED_FAST"
          and len(ids_of(rf)) == 5, (rf.get("page_load_coverage"), (rf.get("fast_scan") or {}).get("outcome")))
    e_state = grid_state(sim.QUERY, sim.TARGET, ids_of(rf) or ["1"], y=100, ymax=100, cur=2, tot=2,
                         pager_text="上一页 1 2 下一页 共2页 到第 页",
                         next_control={"text": "下一页", "disabled": True, "visible": True},
                         next_candidates=[{"text": "下一页", "disabled": True, "y": 40}])
    e_got = assess(e_state, sim.QUERY, page_index=2)
    check("E706A 状态判定不走单页无分页栏", not e_got["ok"] and "pager_evidence_present" in e_got["blockers"], e_got["blockers"])

    replay_saved("ZJ02A7R", REAL_PAGES["ZJ02A7R"], ZJ_QUERY, ZJ_URL, 2)
    replay_saved("VJ02A2L", REAL_PAGES["VJ02A2L"], VJ_QUERY, VJ_URL, 36)
    # Embedded reconstruction, so the verdict does not depend on the production tree.
    zj_top = grid_state(ZJ_QUERY, ZJ_URL, ZJ_IDS, y=0, ymax=707, include_load_more=False, include_sources=True)
    check("ZJ 打开搜索时在页顶且无 load_more 字段：不确认", not assess(zj_top, ZJ_QUERY)["ok"], assess(zj_top, ZJ_QUERY)["blockers"])
    zj_bottom = grid_state(ZJ_QUERY, ZJ_URL, ZJ_IDS, y=1168, ymax=1168, load_more=None)
    zj_ok = assess(zj_bottom, ZJ_QUERY)
    check("ZJ 底部稳定 2 个商品、slash 1/1、无加载更多：可以确认", zj_ok["ok"] and zj_ok["evidence"]["search_identity"] == "url_keyword",
          zj_ok["blockers"])
    vj_ids = [str(100000 + i) for i in range(36)]
    vj_raw = grid_state(VJ_QUERY, VJ_URL, vj_ids, y=3359, ymax=3359, include_load_more=False, include_sources=False)
    check("VJ 仅有历史字段、没有 load_more 观察：不确认", not assess(vj_raw, VJ_QUERY)["ok"], assess(vj_raw, VJ_QUERY)["blockers"])
    vj_ok = assess(grid_state(VJ_QUERY, VJ_URL, vj_ids, y=3359, ymax=3359, load_more=None), VJ_QUERY)
    check("VJ 补齐单页证据后 36 个商品可以确认", vj_ok["ok"] and vj_ok["evidence"]["product_ids"] == 36, vj_ok["blockers"])

    # One real collect: checkpoint, coverage, report, and the batch gate that stopped later SKUs.
    pages = absent(2)
    root = Path(r"C:\PR5N\single_page_e2e")
    if root.exists():
        root = Path(r"C:\PR5N2\single_page_e2e")
    root.mkdir(parents=True, exist_ok=True)
    sim_run = sim.JdSim(pages)
    res, rd = sim.patched_p5f(p5f, sim_run, root, max_pages=2, scan_profile="fast")
    cov = json.loads((rd / "coverage.json").read_text(encoding="utf-8"))
    ckpt = json.loads((rd / "checkpoint.json").read_text(encoding="utf-8"))
    page = json.loads(next((rd / "pages").glob("page_*.json")).read_text(encoding="utf-8"))
    comp = cov["completeness"]
    check("单页采集完整性 COMPLETE 且停止原因为 NO_NEXT_CONTROL",
          comp["integrity"] == "COMPLETE" and comp["stop_reason"] == "NO_NEXT_CONTROL" and res.get("ok"),
          (comp.get("integrity"), comp.get("stop_reason")))
    check("checkpoint 为 DONE，页面覆盖是新状态",
          ckpt.get("status") == "DONE" and page.get("page_load_coverage") == SINGLE and len(page.get("rows") or []) == 2,
          (ckpt.get("status"), page.get("page_load_coverage"), len(page.get("rows") or [])))
    check("HTML 与 CSV 报告都写出", (rd / "report.html").exists() and (rd / "card_occurrences.csv").exists(),
          [p.name for p in rd.iterdir()])
    html = (rd / "report.html").read_text(encoding="utf-8")
    check("HTML 报告写的是完成而不是未确认", "收集完成" in html or "COMPLETE" in html, html[html.find("integrity"):html.find("integrity") + 80] if "integrity" in html else html[:200])
    target = {"search_query": sim.QUERY, "expected_model": sim.QUERY, "business_sku": "B913A1S"}
    verdict = p5p.assess_run(target, rd, {"exit_code": 0})
    check("assess_run 计为采集完成，确认 1 页，不停止批次",
          verdict.get("status") == p5p.ST_COMPLETE and verdict.get("pages_confirmed") == 1 and not verdict.get("batch_stop")
          and verdict.get("stop_reason") == "NO_NEXT_CONTROL", verdict)
    entry = {"sku": "B913A1S", "status": verdict["status"], "pages_confirmed": verdict["pages_confirmed"],
             "pages_visited": verdict["pages_visited"], "total_pages_hint": verdict["total_pages_hint"],
             "stop_reason": verdict["stop_reason"], "budget_hit": False, "screen": {"unique_products": 2}}
    check("确认后的 SKU 不挡住下一个 SKU", skill.pause_reason(entry) is None, skill.pause_reason(entry))
    check("展示状态是采集完成", p5p.display_status(entry) == p5p.DISPLAY_DONE, p5p.display_status(entry))
    cover = band._cover(entry)
    check("报告页数是确认 1 页且完整覆盖", cover["pages"].startswith("确认 1 页") and "完整覆盖" in cover["note"], cover)
    nxt = {"sku": "NEXT", "status": p5p.ST_PENDING}
    check("下一个尚未运行的 SKU 仍显示 0 页，不是 0 个商品链接", band._cover(nxt)["pages"] == "0 页", band._cover(nxt))
    blocked = {**entry, "status": p5p.ST_PARTIAL, "pages_confirmed": 0, "sku": "ZJ02A7R"}
    reason = skill.pause_reason(blocked)
    check("零确认页的 PARTIAL 仍会暂停批次", isinstance(reason, str) and "没有任何一页确认采集成功" in reason, reason)
    decision = ptr.decide(blocked, allow_fresh_retry=False)
    check("NO_NEXT_CONTROL 不会自动 fresh-retry", decision.get("action") != "fresh_retry", decision.get("action"))
    done = ptr.decide({**entry, "sku": "ZJ02A7R"}, allow_fresh_retry=False)
    check("已完整覆盖的 SKU 决策是不再采集", done.get("action") is None and done.get("code") == ptr.D_DONE, done.get("code"))
    promo, why = ptr.promotion_check(verdict, {"quality_stop": None}, 0)
    check("新状态满足 Active Run 晋升的覆盖条件", promo, why)
    print(f"e2e run_dir={rd}")

    print("--- reads / scrolls ---")
    for row in TABLE:
        print(f"{row['scenario']}: fast reads {row['fast_reads']} scrolls {row['fast_scrolls']}; "
              f"p4 reads {row['p4_reads']} scrolls {row['p4_scrolls']}")
    if FAILS:
        print(f"FAILED {len(FAILS)}")
        for name in FAILS:
            print(" -", name)
        return 1
    print(f"OK {len(TABLE)} scenarios, no failures")
    return 0


if __name__ == "__main__":
    sys.exit(main())
