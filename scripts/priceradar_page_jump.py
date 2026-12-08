"""v4.2.3-p5 P5-2: resume navigation through JD's visible pager input 「到第 [N] 页」 (EXPERIMENTAL, default off).

Why: a resumed run re-opens the search (page 1) and walks 「下一页」 to its breakpoint (p4: about 10 s and 20 BrowserSkill
calls per re-walked page), so a breakpoint beyond about page 20 cannot even be reached inside one segment
(SEGMENT_RESUME_TOO_DEEP). The pager's own page-number input reaches the breakpoint with one fill + one Enter.

Evidence (no guess): the real JD result page of the R3 read-only probe (2026-12-07, B913A1S page 4,
artifacts/r3_probe/20261207T112405Z/page.html) has
    <div class="_pagination_center_…"> … <div class="_pagination_item_… _active_…">4</div> …
      <div class="_pagination_next_…">下一页</div><div class="_pagination_total_…">共8页</div>
      <div class="_pagination_toPageNum_…"><span>到第</span><input type="text"><span>页</span></div>
and NO confirm button: the only way to submit is the Enter key inside that input (BrowserSkill `press Enter
--selector`). Whether JD reacts to Enter is NOT verified live yet — this is why the strategy is off by default and
falls back to the p4 walk when the page does not move. No URL parameter is guessed, no JD interface is called and no
page content is modified (the scripts here only read; the input is filled and submitted the way a person would).

State machine (one call of jump_to_page) — page-jump-v2:
    SETTLE-0  grid stability check before the first strict read (see SETTLE below)
    PRECHECK  ONE strict read = state + probe: risk / login / hidden tab / current page == from_page / grid present /
       │      search word (URL + search box) / sort mode / 共N页 / the pager input
       │      → ALREADY_AT_TARGET (current page is the target: nothing done)
       │      → STOP (word / sort changed, target > 共N页, target > safety cap)
       │      → FALLBACK_WALK (no / ambiguous / unusable input) — page verified unchanged
    SETTLE-1  stability check before the scroll (first read compared with the PRECHECK grid)
    FILL      scroll-to the input, a QUIET_MS wait + SETTLE-2 (the pager in view lazy-loads the rest of the grid:
              real 30 → 60 cards), then fill the input with N (each action with a fresh strict context)
    VERIFY    ONE strict read = probe + state right before Enter: the input holds exactly N, same word and sort,
              still from_page (same_page: every card seen so far is still there; the grid may only grow), no risk
    SUBMIT    press Enter in the input — at most ONCE, never re-sent (not even after a refused press)
    ARRIVAL   POST_SUBMIT_SETTLE_MS quiet wait; passive gate (products not on the before-grid present AND two equal
              id reads; nothing new within wait_s → one strict read decides); then the strict read-only wait:
              page label == N AND the grid holds cards NOT on the before-grid AND not loading
    CONFIRM   the probe again: page == N, same search word, same sort → ARRIVED
SETTLE: passive BrowserSkill `read` of the [data-sku] product ids (no script, no control context, consumes nothing) —
a WAIT only: ready when two consecutive reads return the same id list (count AND ids AND order); no fixed card count,
a lazy batch that has not been triggered yet is not waited for. Bounded by SETTLE_WINDOW_MS (10 s): still changing
→ STOP grid_unsettled. It never replaces the strict read / receipt that follows, and the strict read's loading hint is
still checked. Resyncs: ONE settled resync for initialization (sync refusals before the first valid strict read:
page load / lazy load) and ONE for the operation (everything after), separate, never borrowed or reset; a refusal
beyond its phase's budget → STOP (e.g. a ticking countdown, R3). An action whose outcome BrowserSkill reports as
unknown is never repeated: the page state is read first; only a verified arrival continues, everything else stops
(the run stays resumable). Verification / slider / login / risk page / control loss → STOP at once, without any other
path. A jump only navigates: it never marks a page as collected.
"""

from __future__ import annotations

import time
from typing import Any

PAGE_JUMP_RULES = "page-jump-v2"
NAV_WALK = "walk"          # p4: 「下一页」 from page 1 to the breakpoint (default)
NAV_JUMP = "jump"          # P5-2 experiment: the pager's 「到第 N 页」 input, p4 walk as the verified fallback
NAV_JUMP_ONLY = "jump-only"  # acceptance tests: like jump, but a failed jump (also FALLBACK_WALK) pauses — never walks
NAV_STRATEGIES = (NAV_WALK, NAV_JUMP, NAV_JUMP_ONLY)
JUMP_STRATEGIES = (NAV_JUMP, NAV_JUMP_ONLY)

