"""R3-B offline research: BrowserSkill 0.6.0 passive `read` / `extract list` vs strict `evaluate --depends-on` on a LOCAL
static copy of the real JD result page (R3 probe page.html, scripts / external resources / image URLs removed) with a
local ticking 「…后失效」 countdown injected into the 「购物灵感」 block. Served on 127.0.0.1 only: no JD server is
contacted. Allowed BSK commands: status, browsers, session start/stop, navigate (127.0.0.1 only), cooperate wait/sync
(--policy strict), evaluate (strict, never --unverified), read, extract, wait-ms. Budget: 30 calls.

  python r3b_local.py build            # local pages only (0 calls)
  python r3b_local.py run              # the experiment (≤30 calls)
"""
from __future__ import annotations

import functools
import http.server
import importlib.util
import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SRC = Path(r"C:\PR5R\runtime\artifacts\r3_probe\20261207T112405Z\page.html")
OUT = Path(r"C:\PR5R\runtime\artifacts\r3b_local")
BSK = Path(r"C:\Users\tianz\.local\bin\bsk.exe")
BUDGET = 30
GRID = "._goodsContainer_bryc4_2"
spec = importlib.util.spec_from_file_location("rp", HERE / "r3_probe.py")
rp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rp)
FIELDS = [{"key": "sku", "read": "attribute", "attribute": "data-sku"},
          {"key": "main", "selector": 'span[class^="_price_"], span[class*=" _price_"]', "read": "text"},
          {"key": "gray", "selector": 'span[class^="_gray_"], span[class*=" _gray_"]', "read": "text"},
          {"key": "shop", "selector": 'span[class^="_name_"], span[class*=" _name_"]', "read": "text"},
          {"key": "title", "selector": 'div[class*="_goods_title_container_"] span[title]', "read": "attribute", "attribute": "title"}]
COUNTDOWN_JS = """<script>(function(){var s=29*60+57,el=document.getElementById('pr-countdown');
function f(n){return (n<10?'0':'')+n}
setInterval(function(){s=s>0?s-1:0;el.textContent='00:'+f(Math.floor(s/60))+':'+f(s%60)+'后失效';},1000);})();</script>"""


