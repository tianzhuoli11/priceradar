"""P5-2 L1 live test: ONE page jump 1 → 3 through JD's visible pager input 「到第 N 页」 + Enter, on a B913A1S search page
the user opened by hand in the BrowserSkill Agent Window. Runs the synced test runtime's page-jump-v1 state machine
(C:\\PR5R\\runtime\\scripts\\priceradar_page_jump.py) unchanged, behind a hard safety wrapper:

  * at most 40 BSK calls for the test (session start, the jump, session stop, status) — ledger.json; the 2
    preflight calls (status, browsers) are recorded in the same ledger and reported separately;
  * the jump phase at most 180 s (no call is started after that);
  * at most ONE recovery from a sync-required refusal in the whole test (a 2nd refusal stops at once) and at most ONE
    settled resync (--settle);
  * Enter is pressed at most once (a 2nd press only as the strict-cooperation resend of a press BSK refused with
    effect_state=none);
  * allowed commands only: status, browsers, session start/stop, cooperate sync --policy strict, evaluate (never
    --unverified), scroll-to / fill 3 / press Enter on the pager input selector, wait-for-element, wait-ms.
    No navigate, click, reload, URL guessing or JD interface;
  * NO fallback walk: a FALLBACK_WALK outcome of the module is recorded as "L1 not passed" and nothing else happens.

  python l1_jump.py precheck     # status + browsers (2 calls)
  python l1_jump.py start        # session start --focus (1 call): the Agent Window for the user
  python l1_jump.py jump         # the test (after the user opened page 1 and confirmed)
  python l1_jump.py stop         # session stop + status (2 calls)
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RT = Path(r"C:\PR5R\runtime")
sys.path.insert(0, str(RT / "scripts"))
import p5_bsk_runtime as bsk  # noqa: E402
import priceradar_page_jump as pj  # noqa: E402

BASE = RT / "artifacts" / "p5_2"
BUDGET_CALLS = 40
BUDGET_S = 180.0
QUERY, FROM_PAGE, TARGET = "B913A1S", 1, 3
WAIT_S = 5  # page-jump-v2 wait_s: after the module's 2.5 s quiet wait, at most 5 s for new products to appear
ALLOWED = {"status", "browsers", "session", "cooperate", "evaluate", "scroll-to", "fill", "press", "wait-for-element", "wait-ms",
           "read"}


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class L1Abort(Exception):
    pass


def run_dir() -> Path:
    BASE.mkdir(parents=True, exist_ok=True)
    cur = BASE / "l1_current.txt"
    if cur.exists():
        return Path(cur.read_text(encoding="utf-8").strip())
    d = BASE / ("l1_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    d.mkdir(parents=True)
    cur.write_text(str(d), encoding="utf-8")
    return d


def find_value(res: dict[str, Any]) -> Any:
    d = res.get("data")
    v = d.get("value") if isinstance(d, dict) and "value" in d else None
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except json.JSONDecodeError:
            pass
    return v


class Guarded:
    """BskClient stand-in (same run(args, timeout=) interface) enforcing the L1 rules."""

    def __init__(self, d: Path) -> None:
        self.d = d
        self.c = bsk.BskClient()
        self.lp = d / "ledger.json"
        self.led = json.loads(self.lp.read_text(encoding="utf-8")) if self.lp.exists() else {"calls": []}
        self.t_jump: float | None = None
        self.refusals = {"init": 0, "op": 0}
        self.settle_n = {"init": 0, "op": 0}
        self.phase = "init"  # → "op" after the first valid strict evaluate of the jump
        self.presses: list[dict[str, Any]] = []
        self.abort: str | None = None
        self.preflight = False

    @property
    def used(self) -> int:
        return len(self.led["calls"])

    @property
    def test_used(self) -> int:
        return sum(1 for c in self.led["calls"] if not c.get("preflight"))

    def save(self) -> None:
        self.lp.write_text(json.dumps(self.led, ensure_ascii=False, indent=1), encoding="utf-8")

    def _deny(self, why: str) -> None:
        self.abort = why
        raise L1Abort(why)

    def run(self, args: list[str], *, timeout: int = 120) -> dict[str, Any]:
        sub = args[0]
        if self.abort:
            raise L1Abort(self.abort)
        if sub not in ALLOWED or "--unverified" in args:
            self._deny(f"command not allowed in L1: {args[:2]}")
        if sub == "cooperate" and (args[1:2] != ["sync"] or "strict" not in args):
            self._deny("only `cooperate sync --policy strict` is allowed")
        if sub == "session" and args[1:2] not in (["start"], ["stop"]):
            self._deny(f"session {args[1:2]} not allowed")
        if sub == "read" and (args[args.index("--selector") + 1] != "[data-sku]" or pj.SETTLE_FIELDS not in args):
            self._deny("passive read is allowed only for the product-id stability check")
        if sub in ("scroll-to", "fill", "press") and pj.INPUT_SELECTOR not in args:
            self._deny(f"{sub} outside the pager input")
        if sub == "fill" and args[args.index("--value") + 1] != str(TARGET):
            self._deny("fill value is not the target page")
        if sub == "press":
            if args[1] != "Enter":
                self._deny("only Enter may be pressed")
            if self.presses:  # user rule 2026-12-08: exactly ONE Enter, even after a confirmed no-effect refusal
                self._deny("Enter was already submitted once: no second Enter in L1 (user rule), result recorded as is")
        if "--settle" in args:
            if self.settle_n[self.phase] >= 1:
                self._deny(f"a 2nd settled resync in the {self.phase} phase is not allowed (limit: one per phase)")
            self.settle_n[self.phase] += 1
        is_stop = sub == "session" and args[1:2] == ["stop"]
        reserve = 0 if is_stop or sub == "status" else 2  # always keep 2 calls for session stop + status
        if self.test_used >= BUDGET_CALLS - reserve:
            self._deny(f"call budget reached ({self.test_used}/{BUDGET_CALLS}, 2 kept for session stop)")
        if self.t_jump is not None and not is_stop and time.monotonic() - self.t_jump > BUDGET_S:
            self._deny(f"time budget {BUDGET_S:.0f} s reached")
        t0 = time.perf_counter()
        res = self.c.run(args, timeout=timeout)
        ms = round((time.perf_counter() - t0) * 1000)
        err = None if res.get("ok") else bsk._bsk_error_payload(res)
        sync_req = bool(err and bsk.is_sync_required_error(err))
        n = self.used + 1
        rec = {"n": n, "cmd": sub + ("" if len(args) < 2 or args[1].startswith("-") else " " + args[1]),
               "flags": [a for a in args if a.startswith("--")], "ok": bool(res.get("ok")), "ms": ms, "at": now(),
               "t_jump_s": None if self.t_jump is None else round(time.monotonic() - self.t_jump, 2)}
        if err:
            cls = bsk.classify_bsk_failure(res)
            rec["error"] = {"category": cls.get("category"), "code": err.get("code"), "reason": cls.get("reason"),
                            "effect_state": bsk._effect_state(err), "message": str(err.get("message") or "")[:200]}
        if sub == "evaluate" and res.get("ok"):
            v = find_value(res)
            if isinstance(v, dict) and isinstance(v.get("probe"), dict) and isinstance(v.get("state"), dict):
                pv = v["probe"]
                rec["probe"] = {k: pv.get(k) for k in ("keyword_param", "search_box", "sort", "pager", "input",
                                                        "document_visibility", "data_sku_count")}
                v = v["state"]
            if isinstance(v, dict) and "unique_ids" in v:
                rec["state"] = {"page": v.get("current_page_hint"), "page_source": v.get("page_source"),
                                "total_hint": v.get("total_pages_hint"), "cards": len(v.get("unique_ids") or []),
                                "loading": v.get("loading_hint"), "risk": bsk.risk_tip_from_state(v),
                                "ids": [str(x) for x in v.get("unique_ids") or []]}
            elif isinstance(v, dict) and "pager" in v:
                rec["probe"] = {k: v.get(k) for k in ("keyword_param", "search_box", "sort", "pager", "input",
                                                       "document_visibility", "data_sku_count")}
        if sub == "read" and res.get("ok"):
            items = (res.get("data") or {}).get("items") or []
            rec["passive_ids"] = len(items)
        if sub == "fill" or sub == "press":
            rec["value_or_key"] = args[args.index("--value") + 1] if sub == "fill" else args[1]
        if self.preflight:
            rec["preflight"] = True
        if sub == "press":
            self.presses.append({"n": n, "ok": bool(res.get("ok")),
                                 "refused_no_effect": bool(err and sync_req and bsk._effect_state(err) in (None, "none"))})
        (self.d / "calls").mkdir(exist_ok=True)
        (self.d / "calls" / f"{n:03d}_{sub}.json").write_text(
            json.dumps({"args": [a if len(a) < 300 else a[:120] + "…(script)" for a in args], "result": bsk.sanitize(res)},
                       ensure_ascii=False, indent=1), encoding="utf-8")
        rec["phase"] = self.phase
        self.led["calls"].append(rec)
        self.save()
        if sync_req:
            self.refusals[self.phase] += 1
            if self.refusals[self.phase] >= 2:
                self._deny(f"a 2nd sync-required refusal in the {self.phase} phase: its one resync is used up — safe pause")
        if sub == "evaluate" and res.get("ok") and self.t_jump is not None:
            self.phase = "op"
        return res


def summarize(d: Path, g: Guarded, jr: dict[str, Any], wall_s: float) -> dict[str, Any]:
    calls = g.led["calls"]
    states = [c for c in calls if c.get("state")]
    probes = [c for c in calls if c.get("probe")]
    before = states[0]["state"] if states else {}
    after_state = jr.get("state_after") if isinstance(jr.get("state_after"), dict) else None
    after = ({"page": after_state.get("current_page_hint"), "cards": len(after_state.get("unique_ids") or []),
              "loading": after_state.get("loading_hint"), "ids": [str(x) for x in after_state.get("unique_ids") or []]}
             if after_state else (states[-1]["state"] if states else {}))
    pre_submit_ids = set()
    for c in states:  # every state read before Enter = the before-grid (it may only grow: lazy load)
        if g.presses and c["n"] > g.presses[0]["n"]:
            break
        pre_submit_ids |= set(c["state"]["ids"])
    after_ids = set(after.get("ids") or [])
    fill_probe = next((c["probe"] for c in probes if g.presses and c["n"] < g.presses[0]["n"]
                       and any(x["cmd"] == "fill" and x["n"] < c["n"] for x in calls)), None)
    passed = jr.get("outcome") == pj.ARRIVED and not g.abort
    out = {
        "schema": "p5-2-l1-v1", "at": now(), "query": QUERY, "from_page": FROM_PAGE, "target_page": TARGET,
        "runtime": str(RT), "rules": jr.get("rules"),
        "L1_passed": passed,
        "outcome": jr.get("outcome"), "reason": jr.get("reason"), "reason_zh": jr.get("reason_zh"),
        "stop_code": jr.get("stop_code"), "guard_abort": g.abort,
        "enter": {"presses": g.presses,
                  "press_results": [{k: c.get(k) for k in ("n", "ok", "ms", "error")} for c in calls if c["cmd"] == "press"]},
        "before": {"precheck_state": {k: before.get(k) for k in ("page", "page_source", "total_hint", "cards", "loading", "risk")},
                   "probe": jr.get("context", {}).get("probe_before"), "pre_submit": jr.get("context", {}).get("pre_submit")},
        "input_after_fill": (fill_probe or {}).get("input"),
        "after": {"state": {k: after.get(k) for k in ("page", "cards", "loading")}, "probe": jr.get("context", {}).get("probe_after")},
        "grid": {"before_ids": len(pre_submit_ids), "after_ids": len(after_ids),
                 "overlap": len(pre_submit_ids & after_ids), "new_after": len(after_ids - pre_submit_ids)},
        "state_reads": [{"n": c["n"], "t_jump_s": c["t_jump_s"], **{k: v for k, v in c["state"].items() if k != "ids"}} for c in states],
        "init_resyncs_module": jr.get("init_resyncs"), "op_resyncs_module": jr.get("op_resyncs"),
        "sync_required_refusals": g.refusals, "settled_resyncs": g.settle_n,
        "settle_checks": jr.get("settle_checks"), "settle_waited_ms": jr.get("settle_waited_ms"),
        "scroll_ok": next((x.get("ok") for x in jr.get("steps") or [] if x.get("step") == "scroll_to_input"), None),
        "fill_ok": next((x.get("ok") for x in jr.get("steps") or [] if x.get("step") == "fill_page_number"), None),
        "input_after_fill_module": (jr.get("context") or {}).get("input_after_fill"),
        "bsk_calls_total": g.used, "bsk_calls_test": g.test_used,
        "bsk_calls_preflight": g.used - g.test_used, "arrival_wait_s": WAIT_S,
        "bsk_calls_jump_phase": sum(1 for c in calls if c.get("t_jump_s") is not None),
        "jump_wall_s": round(wall_s, 2), "module_wall_ms": jr.get("wall_ms"),
        "steps": jr.get("steps"),
    }
    (d / "l1_report.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")
    cmd = sys.argv[1]
    d = run_dir()
    g = Guarded(d)
    if cmd == "precheck":
        g.preflight = True
        st = g.run(["status"], timeout=40)
        br = g.run(["browsers"], timeout=40)
        sd = st.get("data") if isinstance(st.get("data"), dict) else {}
        pick = bsk.pick_browser(br.get("data"), None)
        info = {"dir": str(d), "daemon_ok": bool(st.get("ok")), "version": sd.get("version"),
                "protocol": sd.get("protocol_version"), "sessions": len(sd.get("sessions") or []),
                "pick": {k: pick.get(k) for k in ("selector", "name", "version", "connected")} if isinstance(pick, dict) else pick,
                "calls_used": g.used}
        (d / "precheck.json").write_text(json.dumps({"status": bsk.sanitize(st), "browsers": bsk.sanitize(br), "summary": info},
                                                    ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps(info, ensure_ascii=False, indent=1))
    elif cmd == "start":
        pk = json.loads((d / "precheck.json").read_text(encoding="utf-8"))["summary"]["pick"]
        r = g.run(["session", "start", "--focus", "--browser", str(pk.get("selector")), "--name", "priceradar-p52-l1",
                   "--agent-name", "PriceRadar P5-2 L1 跳页测试"], timeout=90)
        dd = r.get("data") if isinstance(r.get("data"), dict) else {}
        sid = dd.get("session_id") or dd.get("id")
        (d / "session.json").write_text(json.dumps({"session_id": sid, "at": now(), "raw": bsk.sanitize(r)}, ensure_ascii=False,
                                                   indent=1), encoding="utf-8")
        print(json.dumps({"ok": bool(r.get("ok") and sid), "session_id": sid, "calls_used": g.used}, ensure_ascii=False))
    elif cmd == "jump":
        sid = json.loads((d / "session.json").read_text(encoding="utf-8"))["session_id"]
        if (d / "l1_report.json").exists():
            raise SystemExit("L1 already ran once in this directory: no second test")
        (d / "l1_report.json").write_text('{"started": true}', encoding="utf-8")  # one-shot marker
        g.t_jump = time.monotonic()
        jr = pj.jump_to_page(bsk, g, sid, query=QUERY, from_page=FROM_PAGE, target_page=TARGET,
                             max_pages_safety=60, wait_s=WAIT_S)
        wall = time.monotonic() - g.t_jump
        (d / "jump_result.json").write_text(json.dumps(bsk.sanitize(jr), ensure_ascii=False, indent=1), encoding="utf-8")
        out = summarize(d, g, jr, wall)
        print(json.dumps({k: v for k, v in out.items() if k not in ("steps", "state_reads")}, ensure_ascii=False, indent=1))
        print(json.dumps(out["state_reads"], ensure_ascii=False))
    elif cmd == "stop":
        sid = json.loads((d / "session.json").read_text(encoding="utf-8"))["session_id"]
        r = g.run(["session", "stop", str(sid)], timeout=60)
        st = g.run(["status"], timeout=40)
        sd = st.get("data") if isinstance(st.get("data"), dict) else {}
        listed = any(isinstance(x, dict) and str(x.get("session_id") or x.get("id")) == str(sid) for x in sd.get("sessions") or [])
        print(json.dumps({"stop_ok": bool(r.get("ok")), "still_listed": listed, "calls_used": g.used}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
