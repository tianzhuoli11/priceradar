"""P5-R3 stage 1: bounded READ-ONLY probe of one JD search page the user opened by hand (BrowserSkill 0.6.0, strict).

  python r3_probe.py precheck                      # bsk status + browsers (2 calls)
  python r3_probe.py start [--browser ID]          # session start --focus (1 call) -> Agent Window for the user
  python r3_probe.py probe --session S [--page N]  # the probe itself (after the user navigated and confirmed)
  python r3_probe.py stop --session S              # session stop + status (2 calls)
  python r3_probe.py analyze --dir D               # offline re-analysis of a finished probe dir (0 calls)

Hard rules enforced here: no navigate / click / scroll / wheel / press / reload / fill; no --unverified; every
cooperate sync is `--policy strict`; every bsk invocation (any subcommand) is counted against the 40-call /
300-s budget kept in ledger.json; a risk / login / verification signal or a control loss stops at once.
A strict evaluate with --depends-on X runs a script that reads ONLY inside X (no false dependency).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

RT = Path(r"C:\PR5R\runtime")
sys.path.insert(0, str(RT / "scripts"))
import p5_bsk_runtime as bsk  # noqa: E402  (the isolated test runtime's copy)

ROOT = RT / "artifacts" / "r3_probe"
LEDGER = ROOT / "ledger.json"
BUDGET_CALLS = 40
BUDGET_S = 300.0
QUERY = "B913A1S"
FORBIDDEN = {"navigate", "click", "scroll-to", "wheel", "press", "reload", "fill", "drag", "hover", "focus", "select",
             "upload", "navigate-back", "navigate-forward", "step", "plan", "recipe", "dialog", "emulate", "tab"}
COUNTDOWN_RE = re.compile(r"(\d{1,2}\s*:\s*\d{2}\s*:\s*\d{2})\s*后失效")
CJK = re.compile(r"[\u4e00-\u9fff]")


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")[:-4] + "Z"


class Stop(Exception):
    def __init__(self, cls: str, why: str):
        super().__init__(why)
        self.cls, self.why = cls, why


# ---------------------------------------------------------------- budget-enforcing client
class Budgeted:
    def __init__(self) -> None:
        ROOT.mkdir(parents=True, exist_ok=True)
        self.c = bsk.BskClient()
        self.led = json.loads(LEDGER.read_text(encoding="utf-8")) if LEDGER.exists() else {"calls": [], "probe_wall_s": 0.0}

    def save(self) -> None:
        LEDGER.write_text(json.dumps(self.led, ensure_ascii=False, indent=1), encoding="utf-8")

    @property
    def used(self) -> int:
        return len(self.led["calls"])

    def run(self, args: list[str], label: str, *, timeout: int = 60) -> dict[str, Any]:
        sub = args[0]
        if sub in FORBIDDEN and not (sub == "tab" and args[1:2] == ["list"]):
            raise Stop("BLOCKED", f"refusing a non-read-only command: {sub}")
        if "--unverified" in args:
            raise Stop("BLOCKED", "--unverified is not allowed")
        if sub == "cooperate" and args[1:2] == ["sync"] and "strict" not in args:
            raise Stop("BLOCKED", "cooperate sync must be --policy strict")
        if self.used >= BUDGET_CALLS:
            raise Stop("BUDGET", f"call budget {BUDGET_CALLS} reached")
        t0 = time.perf_counter()
        res = self.c.run(args, timeout=timeout)
        ms = round((time.perf_counter() - t0) * 1000)
        err = None if res.get("ok") else bsk.classify_bsk_failure(res)
        self.led["calls"].append({"n": self.used + 1, "label": label, "cmd": sub + ("" if len(args) < 2 or args[1].startswith("-") else " " + args[1]),
                                  "flags": [a for a in args if a.startswith("--")], "ok": bool(res.get("ok")),
                                  "ms": ms, "at": now(), "error": None if not err else {k: err.get(k) for k in ("category", "code", "reason", "effect_state")}})
        self.save()
        return res


def control_stop(err: dict[str, Any] | None) -> str | None:
    cat = (err or {}).get("category")
    if cat in ("human_stopped", "session_ended", "page_load_failed", "human_control", "tab_gone", "navigation_failed"):
        return cat
    return None


# ---------------------------------------------------------------- tiny DOM from get-html (stdlib only)
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}


class N:
    __slots__ = ("tag", "attrs", "kids", "parent", "i")

    def __init__(self, tag: str, attrs: dict[str, str], parent: "N | None", i: int):
        self.tag, self.attrs, self.kids, self.parent, self.i = tag, attrs, [], parent, i

    def cls(self) -> list[str]:
        return (self.attrs.get("class") or "").split()

    def anc(self) -> list["N"]:
        out, p = [], self
        while p is not None and p.tag != "#root":
            out.append(p)
            p = p.parent
        return out  # self first

    def within(self, other: "N") -> bool:
        return other in self.anc()

    def elems(self):
        for k in self.kids:
            if isinstance(k, N):
                yield k
                yield from k.elems()

    def text(self) -> str:
        if self.tag in ("script", "style", "noscript", "template"):
            return ""
        return "".join(k if isinstance(k, str) else k.text() for k in self.kids)

    def label(self) -> str:
        s = self.tag
        if self.attrs.get("id"):
            s += "#" + self.attrs["id"]
        c = self.cls()
        if c:
            s += "." + ".".join(c[:3])
        if self.attrs.get("role"):
            s += f"[role={self.attrs['role']}]"
        st = (self.attrs.get("style") or "").replace(" ", "")
        m = re.search(r"position:(absolute|fixed|sticky|relative)", st)
        if m:
            s += f"[style:position:{m.group(1)}]"
        return s


class TB(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = N("#root", {}, None, 0)
        self.cur = self.root
        self.n = 0

    def _new(self, tag: str, attrs: list[tuple[str, str | None]]) -> N:
        self.n += 1
        n = N(tag, {k: (v or "") for k, v in attrs}, self.cur, self.n)
        self.cur.kids.append(n)
        return n

    def handle_starttag(self, tag, attrs):
        n = self._new(tag, attrs)
        if tag not in VOID:
            self.cur = n

    def handle_startendtag(self, tag, attrs):
        self._new(tag, attrs)

    def handle_endtag(self, tag):
        p = self.cur
        while p is not None and p.tag != tag:
            p = p.parent
        if p is not None and p.parent is not None:
            self.cur = p.parent

    def handle_data(self, d):
        self.cur.kids.append(d)


def parse_html(path: Path) -> N:
    tb = TB()
    tb.feed(path.read_text(encoding="utf-8", errors="replace"))
    return tb.root


# BSK 0.6.0 region rule (background.js pv): nearest ancestor-or-self with role/tag in W, else a modal, else role/tag
# in G, else position absolute/fixed; none -> whole page. Implicit roles are approximated from tags; computed
# `position` is not in the HTML (only inline style), so a class-based absolute/fixed ancestor is "unknown".
W = {"form", "dialog", "table", "list", "grid", "listbox", "menu"}
G = {"main", "region", "section", "article"}
IMPLICIT = {"ul": "list", "ol": "list", "menu": "list", "table": "table", "form": "form", "dialog": "dialog",
            "main": "main", "article": "article", "select": "listbox"}


def bsk_region(node: N) -> dict[str, Any]:
    chain = node.anc()
    def role(n: N) -> str:
        return (n.attrs.get("role") or IMPLICIT.get(n.tag) or ("region" if n.tag == "section" and (n.attrs.get("aria-label") or n.attrs.get("aria-labelledby")) else "")).lower()
    for rule, pred in (("W:form/dialog/table/list/grid/listbox/menu", lambda n: role(n) in W or n.tag in W),
                       ("modal", lambda n: n.attrs.get("aria-modal") == "true" or n.tag == "dialog"),
                       ("G:main/region/section/article", lambda n: role(n) in G or n.tag in G),
                       ("inline position absolute/fixed", lambda n: n is not node and bool(re.search(r"position:\s*(absolute|fixed)", n.attrs.get("style") or "")))):
        hit = next((n for n in chain if pred(n)), None)
        if hit is not None:
            return {"rule": rule, "region": hit.label(), "node": hit}
    return {"rule": "none (whole page) unless a class-styled absolute/fixed ancestor exists", "region": "PAGE", "node": None}


def unique_selector(root: N, n: N) -> str | None:
    if n.attrs.get("id") and re.fullmatch(r"[A-Za-z][\w-]*", n.attrs["id"]):
        sel = "#" + n.attrs["id"]
        if sum(1 for e in root.elems() if e.attrs.get("id") == n.attrs["id"]) == 1:
            return sel
    for c in n.cls():
        if not re.fullmatch(r"-?[_A-Za-z][\w-]*", c):
            continue
        if sum(1 for e in root.elems() if c in e.cls()) == 1:
            return "." + c
    return None


def has_prefix(n: N, pre: str) -> bool:
    return any(c.startswith(pre) for c in n.cls())


def card_nodes(root: N) -> list[N]:
    out = []
    for e in root.elems():
        sid = (e.attrs.get("data-sku") or "").strip()
        if re.fullmatch(r"\d{5,}", sid) and not any("data-sku" in a.attrs for a in e.anc()[1:]):
            out.append(e)
    return out


def owned(card: N, pred) -> list[N]:
    return [e for e in card.elems() if pred(e)]


def ref_fields(card: N) -> dict[str, Any]:
    """The production extractor's field rules, applied to the get-html DOM (passive reference)."""
    def first_owned(pre):
        for e in card.elems():
            if e.tag == "span" and has_prefix(e, pre) and next((a for a in e.anc()[1:] if "data-sku" in a.attrs), None) is card:
                return e
        return None
    m, g, s = first_owned("_price_"), first_owned("_gray_"), first_owned("_name_")
    best = ""
    for e in card.elems():
        v = re.sub(r"\s+", " ", e.attrs.get("title") or "").strip()
        if len(v) >= 4 and not re.fullmatch(r"广告|推广|收藏|加购|购物车", v) and re.search(r"[\u4e00-\u9fff]|B\d", v, re.I) and len(v) > len(best):
            best = v
    href = next((e.attrs.get("href") for e in card.elems() if e.tag == "a" and re.search(r"item\.jd\.com|item\.m\.jd\.com|/product/", e.attrs.get("href") or "")), "")
    comp = lambda n: re.sub(r"\s+", "", n.text()) if n is not None else None  # noqa: E731
    return {"main": comp(m), "gray": comp(g), "shop": re.sub(r"\s+", " ", s.text()).strip() if s is not None else None,
            "title": best[:200] or None, "href": (href or "")[:300] or None}


