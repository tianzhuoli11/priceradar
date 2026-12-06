"""
v4.2.3-p1 offline regression: BrowserSkill 0.6.0 strict observation invalidated by JD's asynchronous
「购物灵感 / 分析关键词 / 检索热销商品」block (real Windows run 20261202T140718Z_collect_b93620).
No browser, no BrowserSkill, no JD.

  python scripts/fixtures/bsk_observation_stale_test.py

Everything writes into a temporary directory (p5f COLLECT_ROOT is redirected); artifacts/ is never touched.
The refusal / navigate / session replies are the real ones (real_bsk060_observation_refusal_20261202.json).

The fake models the comparison rules read from the installed extension 0.6.0 background.js:
  - evaluate + --observation (no dependency): the whole page must match the sync's observation;
  - evaluate + --depends-on (strict): only the dependency's region is compared; that region is bounded only if the
    node (or an ancestor) is list/grid/table/form/dialog/menu/main/region/section/article or absolute/fixed —
    otherwise it is the WHOLE page (JD evidence: plain DIV chain);
  - a dependency selector must resolve to exactly one node (multiMatch reject / not_found, phase target);
  - a strict context authorizes one action; a consumed or superseded context is refused.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import sys
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SCRIPTS = Path(os.environ.get("PR_SCRIPTS_DIR") or HERE.parent)  # override: run against an installed runtime
sys.path.insert(0, str(SCRIPTS))


def load(stem: str) -> Any:
    spec = importlib.util.spec_from_file_location(f"t_{stem}", SCRIPTS / f"{stem}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bsk = load("p5_bsk_runtime")
p5f = load("p5f_collect_all_links")
p5p = load("p5p_fast_price_batch")
band = load("p10_band_report")

REAL = json.loads((HERE / "real_bsk060_observation_refusal_20261202.json").read_text(encoding="utf-8"))
QUERY = REAL["query"]
TARGET = bsk.search_url_for(QUERY)
DEP = ".plugin_goodsContainer"
OK, ERR = "ok", "err"


def card(pid: str, price: str) -> dict[str, Any]:
    return {"jd_product_id": pid, "product_id": pid, "title": f"清风 {QUERY} 抽纸 合成 {pid}", "title_source": "attr_title",
            "ad_marked": None, "href": "", "discovery_source": "data_sku_card", "result_region": "main_results",
            "parent_product_id": None, "nested_product_ids": [], "card_abs_y": 300 + int(pid[-1]) * 10,
            "card_price_main_text": f"¥{price}", "card_price_gray_text": None, "card_price_label": None,
            "card_price_status": "OK", "card_gray_status": "ABSENT", "card_price_source": "span[class^=_price_].textContent",
            "card_shop_name": "合成店铺", "card_shop_status": "OK", "card_shop_source": "span[class^=_name_].textContent",
            "card_visible_money_texts": [f"¥{price}"]}


CARDS = [card("100001", "75.00"), card("100002", "92.00"), card("100003", "88.90")]
STATE = {"host": "search.jd.com", "search_keyword_input": QUERY, "data_sku_count": 3,
         "unique_ids": [c["jd_product_id"] for c in CARDS], "cards": CARDS, "duplicate_cards": [], "no_sku_tiles": [],
         "card_stats": {"extracted": 3, "visible_now": 3, "animation_pending": 0, "document_visibility": "visible",
                        "has_focus": True, "with_title": 3, "hidden_skipped": 0},
         "pager_text": None, "current_page_hint": 1, "total_pages_hint": 1, "page_source": "slash_widget",
         "next_control": None, "next_candidates": [], "loading_hint": False, "restriction_tip": None,
         "scroll_host": "document", "scroll_y": 0, "scroll_max": 0, "pager_near_bottom": False}


def real_refusal(*, scope: str = "page", region: str = "ai") -> dict[str, Any]:
    d = copy.deepcopy(REAL["evaluate_refusal_data"])
    d["data"]["observed_change"]["scope"] = scope
    if region == "goods":  # a real product-grid change (synthetic variant of the real refusal shape)
        d["data"]["observed_change"].update({"name": "商品卡片", "role": "generic", "field": "text"})
        d["data"]["observed_changes"] = {"added": 2, "changed": 3, "removed": 0, "examples": [
            {"change": "added", "part": "region", "role": "generic", "name": "商品卡片"}]}
    return d


class FakeBsk060:
    """Stateful fake: page regions change between a sync and the next evaluate according to `plan`."""

    def __init__(self, *, plan: dict[int, set[str]] | None = None, goods_bounded: bool = False,
                 container_count: int = 1, wait: list[Any] | None = None, sync: list[Any] | None = None,
                 stop_ok: bool = True, url_after_resync: str | None = None):
        self.exe = Path("fake-bsk-0.6.0")
        self.calls: list[list[str]] = []
        self.plan = plan or {}          # EXTRACT evaluate index (0-based) -> regions that change before it runs
        self.goods_bounded = goods_bounded
        self.container_count = container_count
        self.q = {"wait": list(wait or [(OK, {"ready": True, "stopped": False, "state": {"mode": "ready"}, "tab_id": 794581439})]),
                  "sync": list(sync or [(OK, None)])}
        self.stop_ok = stop_ok
        self.url = "about:blank"
        self.url_after_resync = url_after_resync
        self.regions = {"goods": 0, "ai": 0}
        self.ctx_n = 0
        self.contexts: dict[str, dict[str, int]] = {}   # context -> baseline regions
        self.consumed: set[str] = set()
        self.latest_ctx: str | None = None
        self.extract_n = 0
        self.stopped = False
        self.syncs = 0

    def _take(self, key: str) -> Any:
        q = self.q[key]
        return q.pop(0) if len(q) > 1 else q[0]

    @staticmethod
    def _res(args: list[str], kind: str, data: Any) -> dict[str, Any]:
        if kind == ERR:
            return {"ok": False, "exit_code": 1, "cmd": ["bsk.exe", "--json", *args], "data": data, "stderr": None}
        return {"ok": True, "exit_code": 0, "cmd": ["bsk.exe", "--json", *args], "data": data, "stderr": None}

    @staticmethod
    def _val(args: list[str], flag: str) -> list[str]:
        return [args[i + 1] for i, a in enumerate(args) if a == flag and i + 1 < len(args)]

    def run(self, args: list[str], *, timeout: int = 120) -> dict[str, Any]:
        self.calls.append(list(args))
        a0 = args[0]
        if a0 == "navigate":
            self.url = args[1]
            return self._res(args, OK, copy.deepcopy(REAL["navigate_data"]))
        if a0 == "session":
            if args[1] == "start":
                return self._res(args, OK, copy.deepcopy(REAL["session_start_data"]))
            self.stopped = self.stop_ok
            return self._res(args, OK if self.stop_ok else ERR,
                             {"stopped": True} if self.stop_ok else {"code": "internal", "message": "stop failed"})
        if a0 == "status":
            sid = REAL["session_start_data"]["session_id"]
            return self._res(args, OK, {**REAL["bsk_status_data"], "sessions": [] if self.stopped else [{"session_id": sid}]})
        if args[:2] == ["cooperate", "wait"]:
            return self._res(args, *self._take("wait"))
        if args[:2] == ["cooperate", "sync"]:
            self.syncs += 1
            kind, data = self._take("sync")
            if kind == OK and data is None:
                if self.syncs > 1 and self.url_after_resync:
                    self.url = self.url_after_resync
                self.ctx_n += 1
                ctx, obs = f"ctx-{self.ctx_n}", f"obs-{self.ctx_n}"
                self.contexts[ctx] = dict(self.regions)
                self.latest_ctx = ctx
                data = {"tab_id": 794581439, "context_id": ctx, "observation_id": obs, "control_policy": "strict",
                        "kind": "baseline", "state": {"mode": "ready"}, "activity": [],
                        "observation": {"observation_id": f"vom-{self.ctx_n}", "text": "B913A1S - 商品搜索 - 京东 …"}}
            return self._res(args, kind, data)
        if args[:2] == ["tab", "list"]:
            if self.stopped:
                return self._res(args, ERR, {"code": "not_found", "message": "session not found"})
            scope = args[args.index("--scope") + 1] if "--scope" in args else "agent"
            tabs = [] if scope == "user" else [{"tab_id": 794581439, "url": self.url, "title": "", "active": True}]
            return self._res(args, OK, {"tabs": tabs})
        if a0 == "read":
            sel = self._val(args, "--selector")[0]
            n = self.container_count if sel == DEP else 0
            return self._res(args, OK, {"items": [{"ref": f"@e{i + 1}", "values": {"exists": True}} for i in range(n)],
                                        "truncated": False, "page_url": self.url})
        if a0 == "evaluate":
            return self._evaluate(args)
        return self._res(args, OK, {})

    def _evaluate(self, args: list[str]) -> dict[str, Any]:
        expr = args[3]
        ctx = (self._val(args, "--context") or [None])[0]
        deps = self._val(args, "--depends-on")
        if not ctx or ctx not in self.contexts or ctx != self.latest_ctx or ctx in self.consumed:
            return self._res(args, ERR, {"code": "permission_denied", "message": "stale or consumed strict context",
                                         "data": {"reason": "control_context_invalid", "effect_state": "none"}})
        self.consumed.add(ctx)
        if expr != bsk.EXTRACT_STATE_JS:
            return self._res(args, OK, {"value": {"ok": True}})
        idx = self.extract_n
        self.extract_n += 1
        for r in self.plan.get(idx, set()):
            self.regions[r] += 1
        for d in deps:
            if d != DEP or self.container_count != 1:
                msg = (f"action dependency: selector matched {self.container_count} elements; use a VOM ref or a narrower selector"
                       if self.container_count > 1 else f"selector {d} not found")
                return self._res(args, ERR, {"code": "invalid_params" if self.container_count > 1 else "not_found",
                                             "message": msg, "data": {"phase": "target", "effect_state": "none"}})
        base = self.contexts[ctx]
        compared = {"goods"} if (deps and self.goods_bounded) else {"goods", "ai"}
        changed = [r for r in compared if self.regions[r] != base[r]]
        if changed:
            region = "goods" if "goods" in changed else "ai"
            return self._res(args, ERR, real_refusal(scope="dependency" if deps else "page", region=region))
        return self._res(args, OK, {"value": dict(STATE, url=self.url)})

    # helpers
    def extract_evals(self) -> list[list[str]]:
        return [c for c in self.calls if c[0] == "evaluate" and c[3] == bsk.EXTRACT_STATE_JS]

    def navs(self) -> list[list[str]]:
        return [c for c in self.calls if c[0] == "navigate"]

    def scrolls(self) -> int:
        return sum(1 for c in self.calls if c[0] in ("scroll-to", "wheel") or (
            c[0] == "evaluate" and c[3] in (bsk.SCROLL_STEP_JS, bsk.SCROLL_TO_NEXT_JS)))

    def kinds(self) -> list[str]:
        out = []
        for a in self.calls:
            k = " ".join(a[:2]) if a[0] in ("cooperate", "tab", "session") else a[0]
            if a[0] == "evaluate":
                k = "evaluate:" + ("STATE" if a[3] == bsk.EXTRACT_STATE_JS else "other")
            if "--settle" in a:
                k += " --settle"
            out.append(k)
        return out


RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond: Any, detail: Any = "") -> None:
    RESULTS.append((name, bool(cond), "" if cond else str(detail)[:500]))


class guard:
    def __init__(self, n: Any):
        self.n = n

    def __enter__(self) -> "guard":
        return self

    def __exit__(self, et, ev, tb) -> bool:
        if et is not None:
            import traceback
            check(f"case block {self.n} 崩溃", False, "".join(traceback.format_exception(et, ev, tb))[-600:])
        return True


def open_(c: FakeBsk060) -> dict[str, Any]:
    return bsk.open_search(c, REAL["session_start_data"]["session_id"], QUERY, reuse_search_tab=False)


def flag(args: list[str], name: str) -> str | None:
    return args[args.index(name) + 1] if name in args else None


def runtime_cases() -> None:
    # Real reproduction: the async block lands between the first sync and the first evaluate, then settles.
    with guard("A"):
        c = FakeBsk060(plan={0: {"ai"}})
        r = open_(c)
        ev = c.extract_evals()
        sr = r["evidence"]["state_read"]
        st = {a["stage"]: a for a in sr["attempts"]}
        check("01 首次 navigate 成功（初始空白页 bootstrap，仅 1 次）", len(c.navs()) == 1 and "--context" not in c.navs()[0]
              and r["evidence"]["initial_navigate"]["raw"]["data"] == REAL["navigate_data"], c.kinds())
        check("02 首次 sync 成功（strict，取得 context+observation）", st["sync_1"]["ok"] and st["sync_1"]["context_id"] == "ctx-1"
              and st["sync_1"]["observation_id"] == "obs-1" and st["sync_1"]["raw"]["data"]["control_policy"] == "strict", st.get("sync_1"))
        e1 = st["evaluate_1"]
        check("03 首次 evaluate 因页面变化被拒：原始拒绝完整保留", not e1["ok"] and e1["raw"]["data"]["message"]
              == REAL["evaluate_refusal_data"]["message"] and e1["raw"]["data"]["data"]["observed_changes"]
              == REAL["evaluate_refusal_data"]["data"]["observed_changes"] and e1["error"]["category"] == "sync_required"
              and e1["error"]["effect_state"] == "none", e1)
        seq = c.kinds()
        i = seq.index("evaluate:STATE")
        check("04 effect_state=none → 静置后有界重新同步（cooperate wait + sync --settle）",
              seq[i + 1:i + 4] == ["wait-ms", "cooperate wait", "cooperate sync --settle"] and st["resync"]["ok"]
              and flag(next(a for a in c.calls if "--settle" in a), "--policy") == "strict", seq)
        check("04b 重新同步后只读核对任务标签页 URL（仍是本关键词搜索页）", st["task_tab_check"]["kind"] == "target", st.get("task_tab_check"))
        check("05 新凭证下只读 evaluate 成功；旧凭证从未重发", r["ok"] and len(ev) == 2 and flag(ev[0], "--context") == "ctx-1"
              and flag(ev[1], "--context") == "ctx-2" and sr["recovered"] and r["state"]["unique_ids"] == STATE["unique_ids"],
              [flag(a, "--context") for a in ev])
        check("05b 不重复导航、不滚动、无 --unverified", len(c.navs()) == 1 and c.scrolls() == 0
              and not any("--unverified" in a for a in c.calls), c.kinds())

    # Dependency semantics (strict --depends-on): never weaker than the whole page; narrower only when bounded.
    with guard("B"):
        c = FakeBsk060(plan={0: {"ai"}})
        r = open_(c)
        ev = c.extract_evals()
        check("06 商品区唯一时使用 --depends-on .plugin_goodsContainer，且不带 --observation（BSK 0.5/0.6 语义）",
              flag(ev[0], "--depends-on") == DEP and "--observation" not in ev[0] and r["evidence"]["state_read"]["dependency"] == DEP,
              ev[0][4:])
        c2 = FakeBsk060(plan={0: {"ai"}}, goods_bounded=True)
        r2 = open_(c2)
        check("06b 无关 AI 推荐模块变化：若商品区作用域有界，首次读取即成功，不需要重新同步",
              r2["ok"] and len(c2.extract_evals()) == 1 and not r2["evidence"]["state_read"]["recovered"], c2.kinds())
        check("06c 京东实测结构（商品区无语义祖先 → 作用域为整页）：AI 模块一次性插入后经一次重新同步读取成功",
              r["ok"] and r["evidence"]["state_read"]["recovered"] and len(ev) == 2, c.kinds())
        c3 = FakeBsk060(plan={0: {"ai"}}, container_count=2)
        r3 = open_(c3)
        ev3 = c3.extract_evals()
        check("06d 商品区选择器不唯一：不声明依赖，退回整页 strict 校验（--observation），不猜选择器",
              r3["ok"] and all("--depends-on" not in a for a in ev3) and all("--observation" in a for a in ev3), [a[4:] for a in ev3])

    # A real product-grid change keeps being refused → safe stop, no loop, no replay.
    with guard("C"):
        c = FakeBsk060(plan={0: {"goods"}, 1: {"goods"}})
        r = open_(c)
        check("07 商品区域真实变化（两次均被拒）：停止为 BSK_OBSERVATION_STALE，只 2 次读取、1 次导航、0 滚动",
              not r["ok"] and r["stop_reason"] == bsk.BSK_OBSERVATION_STALE and len(c.extract_evals()) == 2
              and len(c.navs()) == 1 and c.scrolls() == 0, (r.get("stop_reason"), c.kinds()))
        check("07b 失败说明不是「未取得控制权」，并保留第二次拒绝原文", "未取得" not in r["stop_reason_zh"]
              and "已取得" in r["stop_reason_zh"] and r["bsk_error"]["reason"] == "cooperation_sync_required"
              and r["evidence"]["state_read"]["attempts"][-1]["raw"]["data"]["data"]["observed_change"]["scope"] == "dependency",
              (r.get("stop_reason_zh"), r.get("detail")))
        c2 = FakeBsk060(plan={0: {"goods"}})
        r2 = open_(c2)
        check("07c 商品区一次性变化后稳定：重新同步后读取成功", r2["ok"] and len(c2.extract_evals()) == 2, c2.kinds())

    # Person takes over / task stopped / tab moved during recovery → stop, never take control back.
    with guard("D"):
        c = FakeBsk060(plan={0: {"ai"}}, wait=[(OK, {"ready": False, "stopped": False, "state": {"mode": "human"}, "tab_id": 794581439})])
        r = open_(c)
        check("08 用户接管浏览器：安全暂停 BSK_HUMAN_CONTROL，不再同步、不再读取", not r["ok"] and r["stop_reason"] == bsk.BSK_HUMAN_CONTROL
              and len(c.extract_evals()) == 1 and c.syncs == 1 and len(c.navs()) == 1, c.kinds())
        c2 = FakeBsk060(plan={0: {"ai"}}, wait=[(OK, {"ready": False, "stopped": True, "state": {"mode": "ready"}})])
        r2 = open_(c2)
        check("08b 用户停止任务：BSK_SESSION_ENDED，不等待恢复", not r2["ok"] and r2["stop_reason"] == bsk.BSK_SESSION_ENDED
              and len(c2.extract_evals()) == 1, c2.kinds())
        c3 = FakeBsk060(plan={0: {"ai"}}, url_after_resync="https://www.example.com/")
        r3 = open_(c3)
        check("08c 重新同步后任务页已离开京东搜索：BSK_TASK_TAB_CHANGED，不覆盖、不导航", not r3["ok"]
              and r3["stop_reason"] == bsk.BSK_TASK_TAB_CHANGED and len(c3.navs()) == 1 and len(c3.extract_evals()) == 1, c3.kinds())
        c4 = FakeBsk060(plan={0: {"ai"}}, url_after_resync="https://cfe.m.jd.com/privatedomain/risk_handler/")
        r4 = open_(c4)
        check("08d 重新同步后被京东重定向（验证页）：仍执行只读读取，交给风控/登录识别", r4["ok"]
              and str(r4.get("restriction_tip") or "").startswith(("RISK_PAGE", "NON_SEARCH_HOST")), r4.get("restriction_tip"))

    # Resync itself fails → control NOT obtained (A), distinct from B; no navigate, no scroll.
    with guard("E"):
        refuse = {"code": "permission_denied", "message": "The action's observed content changed; synchronize and replan",
                  "data": {"reason": "cooperation_sync_required", "effect_state": "none"}}
        c = FakeBsk060(plan={0: {"ai"}}, sync=[(OK, None), (ERR, refuse), (ERR, refuse)])
        r = open_(c)
        check("09 重新同步失败：BSK_COOPERATION_SYNC_FAILED（未取得控制权），不重复导航、不滚动",
              not r["ok"] and r["stop_reason"] == bsk.BSK_SYNC_FAILED and len(c.navs()) == 1 and c.scrolls() == 0
              and len(c.extract_evals()) == 1, (r.get("stop_reason"), c.kinds()))
        c2 = FakeBsk060(sync=[(ERR, {"code": "user_aborted", "message": "stopped", "data": {"effect_state": "none"}})])
        r2 = open_(c2)
        check("09b 首次 sync 即被用户停止：不进入恢复", not r2["ok"] and r2["stop_reason"] == bsk.BSK_SESSION_ENDED
              and not any(a[:2] == ["cooperate", "wait"] for a in c2.calls), c2.kinds())

    # Classification of the exact real refusal
    with guard("F"):
        cls = bsk.classify_bsk_failure({"ok": False, "exit_code": 1, "data": REAL["evaluate_refusal_data"]})
        check("10a 真实拒绝 JSON：category=sync_required / effect_state=none（可安全恢复）",
              cls["category"] == "sync_required" and cls["effect_state"] == "none" and cls["code"] == "permission_denied", cls)
        check("10b BSK_OBSERVATION_STALE 属于 BrowserSkill 控制停止集合（WorkBuddy 状态机沿用 STOPPED_ACCESS）",
              bsk.BSK_OBSERVATION_STALE in bsk.BSK_CONTROL_STOP_REASONS and "未取得" not in bsk.BSK_CONTROL_STOP_ZH[bsk.BSK_OBSERVATION_STALE]
              and "未取得" in bsk.BSK_CONTROL_STOP_ZH[bsk.BSK_SYNC_FAILED], "")


def patched_p5f(fake: FakeBsk060, td: Path, name: str, **kw: Any) -> tuple[dict[str, Any], Path]:
    saved = (p5f.COLLECT_ROOT, p5f.bsk_rt.BskClient, p5f.bsk_rt.check_prereqs)
    p5f.COLLECT_ROOT = td / name
    p5f.bsk_rt.BskClient = lambda exe=None: fake
    p5f.bsk_rt.check_prereqs = lambda client: {"daemon_ready": True, "browsers_list": [{"instance_id": "fx0b5c01"}]}
    try:
        res = p5f.run_collect_all(query=QUERY, max_pages=kw.pop("max_pages", 1), search_timeout_seconds=300,
                                  backend=p5f.BACKEND_BSK, bsk_exe=Path("fake-bsk"), reuse_search_tab=False, **kw)
    finally:
        (p5f.COLLECT_ROOT, p5f.bsk_rt.BskClient, p5f.bsk_rt.check_prereqs) = saved
    rd = Path(res.get("run_dir") or next((td / name).iterdir()))
    return res, rd


def jl(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8"))


def p5f_cases(td: Path) -> dict[str, Path]:
    runs: dict[str, Path] = {}
    # (a) the real failure, now recovered: page 1 is collected
    with guard("P1"):
        fake = FakeBsk060(plan={0: {"ai"}})
        res, rd = patched_p5f(fake, td, "ok")
        runs["ok"] = rd
        cov, ck = jl(rd / "coverage.json"), jl(rd / "checkpoint.json")
        stop = jl(rd / "bsk_session_stop.json")
        check("11 p5f 端到端：同一失败场景现在恢复并采集到商品（3 张卡片），只导航 1 次",
              cov["unique_candidates"] == 3 and cov["pages_visited"] == [1] and len(fake.navs()) == 1
              and cov["completeness"]["stop_reason"] == "NO_NEXT_CONTROL", (cov.get("unique_candidates"), cov["completeness"]))
        check("11b checkpoint/覆盖率照常写出（非 PAUSED 的正常结束）", ck["status"] in ("PARTIAL", "DONE") and ck["pages_completed"] == [1], ck)
        check("12 session stop 原始结果被记录，close_ok 来自真实停止结果", stop["ok"] and stop["close_ok"]
              and stop["session_listed_after_stop"] is False and stop["agent_window_cleanup"] == "session_ended_agent_window_released"
              and stop["stop_raw"]["ok"] and cov["close_ok"] is True and stop["scrolls_issued"] == fake.scrolls() > 0,
              {k: stop.get(k) for k in ("ok", "close_ok", "session_listed_after_stop", "scrolls_issued")})
        osr = jl(rd / "bsk_open_search.json")
        check("12b 证据：navigate 原始结果、sync 原始回复、evaluate 完整拒绝、重新同步与重读结果均已保存",
              osr["evidence"]["initial_navigate"]["raw"]["data"] == REAL["navigate_data"]
              and [a["stage"] for a in osr["evidence"]["state_read"]["attempts"]][:4] == ["sync_1", "dependency_probe", "evaluate_1", "resync"]
              and osr["evidence"]["state_read"]["attempts"][0]["raw"]["ok"]
              and osr["evidence"]["state_read"]["attempts"][2]["raw"]["data"]["data"]["reason"] == "cooperation_sync_required"
              and osr["evidence"]["state_read"]["attempts"][-1]["stage"] == "evaluate_2"
              and osr["evidence"]["state_read"]["attempts"][-1]["ok"], [a["stage"] for a in osr["evidence"]["state_read"]["attempts"]])

    # (b) page keeps changing → PAUSED with BSK_OBSERVATION_STALE, evidence + real stop result
    with guard("P2"):
        fake = FakeBsk060(plan={0: {"goods"}, 1: {"goods"}})
        res, rd = patched_p5f(fake, td, "stale")
        runs["stale"] = rd
        cov, ck = jl(rd / "coverage.json"), jl(rd / "checkpoint.json")
        fail = jl(rd / "bsk_control_failure.json")
        comp = cov["completeness"]
        check("13 页面持续变化：p5f PAUSED / PARTIAL，next_page=1（可从断点恢复），不是空结果/末页",
              ck["status"] == "PAUSED" and ck["next_page_to_collect"] == 1 and comp["integrity"] == "PARTIAL"
              and comp["stop_reason"] == bsk.BSK_OBSERVATION_STALE and not comp["pagination_reached_end"]
              and f"browserskill_control:{bsk.BSK_OBSERVATION_STALE}" in comp["incomplete_reasons"], (ck, comp))
        check("13b 失败证据：已取得控制权=是、实际滚动 0 次（来自命令日志）、命令日志与 session stop 结果",
              fail["control_obtained"] is True and fail["scrolls_issued"] == 0 == fake.scrolls()
              and any(e["cmd"] == "session stop" for e in fail["command_log"])
              and fail["session_stop"]["ok"] and fail["session_stop"]["close_ok"], fail.get("session_stop"))
        check("13c 失败后只有停止会话与停止后核对，不再读取/滚动", [e["cmd"] for e in fail["command_log"]][-3:]
              == ["session stop", "status", "tab list"], [e["cmd"] for e in fail["command_log"]][-5:])
        check("13d coverage.close_ok 为真实停止结果", cov["close_ok"] is True, cov.get("close_ok"))

    # (c) session stop fails → close_ok false (no longer a default True)
    with guard("P3"):
        fake = FakeBsk060(plan={0: {"goods"}, 1: {"goods"}}, stop_ok=False)
        res, rd = patched_p5f(fake, td, "stopfail")
        cov, stop = jl(rd / "coverage.json"), jl(rd / "bsk_session_stop.json")
        check("14 session stop 失败：如实记录 close_ok=false，不再默认 true", cov["close_ok"] is False and stop["ok"] is False
              and stop["agent_window_cleanup"] in ("stop_failed", "session_still_listed"), (cov.get("close_ok"), stop.get("agent_window_cleanup")))

    # (d) the page loop: a snapshot read refused twice mid-page → page stop with the BSK code, not idle/empty
    with guard("P4"):
        fake = FakeBsk060(plan={2: {"goods"}, 3: {"goods"}})  # 0 = open_search read, 1 = first page read ok, 2/3 refused
        res, rd = patched_p5f(fake, td, "midpage")
        cov, ck = jl(rd / "coverage.json"), jl(rd / "checkpoint.json")
        page = jl(rd / "pages" / "page_001.json")
        fail = jl(rd / "bsk_control_failure.json")
        check("15 页内读取在重新同步后仍被拒：该页停止（不计入覆盖），停止原因 BSK_OBSERVATION_STALE，checkpoint PAUSED",
              page["load_status"] == "EXTRACTION_FAILED" and page["bsk_stop_reason"] == bsk.BSK_OBSERVATION_STALE
              and cov["completeness"]["stop_reason"] == bsk.BSK_OBSERVATION_STALE and ck["status"] == "PAUSED"
              and ck["next_page_to_collect"] == 1 and cov["pages_visited"] == [], (page.get("load_status"), cov["completeness"].get("stop_reason")))
        check("15b 页内停止的证据：where=collect_page、实际滚动次数如实记录", fail["where"] == "collect_page"
              and fail["scrolls_issued"] == fake.scrolls() and fail["control_obtained"] is True, {k: fail.get(k) for k in ("where", "scrolls_issued")})
    return runs


def p5p_band_cases(td: Path, runs: dict[str, Path]) -> None:
    def T(sku: str, red: str, q: str) -> dict[str, Any]:
        return {"business_sku": sku, "expected_model": sku, "red_line": Decimal(red), "red_line_source": f"合成 {sku}",
                "expected_brand": None, "search_query": q, "packaging": {"box": "20", "mid": "-", "unit": "箱"},
                "packaging_text": "合成", "source_row": 0, "decision": p5p.ELIGIBLE}
    tS, tA = T(QUERY, "89", QUERY), T("B913A", "127", "清风 B913A")
    tinfo = {"afh_source": "synthetic", "afh_sha256": "0" * 64, "targets": [tS, tA], "excluded": [], "remaining": []}
    with guard("W1"):
        bd = td / "batch_stale"
        bd.mkdir()
        ck = p5p.run_batch(bd, [tS, tA], collector=None, offline_runs={QUERY: runs["stale"]}, label="合成")
        e = ck["skus"][0]
        check("16 p5p：观察失效 → STOPPED_ACCESS 批次停止，第二个 SKU 不运行（WorkBuddy 状态机不变）",
              e["status"] == p5p.ST_STOPPED and ck["skus"][1]["status"] == p5p.ST_PENDING
              and bsk.BSK_OBSERVATION_STALE in ck["stop_reason"] and "未滚动、未采集" in ck["stop_reason"], ck.get("stop_reason"))
        msg = band.stop_text(ck["stop_reason"])
        check("16b WorkBuddy 文字：已取得控制权、页面持续变化；不再说「未取得控制权」，也不说京东限制",
              "已取得" in msg and "未取得" not in msg and "京东访问限制" not in msg, msg)
        s = band.write_band_reports(bd, ck, tinfo, td / "report_stale", excel_name="合成.xlsx", banner=None)
        html = Path(s["paths"]["html"]).read_text(encoding="utf-8")
        check("16c 看板显示新说明，深色模板不变", "已取得 Chrome 任务标签页的控制权" in html and "--bg:#0B1222" in html
              and "PriceRadar · 京东价格监控看板</title>" in html, s["paths"])
    with guard("W2"):
        bd = td / "batch_ok"
        bd.mkdir()
        ck = p5p.run_batch(bd, [tS], collector=None, offline_runs={QUERY: runs["ok"]}, label="合成")
        e = ck["skus"][0]
        lo, hi = band.band_bounds(Decimal("89"))
        check("17 价格区间规则不变：[max(0, 红线-20), 红线)", (lo, hi) == (Decimal("69"), Decimal("89")) and band.BAND_WIDTH == Decimal("20")
              and band.in_band(Decimal("75.00"), Decimal("89")) and band.in_band(Decimal("88.90"), Decimal("89"))
              and not band.in_band(Decimal("89"), Decimal("89")) and not band.in_band(Decimal("68.99"), Decimal("89")), (lo, hi))
        s = band.write_band_reports(bd, ck, {**tinfo, "targets": [tS]}, td / "report_ok", excel_name="合成.xlsx", banner=None)
        html = Path(s["paths"]["html"]).read_text(encoding="utf-8")
        check("17b 恢复后的批次照常筛选并出看板（深色模板）", e["status"] not in (p5p.ST_STOPPED, p5p.ST_PENDING)
              and "--bg:#0B1222" in html and int((e.get("screen") or {}).get("unique_products") or 0) == 3,
              (e.get("status"), (e.get("screen") or {}).get("unique_products")))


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
    for name, ok, detail in RESULTS:
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  :: {detail}"))
    n_ok = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"BSK_OBSERVATION_STALE_TEST {n_ok}/{len(RESULTS)}")
    return 0 if n_ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
