"""v4.2.3-p5 P5-2 offline acceptance: resume navigation through JD's visible pager input 「到第 N 页」 (experiment).

No JD, no BrowserSkill. Three layers:
  J  the jump state machine (priceradar_page_jump.jump_to_page) on JumpSim — the p5_scan_profile_test JdSim fake
     BrowserSkill 0.6.0 (strict one-use contexts, lazy batches, virtual clock, real refusal shapes) plus the real pager
     of the R3 probe page (artifacts/r3_probe/20261207T112405Z/page.html: `_pagination_toPageNum_ <input type=text>`,
     NO confirm button → Enter), sort bar (「综合」 active), search box (input[aria-label=搜索]);
  I  p5f resume (real code, BSK backend) on COPIES of the third-line runs 78644f (B913AC, 10 pages → 11) and
     3ac23c (BJ02A1C, 4 pages → 5): confirmed pages byte-identical, nothing re-counted, perf records;
  P  the entry (PR resume --nav-strategy jump) on a copy of the real job 20261203T125453Z_ff8bc81a: Active / Attempt
     run pointer protection (R1/R2) with a jump that arrives / stops.
The countdown refusal is the REAL BrowserSkill 0.6.0 one (fixtures/real_bsk060_countdown_refusal_20261206.json).

  set PR_TEST_TMP=C:\\PRT & python scripts/fixtures/p5_page_jump_test.py [--real-runtime PATH]
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SCRIPTS = Path(os.environ.get("PR_SCRIPTS_DIR") or HERE.parent)
sys.path.insert(0, str(SCRIPTS))


def load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


spt = load("pj_scan_profile", HERE / "p5_scan_profile_test.py")
bsk, p5f = spt.bsk, spt.p5f
jump = load("pj_page_jump", SCRIPTS / "priceradar_page_jump.py")
COUNTDOWN = json.loads((HERE / "real_bsk060_countdown_refusal_20261206.json").read_text(encoding="utf-8"))
DEFAULT_REAL = Path(r"C:\PR423\priceradar-v4.2.3-windows-test-full\PriceRadar-v4.2.3-Win\runtime")
R_786, R_BJ = "20261205T095358Z_collect_78644f", "20261206T152019Z_collect_3ac23c"
OK, ERR = spt.OK, spt.ERR
RESULTS: list[tuple[str, bool, str]] = []
PERF: list[dict[str, Any]] = []
INVALID = {"code": "permission_denied", "message": "stale or consumed strict context",
           "data": {"reason": "control_context_invalid", "effect_state": "none"}}


def check(name: str, cond: Any, detail: Any = "") -> None:
    RESULTS.append((name, bool(cond), "" if cond else str(detail)[:900]))
    print(f"[{len(RESULTS):02d}] {'ok ' if cond else 'BAD'} {name[:80]}", flush=True)


def tree(d: Path) -> dict[str, str]:
    return {str(p.relative_to(d)).replace("\\", "/"): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(d.rglob("*")) if p.is_file()}


class JumpSim(spt.JdSim):
    """JdSim + the real JD pager input / sort bar / search box, BrowserSkill `fill` and `press`."""

    def __init__(self, pages: list[dict[str, Any]], *, query: str = spt.QUERY, input_count: int = 1,
                 input_visible: bool = True, sort: tuple[str, ...] | None = ("综合",), fill: str = "ok", press: str = "ok",
                 land_offset: int = 0, stale_after_jump: bool = False, keyword_after: str | None = None,
                 sort_after: tuple[str, ...] | None = None, jump_delay: int = 400, risk_after_jump: str | None = None,
                 refuse_evals: int = 0, refuse_all_evals: bool = False, refuse_press_sync: int = 0,
                 human_at: str | None = None, keyword_now: str | None = None, mutate_actions: bool = False,
                 sync_refuse_at: set[int] | None = None, churn: bool = False, read_fail: bool = False, **kw: Any):
        self.label_override: int | None = None
        self.mutate_actions, self.sync_refuse_at = mutate_actions, set(sync_refuse_at or ())
        self.churn, self.read_fail, self.churn_n = churn, read_fail, 0
        super().__init__(pages, **kw)
        self.query, self.target_url = query, bsk.search_url_for(query)
        self.keyword = self.url_kw = keyword_now or query
        self.input_count, self.input_visible, self.input_value = input_count, input_visible, ""
        self.sort = list(sort) if sort is not None else None
        self.fill_mode, self.press_mode = fill, press
        self.land_offset, self.stale_after_jump = land_offset, stale_after_jump
        self.keyword_after, self.sort_after, self.jump_delay = keyword_after, sort_after, jump_delay
        self.risk_after_jump, self.refuse_evals, self.refuse_all_evals = risk_after_jump, refuse_evals, refuse_all_evals
        self.refuse_press_sync, self.human_at = refuse_press_sync, human_at
        self.jumps = 0

    def goto(self, page: int, *, first_delay: int = 0) -> None:
        self.label_override = None
        super().goto(page, first_delay=first_delay)

    def state(self) -> dict[str, Any]:
        st = super().state()
        if st["host"] == "search.jd.com":
            st["url"] = bsk.search_url_for(self.url_kw)
        st["search_keyword_input"] = self.keyword
        if self.label_override is not None:
            st["current_page_hint"] = self.label_override
        return st

    def probe(self) -> dict[str, Any]:
        st = self.state()
        return {"ok": True, "url": st["url"], "host": st["host"], "keyword_param": self.url_kw, "search_box": self.keyword,
                "sort": {"present": self.sort is not None, "active": sorted(self.sort or [])},
                "pager": {"present": True, "current": st["current_page_hint"], "active_items": 1, "total": self.total,
                          "next_present": True, "next_disabled": not self.spec()["next"]},
                "input": {"count": self.input_count, "visible": self.input_visible if self.input_count == 1 else False,
                          "disabled": False if self.input_count == 1 else None,
                          "value": self.input_value if self.input_count == 1 else None,
                          "label": "到第页" if self.input_count else None},
                "document_visibility": "hidden" if self.hidden else "visible", "data_sku_count": len(self.slots())}

    def _evaluate(self, args: list[str]) -> dict[str, Any]:
        if self.refuse_all_evals or self.refuse_evals > 0:
            if not self._strict(args):
                return self._res(args, ERR, copy.deepcopy(INVALID))
            if not self.refuse_all_evals:
                self.refuse_evals -= 1
            self.refusals += 1
            return self._res(args, ERR, copy.deepcopy(COUNTDOWN["data"]))  # the real 12-06 countdown refusal
        if args[3] == jump.JUMP_PROBE_JS:
            if not self._strict(args):
                return self._res(args, ERR, copy.deepcopy(INVALID))
            return self._res(args, OK, {"value": self.probe()})
        if args[3] == jump.BOTH_JS:  # state + probe in one evaluate: the state part decides refusals (mutation model)
            a2 = list(args)
            a2[3] = bsk.EXTRACT_STATE_JS
            r = super()._evaluate(a2)
            if not r.get("ok"):
                return r
            return self._res(args, OK, {"value": {"state": r["data"]["value"], "probe": self.probe()}})
        return super()._evaluate(args)

    def _lazy_refusal(self, args: list[str]) -> dict[str, Any] | None:
        """mutate_actions: like the real L1 scroll-to (2026-12-08) — cards added between the sync and the action
        → permission_denied / cooperation_sync_required, scope=target, change=added, effect_state=none."""
        if not self.mutate_actions or not self.v:
            return None
        ctx = (self._val(args, "--context") or [""])[0]
        sync_t = self.ctx_t.get(ctx)
        if sync_t is None or not any(sync_t <= rt <= self.t for rt in self.v["render_t"]):
            return None
        self.consumed.add(ctx)
        self.refusals += 1
        return self._res(args, ERR, {"code": "permission_denied", "message": "The action's observed content changed; synchronize and replan",
                                     "data": {"reason": "cooperation_sync_required", "effect_state": "none",
                                              "observed_change": {"change": "added", "part": "region", "phase": "decision",
                                                                  "role": "generic", "scope": "target", "name": "商品卡片"},
                                              "observed_changes": {"added": 12, "changed": 0, "removed": 0}}})

    def run(self, args: list[str], *, timeout: int = 120) -> dict[str, Any]:
        a0 = args[0]
        if args[:2] == ["tab", "list"] and not self.stopped:
            self.calls.append(list(args))
            return self._res(args, OK, {"tabs": [{"tab_id": 794581439, "url": self.target_url if self.v else self.url,
                                                  "title": "", "active": True}]})
        if args[:2] == ["cooperate", "sync"] and (self.syncs + 1) in self.sync_refuse_at:
            self.calls.append(list(args))
            self.syncs += 1
            self.refusals += 1
            return self._res(args, ERR, {"code": "permission_denied", "message": "Page changed while synchronizing; sync again after it settles",
                                         "data": {"reason": "cooperation_sync_required", "effect_state": "none"}})
        if a0 == "read" and "data-sku" in " ".join(args) and '"attribute"' in " ".join(args):
            self.calls.append(list(args))
            self.tick(80)
            if self.read_fail:
                return self._res(args, ERR, {"code": "read_failed", "message": "read failed", "data": {"effect_state": "none"}})
            ids = [s_["id"] for s_ in self.slots()] if self.v else []
            if self.churn and ids:
                self.churn_n += 1
                ids = [f"{ids[0]}{self.churn_n}"] + ids[1:]
            return self._res(args, OK, {"items": [{"ref": f"@e{i}", "values": {"sku": x}} for i, x in enumerate(ids)],
                                        "truncated": False, "page_url": self.url})
        if a0 == "scroll-to":
            self.tick(30)
            lr = self._lazy_refusal(args)
            if lr:
                self.calls.append(list(args))
                return lr
        if a0 not in ("fill", "press"):
            return super().run(args, timeout=timeout)
        self.calls.append(list(args))
        self.tick(150)
        if self.human_at == a0:
            return self._res(args, ERR, {"code": "permission_denied", "message": "A person is controlling this tab",
                                         "data": {"reason": "human_control", "effect_state": "none"}})
        lr = self._lazy_refusal(args)
        if lr:
            return lr
        if not self._strict(args):
            return self._res(args, ERR, copy.deepcopy(INVALID))
        if self._val(args, "--selector") != [jump.INPUT_SELECTOR] or self.input_count != 1:
            return self._res(args, ERR, {"code": "not_found", "message": "selector matched 0 or >1 elements",
                                         "data": {"effect_state": "none"}})
        if a0 == "fill":
            if self.fill_mode == "error_none":
                return self._res(args, ERR, {"code": "failed", "message": "fill failed", "data": {"effect_state": "none"}})
            val = self._val(args, "--value")[0]
            self.input_value = "" if self.fill_mode == "rejected" else val  # rejected: the page clears the field
            return self._res(args, OK, {"filled": True})
        if self.refuse_press_sync > 0:
            self.refuse_press_sync -= 1
            return self._res(args, ERR, copy.deepcopy(COUNTDOWN["data"]))
        mode = self.press_mode
        if mode == "error_none":
            return self._res(args, ERR, {"code": "failed", "message": "key dispatch failed", "data": {"effect_state": "none"}})
        if mode == "no_effect":
            return self._res(args, OK, {"dispatched": True})
        if mode in ("ok", "error_unknown_jumped"):
            self._do_jump()
        if mode.startswith("error_unknown"):
            return self._res(args, ERR, {"code": "timeout", "message": "the key may have been dispatched",
                                         "data": {"effect_state": "unknown"}})
        return self._res(args, OK, {"dispatched": True})

    def _do_jump(self) -> None:
        self.jumps += 1
        want = int(self.input_value)
        land = want + self.land_offset
        if self.stale_after_jump:
            self.label_override = want      # the pager label moved, the grid did not
        elif land in self.pages:
            self.goto(land, first_delay=self.jump_delay)
        if self.keyword_after:
            self.keyword = self.url_kw = self.keyword_after
        if self.sort_after is not None:
            self.sort = list(self.sort_after)
        if self.risk_after_jump:
            self.risk = self.risk_after_jump
        self.input_value = ""

    def count(self, a0: str) -> int:
        return sum(1 for c in self.calls if c and c[0] == a0)


def pages_of(n: int) -> list[dict[str, Any]]:
    return [spt.make_page(i, [30, 30], last=(i == n)) for i in range(1, n + 1)]


def sim_at(n: int, start: int = 1, **kw: Any) -> JumpSim:
    sim = JumpSim(pages_of(n), **kw)
    sim.url = sim.target_url
    sim.goto(start)
    sim.tick(3000)
    return sim


def do_jump(sim: JumpSim, *, start: int = 1, target: int, query: str = spt.QUERY) -> tuple[dict[str, Any], Any, int]:
    client = bsk.RecordingClient(sim)
    t0 = sim.t
    r = jump.jump_to_page(bsk, client, spt.SID, query=query, from_page=start, target_page=target)
    return r, client, sim.t - t0


def do_walk(sim: JumpSim, *, start: int = 1, target: int) -> tuple[bool, Any, int]:
    client = bsk.RecordingClient(sim)
    t0, cur = sim.t, start
    while cur < target:
        st = bsk.eval_json(client, spt.SID, bsk.EXTRACT_STATE_JS)
        ids = [str(x) for x in ((st.get("value") or {}).get("unique_ids") or [])]
        nav = bsk.turn_to_next_page(client, spt.SID, from_page=cur, before_ids=ids)
        if not nav.get("ok"):
            return False, client, sim.t - t0
        cur += 1
    return True, client, sim.t - t0


def no_actions(sim: JumpSim) -> bool:
    return sim.count("fill") == 0 and sim.count("press") == 0 and sim.count("click") == 0


# ====================================================================== J: the state machine
def case_machine() -> None:
    for target, n in ((5, 8), (11, 14), (21, 24), (60, 60)):
        sim = sim_at(n)
        r, client, ms = do_jump(sim, target=target)
        sim_w = sim_at(n)
        ok_w, client_w, ms_w = do_walk(sim_w, target=target)
        PERF.append({"case": f"1→{target}", "jump_calls": len(client.log), "jump_sim_ms": ms, "walk_calls": len(client_w.log),
                     "walk_sim_ms": ms_w, "walk_ok": ok_w, "jump_outcome": r["outcome"]})
        check(f"J1 第 1 页 → 第 {target} 页（共 {n} 页）：分页栏「到第 N 页」一次填写 + 一次回车到达；页码 / 搜索词 / 排序 / 商品网格均确认；"
              "没有点击、没有猜 URL、严格协作无违规",
              r["outcome"] == jump.ARRIVED and r["page_after"] == target and sim.v["page"] == target
              and sim.count("fill") == 1 and sim.count("press") == 1 and sim.count("click") == 0 and sim.count("navigate") == 0
              and not sim.violations and r["context"]["probe_after"]["pager"]["current"] == target,
              (r["outcome"], r["reason"], sim.count("fill"), sim.count("press"), sim.violations[:3]))
    sim = sim_at(8)
    r, _, _ = do_jump(sim, target=11)
    check("J2 目标第 11 页超过总页数（共 8 页）：不跳转、不逐页翻、不采集，暂停等待用户（搜索结果可能已变化）",
          r["outcome"] == jump.STOP and r["reason"] == "target_beyond_total" and no_actions(sim) and sim.v["page"] == 1, r["reason"])
    sim = sim_at(14, start=11)
    r, _, _ = do_jump(sim, start=1, target=11)
    check("J3 任务页已经在目标第 11 页：不做任何分页操作（ALREADY_AT_TARGET）",
          r["outcome"] == jump.ALREADY and r["ok"] and no_actions(sim) and sim.v["page"] == 11, r["reason"])
    for kw, why in (({"input_count": 0}, "no_page_input"), ({"input_count": 2}, "page_input_ambiguous"),
                    ({"input_visible": False}, "page_input_unusable")):
        sim = sim_at(14, **kw)
        r, _, _ = do_jump(sim, target=11)
        check(f"J4 {why}：先读取确认页面仍是第 1 页、商品不变、无安全限制，才回退原有逐页翻页；没有填写 / 回车",
              r["outcome"] == jump.FALLBACK and r["reason"] == why and no_actions(sim)
              and any(s.get("step") == "verify_before_fallback" and s.get("unchanged") for s in r["steps"]), (r["outcome"], r["reason"]))
    sim = sim_at(14, press="error_none")
    r, _, _ = do_jump(sim, target=11)
    check("J5a 提交（回车）失败且 BrowserSkill 确认无效果：读取确认仍在第 1 页后回退逐页翻页；不重复回车",
          r["outcome"] == jump.FALLBACK and r["reason"] == "submit_failed" and sim.count("press") == 1 and sim.v["page"] == 1, r["reason"])
    sim = sim_at(14, press="no_effect")
    r, _, _ = do_jump(sim, target=11)
    check("J5b 回车被页面忽略（京东不支持回车跳转）：等待后读取确认仍在第 1 页、商品不变 → 回退逐页翻页；只按了 1 次回车",
          r["outcome"] == jump.FALLBACK and r["reason"] == "submit_no_effect" and sim.count("press") == 1, r["reason"])
    sim = sim_at(14, fill="rejected")
    r, _, _ = do_jump(sim, target=11)
    check("J5c 输入框没有接受页码（值不是 11）：不回车，读取确认后回退逐页翻页",
          r["outcome"] == jump.FALLBACK and r["reason"] == "fill_value_mismatch" and sim.count("press") == 0, r["reason"])
    sim = sim_at(14, fill="error_none")
    r, _, _ = do_jump(sim, target=11)
    check("J5d 填写页码失败（effect_state=none）：不回车，读取确认后回退",
          r["outcome"] == jump.FALLBACK and r["reason"] == "fill_failed" and sim.count("press") == 0, r["reason"])
    sim = sim_at(14, land_offset=-1)
    r, _, _ = do_jump(sim, target=11)
    check("J6 跳转后实际页码错误（落在第 10 页）：暂停，不采集、不再回车、不逐页翻页纠正",
          r["outcome"] == jump.STOP and r["reason"] == "wrong_page_after_jump" and sim.count("press") == 1
          and sim.count("click") == 0 and sim.v["page"] == 10, r["reason"])
    sim = sim_at(14, stale_after_jump=True)
    r, _, _ = do_jump(sim, target=11)
    check("J7 页码显示第 11 页但商品网格没有更新：暂停（不把旧网格当第 11 页采集）",
          r["outcome"] == jump.STOP and r["reason"] == "grid_stale_after_jump" and sim.count("press") == 1, r["reason"])
    sim = sim_at(14, keyword_now="B913A")
    r, _, _ = do_jump(sim, target=11)
    check("J8a 跳转前搜索词与任务不一致：暂停，不操作分页", r["outcome"] == jump.STOP and r["reason"] == "search_context_changed"
          and no_actions(sim), r["reason"])
    sim = sim_at(14, keyword_after="B913A")
    r, _, _ = do_jump(sim, target=11)
    check("J8b 跳转后搜索词变化：暂停，不采集", r["outcome"] == jump.STOP and r["reason"] == "search_context_changed"
          and sim.count("press") == 1, r["reason"])
    sim = sim_at(14, sort=("销量",))
    r, _, _ = do_jump(sim, target=11)
    check("J9a 跳转前排序不是任务默认的「综合」：暂停，不操作", r["outcome"] == jump.STOP and r["reason"] == "sort_changed"
          and no_actions(sim), r["reason"])
    sim = sim_at(14, sort_after=("价格",))
    r, _, _ = do_jump(sim, target=11)
    check("J9b 跳转后排序变化：暂停，不采集", r["outcome"] == jump.STOP and r["reason"] == "sort_changed", r["reason"])
    sim = sim_at(14, sort=None)
    r, _, _ = do_jump(sim, target=11)
    check("J9c 读不到排序栏（无法确认排序）：暂停，不操作（排序必须先确认）", r["outcome"] == jump.STOP and r["reason"] == "sort_changed"
          and no_actions(sim), r["reason"])
    sim = sim_at(14, jump_delay=6000)
    r, _, ms = do_jump(sim, target=11)
    check("J10 页面加载延迟（回车后 6 秒才出现新网格）：只读等待后确认到达，不重复回车",
          r["outcome"] == jump.ARRIVED and sim.count("press") == 1 and ms >= 6000, (r["outcome"], r["reason"], ms))
    sim = sim_at(14, press="error_unknown_jumped")
    r, _, _ = do_jump(sim, target=11)
    check("J11a 回车结果不确定（effect_state=unknown）但页面已到第 11 页：先只读确认，再判定到达；只按 1 次回车",
          r["outcome"] == jump.ARRIVED and r["reason"] == "arrived_after_uncertain_submit" and sim.count("press") == 1, r["reason"])
    sim = sim_at(14, press="error_unknown_none")
    r, _, _ = do_jump(sim, target=11)
    check("J11b 回车结果不确定且页面没有变化：读取后仍不能确认 → 暂停；不重复回车、不改用逐页翻页",
          r["outcome"] == jump.STOP and r["reason"] == "submit_outcome_uncertain" and sim.count("press") == 1
          and sim.count("click") == 0, r["reason"])
    sim = sim_at(14, refuse_all_evals=True)
    r, _, _ = do_jump(sim, target=11)
    check("J12a 动态倒计时：严格读取一直被拒绝（真实 12-06 拒绝）→ 只做 1 次稳定重新同步，仍被拒绝即暂停（BSK_OBSERVATION_STALE）；没有填写 / 回车",
          r["outcome"] == jump.STOP and r["stop_code"] == bsk.BSK_OBSERVATION_STALE and r["resync_used"] and no_actions(sim)
          and sim.refusals == 2, (r["reason"], r.get("stop_code"), sim.refusals))
    sim = sim_at(14, refuse_evals=1)
    r, _, _ = do_jump(sim, target=11)
    check("J12b 倒计时只拒绝 1 次：用掉唯一一次重新同步后到达", r["outcome"] == jump.ARRIVED and r["resync_used"], r["reason"])
    sim = sim_at(14, refuse_press_sync=1)
    r, _, _ = do_jump(sim, target=11)
    check("J12c 回车被同步拒绝 1 次（effect_state=none，未执行）：回车只提交一次、不重发 → 暂停（submit_refused），页面未动",
          r["outcome"] == jump.STOP and r["reason"] == "submit_refused" and sim.count("press") == 1 and sim.jumps == 0,
          (r["reason"], sim.count("press")))
    sim = sim_at(14, refuse_press_sync=2)
    r, _, _ = do_jump(sim, target=11)
    check("J12d 回车被拒绝（多次拒绝的页面）：同样只按 1 次回车即暂停", r["outcome"] == jump.STOP and r["reason"] == "submit_refused"
          and sim.count("press") == 1 and sim.jumps == 0, (r["reason"], sim.count("press")))
    sim = sim_at(14, risk_after_jump="captcha")
    r, _, _ = do_jump(sim, target=11)
    check("J13a 回车后出现京东安全验证：立即暂停（SEARCH_RESTRICTED），不走其他路径", r["outcome"] == jump.STOP
          and r["restricted"] and r["stop_code"] == "SEARCH_RESTRICTED" and sim.count("click") == 0, r["reason"])
    for risk in ("captcha", "slider", "login"):
        sim = sim_at(14)
        sim.risk = risk
        r, _, _ = do_jump(sim, target=11)
        check(f"J13b 跳转前已是{risk}页面：立即暂停，没有任何分页操作", r["outcome"] == jump.STOP and r["restricted"] and no_actions(sim),
              r["reason"])
    sim = sim_at(14, human_at="fill")
    r, _, _ = do_jump(sim, target=11)
    check("J14 有人正在控制标签页（human_control）：立即暂停（BSK_HUMAN_CONTROL），不回车", r["outcome"] == jump.STOP
          and r["stop_code"] == bsk.BSK_HUMAN_CONTROL and sim.count("press") == 0, (r["reason"], r.get("stop_code")))
    sim = sim_at(70)
    r, _, _ = do_jump(sim, target=61)
    check("J15 目标超过 60 页安全上限：不操作", r["outcome"] == jump.STOP and r["reason"] == "target_out_of_range" and no_actions(sim))
    case_v2()


def fresh(pages: list[dict[str, Any]], *, after_ms: int, **kw: Any) -> JumpSim:
    """A page the user just opened: the jump starts after_ms after the first render (lazy loading may still run)."""
    sim = JumpSim(pages, **kw)
    sim.url = sim.target_url
    sim.goto(1)
    sim.tick(after_ms)
    return sim


def settle_of(r: dict[str, Any], step: str) -> dict[str, Any]:
    return next((x for x in r.get("settle_checks") or [] if x["step"] == step), {})


def case_v2() -> None:
    """page-jump-v2 (after the 2026-12-08 L1 live run)."""
    print("  page-jump rules:", jump.PAGE_JUMP_RULES)
    # J16 init sync refusal → recovered with the INIT budget
    sim = sim_at(8, sync_refuse_at={1})
    r, cl, _ = do_jump(sim, target=3)
    check("J16 初始化同步被拒（Page changed while synchronizing）：用初始化额度恢复后到达；正式操作额度未用",
          r["outcome"] == jump.ARRIVED and r["init_resyncs"] == 1 and r["op_resyncs"] == 0 and sim.count("press") == 1,
          (r["outcome"], r["reason"], r.get("init_resyncs"), r.get("op_resyncs")))
    # J17 init recovery does not consume the operation budget: one later refusal still recovers
    # J16's calls: the sync right before the verify read (the 2nd BOTH_JS evaluate) → refuse that one in J17
    both = [i for i, c in enumerate(sim.calls) if c[0] == "evaluate" and len(c) > 3 and c[3] == jump.BOTH_JS]
    n_before_verify = sum(1 for i, c in enumerate(sim.calls) if c[:2] == ["cooperate", "sync"] and i < both[-1])
    sim = sim_at(8, sync_refuse_at={1, n_before_verify})
    r, _, _ = do_jump(sim, target=3)
    check("J17 初始化恢复不占用正式操作额度：之后正式阶段再被拒 1 次，仍可用正式额度恢复并到达（各 1 次）",
          r["outcome"] == jump.ARRIVED and r["init_resyncs"] == 1 and r["op_resyncs"] == 1,
          (r["outcome"], r["reason"], r.get("init_resyncs"), r.get("op_resyncs"), n_before_verify))
    # J18 budgets are not borrowed: two refusals during initialization → stop, operation budget untouched
    sim = sim_at(8, sync_refuse_at={1, 2})
    r, _, _ = do_jump(sim, target=3)
    check("J18 初始化阶段连续两次被拒：初始化额度用完即暂停，不借用正式操作额度；没有滚动 / 填写 / 回车",
          r["outcome"] == jump.STOP and r["init_resyncs"] == 1 and r["op_resyncs"] == 0 and no_actions(sim)
          and sim.count("scroll-to") == 0, (r["reason"], r.get("init_resyncs"), r.get("op_resyncs")))
    # J19 lazy loading BEFORE the scroll (the real L1 case): 30 cards, +12 two seconds later without any scroll
    pages = [spt.make_page(1, [30, 12, 18], delays=[0, 1000, 600], lookahead=10 ** 6, tail_trigger=2)] + \
            [spt.make_page(i, [30, 30], last=(i == 8)) for i in range(2, 9)]
    sim = fresh(pages, after_ms=300, mutate_actions=True)
    r, _, _ = do_jump(sim, target=3)
    s0 = settle_of(r, "settle_before_first_read")
    check("J19 滚动前商品懒加载（真实 L1：30 → 42，未滚动）：第一次严格读取前等到网格稳定；滚动未被拒绝；到达第 3 页",
          r["outcome"] == jump.ARRIVED and s0.get("stable") and [x["cards"] for x in s0["reads"]][-1] == 42
          and any(x["cards"] == 30 for x in s0["reads"]) and sim.refusals == 0,
          (r["outcome"], r["reason"], s0, sim.refusals))
    # J20 30 cards steady; the rest needs the scroll: no fixed 60, no waiting for an untriggered batch
    sim = sim_at(8, mutate_actions=True)
    r, _, _ = do_jump(sim, target=3)
    s0, s2 = settle_of(r, "settle_before_first_read"), settle_of(r, "settle_after_scroll")
    check("J20 30 张稳定、其余需滚动触发：滚动前在 30 张即判定稳定（不硬编码 60、不等未触发的懒加载）；滚动后再确认稳定",
          r["outcome"] == jump.ARRIVED and s0.get("stable") and s0["reads"][-1]["cards"] == 30 and s0.get("waited_ms") <= 1000
          and s2.get("stable") and s2["reads"][-1]["cards"] > 30, (r["outcome"], s0, s2))
    # J21 loading continues after the scroll (slow second batch, 3 s): the check waits; fill not refused
    pages = [spt.make_page(1, [30, 30], delays=[0, 2000])] + [spt.make_page(i, [30, 30], last=(i == 8)) for i in range(2, 9)]
    sim = fresh(pages, after_ms=3000, mutate_actions=True)
    r, _, _ = do_jump(sim, target=3)
    s2 = settle_of(r, "settle_after_scroll")
    check("J21 滚动后商品继续加载（第二批 2 秒后才出现，晚于 1.5 秒静等）：滚动后稳定检查继续等待，直到网格不再变化；填写 / 回车未被拒绝",
          r["outcome"] == jump.ARRIVED and s2.get("stable") and s2.get("waited_ms", 0) >= 1000
          and any(x["cards"] == 30 for x in s2["reads"]) and s2["reads"][-1]["cards"] > 30 and sim.refusals == 0,
          (r["outcome"], r["reason"], s2, sim.refusals))
    # J22 same count, different ids (cards replaced in place)
    pages = [spt.make_page(1, [30, 30], swap={"ks": [0, 1, 2], "after_ms": 1500})] + \
            [spt.make_page(i, [30, 30], last=(i == 8)) for i in range(2, 9)]
    sim = fresh(pages, after_ms=1000, mutate_actions=True)
    r, _, _ = do_jump(sim, target=3)
    s0 = settle_of(r, "settle_before_first_read")
    counts = [x["cards"] for x in s0.get("reads", [])]
    check("J22 商品数量不变但 ID 集合变化（原位替换）：不只看数量，检测到变化后继续等待，稳定后再严格读取；到达",
          r["outcome"] == jump.ARRIVED and s0.get("stable") and len(counts) >= 3 and len(set(counts)) == 1
          and sum(1 for x in s0["reads"] if not x["same_as_prev"]) >= 2, (r["outcome"], s0))
    # J23 changes beyond the 10 s window → stop, nothing operated
    sim = sim_at(8, churn=True)
    r, _, _ = do_jump(sim, target=3)
    s0 = settle_of(r, "settle_before_first_read")
    check("J23 网格连续变化超过 10 秒等待预算：暂停（grid_unsettled），没有严格操作、滚动、填写或回车",
          r["outcome"] == jump.STOP and r["reason"] == "grid_unsettled" and s0.get("waited_ms", 99999) <= 10000
          and no_actions(sim) and sim.count("scroll-to") == 0, (r["reason"], s0.get("waited_ms")))
    # J24 verification page → immediate stop (with the stability check in front)
    for risk in ("captcha", "slider", "login"):
        sim = sim_at(8, mutate_actions=True)
        sim.risk = risk
        r, _, _ = do_jump(sim, target=3)
        check(f"J24 {risk} 页面：稳定检查后第一次严格读取即暂停（SEARCH_RESTRICTED），没有滚动 / 填写 / 回车",
              r["outcome"] == jump.STOP and r["restricted"] and no_actions(sim) and sim.count("scroll-to") == 0, r["reason"])
    # J25 Enter strictly once in every path
    for kw in ({}, {"press": "no_effect"}, {"press": "error_none"}, {"press": "error_unknown_none"},
               {"press": "error_unknown_jumped"}, {"refuse_press_sync": 1}):
        sim = sim_at(8, mutate_actions=True, **kw)
        r, _, _ = do_jump(sim, target=3)
        check(f"J25 回车严格只提交一次（{kw or '正常'}）→ {r['outcome']}/{r['reason']}", sim.count("press") == 1,
              (r["reason"], sim.count("press")))
    # J26 the passive read is unavailable → stop (it is a wait aid; the strict path is not entered without it)
    sim = sim_at(8, read_fail=True)
    r, _, _ = do_jump(sim, target=3)
    check("J26 被动读取失败：无法确认网格稳定 → 暂停（grid_settle_unreadable），没有严格操作", r["outcome"] == jump.STOP
          and r["reason"] == "grid_settle_unreadable" and no_actions(sim) and sim.count("scroll-to") == 0, r["reason"])
    # J27 strict cooperation intact + call count of a normal v2 jump
    sim = sim_at(8, mutate_actions=True)
    r, cl, _ = do_jump(sim, target=3)
    n = len(sim.calls)
    PERF.append({"case": "v2 jump 1→3 (calls)", "calls": n})
    check(f"J27 v2 正常跳转：严格协作未被破坏（无 --unverified、每个动作带未用过的 context）；调用 {n} 次（≤ 32）",
          r["outcome"] == jump.ARRIVED and not sim.violations and n <= 32, (n, sim.violations[:3]))


# ====================================================================== I: p5f resume on copies of the real runs
def p5f_resume(src_run: Path, root: Path, sim: JumpSim, *, nav: str | None, segment_pages: int = 1,
               segment_seconds: int = 330) -> tuple[dict[str, Any], Path]:
    rid = src_run.name
    if not (root / rid).exists():
        shutil.copytree(src_run, root / rid)
    cp = json.loads((root / rid / "checkpoint.json").read_text(encoding="utf-8"))
    saved = (p5f.COLLECT_ROOT, p5f.bsk_rt.BskClient, p5f.bsk_rt.check_prereqs)
    p5f.COLLECT_ROOT = root
    p5f.bsk_rt.BskClient = lambda exe=None: sim
    p5f.bsk_rt.check_prereqs = lambda client: {"daemon_ready": True, "browsers_list": [{"instance_id": "2636aa80"}]}
    try:
        res = p5f.run_collect_all(query=cp["query"], resume_run_id=rid, max_pages=60, search_timeout_seconds=900,
                                  backend=p5f.BACKEND_BSK, bsk_exe=Path("fake-bsk"), reuse_search_tab=False,
                                  segment_pages=segment_pages, segment_seconds=segment_seconds, owner_tag="pj:test",
                                  **({"nav_strategy": nav} if nav else {}))
    finally:
        (p5f.COLLECT_ROOT, p5f.bsk_rt.BskClient, p5f.bsk_rt.check_prereqs) = saved
    return res, root / rid


def jl(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8"))


def old_evidence(rd: Path, done: list[int]) -> dict[str, Any]:
    t = tree(rd)
    return {"page_files": {k: v for k, v in t.items() if k.startswith("pages/page_") and int(k[11:14]) in done},
            "summary": [p for p in jl(rd / "pages_summary.json") if int(p["page"]) in done],
            "occ": [o for o in jl(rd / "occurrences.json") if int(o.get("page_index") or o.get("page") or 0) in done],
            "cards": [o for o in jl(rd / "card_occurrences.json") if int(o.get("page_index") or o.get("page") or 0) in done]}


def case_p5f(td: Path, src: Path) -> None:
    runs = src / "artifacts" / "collect_all_runs"
    for rid, total, nxt, done_n in ((R_786, 14, 11, 10), (R_BJ, 7, 5, 4)):
        q = jl(runs / rid / "checkpoint.json")["query"]
        done = list(range(1, done_n + 1))
        base = old_evidence(runs / rid, done)
        # jump
        sim = sim_at(total, query=q)
        sim.goto(1)
        res, rd = p5f_resume(runs / rid, td / f"j_{rid}", sim, nav="jump")
        ck, jr = jl(rd / "checkpoint.json"), jl(rd / f"resume_jump_{nxt:03d}.json")
        perf = jl(rd / "perf.json")["segments"][-1]
        summ = jl(rd / "pages_summary.json")
        check(f"I1 {q}（{rid[-6:]}，{done_n} 页）：--nav-strategy jump 经分页栏直接到第 {nxt} 页并采集该页；没有逐页翻页（0 个 resume_turn 新文件、0 次点击下一页）",
              jr["outcome"] == jump.ARRIVED and ck["pages_completed"] == done + [nxt] and ck["next_page_to_collect"] == nxt + 1
              and sim.count("click") == 0 and sim.count("fill") == 1 and sim.count("press") == 1
              and not [f for f in tree(rd) if f.startswith(f"resume_turn_0{nxt - 1:02d}")] and not sim.violations,
              (jr.get("outcome"), jr.get("reason"), ck.get("pages_completed"), ck.get("status"), sim.violations[:2]))
        check(f"I2 {q}：原有 {done_n} 个确认页面逐字节不变（页面文件 / 汇总 / 商品出现记录 / 卡位），汇总每页只出现一次，跳过的页没有被标为已采集",
              old_evidence(rd, done) == base and [int(p["page"]) for p in summ] == done + [nxt]
              and len({int(p["page"]) for p in summ}) == len(summ), [int(p["page"]) for p in summ])
        check(f"I3 {q}：perf.json 记录这次跳转（nav_strategy=jump、跳转耗时与调用数、到达）；断点里只记导航方式，不改变 run 身份",
              perf.get("nav_strategy") == "jump" and (perf["phases"].get("resume_jump") or {}).get("arrived") == 1
              and (perf["phases"]["resume_jump"]["calls"] or 0) > 0 and perf["phases"]["resume_walk"]["turns"] == 0
              and ck["resume_segments"][-1].get("nav_strategy") == "jump" and ck["query"] == q and ck["rules_version"] == p5f.RULES_VERSION,
              (perf.get("nav_strategy"), perf["phases"].get("resume_jump"), ck["resume_segments"][-1]))
        # default = walk (byte-for-byte the p4 behaviour)
        sim_w = sim_at(total, query=q)
        sim_w.goto(1)
        res_w, rd_w = p5f_resume(runs / rid, td / f"w_{rid}", sim_w, nav=None)
        ck_w, perf_w = jl(rd_w / "checkpoint.json"), jl(rd_w / "perf.json")["segments"][-1]
        check(f"I4 {q}：默认（不加开关）仍是原有逐页翻页：{nxt - 1} 次「下一页」、0 次填写 / 回车，perf 与断点不出现 nav_strategy",
              ck_w["pages_completed"] == done + [nxt] and sim_w.count("fill") == 0 and sim_w.count("press") == 0
              and perf_w["phases"]["resume_walk"]["turns"] == nxt - 1 and "resume_jump" not in perf_w["phases"]
              and "nav_strategy" not in perf_w and "nav_strategy" not in ck_w["resume_segments"][-1]
              and not (rd_w / f"resume_jump_{nxt:03d}.json").exists(),
              (ck_w["pages_completed"], perf_w["phases"]["resume_walk"]))
        same = jl(rd / "pages" / f"page_{nxt:03d}.json").get("final_data_sku_count") == jl(rd_w / "pages" / f"page_{nxt:03d}.json").get("final_data_sku_count")
        ids_j = sorted({o["jd_product_id"] for o in jl(rd / "occurrences.json") if int(o.get("page") or 0) == nxt})
        ids_w = sorted({o["jd_product_id"] for o in jl(rd_w / "occurrences.json") if int(o.get("page") or 0) == nxt})
        PERF.append({"case": f"p5f {q} → {nxt}", "jump_calls": perf["phases"]["resume_jump"]["calls"],
                     "walk_calls": perf_w["phases"]["resume_walk"]["calls"], "walk_turns": perf_w["phases"]["resume_walk"]["turns"],
                     "total_calls_jump": perf["totals"]["calls"], "total_calls_walk": perf_w["totals"]["calls"]})
        check(f"I5 {q}：跳转与逐页翻页采到的第 {nxt} 页完全相同（商品 ID 集合与卡位数一致）", ids_j == ids_w and ids_j and same,
              (len(ids_j), len(ids_w)))
        # fallback: no pager input
        sim_f = sim_at(total, query=q, input_count=0)
        sim_f.goto(1)
        res_f, rd_f = p5f_resume(runs / rid, td / f"f_{rid}", sim_f, nav="jump")
        ck_f, jr_f, perf_f = jl(rd_f / "checkpoint.json"), jl(rd_f / f"resume_jump_{nxt:03d}.json"), jl(rd_f / "perf.json")["segments"][-1]
        check(f"I6 {q}：分页栏没有输入框 → 确认页面正常后安全回退逐页翻页，仍到第 {nxt} 页；perf 同时记录跳转尝试（回退）与回退的翻页开销",
              jr_f["outcome"] == jump.FALLBACK and ck_f["pages_completed"] == done + [nxt]
              and perf_f["phases"]["resume_jump"]["fallback_walk"] == 1 and perf_f["phases"]["resume_walk"]["turns"] == nxt - 1
              and old_evidence(rd_f, done) == base, (jr_f.get("outcome"), ck_f["pages_completed"]))
        # jump-only (acceptance tests): the same no-input page → pause, never walk
        sim_o = sim_at(total, query=q, input_count=0)
        sim_o.goto(1)
        res_o, rd_o = p5f_resume(runs / rid, td / f"o_{rid}", sim_o, nav="jump-only")
        ck_o, jr_o = jl(rd_o / "checkpoint.json"), jl(rd_o / f"resume_jump_{nxt:03d}.json")
        turns_o = sorted(rd_o.glob("resume_turn_*.json"))
        check(f"I6b {q}：--nav-strategy jump-only，跳页不成功（无输入框，页面已确认正常）→ 安全暂停，不逐页翻页"
              f"（0 次点击下一页、无新 resume_turn），确认页仍是 {done_n} 页、下一页仍是 {nxt}，原有证据不变",
              jr_o["outcome"] == jump.FALLBACK and ck_o["pages_completed"] == done and ck_o["next_page_to_collect"] == nxt
              and sim_o.count("click") == 0 and len(turns_o) == len(list((runs / rid).glob("resume_turn_*.json")))
              and old_evidence(rd_o, done) == base and any("fallback_refused" in str(x) for x in (ck_o.get("page_failures") or [])
                                                          + [json.dumps(jl(rd_o / "coverage.json"), ensure_ascii=False)]),
              (jr_o.get("outcome"), ck_o["pages_completed"], sim_o.count("click"), len(turns_o)))
        sim_o2 = sim_at(total, query=q, mutate_actions=True)
        sim_o2.goto(1)
        res_o2, rd_o2 = p5f_resume(runs / rid, td / f"o2_{rid}", sim_o2, nav="jump-only")
        ck_o2 = jl(rd_o2 / "checkpoint.json")
        check(f"I6c {q}：--nav-strategy jump-only 正常页面：与 jump 相同，直达第 {nxt} 页并采集该页（0 次点击下一页）",
              ck_o2["pages_completed"] == done + [nxt] and jl(rd_o2 / f"resume_jump_{nxt:03d}.json")["outcome"] == jump.ARRIVED
              and old_evidence(rd_o2, done) == base, (ck_o2["pages_completed"],))
        # stop: verification right after Enter
        sim_s = sim_at(total, query=q, risk_after_jump="captcha")
        sim_s.goto(1)
        res_s, rd_s = p5f_resume(runs / rid, td / f"s_{rid}", sim_s, nav="jump")
        ck_s, cov_s = jl(rd_s / "checkpoint.json"), jl(rd_s / "coverage.json")
        check(f"I7 {q}：跳转后出现京东安全验证 → 立即停止（SEARCH_RESTRICTED），确认页仍是 {done_n} 页、下一页仍是 {nxt}，原有证据不变，run 可续采",
              ck_s["pages_completed"] == done and ck_s["next_page_to_collect"] == nxt and old_evidence(rd_s, done) == base
              and (cov_s.get("completeness") or {}).get("stop_reason") == "SEARCH_RESTRICTED"
              and (cov_s.get("completeness") or {}).get("restricted") and sim_s.count("click") == 0,
              (ck_s["pages_completed"], (cov_s.get("completeness") or {}).get("stop_reason")))
        # countdown during the jump
        sim_c = sim_at(total, query=q)
        sim_c.goto(1)
        orig = sim_c.run

        def run_c(args: list[str], *, timeout: int = 120, _o=orig, _s=sim_c) -> dict[str, Any]:
            if args and args[0] == "evaluate" and args[3] in (jump.JUMP_PROBE_JS, jump.BOTH_JS):
                _s.refuse_all_evals = True
            return _o(args, timeout=timeout)
        sim_c.run = run_c
        res_c, rd_c = p5f_resume(runs / rid, td / f"c_{rid}", sim_c, nav="jump")
        ck_c, cov_c = jl(rd_c / "checkpoint.json"), jl(rd_c / "coverage.json")
        check(f"I8 {q}：跳转中出现持续倒计时（严格读取一直被拒绝）→ 安全暂停 BSK_OBSERVATION_STALE，确认页不变，不新建 run、不从第 1 页重采",
              (cov_c.get("completeness") or {}).get("stop_reason") == bsk.BSK_OBSERVATION_STALE and ck_c["pages_completed"] == done
              and ck_c["next_page_to_collect"] == nxt and old_evidence(rd_c, done) == base and sim_c.count("fill") == 0,
              ((cov_c.get("completeness") or {}).get("stop_reason"), ck_c["pages_completed"]))
    # deep breakpoint: a synthetic 25-page run (sim) — the walk 1→26 does not fit one 330 s segment, the jump does
    q = spt.QUERY
    sim0 = sim_at(28, query=q)
    sim0.goto(1)
    root = td / "deep"
    saved = (p5f.COLLECT_ROOT, p5f.bsk_rt.BskClient, p5f.bsk_rt.check_prereqs)
    p5f.COLLECT_ROOT = root
    p5f.bsk_rt.BskClient = lambda exe=None: sim0
    p5f.bsk_rt.check_prereqs = lambda client: {"daemon_ready": True, "browsers_list": [{"instance_id": "2636aa80"}]}
    try:
        r0 = p5f.run_collect_all(query=q, max_pages=60, search_timeout_seconds=1800, backend=p5f.BACKEND_BSK,
                                 bsk_exe=Path("fake-bsk"), reuse_search_tab=False, segment_pages=25)
    finally:
        (p5f.COLLECT_ROOT, p5f.bsk_rt.BskClient, p5f.bsk_rt.check_prereqs) = saved
    rd0 = Path(r0["run_dir"])
    ck0 = jl(rd0 / "checkpoint.json")
    sim_w = sim_at(28, query=q)
    sim_w.goto(1)
    _, rdw = p5f_resume(rd0, td / "deep_w", sim_w, nav=None, segment_seconds=330)
    ckw, covw = jl(rdw / "checkpoint.json"), jl(rdw / "coverage.json")
    sim_j = sim_at(28, query=q)
    sim_j.goto(1)
    _, rdj = p5f_resume(rd0, td / "deep_j", sim_j, nav="jump", segment_seconds=330)
    ckj = jl(rdj / "checkpoint.json")
    check("I9 深断点（25 页后续采第 26 页，330 秒分段）：逐页翻页预计超时 → SEGMENT_RESUME_TOO_DEEP 且没有打开浏览器；分页跳转可在同一分段内到达并采集第 26 页",
          ck0["pages_completed"] == list(range(1, 26)) and (covw.get("completeness") or {}).get("stop_reason") == p5f.STOP_SEGMENT_RESUME_TOO_DEEP
          and not sim_w.calls and ckw["pages_completed"] == list(range(1, 26))
          and ckj["pages_completed"] == list(range(1, 27)) and sim_j.count("click") == 0,
          ((covw.get("completeness") or {}).get("stop_reason"), len(sim_w.calls), ckj["pages_completed"][-3:]))


# ====================================================================== P: entry + run pointer (third line copy)
def case_pointer(td: Path, src: Path) -> None:
    rpt = load("pj_run_pointer", HERE / "p5_run_pointer_test.py")
    se, p5p_ = rpt.se, rpt.p5p
    p5f_ = rpt.p5f
    sims: dict[str, JumpSim] = {}

    class JEnv(rpt.Env):
        def collect(self, t: dict[str, Any], *, browser: str, max_pages: int, timeout_s: int, log_dir: Path,
                    focus_window: bool = True, resume_run_id: str | None = None, segment_pages: int | None = None,
                    segment_seconds: int | None = None, owner_tag: str | None = None, **kw: Any) -> dict[str, Any]:
            sku = t["business_sku"]
            if sku not in sims:
                return super().collect(t, browser=browser, max_pages=max_pages, timeout_s=timeout_s, log_dir=log_dir,
                                       focus_window=focus_window, resume_run_id=resume_run_id, segment_pages=segment_pages,
                                       segment_seconds=segment_seconds, owner_tag=owner_tag, **kw)
            self.calls.append({"sku": sku, "resume": resume_run_id, "owner_tag": owner_tag, "nav": kw.get("nav_strategy")})
            sim = sims[sku]
            saved = (p5f_.bsk_rt.BskClient, p5f_.bsk_rt.check_prereqs)
            p5f_.bsk_rt.BskClient = lambda exe=None: sim
            p5f_.bsk_rt.check_prereqs = lambda client: {"daemon_ready": True, "browsers_list": [{"instance_id": "2636aa80"}]}
            try:
                res = p5f_.run_collect_all(query=t["search_query"], max_pages=max_pages, search_timeout_seconds=timeout_s,
                                           resume_run_id=resume_run_id, backend=p5f_.BACKEND_BSK, bsk_exe=Path("fake-bsk"),
                                           reuse_search_tab=False, segment_pages=segment_pages, segment_seconds=segment_seconds,
                                           owner_tag=owner_tag, nav_strategy=kw.get("nav_strategy"))
            finally:
                p5f_.bsk_rt.BskClient, p5f_.bsk_rt.check_prereqs = saved
            return {"run_dir": res["run_dir"], "exit_code": 0 if res.get("ok") else 1, "owner_tag": owner_tag, "elapsed_s": 0.0}

    rpt.Env = JEnv
    R = rpt.Real(td, src)
    env, jd = R.env, R.jd
    runs0 = {r: tree(src / "artifacts" / "collect_all_runs" / r) for r in (R_786, R_BJ)}

    def resume(nav: str | None = "jump") -> dict[str, Any]:
        return se.cmd_resume(argparse.Namespace(job=jd.name, browser=None, confirm_jd_ok=True, discard_interrupted=False,
                                                fresh_retry=None, nav_strategy=nav))

    def ev(rd: Path, done: list[int]) -> dict[str, Any]:
        return old_evidence(rd, done)

    try:
        # B913AC: takeover 78644f (R2), then resume with the jump
        R.reset()
        env.takeover(jd.name, "B913AC", run=R_786, execute=True)
        env.undefer(jd.name, "B913AC")
        env.defer(jd.name, "BJ02A1C")
        base = ev(env.runs / R_786, list(range(1, 11)))
        cand0 = (R.bd / "skus" / "B913AC" / "batch_candidates_sku.json").read_bytes()
        sims["B913AC"] = sim_at(14, query="B913AC")
        sims["B913AC"].goto(1)
        env.calls.clear()
        out = resume()
        e = R.e("B913AC")
        ck = jl(env.runs / R_786 / "checkpoint.json")
        check("P1 B913AC（有效 run 78644f，10 页 / 561 商品）：PR resume --nav-strategy jump 续同一个 run，经分页栏直达第 11 页；"
              "有效 run 不变、不新建尝试、不 fresh_retry；原 10 页证据逐字节不变",
              env.calls and all(c["resume"] == R_786 and c["nav"] == "jump" for c in env.calls) and e["p5f_run_id"] == R_786
              and not e.get("attempt_in_progress") and ck["pages_completed"][:11] == list(range(1, 12))
              and jl(env.runs / R_786 / "resume_jump_011.json")["outcome"] == jump.ARRIVED
              and ev(env.runs / R_786, list(range(1, 11))) == base,
              (env.calls, e.get("p5f_run_id"), e.get("status"), ck.get("pages_completed")))
        n = 0
        while R.e("B913AC")["status"] not in (p5p_.ST_COMPLETE,) and n < 4 and not R.ck().get("stop_reason"):
            se.cmd_run(argparse.Namespace(job=jd.name, browser=None, confirm_jd_ok=True, nav_strategy="jump"))
            n += 1
        e = R.e("B913AC")
        rep = R.report()[0]["B913AC"]
        check("P2 B913AC 续采到最后一页（第 14 页「下一页」不可用）：同一 run 完整结束（COMPLETE 14 页），报告商品数 = 该 run 去重数，"
              "561 个原有商品全部保留；后续分段已在第 12 页，不再跳转",
              e["status"] == p5p_.ST_COMPLETE and e["p5f_run_id"] == R_786 and e["pages_confirmed"] == 14
              and "确认 14 页" in str(rep.get("pages")) and (env.runs / R_786 / "resume_jump_011.json").exists(),
              (e["status"], e.get("pages_confirmed"), rep.get("pages"), R.ck().get("stop_reason")))
        # B913AC: the jump meets a verification page → STOPPED_ACCESS, pointer and candidates unchanged
        R.reset()
        env.takeover(jd.name, "B913AC", run=R_786, execute=True)
        env.undefer(jd.name, "B913AC")
        env.defer(jd.name, "BJ02A1C")
        cand0 = (R.bd / "skus" / "B913AC" / "batch_candidates_sku.json").read_bytes()
        sims["B913AC"] = sim_at(14, query="B913AC", risk_after_jump="captcha")
        sims["B913AC"].goto(1)
        env.calls.clear()
        resume()
        e = R.e("B913AC")
        d = se.describe(jd)
        check("P3 跳转后出现京东安全验证：本批立即停止（STOPPED_ACCESS），有效 run 仍是 78644f、确认 10 页、候选文件逐字节不变；"
              "没有 Attempt Run、没有 fresh_retry，下一步须用户本人处理",
              e["status"] == p5p_.ST_STOPPED and e["p5f_run_id"] == R_786 and e["pages_confirmed"] == 10
              and not e.get("attempt_in_progress") and d["next_step"] == "ASK_USER_THEN_RESUME"
              and (R.bd / "skus" / "B913AC" / "batch_candidates_sku.json").read_bytes() == cand0
              and ev(env.runs / R_786, list(range(1, 11))) == base and len(env.calls) == 1,
              (e["status"], e.get("p5f_run_id"), e.get("pages_confirmed"), d.get("next_step"), env.calls))
        # BJ02A1C: 3ac23c (4 pages) → page 5
        R.reset()
        env.defer(jd.name, "B913AC")
        base_bj = ev(env.runs / R_BJ, [1, 2, 3, 4])
        sims["BJ02A1C"] = sim_at(7, query="BJ02A1C")
        sims["BJ02A1C"].goto(1)
        env.calls.clear()
        resume()
        e = R.e("BJ02A1C")
        ck = jl(env.runs / R_BJ / "checkpoint.json")
        check("P4 BJ02A1C（3ac23c，4 页 / 239 商品）：续同一个 run，经分页栏直达第 5 页；原 4 页证据逐字节不变，有效 run 不变",
              env.calls and env.calls[0]["resume"] == R_BJ and e["p5f_run_id"] == R_BJ and ck["pages_completed"][:5] == [1, 2, 3, 4, 5]
              and jl(env.runs / R_BJ / "resume_jump_005.json")["outcome"] == jump.ARRIVED and ev(env.runs / R_BJ, [1, 2, 3, 4]) == base_bj,
              (env.calls, e.get("p5f_run_id"), ck.get("pages_completed")))
        # default command (no switch): the walk, exactly as before
        R.reset()
        env.defer(jd.name, "B913AC")
        sims["BJ02A1C"] = sim_at(7, query="BJ02A1C")
        sims["BJ02A1C"].goto(1)
        env.calls.clear()
        resume(nav=None)
        check("P5 不加 --nav-strategy：BJ02A1C 照旧逐页翻页到第 5 页（0 次填写 / 回车），没有 resume_jump 文件",
              sims["BJ02A1C"].count("fill") == 0 and sims["BJ02A1C"].count("press") == 0 and env.calls[0]["nav"] is None
              and not (env.runs / R_BJ / "resume_jump_005.json").exists()
              and jl(env.runs / R_BJ / "checkpoint.json")["pages_completed"][:5] == [1, 2, 3, 4, 5], env.calls)
        # v4.2.3-p5: a job planned with --nav-strategy jump uses the jump without the command switch
        R.reset()
        env.defer(jd.name, "B913AC")
        jj = jl(jd / "job.json"); jj["nav_strategy"] = "jump"; (jd / "job.json").write_text(json.dumps(jj, ensure_ascii=False), encoding="utf-8")
        sims["BJ02A1C"] = sim_at(7, query="BJ02A1C")
        sims["BJ02A1C"].goto(1)
        env.calls.clear()
        resume(nav=None)
        d = se.describe(jd)
        check("P5b 任务规划时选了 jump（job.json）：恢复命令不加开关也用跳页直达第 5 页；结果里显示任务设置",
              env.calls and env.calls[0]["nav"] == "jump" and (env.runs / R_BJ / "resume_jump_005.json").exists()
              and d.get("settings") == {"scan_profile": "p4", "nav_strategy": "jump"}, (env.calls, d.get("settings")))
        R.reset()
        env.defer(jd.name, "B913AC")
        jj = jl(jd / "job.json"); jj["nav_strategy"] = "jump"; (jd / "job.json").write_text(json.dumps(jj, ensure_ascii=False), encoding="utf-8")
        sims["BJ02A1C"] = sim_at(7, query="BJ02A1C")
        sims["BJ02A1C"].goto(1)
        env.calls.clear()
        resume(nav="walk")
        check("P5c 命令里的 --nav-strategy walk 优先于任务设置：逐页翻页，0 次填写 / 回车",
              env.calls and env.calls[0]["nav"] in (None, "walk") and sims["BJ02A1C"].count("fill") == 0
              and not (env.runs / R_BJ / "resume_jump_005.json").exists(), env.calls)
        R.reset()
    finally:
        env.close()
    check("P6 源 Runtime 只读：78644f / 3ac23c 的哈希在测试前后一致",
          runs0 == {r: tree(src / "artifacts" / "collect_all_runs" / r) for r in (R_786, R_BJ)})


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--real-runtime", type=Path, default=Path(os.environ.get("PR_REAL_RUNTIME") or DEFAULT_REAL))
    a = ap.parse_args()
    spt.quiet = lambda *x, **k: None
    try:
        case_machine()
    except BaseException as exc:  # noqa: BLE001
        check("case_machine 崩溃", False, "".join(traceback.format_exception(exc))[-2000:])
    src = a.real_runtime
    if (src / "artifacts" / "collect_all_runs" / R_786).is_dir():
        for name, fn in (("case_p5f", case_p5f), ("case_pointer", case_pointer)):
            with tempfile.TemporaryDirectory(dir=os.environ.get("PR_TEST_TMP"), ignore_cleanup_errors=True) as td:
                try:
                    fn(Path(td), src)
                except BaseException as exc:  # noqa: BLE001
                    check(f"{name} 崩溃", False, "".join(traceback.format_exception(exc))[-2500:])
    else:
        check(f"真实数据源不存在：{src}（用 --real-runtime 指定）", False, src)
    print("离线性能对照（JumpSim 虚拟时钟；调用数为 BrowserSkill 命令数）：")
    for p in PERF:
        print("  " + json.dumps(p, ensure_ascii=False))
    for name, ok, detail in RESULTS:
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  :: {detail}"))
    n_ok = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"P5_PAGE_JUMP_TEST {n_ok}/{len(RESULTS)}")
    return 0 if n_ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
