"""
v4.2.2 offline regression: BrowserSkill shared-control (cooperate wait/sync) handling of the first JD search
navigation, and the stop path when it cannot be confirmed. No browser, no BrowserSkill, no JD.

  python scripts/fixtures/bsk_cooperation_sync_test.py

Everything writes into a temporary directory (p5f COLLECT_ROOT is redirected); artifacts/ is never touched.
The refusal fixture is the exact error shape the ext-v0.5.0 extension builds in controller.ts failure()
for the 20261128 Mac B913A1S run ("The initial task tab changed; synchronize before acting").
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any

SCRIPTS = Path(os.environ.get("PR_SCRIPTS_DIR") or Path(__file__).resolve().parents[1])  # override: run against another build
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

QUERY = "清风 B913A1S"
TARGET = bsk.search_url_for(QUERY)
RECOVERY = ("Use cooperate wait, then cooperate sync. Keep the assigned goal; reconcile the live result before "
            "issuing a new action. Never replay an uncertain submission.")
REAL_INITIAL_TAB_REFUSAL = {  # ext-v0.5.0 failure("The initial task tab changed; …", "none") as printed by bsk --json
    "code": "permission_denied",
    "message": "The initial task tab changed; synchronize before acting",
    "hint": "Use cooperate wait, then cooperate sync",
    "exit_code": 1,
    "data": {"reason": "cooperation_sync_required", "effect_state": "none", "recovery": RECOVERY},
}
UNKNOWN_EFFECT_REFUSAL = {**REAL_INITIAL_TAB_REFUSAL, "data": {**REAL_INITIAL_TAB_REFUSAL["data"], "effect_state": "unknown"}}
USER_ABORTED = {"code": "user_aborted", "message": "The user stopped this task. Do not automatically wait, replan, or resume.",
                "exit_code": 1, "data": {"effect_state": "none"}}
USER_MOVED_TAB = {"code": "not_found", "message": "Session ended: user_moved_tab", "exit_code": 1,
                  "data": {"reason": "user_moved_tab", "effect_state": "none"}}
SEARCH_STATE = {"host": "search.jd.com", "url": TARGET, "search_keyword_input": QUERY, "current_page_hint": 1,
                "unique_ids": ["1001", "1002"], "restriction_tip": None}

OK, ERR, TIMEOUT = "ok", "err", "timeout"


class FakeBsk:
    """Stateful fake bsk: the task tab URL changes only when a navigate is accepted."""

    def __init__(self, *, navigate: list[Any] | None = None, wait: list[Any] | None = None, sync: list[Any] | None = None,
                 url: str = "about:blank", activity: int = 0, state: dict[str, Any] | None = None):
        self.exe = Path("fake-bsk")
        self.calls: list[list[str]] = []
        self.q = {"navigate": list(navigate or [(OK, None)]),
                  "wait": list(wait or [(OK, {"ready": True, "stopped": False, "state": {"mode": "ready"}, "tab_id": 7})]),
                  "sync": list(sync or [(OK, None)])}
        self.url = url
        self.activity = activity
        self.state = state or SEARCH_STATE
        self.ctx = 0

    def _take(self, key: str) -> Any:
        q = self.q[key]
        return q.pop(0) if len(q) > 1 else q[0]

    @staticmethod
    def _res(args: list[str], kind: str, data: Any) -> dict[str, Any]:
        if kind == TIMEOUT:
            return {"ok": False, "error": "timeout: fake", "cmd": args}
        if kind == ERR:
            return {"ok": False, "exit_code": 1, "cmd": args, "data": data, "stderr": None}
        return {"ok": True, "exit_code": 0, "cmd": args, "data": data, "stderr": None}

    def run(self, args: list[str], *, timeout: int = 120) -> dict[str, Any]:
        self.calls.append(list(args))
        if args[0] == "navigate":
            kind, data = self._take("navigate")
            if kind == OK:
                self.url = args[1]
                data = data or {"tab_id": 7, "url": args[1], "final_url": args[1], "reached": "load"}
            elif isinstance(data, dict) and data.get("_url_after"):  # refusal arriving after the page changed
                self.url = data["_url_after"]
                data = {k: v for k, v in data.items() if k != "_url_after"}
            return self._res(args, kind, data)
        if args[:2] == ["cooperate", "wait"]:
            kind, data = self._take("wait")
            return self._res(args, kind, data)
        if args[:2] == ["cooperate", "sync"]:
            kind, data = self._take("sync")
            if kind == OK and data is None:
                self.ctx += 1
                data = {"tab_id": 7, "context_id": f"c{self.ctx}", "observation_id": f"o{self.ctx}",
                        "control_policy": "strict", "state": {"mode": "ready"},
                        "activity": [{"kind": "click"}] * self.activity}
            return self._res(args, kind, data)
        if args[:2] == ["tab", "list"]:
            scope = args[args.index("--scope") + 1] if "--scope" in args else "all"
            tabs = [] if scope == "user" else [{"tab_id": 7, "url": self.url, "title": "", "active": True, "scope": "agent"}]
            return self._res(args, OK, {"tabs": tabs})
        if args[:2] == ["session", "start"]:
            return self._res(args, OK, {"session_id": "S1"})
        if args[0] == "evaluate":
            expr = args[3]
            if expr == bsk.EXTRACT_STATE_JS:
                return self._res(args, OK, {"value": dict(self.state, url=self.url)})
            return self._res(args, OK, {"value": {"ok": True}})
        return self._res(args, OK, {})

    # --- helpers for assertions
    def n(self, pred) -> int:
        return sum(1 for c in self.calls if pred(c))

    def navs(self) -> list[list[str]]:
        return [c for c in self.calls if c[0] == "navigate"]

    def scrolls(self) -> int:
        return self.n(lambda c: c[0] in ("scroll-to", "wheel") or (
            c[0] == "evaluate" and c[3] in (bsk.SCROLL_STEP_JS, bsk.SCROLL_TO_NEXT_JS)))


RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: Any = "") -> None:
    RESULTS.append((name, bool(cond), "" if cond else str(detail)[:400]))


class guard:
    """A crash inside one case is that case's FAIL, not the end of the run (lets the suite run on old builds)."""

    def __init__(self, n: int):
        self.n = n

    def __enter__(self) -> "guard":
        return self

    def __exit__(self, et, ev, tb) -> bool:
        if et is not None:
            check(f"case block {self.n} 崩溃", False, f"{et.__name__}: {ev}")
        return True