def build() -> dict[str, Any]:
    h = SRC.read_text(encoding="utf-8", errors="replace")
    h = re.sub(r"<script\b.*?</script>", "", h, flags=re.S | re.I)
    h = re.sub(r"<noscript\b.*?</noscript>", "", h, flags=re.S | re.I)
    h = re.sub(r"<iframe\b.*?(</iframe>|/?>)", "", h, flags=re.S | re.I)
    h = re.sub(r"<(link|base|meta)\b[^>]*>", "", h, flags=re.I)
    h = re.sub(r'\s(src|srcset|data-src|data-loading|poster|background)="[^"]*"', "", h, flags=re.I)
    h = re.sub(r"url\([^)]*\)", "none", h, flags=re.I)
    h = re.sub(r"@import[^;]*;", "", h, flags=re.I)
    leaks = [m for m in (re.findall(r"\ssrc=", h, re.I) + re.findall(r"url\(", h, re.I) + re.findall(r"@import", h, re.I))]
    h = re.sub(r"<head\b[^>]*>", lambda m: m.group(0) + '<meta charset="utf-8">', h, count=1, flags=re.I)
    anchor = '<span class="_headText_11wz9_23">'
    assert h.count(anchor) == 1, h.count(anchor)
    i = h.index(anchor)
    j = h.index("</span>", i) + len("</span>")
    cd = h[:j] + '<span id="pr-countdown">00:29:57后失效</span>' + h[j:]
    cd = cd.replace("</body>", COUNTDOWN_JS + "</body>", 1)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "countdown.html").write_text(cd, encoding="utf-8")
    (OUT / "quiet.html").write_text(h, encoding="utf-8")
    info = {"src": str(SRC), "bytes": len(h), "external_fetch_leaks": len(leaks), "data_sku": h.count("data-sku="),
            "countdown_injected": cd.count("pr-countdown") == 2}
    (OUT / "build.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    return info


class Client:
    def __init__(self) -> None:
        self.n, self.log = 0, []

    def run(self, args: list[str], label: str, timeout: int = 60) -> dict[str, Any]:
        a0 = args[0]
        if a0 in ("click", "fill", "press", "scroll-to", "wheel", "reload", "drag", "hover", "select", "type") or "--unverified" in args:
            raise SystemExit(f"forbidden command {args[:2]}")
        if a0 == "navigate" and not str(args[1]).startswith("http://127.0.0.1:"):
            raise SystemExit("navigate outside 127.0.0.1 refused")
        if args[:2] == ["cooperate", "sync"] and "strict" not in args:
            raise SystemExit("sync must be strict")
        if self.n >= BUDGET:
            raise SystemExit("budget exhausted")
        self.n += 1
        t0 = time.time()
        try:
            p = subprocess.run([str(BSK), "--json", *args], capture_output=True, text=True, encoding="utf-8", timeout=timeout)
            data = json.loads(p.stdout) if p.stdout.strip().startswith(("{", "[")) else {"raw": p.stdout[:400]}
            ok = p.returncode == 0
        except subprocess.TimeoutExpired:
            data, ok = {"error": "timeout"}, False
        ms = int((time.time() - t0) * 1000)
        self.log.append({"n": self.n, "label": label, "cmd": a0, "ok": ok, "ms": ms,
                         "error": None if ok else {k: (data.get(k) if isinstance(data, dict) else None) for k in ("code", "message")}})
        return {"ok": ok, "data": data}


def inner(d: Any) -> Any:
    return d.get("data", d) if isinstance(d, dict) else d


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    info = build()
    print(json.dumps(info, ensure_ascii=False))
    if sys.argv[1:2] == ["build"]:
        return 0
    assert info["external_fetch_leaks"] == 0 and info["countdown_injected"]
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(OUT))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    c = Client()
    rep: dict[str, Any] = {"base": base, "build": info, "steps": []}
    sid = None

    def step(name: str, res: dict[str, Any], **extra: Any) -> dict[str, Any]:
        d = res.get("data")
        rec = {"step": name, "ok": res["ok"], **extra}
        if not res["ok"]:
            dd = d if isinstance(d, dict) else {}
            rec["error"] = {"code": dd.get("code"), "message": dd.get("message"), "reason": (dd.get("data") or {}).get("reason"),
                            "observed_change": (dd.get("data") or {}).get("observed_change"),
                            "examples": ((dd.get("data") or {}).get("observed_changes") or {}).get("examples")}
        rep["steps"].append(rec)
        return rec

    def sync_full() -> dict[str, Any]:
        r = c.run(["cooperate", "sync", "--session", sid, "--policy", "strict"], "sync")
        d = (inner(r["data"]) or {}) if r["ok"] else {}
        ob = d.get("observation") if isinstance(d.get("observation"), dict) else {}
        return {"ctx": d.get("context_id"), "obs": d.get("observation_id") or ob.get("observation_id")}

    def sync() -> str | None:
        return sync_full()["ctx"]

    def strict_dep(label: str) -> dict[str, Any]:
        ctx = sync()
        r = c.run(["evaluate", "--session", sid, rp.js_with(rp.GRID_JS, GRID), "--context", str(ctx), "--depends-on", GRID],
                  label)
        v = (inner(r["data"]) or {}).get("value") if r["ok"] else None
        if isinstance(v, str):
            v = json.loads(v)
        cards = (v or {}).get("cards") if isinstance(v, dict) else None
        return step(label, r, cards=(v or {}).get("cards_in_dependency") if isinstance(v, dict) else None,
                    ids=sorted(x["sku"] for x in cards or []), rows=cards)

    def passive(label: str) -> dict[str, Any]:
        r = c.run(["read", "--session", sid, "--selector", "[data-sku]", "--max-nodes", "200", "--max-bytes", "1048576",
                   "--fields-json", json.dumps(FIELDS, ensure_ascii=False)], label)
        items = (inner(r["data"]) or {}).get("items") if r["ok"] else None
        rows = [it.get("values", it) for it in items or []]
        return step(label, r, n=len(rows), rows=rows)

    def extract(label: str) -> dict[str, Any]:
        f = {"fields": [{"key": x["key"], "name": x["key"], "selector": x.get("selector", ":scope"),
                         "read": x["read"], **({"attribute": x["attribute"]} if x.get("attribute") else {})} for x in FIELDS]}
        r = c.run(["extract", "list", "--session", sid, "--selector", GRID, "--item-selector", "[data-sku]",
                   "--fields-json", json.dumps(f, ensure_ascii=False), "--max-rows", "200"], label)
        d = inner(r["data"]) or {}
        rows = (d.get("rows") or d.get("items")) if isinstance(d, dict) else None
        return step(label, r, n=len(rows or []), rows=rows, coverage=d.get("coverage") if isinstance(d, dict) else None, warnings=d.get("warnings") if isinstance(d, dict) else None,
                    raw_keys=sorted(d.keys()) if isinstance(d, dict) else None, raw=json.dumps(d, ensure_ascii=False)[:1500])

    try:
        st = c.run(["status"], "status")
        br = c.run(["browsers"], "browsers")
        pick = rp.bsk.pick_browser(inner(br["data"]), None)
        r = c.run(["session", "start", "--browser", str(pick.get("selector")), "--name", "priceradar-r3b-local",
                   "--agent-name", "PriceRadar R3-B 本地模拟页"], "session start", timeout=90)
        sid = (inner(r["data"]) or {}).get("session_id")
        step("session_start", r, session=sid)
        if not sid:
            raise SystemExit("no session")
        plan = ((("countdown.html", 0, 1, 2),) if "--extract-only" in sys.argv
                else (("countdown.html", 3, 3, 2), ("quiet.html", 1, 1, 1)))
        for page, n_strict, n_passive, n_extract in plan:
            if page == "countdown.html":  # the session's fresh blank tab: like open_search, the first navigate has no receipt
                nav = c.run(["navigate", f"{base}/{page}", "--session", sid], f"navigate {page}", timeout=60)
            else:  # later navigates: context + observation of a fresh strict sync (untargeted action)
                sf = sync_full()
                nav = c.run(["navigate", f"{base}/{page}", "--session", sid, "--context", str(sf["ctx"]),
                             "--observation", str(sf["obs"])], f"navigate {page}", timeout=60)
            step(f"navigate:{page}", nav)
            c.run(["wait-ms", "2500"], "wait", timeout=20)
            for i in range(max(n_strict, n_passive, n_extract)):
                if i < n_strict:
                    strict_dep(f"{page}:strict_depends_on:{i + 1}")
                if i < n_passive:
                    passive(f"{page}:passive_read:{i + 1}")
                if i < n_extract:
                    extract(f"{page}:extract_list:{i + 1}")
    finally:
        if sid:
            c.run(["session", "stop", sid], "session stop")
        srv.shutdown()
        rep["calls"] = c.n
        rep["ledger"] = c.log
        (OUT / "r3b_local_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    for s in rep["steps"]:
        print(json.dumps({k: v for k, v in s.items() if k not in ("rows", "fields", "ids")}, ensure_ascii=False)[:600])
    print("calls", c.n)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
