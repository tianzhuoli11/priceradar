"""
Offline integration replay: BSK EXTRACT_STATE_JS → collect_one_page_bsk → p5f → p5n.

NOT a live collection. No JD, no browser, no network.

Real historical sample (P1-C BSK full-page probe, 2026-11-18T08:03Z, B913A page 1):
  artifacts/card_price_probes/20261118T080343Z_bsk_fullpage/
  - observations_raw.json   per scroll round, every top-level card (55 slots / 53 ids)
  - scroll_coverage.json    per-round scrollY / scrollMax
  - price_nodes_outside_sku.json  6 bottom ad items without data-sku

Replay:
  1. A minimal Node DOM double is built from the recorded card structure (same tag /
     class-prefix layout the probe observed) and the REAL EXTRACT_STATE_JS runs on it.
  2. A fake BSK client returns that output to the REAL collect_one_page_bsk.
  3. The REAL p5f run_collect_all (page_fn injection, COLLECT_ROOT isolated under the
     test dir) writes card_occurrences.json / all_candidates.json / no_sku_ad_tiles.json.
  4. p5n runs through its normal --p5f-run entry, and through --cards for comparison.

Synthetic edge tests are the modules' own --self-check runs (reported separately).

Usage:
  python scripts/fixtures/card_price_integration_offline.py
"""

from __future__ import annotations

import csv
import importlib.util
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
PROBE = ROOT / "artifacts" / "card_price_probes" / "20261118T080343Z_bsk_fullpage"
OLD_P5F_RUN = ROOT / "artifacts" / "collect_all_runs" / "20261027T052248Z_collect_134737"  # 659, no prices
P3_RESULT = ROOT / "artifacts" / "card_price_screen_runs" / "20261118T081748Z_b913a"      # previous p5n run
BATCH = ROOT / "artifacts" / "batch_inputs" / "afh_import_20261116T033038Z" / "batch_input.xlsx"
BIZ_CFG = ROOT / "config" / "products" / "b913a.json"
OUT_ROOT = ROOT / "artifacts" / "card_price_integration_tests"
QUERY = "清风 B913A"
PY = sys.executable


def load(stem: str, path: Path | None = None) -> Any:
    p = path or (SCRIPTS / f"{stem}.py")
    spec = importlib.util.spec_from_file_location(f"it_{stem}", p)
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPTS))
    spec.loader.exec_module(mod)
    return mod


# ------------------------------------------------------------------ Node DOM double