def kinds(c: FakeBsk) -> list[str]:
    out = []
    for a in c.calls:
        k = " ".join(a[:2]) if a[0] in ("cooperate", "tab") else a[0]
        if a[0] == "navigate":
            k += " +ctx" if "--context" in a else " (bootstrap)"
        out.append(k)
    return out


def open_(c: FakeBsk) -> dict[str, Any]:
    return bsk.open_search(c, "S1", QUERY, reuse_search_tab=True)


def runtime_cases() -> None:
    # 1. normal session: bootstrap navigate accepted (Windows BSK 0.4.1 path) — no cooperate wait, one navigate
    with guard(1):
        c = FakeBsk()
        r = open_(c)
        check("01 正常 session 导航成功", r["ok"] and len(c.navs()) == 1 and "--context" not in c.navs()[0]
              and c.n(lambda a: a[:2] == ["cooperate", "wait"]) == 0 and r["state"]["host"] == "search.jd.com"
              and r["evidence"]["task_tab_before"]["kind"] == "blank", kinds(c))
        check("01b 建立 session 后先只读核对任务标签页", kinds(c)[:3] == ["tab list", "tab list", "navigate (bootstrap)"], kinds(c))

    # 2+3+5. real refusal → wait → sync → tab still blank → ONE navigate with the fresh context + observation
    with guard(2):
        c = FakeBsk(navigate=[(ERR, REAL_INITIAL_TAB_REFUSAL), (OK, None)])
        r = open_(c)
        seq = kinds(c)
        i = seq.index("navigate (bootstrap)")
        check("02 首次导航 cooperation_sync_required 被识别", r["evidence"]["initial_navigate"]["error"]["category"] == "sync_required"
              and r["evidence"]["initial_navigate"]["error"]["effect_state"] == "none", r.get("evidence"))
        check("03 wait + sync 成功后重新取得控制权", seq[i + 1:i + 4] == ["cooperate wait", "cooperate sync", "tab list"]
              and r["evidence"]["recovery"]["steps"]["control"]["ok"], seq)
        nav2 = c.navs()[-1]
        check("05 同步成功但仍需导航：只导航一次且携带本次 context/observation", r["ok"] and len(c.navs()) == 2
              and nav2[nav2.index("--context") + 1] == "c1" and nav2[nav2.index("--observation") + 1] == "o1"
              and r["evidence"]["recovered"] == {"navigated": True, "already_on": None}, (seq, nav2))
        w = next(a for a in c.calls if a[:2] == ["cooperate", "wait"])
        check("03b cooperate wait 有界（--timeout-ms ≤ 25000）", int(w[w.index("--timeout-ms") + 1]) <= 25000, w)
        s = next(a for a in c.calls if a[:2] == ["cooperate", "sync"])
        check("03c 同步策略与其余采集调用一致（strict），不使用 --unverified", s[s.index("--policy") + 1] == "strict"
              and not any("--unverified" in a for a in c.calls), s)

    # 4. refusal arrived but the page is already on the target search URL → no second navigate
    with guard(3):
        c = FakeBsk(navigate=[(ERR, {**UNKNOWN_EFFECT_REFUSAL, "_url_after": TARGET})])
        r = open_(c)
        check("04 同步后目标页已加载，不重复导航", r["ok"] and len(c.navs()) == 1
              and r["evidence"]["recovered"] == {"navigated": False, "already_on": "target"}, kinds(c))
    with guard(4):
        c = FakeBsk(navigate=[(ERR, {**UNKNOWN_EFFECT_REFUSAL, "_url_after": "https://cfe.m.jd.com/privatedomain/risk_handler/"})],
                    state={"host": "cfe.m.jd.com", "url": "x", "restriction_tip": None})
        r = open_(c)
        check("04b 已被京东重定向（验证页）：不重复导航，交给风控检测", r["ok"] and len(c.navs()) == 1
              and str(r.get("restriction_tip") or "").startswith(("RISK_PAGE", "NON_SEARCH_HOST")), (kinds(c), r.get("restriction_tip")))

    # 6. sync keeps refusing / wait fails / sync without context → bounded, safe stop, no extra navigate
    with guard(5):
        c = FakeBsk(navigate=[(ERR, REAL_INITIAL_TAB_REFUSAL)], sync=[(ERR, REAL_INITIAL_TAB_REFUSAL)])
        r = open_(c)
        check("06 同步持续被拒：有界停止（2 轮 wait+sync）", not r["ok"] and r["stop_reason"] == bsk.BSK_SYNC_FAILED
              and c.n(lambda a: a[:2] == ["cooperate", "wait"]) == 2 and c.n(lambda a: a[:2] == ["cooperate", "sync"]) == 2
              and len(c.navs()) == 1, (kinds(c), r.get("stop_reason")))
    with guard(6):
        c = FakeBsk(navigate=[(ERR, REAL_INITIAL_TAB_REFUSAL)], wait=[(TIMEOUT, None)])
        r = open_(c)
        check("06b wait 超时：停止，不同步、不导航", not r["ok"] and r["stop_reason"] == bsk.BSK_SYNC_FAILED
              and c.n(lambda a: a[:2] == ["cooperate", "sync"]) == 0 and len(c.navs()) == 1, kinds(c))
    with guard(7):
        c = FakeBsk(navigate=[(ERR, REAL_INITIAL_TAB_REFUSAL)], sync=[(OK, {"tab_id": 7, "state": {"mode": "syncing"}})])
        r = open_(c)
        check("06c sync 无 context_id：不执行动作", not r["ok"] and r["stop_reason"] == bsk.BSK_SYNC_FAILED and len(c.navs()) == 1,
              kinds(c))
    with guard(8):
        c = FakeBsk(navigate=[(ERR, REAL_INITIAL_TAB_REFUSAL)],
                    sync=[(ERR, {"code": "permission_denied", "message": "frame", "data": {"reason": "page_load_failed",
                                                                                             "effect_state": "none"}})])
        r = open_(c)
        check("06d 页面加载失败与同步失败区分", not r["ok"] and r["stop_reason"] == bsk.BSK_PAGE_LOAD_FAILED, r.get("stop_reason"))

    # 7. person in control / task stopped / tab moved / tab on the person's own page → stop, never take control
    with guard(9):
        c = FakeBsk(navigate=[(ERR, REAL_INITIAL_TAB_REFUSAL)],
                    wait=[(OK, {"ready": False, "stopped": False, "state": {"mode": "human"}, "tab_id": 7})])
        r = open_(c)
        check("07 用户仍在操作：停止，不 sync、不抢控制权", not r["ok"] and r["stop_reason"] == bsk.BSK_HUMAN_CONTROL
              and c.n(lambda a: a[:2] == ["cooperate", "sync"]) == 0 and len(c.navs()) == 1, kinds(c))
    with guard(10):
        c = FakeBsk(navigate=[(ERR, REAL_INITIAL_TAB_REFUSAL)], wait=[(ERR, USER_ABORTED)])
        r = open_(c)
        check("07b 用户停止任务（user_aborted）：停止且不等待恢复", not r["ok"] and r["stop_reason"] == bsk.BSK_SESSION_ENDED
              and c.n(lambda a: a[:2] == ["cooperate", "wait"]) == 1 and len(c.navs()) == 1, kinds(c))
    with guard(11):
        c = FakeBsk(navigate=[(ERR, REAL_INITIAL_TAB_REFUSAL)], sync=[(ERR, USER_MOVED_TAB)])
        r = open_(c)
        check("07c 标签页被移出窗口（user_moved_tab）：停止", not r["ok"] and r["stop_reason"] == bsk.BSK_SESSION_ENDED
              and len(c.navs()) == 1, kinds(c))
    with guard(12):
        c = FakeBsk(navigate=[(ERR, {**REAL_INITIAL_TAB_REFUSAL, "_url_after": "https://www.example.com/"})], activity=2)
        r = open_(c)
        check("07d 用户把任务页打开到别的网站：不覆盖", not r["ok"] and r["stop_reason"] == bsk.BSK_TASK_TAB_CHANGED
              and len(c.navs()) == 1, kinds(c))
    with guard(13):
        c = FakeBsk(navigate=[(ERR, REAL_INITIAL_TAB_REFUSAL), (OK, None)], url="https://www.google.com/")
        r = open_(c)
        check("07e 无人工活动的浏览器起始页：同步后导航一次", r["ok"] and len(c.navs()) == 2 and "--context" in c.navs()[-1],
              kinds(c))
    with guard(14):
        c = FakeBsk(navigate=[(ERR, USER_ABORTED)])
        r = open_(c)
        check("07f 首次导航即 user_aborted：不 wait/sync，直接停止", not r["ok"] and r["stop_reason"] == bsk.BSK_SESSION_ENDED
              and c.n(lambda a: a[0] == "cooperate") == 0, kinds(c))

    # 8. navigation outcome unknown → never replayed
    with guard(15):
        c = FakeBsk(navigate=[(TIMEOUT, None)])
        r = open_(c)
        check("08 导航超时、结果不确定：不重放导航", not r["ok"] and r["stop_reason"] == bsk.BSK_NAVIGATION_UNCERTAIN
              and len(c.navs()) == 1, kinds(c))
    with guard(16):
        c = FakeBsk(navigate=[(ERR, UNKNOWN_EFFECT_REFUSAL)])
        r = open_(c)
        check("08b effect_state=unknown 且页面仍空白：不重放", not r["ok"] and r["stop_reason"] == bsk.BSK_NAVIGATION_UNCERTAIN
              and len(c.navs()) == 1, kinds(c))
    with guard(17):
        c = FakeBsk(navigate=[(ERR, REAL_INITIAL_TAB_REFUSAL), (ERR, UNKNOWN_EFFECT_REFUSAL)])
        r = open_(c)
        check("08c 同步后的导航也结果不确定：停止，总共只 2 次导航", not r["ok"] and r["stop_reason"] == bsk.BSK_NAVIGATION_UNCERTAIN
              and len(c.navs()) == 2, kinds(c))
    with guard(18):
        c = FakeBsk(navigate=[(OK, {"tab_id": 7, "url": TARGET, "reached": "load", "error_text": "net::ERR_NAME_NOT_RESOLVED"})])
        r = open_(c)
        check("08d 浏览器报告页面加载错误：页面加载失败，不当作空结果", not r["ok"] and r["stop_reason"] == bsk.BSK_PAGE_LOAD_FAILED,
              r.get("stop_reason"))
    # classification of the real refusal is exact
    with guard(19):
        cls = bsk.classify_bsk_failure({"ok": False, "exit_code": 1, "data": REAL_INITIAL_TAB_REFUSAL})
        check("02b 真实拒绝 JSON 字段完整保留", cls["code"] == "permission_denied" and cls["reason"] == "cooperation_sync_required"
              and cls["message"].startswith("The initial task tab changed") and cls["hint"] and cls["recovery"], cls)


