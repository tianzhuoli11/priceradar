"""v4.2.3-p5 R3 offline: fast_error_evidence — full evidence of a failed fast-scan scroll command.

Background: in the 2026-12-06 live A/B, page 3 of the fast scan fell back to p4 with `page_bottom_not_reached`, but the
BrowserSkill error code of the failed step was not recorded. fast_error_evidence() now keeps the code, reason, message,
effect state, whether a sync is required, the observed change (scope / part / role / field / change / phase / name),
the change counts and examples, and which receipt the command used.

Inputs: the REAL BrowserSkill 0.6.0 refusal of a strict `evaluate --depends-on .plugin_goodsContainer` on JD page 4
(fixtures/real_bsk060_countdown_refusal_20261206.json), wrapped exactly as BskClient.run + eval_json return it, plus
the JdSim fake page from p5_scan_profile_test for the integration cases. No JD, no BrowserSkill.

  python scripts/fixtures/p5_fast_error_evidence_test.py
"""
from __future__ import annotations

import copy
import importlib.util
import json
import os
import sys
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


spt = load("t_scan_profile", HERE / "p5_scan_profile_test.py")  # JdSim, make_page, run_page (same runtime modules)
bsk = spt.bsk
REAL = json.loads((HERE / "real_bsk060_countdown_refusal_20261206.json").read_text(encoding="utf-8"))
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond: Any, detail: Any = "") -> None:
    RESULTS.append((name, bool(cond), "" if cond else str(detail)[:900]))


def as_eval_json(data: dict[str, Any], *, ctx: str | None = "ctx-1", obs: str | None = None, dep: list[str] | None = None) -> dict[str, Any]:
    """What eval_json returns for a refused evaluate (value = the error object when bsk prints no `value`)."""
    raw = {"ok": False, "exit_code": 1, "cmd": ["bsk.exe", "--json", "evaluate", "--session", "S", "<js>"], "data": data, "stderr": None}
    return {"ok": False, "value": data, "context_id": ctx, "observation_id": obs, "depends_on": dep, "raw": bsk.sanitize(raw)}


def unit_cases() -> None:
    data = copy.deepcopy(REAL["data"])
    ev = bsk.fast_error_evidence(as_eval_json(data, dep=[".plugin_goodsContainer"]), phase="bottom_step", scroll_pass=2)
    oc = ev["observed_change"] or {}
    check("E1 真实拒绝：错误码 permission_denied / 原因 cooperation_sync_required / 副作用 none / 需重新同步",
          ev["code"] == "permission_denied" and ev["reason"] == "cooperation_sync_required" and ev["effect_state"] == "none"
          and ev["sync_required"] is True, ev)
    check("E2 真实拒绝：命令阶段与扫描轮次原样记录（bottom_step，第 2 轮）", ev["phase"] == "bottom_step" and ev["scroll_pass"] == 2, ev)
    check("E3 真实拒绝：观察变化 = 依赖范围（scope=dependency, part=region, role=generic, field=name, change=changed, phase=decision）",
          oc == {"scope": "dependency", "part": "region", "role": "generic", "field": "name", "change": "changed", "phase": "decision"}, oc)
    check("E4 真实拒绝：变化区域名称以「搜索 购物灵感」开头（依赖 .plugin_goodsContainer 的区域包含倒计时所在的购物灵感模块）",
          str(ev["observed_change_name"] or "").startswith("搜索 购物灵感") and len(ev["observed_change_name"]) <= 120,
          ev["observed_change_name"])
    check("E5 真实拒绝：变化计数 added 0 / changed 2 / removed 0，示例为倒计时「00:29:57后失效」",
          ev["observed_changes"] == {"added": 0, "changed": 2, "removed": 0} and ev["observed_examples"]
          and all(x == "00:29:57后失效" for x in ev["observed_examples"]), (ev["observed_changes"], ev["observed_examples"]))
    check("E6 回执记录：用了 context、没有 observation（依赖模式），不带 --unverified",
          ev["receipt"] == {"context_id": True, "observation_id": False, "sync_ok": None}
          and "--unverified" not in REAL["cmd_flags"] and REAL["depends_on"] == [".plugin_goodsContainer"], (ev["receipt"], REAL["cmd_flags"]))
    long = copy.deepcopy(data)
    long["message"] = "x" * 500
    long["data"]["observed_change"]["name"] = "y" * 400
    long["data"]["observed_changes"]["examples"] = [{"after": "z" * 200}] * 9
    ev2 = bsk.fast_error_evidence(as_eval_json(long), phase="jump", scroll_pass=0)
    check("E7 截断上限：消息 ≤200、区域名 ≤120、示例最多 3 条且每条 ≤60 字符（证据可读、不撑爆断点文件）",
          len(ev2["message"]) == 200 and len(ev2["observed_change_name"]) == 120 and len(ev2["observed_examples"]) == 3
          and all(len(x) == 60 for x in ev2["observed_examples"]), (len(ev2["message"]), len(ev2["observed_change_name"]), ev2["observed_examples"]))
    to = {"ok": False, "error": "timeout: Command '...' timed out after 45 seconds", "cmd": ["bsk.exe"]}
    ev3 = bsk.fast_error_evidence({"ok": False, "value": None, "raw": bsk.sanitize(to)}, phase="bottom_step", scroll_pass=1)
    check("E8 超时（bsk 没有返回 JSON）：不崩溃，记为 bsk_call_failed，无观察变化，不判为需同步",
          ev3["code"] is None and ev3["message"] == "bsk_call_failed" and ev3["observed_change"] is None and ev3["sync_required"] is False, ev3)
    human = {"code": "permission_denied", "message": "A person is controlling this tab", "data": {"reason": "human_control", "effect_state": "none"}}
    ev4 = bsk.fast_error_evidence(as_eval_json(human), phase="jump", scroll_pass=0)
    check("E9 人工接管类拒绝：原因 human_control 原样记录，不判为普通同步失效（不得自动重试）",
          ev4["reason"] == "human_control" and ev4["sync_required"] is False and ev4["observed_change"] is None, ev4)
    unk = {"code": "unknown", "message": "The click may have happened", "data": {"reason": "action_outcome_unknown", "effect_state": "unknown"}}
    ev5 = bsk.fast_error_evidence(as_eval_json(unk), phase="jump", scroll_pass=0)
    check("E10 结果不确定（effect_state=unknown）：如实记录 unknown，供上层先核对页面状态、绝不重复点击",
          ev5["effect_state"] == "unknown" and ev5["sync_required"] is False, ev5)
    check("E11 成功的命令没有错误负载", bsk._bsk_error_payload({"ok": True, "value": {"y": 1}}) is None)