NODE_RUNNER = r"""
const fs = require('fs');
const inp = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const JS = fs.readFileSync(process.argv[3], 'utf8');
const DEF_STYLE = { display: 'block', visibility: 'visible', opacity: '1', overflowY: 'visible',
  transitionProperty: '', transitionDuration: '', animationName: 'none', textDecorationLine: 'none' };
let SCROLL_Y = inp.scroll_y;
class T { constructor(t) { this.nodeType = 3; this.text = t; this.parentElement = null; }
  get textContent() { return this.text; } get innerText() { return this.text; } }
class E {
  constructor(tag, o = {}) { this.nodeType = 1; this.tag = tag; this.cls = o.cls || ''; this.id = o.id || '';
    this.attrs = o.attrs || {}; this.absRect = o.rect || null; this.childNodes = []; this.parentElement = null; }
  add(...kids) { for (const k of kids) { const n = typeof k === 'string' ? new T(k) : k; n.parentElement = this; this.childNodes.push(n); } return this; }
  get children() { return this.childNodes.filter(n => n.nodeType === 1); }
  get tagName() { return this.tag.toUpperCase(); }
  get className() { return this.cls; }
  getAttribute(n) { if (n === 'class') return this.cls; if (n === 'id') return this.id || null; return n in this.attrs ? this.attrs[n] : null; }
  hasAttribute(n) { return n in this.attrs; }
  get attributes() { const a = Object.entries(this.attrs).map(([name, value]) => ({ name, value }));
    if (this.cls) a.push({ name: 'class', value: this.cls }); if (this.id) a.push({ name: 'id', value: this.id }); return a; }
  get textContent() { return this.childNodes.map(n => n.textContent).join(''); }
  get innerText() { return this.childNodes.map(n => n.innerText).join(' '); }
  get nextElementSibling() { const s = this.parentElement ? this.parentElement.children : []; return s[s.indexOf(this) + 1] || null; }
  get previousElementSibling() { const s = this.parentElement ? this.parentElement.children : []; return s[s.indexOf(this) - 1] || null; }
  descendants() { const out = []; const w = (n) => { for (const c of n.children) { out.push(c); w(c); } }; w(this); return out; }
  querySelectorAll(sel) { return this.descendants().filter(n => matches(n, sel)); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  closest(sel) { let n = this; while (n) { if (n.nodeType === 1 && matches(n, sel)) return n; n = n.parentElement; } return null; }
  rectAbs() { let n = this; while (n) { if (n.absRect) return n.absRect; n = n.parentElement; } return { x: 0, y: 0, w: 1200, h: 40 }; }
  getBoundingClientRect() { const r = this.rectAbs(); const top = r.y - SCROLL_Y;
    return { top, left: r.x, width: r.w, height: r.h, bottom: top + r.h, right: r.x + r.w }; }
  getAnimations() { return []; }
}
function matchOne(n, s) {
  s = s.trim();
  const m = s.match(/^([a-zA-Z]*)((?:[#.][\w-]+)*)((?:\[[^\]]+\])*)$/);
  if (!m) throw new Error('unsupported selector ' + s);
  if (m[1] && n.tag !== m[1].toLowerCase()) return false;
  for (const part of (m[2].match(/[#.][\w-]+/g) || [])) {
    if (part[0] === '#' && n.id !== part.slice(1)) return false;
    if (part[0] === '.' && !n.cls.split(/\s+/).includes(part.slice(1))) return false;
  }
  for (const a of (m[3].match(/\[[^\]]+\]/g) || [])) {
    const am = a.match(/^\[([\w-]+)(?:(\*?=)"?([^"\]]*)"?)?\]$/);
    const v = n.getAttribute(am[1]);
    if (v === null || v === undefined) return false;
    if (am[2] === '=' && v !== am[3]) return false;
    if (am[2] === '*=' && !String(v).includes(am[3])) return false;
  }
  return true;
}
function matches(n, sel) { return sel.split(',').some(s => matchOne(n, s)); }

// ---- build page from recorded probe structure
const root = new E('div', { id: 'root', cls: '_root_x' });
const grid = new E('div', { cls: 'plugin_goodsContainer _goodsContainer_x', rect: { x: 0, y: 300, w: 1440, h: 4700 } });
root.add(grid);
for (const c of inp.cards) {
  const card = new E('div', { cls: '_card_1y1ag_92', attrs: { 'data-sku': c.data_sku }, rect: { x: c.x, y: c.abs_y, w: 236, h: 417 } });
  const banner = new E('div', { cls: '_bannerPicBox_1y1ag_76' });
  const wrap = new E('div', { cls: '_wrapper_1a5yw_1', attrs: { title: c.title } });
  if (c.ad_marked) wrap.add(new E('div', { cls: '_ad_1a5yw_67' }).add('广告'));
  banner.add(new E('div').add(wrap));
  const priceBox = new E('div', { cls: '_newStyle_9y3st_27 _container_9y3st_2' });
  const segs = (txt) => { const mm = String(txt).replace(/^[¥￥]/, '').match(/^(\d+)(?:\.(\d+))?$/);
    const sp = new E('span'); sp.add(new E('i', { cls: '_yen_9y3st_27' }).add('¥'), new E('span').add(mm[1]));
    if (mm[2]) sp.add(new E('span').add('.'), new E('span', { cls: '_decimal_9y3st_45' }).add(mm[2])); return sp; };
  if (c.main_price_text) { const p = segs(c.main_price_text); p.cls = '_price_9y3st_31'; priceBox.add(p); }
  if (c.label) priceBox.add(new E('span', { cls: '_tag_9y3st_60' }).add(c.label));
  if (c.gray_price_text) { const g = segs(c.gray_price_text); g.cls = '_gray_9y3st_78'; priceBox.add(g); }
  const shopRow = new E('div', { cls: '_newStyle_3z0zc_1' });
  if (c.shop) shopRow.add(new E('span', { cls: '_name_3z0zc_15' }).add(new E('span', { cls: '_limit_3z0zc_23' }).add(c.shop)));
  shopRow.add(new E('a', { cls: '_newIcon_3z0zc_32', attrs: { href: '//chat.jd.com/index.action' } }));
  card.add(banner, new E('div', { cls: '_info_w_1y1ag_17' }).add(new E('div', { cls: '_info_1y1ag_17' }).add(priceBox, shopRow)));
  grid.add(card);
}
const adc = new E('div', { id: 'advertisingCenter', cls: '_advertisingCenter_1ppw2_13', rect: { x: 0, y: 5050, w: 1440, h: 260 } });
const adl = new E('div', { cls: '_advertisingList_1ppw2_36' }); adc.add(adl);
for (const t of inp.tiles) {
  const item = new E('div', { cls: '_item_ncezi_16', rect: { x: t.x - 20, y: t.abs_y - 160, w: 220, h: 230 } });
  const pre = t.box_text.split(/[¥￥]/)[0].trim();
  // Recorded chain: span._price_ < div._wrapper_ < div._priceConter_ < div._info_ < div._item_
  const small = (h) => ({ x: t.x, y: t.abs_y, w: 200, h });
  const p = new E('span', { cls: '_price_t0dwj_14', rect: small(20) }).add(t.price_text);
  item.add(new E('div', { cls: '_info_ncezi_61', rect: small(70) }).add(new E('div', { cls: '_title_ncezi_1', rect: small(40) }).add(pre),
    new E('div', { cls: '_priceConter_ncezi_79', rect: small(22) }).add(new E('div', { cls: '_wrapper_t0dwj_1', rect: small(20) }).add(p))));
  adl.add(item);
}
root.add(adc);
const body = new E('body', { rect: { x: 0, y: 0, w: 1440, h: inp.doc_height } }).add(root);
global.document = { body, documentElement: { scrollHeight: inp.doc_height, scrollTop: SCROLL_Y },
  querySelectorAll: (s) => body.querySelectorAll(s), querySelector: (s) => body.querySelector(s),
  hasFocus: () => true, visibilityState: 'visible' };
global.window = { scrollY: SCROLL_Y, innerHeight: inp.viewport_h, innerWidth: 1440,
  getComputedStyle: () => ({ ...DEF_STYLE }) };
global.getComputedStyle = global.window.getComputedStyle;
global.location = { href: 'https://search.jd.com/Search?keyword=x', host: 'search.jd.com', pathname: '/Search' };
const value = eval(JS);
process.stdout.write(JSON.stringify(value));
"""