def p5f_case(td: Path) -> Path:
    """9. navigate refused + sync fails → p5f stops before the collection loop: 0 scrolls, evidence kept."""
    fake = FakeBsk(navigate=[(ERR, REAL_INITIAL_TAB_REFUSAL)], sync=[(ERR, REAL_INITIAL_TAB_REFUSAL)])
    saved = (p5f.COLLECT_ROOT, p5f.bsk_rt.BskClient, p5f.bsk_rt.check_prereqs, p5f.bsk_rt.collect_one_page_bsk)
    entered: list[int] = []
    real_collect = p5f.bsk_rt.collect_one_page_bsk

    def counting_collect(*a: Any, **kw: Any) -> dict[str, Any]:  # the page loop's scroll/extract entry point
        entered.append(kw.get("page_index"))
        return real_collect(*a, **kw)

    p5f.COLLECT_ROOT = td / "p5f_runs"
    p5f.bsk_rt.BskClient = lambda exe=None: fake
    p5f.bsk_rt.check_prereqs = lambda client: {"daemon_ready": True, "browsers_list": [{"instance_id": "chrome-1"}]}
    p5f.bsk_rt.collect_one_page_bsk = counting_collect
    try:
        res = p5f.run_collect_all(query=QUERY, max_pages=3, search_timeout_seconds=300, backend=p5f.BACKEND_BSK,
                                  bsk_exe=Path("fake-bsk"), reuse_search_tab=False)
    finally:
        (p5f.COLLECT_ROOT, p5f.bsk_rt.BskClient, p5f.bsk_rt.check_prereqs, p5f.bsk_rt.collect_one_page_bsk) = saved
    rd = Path(res.get("run_dir") or next((td / "p5f_runs").iterdir()))
    cov = json.loads((rd / "coverage.json").read_text(encoding="utf-8"))
    ck = json.loads((rd / "checkpoint.json").read_text(encoding="utf-8"))
    comp = cov["completeness"]
    after = fake.calls[[i for i, a in enumerate(fake.calls) if a[0] == "navigate"][-1] + 1:]
    check("09 导航明确失败后滚动次数为 0（未进入商品采集循环）", fake.scrolls() == 0 and entered == [], (entered, kinds(fake)))
    # v4.2.3-p1: `status` (daemon query, no page access) verifies the session really ended after `session stop`
    check("09b 失败后不再读取/采集页面（只有协作同步、停止会话与停止后核对）",
          all(a[0] in ("cooperate", "tab", "session", "status") for a in after)
          and any(a[:2] == ["session", "stop"] for a in after),
          [" ".join(a[:2]) for a in after])
    check("09c p5f 结果：PARTIAL/PAUSED，停止原因为 BrowserSkill 同步失败，不是空结果/末页",
          not res.get("ok") and comp["integrity"] == "PARTIAL" and comp["stop_reason"] == bsk.BSK_SYNC_FAILED
          and ck["status"] == "PAUSED" and not comp["restricted"] and not comp["pagination_reached_end"]
          and f"browserskill_control:{bsk.BSK_SYNC_FAILED}" in comp["incomplete_reasons"] and cov.get("pages") == [], comp)
    fail = json.loads((rd / "bsk_control_failure.json").read_text(encoding="utf-8"))
    osr = json.loads((rd / "bsk_open_search.json").read_text(encoding="utf-8"))
    raw_err = osr["evidence"]["initial_navigate"]["raw"]["data"]
    check("09d 保存完整原始错误、session 与恢复过程证据",
          fail["session_id"] == "S1" and fail["scrolls_issued"] == 0 and fail["bsk_error"]["reason"] == "cooperation_sync_required"
          and raw_err["message"] == REAL_INITIAL_TAB_REFUSAL["message"] and raw_err["data"]["recovery"] == RECOVERY
          and len(osr["evidence"]["recovery"]["steps"]["control"]["attempts"]) == 4
          and (rd / "bsk_session_start.json").exists() and (rd / "bsk_prereq.json").exists(), fail)
    return rd