class RefusingSim(spt.JdSim):
    """JdSim whose N-th scroll script of the given kind is refused with the REAL 12-06 BrowserSkill refusal."""

    def __init__(self, *a: Any, refuse_script: str, refuse_nth: int = 0, **k: Any):
        super().__init__(*a, **k)
        self.refuse_script, self.refuse_nth, self.seen = refuse_script, refuse_nth, 0

    def _evaluate(self, args: list[str]) -> dict[str, Any]:
        if args[3] == self.refuse_script:
            n = self.seen
            self.seen += 1
            if n == self.refuse_nth and self._strict(args):  # a valid receipt, consumed by the refusal (as BSK does)
                self.refusals += 1
                return self._res(args, spt.ERR, copy.deepcopy(REAL["data"]))
        return super()._evaluate(args)  # every other call: the simulator's own strict check, once


def run_fast(pages: list[dict[str, Any]], **kw: Any) -> tuple[dict[str, Any], Any]:
    sim = RefusingSim(copy.deepcopy(pages), **kw)
    sim.goto(1)
    client = bsk.RecordingClient(sim)
    res = bsk.collect_one_page_bsk(client, spt.SID, query=spt.QUERY, page_index=1, expected_page=1, log=spt.quiet,
                                   scan_profile="fast", reference_slots=None, fast_settle=True)
    return res, sim


def integration_cases() -> None:
    pages = [spt.make_page(1, [30, 30])]
    rp, _sp, _cp = spt.run_page(bsk, "p4", pages)
    truth = sorted({r["jd_product_id"] for r in rp.get("rows") or []})
    for script, name, want_phase, want_reason in ((bsk.SCROLL_JUMP_JS, "跳转（jump）", "jump", "jump_eval_failed"),
                                                  (bsk.SCROLL_STEP_JS, "下探到底（bottom_step）", "bottom_step", "page_bottom_not_reached")):
        res, sim = run_fast(pages, refuse_script=script)
        fs = res.get("fast_scan") or {}
        errs = fs.get("errors") or []
        se_ = [e for e in res.get("scroll_errors") or [] if e.get("reason") in ("jump_eval_failed", "bottom_step_eval_failed")]
        ev = errs[0] if errs else {}
        check(f"I1 {name}被真实拒绝：快速扫描回退 p4，回退原因 {want_reason}",
              fs.get("outcome") == "FALLBACK_P4" and fs.get("fallback_reason") == want_reason and sim.refusals >= 1,
              (fs.get("outcome"), fs.get("fallback_reason"), sim.refusals))
        check(f"I2 {name}：完整失败证据写入页面结果（错误码/原因/阶段/依赖范围/区域名/倒计时示例）",
              ev.get("phase") == want_phase and ev.get("code") == "permission_denied" and ev.get("reason") == "cooperation_sync_required"
              and (ev.get("observed_change") or {}).get("scope") == "dependency"
              and str(ev.get("observed_change_name") or "").startswith("搜索 购物灵感")
              and "00:29:57后失效" in (ev.get("observed_examples") or []), ev)
        check(f"I3 {name}：scroll_errors 同时带 bsk_code / bsk_reason / effect_state（汇总与 perf 可直接统计）",
              se_ and se_[0].get("bsk_code") == "permission_denied" and se_[0].get("bsk_reason") == "cooperation_sync_required"
              and se_[0].get("effect_state") == "none", se_)
        ids = sorted({r["jd_product_id"] for r in res.get("rows") or []})
        check(f"I4 {name}：回退后 p4 仍完整采到同一商品集合，页面确认结论不变（回退不丢数据）",
              ids == truth and res.get("page_load_coverage") == rp.get("page_load_coverage"),
              (len(ids), len(truth), res.get("page_load_coverage"), rp.get("page_load_coverage")))
        check(f"I5 {name}：严格协作未被破坏（无 --unverified，每个动作带未用过的 context）", not sim.violations, sim.violations[:3])
        check(f"I6 {name}：被拒绝的滚动没有被立即原样重发（拒绝后先回退，不在同一回执上重试）",
              sim.seen >= 1 and not any(c[0] == "evaluate" and "--unverified" in c for c in sim.calls), sim.seen)


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    unit_cases()
    integration_cases()
    for name, ok, detail in RESULTS:
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  :: {detail}"))
    n_ok = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"P5_FAST_ERROR_EVIDENCE_TEST {n_ok}/{len(RESULTS)}")
    return 0 if n_ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
