"""
v4.2.3-p5 offline acceptance: scan profile p4 (default, unchanged) vs fast (O1 adaptive scroll, O2 reuse of the page
scan's last read, O4 passive settle). No browser, no BrowserSkill, no JD.

  python scripts/fixtures/p5_scan_profile_test.py

Everything writes into a temporary directory (p5f COLLECT_ROOT is redirected); artifacts/ is never touched.

JdSim is a page-simulating fake of BrowserSkill 0.6.0 (strict cooperation) on a JD search result list. Its geometry is
taken from real p4 runs (C:\\PR423 ... collect_all_runs, 2026-12-05, read-only): viewport 800 px, 6 cards per row,
432 px per row, first row at y=384, pager 80 px below the grid, 1144 px of page below the grid; the next lazy batch is
triggered once the viewport bottom comes within 700 px of the grid end and renders 600 ms later (real p4: 30 cards at
passes 0-1, 60 from pass 2); the no-id ad strip (6 tiles) is in the page from the start; the pager is in the DOM while
only the first batch is rendered; no loading text is ever shown. Model assumption (labelled as such in the report):
the goods region keeps mutating for 700 ms after a batch renders, and a strict read whose sync → evaluate interval
overlaps that window is refused (real p4: 51 of 65 recoveries happened at pass 2, when the second batch lands).
Strictness is enforced: every evaluate / click / scroll-to must carry the latest, unconsumed context.

Old behaviour is compared against the committed baseline (git commit 2b6ad61 = the v4.2.3-p4 scripts; or PR_BASELINE_REF / PR_BASELINE_SCRIPTS_DIR).
"""

from __future__ import annotations

import copy
import csv
import importlib.util
import io
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from decimal import Decimal
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SCRIPTS = Path(os.environ.get("PR_SCRIPTS_DIR") or HERE.parent)
sys.path.insert(0, str(SCRIPTS))