ARRIVED, ALREADY, FALLBACK, STOP = "ARRIVED", "ALREADY_AT_TARGET", "FALLBACK_WALK", "STOP"
INPUT_SELECTOR = '[class*="pagination_toPageNum"] input'
DEFAULT_SORT = ("综合",)   # the sort a fresh search opens with (real page: 「综合」 in the active trigger)
JUMP_WAIT_S = 15           # read-only arrival wait after Enter (a page turn normally settles in 1–3 s)
QUIET_MS = 1500            # a deliberate quiet wait: after scrolling to the pager (JD lazy-loads the rest of the grid:
                           # real runs 30 → 60 cards) and before the jump's one settled resync
SEGMENT_JUMP_EST_S = 30    # one jump incl. stability checks + arrival (budget estimate, like SEGMENT_TURN_EST_S of p4)
SETTLE_WINDOW_MS = 10000   # grid stability check: at most 10 s of waiting per check
SETTLE_POLL_MS = 1000      # pause between two passive id reads
SETTLE_MAX_NODES = 600
POST_SUBMIT_SETTLE_MS = 2500  # quiet wait after Enter before the first strict arrival read (reads during the page
                              # change are refused; L1 dry run) — read-only
ARRIVAL_POLL_MS = 1500     # pause between arrival reads (p4 page turns: 700 ms)
SETTLE_FIELDS = '[{"key":"sku","read":"attribute","attribute":"data-sku"}]'


# Read-only: nothing is marked, scrolled or changed. Runs with a fresh strict receipt (whole-page observation).
JUMP_PROBE_JS = r"""(() => {
  const txt = el => ((el && (el.innerText || el.textContent)) || '').replace(/\s+/g, ' ').trim();
  const cls = el => (el && typeof el.className === 'string') ? el.className : '';
  const visible = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect(), st = window.getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none' && Number(st.opacity || '1') >= 0.05;
  };
  let keywordParam = null;
  try { keywordParam = new URLSearchParams(location.search).get('keyword'); } catch (e) { keywordParam = null; }
  const box = document.querySelector('input[aria-label="搜索"], input.jd_pc_search_bar_react_search_input, #key, input[name=keyword]');
  const bars = Array.from(document.querySelectorAll('[class*="sort-bar"]'));
  const active = new Set();
  for (const bar of bars) {
    for (const el of [bar, ...bar.querySelectorAll('*')]) {
      if (/active/i.test(cls(el))) { const t = txt(el); if (t && t.length <= 12) active.add(t); }
    }
  }
  const center = document.querySelector('[class*="pagination_center"]');
  const items = center ? Array.from(center.querySelectorAll('[class*="pagination_item"]')) : [];
  const act = items.filter(el => /active/i.test(cls(el)));
  const cur = act.length === 1 && /^\d+$/.test(txt(act[0])) ? parseInt(txt(act[0]), 10) : null;
  const totEl = center ? center.querySelector('[class*="pagination_total"]') : null;
  const mTot = totEl ? txt(totEl).match(/共\s*(\d+)\s*页/) : null;
  const next = center ? center.querySelector('[class*="pagination_next"]') : null;
  const inputs = Array.from(document.querySelectorAll('[class*="pagination_toPageNum"] input'));
  const inp = inputs.length === 1 ? inputs[0] : null;
  const wrap = inp ? inp.closest('[class*="pagination_toPageNum"]') : null;
  return {
    ok: true,
    url: location.href, host: location.host,
    keyword_param: keywordParam, search_box: box ? (box.value || '') : null,
    sort: { present: bars.length > 0, active: Array.from(active).sort() },
    pager: { present: !!center, current: cur, active_items: act.length, total: mTot ? parseInt(mTot[1], 10) : null,
             next_present: !!next,
             next_disabled: !!next && (next.hasAttribute('disabled') || next.getAttribute('aria-disabled') === 'true'
                                       || /disabled/i.test(cls(next))) },
    input: { count: inputs.length, visible: inp ? visible(inp) : false,
             disabled: inp ? (inp.disabled || inp.readOnly) : null, value: inp ? (inp.value || '') : null,
             label: wrap ? txt(wrap) : null },
    document_visibility: document.visibilityState,
    data_sku_count: document.querySelectorAll('[data-sku]').length,
  };
})()"""



def _both_js() -> str:
    """The p4 state read and the jump probe in ONE strict evaluate (both scripts unchanged, read-only)."""
    from p5_bsk_runtime import EXTRACT_STATE_JS  # the caller's runtime module (same scripts dir)
    return "(() => ({ state: " + EXTRACT_STATE_JS.strip() + ", probe: " + JUMP_PROBE_JS.strip() + " }))()"


BOTH_JS = _both_js()
def _norm(s: Any) -> str:
    return "".join(str(s or "").split()).upper()