# Passive `bsk read` field candidates (CSS for BSK, predicate for the uniqueness check on the HTML).
FIELD_CANDIDATES = {
    "main": [('span[class^="_price_"], span[class*=" _price_"]', lambda e: e.tag == "span" and has_prefix(e, "_price_"))],
    "gray": [('span[class^="_gray_"], span[class*=" _gray_"]', lambda e: e.tag == "span" and has_prefix(e, "_gray_"))],
    "shop": [('span[class^="_name_"], span[class*=" _name_"]', lambda e: e.tag == "span" and has_prefix(e, "_name_"))],
    "title": [("div[title]", lambda e: e.tag == "div" and "title" in e.attrs), ("[title]", lambda e: "title" in e.attrs)],
    "href": [('a[href*="item.jd.com"], a[href*="item.m.jd.com"], a[href*="/product/"]',
              lambda e: e.tag == "a" and bool(re.search(r"item\.jd\.com|item\.m\.jd\.com|/product/", e.attrs.get("href") or "")))],
}


def choose_read_fields(cards: list[N]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    fields = [{"key": "sku", "read": "attribute", "attribute": "data-sku"}]
    notes: dict[str, Any] = {}
    for key, cands in FIELD_CANDIDATES.items():
        pick = None
        for css, pred in cands:
            mx = max((len(owned(c, pred)) for c in cards), default=0)
            notes.setdefault(key, []).append({"selector": css, "max_matches_per_card": mx})
            if mx <= 1:
                pick = css
                break
        if pick:
            f = {"key": key, "selector": pick}
            f.update({"read": "attribute", "attribute": "title"} if key == "title" else
                     {"read": "attribute", "attribute": "href"} if key == "href" else {"read": "text"})
            fields.append(f)
        else:
            notes[key + "_excluded"] = "every candidate selector matches >1 node in some card (read_field_ambiguous)"
    return fields, notes


def analyze_html(path: Path) -> dict[str, Any]:
    root = parse_html(path)
    cards = card_nodes(root)
    out: dict[str, Any] = {"html_bytes": path.stat().st_size, "cards_top_level": len(cards),
                           "data_sku_nodes_all": sum(1 for e in root.elems() if "data-sku" in e.attrs)}
    ids = [c.attrs["data-sku"].strip() for c in cards]
    out["ids"] = ids
    out["unique_ids"] = list(dict.fromkeys(ids))
    out["ref_fields"] = {}
    for c in cards:
        out["ref_fields"].setdefault(c.attrs["data-sku"].strip(), ref_fields(c))
    # lowest common ancestor of all cards
    lca = None
    if cards:
        common = set(map(id, cards[0].anc()))
        for c in cards[1:]:
            common &= set(map(id, c.anc()))
        lca = next(a for a in cards[0].anc() if id(a) in common)
    cd_nodes = []
    for e in root.elems():
        own = "".join(k for k in e.kids if isinstance(k, str))
        if COUNTDOWN_RE.search(own) or (COUNTDOWN_RE.search(e.text()) and not any(isinstance(k, N) and COUNTDOWN_RE.search(k.text()) for k in e.kids)):
            cd_nodes.append(e)
    insp = [e for e in root.elems() if "购物灵感" in "".join(k for k in e.kids if isinstance(k, str))]
    out["countdown_in_html"] = [{"text": COUNTDOWN_RE.search(e.text()).group(0), "node": e.label(),
                                 "chain": [a.label() for a in e.anc()[:14]]} for e in cd_nodes[:4]]
    out["inspiration_block"] = [{"node": e.label(), "chain": [a.label() for a in e.anc()[:14]]} for e in insp[:3]]
    gc = [e for e in root.elems() if "plugin_goodsContainer" in e.cls()]
    cands: list[dict[str, Any]] = []
    seen: set[int] = set()

    def add(n: N | None, why: str) -> None:
        if n is None or id(n) in seen:
            return
        seen.add(id(n))
        sel = unique_selector(root, n)
        reg = bsk_region(n)
        rn = reg.pop("node")
        cov = sum(1 for c in cards if c.within(n))
        cd_in_node = [e for e in cd_nodes if e.within(n)]
        cd_in_region = cd_nodes if rn is None else [e for e in cd_nodes if e.within(rn)]
        cands.append({"why": why, "node": n.label(), "selector": sel, "cards_covered": cov, "cards_total": len(cards),
                      "countdown_inside_node": bool(cd_in_node), "predicted_bsk_region": reg,
                      "countdown_inside_predicted_region": bool(cd_in_region) if cd_nodes else None,
                      "chain_to_root": [a.label() for a in n.anc()]})
    add(gc[0] if len(gc) == 1 else None, "production dependency .plugin_goodsContainer")
    add(lca, "lowest common ancestor of all [data-sku] cards")
    if lca is not None:
        for a in lca.anc()[1:]:
            r = bsk_region(a)
            if r["node"] is a:
                add(a, f"first BSK-qualifying ancestor ({r['rule']})")
                break
    out["grid_candidates"] = cands
    fields, notes = choose_read_fields(cards)
    out["read_fields"], out["read_field_notes"] = fields, notes
    # pager
    nxt = [e for e in root.elems() if re.sub(r"\s+", "", e.text()) == "下一页"]
    nxt = [e for e in nxt if not any(isinstance(k, N) and re.sub(r"\s+", "", k.text()) == "下一页" for k in e.kids)]
    pager = None
    if nxt:
        for a in nxt[0].anc()[1:]:
            t = re.sub(r"\s+", "", a.text())
            if "上一页" in t and re.search(r"\d", t):
                pager = a
                break
    pg: dict[str, Any] = {"next_nodes": [e.label() for e in nxt[:3]]}
    if pager is not None:
        reg = bsk_region(pager)
        rn = reg.pop("node")
        inputs = [e for e in pager.elems() if e.tag == "input"]
        actives = [e for e in pager.elems() if any(re.search(r"active|curr|select", c, re.I) for c in e.cls()) and re.fullmatch(r"\d+", re.sub(r"\s+", "", e.text()))]
        pg.update({"node": pager.label(), "selector": unique_selector(root, pager), "text": re.sub(r"\s+", " ", pager.text()).strip()[:200],
                   "next_node": nxt[0].label(), "next_selector": unique_selector(root, nxt[0]),
                   "next_attrs": {k: v for k, v in nxt[0].attrs.items() if k in ("class", "aria-disabled", "disabled")},
                   "current_page": [re.sub(r"\s+", "", e.text()) for e in actives][:2], "current_nodes": [e.label() for e in actives][:2],
                   "page_input_present": bool(inputs), "page_inputs": [e.label() for e in inputs][:3],
                   "predicted_bsk_region": reg, "countdown_inside_predicted_region": (bool(cd_nodes) if rn is None else any(e.within(rn) for e in cd_nodes)) if cd_nodes else None,
                   "chain_to_root": [a.label() for a in pager.anc()]})
    out["pager"] = pg
    return out


# ---------------------------------------------------------------- in-page scripts (strict evaluate)
GRID_JS = r"""((sel) => {
  const roots = document.querySelectorAll(sel);
  if (roots.length !== 1) throw new Error('dependency_not_unique:' + roots.length);
  const root = roots[0];
  const cls = (n) => (typeof n.className === 'string' ? n.className.split(/\s+/).filter(Boolean) : []);
  const pre = (n, p) => cls(n).some(c => c.startsWith(p));
  const own = (card, p) => { for (const n of card.querySelectorAll('span')) if (pre(n, p) && n.closest('[data-sku]') === card) return n; return null; };
  const ct = (n) => (n ? (n.textContent || '').replace(/\s+/g, '') : null);
  const title = (el) => { let b = ''; for (const t of el.querySelectorAll('[title]')) { const v = (t.getAttribute('title') || '').replace(/\s+/g, ' ').trim();
      if (v.length >= 4 && !/^(广告|推广|收藏|加购|购物车)$/.test(v) && /[\u4e00-\u9fff]|B\d/i.test(v) && v.length > b.length) b = v; } return b.slice(0, 200) || null; };
  const cards = [];
  for (const el of root.querySelectorAll('[data-sku]')) {
    const id = (el.getAttribute('data-sku') || '').trim();
    if (!/^\d{5,}$/.test(id)) continue;
    const p = el.parentElement ? el.parentElement.closest('[data-sku]') : null;
    if (p && root.contains(p)) continue;
    const m = own(el, '_price_'), g = own(el, '_gray_'), s = own(el, '_name_');
    const a = el.querySelector('a[href*="item.jd.com"], a[href*="item.m.jd.com"], a[href*="/product/"]');
    cards.push({ sku: id, main: ct(m), gray: ct(g), shop: s ? (s.textContent || '').replace(/\s+/g, ' ').trim() : null,
                 title: title(el), href: a ? (a.getAttribute('href') || '').slice(0, 300) || null : null });
  }
  return { dependency: sel, cards_in_dependency: cards.length, cards };
})(SEL)"""

PAGER_JS = r"""((sel) => {
  const roots = document.querySelectorAll(sel);
  if (roots.length !== 1) throw new Error('dependency_not_unique:' + roots.length);
  const root = roots[0];
  const txt = (root.textContent || '').replace(/\s+/g, ' ').trim();
  let next = null;
  for (const n of root.querySelectorAll('*')) { if ((n.textContent || '').replace(/\s+/g, '') === '下一页' && !Array.from(n.children).some(k => (k.textContent || '').replace(/\s+/g, '') === '下一页')) { next = n; break; } }
  const act = Array.from(root.querySelectorAll('*')).filter(n => /active|curr|select/i.test(typeof n.className === 'string' ? n.className : '') && /^\d+$/.test((n.textContent || '').replace(/\s+/g, '')));
  const m = txt.match(/(\d+)\s*\/\s*(\d+)/) || txt.match(/共\s*(\d+)\s*页/);
  return { dependency: sel, text: txt.slice(0, 200), next_present: !!next, next_class: next ? String(next.className || '') : null,
           next_aria_disabled: next ? next.getAttribute('aria-disabled') : null, next_disabled_attr: next ? next.hasAttribute('disabled') : null,
           current_page: act.length ? (act[0].textContent || '').trim() : null, slash_or_total: m ? m[0] : null,
           page_inputs: root.querySelectorAll('input').length };
})(SEL)"""


def js_with(tmpl: str, sel: str) -> str:
    return tmpl.replace("(SEL)", "(" + json.dumps(sel) + ")")


# ---------------------------------------------------------------- probe
class Probe:
    def __init__(self, session: str, page: int | None) -> None:
        self.b = Budgeted()
        self.s = session
        self.page = page
        self.dir = ROOT / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.dir.mkdir(parents=True)
        self.t0 = time.perf_counter()
        self.first_call = self.b.used
        self.rep: dict[str, Any] = {"schema": "r3-probe-v1", "started_at_utc": now(), "session": session, "query": QUERY,
                                    "page_claimed_by_user": page, "bsk_version": "0.6.0", "runtime": str(RT),
                                    "rules": ["no navigate/click/scroll/press/reload", "no --unverified", "cooperate sync --policy strict only",
                                              "a --depends-on script reads only inside its dependency"],
                                    "countdown_observations": [], "syncs": [], "grid": {"strict_dependency": [], "passive_read": []},
                                    "pager": {}, "reference": {}, "stopped": None, "not_done": []}
        self.nsync = 0

    def elapsed(self) -> float:
        return time.perf_counter() - self.t0

    def guard(self) -> None:
        if self.elapsed() > BUDGET_S:
            raise Stop("BUDGET", "time budget 300 s reached")

    def save(self) -> None:
        (self.dir / "probe_report.json").write_text(json.dumps(self.rep, ensure_ascii=False, indent=1), encoding="utf-8")

    def cd(self, text: str | None, source: str) -> None:
        for m in COUNTDOWN_RE.finditer(text or ""):
            self.rep["countdown_observations"].append({"at": now(), "t_s": round(self.elapsed(), 2), "value": re.sub(r"\s+", "", m.group(1)), "source": source})

    def sync(self, why: str, _retry: int = 0) -> dict[str, Any]:
        try:
            return self._sync(why if not _retry else f"{why}:retry{_retry}")
        except Stop as e:
            # BSK's own recovery for "Page changed while synchronizing": ONE settled re-sync (agreed limit: at most 1)
            last = self.rep["syncs"][-1] if self.rep["syncs"] else {}
            if (_retry < 1 and "strict sync failed" in e.why
                    and (last.get("error") or {}).get("reason") == "cooperation_sync_required"):
                time.sleep(1.5)
                return self.sync(why, _retry + 1)
            raise

    def _sync(self, why: str) -> dict[str, Any]:
        self.guard()
        self.nsync += 1
        f = self.dir / f"sync_{self.nsync:02d}.json"
        res = self.b.run(["cooperate", "sync", "--session", self.s, "--policy", "strict", "--save-full", str(f)], f"sync:{why}", timeout=60)
        d = res.get("data") if isinstance(res.get("data"), dict) else {}
        ob = d.get("observation") if isinstance(d.get("observation"), dict) else {}
        txt = ob.get("text") if isinstance(ob.get("text"), str) else None
        if txt is None and f.exists():
            try:
                full = json.loads(f.read_text(encoding="utf-8"))
                fo = (full.get("observation") or (full.get("data") or {}).get("observation") or {})
                txt = fo.get("text") if isinstance(fo, dict) else None
            except (ValueError, AttributeError):
                pass
        err = None if res.get("ok") else bsk.classify_bsk_failure(res)
        pi = bsk.classify_page_interference(txt) if txt else {"verdict": "no_observation"}
        st = d.get("state") if isinstance(d.get("state"), dict) else {}
        rec = {"n": self.nsync, "why": why, "ok": bool(res.get("ok") and d.get("context_id")), "control_policy": d.get("control_policy"),
               "mode": st.get("mode"), "tab_id": d.get("tab_id"), "page_state": {k: pi.get(k) for k in ("verdict", "layers", "risk_hits", "promo_text")},
               "error": err and {k: err.get(k) for k in ("category", "code", "reason", "effect_state", "message")}, "file": f.name}
        self.rep["syncs"].append(rec)
        self.cd(txt, f"sync_{self.nsync:02d}")
        if pi.get("verdict") == "risk":
            raise Stop("BLOCKED", f"JD risk/verification/login signal in the observation: {pi.get('risk_hits')}")
        if not rec["ok"]:
            cs = control_stop(err)
            if cs or (st.get("mode") in bsk.HUMAN_MODES):
                raise Stop("BLOCKED", f"browser control lost ({cs or st.get('mode')})")
            raise Stop("BLOCKED", f"strict sync failed: {(err or {}).get('message')}")
        if d.get("control_policy") not in (None, "strict"):
            raise Stop("BLOCKED", f"control policy is {d.get('control_policy')}, not strict")
        return {"context_id": d.get("context_id"), "observation_id": d.get("observation_id") or ob.get("observation_id"), "text": txt}

    def evaluate(self, expr: str, sync: dict[str, Any], *, dep: str | None, label: str) -> dict[str, Any]:
        self.guard()
        args = ["evaluate", "--session", self.s, "--context", str(sync["context_id"])]
        args += ["--depends-on", dep] if dep else ["--observation", str(sync["observation_id"])]
        args += ["--timeout", "20s", expr]
        t0 = time.perf_counter()
        res = self.b.run(args, label, timeout=40)
        ms = round((time.perf_counter() - t0) * 1000)
        raw_d = res.get("data")
        val = (raw_d.get("value") if isinstance(raw_d, dict) and "value" in raw_d else raw_d) if res.get("ok") else None
        if isinstance(val, str):
            try:
                val = json.loads(val)
            except ValueError:
                pass
        ev = bsk.fast_error_evidence(res, phase=label, scroll_pass=0) if not res.get("ok") else None
        if ev:
            for ex in ev.get("observed_examples") or []:
                self.cd(str(ex), f"refusal:{label}")
            self.cd(json.dumps(res.get("data"), ensure_ascii=False), f"refusal_raw:{label}")
            err = bsk.classify_bsk_failure(res)
            if control_stop(err):
                raise Stop("BLOCKED", f"browser control lost during evaluate ({control_stop(err)})")
            (self.dir / f"refusal_{label.replace(':', '_')}_{self.b.used:02d}.json").write_text(
                json.dumps(bsk.sanitize(res), ensure_ascii=False, indent=1), encoding="utf-8")
        return {"ok": bool(res.get("ok")) and isinstance(val, dict), "ms": ms, "value": val, "evidence": ev,
                "depends_on": dep, "observation": None if dep else sync["observation_id"]}

    def read(self, sel: str, fields: list[dict[str, Any]], label: str, max_nodes: int = 300) -> dict[str, Any]:
        self.guard()
        res = self.b.run(["read", "--session", self.s, "--selector", sel, "--max-nodes", str(max_nodes), "--max-bytes", "1048576",
                          "--fields-json", json.dumps(fields, ensure_ascii=False)], label, timeout=60)
        d = res.get("data") if isinstance(res.get("data"), dict) else {}
        items = d.get("items") if isinstance(d.get("items"), list) else None
        err = None if res.get("ok") else bsk.classify_bsk_failure(res)
        if err and control_stop(err):
            raise Stop("BLOCKED", f"browser control lost during read ({control_stop(err)})")
        return {"ok": bool(res.get("ok")) and items is not None, "truncated": d.get("truncated"), "captured_at": d.get("captured_at"),
                "page_url": d.get("page_url"), "items": [dict(i.get("values") or {}, _redacted=i.get("redacted") or []) for i in (items or [])],
                "error": err and {k: err.get(k) for k in ("category", "code", "reason", "message")}, "raw_error": None if res.get("ok") else bsk.sanitize(res)}

    # ------------------------------------------------------------ steps
    def run(self) -> None:
        try:
            self._run()
        except Stop as s:
            self.rep["stopped"] = {"class": s.cls, "why": s.why, "at_s": round(self.elapsed(), 2)}
        finally:
            self.rep["calls_used_in_probe"] = self.b.used - self.first_call
            self.rep["calls_used_total_incl_pre_and_session"] = self.b.used
            self.rep["probe_wall_s"] = round(self.elapsed(), 2)
            self.rep["ledger"] = self.b.led["calls"]
            self.b.led["probe_wall_s"] = self.b.led.get("probe_wall_s", 0) + self.rep["probe_wall_s"]
            self.b.save()
            conclude(self.rep)
            self.save()
            print(json.dumps({"dir": str(self.dir), "stopped": self.rep["stopped"], "calls": self.rep["calls_used_total_incl_pre_and_session"],
                              "wall_s": self.rep["probe_wall_s"], "verdicts": self.rep.get("verdicts")}, ensure_ascii=False, indent=1))

    def _run(self) -> None:
        w = self.b.run(["cooperate", "wait", "--session", self.s, "--timeout-ms", "5000"], "cooperate wait", timeout=40)
        wd = w.get("data") if isinstance(w.get("data"), dict) else {}
        self.rep["cooperate_wait"] = {"ok": bool(w.get("ok")), "ready": wd.get("ready"), "mode": wd.get("mode") or (wd.get("state") or {}).get("mode"),
                                      "stopped": wd.get("stopped"), "error": None if w.get("ok") else bsk.classify_bsk_failure(w)}
        if wd.get("stopped"):
            raise Stop("BLOCKED", "the session was stopped by the user")
        if not w.get("ok"):  # session gone (e.g. idle timeout) or control lost: no further call can succeed
            raise Stop("BLOCKED", f"cooperate wait failed ({(self.rep['cooperate_wait']['error'] or {}).get('reason')})")
        s1 = self.sync("initial")
        tab = self.b.run(["tab", "list", "--scope", "agent", "--session", self.s], "tab list", timeout=40)
        tabs = tab.get("data")
        tabs = tabs.get("tabs") or tabs.get("items") if isinstance(tabs, dict) else tabs
        tabs = [t for t in (tabs or []) if isinstance(t, dict)]
        act = [t for t in tabs if t.get("active")] or tabs
        url = (act[0] if act else {}).get("url")
        kind = bsk.classify_task_url(url, QUERY)
        self.rep["page"] = {"url": url, "url_kind": kind, "title": (act[0] if act else {}).get("title"), "tabs": len(tabs)}
        if kind != "target":
            raise Stop("INSUFFICIENT_EVIDENCE" if kind in ("other_search", "blank", "other") else "BLOCKED",
                       f"task tab is not the {QUERY} JD search page ({kind}: {url})")
        hp = self.dir / "page.html"
        h = self.b.run(["get-html", "--session", self.s, "--max-bytes", "16000000", "--out", str(hp)], "get-html", timeout=90)
        if not (h.get("ok") and hp.exists()):
            raise Stop("INSUFFICIENT_EVIDENCE", f"get-html failed: {bsk.classify_bsk_failure(h)}")
        self.rep["html_sha256"] = hashlib.sha256(hp.read_bytes()).hexdigest()
        A = analyze_html(hp)
        self.A = A
        self.rep["structure"] = {k: v for k, v in A.items() if k not in ("ids", "ref_fields")}
        self.rep["reference"]["html"] = {"source": "get-html (passive CDP DOM dump)", "cards": A["cards_top_level"], "unique": len(A["unique_ids"]),
                                         "ids": A["unique_ids"], "fields": A["ref_fields"]}
        for c in A["countdown_in_html"]:
            self.cd(c["text"], "html")
        self.save()
        if not self.rep["countdown_observations"]:
            self.rep["not_done"].append("no 「…后失效」 countdown on this page: strict tests skipped (would prove nothing)")
        # strict full-page reference (production extractor, whole-page observation)
        s = self.sync("reference")
        r = self.evaluate(bsk.EXTRACT_STATE_JS, s, dep=None, label="strict:full_page_reference")
        self.rep["reference"]["strict_full_page"] = self._summ_full(r)
        self.save()
        fields = A["read_fields"]
        self.rep["grid"]["read_fields"] = fields
        self._passive(fields, 1)
        if not self.rep["countdown_observations"] and not __import__("os").environ.get("R3_STRICT_WITHOUT_COUNTDOWN"):
            self._pager_passive()
            return
        if not self.rep["countdown_observations"]:
            self.rep["not_done"][-1] = ("no 「…后失效」 countdown on this page: strict dependency reads run on the NORMAL page only "
                                        "(read capability; proves nothing about the countdown — user instruction 2026-12-07)")
        cands = [c for c in A["grid_candidates"] if c["selector"] and c["cards_covered"] == c["cards_total"] and c["cards_total"] > 0]
        # most valuable first: a candidate whose predicted BSK region excludes the countdown
        cands.sort(key=lambda c: (c["countdown_inside_predicted_region"] is not False, c["why"].startswith("first BSK") is False))
        self.rep["grid"]["tested_candidates"] = [c["selector"] for c in cands]
        if not cands:
            self.rep["not_done"].append("no unique-selector candidate that covers all cards: strict grid dependency not testable")
        plan = (cands[:1] * 4 + cands[1:2] * 3) if len(cands) > 1 else cands[:1] * 7
        for i, c in enumerate(plan):
            if self.b.used + 2 > BUDGET_CALLS - 9:
                self.rep["not_done"].append(f"strict grid attempts stopped at {i} for budget")
                break
            s = self.sync(f"grid:{c['selector']}")
            ev = self.evaluate(js_with(GRID_JS, c["selector"]), s, dep=c["selector"], label=f"strict:grid:{i + 1}")
            self.rep["grid"]["strict_dependency"].append(self._summ_grid(ev, c["selector"], i + 1))
            self.save()
            if i in (2, 5):
                self._passive(fields, len(self.rep["grid"]["passive_read"]) + 1)
        self._pager_passive()
        pg = A["pager"]
        if pg.get("selector"):
            for i in range(2):
                if self.b.used + 2 > BUDGET_CALLS - 4:
                    self.rep["not_done"].append("strict pager attempts cut for budget")
                    break
                s = self.sync("pager")
                ev = self.evaluate(js_with(PAGER_JS, pg["selector"]), s, dep=pg["selector"], label=f"strict:pager:{i + 1}")
                self.rep["pager"].setdefault("strict_dependency", []).append(
                    {"n": i + 1, "ok": ev["ok"], "ms": ev["ms"], "value": ev["value"], "refusal": ev["evidence"]})
                self.save()
        else:
            self.rep["not_done"].append("pager has no unique selector: strict pager dependency not testable")
        self.sync("final")
        self.rep["final_url_unchanged"] = True  # navigation never issued; tab identity is also guarded by every read/evaluate

    def _passive(self, fields: list[dict[str, Any]], n: int) -> None:
        if self.b.used + 1 > BUDGET_CALLS - 3:
            self.rep["not_done"].append(f"passive grid read #{n} cut for budget")
            return
        t0 = time.perf_counter()
        rd = self.read("[data-sku]", fields, f"read:grid:{n}")
        top = [i for i in rd["items"] if re.fullmatch(r"\d{5,}", str(i.get("sku") or "").strip())]
        self.rep["grid"]["passive_read"].append({"n": n, "ok": rd["ok"], "ms": round((time.perf_counter() - t0) * 1000), "t_s": round(self.elapsed(), 2),
                                                 "captured_at": rd["captured_at"], "truncated": rd["truncated"], "nodes": len(rd["items"]),
                                                 "items": top, "error": rd["error"], "raw_error": rd["raw_error"]})
        self.save()

    def _pager_passive(self) -> None:
        pg = self.A["pager"]
        if not pg.get("selector") or self.b.used + 1 > BUDGET_CALLS - 3:
            self.rep["not_done"].append("passive pager read not done (no unique selector or budget)")
            return
        f = [{"key": "text", "read": "text"}]
        if pg.get("next_selector"):
            f += [{"key": "next_class", "read": "attribute", "attribute": "class", "selector": pg["next_selector"]},
                  {"key": "next_aria_disabled", "read": "attribute", "attribute": "aria-disabled", "selector": pg["next_selector"]}]
        if len(pg.get("page_inputs") or []) == 1:
            f.append({"key": "page_input", "read": "exists", "selector": "input"})
        rd = self.read(pg["selector"], f, "read:pager", max_nodes=2)
        self.rep["pager"]["passive_read"] = {"ok": rd["ok"], "items": rd["items"], "error": rd["error"], "fields": f}
        self.save()

    def _summ_full(self, r: dict[str, Any]) -> dict[str, Any]:
        v = r["value"] if r["ok"] else {}
        cards = {}
        for c in (v.get("cards") or []):
            cards.setdefault(c.get("jd_product_id"), {"main": c.get("card_price_main_text"), "gray": c.get("card_price_gray_text"),
                                                       "shop": c.get("card_shop_name"), "title": c.get("title") or None, "href": c.get("href") or None})
        return {"ok": r["ok"], "ms": r["ms"], "mode": "--observation (whole page)", "refusal": r["evidence"],
                "data_sku_count": v.get("data_sku_count"), "unique": len(v.get("unique_ids") or []), "ids": v.get("unique_ids"),
                "fields": cards, "pager_text": v.get("pager_text"), "total_pages_hint": v.get("total_pages_hint"),
                "next_control": v.get("next_control"), "restriction_tip": v.get("restriction_tip")}

    def _summ_grid(self, ev: dict[str, Any], sel: str, n: int) -> dict[str, Any]:
        v = ev["value"] if ev["ok"] else {}
        return {"n": n, "dependency": sel, "ok": ev["ok"], "ms": ev["ms"], "refusal": ev["evidence"],
                "cards_in_dependency": v.get("cards_in_dependency"),
                "fields": {c["sku"]: {k: c.get(k) for k in ("main", "gray", "shop", "title", "href")} for c in (v.get("cards") or [])}}


# ---------------------------------------------------------------- comparison + verdicts (also usable offline)
FIELDS = ("main", "gray", "shop", "title", "href")


def compare(a: dict[str, dict[str, Any]], b: dict[str, dict[str, Any]]) -> dict[str, Any]:
    ia, ib = set(a), set(b)
    out = {"ids_a": len(ia), "ids_b": len(ib), "only_a": sorted(ia - ib)[:20], "only_b": sorted(ib - ia)[:20], "same_id_set": ia == ib, "fields": {}}
    for f in FIELDS:
        both = ia & ib
        eq = sum(1 for i in both if (a[i].get(f) or None) == (b[i].get(f) or None))
        out["fields"][f] = {"equal": eq, "of": len(both), "present_a": sum(1 for i in ia if a[i].get(f)), "present_b": sum(1 for i in ib if b[i].get(f)),
                            "diff_samples": [{"id": i, "a": a[i].get(f), "b": b[i].get(f)} for i in sorted(both) if (a[i].get(f) or None) != (b[i].get(f) or None)][:3]}
    out["identical"] = out["same_id_set"] and all(v["equal"] == v["of"] for v in out["fields"].values())
    return out


def read_as_fields(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for i in items:
        sid = str(i.get("sku") or "").strip()
        if sid in out:
            continue
        out[sid] = {"main": re.sub(r"\s+", "", i["main"]) if isinstance(i.get("main"), str) else None,
                    "gray": re.sub(r"\s+", "", i["gray"]) if isinstance(i.get("gray"), str) else None,
                    "shop": re.sub(r"\s+", " ", i["shop"]).strip() if isinstance(i.get("shop"), str) else None,
                    "title": re.sub(r"\s+", " ", i["title"]).strip()[:200] if isinstance(i.get("title"), str) and i.get("title") else None,
                    "href": (i.get("href") or "")[:300] or None}
    return out


def conclude(rep: dict[str, Any]) -> None:
    vals = [o["value"] for o in rep["countdown_observations"]]
    ticking = len(set(vals)) >= 2
    rep["countdown"] = {"seen": bool(vals), "distinct_values": sorted(set(vals))[:20], "observations": len(vals), "ticking": ticking}
    stop = rep.get("stopped") or {}
    html = (rep.get("reference") or {}).get("html") or {}
    sf = (rep.get("reference") or {}).get("strict_full_page") or {}
    grid = rep["grid"]
    cmp: dict[str, Any] = {}
    refs = {}
    if sf.get("ok"):
        refs["strict_full_page"] = sf["fields"]
    if html.get("fields"):
        refs["html"] = html["fields"]
    for p in grid["passive_read"]:
        if p["ok"]:
            for rn, rv in refs.items():
                cmp[f"passive_read_{p['n']}_vs_{rn}"] = compare(read_as_fields(p["items"]), rv)
    for g in grid["strict_dependency"]:
        if g["ok"]:
            for rn, rv in refs.items():
                cmp[f"strict_grid_{g['n']}_vs_{rn}"] = compare(g["fields"], rv)
    if "strict_full_page" in refs and "html" in refs:
        cmp["strict_full_page_vs_html"] = compare(refs["strict_full_page"], refs["html"])
    rep["comparisons"] = {k: {kk: vv for kk, vv in v.items()} for k, v in cmp.items()}
    blocked = stop.get("class") == "BLOCKED"
    # grid strict dependency
    sd = grid["strict_dependency"]
    scopes = sorted({(g.get("refusal") or {}).get("observed_change", {}).get("scope") or "?" for g in sd if not g["ok"]})
    if blocked:
        v_sd = "BLOCKED"
    elif not ticking:
        v_sd = "INSUFFICIENT_EVIDENCE"
    elif not sd:
        v_sd = "INSUFFICIENT_EVIDENCE"
    elif all(g["ok"] for g in sd) and len(sd) >= 5 and any(k.startswith("strict_grid_") and k.endswith("strict_full_page") for k in cmp) \
            and all(v["identical"] for k, v in cmp.items() if k.startswith("strict_grid_")):
        v_sd = "VERIFIED_READ_ONLY"
    elif all(g["ok"] for g in sd):
        v_sd = "INSUFFICIENT_EVIDENCE"  # reads passed but no strict whole-page reference to compare against
    elif not any(g["ok"] for g in sd) and any("dependency" in s for s in scopes):
        v_sd = "UNSUPPORTED"
    else:
        v_sd = "INSUFFICIENT_EVIDENCE"
    # grid passive read (official read/extract path; not a strict observation)
    pr = [p for p in grid["passive_read"]]
    pr_cmp = [v for k, v in cmp.items() if k.startswith("passive_read_")]
    if blocked:
        v_pr = "BLOCKED"
    elif not ticking or not pr:
        v_pr = "INSUFFICIENT_EVIDENCE"
    elif all(p["ok"] for p in pr) and any(k.startswith("passive_read_") and k.endswith("strict_full_page") for k in cmp) and all(v["identical"] for v in pr_cmp):
        v_pr = "VERIFIED_READ_ONLY"
    elif all(p["ok"] for p in pr) and pr_cmp and all(v["identical"] for v in pr_cmp):
        v_pr = "INSUFFICIENT_EVIDENCE"  # consistent with the passive HTML dump only; no strict reference this page state
    elif any(not p["ok"] for p in pr):
        v_pr = "UNSUPPORTED" if all((p.get("error") or {}).get("reason") in ("read_field_ambiguous", "read_limit") for p in pr if not p["ok"]) else "INSUFFICIENT_EVIDENCE"
    else:
        v_pr = "INSUFFICIENT_EVIDENCE"
    pg = rep["pager"]
    ps = pg.get("strict_dependency") or []
    if blocked:
        v_pg = "BLOCKED"
    elif not ticking or not ps:
        v_pg = "INSUFFICIENT_EVIDENCE"
    elif all(x["ok"] for x in ps):
        v_pg = "VERIFIED_READ_ONLY" if (pg.get("passive_read") or {}).get("ok") else "INSUFFICIENT_EVIDENCE"
    elif not any(x["ok"] for x in ps) and any(((x.get("refusal") or {}).get("observed_change") or {}).get("scope") == "dependency" for x in ps):
        v_pg = "UNSUPPORTED"
    else:
        v_pg = "INSUFFICIENT_EVIDENCE"
    rep["verdicts"] = {"grid_strict_dependency": v_sd, "grid_passive_read": v_pr, "pager_strict_dependency": v_pg,
                       "strict_reads": {"total": len(sd) + len(ps) + (1 if sf else 0),
                                        "ok": sum(1 for g in sd if g["ok"]) + sum(1 for x in ps if x["ok"]) + (1 if sf.get("ok") else 0)},
                       "refusal_scopes": scopes}


# ---------------------------------------------------------------- CLI
def main() -> int:
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("precheck")
    s = sp.add_parser("start")
    s.add_argument("--browser")
    p = sp.add_parser("probe")
    p.add_argument("--session", required=True)
    p.add_argument("--page", type=int)
    t = sp.add_parser("stop")
    t.add_argument("--session", required=True)
    a = sp.add_parser("analyze")
    a.add_argument("--dir", required=True)
    args = ap.parse_args()
    if args.cmd == "analyze":
        d = Path(args.dir)
        rep = json.loads((d / "probe_report.json").read_text(encoding="utf-8"))
        conclude(rep)
        (d / "probe_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps(rep["verdicts"], ensure_ascii=False, indent=1))
        return 0
    b = Budgeted()
    if args.cmd == "precheck":
        st = b.run(["status"], "precheck status", timeout=40)
        br = b.run(["browsers"], "precheck browsers", timeout=40)
        sd = st.get("data") if isinstance(st.get("data"), dict) else {}
        out = {"daemon_ok": bool(st.get("ok")), "daemon_version": sd.get("version"), "protocol": sd.get("protocol_version"),
               "sessions": [{k: x.get(k) for k in ("session_id", "id", "name", "state", "browser")} for x in (sd.get("sessions") or []) if isinstance(x, dict)],
               "version_skew": sd.get("version_skew_browsers"), "browsers": bsk.sanitize(br.get("data")),
               "pick": bsk.pick_browser(br.get("data"), None), "calls_used": b.used}
        (ROOT / "precheck.json").write_text(json.dumps({"status": bsk.sanitize(st), "browsers": bsk.sanitize(br), "summary": out}, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0
    if args.cmd == "start":
        br = args.browser
        if not br:
            pk = json.loads((ROOT / "precheck.json").read_text(encoding="utf-8"))["summary"]["pick"]
            br = pk.get("selector")
        r = b.run(["session", "start", "--focus", "--browser", str(br), "--name", "priceradar-r3-readonly-probe",
                   "--agent-name", "PriceRadar R3 只读探查"], "session start", timeout=90)
        d = r.get("data") if isinstance(r.get("data"), dict) else {}
        sid = d.get("session_id") or d.get("id") or d.get("session")
        (ROOT / "session.json").write_text(json.dumps(bsk.sanitize(r), ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps({"ok": bool(r.get("ok") and sid), "session_id": sid, "calls_used": b.used,
                          "error": None if r.get("ok") else bsk.classify_bsk_failure(r)}, ensure_ascii=False, indent=1))
        return 0
    if args.cmd == "stop":
        r = b.run(["session", "stop", args.session], "session stop", timeout=60)
        st = b.run(["status"], "status after stop", timeout=40)
        sd = st.get("data") if isinstance(st.get("data"), dict) else {}
        listed = any(isinstance(x, dict) and str(x.get("session_id") or x.get("id")) == args.session for x in (sd.get("sessions") or []))
        print(json.dumps({"stop_ok": bool(r.get("ok")), "still_listed": listed, "calls_used": b.used, "probe_wall_s": b.led.get("probe_wall_s")}, ensure_ascii=False))
        return 0
    Probe(args.session, args.page).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