def p5p_p10_cases(td: Path, rd: Path) -> None:
    """10. the stop reaches p5p (batch stop, right wording) and the WorkBuddy-facing text."""
    def T(sku: str, red: str, q: str) -> dict[str, Any]:
        return {"business_sku": sku, "expected_model": sku, "red_line": Decimal(red), "red_line_source": f"合成 {sku}",
                "expected_brand": None, "search_query": q, "packaging": {"box": "20", "mid": "-", "unit": "箱"},
                "packaging_text": "合成", "source_row": 0, "decision": p5p.ELIGIBLE}
    tS, tA = T("B913A1S", "89", QUERY), T("B913A", "127", "清风 B913A")
    bd = td / "batch"
    bd.mkdir()
    ck = p5p.run_batch(bd, [tS, tA], collector=None, offline_runs={"B913A1S": rd}, label="合成")
    e = ck["skus"][0]
    check("10 p5p：BrowserSkill 控制失败 → 批次停止，第二个 SKU 不运行",
          e["status"] == p5p.ST_STOPPED and ck["stop_reason"].startswith("B913A1S: BrowserSkill")
          and ck["skus"][1]["status"] == p5p.ST_PENDING, (e.get("status"), ck.get("stop_reason")))
    check("10b p5p：不误报卡位膨胀/提取率/京东访问限制",
          "卡位" not in ck["stop_reason"] and "提取率" not in ck["stop_reason"] and "访问限制" not in ck["stop_reason"]
          and "slot_quality" not in e and e["bsk_control_failure"]["bsk_reason"] == "cooperation_sync_required", ck["stop_reason"])
    msg = band.stop_text(ck["stop_reason"])
    check("10c WorkBuddy 阶段文字：BrowserSkill 控制权，不是京东限制", msg.startswith("BrowserSkill") and "京东访问限制" not in msg, msg)
    tinfo = {"afh_source": "synthetic", "afh_sha256": "0" * 64, "targets": [tS, tA], "excluded": [], "remaining": []}
    s = band.write_band_reports(bd, ck, tinfo, td / "report", excel_name="合成.xlsx", banner=None)
    html = Path(s["paths"]["html"]).read_text(encoding="utf-8")
    check("10d 看板显示 BrowserSkill 暂停说明（深色模板不变）", "BrowserSkill 未取得 Chrome 任务标签页的控制权" in html
          and "--bg:#0B1222" in html and "PriceRadar · 京东价格监控看板</title>" in html, s["paths"])

    # a non-BSK run that counted no card at all: honest stop, not a false 卡位 alarm
    rz = td / "zero"
    (rz / "pages").mkdir(parents=True)
    (rz / "coverage.json").write_text(json.dumps({"run_id": "zero", "query": "清风 B913A", "pages": [],
                                                  "completeness": {"integrity": "PARTIAL", "stop_reason": "NO_VISIBLE_CANDIDATES",
                                                                   "restricted": False, "budget_hit": False,
                                                                   "page_failures": ["page_1_no_visible_candidates"]},
                                                  "card_price_capture": {"card_occurrences": 0, "price_ok": 0, "shop_ok": 0}}),
                                      encoding="utf-8")
    (rz / "checkpoint.json").write_text(json.dumps({"status": "PARTIAL"}), encoding="utf-8")
    (rz / "card_occurrences.json").write_text("[]", encoding="utf-8")
    for name in ("all_candidates.json", "occurrences.json", "no_sku_ad_tiles.json"):
        (rz / name).write_text("[]", encoding="utf-8")
    bd2 = td / "batch2"
    bd2.mkdir()
    ck2 = p5p.run_batch(bd2, [tA, tS], collector=None, offline_runs={"B913A": rz}, label="合成")
    check("10e 0 张卡片的非 BSK 运行：如实停止，不报卡位/提取率", "未采集到任何商品卡片" in str(ck2.get("stop_reason"))
          and "卡位质量门禁" not in str(ck2.get("stop_reason")) and "提取率" not in str(ck2.get("stop_reason"))
          and ck2["skus"][1]["status"] == p5p.ST_PENDING, ck2.get("stop_reason"))


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    runtime_cases()
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        with guard(100):
            rd = p5f_case(td)
            p5p_p10_cases(td, rd)
    for name, ok, detail in RESULTS:
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  :: {detail}"))
    n_ok = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"BSK_COOP_SYNC_TEST {n_ok}/{len(RESULTS)}")
    return 0 if n_ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