class _Jump:
    """One jump attempt: evidence (steps), the single resync budget, and the result builders."""

    def __init__(self, rt: Any, client: Any, session_id: str, *, query: str, from_page: int, target_page: int,
                 expected_sort: tuple[str, ...] | list[str] | None, max_pages_safety: int, wait_s: int):
        self.rt, self.c, self.s = rt, client, session_id
        self.query, self.from_page, self.target = query, int(from_page), int(target_page)
        self.expected_sort = sorted(expected_sort or DEFAULT_SORT)
        self.cap, self.wait_s = int(max_pages_safety), int(wait_s)
        self.steps: list[dict[str, Any]] = []
        self.phase = "init"            # → "op" after the first valid strict read
        self.resyncs = {"init": 0, "op": 0}  # one settled resync per phase, separate budgets
        self.settles: list[dict[str, Any]] = []
        self.t0 = time.monotonic()
        self.before_ids: list[str] = []
        self.ctx: dict[str, Any] = {}

    # ------------------------------------------------------------------ results
    def result(self, outcome: str, reason: str, reason_zh: str, **kw: Any) -> dict[str, Any]:
        return {"ok": outcome in (ARRIVED, ALREADY), "outcome": outcome, "reason": reason, "reason_zh": reason_zh,
                "rules": PAGE_JUMP_RULES, "from_page": self.from_page, "target_page": self.target,
                "resync_used": self.resync_used, "init_resyncs": self.resyncs["init"], "op_resyncs": self.resyncs["op"],
                "settle_checks": self.settles, "settle_waited_ms": sum(x.get("waited_ms", 0) for x in self.settles),
                "wall_ms": int((time.monotonic() - self.t0) * 1000),
                "context": self.ctx, "steps": self.steps, **kw}

    def stop(self, reason: str, zh: str, *, stop_code: str | None = None, restricted: bool = False, **kw: Any) -> dict[str, Any]:
        return self.result(STOP, reason, zh, stop_code=stop_code, restricted=restricted, **kw)

    def fallback(self, reason: str, zh: str, **kw: Any) -> dict[str, Any]:
        return self.result(FALLBACK, reason, zh, **kw)

    @property
    def resync_used(self) -> bool:
        return bool(self.resyncs["init"] or self.resyncs["op"])

    def can_resync(self) -> bool:
        return self.resyncs[self.phase] < 1

    def spend_resync(self) -> None:
        self.resyncs[self.phase] += 1

    # ------------------------------------------------------------------ grid stability (passive, a wait only)
    def passive_ids(self) -> tuple[list[str] | None, dict[str, Any] | None]:
        r = self.c.run(["read", "--session", self.s, "--selector", "[data-sku]", "--max-nodes", str(SETTLE_MAX_NODES),
                        "--fields-json", SETTLE_FIELDS], timeout=60)
        d = r.get("data") if isinstance(r.get("data"), dict) else {}
        items = d.get("items") if isinstance(d.get("items"), list) else None
        if not r.get("ok") or items is None or d.get("truncated"):
            return None, r
        ids = []
        for it in items:
            vals = it.get("values") if isinstance(it, dict) and isinstance(it.get("values"), dict) else it
            ids.append(str((vals or {}).get("sku") or ""))
        return ids, r

    def settle(self, step: str, baseline: list[str] | None = None) -> dict[str, Any] | None:
        """Wait until the product grid stops changing: two consecutive passive id reads agree (ids, count, order).
        ``baseline`` = the ids of a strict read just made (its first passive read may confirm it). Bounded by
        SETTLE_WINDOW_MS. Returns a STOP result, or None when the grid is steady."""
        rec: dict[str, Any] = {"step": step, "reads": [], "waited_ms": 0, "stable": False}
        self.settles.append(rec)
        prev = list(baseline) if baseline else None
        while True:
            ids, raw = self.passive_ids()
            if ids is None:
                rec["error"] = self.rt.sanitize(self.rt._bsk_error_payload(raw) or raw)
                cs = self._control_stop(raw, f"{step}（商品网格稳定检查）", losses_only=True)
                return cs or self.stop("grid_settle_unreadable", f"{step}：无法读取商品网格以确认加载已稳定，已暂停（未操作分页）")
            rec["reads"].append({"cards": len(ids), "unique": len(set(ids)),
                                 "same_as_prev": prev is not None and ids == prev})
            if ids and prev is not None and ids == prev:
                rec["stable"] = True
                return None
            if rec["waited_ms"] + SETTLE_POLL_MS > SETTLE_WINDOW_MS:
                return self.stop("grid_unsettled", f"{step}：商品网格在 {SETTLE_WINDOW_MS // 1000} 秒内持续变化，"
                                                   "无法确认加载完成，已暂停（未操作分页）")
            prev = ids
            self.c.run(["wait-ms", str(SETTLE_POLL_MS)], timeout=15)
            rec["waited_ms"] += SETTLE_POLL_MS

    # ------------------------------------------------------------------ strict reads
    def _err(self, res: dict[str, Any]) -> dict[str, Any] | None:
        return self.rt._bsk_error_payload(res)

    def _control_stop(self, res: dict[str, Any], step: str, *, losses_only: bool = False) -> dict[str, Any] | None:
        """BSK control loss (human control, stopped session) → STOP; with losses_only=False also permission /
        page-load / timeout errors → STOP. None when the failure is none of these."""
        src = res.get("raw") if isinstance(res.get("raw"), dict) else res  # eval_json keeps the CLI result in raw
        if isinstance(res.get("sync"), dict) and not res["sync"].get("ok") and isinstance(res["sync"].get("raw"), dict):
            src = res["sync"]["raw"]  # the action's own sync failed: its error is the real one
        cls = self.rt.classify_bsk_failure(src)
        cat, reason = cls.get("category"), str(cls.get("reason") or "")
        if cat in ("human_stopped", "session_ended") or "human_control" in reason or "user_" in reason:
            code = self.rt.BSK_HUMAN_CONTROL if "human_control" in reason else self.rt.BSK_SESSION_ENDED
            return self.stop(f"control_lost:{reason or cat}", f"{step}：浏览器控制状态无法确认（{reason or cat}），已安全暂停",
                             stop_code=code)
        if not losses_only and cat in ("permission_denied", "page_load_failed", "timeout"):
            code = {"permission_denied": self.rt.BSK_PERMISSION_DENIED, "page_load_failed": self.rt.BSK_PAGE_LOAD_FAILED,
                    "timeout": self.rt.BSK_NAVIGATION_UNCERTAIN}[cat]
            return self.stop(f"control_error:{cat}", f"{step}：BrowserSkill 报告 {cat}（{reason or cls.get('message')}），已安全暂停",
                             stop_code=code)
        return None

    def read(self, expr: str, step: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """One strict evaluate (fresh sync). A sync-required refusal uses the current phase's ONE settled resync."""
        snap = self.rt.eval_json(self.c, self.s, expr)
        err = self._err(snap)
        if err and self.rt.is_sync_required_error(err) and self.can_resync():
            self.spend_resync()
            self.c.run(["wait-ms", str(QUIET_MS)], timeout=15)  # let the change settle, then ONE settled resync
            sy = self.rt.cooperate_sync(self.c, self.s, settle=True)
            self.steps.append({"step": f"{step}:resync_settle", "phase": self.phase, "ok": bool(sy.get("ok"))})
            if sy.get("ok"):
                snap = self.rt.eval_json(self.c, self.s, expr, context_id=sy.get("context_id"),
                                         observation_id=sy.get("observation_id"))
                err = self._err(snap)
        v = snap.get("value") if not err and isinstance(snap.get("value"), dict) else None
        self.steps.append({"step": step, "ok": v is not None, "error": self.rt.sanitize(err) if err else None})
        if v is not None:
            self.phase = "op"  # initialization ends with the first valid strict read
            return v, None
        cs = self._control_stop(snap, step)
        if cs:
            return None, cs
        if err and self.rt.is_sync_required_error(err):
            return None, self.stop("state_read_refused", f"{step}：页面持续变化，严格读取在本阶段唯一一次同步重试后仍被拒绝（如动态倒计时），已安全暂停",
                                   stop_code=self.rt.BSK_OBSERVATION_STALE)
        return None, self.stop("state_read_failed", f"{step}：页面状态读取失败，已安全暂停", stop_code=None)

    def action(self, args: list[str], step: str, *, resend: bool = True) -> tuple[bool, dict[str, Any] | None, str | None]:
        """One page action with a fresh strict context. Returns (ok, error, effect_state). A refusal with
        effect_state=none that asks for a resync is re-sent ONCE with the operation's resync (never for Enter:
        resend=False)."""
        res = self.rt.run_page_action(self.c, self.s, args, timeout=45)
        err = self._err(res)
        if (resend and err and self.rt.is_sync_required_error(err) and self.rt._effect_state(err) in (None, "none")
                and self.can_resync()):
            self.spend_resync()
            self.steps.append({"step": f"{step}:refused_resend_once", "phase": self.phase, "error": self.rt.sanitize(err)})
            res = self.rt.run_page_action(self.c, self.s, args, timeout=45)
            err = self._err(res)
        eff = self.rt._effect_state(err) if err else None
        self.steps.append({"step": step, "ok": bool(res.get("ok")), "effect_state": eff,
                           "error": self.rt.sanitize(err) if err else None})
        self._last_action = res
        return bool(res.get("ok")), err, eff

    # ------------------------------------------------------------------ checks
    def page_risk(self, v: dict[str, Any], step: str) -> dict[str, Any] | None:
        tip = self.rt.risk_tip_from_state(v)
        if tip:
            return self.stop("SEARCH_RESTRICTED", f"{step}：京东安全验证 / 访问限制（{tip}），立即暂停，等待用户本人处理",
                             stop_code="SEARCH_RESTRICTED", restricted=True)
        if "passport.jd.com" in str(v.get("host") or "") or "passport.jd.com" in str(v.get("url") or ""):
            return self.stop("LOGIN_REQUIRED", f"{step}：出现京东登录页，立即暂停，等待用户本人处理",
                             stop_code="SEARCH_RESTRICTED", restricted=True)
        if (v.get("card_stats") or {}).get("document_visibility") == "hidden" or v.get("document_visibility") == "hidden":
            return self.stop(self.rt.TAB_HIDDEN, f"{step}：Agent Window 处于隐藏状态，未操作分页", stop_code=self.rt.TAB_HIDDEN)
        return None

    def context_check(self, p: dict[str, Any], step: str) -> dict[str, Any] | None:
        kw_ok = _norm(p.get("keyword_param")) == _norm(self.query) and (
            p.get("search_box") in (None, "") or _norm(p.get("search_box")) == _norm(self.query))
        if not kw_ok:
            return self.stop("search_context_changed", f"{step}：搜索词与任务不一致（地址 {p.get('keyword_param')!r} / 搜索框 "
                                                       f"{p.get('search_box')!r}，任务 {self.query!r}），已暂停")
        sort = sorted((p.get("sort") or {}).get("active") or [])
        if sort != self.expected_sort:
            return self.stop("sort_changed", f"{step}：排序模式不是任务的默认排序（当前 {sort}，应为 {self.expected_sort}），已暂停")
        return None

    def same_page(self, page: Any, ids: list[str]) -> bool:
        """Still from_page: its label, and every product seen on it so far is still there (the grid may only GROW
        on the same page — JD lazy-loads the second half when the pager scrolls into view)."""
        return page == self.from_page and bool(ids) and set(self.before_ids) <= set(ids)

    def unmoved(self, step: str) -> tuple[bool, dict[str, Any] | None]:
        """Read the page: True only when it is still from_page (same_page) and shows no risk."""
        v, stop = self.read(self.rt.EXTRACT_STATE_JS, step)
        if stop:
            return False, stop
        risk = self.page_risk(v, step)
        if risk:
            return False, risk
        ids = [str(x) for x in (v.get("unique_ids") or [])]
        same = self.same_page(v.get("current_page_hint"), ids)
        self.steps[-1].update({"page": v.get("current_page_hint"), "cards": len(ids), "unchanged": same})
        return same, None

    def fallback_if_unmoved(self, reason: str, zh: str, step: str) -> dict[str, Any]:
        same, stop = self.unmoved(step)
        if stop:
            return stop
        if same:
            return self.fallback(reason, zh + "；已确认页面仍是第 %d 页且状态正常，改用原有逐页翻页" % self.from_page)
        return self.stop("page_moved_unexpectedly", f"{zh}；但页面已不在第 {self.from_page} 页，状态无法确认，已暂停（不再操作）")

    # ------------------------------------------------------------------ the machine
    def run(self) -> dict[str, Any]:
        rt = self.rt
        if self.target <= 1 or self.target > self.cap:
            return self.stop("target_out_of_range", f"目标页 {self.target} 超出 1–{self.cap} 的安全范围，未操作")
        # SETTLE-0 → PRECHECK (state + probe in one strict read)
        st = self.settle("settle_before_first_read")
        if st:
            return st
        both, stop = self.read(BOTH_JS, "precheck")
        if stop:
            return stop
        v, p = both.get("state") or {}, both.get("probe") or {}
        if not isinstance(v, dict) or not isinstance(p, dict) or not v:
            return self.stop("state_read_failed", "precheck：页面状态读取结果不完整，已安全暂停")
        if v.get("loading_hint"):  # the page reports loading: one more stability wait, then read again
            st = self.settle("settle_while_loading")
            if st:
                return st
            both, stop = self.read(BOTH_JS, "precheck_after_loading")
            if stop:
                return stop
            v, p = both.get("state") or {}, both.get("probe") or {}
            if v.get("loading_hint"):
                return self.stop("grid_unsettled", "precheck：页面仍显示正在加载，无法确认加载完成，已暂停（未操作分页）")
        risk = self.page_risk(v, "precheck")
        if risk:
            return risk
        cur = v.get("current_page_hint")
        self.before_ids = [str(x) for x in (v.get("unique_ids") or [])]
        self.ctx["precheck"] = {"page": cur, "cards": len(self.before_ids), "total_hint": v.get("total_pages_hint")}
        if cur == self.target and self.before_ids:
            return self.result(ALREADY, "already_at_target", f"任务页已在第 {self.target} 页，没有操作分页", page_after=cur)
        if cur != self.from_page or not self.before_ids:
            return self.stop("precheck_page_unconfirmed", f"跳转前无法确认当前页（读到第 {cur} 页、{len(self.before_ids)} 个商品，"
                                                          f"应为第 {self.from_page} 页），未操作")
        self.ctx["probe_before"] = {k: p.get(k) for k in ("keyword_param", "search_box", "sort", "pager", "input")}
        bad = self.context_check(p, "跳转前")
        if bad:
            return bad
        pager, inp = p.get("pager") or {}, p.get("input") or {}
        if pager.get("current") not in (None, self.from_page):
            return self.stop("pager_page_mismatch", f"分页栏当前页 {pager.get('current')} 与状态读取 {self.from_page} 不一致，未操作")
        total = pager.get("total") if isinstance(pager.get("total"), int) else v.get("total_pages_hint")
        if isinstance(total, int) and self.target > total:
            return self.stop("target_beyond_total", f"目标第 {self.target} 页超过当前搜索的总页数（共 {total} 页）："
                                                    "搜索结果可能已变化，未跳转，等待用户决定")
        if not inp.get("count"):
            return self.fallback_if_unmoved("no_page_input", "分页栏没有「到第 N 页」输入框", "verify_before_fallback")
        if inp.get("count") != 1:
            return self.fallback_if_unmoved("page_input_ambiguous", f"「到第 N 页」输入框不唯一（{inp.get('count')} 个）",
                                            "verify_before_fallback")
        if not inp.get("visible") or inp.get("disabled"):
            return self.fallback_if_unmoved("page_input_unusable", "「到第 N 页」输入框不可见或不可用", "verify_before_fallback")
        # SETTLE-1 → FILL
        st = self.settle("settle_before_scroll", baseline=self.before_ids)
        if st:
            return st
        ok, err, eff = self.action(["scroll-to", "--session", self.s, "--selector", INPUT_SELECTOR], "scroll_to_input")
        if not ok:
            cs = self._control_stop(self._last_action, "滚动到页码输入框", losses_only=True)
            if cs:
                return cs  # any other scroll failure: no navigation effect; the fill below is checked by VERIFY
        self.c.run(["wait-ms", str(QUIET_MS)], timeout=15)  # the pager in view lazy-loads the rest of this grid
        st = self.settle("settle_after_scroll")
        if st:
            return st
        ok, err, eff = self.action(["fill", "--session", self.s, "--selector", INPUT_SELECTOR, "--value", str(self.target)],
                                   "fill_page_number")
        if not ok:
            cs = self._control_stop(self._last_action, "填写页码")
            if cs:
                return cs
            if err and rt.is_sync_required_error(err):
                return self.stop("fill_refused", "填写页码在一次同步重试后仍被拒绝（页面持续变化），已暂停",
                                 stop_code=rt.BSK_OBSERVATION_STALE)
            return self.fallback_if_unmoved("fill_failed", f"填写页码失败（effect_state={eff}）", "verify_after_fill_error")
        # VERIFY (probe + state in one strict read, right before Enter)
        both, stop = self.read(BOTH_JS, "verify_fill")
        if stop:
            return stop
        p, v2 = both.get("probe") or {}, both.get("state") or {}
        self.ctx["input_after_fill"] = p.get("input")
        bad = self.context_check(p, "填写页码后")
        if bad:
            return bad
        if (p.get("pager") or {}).get("current") not in (None, self.from_page):
            return self.stop("page_moved_before_submit", "填写页码后、提交前页面已变化，已暂停（不提交）")
        if str((p.get("input") or {}).get("value") or "").strip() != str(self.target):
            return self.fallback_if_unmoved("fill_value_mismatch", f"页码输入框的值为 {(p.get('input') or {}).get('value')!r}，"
                                                                   f"不是 {self.target}，未提交", "verify_before_fallback")
        # the complete grid of from_page right before Enter: the arrival check must see products NOT on it
        risk = self.page_risk(v2, "提交前")
        if risk:
            return risk
        ids2 = [str(x) for x in (v2.get("unique_ids") or [])]
        if not self.same_page(v2.get("current_page_hint"), ids2):
            return self.stop("page_moved_before_submit", f"提交前页面已不是第 {self.from_page} 页（读到第 "
                                                         f"{v2.get('current_page_hint')} 页），已暂停（不提交）")
        self.before_ids = sorted(set(self.before_ids) | set(ids2))
        self.ctx["pre_submit"] = {"page": v2.get("current_page_hint"), "cards": len(self.before_ids)}
        # SUBMIT
        ok, err, eff = self.action(["press", "Enter", "--session", self.s, "--selector", INPUT_SELECTOR], "press_enter",
                                   resend=False)
        if ok or eff not in (None, "none"):  # Enter took (or may have taken) effect: quiet wait before any read
            self.c.run(["wait-ms", str(POST_SUBMIT_SETTLE_MS)], timeout=20)
        if not ok:
            cs = self._control_stop(self._last_action, "提交页码", losses_only=True)
            if cs:
                return cs
            if eff in (None, "none"):
                cs = self._control_stop(self._last_action, "提交页码")
                if cs:
                    return cs
                if err and rt.is_sync_required_error(err):
                    return self.stop("submit_refused", "提交页码（回车）被拒绝且未执行；回车只提交一次，不重发，已暂停",
                                     stop_code=rt.BSK_OBSERVATION_STALE)
                return self.fallback_if_unmoved("submit_failed", "提交页码失败（BrowserSkill 确认没有产生效果）", "verify_after_submit_error")
            # outcome unknown: read the real state first — never press again
            w, stop = self.arrival_wait()
            if stop:
                return stop
            self.steps.append({"step": "arrival_after_uncertain_submit", "ok": bool(w.get("ok")), "reason": w.get("reason"),
                               "read_stats": w.get("read_stats")})
            if w.get("ok"):
                return self.confirm(w, uncertain=True)
            if w.get("reason") == "SEARCH_RESTRICTED":
                return self.stop("SEARCH_RESTRICTED", "提交页码后进入京东验证 / 访问限制页，立即暂停", stop_code="SEARCH_RESTRICTED",
                                 restricted=True)
            return self.stop("submit_outcome_uncertain", "提交页码的结果不确定，读取页面后仍未确认到达目标页；"
                                                         "已暂停，不重复提交、不改用其他方式继续")
        # ARRIVAL
        w, stop = self.arrival_wait()
        if stop:
            return stop
        lv = w.get("value") if isinstance(w.get("value"), dict) else {}
        lids = [str(x) for x in (lv.get("unique_ids") or [])]
        self.steps.append({"step": "arrival_wait", "ok": bool(w.get("ok")), "reason": w.get("reason"),
                           "read_stats": w.get("read_stats"), "last_page": lv.get("current_page_hint"), "last_cards": len(lids)})
        if w.get("ok"):
            return self.confirm(w)
        if w.get("reason") == "SEARCH_RESTRICTED":
            return self.stop("SEARCH_RESTRICTED", f"提交页码后进入京东验证 / 访问限制页（{rt.risk_tip_from_state(lv)}），立即暂停",
                             stop_code="SEARCH_RESTRICTED", restricted=True)
        if w.get("reason") == rt.PAGE_TURN_UNCONFIRMED:
            return self.stop("arrival_unconfirmed", "提交页码后页面状态读取被拒绝（页面持续变化），无法确认到达，已暂停",
                             stop_code=rt.BSK_OBSERVATION_STALE)
        last = lv.get("current_page_hint")
        if last == self.target:
            return self.stop("grid_stale_after_jump", f"页码已显示第 {self.target} 页，但商品网格没有更新，已暂停（不采集）")
        if self.same_page(last, lids):
            return self.fallback_if_unmoved("submit_no_effect", f"按回车后页面仍停在第 {self.from_page} 页（京东没有响应页码输入）",
                                            "verify_after_no_effect")
        return self.stop("wrong_page_after_jump", f"跳转后实际页码为 {last}，不是目标第 {self.target} 页，已暂停（不采集、不再操作）")

    def settle_after_submit(self) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Passive gate after Enter: wait until products NOT on the before-grid are present and two consecutive id
        reads agree (the new page finished loading what it loads by itself). No new product within wait_s → the
        page did not (visibly) move: one strict read decides. New products still changing after SETTLE_WINDOW_MS
        → STOP. A wait only: the strict read that follows decides page, grid, risk and loading."""
        rec: dict[str, Any] = {"step": "settle_after_submit", "reads": [], "waited_ms": 0, "changed": False, "stable": False}
        self.settles.append(rec)
        before, prev, since_change = set(self.before_ids), None, 0
        while True:
            ids, raw = self.passive_ids()
            if ids is None:
                rec["error"] = self.rt.sanitize(self.rt._bsk_error_payload(raw) or raw)
                cs = self._control_stop(raw, "提交后（商品网格稳定检查）", losses_only=True)
                return rec, cs or self.stop("grid_settle_unreadable", "提交页码后无法读取商品网格，已暂停（不重复提交）")
            new = bool(ids) and not set(ids) <= before
            rec["reads"].append({"cards": len(ids), "new_vs_before": len(set(ids) - before),
                                 "same_as_prev": prev is not None and ids == prev})
            if new and not rec["changed"]:
                rec["changed"], since_change = True, 0
            if new and prev is not None and ids == prev:
                rec["stable"] = True
                return rec, None
            if not rec["changed"] and rec["waited_ms"] >= self.wait_s * 1000:
                return rec, None  # nothing new appeared: one strict read decides (no effect / stale / risk)
            if rec["changed"] and since_change >= SETTLE_WINDOW_MS:
                return rec, self.stop("grid_unsettled_after_submit", f"提交页码后商品网格在 {SETTLE_WINDOW_MS // 1000} 秒内持续变化，"
                                                                     "无法确认到达，已暂停（不重复提交）")
            prev = ids
            ms = SETTLE_POLL_MS if rec["changed"] else ARRIVAL_POLL_MS
            self.c.run(["wait-ms", str(ms)], timeout=15)
            rec["waited_ms"] += ms
            if rec["changed"]:
                since_change += ms

    def arrival_wait(self) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Passive gate, then the shared p4 read-only wait (limited to the operation's remaining resync budget)
        when new products appeared, or ONE strict read when nothing new appeared."""
        sc, stop = self.settle_after_submit()
        if stop:
            return {}, stop
        if not sc["changed"]:
            v, stop = self.read(self.rt.EXTRACT_STATE_JS, "arrival_read")
            if stop:
                return {}, stop
            ids = [str(x) for x in (v.get("unique_ids") or [])]
            if self.rt.risk_tip_from_state(v):
                return {"ok": False, "reason": "SEARCH_RESTRICTED", "value": v, "read_stats": {"reads": 1}}, None
            ok = (v.get("current_page_hint") == self.target and bool(set(ids) - set(self.before_ids))
                  and not v.get("loading_hint"))
            return {"ok": ok, "reason": "page_and_grid_ready" if ok else "no_change_after_submit", "value": v,
                    "read_stats": {"reads": 1}}, None
        left = 0 if not self.can_resync() else 1
        w = self.rt.wait_grid_and_page(self.c, self.s, before_ids=self.before_ids, before_page=self.from_page,
                                       expect_page=self.target, timeout_s=self.wait_s, max_settled_resyncs=left,
                                       poll_ms=ARRIVAL_POLL_MS)
        if ((w.get("read_stats") or {}).get("settled_resyncs") or 0) > 0:
            self.spend_resync()
        return w, None

    def confirm(self, w: dict[str, Any], *, uncertain: bool = False) -> dict[str, Any]:
        v = w.get("value") if isinstance(w.get("value"), dict) else {}
        risk = self.page_risk(v, "到达确认")
        if risk:
            return risk
        p, stop = self.read(JUMP_PROBE_JS, "confirm_probe")
        if stop:
            return stop
        self.ctx["probe_after"] = {k: p.get(k) for k in ("keyword_param", "search_box", "sort", "pager")}
        bad = self.context_check(p, "跳转后")
        if bad:
            return bad
        cur = (p.get("pager") or {}).get("current")
        if cur not in (None, self.target) or v.get("current_page_hint") != self.target:
            return self.stop("wrong_page_after_jump", f"跳转后分页栏为第 {cur} 页，不是目标第 {self.target} 页，已暂停")
        ids = [str(x) for x in (v.get("unique_ids") or [])]
        if not ids or set(ids) <= set(self.before_ids):
            return self.stop("grid_stale_after_jump", "跳转后商品网格没有更新（全是跳转前页面上的商品），已暂停（不采集）")
        return self.result(ARRIVED, "arrived_after_uncertain_submit" if uncertain else "arrived",
                           f"已通过分页栏「到第 {self.target} 页」到达目标页（页码、搜索词、排序、商品网格均已确认）",
                           page_after=self.target, cards_after=len(ids), state_after=v)


def jump_to_page(rt: Any, client: Any, session_id: str, *, query: str, from_page: int, target_page: int,
                 expected_sort: tuple[str, ...] | list[str] | None = None, max_pages_safety: int = 60,
                 wait_s: int = JUMP_WAIT_S) -> dict[str, Any]:
    """Navigate from from_page to target_page through the visible pager input. Never raises for page conditions.

    rt = the p5_bsk_runtime module the caller already uses (same eval/sync/action helpers, same strict receipts).
    Result: outcome ARRIVED / ALREADY_AT_TARGET (ok) · FALLBACK_WALK (page verified unchanged + normal: the caller
    may walk 「下一页」) · STOP (pause; ``stop_code`` / ``restricted`` say how). ``state_after`` (ARRIVED) is the
    verified state read of the target page.
    """
    j = _Jump(rt, client, session_id, query=query, from_page=from_page, target_page=target_page,
              expected_sort=expected_sort, max_pages_safety=max_pages_safety, wait_s=wait_s)
    try:
        return j.run()
    except Exception as exc:  # noqa: BLE001 — an unexpected client failure is a pause, never a silent fallback
        return j.stop("jump_internal_error", f"分页跳转内部错误，已暂停：{type(exc).__name__}: {str(exc)[:160]}")
