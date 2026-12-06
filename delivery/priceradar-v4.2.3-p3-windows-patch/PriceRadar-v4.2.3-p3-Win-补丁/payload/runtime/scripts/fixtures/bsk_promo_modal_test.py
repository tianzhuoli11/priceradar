"""
v4.2.3-p2 offline regression: bounded waiting for an ordinary, self-closing JD promo popup (coupon modal) that
invalidates BrowserSkill 0.6.0 strict observations. Real evidence: Windows run 20261203T102936Z_collect_d4e18b,
page 3, scroll pass 2 (real_bsk060_promo_modal_page3_20261203.json). No browser, no BrowserSkill, no JD.

  python scripts/fixtures/bsk_promo_modal_test.py

Everything writes into a temporary directory (p5f COLLECT_ROOT is redirected); artifacts/ is never touched.

FakePromo extends the v4.2.3-p1 FakeBsk060 (strict contexts: one action per context, consumed / superseded
contexts refused) with a virtual clock: every command costs virtual time, `wait-ms N` advances it by N, and a
popup can appear when a given state read is dispatched and disappear D ms later. While it is up its countdown
ticks once per second; the popup layer (and its tick) is compared on every strict evaluate — exactly like BSK,
which always compares modal layers, also with --depends-on.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SCRIPTS = Path(os.environ.get("PR_SCRIPTS_DIR") or HERE.parent)
sys.path.insert(0, str(SCRIPTS))


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


t1 = _load("t_p1_stale", HERE / "bsk_observation_stale_test.py")  # reuses its modules, REAL p1 replies, FakeBsk060
bsk, p5f, p5p, band = t1.bsk, t1.p5f, t1.p5p, t1.band
P3 = json.loads((HERE / "real_bsk060_promo_modal_page3_20261203.json").read_text(encoding="utf-8"))
QUERY = t1.QUERY
assert P3["query"] == QUERY
OK, ERR = t1.OK, t1.ERR
DEP = t1.DEP

# Observation texts. "promo": the REAL resync observation of page 3 (layers 2, L1 modal; its visible part shows
# only header items — no promo words). "promo_text": a coupon modal whose own text is visible.
NO_MODAL_TEXT = P3["sync_1_data"]["observation"]["text"]
MODAL_TEXT = {
    "promo": P3["resync_data"]["observation"]["text"],
    "promo_text": ("@vom 1\n@view 1534x800\n@layers 2 focus=L1\nL1 modal cover=100%\n  dialog\n"
                   "    StaticText \"¥ 80 无门槛·折上9.5折 仅可购买卫浴洁具商品\"\n    StaticText \"00:29:55后失效\"\n"
                   "    @e1 button \"立即使用\"\n    StaticText \"1 秒后自动关闭\"\nL2 page\n  RootWebArea \"B913A1S - 商品搜索 - 京东\""),
    "verify": ("@vom 1\n@view 1534x800\n@layers 2 focus=L1\nL1 modal cover=100%\n  dialog \"安全验证\"\n"
               "    StaticText \"请拖动下方滑块完成拼图\"\nL2 page\n  RootWebArea \"京东\""),
    "plain": ("@vom 1\n@view 1534x800\n@layers 2 focus=L1\nL1 modal cover=60%\n  dialog\n    img\n    @e1 button\n"
              "L2 page\n  RootWebArea \"B913A1S - 商品搜索 - 京东\""),
}


def modal_refusal(kind: str) -> dict[str, Any]:
    if kind in ("promo", "promo_text"):
        return copy.deepcopy(P3["evaluate_2_refusal_data"])  # REAL: the countdown 00:29:56 → 00:29:55
    d = copy.deepcopy(P3["evaluate_2_refusal_data"])
    if kind == "verify":
        ex = [{"change": "added", "part": "region", "role": "dialog", "name": "安全验证 请拖动下方滑块完成拼图"}]
    else:  # an unrecognisable animated layer
        ex = [{"change": "changed", "part": "region", "role": "img", "field": "bounds"}]
    d["data"]["observed_change"] = {"change": "changed", "part": "region", "role": "generic", "scope": "dependency",
                                    "phase": "decision", "field": "bounds"}
    d["data"]["observed_changes"] = {"added": 1, "changed": 1, "removed": 0, "examples": ex}
    return d


COST = {"cooperate wait": 50, "cooperate sync": 400, "tab list": 50, "read": 40, "evaluate": 100}


class FakePromo(t1.FakeBsk060):
    """popup: {"at_eval": k, "duration": ms, "kind": promo|promo_text|verify|plain, "phase": ms, "ticks": bool}"""

    def __init__(self, *, popup: dict[str, Any] | None = None, goods_at: set[int] | None = None,
                 values: list[dict[str, Any]] | None = None, url_at_ms: tuple[int, str] | None = None, **kw: Any):
        super().__init__(**kw)
        self.url = t1.TARGET
        self.clock = 0
        self.popup = dict(popup) if popup else None
        self.appear: int | None = None
        self.goods_at = goods_at or set()
        self.goods = 0
        self.values = list(values or [dict(t1.STATE)])
        self.url_at_ms = url_at_ms
        self.waits: list[int] = []
        self.sync_ctx: list[str] = []

    def modal(self) -> str | None:
        p = self.popup
        if not p or self.appear is None:
            return None
        return p["kind"] if self.appear <= self.clock < self.appear + p["duration"] else None

    def snap(self) -> dict[str, Any]:
        m = self.modal()
        ticks = m and (self.popup or {}).get("ticks", m != "verify")
        tick = (self.clock - self.appear + int(self.popup.get("phase", 0))) // 1000 if ticks else None
        return {"modal": m, "tick": tick, "goods": self.goods}

    def run(self, args: list[str], *, timeout: int = 120) -> dict[str, Any]:
        k = " ".join(args[:2]) if args[0] in ("cooperate", "tab") else args[0]
        self.clock += COST.get(k, 0)
        if self.url_at_ms and self.clock >= self.url_at_ms[0]:
            self.url = self.url_at_ms[1]
        if args[0] == "wait-ms":
            self.calls.append(list(args))
            self.waits.append(int(args[1]))
            self.clock += int(args[1])
            return self._res(args, OK, {"waited_ms": int(args[1])})
        if args[:2] == ["cooperate", "sync"]:
            self.calls.append(list(args))
            self.syncs += 1
            kind, data = self._take("sync")
            if kind == OK and data is None:
                self.ctx_n += 1
                ctx, obs = f"ctx-{self.ctx_n}", f"obs-{self.ctx_n}"
                self.contexts[ctx] = self.snap()
                self.latest_ctx = ctx
                self.sync_ctx.append(ctx)
                m = self.modal()
                data = {"tab_id": 794581439, "context_id": ctx, "observation_id": obs, "control_policy": "strict",
                        "kind": "baseline", "state": {"mode": "ready"}, "activity": [],
                        "observation": {"observation_id": f"vom-{self.ctx_n}",
                                        "text": MODAL_TEXT[m] if m else NO_MODAL_TEXT}}
            return self._res(args, kind, data)
        if args[0] == "evaluate" and args[3] == bsk.EXTRACT_STATE_JS:
            self.calls.append(list(args))
            return self._extract(args)
        return super().run(args, timeout=timeout)

    def _extract(self, args: list[str]) -> dict[str, Any]:
        ctx = (self._val(args, "--context") or [None])[0]
        if not ctx or ctx not in self.contexts or ctx != self.latest_ctx or ctx in self.consumed:
            return self._res(args, ERR, {"code": "permission_denied", "message": "stale or consumed strict context",
                                         "data": {"reason": "control_context_invalid", "effect_state": "none"}})
        self.consumed.add(ctx)
        idx = self.extract_n
        self.extract_n += 1
        if self.popup and self.popup.get("at_eval") == idx:
            self.appear = self.clock
        if idx in self.goods_at:
            self.goods += 1
        base, cur = self.contexts[ctx], self.snap()
        if cur["goods"] != base["goods"]:
            return self._res(args, ERR, copy.deepcopy(P3["evaluate_1_refusal_data"]))  # REAL lazy-load refusal
        if (cur["modal"], cur["tick"]) != (base["modal"], base["tick"]):
            return self._res(args, ERR, modal_refusal(cur["modal"] or base["modal"]))
        v = self.values.pop(0) if len(self.values) > 1 else self.values[0]
        return self._res(args, OK, {"value": dict(v, url=v.get("url") or self.url)})


RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond: Any, detail: Any = "") -> None:
    RESULTS.append((name, bool(cond), "" if cond else str(detail)[:600]))


class guard(t1.guard):
    def __exit__(self, et, ev, tb) -> bool:
        if et is not None:
            import traceback
            check(f"case block {self.n} 崩溃", False, "".join(traceback.format_exception(et, ev, tb))[-700:])
        return True


def rss(c: FakePromo, **kw: Any) -> dict[str, Any]:
    return bsk.read_search_state(c, "ayhr", query=QUERY, dependency=DEP, **kw)


def ctx_flags(c: FakePromo) -> list[str | None]:
    return [t1.flag(a, "--context") for a in c.extract_evals()]


def no_unsafe(c: FakePromo) -> bool:
    return (not c.navs() and c.scrolls() == 0 and not any(a[0] in ("click", "navigate", "reload", "press", "key")
                                                          for a in c.calls)
            and not any("--unverified" in a for a in c.calls)
            and all(t1.flag(a, "--policy") == "strict" and "--settle" in a
                    for a in c.calls[1:] if a[:2] == ["cooperate", "sync"]) and len(set(ctx_flags(c))) == len(ctx_flags(c)))


def runtime_cases() -> None:
    with guard("R0"):
        w = {"ok": False}
        c1 = bsk.classify_page_interference(P3["resync_data"]["observation"]["text"], [{**w, "data": P3["evaluate_2_refusal_data"]}])
        c0 = bsk.classify_page_interference(P3["resync_data"]["observation"]["text"], [{**w, "data": P3["evaluate_1_refusal_data"]}])
        cs = bsk.classify_page_interference(P3["sync_1_data"]["observation"]["text"], [])
        check("00a 真实第3页：重新同步观察 @layers 2 / L1 modal + 第二次拒绝（倒计时 00:29:56→00:29:55、无门槛、立即使用、自动关闭）→ promo_modal",
              c1["verdict"] == "promo_modal" and c1["layers"] == 2 and c1["countdown"] and {"无门槛", "立即使用", "后失效"} <= set(c1["promo_hits"])
              and not c1["risk_hits"], c1)
        check("00b 仅凭 @layers 2（无促销字样）不认定为广告 → modal_unknown；正常页 @layers 1 → no_modal",
              c0["verdict"] == "modal_unknown" and cs["verdict"] == "no_modal" and cs["layers"] == 1, (c0["verdict"], cs["verdict"]))
        cv = bsk.classify_page_interference(MODAL_TEXT["verify"], [])
        mix = bsk.classify_page_interference(MODAL_TEXT["promo_text"].replace("立即使用", "安全验证"), [])
        lg = bsk.classify_page_interference(MODAL_TEXT["promo_text"].replace("立即使用", "请登录后领取"), [])
        nm = bsk.classify_page_interference(NO_MODAL_TEXT, [{**w, "data": P3["evaluate_2_refusal_data"]}])
        check("00c 验证码/滑块/登录字样（哪怕同时有优惠券字样）一律判为 risk，绝不等待；没有弹层时促销字样也不进入等待",
              cv["verdict"] == "risk" and mix["verdict"] == "risk" and lg["verdict"] == "risk" and nm["verdict"] == "no_modal",
              (cv["verdict"], mix["verdict"], lg["verdict"], nm["verdict"]))

    # 1. popup closes by itself within 3 s
    with guard("R1"):
        c = FakePromo(popup={"at_eval": 0, "duration": 2500, "kind": "promo_text"})
        r = rss(c)
        rec = r["recovery"]
        check("01 优惠券弹窗 3 秒内自然消失：一轮恢复成功（等待 3000ms，读取 2 次），不进入第二轮",
              r["ok"] and r["recovered"] and c.waits == [3000] and rec["rounds"] == 1 and rec["recovery_reads"] == 1
              and rec["outcome"] == "recovered" and len(c.extract_evals()) == 2, (c.waits, rec))

    # 2. popup closes after ~5 s
    with guard("R2"):
        c = FakePromo(popup={"at_eval": 0, "duration": 5000, "kind": "promo_text"})
        r = rss(c)
        rec = r["recovery"]
        check("02 优惠券弹窗约 5 秒后自然消失：第一轮确认为促销弹窗（不在弹窗在场时读取），第二轮短轮询，弹窗消失后读取成功",
              r["ok"] and r["recovered"] and c.waits == [3000, 1250] and rec["rounds"] == 2 and rec["recovery_reads"] == 1
              and rec["outcome"] == "recovered_after_promo_wait" and len(c.extract_evals()) == 2
              and [p["verdict"] for p in rec["page_states"]] == ["promo_modal", "no_modal"], (c.waits, rec))
        check("02b 弹窗消失后重新核对 URL（仍是本关键词搜索页）与控制权，再读取", [a["stage"] for a in r["attempts"]][-4:]
              == ["promo_resync", "task_tab_check", "evaluate_3"][-3:] or [a["stage"] for a in r["attempts"]][-3:]
              == ["promo_resync", "task_tab_check", "evaluate_3"], [a["stage"] for a in r["attempts"]])
        # the REAL page-3 sequence: lazy-load refusal, popup layer whose visible text has no promo words,
        # re-read refused by the popup's own countdown, popup closes ~1 s later
        c = FakePromo(goods_at={0}, popup={"at_eval": 0, "duration": 5000, "kind": "promo", "phase": 500})
        r = rss(c)
        st = [a["stage"] for a in r["attempts"]]
        e2 = next(a for a in r["attempts"] if a["stage"] == "evaluate_2")
        check("02c 真实第3页序列重放：懒加载拒绝 → 3 秒 → 弹层性质未知仍读 1 次 → 被倒计时拒绝（真实原文）→ 确认为促销弹窗 → 等其消失 → 读取成功",
              r["ok"] and r["recovered"] and st.count("evaluate_2") == 1 and st.count("evaluate_3") == 1
              and e2["raw"]["data"] == P3["evaluate_2_refusal_data"] and c.waits == [3000, 1250]
              and [p["verdict"] for p in r["recovery"]["page_states"]] == ["modal_unknown", "promo_modal", "no_modal"],
              (st, c.waits, r["recovery"]["page_states"] if r.get("recovery") else None))

    # 3. countdown keeps running past the 8 s budget
    with guard("R3"):
        c = FakePromo(popup={"at_eval": 0, "duration": 60000, "kind": "promo_text"})
        r = rss(c)
        rec = r["recovery"]
        check("03 倒计时持续超过 8 秒：PROMO_MODAL_TIMEOUT 安全暂停；额外等待合计正好 8000ms（3000+4×1250），弹窗在场时不读取",
              not r["ok"] and r["stop_reason"] == bsk.PROMO_MODAL_TIMEOUT and sum(c.waits) == 8000 == rec["wait_total_ms"]
              and c.waits[0] == 3000 and max(c.waits[1:]) <= 1250 and rec["rounds"] == 2 and rec["recovery_reads"] == 0
              and len(c.extract_evals()) == 1 and rec["outcome"] == "promo_modal_still_up" and no_unsafe(c), (c.waits, rec))
        c = FakePromo(goods_at={0}, popup={"at_eval": 0, "duration": 60000, "kind": "promo", "phase": 500})
        r = rss(c)
        check("03b 真实弹层文字（无促销字样）持续 >8 秒：仍以 PROMO_MODAL_TIMEOUT 暂停，总读取 ≤ 3 次，等待 ≤ 8 秒",
              not r["ok"] and r["stop_reason"] == bsk.PROMO_MODAL_TIMEOUT and sum(c.waits) <= 8000
              and len(c.extract_evals()) <= 3 and r["recovery"]["recovery_reads"] <= 2, (c.waits, r.get("stop_reason")))
        check("03c PROMO_MODAL_TIMEOUT 属于控制停止集合（→ PAUSED），中文说明为促销弹窗、未点击/未关闭，不是验证或「未取得控制权」",
              bsk.PROMO_MODAL_TIMEOUT in bsk.BSK_CONTROL_STOP_REASONS and "促销弹窗" in bsk.BSK_CONTROL_STOP_ZH[bsk.PROMO_MODAL_TIMEOUT]
              and "未关闭" in bsk.BSK_CONTROL_STOP_ZH[bsk.PROMO_MODAL_TIMEOUT] and "未取得" not in bsk.BSK_CONTROL_STOP_ZH[bsk.PROMO_MODAL_TIMEOUT], "")

    # 4. ordinary lazy loading
    with guard("R4"):
        c = FakePromo(goods_at={0})
        r = rss(c)
        check("04 普通商品懒加载导致观察失效：等待 3 秒 + 一次同步恢复，不进入促销等待", r["ok"] and r["recovered"]
              and c.waits == [3000] and r["recovery"]["rounds"] == 1 and r["recovery"]["page_states"][0]["verdict"] == "no_modal", c.waits)
        c = FakePromo(goods_at={0, 1})
        r = rss(c)
        check("04b 商品区持续变化（无弹窗）：BSK_OBSERVATION_STALE，只等 3 秒，不使用 5 秒促销预算", not r["ok"]
              and r["stop_reason"] == bsk.BSK_OBSERVATION_STALE and c.waits == [3000] and len(c.extract_evals()) == 2, (r.get("stop_reason"), c.waits))
        c = FakePromo(popup={"at_eval": 0, "duration": 60000, "kind": "plain", "phase": 500})
        r = rss(c)
        check("04c 无法确定性质的弹层（无促销/验证字样）持续变化：BSK_OBSERVATION_STALE 立即暂停，不进入促销等待",
              not r["ok"] and r["stop_reason"] == bsk.BSK_OBSERVATION_STALE and c.waits == [3000]
              and r["recovery"]["outcome"] == "stale_modal_unknown", (r.get("stop_reason"), c.waits, (r.get("recovery") or {}).get("outcome")))

    # 5. verification / restriction
    with guard("R5"):
        c = FakePromo(popup={"at_eval": 0, "duration": 60000, "kind": "verify"})
        r = rss(c)
        check("05 出现验证码/滑块弹层：立即交给京东验证暂停规则（restriction_tip），不等待第二轮、不再读取、不点击",
              not r["ok"] and r["stop_reason"] is None and "疑似京东验证" in str(r.get("restriction_tip"))
              and c.waits == [3000] and len(c.extract_evals()) == 1 and bsk.risk_tip_from_state({"restriction_tip": r["restriction_tip"]})
              and no_unsafe(c), (r.get("restriction_tip"), c.waits))
        c = FakePromo(popup={"at_eval": 0, "duration": 60000, "kind": "promo_text"},
                      url_at_ms=(4500, "https://cfe.m.jd.com/privatedomain/risk_handler/03101900/?returnurl=x"))
        r = rss(c)
        check("05b 等待促销弹窗期间页面被重定向到京东风控页：停止等待，只读一次，交由原有风控识别（RISK_PAGE）",
              r["ok"] and str(bsk.risk_tip_from_state(r["value"]) or "").startswith("RISK_PAGE") and sum(c.waits) < 8000
              and not c.navs(), (r.get("stop_reason"), c.waits))
        c = FakePromo(popup={"at_eval": 0, "duration": 60000, "kind": "promo_text"}, url_at_ms=(4500, "https://www.example.com/"))
        r = rss(c)
        check("05c 等待期间任务页跳到无法确认的地址：BSK_TASK_TAB_CHANGED，不导航、不覆盖", not r["ok"]
              and r["stop_reason"] == bsk.BSK_TASK_TAB_CHANGED and not c.navs(), r.get("stop_reason"))

    # 6. a person takes over / stops the task while we wait
    with guard("R6"):
        ready = (OK, {"ready": True, "stopped": False, "state": {"mode": "ready"}, "tab_id": 794581439})
        human = (OK, {"ready": False, "stopped": False, "state": {"mode": "human"}, "tab_id": 794581439})
        stopped = (OK, {"ready": False, "stopped": True, "state": {"mode": "ready"}})
        c = FakePromo(popup={"at_eval": 0, "duration": 60000, "kind": "promo_text"}, wait=[ready, human])
        r = rss(c)
        check("06 等待弹窗期间用户接管浏览器：BSK_HUMAN_CONTROL 立即暂停，不再同步、不再读取、不抢回控制权",
              not r["ok"] and r["stop_reason"] == bsk.BSK_HUMAN_CONTROL and len(c.extract_evals()) == 1 and c.syncs == 2
              and sum(c.waits) == 4250, (r.get("stop_reason"), c.syncs, c.waits))
        c = FakePromo(popup={"at_eval": 0, "duration": 60000, "kind": "promo_text"}, wait=[ready, stopped])
        r = rss(c)
        check("06b 等待期间用户停止任务 / Session 结束：BSK_SESSION_ENDED", not r["ok"] and r["stop_reason"] == bsk.BSK_SESSION_ENDED, r.get("stop_reason"))

    # 7. receipts are never reused
    with guard("R7"):
        c = FakePromo(goods_at={0}, popup={"at_eval": 0, "duration": 5000, "kind": "promo", "phase": 500})
        rss(c)
        used = ctx_flags(c)
        last_before = []
        for a in c.calls:
            if a[:2] == ["cooperate", "sync"]:
                last_before.append(None)
            if a[0] == "evaluate" and a[3] == bsk.EXTRACT_STATE_JS:
                last_before.append(t1.flag(a, "--context"))
        check("07 每次读取都使用紧邻其前的新 strict 同步凭证；旧 context / observation 从不重发",
              len(used) == len(set(used)) == 3 and all(u in c.sync_ctx for u in used)
              and all(t1.flag(a, "--context") == c.sync_ctx[sum(1 for b in c.calls[:i] if b[:2] == ["cooperate", "sync"]) - 1]
                      for i, a in enumerate(c.calls) if a[0] == "evaluate" and a[3] == bsk.EXTRACT_STATE_JS)
              and not any("--observation" in a for a in c.extract_evals()), (used, c.sync_ctx))
        check("07b 每次等待之后都通过 cooperate sync --policy strict --settle 重新取得凭证", all(
            any(b[:2] == ["cooperate", "sync"] and "--settle" in b and t1.flag(b, "--policy") == "strict" for b in c.calls[i + 1:i + 4])
            for i, a in enumerate(c.calls) if a[0] == "wait-ms"), c.kinds())

    # 8. resync fails → no navigation
    with guard("R8"):
        refuse = {"code": "permission_denied", "message": "The action's observed content changed; synchronize and replan",
                  "data": {"reason": "cooperation_sync_required", "effect_state": "none"}}
        c = FakePromo(popup={"at_eval": 0, "duration": 60000, "kind": "promo_text"},
                      sync=[(OK, None), (OK, None), (ERR, refuse), (ERR, refuse)])
        r = rss(c)
        check("08 等待中重新同步失败：BSK_COOPERATION_SYNC_FAILED（未取得控制权），不重复导航、不滚动、不再读取",
              not r["ok"] and r["stop_reason"] == bsk.BSK_SYNC_FAILED and not c.navs() and c.scrolls() == 0
              and len(c.extract_evals()) == 1, (r.get("stop_reason"), c.kinds()))

    # 10. a stable page gets no extra wait at all
    with guard("R10"):
        c = FakePromo()
        r = rss(c)
        check("10 正常稳定页面：一次同步一次读取，没有任何额外等待（无 wait-ms），recovery 为空",
              r["ok"] and not r["recovered"] and c.waits == [] and r["recovery"] is None and c.syncs == 1, (c.waits, c.kinds()))


def page_state(ids: list[str], page: int, y: float) -> dict[str, Any]:
    return dict(bsk._vis_snap(ids, y, page=page), total_pages_hint=7, pager_text=f"{page} 下一页 共7页")


def p5f_cases(td: Path) -> dict[str, Path]:
    runs: dict[str, Path] = {}
    # 9. page 3 pauses on the popup; resume continues page 3 only, nothing lost or double counted
    with guard("P9"):
        ids = {p: [f"{p}0000{i}" for i in range(3)] for p in (1, 2, 3)}
        popup_on_p3 = {"on": True}
        calls = []

        def page_fn(page_index: int, query: str) -> dict[str, Any]:
            calls.append(page_index)
            vals = [page_state(ids[page_index], page_index, 0), page_state(ids[page_index], page_index, 1000)]
            if page_index == 3 and popup_on_p3["on"]:
                cli = FakePromo(values=vals, popup={"at_eval": 2, "duration": 60000, "kind": "promo_text"})
            else:
                cli = FakePromo(values=vals, goods_at={1} if page_index == 3 else set())  # resumed p3: a lazy-load refusal
            return bsk.collect_one_page_bsk(cli, "S", query=query, page_index=page_index, expected_page=page_index,
                                            log=lambda *_a, **_k: None)

        def next_fn(from_page: int, pager: dict[str, Any]) -> dict[str, Any]:
            return {"ok": True, "page_after": from_page + 1, "ids_changed": True}

        saved = p5f.COLLECT_ROOT
        p5f.COLLECT_ROOT = td / "resume"
        try:
            r1 = p5f.run_collect_all(query=QUERY, max_pages=3, page_fn=page_fn, next_page_fn=next_fn,
                                     allow_browser=False, backend=p5f.BACKEND_BSK)
            rd = Path(r1["run_dir"])
            ck1, cov1 = t1.jl(rd / "checkpoint.json"), t1.jl(rd / "coverage.json")
            pg3 = t1.jl(rd / "pages" / "page_003.json")
            occ1 = t1.jl(rd / "card_occurrences.json")
            check("09 第3页促销弹窗超时：PAUSED、pages_completed=[1,2]、next=3；第3页不计为完成，前2页 6 个商品全部保留",
                  ck1["status"] == "PAUSED" and ck1["stop_reason"] == bsk.PROMO_MODAL_TIMEOUT and ck1["pages_completed"] == [1, 2]
                  and ck1["next_page_to_collect"] == 3 and pg3["load_status"] == "EXTRACTION_FAILED"
                  and pg3["bsk_stop_reason"] == bsk.PROMO_MODAL_TIMEOUT and sorted({o["page"] for o in occ1}) == [1, 2]
                  and cov1["unique_candidates"] == 6 and cov1["completeness"]["integrity"] == "PARTIAL", (ck1, cov1.get("unique_candidates")))
            srec = pg3["state_read_stop"]["recovery"]
            check("11 日志证据：第3页记录等待次数、每次毫秒数、总等待、轮次、页面状态判定、最终结果",
                  srec["waits_ms"] == [3000, 1250, 1250, 1250, 1250] and srec["wait_total_ms"] == 8000 and srec["rounds"] == 2
                  and srec["outcome"] == "promo_modal_still_up" and "elapsed_ms" in srec and srec["timeline"]
                  and srec["page_states"][0]["verdict"] == "promo_modal" and srec["page_states"][0]["promo_text"], srec)
            before = {p: (rd / "pages" / f"page_00{p}.json").read_bytes() for p in (1, 2)}
            popup_on_p3["on"] = False
            calls.clear()
            r2 = p5f.run_collect_all(query=QUERY, max_pages=3, page_fn=page_fn, next_page_fn=next_fn,
                                     allow_browser=False, backend=p5f.BACKEND_BSK, resume_run_id=rd.name)
            ck2, cov2 = t1.jl(rd / "checkpoint.json"), t1.jl(rd / "coverage.json")
            occ2 = t1.jl(rd / "card_occurrences.json")
            pids = [o["jd_product_id"] for o in occ2]
            check("09b 确认后恢复：只重采第3页（不重采第1、2页），第3页完成；共 9 个商品，无重复计数",
                  calls == [3] and ck2["pages_completed"] == [1, 2, 3] and cov2["unique_candidates"] == 9
                  and len(pids) == len(set(pids)) == 9 and sorted({o["page"] for o in occ2}) == [1, 2, 3]
                  and before == {p: (rd / "pages" / f"page_00{p}.json").read_bytes() for p in (1, 2)}
                  and r2["checkpoint"].get("resume_segments"), (calls, ck2.get("pages_completed"), cov2.get("unique_candidates"), len(pids)))
            pg3b = t1.jl(rd / "pages" / "page_003.json")
            check("09c 恢复后的第3页：页内一次懒加载拒绝经 3 秒同步恢复，并记录在 state_read_recoveries",
                  pg3b.get("state_read_stop") is None and len(pg3b.get("state_read_recoveries") or []) == 1
                  and pg3b["state_read_recoveries"][0]["waits_ms"] == [3000] and pg3b["state_read_recoveries"][0]["outcome"] == "recovered",
                  pg3b.get("state_read_recoveries"))
        finally:
            p5f.COLLECT_ROOT = saved

    # verification modal inside the page loop → the existing JD restriction pause
    with guard("P5"):
        def vpage(page_index: int, query: str) -> dict[str, Any]:
            vals = [page_state(["10000"], 1, 0), page_state(["10000"], 1, 1000)]
            cli = FakePromo(values=vals, popup={"at_eval": 1, "duration": 60000, "kind": "verify"})
            return bsk.collect_one_page_bsk(cli, "S", query=query, page_index=page_index, expected_page=page_index,
                                            log=lambda *_a, **_k: None)

        saved = p5f.COLLECT_ROOT
        p5f.COLLECT_ROOT = td / "verify"
        try:
            rv = p5f.run_collect_all(query=QUERY, max_pages=2, page_fn=vpage, next_page_fn=lambda *_a: {"ok": True},
                                     allow_browser=False, backend=p5f.BACKEND_BSK)
            ckv, covv = t1.jl(Path(rv["run_dir"]) / "checkpoint.json"), t1.jl(Path(rv["run_dir"]) / "coverage.json")
            check("05d 页内出现验证弹层：走原有京东访问限制暂停（SEARCH_RESTRICTED / PAUSED），不是 PROMO_MODAL_TIMEOUT",
                  ckv["status"] == "PAUSED" and covv["completeness"]["stop_reason"] == "SEARCH_RESTRICTED"
                  and ckv["next_page_to_collect"] == 1, (ckv.get("status"), covv["completeness"].get("stop_reason")))
        finally:
            p5f.COLLECT_ROOT = saved

    # full p5f run through open_search with the patched BSK client
    with guard("PE"):
        fake = FakePromo(popup={"at_eval": 0, "duration": 60000, "kind": "promo_text"})
        fake.url = "about:blank"
        res, rd = t1.patched_p5f(fake, td, "promo_open")
        runs["promo"] = rd
        fail, ck = t1.jl(rd / "bsk_control_failure.json"), t1.jl(rd / "checkpoint.json")
        check("11b 搜索页首读即遇弹窗超时：bsk_control_failure.json 记录 PROMO_MODAL_TIMEOUT、已取得控制权、等待明细；会话真实关闭",
              ck["status"] == "PAUSED" and fail["stop_reason"] == bsk.PROMO_MODAL_TIMEOUT and fail["control_obtained"] is True
              and fail["state_read_recovery"]["wait_total_ms"] == 8000 and fail["session_stop"]["close_ok"]
              and len(fake.navs()) == 1 and fake.scrolls() == 0, {k: fail.get(k) for k in ("stop_reason", "control_obtained")})
        fake = FakePromo()
        fake.url = "about:blank"
        res, rd = t1.patched_p5f(fake, td, "stable")
        runs["stable"] = rd
        cov = t1.jl(rd / "coverage.json")
        check("10b 正常页面整页采集（打开+滚动）：没有任何 ≥3000ms 的恢复等待", cov["unique_candidates"] == 3
              and not [w for w in fake.waits if w >= 3000], fake.waits)
    return runs


def p5p_band_cases(td: Path, runs: dict[str, Path]) -> None:
    with guard("W"):
        T = {"business_sku": QUERY, "expected_model": QUERY, "red_line": Decimal("89"), "red_line_source": "合成",
             "expected_brand": None, "search_query": QUERY, "packaging": {"box": "20", "mid": "-", "unit": "箱"},
             "packaging_text": "合成", "source_row": 0, "decision": p5p.ELIGIBLE}
        bd = td / "batch_promo"
        bd.mkdir()
        ck = p5p.run_batch(bd, [T], collector=None, offline_runs={QUERY: runs["promo"]}, label="合成")
        msg = band.stop_text(ck["stop_reason"])
        check("13 p5p / 看板：PROMO_MODAL_TIMEOUT → STOPPED_ACCESS；说明为促销弹窗、未点击关闭，不是京东验证、不是「未取得控制权」",
              ck["skus"][0]["status"] == p5p.ST_STOPPED and bsk.PROMO_MODAL_TIMEOUT in ck["stop_reason"]
              and "促销弹窗" in msg and "不是京东验证" in msg and "未取得" not in msg, (ck.get("stop_reason"), msg))
        s = band.write_band_reports(bd, ck, {"afh_source": "synthetic", "afh_sha256": "0" * 64, "targets": [T],
                                             "excluded": [], "remaining": []}, td / "report_promo", excel_name="合成.xlsx", banner=None)
        html = Path(s["paths"]["html"]).read_text(encoding="utf-8")
        check("13b 深色看板模板与 20 元价格区间规则不变", "--bg:#0B1222" in html and "促销弹窗" in html
              and band.band_bounds(Decimal("89")) == (Decimal("69"), Decimal("89")), s["paths"])


def suites() -> None:
    with guard("S"):
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        for name, tag in (("bsk_cooperation_sync_test.py", "BSK_COOP_SYNC_TEST"),
                          ("bsk_observation_stale_test.py", "BSK_OBSERVATION_STALE_TEST")):
            p = subprocess.run([sys.executable, str(HERE / name)], capture_output=True, text=True, encoding="utf-8",
                               errors="replace", env=env, timeout=600)
            last = next((ln for ln in reversed(p.stdout.splitlines()) if ln.startswith(tag)), "")
            n = last.split()[-1] if last else "?/?"
            check(f"12 原有测试保持通过：{tag} {n}", p.returncode == 0 and n.split("/")[0] == n.split("/")[-1],
                  p.stdout[-400:] + p.stderr[-400:])


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    runtime_cases()
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        runs: dict[str, Path] = {}
        with guard(100):
            runs = p5f_cases(tdp)
        with guard(200):
            p5p_band_cases(tdp, runs)
    suites()
    for name, ok, detail in RESULTS:
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  :: {detail}"))
    n_ok = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"BSK_PROMO_MODAL_TEST {n_ok}/{len(RESULTS)}")
    return 0 if n_ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