def run_extract_state_js(work: Path, bsk_rt: Any, cards: list[dict], tiles: list[dict], scroll_y: float,
                         doc_height: int, viewport_h: int) -> dict:
    (work / "runner.js").write_text(NODE_RUNNER, encoding="utf-8")
    (work / "extract_state.js").write_text(bsk_rt.EXTRACT_STATE_JS, encoding="utf-8")
    inp = work / "dom_input.json"
    inp.write_text(json.dumps({"cards": cards, "tiles": tiles, "scroll_y": scroll_y, "doc_height": doc_height,
                               "viewport_h": viewport_h}, ensure_ascii=False), encoding="utf-8")
    proc = subprocess.run(["node", str(work / "runner.js"), str(inp), str(work / "extract_state.js")],
                          capture_output=True, text=True, encoding="utf-8", timeout=120)
    if proc.returncode != 0:
        raise RuntimeError(f"node EXTRACT_STATE_JS failed: {proc.stderr[:2000]}")
    return json.loads(proc.stdout)


class ReplayBsk:
    """Fake BSK client: EXTRACT_STATE_JS → node-evaluated snapshot of the current round."""

    def __init__(self, snapshots: list[dict]):
        self.snapshots = snapshots
        self.round = 0
        self.calls: list[list[str]] = []

    def run(self, args, *, timeout=120):
        self.calls.append(list(args)[:3])
        if args[:2] == ["cooperate", "sync"]:
            return {"ok": True, "data": {"context_id": "REPLAY", "observation_id": "REPLAY"}}
        if args and args[0] == "evaluate":
            expr = args[3]
            if "card_stats" in expr:
                return {"ok": True, "data": {"value": self.snapshots[min(self.round, len(self.snapshots) - 1)]}}
            if "scrollBy(0, step)" in expr:
                self.round += 1
                return {"ok": True, "data": {"value": {"host": "document"}}}
            return {"ok": True, "data": {"value": {"ok": True}}}
        return {"ok": True, "data": {}}