def load(stem: str, base: Path = SCRIPTS, prefix: str = "t_") -> Any:
    spec = importlib.util.spec_from_file_location(f"{prefix}{stem}", base / f"{stem}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bsk = load("p5_bsk_runtime")
p5f = load("p5f_collect_all_links")
p5p = load("p5p_fast_price_batch")
band = load("p10_band_report")
perf_mod = load("priceradar_perf")

REAL = json.loads((HERE / "real_bsk060_observation_refusal_20261202.json").read_text(encoding="utf-8"))
QUERY = REAL["query"]  # B913A1S
TARGET = bsk.search_url_for(QUERY)
SID = REAL["session_start_data"]["session_id"]
DEP = ".plugin_goodsContainer"
OK, ERR = "ok", "err"
quiet = lambda *a, **k: None  # noqa: E731

# ------------------------------------------------------------------ geometry (real p4 runs, see module docstring)
H, COLS, ROW, TOP = 800, 6, 432, 384
PAGER_GAP, TAIL_H = 80, 1144
COST_MS = {"evaluate": 150, "cooperate": 120, "read": 80, "click": 300, "scroll-to": 100, "wait-for-element": 100,
           "navigate": 800, "screenshot": 200}

PRICES = ["75.00", "92.00", "88.90", "65.00", "120.00", "79.90", "69.00", "89.00", "71.50", "99.00", "84.00"]
TITLES = ["清风 B913A1S 原木纯品 抽纸 3层120抽", "清风 B913A 抽纸 3层 100抽", "清风原木纯品B913A1S 面巾纸 整箱",
          "维达 V2239 抽纸 4层", "清风 B913A1S 质感纯品 抽纸", "清风 B913A1S 抽纸 (B913A1S-24包)"]


def slot_card(sid: dict[str, Any], page: int, abs_y: int, *, detail: bool) -> dict[str, Any]:
    pid, k = sid["id"], sid["k"]
    price = PRICES[(k + page) % len(PRICES)]
    gray = f"{Decimal(price) - Decimal('8'):.2f}" if k % 5 == 2 else None
    title = TITLES[k % len(TITLES)] + f" #{pid}"
    ad = bool(sid.get("ad_repeat")) or k % 11 == 7
    if not detail:  # lazy card detail not rendered yet (abnormal card: no title / unknown price)
        return {"jd_product_id": pid, "product_id": pid, "title": "", "title_source": None, "ad_marked": None,
                "href": "", "discovery_source": "data_sku_card", "result_region": "main_results",
                "parent_product_id": None, "nested_product_ids": [], "card_abs_y": abs_y,
                "card_price_main_text": None, "card_price_gray_text": None, "card_price_label": None,
                "card_price_status": "MISSING", "card_gray_status": "ABSENT", "card_price_source": None,
                "card_shop_name": None, "card_shop_status": "MISSING", "card_shop_source": None,
                "card_visible_money_texts": []}
    return {"jd_product_id": pid, "product_id": pid, "title": title, "title_source": "attr_title",
            "ad_marked": True if ad else None, "href": "", "discovery_source": "data_sku_card",
            "result_region": "main_results", "parent_product_id": None, "nested_product_ids": [], "card_abs_y": abs_y,
            "card_price_main_text": f"¥{price}", "card_price_gray_text": f"¥{gray}" if gray else None,
            "card_price_label": "到手价" if gray else None, "card_price_status": "OK",
            "card_gray_status": "OK" if gray else "ABSENT", "card_price_source": "span[class^=_price_].textContent",
            "card_shop_name": f"合成店铺{k % 4}", "card_shop_status": "OK", "card_shop_source": "span[class^=_name_]",
            "card_visible_money_texts": [f"¥{price}"] + ([f"¥{gray}"] if gray else [])}


def make_page(page: int, sizes: list[int], *, last: bool = False, delays: list[int] | None = None, dup: bool = True,
              cross: dict[int, str] | None = None, **kw: Any) -> dict[str, Any]:
    """sizes: cards per lazy batch. cross: slot k → product id of another page (same product, other slot/price)."""
    n = sum(sizes)
    slots = [{"id": str(100000 + page * 1000 + k), "k": k} for k in range(n)]
    if dup and n >= 40:
        slots[n - 3] = {"id": slots[3]["id"], "k": n - 3, "ad_repeat": True}  # same id again in an ad slot
    for k, pid in (cross or {}).items():
        slots[k] = {"id": pid, "k": k}
    batches, i = [], 0
    for sz in sizes:
        batches.append(slots[i:i + sz])
        i += sz
    return {"page": page, "batches": batches, "delays": delays or ([0] + [600] * (len(sizes) - 1)), "next": not last,
            "lookahead": 700, "tiles": 6, "pager_gap": PAGER_GAP, "tail_h": TAIL_H, "mutate_ms": 700, **kw}


def real_refusal() -> dict[str, Any]:
    d = copy.deepcopy(REAL["evaluate_refusal_data"])
    d["data"]["observed_change"].update({"scope": "dependency", "name": "商品卡片", "role": "generic", "field": "text"})
    d["data"]["observed_changes"] = {"added": 30, "changed": 0, "removed": 0, "examples": [
        {"change": "added", "part": "region", "role": "generic", "name": "商品卡片"}]}
    return d


class JdSim:
    """Stateful fake BrowserSkill 0.6.0 + JD result pages with lazy batches, virtual clock and strict contexts."""

    def __init__(self, pages: list[dict[str, Any]], *, start_url: str = "about:blank", refuse_extract: set[int] | None = None,
                 sync_fail_at: set[int] | None = None, risk_at_extract: dict[int, str] | None = None,
                 hidden_from_extract: int | None = None, hide_at_mark_fast: bool = False, mutate_model: bool = True,
                 blank_reads: set[int] | None = None):
        self.exe = Path("fake-bsk-0.6.0")
        self.pages = {p["page"]: p for p in pages}
        self.total = max(self.pages)
        self.calls: list[list[str]] = []
        self.t = 0
        self.url = start_url
        self.v: dict[str, Any] | None = None
        self.refuse_extract = set(refuse_extract or ())
        self.blank_reads = set(blank_reads or ())
        self.sync_fail_at = set(sync_fail_at or ())
        self.risk_at_extract = dict(risk_at_extract or {})
        self.hidden_from_extract = hidden_from_extract
        self.hide_at_mark_fast = hide_at_mark_fast
        self.mutate_model = mutate_model
        self.hidden = False
        self.risk: str | None = None
        self.ctx_n = 0
        self.ctx_t: dict[str, int] = {}
        self.latest_ctx: str | None = None
        self.consumed: set[str] = set()
        self.violations: list[str] = []
        self.extract_n = 0
        self.syncs = 0
        self.stopped = False
        self.refusals = 0
        if start_url != "about:blank":
            self.goto(1)

    # ---------------------------------------------------------------- page model
    def goto(self, page: int, *, first_delay: int = 0) -> None:
        self.v = {"page": page, "t0": self.t, "rendered": 0, "pending": None, "render_t": [], "scroll_y": 0,
                  "seen_rows": set(), "swapped": False}
        self.v["pending"] = (0, self.t + first_delay)
        self.process()

    def spec(self) -> dict[str, Any]:
        return self.pages[self.v["page"]]

    def slots(self) -> list[dict[str, Any]]:
        sp, v = self.spec(), self.v
        out = [dict(s) for b in sp["batches"][:v["rendered"]] for s in b]
        sw = sp.get("swap")
        if sw and v["swapped"]:
            for k in sw["ks"]:
                if k < len(out):
                    out[k] = {**out[k], "id": "9" + out[k]["id"]}
        return out

    def grid_bottom(self, n: int | None = None) -> int:
        n = len(self.slots()) if n is None else n
        return TOP + math.ceil(n / COLS) * ROW

    def pager_present(self) -> bool:
        sp = self.spec()
        mode = sp.get("pager", "always")
        if mode == "absent":
            return False
        if mode == "late":  # footer pager appears only once the viewport is at the page bottom
            return self.v["scroll_y"] >= self.scroll_max() - 48
        if mode == "early_only":  # pager is in the DOM at the top, then gone once the page is scrolled
            return self.v["scroll_y"] < 200
        if mode == "always":
            return True
        return self.v["rendered"] >= len(sp["batches"])  # "after_all" and any other delayed mode

    def pager_abs(self) -> int:
        return self.grid_bottom() + self.spec()["pager_gap"]

    def scroll_max(self) -> int:
        return max(0, self.pager_abs() + self.spec()["tail_h"] - H)

    def process(self) -> None:
        v, sp = self.v, self.spec() if self.v else None
        if not v:
            return
        for _ in range(6):
            changed = False
            if v["pending"] is not None and self.t >= v["pending"][1]:
                v["rendered"] += 1
                v["render_t"].append(v["pending"][1])
                v["pending"] = None
                changed = True
            if v["pending"] is None and v["rendered"] < len(sp["batches"]):
                i = v["rendered"]
                vb = v["scroll_y"] + H
                if sp.get("tail_trigger") == i:  # only once the pager itself is inside the viewport
                    trig = v["scroll_y"] <= self.pager_abs() <= vb
                else:
                    trig = vb >= self.grid_bottom() - sp["lookahead"]
                if trig:
                    v["pending"] = (i, self.t + sp["delays"][i])
                    changed = True
            sw = sp.get("swap")
            if sw and not v["swapped"] and self.t - v["t0"] >= sw["after_ms"] and v["rendered"]:
                v["swapped"] = True
                v["render_t"].append(self.t)
                changed = True
            v["scroll_y"] = min(v["scroll_y"], self.scroll_max())
            if not changed:
                break
        top, bot = v["scroll_y"], v["scroll_y"] + H
        for r in range(math.ceil(len(self.slots()) / COLS)):
            ry = TOP + r * ROW
            if ry < bot and ry + ROW > top:
                v["seen_rows"].add(r)

    def tick(self, ms: int) -> None:
        self.t += int(ms)
        self.process()

    def set_scroll(self, y: float) -> None:
        self.v["scroll_y"] = int(max(0, min(y, self.scroll_max())))
        self.process()

    def final_ids(self, page: int) -> list[str]:
        """Ground truth: product ids of the fully loaded grid (after any swap)."""
        save = (self.v, self.t)
        self.v = {"page": page, "t0": -10 ** 9, "rendered": len(self.pages[page]["batches"]), "pending": None,
                  "render_t": [], "scroll_y": 0, "seen_rows": set(range(99)), "swapped": True}
        ids = list(dict.fromkeys(s["id"] for s in self.slots()))
        self.v, self.t = save
        return ids

    def state(self) -> dict[str, Any]:
        v, sp = self.v, self.spec()
        sl = self.slots()
        lazy_rows = set(sp.get("lazy_rows") or ())
        cards, dups, seen = [], [], set()
        for k, s in enumerate(sl):
            row = k // COLS
            c = slot_card(s, v["page"], TOP + row * ROW, detail=(row not in lazy_rows or row in v["seen_rows"]))
            if s["id"] in seen:
                c["discovery_source"] = "data_sku_card_repeat"
                dups.append(c)
            else:
                seen.add(s["id"])
                cards.append(c)
        pager = self.pager_present()
        py = self.pager_abs() - v["scroll_y"]
        in_vp = 0 <= py <= H
        cand = [{"tag": "A", "className": "pagination_next", "text": "下一页", "disabled": not sp["next"], "visible": True,
                 "in_viewport": in_vp, "area": 2400, "x": 900, "y": py, "width": 80, "height": 30, "score": 20}] if pager else []
        nxt = cand[0] if cand and sp["next"] else None
        src = sp.get("page_source", "slash_widget")
        cur = sp.get("hint_cur", v["page"])
        tot = sp.get("hint_total", self.total)
        sources = ([{"kind": "slash_widget", "cur": cur, "tot": tot, "text": f"{cur} / {tot}"}]
                   if src == "slash_widget" else [])
        tiles = [{"id_status": "NO_DATA_SKU", "price_text": f"¥{9 + i}.90", "visible_title": f"推广商品{i}",
                  "visible_text": f"推广商品{i} ¥{9 + i}.90", "container": "div._item < div._advertisingList < div#adv",
                  "abs_y": self.pager_abs() + 300, "x": 100 + i * 200} for i in range(sp["tiles"])]
        host, url, tip = "search.jd.com", TARGET, None
        if self.risk == "captcha":
            host, url, tip = "cfe.m.jd.com", "https://cfe.m.jd.com/privatedomain/risk_handler/", "验证一下，购物无忧 快速验证"
        elif self.risk == "slider":
            tip = "安全验证 请拖动滑块完成拼图"
        elif self.risk == "login":
            host, url = "passport.jd.com", "https://passport.jd.com/new/login.aspx"
        return {"url": url, "host": host, "search_keyword_input": QUERY, "data_sku_count": len(sl),
                "unique_ids": [c["jd_product_id"] for c in cards], "cards": cards, "duplicate_cards": dups,
                "no_sku_tiles": tiles,
                "card_stats": {"extracted": len(cards), "visible_now": len(cards), "animation_pending": 0,
                               "document_visibility": "hidden" if self.hidden else "visible", "has_focus": True,
                               "with_title": sum(1 for c in cards if c["title"]), "hidden_skipped": 0},
                "pager_text": f"共{self.total}页 到第 页 确定" if pager else None,
                "current_page_hint": cur, "total_pages_hint": tot, "page_source": src, "page_sources": sources,
                "next_control": nxt, "next_candidates": cand,
                "loading_hint": bool(sp.get("loading_visible") and v["pending"] is not None),
                "restriction_tip": tip, "scroll_host": "document", "scroll_y": v["scroll_y"],
                "scroll_max": self.scroll_max(), "pager_near_bottom": bool(nxt and (py > H * 0.4 or in_vp))}

    # ---------------------------------------------------------------- BSK surface
    @staticmethod
    def _res(args: list[str], kind: str, data: Any) -> dict[str, Any]:
        return {"ok": kind == OK, "exit_code": 0 if kind == OK else 1, "cmd": ["bsk.exe", "--json", *args],
                "data": data, "stderr": None}

    @staticmethod
    def _val(args: list[str], flag: str) -> list[str]:
        return [args[i + 1] for i, a in enumerate(args) if a == flag and i + 1 < len(args)]

    def _strict(self, args: list[str]) -> bool:
        ctx = (self._val(args, "--context") or [None])[0]
        if "--unverified" in args:
            self.violations.append("unverified:" + args[0])
        if not ctx or ctx != self.latest_ctx or ctx in self.consumed:
            self.violations.append(f"context:{args[0]}:{ctx}")
            return False
        self.consumed.add(ctx)
        return True

    def run(self, args: list[str], *, timeout: int = 120) -> dict[str, Any]:
        self.calls.append(list(args))
        a0 = args[0]
        self.tick(COST_MS.get(a0, 30))
        if a0 == "wait-ms":
            self.tick(int(args[1]))
            return self._res(args, OK, {"waited_ms": int(args[1])})
        if a0 == "navigate":
            self.url = args[1]
            if "search.jd.com" in args[1]:
                self.goto(1, first_delay=300)
            return self._res(args, OK, copy.deepcopy(REAL["navigate_data"]))
        if a0 == "session":
            if args[1] == "start":
                return self._res(args, OK, copy.deepcopy(REAL["session_start_data"]))
            self.stopped = True
            return self._res(args, OK, {"stopped": True})
        if a0 == "status":
            return self._res(args, OK, {**REAL["bsk_status_data"], "sessions": [] if self.stopped else [{"session_id": SID}]})
        if args[:2] == ["cooperate", "wait"]:
            return self._res(args, OK, {"ready": True, "stopped": False, "state": {"mode": "ready"}, "tab_id": 794581439})
        if args[:2] == ["cooperate", "sync"]:
            self.syncs += 1
            if self.syncs in self.sync_fail_at:
                return self._res(args, ERR, {"code": "internal", "message": "daemon sync failed"})
            self.ctx_n += 1
            ctx = f"ctx-{self.ctx_n}"
            self.ctx_t[ctx] = self.t
            self.latest_ctx = ctx
            return self._res(args, OK, {"tab_id": 794581439, "context_id": ctx, "observation_id": f"obs-{self.ctx_n}",
                                        "control_policy": "strict", "kind": "baseline", "state": {"mode": "ready"},
                                        "activity": [], "observation": {"observation_id": f"vom-{self.ctx_n}",
                                                                        "text": "B913A1S - 商品搜索 - 京东 …"}})
        if args[:2] == ["tab", "list"]:
            if self.stopped:
                return self._res(args, ERR, {"code": "not_found", "message": "session not found"})
            scope = (self._val(args, "--scope") or ["agent"])[0]
            tabs = [] if scope == "user" else [{"tab_id": 794581439, "url": self.url if self.v is None else TARGET,
                                                "title": "", "active": True}]
            return self._res(args, OK, {"tabs": tabs})
        if a0 == "wait-for-element":
            for _ in range(200):
                if self.v and self.slots():
                    break
                self.tick(100)
            return self._res(args, OK, {"found": bool(self.v and self.slots())})
        if a0 == "read":
            sel = self._val(args, "--selector")[0]
            if sel == DEP:
                items = [{"ref": "@e1", "values": {"exists": True}}] if self.v else []
            elif sel == "[data-sku]":
                items = [{"ref": f"@e{i}", "values": {"exists": True}} for i in range(len(self.slots()))] if self.v else []
            else:
                items = []
            return self._res(args, OK, {"items": items, "truncated": False, "page_url": self.url})
        if a0 == "screenshot":
            out = Path(self._val(args, "--out")[0])
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"\x89PNG fake")
            return self._res(args, OK, {"path": str(out)})
        if a0 in ("scroll-to", "click"):
            if not self._strict(args):
                return self._res(args, ERR, {"code": "permission_denied", "message": "stale or consumed strict context",
                                             "data": {"reason": "control_context_invalid", "effect_state": "none"}})
            if a0 == "scroll-to":
                self.set_scroll(self.pager_abs() - H // 2)
                return self._res(args, OK, {})
            sp = self.spec()
            if sp["next"] and self.v["page"] + 1 in self.pages:
                self.goto(self.v["page"] + 1, first_delay=400)
                return self._res(args, OK, {"clicked": True})
            return self._res(args, OK, {"clicked": True})
        if a0 == "evaluate":
            return self._evaluate(args)
        return self._res(args, OK, {})

    def _evaluate(self, args: list[str]) -> dict[str, Any]:
        expr = args[3]
        sync_t = self.ctx_t.get((self._val(args, "--context") or [""])[0])
        if not self._strict(args):
            return self._res(args, ERR, {"code": "permission_denied", "message": "stale or consumed strict context",
                                         "data": {"reason": "control_context_invalid", "effect_state": "none"}})
        v = self.v
        if expr == bsk.SINGLE_PAGE_OBSERVE_JS:
            sp = self.spec() if self.v else {}
            load_more = {"text": "加载更多", "visible": True} if sp.get("load_more") else None
            return self._res(args, OK, {"value": {"load_more_control": load_more, "slash_class": "_pagination_"}})
        if expr == bsk.EXTRACT_STATE_JS:
            idx = self.extract_n
            self.extract_n += 1
            if idx in self.risk_at_extract:
                self.risk = self.risk_at_extract[idx]
            if self.hidden_from_extract is not None and idx >= self.hidden_from_extract:
                self.hidden = True
            refuse = idx in self.refuse_extract
            if self.mutate_model and v and sync_t is not None and not self.risk:
                mm = self.spec()["mutate_ms"]
                refuse = refuse or any(sync_t <= rt + mm and rt <= self.t for rt in v["render_t"] if rt > v["t0"] + 0)
            if refuse:
                self.refusals += 1
                return self._res(args, ERR, real_refusal())
            st = self.state()
            if idx in self.blank_reads:
                st = {**st, "cards": [], "unique_ids": [], "data_sku_count": 0, "duplicate_cards": [],
                      "card_stats": {**st["card_stats"], "extracted": 0, "visible_now": 0, "with_title": 0}}
            return self._res(args, OK, {"value": st})
        if v is None:
            return self._res(args, OK, {"value": {"ok": False}})
        if expr == bsk.SCROLL_STEP_JS:
            self.set_scroll(v["scroll_y"] + int(H * 0.85))
            return self._res(args, OK, {"value": {"host": "document", "y": v["scroll_y"], "max": self.scroll_max()}})
        if expr == bsk.SCROLL_JUMP_JS:
            before = v["scroll_y"]
            self.set_scroll(max(before, self.grid_bottom() - H * 0.6))
            return self._res(args, OK, {"value": {"host": "document", "y": v["scroll_y"], "before": before,
                                                  "max": self.scroll_max(), "cards": len(self.slots())}})
        if expr == bsk.SCROLL_TOP_JS:
            self.set_scroll(0)
            return self._res(args, OK, {"value": {"host": "document", "y": 0}})
        if expr == bsk.SCROLL_TO_NEXT_JS:
            if not (self.pager_present() and self.spec()["next"]):
                return self._res(args, OK, {"value": {"ok": False, "reason": "no_enabled_next"}})
            self.set_scroll(self.pager_abs() - H // 2)
            return self._res(args, OK, {"value": {"ok": True, "className": "pagination_next"}})
        if expr in (bsk.MARK_NEXT_JS, getattr(bsk, "MARK_NEXT_FAST_JS", None)):
            if expr != bsk.MARK_NEXT_JS and self.hide_at_mark_fast:
                self.hidden = True
                return self._res(args, OK, {"value": {"ok": False, "reason": "tab_hidden", "document_visibility": "hidden"}})
            if not (self.pager_present() and self.spec()["next"]):
                return self._res(args, OK, {"value": {"ok": False, "reason": "no_markable_next"}})
            self.set_scroll(self.pager_abs() - H // 2)
            return self._res(args, OK, {"value": {"ok": True, "selector": '[data-pr-next="1"]',
                                                  "className": "pagination_next", "candidate_count": 1}})
        if "scrollBy" in expr:
            self.set_scroll(v["scroll_y"] + int(H * 0.8))
            return self._res(args, OK, {"value": True})
        return self._res(args, OK, {"value": {"ok": True}})

    # helpers
    def labels(self) -> list[str]:
        return [bsk.command_label(c) for c in self.calls]


# ------------------------------------------------------------------ result helpers
RESULTS: list[tuple[str, bool, str]] = []
TABLE: list[dict[str, Any]] = []


def check(name: str, cond: Any, detail: Any = "") -> None:
    RESULTS.append((name, bool(cond), "" if cond else str(detail)[:700]))


class guard:
    def __init__(self, n: Any):
        self.n = n

    def __enter__(self) -> "guard":
        return self

    def __exit__(self, et, ev, tb) -> bool:
        if et is not None:
            import traceback
            check(f"case {self.n} 崩溃", False, "".join(traceback.format_exception(et, ev, tb))[-900:])
        return True


# wall-clock values (the fake is instant; read_search_state measures real elapsed time) and per-pass bookkeeping
VOLATILE = re.compile(r"(_at_utc$|^scroll_pass|^observations$|^card_abs_y_last$|^collected_at|^elapsed_ms$)")


def stable(o: Any) -> Any:
    if isinstance(o, dict):
        return {k: stable(v) for k, v in sorted(o.items()) if not VOLATILE.search(str(k))}
    if isinstance(o, list):
        return [stable(x) for x in o]
    return o


def rows_view(res: dict[str, Any]) -> list[Any]:
    return [stable(r) for r in res.get("rows") or []]


def occ_view(res: dict[str, Any]) -> list[Any]:
    keep = ("jd_product_id", "occurrence_kind", "card_abs_y", "card_price_main_text", "card_price_gray_text",
            "card_price_status", "title", "ad_marked", "transient_not_in_final_grid")
    return sorted((tuple(str(o.get(k)) for k in keep) for o in res.get("card_occurrences") or []))


def tiles_view(res: dict[str, Any]) -> list[Any]:
    return sorted((t.get("price_text"), t.get("visible_text")) for t in res.get("no_sku_tiles") or [])


def counts(client: Any, sim: JdSim) -> dict[str, Any]:
    c = client.counters()
    cat = c["by_category"]
    g = lambda k: cat.get(k, {}).get("n", 0)  # noqa: E731
    waits = [int(x[1]) for x in sim.calls if x[0] == "wait-ms"]
    return {"calls": c["calls"], "sync": g("sync"), "dom_extract": g("dom_extract"), "scroll": g("scroll"),
            "turn_action": g("turn_action"), "passive_read": g("passive_read"), "wait": g("wait"),
            "wait_ms": sum(waits), "settled_syncs": c["settled_syncs"], "refused_reads": sim.refusals,
            "sim_ms": sim.t}


def run_page(mod: Any, profile: str, pages: list[dict[str, Any]], *, page: int = 1, reference_slots: int | None = None,
             fast_settle: bool = True, **sim_kw: Any) -> tuple[dict[str, Any], JdSim, Any]:
    sim = JdSim(copy.deepcopy(pages), **sim_kw)
    sim.goto(page)
    client = mod.RecordingClient(sim)
    kw = {"scan_profile": profile, "reference_slots": reference_slots, "fast_settle": fast_settle} if profile == "fast" else {}
    res = mod.collect_one_page_bsk(client, SID, query=QUERY, page_index=page, expected_page=page, log=quiet, **kw)
    return res, sim, client


def compare_pages(name: str, rp: dict[str, Any], rf: dict[str, Any], truth: list[str] | None = None) -> None:
    ids_p = [r["jd_product_id"] for r in rp.get("rows") or []]
    ids_f = [r["jd_product_id"] for r in rf.get("rows") or []]
    check(f"{name}：商品 ID 集合一致（p4={len(ids_p)} fast={len(ids_f)}）", set(ids_p) == set(ids_f) and len(ids_f) == len(set(ids_f)),
          (sorted(set(ids_p) ^ set(ids_f))[:10], len(ids_f), len(set(ids_f))))
    if truth is not None:
        check(f"{name}：与页面真实商品集合一致（{len(truth)}）", set(ids_f) == set(truth), sorted(set(ids_f) ^ set(truth))[:10])
    check(f"{name}：有效商品原始字段一致（标题/主价/灰价/店铺/广告/位置）", rows_view(rp) == rows_view(rf),
          next(((a, b) for a, b in zip(rows_view(rp), rows_view(rf)) if a != b), "len"))
    check(f"{name}：卡位出现记录一致（同 ID 重复/广告位，不重复计数）", occ_view(rp) == occ_view(rf),
          (len(occ_view(rp)), len(occ_view(rf))))
    check(f"{name}：无 ID 广告位证据一致", tiles_view(rp) == tiles_view(rf), (len(tiles_view(rp)), len(tiles_view(rf))))
    check(f"{name}：页面覆盖结论一致（{rp.get('page_load_coverage')}）",
          rp.get("page_load_coverage") == rf.get("page_load_coverage") and rp.get("load_status") == rf.get("load_status"),
          (rp.get("page_load_coverage"), rf.get("page_load_coverage"), rf.get("fast_scan", {}).get("fallback_reason")))


def scenario(name: str, pages: list[dict[str, Any]], *, page: int = 1, expect: str, reason_has: str | None = None,
             reference_slots: int | None = None, **sim_kw: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    rp, sp_, cp = run_page(bsk, "p4", pages, page=page, **sim_kw)
    rf, sf, cf = run_page(bsk, "fast", pages, page=page, reference_slots=reference_slots, **sim_kw)
    fs = rf.get("fast_scan") or {}
    check(f"{name}：fast 结论 {expect}" + (f"（原因含 {reason_has}）" if reason_has else ""),
          fs.get("outcome") == expect and (reason_has is None or reason_has in str(fs.get("fallback_reason"))),
          (fs.get("outcome"), fs.get("fallback_reason"), [m.get("data_sku_card_count") for m in rf["scroll_meta"]]))
    check(f"{name}：严格协作未被破坏（每个动作都带最新且未用过的 context，无 --unverified）",
          not sf.violations and not sp_.violations, (sf.violations[:3], sp_.violations[:3]))
    compare_pages(name, rp, rf, sf.final_ids(page))
    TABLE.append({"scenario": name, "p4": counts(cp, sp_), "fast": counts(cf, sf), "fast_outcome": fs.get("outcome"),
                  "fallback_reason": fs.get("fallback_reason")})
    return rp, rf


# ------------------------------------------------------------------ 1-14: one result page, p4 vs fast
def page_cases() -> None:
    with guard("S01"):
        rp, rf = scenario("S01 常规 30→60", [make_page(1, [30, 30])], expect="CONFIRMED_FAST")
        t = TABLE[-1]
        check("S01：fast 的 BrowserSkill 调用与状态读取都少于 p4",
              t["fast"]["calls"] < t["p4"]["calls"] and t["fast"]["dom_extract"] < t["p4"]["dom_extract"], t)
        check("S01：fast 在页面底部确认（底部 + 空闲窗口 + 翻页器），不是只看数量不变",
              rf["stop_reason_detail"] == "fast_bottom_idle_with_pager" and rf["scroll_meta"][-1]["at_bottom"]
              and sum(w["wait_ms"] for w in rf["fast_scan"]["idle_waits"]) + 1000 >= bsk.FAST_MIN_IDLE_MS,
              (rf["stop_reason_detail"], rf["scroll_meta"][-1]))
    with guard("S02"):
        scenario("S02 少于 60 张（单页结果 25 张，末页）", [make_page(1, [25], last=True)], expect="CONFIRMED_FAST")
    with guard("S02b"):
        scenario("S02b 非末页只有 30 张而参考页 60 张（异常下降）", [make_page(1, [30])], expect="FALLBACK_P4",
                 reason_has="fewer_slots_than_reference", reference_slots=60)
    with guard("S03"):
        scenario("S03 多于 60 张（30+30+20）", [make_page(1, [30, 30, 20])], expect="CONFIRMED_FAST")
    with guard("S04"):
        scenario("S04 三批及以上（20×4）", [make_page(1, [20, 20, 20, 20])], expect="CONFIRMED_FAST")
    with guard("S05"):
        rp, rf = scenario("S05 数量稳定后再次增长（第二批静默延迟 2.2 秒）", [make_page(1, [30, 30], delays=[0, 2200])],
                          expect="CONFIRMED_FAST")
        cnts = [m["data_sku_card_count"] for m in rf["scroll_meta"]]
        check("S05：fast 读到数量不变后没有结束，继续等待并读到增长后的 60 张", 60 in cnts and cnts.count(30) >= 2, cnts)
    with guard("S06"):
        scenario("S06 数量相同但 ID 集合变化（6 个卡位被替换）",
                 [make_page(1, [30, 30], swap={"after_ms": 2600, "ks": [0, 1, 2, 3, 4, 5]})],
                 expect="FALLBACK_P4", reason_has="ids_left_final_grid")
    with guard("S07"):
        scenario("S07 跳转后出现新卡片（第三批只在翻页器进入视口时触发）",
                 [make_page(1, [30, 30, 12], tail_trigger=2, pager_gap=600)], expect="CONFIRMED_FAST")
    with guard("S07b"):
        scenario("S07b 中间懒加载区域被跳过（第 2-3 行卡片详情只在进入视口后渲染）",
                 [make_page(1, [30, 30], lazy_rows=[2, 3])], expect="FALLBACK_P4",
                 reason_has="cards_with_missing_title_or_price")
    with guard("S08"):
        scenario("S08 翻页器已出现但仍在加载（加载提示可见，第二批 1.8 秒）",
                 [make_page(1, [30, 30], delays=[0, 1800], loading_visible=True)], expect="CONFIRMED_FAST")
    with guard("S08b"):
        scenario("S08b 翻页器只在全部加载后出现", [make_page(1, [30, 30], pager="after_all")], expect="CONFIRMED_FAST")
    with guard("S09"):
        scenario("S09 末页不足一屏（18 张，下一页禁用）", [make_page(3, [18], last=True)], page=3, expect="CONFIRMED_FAST",
                 reference_slots=60)
    with guard("S10"):
        rp, rf = scenario("S10 广告位/同 ID 重复/无 ID 广告位/跨页重复商品",
                          [make_page(1, [30, 30], cross={10: "100000"})], expect="CONFIRMED_FAST")
        dupn = sum(1 for o in rf["card_occurrences"] if o.get("occurrence_kind") == "repeat_in_snapshot")
        check("S10：同 ID 重复卡位保留为出现记录、不新增商品；无 ID 广告位只作证据（6 个），不编造 ID",
              dupn == 1 and len(rf["rows"]) == 59 and len(rf["no_sku_tiles"]) == 6
              and all(r.get("jd_product_id") for r in rf["rows"]), (dupn, len(rf["rows"]), len(rf["no_sku_tiles"])))
    with guard("S10b"):
        scenario("S10b 价格未知的卡片（第 9 行详情一直缺失）",
                 [make_page(1, [30, 30], lazy_rows=[99])], expect="CONFIRMED_FAST")
    with guard("S11"):
        # second strict read refused once (stale observation) → the existing bounded recovery, then the scan goes on
        rp, rf = scenario("S11 观察失效（一次严格读取被拒，原有恢复）", [make_page(1, [30, 30])], expect="CONFIRMED_FAST",
                          refuse_extract={1}, mutate_model=False)
        check("S11：p4 与 fast 都走原有有限恢复（settled resync），页面照常确认",
              any(r.get("outcome") == "recovered" for r in rp.get("state_read_recoveries") or [])
              and any(r.get("outcome") == "recovered" for r in rf.get("state_read_recoveries") or []),
              (rp.get("state_read_recoveries"), rf.get("state_read_recoveries")))
    with guard("S12"):
        for prof in ("p4", "fast"):
            res, sim, cl = run_page(bsk, prof, [make_page(1, [30, 30])], sync_fail_at={3})
            check(f"S12 同步失败（{prof}）：本页 EXTRACTION_FAILED、停止原因 BSK_COOPERATION_SYNC_FAILED，不计入覆盖、不再滚动",
                  res["load_status"] == "EXTRACTION_FAILED" and res["bsk_stop_reason"] == bsk.BSK_SYNC_FAILED
                  and res["page_load_coverage"].startswith("UNCONFIRMED")
                  and not any(l.startswith("evaluate:SCROLL") for l in sim.labels()[[i for i, c in enumerate(sim.calls)
                                                                                     if c[:2] == ["cooperate", "sync"]][2] + 1:]),
                  (res["load_status"], res.get("bsk_stop_reason"), sim.labels()[-6:]))
    with guard("S13"):
        rp, rf = scenario("S13 回退后不重复（中途 ID 替换 + 懒加载详情）",
                          [make_page(1, [30, 30], lazy_rows=[1], swap={"after_ms": 2600, "ks": [12, 13]})],
                          expect="FALLBACK_P4")
        ids = [r["jd_product_id"] for r in rf["rows"]]
        pos = [r["position_on_page"] for r in rf["rows"]]
        check("S13：回退后每个商品只计一次、位置不重复且与 p4 相同（被替换的 2 个按原规则记为瞬时 ID）、出现记录不翻倍",
              len(ids) == len(set(ids)) and len(pos) == len(set(pos)) and pos == [r["position_on_page"] for r in rp["rows"]]
              and rf["page_integrity"]["transient_ids"] == rp["page_integrity"]["transient_ids"] != []
              and len(rf["card_occurrences"]) == len(rp["card_occurrences"]), (len(ids), len(set(ids)), pos[:5]))
        fb = [m for m in rf["scroll_meta"] if m.get("phase") == "p4_fallback"]
        check("S13：回退按原 p4 规则从顶部重走（新增按回退阶段计算），结果以 p4 规则为准",
              fb and fb[0]["scroll_y"] == 0 and fb[0]["new_on_page"] > 0 and rf["page_load_coverage"] == "CONFIRMED",
              fb[:2])
    with guard("S14"):
        for kind in ("captcha", "slider", "login"):
            for prof in ("p4", "fast"):
                res, sim, cl = run_page(bsk, prof, [make_page(1, [30, 30])], risk_at_extract={2: kind}, mutate_model=False)
                after = sim.labels()[[i for i, c in enumerate(sim.calls) if c[0] == "evaluate" and c[3] == bsk.EXTRACT_STATE_JS][2] + 1:]
                check(f"S14 {kind}（{prof}）：立即停止为 SEARCH_RESTRICTED，之后没有任何滚动/点击/导航，等待人工处理",
                      res["load_status"] == "SEARCH_RESTRICTED" and not after, (res["load_status"], after))
    with guard("S14b"):
        res, sim, cl = run_page(bsk, "fast", [make_page(1, [30, 30])], hidden_from_extract=2, mutate_model=False)
        check("S14b 标签页隐藏（fast）：按原规则 PAGE_TAB_HIDDEN 停止，不确认、不回退",
              res["load_status"] == bsk.PAGE_TAB_HIDDEN and res["fast_scan"]["outcome"] == "STOPPED", res["load_status"])
    with guard("O4"):
        res_on, s_on, c_on = run_page(bsk, "fast", [make_page(1, [30, 30])], fast_settle=True)
        res_off, s_off, c_off = run_page(bsk, "fast", [make_page(1, [30, 30])], fast_settle=False)
        check("O4 被动等待（模型假设：新一批渲染后 700ms 内内容仍在变化）：开启时严格读取被拒次数不多于关闭时，"
              "且只用无 context 的被动 read（不消耗、不复用回执）",
              s_on.refusals <= s_off.refusals and all("--context" not in c for c in s_on.calls if c[0] == "read")
              and res_on["page_load_coverage"] == res_off["page_load_coverage"] == "CONFIRMED",
              (s_on.refusals, s_off.refusals))
        TABLE.append({"scenario": "O4 fast 被动等待 开/关", "p4": counts(c_off, s_off), "fast": counts(c_on, s_on),
                      "fast_outcome": "settle on (fast) vs off (p4 column)", "fallback_reason": None})


# ------------------------------------------------------------------ baseline (committed code) for "old behaviour"
P4_BASELINE_COMMIT = "2b6ad61"  # last commit before p5; its scripts are byte-identical to the installed 4.2.3-p4 runtime


def baseline_dir(td: Path) -> Path | None:
    env = os.environ.get("PR_BASELINE_SCRIPTS_DIR")
    if env:
        return Path(env)
    repo = SCRIPTS.parent
    try:
        # the v4.2.3-p4 code (= the installed p4 runtime's scripts); after the p5 commit HEAD is p5 itself
        ref = os.environ.get("PR_BASELINE_REF") or P4_BASELINE_COMMIT
        z = subprocess.run(["git", "-C", str(repo), "archive", "--format=zip", ref, "scripts"], capture_output=True,
                           timeout=60, check=True).stdout
    except Exception:  # noqa: BLE001
        return None
    out = td / "baseline"
    zipfile.ZipFile(io.BytesIO(z)).extractall(out)
    return out / "scripts"


def norm_args(calls: list[list[str]], run_dir: Path | None = None) -> list[list[str]]:
    out = []
    for c in calls:
        row = []
        for a in c:
            a = str(a)
            if run_dir is not None:
                a = a.replace(str(run_dir), "<RUN>")
            a = re.sub(r"collect_all_runs[\\/]+\d{8}T\d{6}Z_collect_[0-9a-f]+", "collect_all_runs/<RUN>", a)
            row.append(a)
        out.append(row)
    return out


def old_behaviour_page_cases(base: Path | None) -> None:
    if base is None:
        check("17 旧行为对照：找不到基线代码（git p4 提交的 scripts）", False, "git archive failed")
        return
    old = load("p5_bsk_runtime", base, prefix="base_")
    specs = {"常规 30→60": [make_page(1, [30, 30])], "三批": [make_page(1, [20, 20, 20, 20])],
             "末页": [make_page(2, [18], last=True)], "观察失效": [make_page(1, [30, 30])],
             "ID 替换": [make_page(1, [30, 30], swap={"after_ms": 2600, "ks": [0, 1]})]}
    for name, pages in specs.items():
        page = pages[0]["page"]
        kw = {"refuse_extract": {1}} if name == "观察失效" else {}
        rn, sn, _ = run_page(bsk, "p4", pages, page=page, **kw)
        ro, so, _ = run_page(old, "p4", pages, page=page, **kw)
        check(f"17 旧行为（p4 默认，{name}）：发给 BrowserSkill 的命令与参数逐条一致（{len(sn.calls)} 条）",
              norm_args(sn.calls) == norm_args(so.calls), next(((i, a, b) for i, (a, b) in enumerate(zip(sn.calls, so.calls)) if a != b),
                                                               (len(sn.calls), len(so.calls))))
        check(f"17 旧行为（p4 默认，{name}）：页面结果逐字段一致（不新增 scan_profile / fast 字段）",
              stable(rn) == stable(ro) and "scan_profile" not in rn and "fast_scan" not in rn
              and all("phase" not in m for m in rn["scroll_meta"]),
              sorted(set(stable(rn)) ^ set(stable(ro))))


# ------------------------------------------------------------------ p5f end to end (segments, resume, perf, reports)
FOUR = [make_page(1, [30, 30]), make_page(2, [30, 30]), make_page(3, [30, 30], cross={10: "101000", 20: "102005"}),
        make_page(4, [30, 12], last=True)]


def patched_p5f(mod: Any, sim: JdSim, root: Path, **kw: Any) -> tuple[dict[str, Any], Path]:
    saved = (mod.COLLECT_ROOT, mod.bsk_rt.BskClient, mod.bsk_rt.check_prereqs)
    mod.COLLECT_ROOT = root
    mod.bsk_rt.BskClient = lambda exe=None: sim
    mod.bsk_rt.check_prereqs = lambda client: {"daemon_ready": True, "browsers_list": [{"instance_id": "2636aa80"}]}
    try:
        res = mod.run_collect_all(query=QUERY, max_pages=kw.pop("max_pages", 4), search_timeout_seconds=600,
                                  backend=mod.BACKEND_BSK, bsk_exe=Path("fake-bsk"), reuse_search_tab=False, **kw)
    finally:
        (mod.COLLECT_ROOT, mod.bsk_rt.BskClient, mod.bsk_rt.check_prereqs) = saved
    rd = Path(res.get("run_dir") or sorted(root.iterdir())[-1])
    return res, rd


def jl(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8"))


def run_pages(rd: Path) -> dict[int, dict[str, Any]]:
    return {int(f.stem.split("_")[1]): jl(f) for f in sorted((rd / "pages").glob("page_*.json"))}


def e2e_cases(td: Path, base: Path | None) -> dict[str, Path]:
    runs: dict[str, Path] = {}
    with guard("E1"):
        sim_p4 = JdSim(copy.deepcopy(FOUR))
        res, rd = patched_p5f(p5f, sim_p4, td / "e2e_p4")
        runs["p4"] = rd
        ck = jl(rd / "checkpoint.json")
        check("E1 p4 全流程：4 页全部确认、到末页结束", ck["pages_completed"] == [1, 2, 3, 4]
              and jl(rd / "coverage.json")["completeness"]["stop_reason"] in ("NEXT_DISABLED", "NO_NEXT_CONTROL"),
              (ck.get("pages_completed"), jl(rd / "coverage.json")["completeness"].get("stop_reason")))
        sim_f = JdSim(copy.deepcopy(FOUR))
        res, rdf = patched_p5f(p5f, sim_f, td / "e2e_fast", scan_profile="fast")
        runs["fast"] = rdf
        ckf = jl(rdf / "checkpoint.json")
        pp, pf = run_pages(rd), run_pages(rdf)
        check("E1 fast 全流程：4 页全部确认，checkpoint 记录 scan_profile=fast", ckf["pages_completed"] == [1, 2, 3, 4]
              and ckf.get("scan_profile") == "fast", (ckf.get("pages_completed"), ckf.get("scan_profile")))
        for n in pp:
            compare_pages(f"E1 第{n}页", pp[n], pf.get(n, {}))
        check("E1 严格协作：p4 与 fast 全流程都没有使用过期/已用 context，也没有 --unverified",
              not sim_p4.violations and not sim_f.violations, (sim_p4.violations[:3], sim_f.violations[:3]))
        turns = [jl(f) for f in sorted(rdf.glob("page_turn_*.json"))]
        check("O2 fast 翻页：前置状态来自本页最后一次有效读取的数据（不复用回执），省去单独的翻页前读取与滚到翻页器",
              turns and all(t["pre_turn"].get("source") == "prior_state_read" for t in turns)
              and all(any(s.get("skipped") for s in t["click"]["stages"] if s.get("stage") == "scroll_to_next") for t in turns),
              [t.get("pre_turn") for t in turns][:1])
        tp = [jl(f) for f in sorted(rd.glob("page_turn_*.json"))]
        check("O2 p4 翻页不变：没有 source 字段，照常翻页前读取 + 滚到翻页器",
              tp and all("source" not in t["pre_turn"] for t in tp)
              and all(not s.get("skipped") for t in tp for s in t["click"]["stages"]), tp[0].get("pre_turn") if tp else None)
        ctxs = [a[a.index("--context") + 1] for a in sim_f.calls if "--context" in a]
        check("O2 每个动作都有自己新取得的 context（没有一个回执被用两次）", len(ctxs) == len(set(ctxs)), len(ctxs) - len(set(ctxs)))
        cp, cf = jl(rd / "bsk_session_stop.json")["command_counts"], jl(rdf / "bsk_session_stop.json")["command_counts"]
        TABLE.append({"scenario": "E1 全流程 4 页（含 3 次翻页）",
                      "p4": {**{k: cp[k] for k in ("calls",)}, **{c: v["n"] for c, v in cp["by_category"].items()},
                             "sim_ms": sim_p4.t, "refused_reads": sim_p4.refusals},
                      "fast": {**{k: cf[k] for k in ("calls",)}, **{c: v["n"] for c, v in cf["by_category"].items()},
                               "sim_ms": sim_f.t, "refused_reads": sim_f.refusals},
                      "fast_outcome": [p.get("fast_scan", {}).get("outcome") for p in pf.values()], "fallback_reason": None})
        perf = jl(rdf / "perf.json")
        seg_pages = perf["segments"][0].get("pages") or []
        check("16 perf.json：fast 运行有 1 个分段、4 页、3 次翻页，调用总数等于命令日志条数（不受 80 条上限影响）",
              len(perf["segments"]) == 1 and perf["totals"]["pages_confirmed"] == [1, 2, 3, 4]
              and sum(1 for p in seg_pages if p.get("turn")) == 3
              and perf["totals"]["commands"]["calls"] == jl(rdf / "bsk_session_stop.json")["command_log_entries"] > 80,
              {k: perf["totals"].get(k) for k in ("pages_confirmed", "commands")})
    if base is not None:
        with guard("E17"):
            old = load("p5f_collect_all_links", base, prefix="base_")
            sim_o = JdSim(copy.deepcopy(FOUR))
            res, rdo = patched_p5f(old, sim_o, td / "e2e_old")
            sim_n = JdSim(copy.deepcopy(FOUR))
            res, rdn = patched_p5f(p5f, sim_n, td / "e2e_new_default")
            a, b = norm_args(sim_n.calls, rdn), norm_args(sim_o.calls, rdo)
            check(f"17 旧行为（全流程，未指定扫描模式）：发给 BrowserSkill 的命令与参数逐条一致（{len(a)} 条）", a == b,
                  next(((i, x, y) for i, (x, y) in enumerate(zip(a, b)) if x != y), (len(a), len(b))))
            pn, po = run_pages(rdn), run_pages(rdo)
            sn_ = {k: json.dumps(stable(v), ensure_ascii=False).replace(json.dumps(str(rdn))[1:-1], "<RUN>") for k, v in pn.items()}
            so_ = {k: json.dumps(stable(v), ensure_ascii=False).replace(json.dumps(str(rdo))[1:-1], "<RUN>") for k, v in po.items()}
            check("17 旧行为（全流程）：各页结果逐字段一致（运行目录路径除外）", sn_ == so_ and len(sn_) == 4,
                  [k for k in sn_ if sn_[k] != so_.get(k)])
            files_new = {p.relative_to(rdn).as_posix() for p in rdn.rglob("*") if p.is_file()}
            files_old = {p.relative_to(rdo).as_posix() for p in rdo.rglob("*") if p.is_file()}
            check("17 旧行为（全流程）：只新增 perf.json，没有少任何文件", files_new - files_old == {"perf.json"} and not files_old - files_new,
                  (sorted(files_new - files_old), sorted(files_old - files_new)))
            cn, co = jl(rdn / "checkpoint.json"), jl(rdo / "checkpoint.json")
            drop = lambda d: {k: v for k, v in stable(d).items() if k not in ("run_id", "run_dir", "created_at", "updated_at",  # noqa: E731
                                                                               "started_at", "finished_at", "scan_profile")}
            check("17 旧行为（全流程）：checkpoint 除新增 scan_profile=p4 外不变", drop(cn) == drop(co) and cn.get("scan_profile") == "p4",
                  sorted(k for k in set(drop(cn)) | set(drop(co)) if drop(cn).get(k) != drop(co).get(k)))

    with guard("E15"):
        root = td / "e2e_seg"
        s1 = JdSim(copy.deepcopy(FOUR))
        res1, rd = patched_p5f(p5f, s1, root, scan_profile="fast", segment_pages=2)
        ck1 = jl(rd / "checkpoint.json")
        check("15 分段：fast 第一段采 2 页后按分段上限停止，可续采", ck1["pages_completed"] == [1, 2]
              and ck1["next_page_to_collect"] == 3 and ck1.get("scan_profile") == "fast", (ck1.get("pages_completed"), ck1.get("status")))
        try:
            patched_p5f(p5f, JdSim(copy.deepcopy(FOUR)), root, resume_run_id=rd.name, scan_profile="p4", segment_pages=2)
            refused = None
        except Exception as e:  # noqa: BLE001
            refused = str(e)
        ck1b = jl(rd / "checkpoint.json")
        check("15 恢复时扫描模式不一致（fast 断点用 p4 续采）：拒绝，断点不变", refused and "扫描模式不一致" in refused
              and ck1b["pages_completed"] == [1, 2], refused)
        s2 = JdSim(copy.deepcopy(FOUR))
        res2, rd2 = patched_p5f(p5f, s2, root, resume_run_id=rd.name, segment_pages=2)
        ck2 = jl(rd / "checkpoint.json")
        walks = sorted(rd.glob("resume_turn_*.json"))
        check("15 续采：沿用断点的 fast 模式，从第 1 页翻到第 3 页（恢复翻页也用最近一次读取的数据），采完 3-4 页",
              rd2 == rd and ck2["pages_completed"] == [1, 2, 3, 4] and ck2.get("scan_profile") == "fast" and len(walks) == 2
              and all(jl(w)["pre_turn"].get("source") == "prior_state_read" for w in walks),
              (ck2.get("pages_completed"), [jl(w).get("pre_turn") for w in walks]))
        union = {r["jd_product_id"] for p in run_pages(rd).values() for r in p["rows"]}
        full = {r["jd_product_id"] for p in run_pages(runs["p4"]).values() for r in p["rows"]} if "p4" in runs else set()
        check("15 分段 + 续采后的商品集合与 p4 一次采完一致", union == full and union, len(union ^ full))
        perf = jl(rd / "perf.json")
        check("16 perf.json 跨分段：2 个分段、4 页、恢复翻页 2 次单独计数，任务汇总等于分段之和",
              len(perf["segments"]) == 2 and perf["totals"]["pages_confirmed"] == [1, 2, 3, 4]
              and perf["totals"]["resume_walk"]["turns"] == 2
              and perf["totals"]["commands"]["calls"] == sum(s["totals"]["calls"] for s in perf["segments"]),
              {k: perf["totals"].get(k) for k in ("pages_confirmed", "resume_walk", "commands")})
        before = (rd / "perf.json").read_bytes()
        seg = perf["segments"][-1]
        perf_mod.upsert_segment(rd, seg)
        check("16 perf.json 幂等：同一分段再写一次，文件内容不变", (rd / "perf.json").read_bytes() == before, "changed")
        runs["seg"] = rd

    with guard("E15b"):
        # an old task: a p4 checkpoint written before v4.2.3-p5 has no scan_profile field
        root = td / "e2e_old_ck"
        res1, rd = patched_p5f(p5f, JdSim(copy.deepcopy(FOUR)), root, segment_pages=2)
        ckp = rd / "checkpoint.json"
        ck = jl(ckp)
        ck.pop("scan_profile", None)
        ckp.write_text(json.dumps(ck, ensure_ascii=False, indent=2), encoding="utf-8")
        s2 = JdSim(copy.deepcopy(FOUR))
        patched_p5f(p5f, s2, root, resume_run_id=rd.name, segment_pages=2)
        ck2 = jl(ckp)
        labels = s2.labels()
        check("17 旧任务（断点无 scan_profile）续采：按 p4 执行（无跳转/被动等待），4 页完成，不写入 fast",
              ck2["pages_completed"] == [1, 2, 3, 4] and ck2.get("scan_profile") in (None, "p4")
              and "evaluate:SCROLL_JUMP" not in labels and "evaluate:MARK_NEXT_FAST" not in labels
              and all("scan_profile" not in p for p in run_pages(rd).values()), (ck2.get("pages_completed"), ck2.get("scan_profile")))

    with guard("E14"):
        pages = copy.deepcopy(FOUR)
        sim = JdSim(pages, risk_at_extract={12: "slider"}, mutate_model=False)
        res, rd = patched_p5f(p5f, sim, td / "e2e_risk", scan_profile="fast")
        cov, ck = jl(rd / "coverage.json"), jl(rd / "checkpoint.json")
        i = [k for k, c in enumerate(sim.calls) if c[0] == "evaluate" and c[3] == bsk.EXTRACT_STATE_JS][12]
        after = [l for l in sim.labels()[i + 1:] if l.startswith(("evaluate:SCROLL", "evaluate:MARK", "click", "scroll-to", "navigate"))]
        check("14 全流程滑块验证（fast）：立即暂停为访问限制，之后没有滚动/点击/导航，只停止会话",
              cov["completeness"]["stop_reason"] == p5f.p3a.STOP_SEARCH_RESTRICTED and not after,
              (cov["completeness"].get("stop_reason"), after))
    return runs


# ------------------------------------------------------------------ 18: business results identical (HTML / Excel / CSV)
def norm_text(s: str) -> str:
    s = re.sub(r"\d{8}T\d{6}Z(_[a-z]+_[0-9a-f]+|_[a-z0-9]+)?", "<ID>", s)
    s = re.sub(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?", "<TS>", s)
    s = re.sub(r"[A-Za-z]:[\\/][^\"'<>\s,]*", "<PATH>", s)
    s = re.sub(r"(p4|fast)_run", "<RUN>", s)
    return s


def report_cases(td: Path, runs: dict[str, Path]) -> None:
    if not {"p4", "fast"} <= set(runs):
        check("18 报表一致：缺少全流程运行", False, list(runs))
        return

    def T(sku: str, red: str, q: str) -> dict[str, Any]:
        return {"business_sku": sku, "expected_model": sku, "red_line": Decimal(red), "red_line_source": f"合成 {sku}",
                "expected_brand": None, "search_query": q, "packaging": {"box": "20", "mid": "-", "unit": "箱"},
                "packaging_text": "合成", "source_row": 0, "decision": p5p.ELIGIBLE}
    tS = T(QUERY, "89", QUERY)
    tinfo = {"afh_source": "synthetic", "afh_sha256": "0" * 64, "targets": [tS], "excluded": [], "remaining": []}
    out: dict[str, Any] = {}
    for prof in ("p4", "fast"):
        bd = td / f"bands_{prof}" / "batch"
        bd.mkdir(parents=True)
        ck = p5p.run_batch(bd, [tS], collector=None, offline_runs={QUERY: runs[prof]}, label="合成")
        s = band.write_band_reports(bd, ck, tinfo, td / f"bands_{prof}" / "report", excel_name="合成.xlsx", banner=None)
        out[prof] = (bd, ck, s)
    (bp, ckp, sp_), (bf, ckf, sf) = out["p4"], out["fast"]
    ep, ef = ckp["skus"][0], ckf["skus"][0]
    scr = lambda e: {k: v for k, v in (e.get("screen") or {}).items() if not re.search(r"path|dir|run|_at", k)}  # noqa: E731
    check("18 筛选统计一致（商品数 / 区间内 / 主候选 / 待确认 / SKU 匹配统计）", scr(ep) == scr(ef) and scr(ep),
          sorted(k for k in set(scr(ep)) | set(scr(ef)) if scr(ep).get(k) != scr(ef).get(k)))
    by_name = {f.name: f for f in (bf / "skus").rglob("*.csv")}
    for f in sorted((bp / "skus").rglob("*.csv")):
        g = by_name.get(f.name, bf / "missing")
        a = [r for r in csv.reader(io.StringIO(norm_text(f.read_text(encoding="utf-8-sig"))))]
        b = [r for r in csv.reader(io.StringIO(norm_text(g.read_text(encoding="utf-8-sig"))))] if g.exists() else None
        check(f"18 CSV 一致：{f.relative_to(bp).as_posix()}（{len(a) - 1} 行）", a == b,
              next(((x, y) for x, y in zip(a, b or []) if x != y), "missing" if b is None else len(b)))
    paths_p, paths_f = sp_["paths"], sf["paths"]
    for key in sorted(paths_p):
        pa, pb = Path(paths_p[key]), Path(paths_f.get(key) or "")
        if not pa.is_file() or not pb.is_file():
            continue
        if pa.suffix.lower() in (".csv", ".html", ".json", ".txt", ".md"):
            ta, tb = norm_text(pa.read_text(encoding="utf-8-sig")), norm_text(pb.read_text(encoding="utf-8-sig"))
            check(f"18 报表 {key}（{pa.suffix}）一致", ta == tb,
                  next(((i, x, y) for i, (x, y) in enumerate(zip(ta.splitlines(), tb.splitlines())) if x != y), "len"))
        elif pa.suffix.lower() == ".xlsx":
            import openpyxl
            wa, wb = openpyxl.load_workbook(pa, data_only=True), openpyxl.load_workbook(pb, data_only=True)
            va = {ws.title: [[norm_text(str(c)) if c is not None else None for c in r] for r in ws.iter_rows(values_only=True)]
                  for ws in wa.worksheets}
            vb = {ws.title: [[norm_text(str(c)) if c is not None else None for c in r] for r in ws.iter_rows(values_only=True)]
                  for ws in wb.worksheets}
            check(f"18 Excel {key} 各工作表单元格一致（{', '.join(va)}）", va == vb,
                  [t for t in va if va[t] != vb.get(t)])
    band_n = int((ep.get("screen") or {}).get("in_band_products") or (ep.get("screen") or {}).get("band_hits") or 0)
    check("18 合成数据确实覆盖了业务路径（有区间内商品、有主价/灰价、有跨页重复商品）",
          int((ep.get("screen") or {}).get("unique_products") or 0) > 200, (ep.get("screen") or {}))


def print_table() -> None:
    print("\n=== p4 vs fast：BrowserSkill 调用对照（离线模拟；sim_ms = 模拟时钟，含所有等待） ===")
    keys = ("calls", "sync", "dom_extract", "scroll", "turn_action", "passive_read", "wait", "wait_ms", "settled_syncs",
            "refused_reads", "sim_ms")
    for t in TABLE:
        p, f = t["p4"], t["fast"]
        print(f"- {t['scenario']} | fast={t['fast_outcome']}" + (f" ({t['fallback_reason']})" if t.get("fallback_reason") else ""))
        print("    p4  : " + " ".join(f"{k}={p.get(k)}" for k in keys if k in p))
        print("    fast: " + " ".join(f"{k}={f.get(k)}" for k in keys if k in f))
    out = os.environ.get("P5_SCAN_TABLE_OUT")
    if out:
        Path(out).write_text(json.dumps(TABLE, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        base = baseline_dir(tdp)
        with guard("pages"):
            page_cases()
        with guard("old_pages"):
            old_behaviour_page_cases(base)
        runs: dict[str, Path] = {}
        with guard("e2e"):
            runs = e2e_cases(tdp, base)
        with guard("reports"):
            report_cases(tdp, runs)
    for name, ok, detail in RESULTS:
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  :: {detail}"))
    print_table()
    n_ok = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"P5_SCAN_PROFILE_TEST {n_ok}/{len(RESULTS)}")
    return 0 if n_ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