def main() -> int:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = OUT_ROOT / ts
    out.mkdir(parents=True, exist_ok=False)
    work = out / "_replay_work"
    work.mkdir()
    checks: list[dict] = []

    def check(name: str, cond: bool, detail: Any = None, section: str = "real_sample") -> None:
        checks.append({"section": section, "name": name, "pass": bool(cond), "detail": detail})

    bsk_rt = load("p5_bsk_runtime")
    p5f = load("p5f_collect_all_links")
    p5n = load("p5n_card_price_screen")

    # ---------- 1. real probe → per-round DOM → real EXTRACT_STATE_JS (node) ----------
    obs = json.loads((PROBE / "observations_raw.json").read_text(encoding="utf-8"))
    rounds = json.loads((PROBE / "scroll_coverage.json").read_text(encoding="utf-8"))
    tiles_src = json.loads((PROBE / "price_nodes_outside_sku.json").read_text(encoding="utf-8"))["items"]
    probe_cards = json.loads((PROBE / "cards.json").read_text(encoding="utf-8"))
    snapshots = []
    for rd in rounds:
        rcards = sorted([o for o in obs if o["round"] == rd["round"]], key=lambda o: o["dom_index"])
        snap = run_extract_state_js(work, bsk_rt, rcards, tiles_src, float(rd["scroll_y"] or 0),
                                    int(rd["doc_height"]), int(rd["viewport_h"]))
        snapshots.append(snap)
    s0 = snapshots[0]
    check("JS: first-seen cards in snapshot", len(s0["cards"]) == 53, len(s0["cards"]))
    check("JS: same-id repeats captured as duplicate_cards", len(s0["duplicate_cards"]) == 2,
          [(d["jd_product_id"], d["card_abs_y"], d["title"][:30]) for d in s0["duplicate_cards"]])
    check("JS: unique_ids unchanged (53)", len(s0["unique_ids"]) == 53, len(s0["unique_ids"]))
    check("JS: no_sku_tiles = 6", len(s0["no_sku_tiles"]) == 6, len(s0["no_sku_tiles"]))
    check("JS: price via textContent (no split decimal)",
          all(c["card_price_main_text"] and " " not in c["card_price_main_text"] for c in s0["cards"] + s0["duplicate_cards"]),
          [c["card_price_main_text"] for c in s0["cards"][:5]])
    check("JS: price status OK 55/55", sum(c["card_price_status"] == "OK" for c in s0["cards"] + s0["duplicate_cards"]) == 55)
    check("JS: shop status OK 55/55", sum(c["card_shop_status"] == "OK" for c in s0["cards"] + s0["duplicate_cards"]) == 55)
    (out / "replay_extract_state_round0.json").write_text(json.dumps(s0, ensure_ascii=False, indent=1), encoding="utf-8")

    # ---------- 2+3. real collect_one_page_bsk + real p5f run_collect_all (isolated) ----------
    fake = ReplayBsk(snapshots)
    p5f.COLLECT_ROOT = (out / "p5f_offline_replay").resolve()
    p5f.COLLECT_ROOT.mkdir()

    def page_fn(page_index: int, query: str) -> dict:
        return bsk_rt.collect_one_page_bsk(fake, "REPLAY", query=query, page_index=page_index, expected_page=page_index,
                                           log=lambda *_a, **_k: None)

    res = p5f.run_collect_all(query=QUERY, business_config=BIZ_CFG, max_pages=1, search_timeout_seconds=120,
                              allow_browser=False, page_fn=page_fn, backend="bsk")
    run_dir = Path(res["run_dir"])
    (run_dir / "OFFLINE_REPLAY_NOT_LIVE.txt").write_text(
        "离线回放：数据来自 artifacts/card_price_probes/20261118T080343Z_bsk_fullpage 的真实探针记录，"
        "经 Node DOM 替身执行 EXTRACT_STATE_JS 后送入 p5f。不是一次新的现场采集。\n", encoding="utf-8")
    cand = json.loads((run_dir / "all_candidates.json").read_text(encoding="utf-8"))
    cocc = json.loads((run_dir / "card_occurrences.json").read_text(encoding="utf-8"))
    tiles = json.loads((run_dir / "no_sku_ad_tiles.json").read_text(encoding="utf-8"))
    cov = json.loads((run_dir / "coverage.json").read_text(encoding="utf-8"))
    check("p5f: card_occurrences = 55", len(cocc) == 55, len(cocc))
    check("p5f: unique candidates = 53", len(cand) == 53, len(cand))
    check("p5f: no_sku_ad_tiles = 6", len(tiles) == 6, len(tiles))
    check("p5f: coverage occurrence/unique math unchanged (rows path)", cov["unique_candidates"] == 53, cov["unique_candidates"])
    # field equality vs probe cards.json, keyed by (id, y)
    probe_by = {(c["data_sku"], c["abs_y"]): c for c in probe_cards}
    mism = []
    for o in cocc:
        p = probe_by.get((o["jd_product_id"], o["card_abs_y"]))
        if not p:
            mism.append(("missing_slot", o["jd_product_id"], o["card_abs_y"]))
            continue
        for a, b in (("title", "title"), ("card_price_main_text", "main_price_text"), ("card_price_gray_text", "gray_price_text"),
                     ("card_price_label", "label"), ("card_shop_name", "shop")):
            if (o.get(a) or None) != (p.get(b) or None):
                mism.append((o["jd_product_id"], a, o.get(a), p.get(b)))
        if bool(o.get("ad_marked")) != bool(p.get("ad_marked")):
            mism.append((o["jd_product_id"], "ad", o.get("ad_marked"), p.get("ad_marked")))
    check("p5f vs probe: title/price/gray/label/shop/ad identical for all 55 slots", not mism, mism[:10])
    dup = [c for c in cand if c["jd_product_id"] == "100388323896"][0]
    check("p5f: duplicate id keeps both titles + model tags", dup["card_occurrence_count"] == 2 and len(dup["card_title_variants"]) == 2
          and dup["card_evidence_conflict"], {k: dup[k] for k in ("card_title_variants", "card_model_tag_variants", "card_price_variants")})

    # ---------- 4. p5n via normal entries ----------
    def p5n_run(tag: str, extra: list[str]) -> dict:
        root = out / f"p5n_{tag}"
        root.mkdir()
        rc = p5n.main([*extra, "--batch-excel", str(BATCH), "--sku", "B913A", "--out-root", str(root)])
        d = next(root.iterdir())
        s = json.loads((d / "summary.json").read_text(encoding="utf-8"))
        return {"rc": rc, "dir": d, "summary": s,
                "cands": [(r["商品ID"], r["分组"]) for r in csv.DictReader((d / "candidates.csv").open(encoding="utf-8-sig"))]}

    A = p5n_run("from_p5f", ["--p5f-run", str(run_dir)])
    B = p5n_run("from_cards", ["--cards", str(PROBE / "cards.json"), "--no-id-ads", str(PROBE / "bottom_ad_tiles_without_sku.json")])
    A0 = p5n_run("from_p5f_nobrand", ["--p5f-run", str(run_dir), "--no-brand-filter"])
    B0 = p5n_run("from_cards_nobrand", ["--cards", str(PROBE / "cards.json"), "--no-id-ads", str(PROBE / "bottom_ad_tiles_without_sku.json"), "--no-brand-filter"])
    prev = [(r["商品ID"], r["分组"]) for r in csv.DictReader((P3_RESULT / "candidates.csv").open(encoding="utf-8-sig"))]
    sa = A["summary"]
    check("p5n(p5f): raw 55 / unique 53", sa["raw_card_records"] == 55 and sa["unique_products"] == 53)
    check("p5n(p5f): red line 127 from batch B913A row", sa["target"]["red_line"] == "127.00" and "第2行" in sa["target"]["red_line_source"], sa["target"]["red_line_source"])
    check("p5n(p5f): HTML/Excel/CSV consistent", sa["output_consistency"]["consistent"], sa["output_consistency"])
    check("p5n: base conclusions equal (p5f vs cards, brand off)", sorted(A0["cands"]) == sorted(B0["cands"]), (len(A0["cands"]), len(B0["cands"])))
    check("p5n: brand-off result equals previous P3 run (15)", sorted(A0["cands"]) == sorted(prev), (len(A0["cands"]), len(prev)))
    check("p5n: brand-on equal between inputs", sorted(A["cands"]) == sorted(B["cands"]), (len(A["cands"]), len(B["cands"])))
    removed = sorted(set(A0["cands"]) - set(A["cands"]))
    added = sorted(set(A["cands"]) - set(A0["cands"]))
    check("p5n: brand filter only removes, never adds", not added, {"removed": removed, "added": added})
    conf = sa["conflict_products"]
    check("p5n: 100388323896 conflict keeps both occurrences (B913AX → 其他型号)",
          any(c["data_sku"] == "100388323896" and "其他型号" in c["judgements"] and len(c["titles"]) == 2 for c in conf), conf)
    check("p5n: ¥127 not low (3 products at 127 excluded)", sa["equal_red_line_not_low"] == 3, sa["equal_red_line_not_low"])
    check("p5n: no-ID ads = 6, low signal 0", sa["no_id_ads"] == 6 and sa["no_id_ads_low_signal"] == 0)
    check("p5n: price unknown 0 on real sample", sa["price_unknown"] == 0)
    check("p5n: P1 = 0 on real sample (target-model prices ≥ 127)", sa["candidates_p1"] == 0)

    # ---------- 5. old p5f run without prices ----------
    C = p5n_run("old_p5f_659_no_price", ["--p5f-run", str(OLD_P5F_RUN)])
    sc = C["summary"]
    check("old p5f (659, no price): readable, all price unknown, 0 candidates",
          sc["input_format"] == "p5f_occurrences_no_card_price" and sc["unique_products"] == 659
          and sc["price_unknown"] == 659 and sc["candidates_total"] == 0,
          {k: sc[k] for k in ("input_format", "unique_products", "price_unknown", "candidates_total", "price_unknown_reasons")},
          section="historical_old_format")

    # ---------- 6. cross-SKU ----------
    refused = False
    try:
        p5n.main(["--p5f-run", str(run_dir), "--batch-excel", str(BATCH), "--sku", "B913AC", "--out-root", str(out / "p5n_cross_sku_should_refuse")])
    except SystemExit as exc:
        refused = "跨 SKU" in str(exc)
    check("cross-SKU: B913A collection screened as B913AC is refused", refused)
    import argparse
    t_ac = p5n.resolve_target(argparse.Namespace(batch_excel=str(BATCH), sku="B913AC", expected_model=None, red_line=None, expected_brand=None))
    t_a = p5n.resolve_target(argparse.Namespace(batch_excel=str(BATCH), sku="B913A", expected_model=None, red_line=None, expected_brand=None))
    check("cross-SKU: per-SKU red lines distinct (B913A 127 / B913AC 100)", str(t_a["red_line"]) == "127.00" and str(t_ac["red_line"]) == "100.00",
          (str(t_a["red_line"]), str(t_ac["red_line"])))

    # ---------- 7. module self-checks (synthetic) ----------
    def sub(cmd: list[str]) -> tuple[bool, str]:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=ROOT, timeout=900,
                           env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"})
        tail = (p.stdout or "").strip().splitlines()[-1:] or [""]
        return p.returncode == 0, tail[0][:200]

    for name, cmd in [
        ("p5n --self-check", [PY, str(SCRIPTS / "p5n_card_price_screen.py"), "--self-check"]),
        ("p5f --self-check", [PY, str(SCRIPTS / "p5f_collect_all_links.py"), "--self-check"]),
        ("priceradar_model_match", [PY, str(SCRIPTS / "priceradar_model_match.py")]),
        ("p3a local checks + BSK paging recovery", [PY, "-c",
            "import sys;sys.path.insert(0,'scripts');import importlib.util as u;"
            "s=u.spec_from_file_location('p3a','scripts/p3a_jd_search.py');m=u.module_from_spec(s);s.loader.exec_module(m);"
            "import p5_bsk_runtime as r;f=m.run_local_logic_checks()+r.run_paging_recovery_offline_checks();"
            "print('OK' if not f else f);sys.exit(1 if f else 0)"]),
        ("p5b --self-check (regression)", [PY, str(SCRIPTS / "p5b_run_sku.py"), "--self-check"]),
        ("p5d --self-check (regression)", [PY, str(SCRIPTS / "p5d_run_batch.py"), "--self-check"]),
    ]:
        ok, tail = sub(cmd)
        check(name, ok, tail, section="synthetic_self_checks")

    # ---------- 8. outputs ----------
    for f in ("report.html", "report.xlsx", "candidates.csv"):
        shutil.copy2(A["dir"] / f, out / f)
    summary = {
        "generated_at_utc": ts,
        "nature": "OFFLINE_REPLAY_OF_REAL_PROBE — not a live p5f collection",
        "real_sample": str(PROBE.relative_to(ROOT)),
        "p5f_replay_run_dir": str(run_dir.relative_to(ROOT)),
        "primary_report_from": str(A["dir"].relative_to(ROOT)),
        "checks_total": len(checks), "checks_passed": sum(c["pass"] for c in checks),
        "checks": checks,
        "results": {
            "from_p5f_brand_on": {k: sa[k] for k in ("raw_card_records", "unique_products", "model_target", "model_other", "model_unknown",
                                                     "model_conflict", "candidates_total", "candidates_p1", "candidates_p2", "candidates_p3",
                                                     "other_brand_products", "other_brand_low_excluded", "equal_red_line_not_low",
                                                     "price_unknown", "no_id_ads", "no_id_ads_low_signal", "output_consistency")},
            "from_p5f_brand_off_candidates": len(A0["cands"]),
            "from_cards_brand_on_candidates": len(B["cands"]),
            "from_cards_brand_off_candidates": len(B0["cands"]),
            "previous_p3_candidates": len(prev),
            "brand_filter_removed": removed,
            "old_p5f_659": {k: sc[k] for k in ("input_format", "unique_products", "price_unknown", "candidates_total", "price_unknown_reasons")},
        },
    }
    (out / "integration_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"out={out}")
    print(f"checks {summary['checks_passed']}/{summary['checks_total']}")
    for c in checks:
        print(("PASS " if c["pass"] else "FAIL ") + f"[{c['section']}] {c['name']}" + ("" if c["pass"] else f" :: {c['detail']}"))
    return 0 if summary["checks_passed"] == summary["checks_total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
