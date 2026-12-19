"""
Shared BrowserSkill runtime for PriceRadar list collection (P5-G / P5-F).

Connection, page-state extract, next-page click, and wait-for-grid helpers.
Does not implement full collect-all orchestration (that stays in p5f).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from collections import Counter
from pathlib import Path
from typing import Any

def _default_bsk() -> Path:
    """BrowserSkill's installer puts the CLI in ~/.local/bin (bsk.exe on Windows, bsk on macOS/Linux)."""
    if os.name == "nt":
        return Path.home() / ".local" / "bin" / "bsk.exe"
    p = Path.home() / ".local" / "bin" / "bsk"
    return p if p.is_file() else Path(shutil.which("bsk") or p)


DEFAULT_BSK = Path(os.environ.get("BSK_EXE") or _default_bsk())
SEARCH_URL_TMPL = "https://search.jd.com/Search?keyword={q}&enc=utf-8"

SENSITIVE_KEY_RE = re.compile(
    r"(cookie|token|authorization|password|passwd|secret|address|phone|mobile|"
    r"身份证|收货|innerHTML|outerHTML)",
    re.IGNORECASE,
)

# Prefer slash N/M; never use 「上一页」后首数字 as current page.
# Title evidence (20261027 DOM diag): product name lives on DIV[title] inside
# plugin_goodsCardWrapper — NOT a[title]. Old selector a[title],…,a hit chat
# anchors with empty text → all titles blank.
EXTRACT_STATE_JS = r"""(() => {
  // Entrance fade-in still pending: a finite, running/paused animation whose explicit
  // keyframes go from opacity <= 0.05 to an explicit final opacity > 0.05.
  // Such a card is rendered (opacity frozen at the first frame, e.g. background tab),
  // not hidden. Anything else with low opacity stays rejected: no animation, an
  // animation ending transparent, implicit/unknown end keyframe, or infinite timing.
  // Read-only: never calls finish()/cancel() or changes styles.
  const fadeInPending = (el) => {
    const anims = el.getAnimations ? el.getAnimations() : [];
    for (const a of anims) {
      if (a.playState !== 'running' && a.playState !== 'paused') continue;
      const eff = a.effect;
      if (!eff || !eff.getComputedTiming || !eff.getKeyframes) continue;
      const timing = eff.getComputedTiming();
      if (!Number.isFinite(timing.endTime)) continue;
      const kfs = eff.getKeyframes().filter(k => k.opacity !== undefined && k.opacity !== null && k.opacity !== '');
      if (kfs.length < 2) continue;
      const rev = /reverse/.test(String(timing.direction || ''));
      const first = Number((rev ? kfs[kfs.length - 1] : kfs[0]).opacity);
      const last = Number((rev ? kfs[0] : kfs[kfs.length - 1]).opacity);
      const lastOffset = (rev ? kfs[0] : kfs[kfs.length - 1]).computedOffset;
      if (first <= 0.05 && last > 0.05 && (rev ? lastOffset === 0 : lastOffset === 1)) {
        return { name: a.animationName || null, first, last };
      }
    }
    return null;
  };
  const visibilityVerdict = (el) => {
    const st = window.getComputedStyle(el);
    const r = el.getBoundingClientRect();
    if (!(r.width > 0 && r.height > 0)) return { ok: false, why: 'zero_size' };
    if (st.display === 'none') return { ok: false, why: 'display_none' };
    if (st.visibility === 'hidden') return { ok: false, why: 'visibility_hidden' };
    if (Number(st.opacity || '1') > 0.05) return { ok: true, why: 'visible' };
    if (fadeInPending(el)) return { ok: true, why: 'opacity_entrance_animation_pending' };
    return { ok: false, why: 'opacity_low' };
  };
  const visible = (el) => visibilityVerdict(el).ok;
  const inViewport = (r) => r.bottom > 0 && r.top < window.innerHeight
    && r.right > 0 && r.left < window.innerWidth;

  const regionOf = (el) => {
    let n = el;
    for (let i = 0; i < 10 && n; i++) {
      const id = (n.id || '').toLowerCase();
      const cls = (typeof n.className === 'string' ? n.className : '').toLowerCase();
      const blob = id + ' ' + cls;
      if (/recommend|guess|similar|related|猜你喜欢|为你推荐|lookalike/i.test(blob)) {
        return 'recommend_or_related';
      }
      if (/plugin_goodscontainer|goodscontainer-box|_searchcontent_|searchcontent/i.test(blob)) {
        return 'main_results';
      }
      n = n.parentElement;
    }
    return 'unknown';
  };

  const pickTitle = (el) => {
    // 1) Same-card [title] attrs (observed: DIV[title]=product name)
    let best = '';
    let source = 'none';
    const titled = Array.from(el.querySelectorAll('[title]'));
    for (const t of titled) {
      const v = (t.getAttribute('title') || '').replace(/\s+/g, ' ').trim();
      if (!v || v.length < 4) continue;
      if (/^(广告|推广|收藏|加购|购物车)$/.test(v)) continue;
      if (!/[\u4e00-\u9fff]|B\d/i.test(v)) continue;
      if (v.length > best.length) {
        best = v;
        source = 'attr_title';
      }
    }
    // 2) aria-label
    if (!best) {
      const ariaNodes = Array.from(el.querySelectorAll('[aria-label]'));
      for (const a of ariaNodes) {
        const v = (a.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
        if (v.length >= 4 && /[\u4e00-\u9fff]|B\d/i.test(v) && !/^(广告|推广)$/.test(v)) {
          best = v;
          source = 'aria_label';
          break;
        }
      }
    }
    // 3) img[alt]
    if (!best) {
      for (const img of Array.from(el.querySelectorAll('img[alt]'))) {
        const v = (img.getAttribute('alt') || '').replace(/\s+/g, ' ').trim();
        if (v.length >= 4 && /[\u4e00-\u9fff]|B\d/i.test(v)) {
          best = v;
          source = 'img_alt';
          break;
        }
      }
    }
    // 4) visible text: drop leading 广告 markers; do NOT use search keyword
    if (!best) {
      const text = (el.innerText || '').replace(/\s+/g, ' ').trim();
      const parts = text.split(' ').filter(Boolean);
      const cand = parts.find(p =>
        p.length >= 8
        && /[\u4e00-\u9fff]/.test(p)
        && !/^(广告|推广|已售|到手价|加购|收藏)/.test(p)
        && !/^¥/.test(p)
        && !/^\d+$/.test(p)
      );
      if (cand) {
        best = cand;
        source = 'inner_text_phrase';
      }
    }
    return { title: best.slice(0, 200), title_source: best ? source : 'empty' };
  };

  // Card price / shop (20261118 BSK DOM probe, B913A page 1: 55/55 cards):
  // price container = span[class^=_price_] (main) → label sibling → span[class^=_gray_];
  // shop = span[class^=_name_]. CSS-module hash suffixes are ignored (prefix match).
  // Amounts use the node's textContent: innerText splits decimals ("¥ 151 . 85").
  // Nodes must belong to THIS card (closest [data-sku] === card). Missing → explicit status.
  const clsList = (n) => (typeof n.className === 'string' ? n.className.split(/\s+/).filter(Boolean) : []);
  const hasClsPrefix = (n, pre) => clsList(n).some(c => c.startsWith(pre));
  const ownedSpan = (card, pre) => {
    for (const n of card.querySelectorAll('span')) {
      if (hasClsPrefix(n, pre) && n.closest('[data-sku]') === card) return n;
    }
    return null;
  };
  const compactText = (n) => (n ? (n.textContent || '').replace(/\s+/g, '') : null);
  const pickCardPrice = (el) => {
    const main = ownedSpan(el, '_price_');
    const gray = ownedSpan(el, '_gray_');
    const mainText = compactText(main);
    let label = null;
    const sib = main ? main.nextElementSibling : null;
    if (sib && sib !== gray) label = (sib.textContent || '').replace(/\s+/g, ' ').trim() || null;
    const shopEl = ownedSpan(el, '_name_');
    const shop = shopEl ? (shopEl.textContent || '').replace(/\s+/g, ' ').trim() : '';
    return {
      card_price_main_text: mainText,
      card_price_gray_text: compactText(gray),
      card_price_label: label,
      card_price_status: !main ? 'MAIN_NODE_MISSING' : (/\d/.test(mainText || '') ? 'OK' : 'MAIN_NODE_EMPTY'),
      card_gray_status: gray ? 'PRESENT' : 'ABSENT',
      card_price_source: main ? 'span[class^=_price_].textContent' : null,
      card_shop_name: shop || null,
      card_shop_status: shop ? 'OK' : 'SHOP_NODE_MISSING',
      card_shop_source: shop ? 'span[class^=_name_].textContent' : null,
      card_visible_money_texts: ((el.innerText || '').match(/[¥￥]\s*\d[\d\s.]*/g) || [])
        .map(s => s.replace(/\s+/g, ' ').trim()).slice(0, 6),
    };
  };

  const nodes = Array.from(document.querySelectorAll('[data-sku]'));
  const out = [];
  const duplicate_cards = [];
  const seen = new Set();
  let nested_skipped_as_variant = 0;
  let recommend_count = 0;
  let main_count = 0;
  let hidden_skipped = 0;
  const hidden_reasons = {};
  const animation_pending_ids = [];
  const hidden_samples = [];
  for (const el of nodes) {
    const id = (el.getAttribute('data-sku') || '').trim();
    if (!id || !/^\d{5,}$/.test(id)) continue;
    const _vv = visibilityVerdict(el);
    if (_vv.ok && _vv.why === 'opacity_entrance_animation_pending') {
      // Rendered but still at the first frame of a fade-in: NOT counted as a visible
      // candidate yet (future visibility is not current evidence).
      if (!animation_pending_ids.includes(id)) animation_pending_ids.push(id);
      continue;
    }
    if (!_vv.ok) {
      hidden_skipped += 1;
      // same-moment evidence for why the card was judged hidden (filter unchanged)
      const _st = window.getComputedStyle(el); const _r = el.getBoundingClientRect();
      const _k = (_r.width <= 0 || _r.height <= 0 ? 'zero_size;' : '')
        + (_st.display === 'none' ? 'display_none;' : '')
        + (_st.visibility === 'hidden' ? 'visibility_hidden;' : '')
        + (Number(_st.opacity || '1') <= 0.05 ? 'opacity_low;' : '');
      hidden_reasons[_k || 'unknown'] = (hidden_reasons[_k || 'unknown'] || 0) + 1;
      if (hidden_samples.length < 3) hidden_samples.push({ id, w: Math.round(_r.width), h: Math.round(_r.height),
        display: _st.display, visibility: _st.visibility, opacity: _st.opacity,
        transition: (_st.transitionProperty || '') + ' ' + (_st.transitionDuration || ''),
        animation: _st.animationName || null,
        running_animations: el.getAnimations ? el.getAnimations().length : null,
        doc_visibility: document.visibilityState, has_focus: document.hasFocus() });
      continue;
    }
    const parentSkuEl = el.parentElement
      ? el.parentElement.closest('[data-sku]')
      : null;
    const parent_id = parentSkuEl && parentSkuEl !== el
      ? (parentSkuEl.getAttribute('data-sku') || '').trim()
      : null;
    // Nested data-sku: keep relation, do not copy parent title blindly
    const is_variant = !!(parent_id && parent_id !== id);
    if (is_variant) nested_skipped_as_variant += 1;
    const card_abs_y = Math.round(el.getBoundingClientRect().top + window.scrollY);
    if (seen.has(id)) {
      // Same id again in this snapshot (e.g. organic + ad slot): keep as separate
      // occurrence evidence; `out` / unique_ids stay first-seen (coverage unchanged).
      if (duplicate_cards.length < 120) {
        const t2 = pickTitle(el);
        const txt2 = (el.innerText || '').replace(/\s+/g, ' ').trim();
        duplicate_cards.push({
          jd_product_id: id,
          product_id: id,
          title: t2.title,
          title_source: t2.title_source,
          ad_marked: /广告|推广/.test(txt2) ? true : null,
          href: '',
          discovery_source: 'data_sku_card_repeat',
          result_region: regionOf(el),
          parent_product_id: is_variant ? parent_id : null,
          nested_product_ids: [],
          card_abs_y,
          ...pickCardPrice(el),
        });
      }
      continue;
    }
    seen.add(id);

    const region = regionOf(el);
    if (region === 'recommend_or_related') recommend_count += 1;
    if (region === 'main_results') main_count += 1;

    const { title, title_source } = pickTitle(el);
    const text = (el.innerText || '').replace(/\s+/g, ' ').trim();
    let ad_marked = null;
    if (/广告|推广/.test(text.slice(0, 40)) || /广告|推广/.test(text)) ad_marked = true;

    const hrefEl = el.querySelector(
      'a[href*="item.jd.com"], a[href*="item.m.jd.com"], a[href*="/product/"]'
    );
    let href = hrefEl ? (hrefEl.getAttribute('href') || '') : '';
    if (!href) {
      // constructed later from id; keep observed empty rather than chat links
      href = '';
    }
    const nested_ids = Array.from(el.querySelectorAll('[data-sku]'))
      .map(x => (x.getAttribute('data-sku') || '').trim())
      .filter(x => x && x !== id)
      .slice(0, 12);

    out.push({
      jd_product_id: id,
      product_id: id,
      title,
      title_source,
      ad_marked,
      href: href.slice(0, 300),
      discovery_source: is_variant ? 'data_sku_variant' : 'data_sku_card',
      result_region: region,
      parent_product_id: is_variant ? parent_id : null,
      nested_product_ids: nested_ids,
      card_abs_y,
      ...pickCardPrice(el),
    });
  }

  // Bottom ad strip items without data-sku (20261118 probe: #advertisingCenter, 6 items):
  // visible text + price only; NO product id or link is invented.
  const no_sku_tiles = [];
  for (const n of document.querySelectorAll('span')) {
    if (no_sku_tiles.length >= 40) break;
    if (!hasClsPrefix(n, '_price_') || n.closest('[data-sku]')) continue;
    let box = n;
    for (let i = 0; i < 6 && box.parentElement; i++) {
      box = box.parentElement;
      if (box.getBoundingClientRect().height > 120) break;
    }
    const text = (box.innerText || '').replace(/\s+/g, ' ').trim();
    const crumbs = [];
    let p = box;
    for (let i = 0; i < 6 && p; i++) {
      crumbs.push(p.tagName.toLowerCase() + (p.id ? '#' + p.id : '') + (clsList(p)[0] ? '.' + clsList(p)[0] : ''));
      p = p.parentElement;
    }
    const r = n.getBoundingClientRect();
    no_sku_tiles.push({
      id_status: 'NO_DATA_SKU',
      price_text: compactText(n),
      visible_title: text.split(/[¥￥]/)[0].trim().slice(0, 160),
      visible_text: text.slice(0, 220),
      container: crumbs.join(' < '),
      abs_y: Math.round(r.top + window.scrollY),
      x: Math.round(r.left),
    });
  }

  let current_page_hint = null;
  let total_pages_hint = null;
  let page_source = null;
  let pager_text = null;
  const pageSources = [];
  const all = Array.from(document.querySelectorAll('a, button, span, div, li, em, i, b, strong'));
  for (const el of all) {
    if (!visible(el)) continue;
    const t = (el.innerText || '').replace(/\s+/g, ' ').trim();
    if (!t || t.length > 24) continue;
    const m = t.match(/^<?\s*(\d+)\s*\/\s*(\d+)\s*>?$/);
    if (m) {
      const cur = parseInt(m[1], 10);
      const tot = parseInt(m[2], 10);
      if (cur >= 1 && tot >= cur && tot <= 500) {
        pageSources.push({ kind: 'slash_widget', cur, tot, text: t });
      }
    }
  }
  for (const el of all) {
    if (!visible(el)) continue;
    const t = (el.innerText || '').replace(/\s+/g, ' ').trim();
    if (!/^\d{1,3}$/.test(t)) continue;
    const cls = typeof el.className === 'string' ? el.className : '';
    if (/curr|active|selected|current|page_on|is-active/i.test(cls)
        || el.getAttribute('aria-current') === 'page') {
      const n = parseInt(t, 10);
      if (n >= 1 && n <= 500) {
        pageSources.push({ kind: 'active_digit', cur: n, tot: null, text: t, className: cls.slice(0, 80) });
      }
    }
  }
  for (const el of all) {
    const t = (el.innerText || '').replace(/\s+/g, ' ').trim();
    if (!t || t.length > 80) continue;
    if (t.includes('下一页') && (t.includes('上一页') || /共\s*\d+\s*页/.test(t))) {
      const r = el.getBoundingClientRect();
      if (r.height <= 120 && r.width >= 80) {
        pager_text = t;
        const mTotal = t.match(/共\s*(\d+)\s*页/);
        if (mTotal) {
          total_pages_hint = parseInt(mTotal[1], 10);
          pageSources.push({
            kind: 'strip_total_only',
            cur: null,
            tot: total_pages_hint,
            text: t,
            note: 'strip digits after 上一页 are page links, not current',
          });
        }
        break;
      }
    }
  }
  const slash = pageSources.find(p => p.kind === 'slash_widget');
  const digit = pageSources.find(p => p.kind === 'active_digit');
  if (slash) {
    current_page_hint = slash.cur;
    total_pages_hint = slash.tot;
    page_source = 'slash_widget';
  } else if (digit) {
    current_page_hint = digit.cur;
    page_source = 'active_digit';
  } else {
    page_source = 'unknown';
  }

  const next_candidates = [];
  for (const el of all) {
    const t = (el.innerText || '').replace(/\s+/g, ' ').trim();
    if (t !== '下一页') continue;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0 || r.width > 220 || r.height > 80) continue;
    const cls = typeof el.className === 'string' ? el.className : '';
    const disabled = el.hasAttribute('disabled')
      || (el.getAttribute('aria-disabled') || '') === 'true'
      || /disabled|is-disabled|pagination_disable/i.test(cls);
    const vis = visible(el);
    next_candidates.push({
      tag: el.tagName,
      className: cls.slice(0, 140),
      text: t,
      disabled,
      visible: vis,
      in_viewport: inViewport(r),
      area: Math.round(r.width * r.height),
      x: Math.round(r.left),
      y: Math.round(r.top),
      width: Math.round(r.width),
      height: Math.round(r.height),
      score: (vis ? 10 : 0) + (disabled ? -20 : 5) + (inViewport(r) ? 2 : 0)
        + (/pagination|page/i.test(cls) ? 5 : 0) + Math.min(r.top, 5000) / 1000,
    });
  }
  next_candidates.sort((a, b) => b.score - a.score);
  const next = next_candidates.find(c => c.visible && !c.disabled) || null;

  const body = (document.body && document.body.innerText || '').slice(0, 3000);
  const loading = /正在奋力加载|加载中|请稍候/.test(body);
  // Do NOT match bare「登录」(header link is always present).
  // Text cues + URL cues. 20261119: risk page cfe.m.jd.com/privatedomain/risk_handler/
  // showed only「验证一下，购物无忧 / 快速验证」and was missed by the text-only check.
  const RISK_TEXT = /访问频繁|无法搜索|验证码|安全验证|请登录后|登录后继续|验证一下|快速验证/;
  const riskUrl = /risk_handler|cfe\.m\.jd\.com/i.test(location.href);
  const offSearch = !!location.host && !/(^|\.)search\.jd\.com$/i.test(location.host);
  const restriction = RISK_TEXT.test(body)
    ? (body.match(/.{0,40}(访问频繁|无法搜索|验证码|安全验证|请登录后|登录后继续|验证一下|快速验证).{0,40}/) || ['restriction_hint'])[0]
    : (riskUrl ? 'RISK_PAGE:' + location.host + location.pathname
       : (offSearch ? 'NON_SEARCH_HOST:' + location.host : null));

  // Prefer goods container metrics when present (virtual list host).
  let scroll_host = 'document';
  let scroll_y = window.scrollY || document.documentElement.scrollTop || 0;
  let scroll_max = Math.max(
    0,
    (document.documentElement.scrollHeight || 0) - window.innerHeight
  );
  const goodsBox = document.querySelector(
    '.plugin_goodsContainer, [class*="goodsContainer"], [class*="_goodsContainer"]'
  );
  if (goodsBox) {
    const cs = getComputedStyle(goodsBox);
    const canScroll = goodsBox.scrollHeight > goodsBox.clientHeight + 20
      && /(auto|scroll)/.test(cs.overflowY || '');
    if (canScroll) {
      scroll_host = 'goods_container';
      scroll_y = goodsBox.scrollTop;
      scroll_max = Math.max(0, goodsBox.scrollHeight - goodsBox.clientHeight);
    }
  }
  const pagerNearBottom = (() => {
    if (!next) return false;
    // next control y relative to viewport; near bottom of page content
    return next.y > window.innerHeight * 0.4 || next.in_viewport;
  })();

  return {
    url: location.href.split('#')[0],
    host: location.host,
    search_keyword_input: (document.querySelector('#key, input[name=keyword]') || {}).value || null,
    data_sku_count: nodes.length,
    unique_ids: out.map(x => x.jd_product_id),
    cards: out.slice(0, 250),
    duplicate_cards,
    no_sku_tiles,
    card_stats: {
      extracted: out.length,
      nested_variant_nodes: nested_skipped_as_variant,
      recommend_count: recommend_count,
      main_count: main_count,
      hidden_skipped: hidden_skipped,
      hidden_reasons: hidden_reasons,
      visible_now: out.length,
      animation_pending: animation_pending_ids.length,
      animation_pending_ids: animation_pending_ids.slice(0, 60),
      has_focus: document.hasFocus(),
      hidden_samples: hidden_samples,
      document_visibility: document.visibilityState,
      with_title: out.filter(x => x.title).length,
    },
    pager_text,
    current_page_hint,
    total_pages_hint,
    page_source,
    page_sources: pageSources.slice(0, 8),
    next_control: next,
    next_candidates: next_candidates.slice(0, 8),
    loading_hint: loading,
    restriction_tip: restriction,
    scroll_host,
    scroll_y,
    scroll_max,
    pager_near_bottom: pagerNearBottom,
  };
})()"""

SCROLL_TO_NEXT_JS = r"""(() => {
  const nodes = Array.from(document.querySelectorAll('a, button, span, div, li, em, i'));
  let best = null;
  for (const el of nodes) {
    const t = (el.innerText || '').replace(/\s+/g, ' ').trim();
    if (t !== '下一页') continue;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0 || r.width > 220 || r.height > 80) continue;
    const cls = typeof el.className === 'string' ? el.className : '';
    const disabled = el.hasAttribute('disabled')
      || (el.getAttribute('aria-disabled') || '') === 'true'
      || /disabled|is-disabled/i.test(cls);
    if (disabled) continue;
    const score = r.top + (/pagination/i.test(cls) ? 1000 : 0);
    if (!best || score > best.score) best = { el, score, className: cls.slice(0, 140) };
  }
  if (!best) return { ok: false, reason: 'no_enabled_next' };
  best.el.scrollIntoView({ block: 'center', inline: 'nearest' });
  return { ok: true, className: best.className };
})()"""

MARK_NEXT_JS = r"""(() => {
  document.querySelectorAll('[data-pr-next]').forEach(el => el.removeAttribute('data-pr-next'));
  const nodes = Array.from(document.querySelectorAll('a, button, span, div, li, em, i'));
  const cands = [];
  for (const el of nodes) {
    const t = (el.innerText || '').replace(/\s+/g, ' ').trim();
    if (t !== '下一页') continue;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0 || r.width > 220 || r.height > 80) continue;
    const st = window.getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity||'1') < 0.05) continue;
    const cls = typeof el.className === 'string' ? el.className : '';
    const disabled = el.hasAttribute('disabled')
      || (el.getAttribute('aria-disabled') || '') === 'true'
      || /disabled|is-disabled/i.test(cls);
    if (disabled) continue;
    cands.push({
      el,
      className: cls.slice(0, 140),
      y: r.top,
      score: r.top + (/pagination_next|pagination/i.test(cls) ? 2000 : 0),
    });
  }
  cands.sort((a, b) => b.score - a.score);
  if (!cands.length) return { ok: false, reason: 'no_markable_next' };
  const best = cands[0];
  best.el.setAttribute('data-pr-next', '1');
  best.el.scrollIntoView({ block: 'center', inline: 'nearest' });
  return {
    ok: true,
    className: best.className,
    candidate_count: cands.length,
    selector: '[data-pr-next="1"]',
  };
})()"""

# v4.2.3-p5 fast scan (O2): identical marking, but (1) a hidden tab is refused BEFORE anything is marked or scrolled
# (the fresh visibility check that turn_to_next_page's separate pre-turn read did in p4), and (2) the page hint is
# returned for the record. Runs under the same strict context + observation receipt as MARK_NEXT_JS.
MARK_NEXT_FAST_JS = MARK_NEXT_JS.replace(
    "(() => {\n  document.querySelectorAll('[data-pr-next]')",
    "(() => {\n  if (document.visibilityState === 'hidden') return { ok: false, reason: 'tab_hidden', "
    "document_visibility: 'hidden' };\n  document.querySelectorAll('[data-pr-next]')", 1,
).replace(
    "    selector: '[data-pr-next=\"1\"]',\n  };",
    "    selector: '[data-pr-next=\"1\"]',\n    document_visibility: document.visibilityState,\n  };", 1,
)
assert MARK_NEXT_FAST_JS.count("tab_hidden") == 1 and MARK_NEXT_FAST_JS.count("document_visibility") == 2


def utc_iso_now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sanitize(value: Any, *, depth: int = 0) -> Any:
    # v4.2.3-p1: 8 → 16. Refusals are now kept inside evidence → state_read → attempts → raw → data → data →
    # observed_changes → examples → item; at 8 the examples (the facts the recovery decision rests on) were cut.
    # Strings stay capped at 500 chars and lists at 80 items.
    if depth > 16:
        return "[truncated_depth]"
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if SENSITIVE_KEY_RE.search(str(k)):
                out[str(k)] = "[redacted]"
            else:
                out[str(k)] = sanitize(v, depth=depth + 1)
        return out
    if isinstance(value, list):
        return [sanitize(v, depth=depth + 1) for v in value[:80]]
    if isinstance(value, str):
        if "<html" in value.lower() or "<!doctype" in value.lower():
            return "[redacted_html]"
        if len(value) > 500:
            return value[:500] + "…[truncated]"
        return value
    return value


def id_fingerprint(ids: list[str]) -> str:
    joined = ",".join(sorted(ids))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


def search_url_for(query: str) -> str:
    from urllib.parse import quote

    return SEARCH_URL_TMPL.format(q=quote(query))


class BskClient:
    def __init__(self, exe: Path | None = None):
        self.exe = Path(exe or DEFAULT_BSK)
        if not self.exe.is_file():
            raise FileNotFoundError(f"bsk not found: {self.exe}")

    def run(self, args: list[str], *, timeout: int = 120) -> dict[str, Any]:
        env = os.environ.copy()
        env["BSK_AUTO_START"] = "0"
        env["PATH"] = str(self.exe.parent) + os.pathsep + env.get("PATH", "")
        cmd = [str(self.exe), *args]
        if "--json" not in cmd:
            cmd = [str(self.exe), "--json", *args]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                env=env,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            return {"ok": False, "error": f"timeout: {exc}", "cmd": cmd}
        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()
        parsed: Any = None
        if stdout:
            try:
                parsed = json.loads(stdout)
            except json.JSONDecodeError:
                parsed = {"raw_stdout": stdout[:2000]}
        return {
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "cmd": cmd,
            "data": parsed,
            "stderr": stderr[:2000] if stderr else None,
        }


def check_prereqs(client: BskClient) -> dict[str, Any]:
    status = client.run(["status"])
    doctor = client.run(["doctor"])
    browsers = client.run(["browsers"])
    return {
        "checked_at_utc": utc_iso_now(),
        "bsk_exe": str(client.exe),
        "status": sanitize(status),
        "doctor": sanitize(doctor),
        "browsers": sanitize(browsers),
        "daemon_ready": bool(status.get("ok")),
        "browsers_list": (browsers.get("data") or {})
        if isinstance(browsers.get("data"), (dict, list))
        else browsers.get("data"),
    }


def pick_browser(browsers_payload: Any, explicit: str | None) -> dict[str, Any]:
    if explicit:
        return {"selector": explicit, "source": "cli --browser"}
    data = browsers_payload
    items: list[Any] = []
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        for key in ("browsers", "items", "connected"):
            if isinstance(data.get(key), list):
                items = data[key]
                break
        if not items and data.get("id"):
            items = [data]
    if not items:
        return {"selector": None, "error": "no_connected_browsers", "raw": data}
    if len(items) == 1:
        item = items[0]
        if isinstance(item, dict):
            sel = (
                item.get("instance_id")
                or item.get("id")
                or item.get("browser_id")
                or item.get("name")
                or item.get("label")
            )
            return {
                "selector": sel,
                "source": "single_connected",
                "browser": sanitize(item),
            }
        return {"selector": str(item), "source": "single_connected"}
    summaries = []
    for it in items:
        if isinstance(it, dict):
            summaries.append(
                {
                    "id": it.get("instance_id") or it.get("id") or it.get("browser_id"),
                    "name": it.get("name") or it.get("label"),
                    "browser": it.get("browser_name")
                    or it.get("browser")
                    or it.get("product"),
                }
            )
        else:
            summaries.append({"raw": str(it)})
    return {
        "selector": None,
        "error": "multiple_browsers_need_explicit_choice",
        "options": summaries,
    }


def cooperate_policy_from_prereqs(prereqs: dict[str, Any] | None) -> str:
    """Extension protocol <1.8 requires strict on every sync (BSK 0.4.x)."""
    if not prereqs:
        return "strict"
    status_wrap = prereqs.get("status")
    if isinstance(status_wrap, dict):
        data = status_wrap.get("data")
    else:
        data = None
    if not isinstance(data, dict):
        data = {}
    skew = data.get("version_skew_browsers") or []
    browsers = data.get("browsers") or []
    for b in list(skew) + list(browsers):
        if not isinstance(b, dict):
            continue
        ext_proto = str(
            b.get("client_protocol_version")
            or b.get("extension_protocol_version")
            or ""
        )
        if ext_proto and ext_proto < "1.8":
            return "strict"
        if b.get("version_skew"):
            return "strict"
    daemon_proto = str(data.get("protocol_version") or "")
    if daemon_proto >= "1.8":
        # Default target policy when peers are current; skew list handled above.
        return "auto"
    return "strict"


def cooperate_sync(
    client: BskClient,
    session: str,
    *,
    policy: str = "strict",
    settle: bool = False,
) -> dict[str, Any]:
    """Return sync payload including context_id for subsequent page actions."""
    args = ["cooperate", "sync", "--session", session, "--policy", policy]
    if settle:
        args.append("--settle")
    res = client.run(args, timeout=120)
    data = res.get("data")
    if not isinstance(data, dict):
        data = {}
    ctx = data.get("context_id") or data.get("context")
    obs = data.get("observation_id")
    if not obs and isinstance(data.get("observation"), dict):
        obs = data["observation"].get("observation_id")
    ob = data.get("observation") if isinstance(data.get("observation"), dict) else {}
    return {
        "ok": bool(res.get("ok") and ctx),
        "context_id": ctx,
        "observation_id": obs,
        # full VOM text (layers / modal) for the page-state classification only; never persisted as is
        "observation_text": ob.get("text") if isinstance(ob.get("text"), str) else None,
        "data": sanitize(data),
        "raw": sanitize(res),
    }


def _append_cooperate_receipt(
    args: list[str],
    sync: dict[str, Any],
    *,
    include_observation: bool,
) -> None:
    ctx = sync.get("context_id")
    if ctx:
        args.extend(["--context", str(ctx)])
    if include_observation:
        obs = sync.get("observation_id")
        if obs:
            args.extend(["--observation", str(obs)])


def run_page_action(
    client: BskClient,
    session: str,
    args: list[str],
    *,
    timeout: int = 45,
    cooperate_policy: str = "strict",
) -> dict[str, Any]:
    """Page-changing action (click/scroll-to) carrying the latest cooperate context.

    BSK 0.4.x/protocol 1.8 refuses actions without it (``cooperation_sync_required``,
    effect_state=none). One sync, one action; no retry of an uncertain action.
    """
    sync = cooperate_sync(client, session, policy=cooperate_policy)
    if not sync.get("context_id"):
        return {
            "ok": False,
            "exit_code": None,
            "cmd": args,
            "data": {"reason": "cooperate_sync_failed"},
            "sync": sync,
        }
    full = list(args)
    _append_cooperate_receipt(full, sync, include_observation=False)
    return client.run(full, timeout=timeout)


def eval_json(
    client: BskClient,
    session: str,
    expression: str,
    *,
    context_id: str | None = None,
    observation_id: str | None = None,
    cooperate_policy: str = "strict",
    cooperate_settle: bool = False,
    depends_on: list[str] | None = None,
) -> dict[str, Any]:
    """Strict-policy evaluate with a fresh (or supplied) cooperate receipt.

    ``depends_on`` (strict policy only, BSK >= 0.5.0): declared decision regions. Then ``--observation`` is
    omitted on purpose — with it BSK 0.5.0 compared the whole page again; BSK 0.6.0 (ext background.js
    ``b()``) compares only each dependency's region + page-wide form values + modal layers for tool.evaluate.
    Without ``depends_on`` the whole page must still match the sync (``--observation``), as before.
    """
    ctx = context_id
    obs = observation_id
    sync_meta = None
    if not ctx or (not obs and not depends_on):
        sync_meta = cooperate_sync(
            client,
            session,
            policy=cooperate_policy,
            settle=cooperate_settle,
        )
        if not ctx:
            ctx = sync_meta.get("context_id")
        if not obs:
            obs = sync_meta.get("observation_id")
        if not ctx:
            return {
                "ok": False,
                "value": None,
                "sync": sync_meta,
                "raw": sync_meta.get("raw") if sync_meta else None,
            }
    args = ["evaluate", "--session", session, expression]
    sync_for_receipt = sync_meta or {
        "context_id": ctx,
        "observation_id": obs,
    }
    _append_cooperate_receipt(
        args, sync_for_receipt, include_observation=not depends_on
    )
    for dep in depends_on or []:
        args.extend(["--depends-on", str(dep)])
    res = client.run(args, timeout=60)
    data = res.get("data")
    if isinstance(data, dict) and "value" in data:
        value = data.get("value")
    else:
        value = data
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            pass
    out = {
        "ok": res.get("ok"),
        "value": value,
        "context_id": ctx,
        "observation_id": obs,
        "depends_on": list(depends_on) if depends_on else None,
        "raw": sanitize(res),
    }
    if sync_meta:
        out["sync"] = sync_meta
    return out


def observe_page(
    client: BskClient,
    session: str,
    *,
    cooperate_policy: str = "strict",
    settle: bool = False,
) -> dict[str, Any]:
    sync = cooperate_sync(client, session, policy=cooperate_policy, settle=settle)
    ctx = sync.get("context_id")
    if not ctx:
        return {"ok": False, "sync": sync, "data": None}
    args = ["observe", "--session", session]
    _append_cooperate_receipt(args, sync, include_observation=False)
    res = client.run(args, timeout=90)
    raw_data = res.get("data")
    vom_text = ""
    if isinstance(raw_data, dict):
        vom_text = str(raw_data.get("text") or "")
    return {
        "ok": res.get("ok"),
        "context_id": ctx,
        "observation_id": sync.get("observation_id"),
        "sync": sync,
        "vom_text": vom_text,
        "data": sanitize(raw_data),
        "raw": sanitize(res),
    }


def screenshot_session(
    client: BskClient,
    session: str,
    out_path: Path,
    *,
    ref: str | None = None,
    context_id: str | None = None,
    observation_id: str | None = None,
    cooperate_policy: str = "strict",
    cooperate_settle: bool = False,
) -> dict[str, Any]:
    sync = None
    ctx = context_id
    obs = observation_id
    if not ctx or (ref and not obs):
        sync = cooperate_sync(
            client, session, policy=cooperate_policy, settle=cooperate_settle
        )
        if not ctx:
            ctx = sync.get("context_id")
        if not obs:
            obs = sync.get("observation_id")
    if not ctx:
        return {"ok": False, "sync": sync}
    args = ["screenshot", "--session", session, "--out", str(out_path)]
    receipt = sync or {"context_id": ctx, "observation_id": obs}
    _append_cooperate_receipt(
        args, receipt, include_observation=bool(obs)
    )
    if ref:
        args.extend(["--ref", ref])
    res = client.run(args, timeout=120)
    return {
        "ok": res.get("ok"),
        "context_id": ctx,
        "sync": sync,
        "data": sanitize(res.get("data")),
        "path": str(out_path) if out_path.is_file() else None,
        "raw": sanitize(res),
    }


def scroll_to_target(
    client: BskClient,
    session: str,
    *,
    ref: str | None = None,
    selector: str | None = None,
    context_id: str | None = None,
    observation_id: str | None = None,
    cooperate_policy: str = "strict",
) -> dict[str, Any]:
    sync = None
    ctx = context_id
    obs = observation_id
    if not ctx:
        sync = cooperate_sync(client, session, policy=cooperate_policy, settle=False)
        ctx = sync.get("context_id")
        obs = obs or sync.get("observation_id")
    if not ctx:
        return {"ok": False, "sync": sync}
    args = ["scroll-to", "--session", session]
    if ref:
        args.append(ref)
    elif selector:
        args.extend(["--selector", selector])
    else:
        return {"ok": False, "error": "ref_or_selector_required"}
    receipt = sync or {"context_id": ctx, "observation_id": obs}
    _append_cooperate_receipt(args, receipt, include_observation=bool(obs))
    res = client.run(args, timeout=60)
    return {"ok": res.get("ok"), "raw": sanitize(res), "sync": sync}


def pager_from_state(v: dict[str, Any]) -> dict[str, Any]:
    next_ctrl = v.get("next_control")
    disabled = bool(next_ctrl and next_ctrl.get("disabled"))
    if next_ctrl and next_ctrl.get("visible") and not disabled:
        status = "FOUND"
    elif next_ctrl and disabled:
        status = "DISABLED"
        disabled = True
    elif not next_ctrl:
        # Check if any candidate exists but disabled
        cands = v.get("next_candidates") or []
        if cands and all(c.get("disabled") for c in cands):
            status = "DISABLED"
            disabled = True
        else:
            status = "NOT_FOUND"
    else:
        status = "NOT_FOUND"
    return {
        "status": status,
        "disabled": disabled,
        "current_page_hint": v.get("current_page_hint"),
        "total_pages_hint": v.get("total_pages_hint"),
        "page_source": v.get("page_source"),
        "pager_text": v.get("pager_text"),
        "control": next_ctrl,
        "next_candidates": v.get("next_candidates") or [],
    }


CARD_PRICE_FIELDS = (
    "card_price_main_text",
    "card_price_gray_text",
    "card_price_label",
    "card_price_status",
    "card_gray_status",
    "card_price_source",
    "card_shop_name",
    "card_shop_status",
    "card_shop_source",
    "card_visible_money_texts",
    "card_abs_y",
)
CARD_FIELDS_VERSION = "card-price-v1"
# Uniform page drift detection for card-slot merging (merge_card_occurrences).
PAGE_SHIFT_MIN_ANCHORS = 3
PAGE_SHIFT_MIN_AGREEMENT = 0.6


def card_price_fields(c: dict[str, Any]) -> dict[str, Any]:
    """Pass-through of card price/shop fields; absent (old JS / playwright) → NOT_CAPTURED."""
    out = {k: c.get(k) for k in CARD_PRICE_FIELDS}
    if "card_price_status" not in c:
        out["card_price_status"] = "NOT_CAPTURED"
        out["card_shop_status"] = "NOT_CAPTURED"
    return out


def card_occurrence_rows(
    state: dict[str, Any],
    *,
    query: str,
    page_index: int,
    scroll_pass: Any,
) -> list[dict[str, Any]]:
    """Every card seen in one snapshot: first-seen cards + same-id repeats (ad/organic)."""
    source_url = str(state.get("url") or "")
    firsts = cards_to_rows(list(state.get("cards") or []), query=query, page_index=page_index, source_url=source_url)
    repeats = cards_to_rows(list(state.get("duplicate_cards") or []), query=query, page_index=page_index, source_url=source_url)
    out = []
    for kind, rows in (("first_in_snapshot", firsts), ("repeat_in_snapshot", repeats)):
        for r in rows:
            item = {**r, "occurrence_kind": kind, "scroll_pass": scroll_pass}
            if kind == "repeat_in_snapshot":
                item["position_on_page"] = None  # slot evidence is card_abs_y
            out.append(item)
    return out


def merge_card_occurrences(
    acc: list[dict[str, Any]],
    new: list[dict[str, Any]],
    *,
    y_tolerance: int = 40,
) -> int:
    """Add occurrences not already seen (same id, same DOM slot), tolerant of page drift.

    Same slot = same id and |y - page_shift - last_y| <= y_tolerance, where page_shift is
    the uniform layout shift of THIS snapshot vs. the accumulated slots, estimated from
    anchor cards (ids seen exactly once in both). Evidence 20261119 B913AC p1: all 30
    pass-0 cards re-appeared at pass 3 exactly +44px (banner/layout above the grid),
    while the 3 genuine ad/organic repeats sat 864–1296px apart. Without a consistent
    anchor majority no shift is assumed (plain 40px rule). Within one snapshot a slot
    is matched at most once, so two real slots of one id are never merged.
    A later pass may fill a price/shop missing in an earlier read of the same slot.
    Every observation (pass, y, kind) is kept in `observations`. Returns new slots.
    """
    added = 0

    def last_y(o: dict[str, Any]) -> Any:
        return o.get("card_abs_y_last", o.get("card_abs_y"))

    acc_by: dict[str, list[dict[str, Any]]] = {}
    for prev in acc:
        acc_by.setdefault(str(prev.get("jd_product_id") or ""), []).append(prev)
    new_count = Counter(str(o.get("jd_product_id") or "") for o in new)
    deltas = []
    for o in new:
        pid = str(o.get("jd_product_id") or "")
        prevs = acc_by.get(pid) or []
        if new_count[pid] == 1 and len(prevs) == 1 and o.get("card_abs_y") is not None and last_y(prevs[0]) is not None:
            deltas.append(int(o["card_abs_y"]) - int(last_y(prevs[0])))
    shift = 0
    if len(deltas) >= PAGE_SHIFT_MIN_ANCHORS:
        med = sorted(deltas)[len(deltas) // 2]
        agree = sum(1 for d in deltas if abs(d - med) <= y_tolerance)
        if agree / len(deltas) >= PAGE_SHIFT_MIN_AGREEMENT:
            shift = med
    used: set[int] = set()
    # Geometric pairing first, then count-based pairing: JD search does not recycle rendered
    # cards, so an id's real slot count on a page = its max simultaneous count in one snapshot.
    # A re-read that cannot be paired by position (non-uniform reflow: 20261119 B915A p1 pass 8,
    # deltas 0/-456/-462/-916px) goes to one of that id's still-unused slots in y order; a new
    # slot is created only when this snapshot shows the id MORE times than it has slots.
    ordered = sorted(new, key=lambda o: (o.get("card_abs_y") is None, o.get("card_abs_y") or 0))
    geo: dict[int, dict[str, Any] | None] = {}
    for occ in ordered:
        pid = str(occ.get("jd_product_id") or "")
        y = occ.get("card_abs_y")
        same = None
        cands = [p for p in acc_by.get(pid) or [] if id(p) not in used]
        if y is None:
            same = next((p for p in cands if last_y(p) is None), None)
        else:
            # shifted distance first; unshifted only as fallback (cards not affected by the shift)
            for s in ([shift, 0] if shift else [0]):
                scored = [(abs(int(y) - s - int(last_y(p))), n, p) for n, p in enumerate(cands) if last_y(p) is not None]
                scored = [t for t in scored if t[0] <= y_tolerance]
                if scored:
                    same = min(scored, key=lambda t: (t[0], t[1]))[2]
                    break
        if same is not None:
            used.add(id(same))
        geo[id(occ)] = same
    for occ in ordered:
        pid = str(occ.get("jd_product_id") or "")
        if not pid:
            continue
        y = occ.get("card_abs_y")
        same = geo.get(id(occ))
        matched_by = "position"
        if same is None:
            spare = sorted((p for p in acc_by.get(pid) or [] if id(p) not in used),
                           key=lambda p: (last_y(p) is None, last_y(p) or 0))
            if spare:
                same, matched_by = spare[0], "slot_count_reflow"
                used.add(id(same))
        if same is None:
            rec = {**occ, "occurrence_no": len(acc) + 1,
                   "observations": [{"scroll_pass": occ.get("scroll_pass"), "card_abs_y": y,
                                     "occurrence_kind": occ.get("occurrence_kind")}]}
            acc.append(rec)
            acc_by.setdefault(pid, []).append(rec)
            used.add(id(rec))
            added += 1
            continue
        same.setdefault("observations", [{"scroll_pass": same.get("scroll_pass"), "card_abs_y": same.get("card_abs_y"),
                                          "occurrence_kind": same.get("occurrence_kind")}])
        same["observations"].append({"scroll_pass": occ.get("scroll_pass"), "card_abs_y": y,
                                     "occurrence_kind": occ.get("occurrence_kind"), "page_shift_applied": shift or 0,
                                     "matched_by": matched_by})
        if y is not None:
            same["card_abs_y_last"] = y
        same.setdefault("scroll_passes_seen", [same.get("scroll_pass")])
        if occ.get("scroll_pass") not in same["scroll_passes_seen"]:
            same["scroll_passes_seen"].append(occ.get("scroll_pass"))
        if same.get("card_price_status") != "OK" and occ.get("card_price_status") == "OK":
            for k in CARD_PRICE_FIELDS:
                if k != "card_abs_y":
                    same[k] = occ.get(k)
        if not (same.get("title") or "").strip() and (occ.get("title") or "").strip():
            same["title"] = occ["title"]
            same["title_source"] = occ.get("title_source")
    return added


def merge_no_sku_tiles(acc: list[dict[str, Any]], new: list[dict[str, Any]]) -> None:
    keys = {(t.get("price_text"), (t.get("visible_text") or "")[:80]) for t in acc}
    for t in new or []:
        k = (t.get("price_text"), (t.get("visible_text") or "")[:80])
        if k not in keys:
            keys.add(k)
            acc.append(dict(t))


def cards_to_rows(
    cards: list[dict[str, Any]],
    *,
    query: str,
    page_index: int,
    source_url: str,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for i, c in enumerate(cards, start=1):
        pid = str(c.get("jd_product_id") or c.get("product_id") or "")
        if not pid:
            continue
        # Never fill title from the search query.
        title = str(c.get("title") or "").strip()
        title_source = str(c.get("title_source") or ("empty" if not title else "unknown"))
        if title and title.replace(" ", "") == query.replace(" ", ""):
            title = ""
            title_source = "rejected_query_echo"
        ad_marked = c.get("ad_marked")
        if ad_marked is None:
            ad_status = "广告标识未知，不能写 false"
        elif ad_marked:
            ad_status = "页面有广告标识"
        else:
            ad_status = "未发现广告标识，不能断言非广告"
            ad_marked = False
        href = str(c.get("href") or "")
        if href and ("chat.jd.com" in href or "passport" in href):
            href = ""
        rows.append(
            {
                "query": query,
                "product_id": pid,
                "jd_product_id": pid,
                "title": title,
                "title_source": title_source,
                "result_region": c.get("result_region") or "unknown",
                "parent_product_id": c.get("parent_product_id"),
                "nested_product_ids": c.get("nested_product_ids") or [],
                "ad_marked": ad_marked,
                "ad_status": ad_status,
                "observed_url": href or None,
                "normalized_url": f"https://item.jd.com/{pid}.html",
                "normalize_status": "constructed_from_data_sku",
                "discovery_source": c.get("discovery_source") or "data_sku_card",
                "source_search_url": source_url.split("?")[0] if source_url else None,
                "discovered_at_utc": utc_iso_now(),
                "position_on_page": i,
                "page": page_index,
                **card_price_fields(c),
            }
        )
    return rows


WAIT_MAX_SETTLED_RESYNCS = 2  # bounded recovery for refused state reads per wait
PAGE_TURN_UNCONFIRMED = "page_turn_unconfirmed_state_read_refused"
RISK_HOST_RE = re.compile(r"(risk_handler|cfe\.m\.jd\.com)", re.I)


def risk_tip_from_state(v: dict[str, Any]) -> str | None:
    """Access-restriction verdict for one page state (text tip OR off-search / risk URL).

    Empty state (no host) is not a verdict. Login is reported separately by callers.
    """
    if not isinstance(v, dict):
        return None
    tip = v.get("restriction_tip")
    if tip:
        return str(tip)
    host, url = str(v.get("host") or ""), str(v.get("url") or "")
    if RISK_HOST_RE.search(url) or RISK_HOST_RE.search(host):
        return f"RISK_PAGE:{host}"
    if host and "search.jd.com" not in host and "passport.jd.com" not in host:
        return f"NON_SEARCH_HOST:{host}"
    return None
# Agent Window hidden (document.visibilityState === 'hidden'). hasFocus()=false alone is
# NOT hidden: a visible-but-unfocused window still renders and lazy-loads.
TAB_HIDDEN = "TAB_HIDDEN"
PAGE_TAB_HIDDEN = "PAGE_TAB_HIDDEN"


def wait_grid_and_page(
    client: BskClient,
    session_id: str,
    *,
    before_ids: list[str],
    before_page: int | None,
    expect_page: int | None = None,
    timeout_s: int = 28,
    max_settled_resyncs: int | None = None,
    poll_ms: int = 700,
) -> dict[str, Any]:
    """Wait (read-only) until the page label and grid confirm the turn.

    ``max_settled_resyncs`` (P5-2 page jump): when given, the caller's remaining resync budget — a sync-required
    refusal beyond it ends the wait at once (PAGE_TURN_UNCONFIRMED) instead of reading again. ``poll_ms``: the
    read-only pause between reads. Both default to the p4 behaviour (WAIT_MAX_SETTLED_RESYNCS, 700 ms).

    Each state read is classified as one of:
      confirmed  - valid read, expected page + changed grid, not loading
      same_page  - valid read, not (yet) the new page
      refused    - no valid page state (BSK refused / errored the read)
    A refused read is never treated as an empty page or as the original page.
    Sync-required refusals get a bounded settled resync (WAIT_MAX_SETTLED_RESYNCS)
    before the next read, within the same timeout; any other error stops the wait
    at once (no retry). No clicks or navigation happen here.
    """
    started = time.time()
    transitions: list[dict[str, Any]] = []
    last_valid: dict[str, Any] = {}
    before_fp = id_fingerprint(before_ids)
    stats = {"reads": 0, "valid_reads": 0, "same_page_reads": 0, "refused_reads": 0, "settled_resyncs": 0}
    last_error: dict[str, Any] | None = None
    next_receipt: dict[str, Any] | None = None
    last_kind = None
    client.run(
        [
            "wait-for-element",
            "--session",
            session_id,
            "--selector",
            "[data-sku]",
            "--state",
            "visible",
            "--timeout",
            f"{timeout_s}s",
        ],
        timeout=timeout_s + 15,
    )

    def _result(ok: bool, reason: str) -> dict[str, Any]:
        return {
            "ok": ok,
            "reason": reason,
            "value": last_valid,
            "transitions": transitions,
            "read_stats": dict(stats),
            "last_read_error": sanitize(last_error),
        }

    while time.time() - started < timeout_s:
        if next_receipt:
            snap = eval_json(
                client, session_id, EXTRACT_STATE_JS,
                context_id=next_receipt.get("context_id"),
                observation_id=next_receipt.get("observation_id"),
            )
            next_receipt = None
        else:
            snap = eval_json(client, session_id, EXTRACT_STATE_JS)
        stats["reads"] += 1
        last_kind = "refused"
        t_ms = int((time.time() - started) * 1000)
        err = _bsk_error_payload(snap)
        v = snap.get("value") if not err and isinstance(snap.get("value"), dict) else None
        if v is None:
            stats["refused_reads"] += 1
            last_error = err or {"message": "state_read_not_a_dict"}
            transitions.append({"t_ms": t_ms, "read": "refused", "code": (err or {}).get("code"),
                                "reason": ((err or {}).get("data") or {}).get("reason") if isinstance((err or {}).get("data"), dict) else (err or {}).get("reason")})
            if not is_sync_required_error(err):
                return _result(False, PAGE_TURN_UNCONFIRMED)  # non-sync error: stop, no retry
            if max_settled_resyncs is not None and stats["settled_resyncs"] >= max_settled_resyncs:
                return _result(False, PAGE_TURN_UNCONFIRMED)  # the caller's resync budget is spent: stop, no re-read
            if stats["settled_resyncs"] < (WAIT_MAX_SETTLED_RESYNCS if max_settled_resyncs is None else max_settled_resyncs):
                s = cooperate_sync(client, session_id, settle=True)
                stats["settled_resyncs"] += 1
                if s.get("ok"):
                    next_receipt = s
            client.run(["wait-ms", str(poll_ms)], timeout=15)
            continue

        stats["valid_reads"] += 1
        last_kind = "valid"
        last_valid = v
        if risk_tip_from_state(v):
            return _result(False, "SEARCH_RESTRICTED")  # risk / verification page after the click
        ids = [str(x) for x in (v.get("unique_ids") or [])]
        cur = v.get("current_page_hint")
        loading = bool(v.get("loading_hint"))
        fp = id_fingerprint(ids)
        new_n = len(set(ids) - set(before_ids))
        page_ok = False
        if isinstance(cur, int):
            if expect_page is not None:
                page_ok = cur == expect_page
            elif isinstance(before_page, int):
                page_ok = cur > before_page
            else:
                page_ok = cur >= 2
        grid_ok = len(ids) > 0 and (new_n > 0 or (page_ok and fp != before_fp))
        transitions.append({
            "t_ms": t_ms, "read": "valid", "page": cur, "page_source": v.get("page_source"),
            "cards": len(ids), "new_vs_before": new_n, "loading": loading, "fp": fp,
        })
        if page_ok and len(ids) > 0 and not loading and grid_ok:
            return _result(True, "page_and_grid_ready")
        stats["same_page_reads"] += 1
        if len(ids) == 0 and t_ms > 8000:
            # Valid read showing an empty grid (not a refused read): nudge lazy load.
            client.run(
                [
                    "evaluate",
                    "--session",
                    session_id,
                    "(() => { window.scrollBy(0, Math.floor(innerHeight*0.8)); return true; })()",
                ],
                timeout=30,
            )
        client.run(["wait-ms", str(poll_ms)], timeout=15)

    # Unconfirmed when no valid read at all, or the final read was refused
    # (an earlier same-page read no longer describes the current page).
    if stats["valid_reads"] == 0 or last_kind == "refused":
        return _result(False, PAGE_TURN_UNCONFIRMED)
    return _result(False, "timeout_waiting_page_or_grid")


# BSK "observation moved, synchronize first" refusals (shared with p5_bsk_detail).
# Protocol 1.8: reason=observation_changed. Protocol 1.9 (extension 0.5.x):
# code=permission_denied + reason=cooperation_sync_required. Rate-limit / login /
# disconnect / other errors never match.
SYNC_REQUIRED_REASONS = ("observation_changed", "cooperation_sync_required")


def is_sync_required_error(err: Any) -> bool:
    if not err:
        return False
    blob = err if isinstance(err, str) else json.dumps(err, ensure_ascii=False, default=str)
    return any(r in blob for r in SYNC_REQUIRED_REASONS)


def _bsk_error_payload(res: dict[str, Any] | None) -> dict[str, Any] | None:
    """Error dict of a failed evaluate/action result (None when it succeeded)."""
    if not isinstance(res, dict) or res.get("ok"):
        return None
    raw = res.get("raw") if isinstance(res.get("raw"), dict) else {}
    for cand in (res.get("value"), raw.get("data"), res.get("data")):
        if isinstance(cand, dict) and (cand.get("code") or cand.get("message") or cand.get("reason")):
            return cand
    return {"code": None, "message": "bsk_call_failed", "detail": sanitize(res)}


def fast_error_evidence(res: dict[str, Any], *, phase: str, scroll_pass: int) -> dict[str, Any]:
    """v4.2.3-p5: full evidence of a failed fast-scan scroll command (page 3 of the 20261206 A/B lost its error code):
    BSK code / reason / message / effect state, the command phase, the observed change and the receipt it used."""
    err = _bsk_error_payload(res) or {}
    data = err.get("data") if isinstance(err.get("data"), dict) else {}
    oc = data.get("observed_change") if isinstance(data.get("observed_change"), dict) else {}
    ocs = data.get("observed_changes") if isinstance(data.get("observed_changes"), dict) else {}
    return {"phase": phase, "scroll_pass": scroll_pass, "code": err.get("code"), "reason": err.get("reason") or data.get("reason"),
            "message": str(err.get("message") or "")[:200], "effect_state": _effect_state(err),
            "sync_required": is_sync_required_error(err),
            "observed_change": {k: oc.get(k) for k in ("scope", "part", "role", "field", "change", "phase")} if oc else None,
            "observed_change_name": str(oc.get("name") or "")[:120] or None,
            "observed_changes": {k: ocs.get(k) for k in ("added", "changed", "removed")} if ocs else None,
            "observed_examples": [str(x.get("after") or x.get("name") or "")[:60] for x in (ocs.get("examples") or [])[:3]] if ocs else None,
            "receipt": {"context_id": bool(res.get("context_id")), "observation_id": bool(res.get("observation_id")),
                        "sync_ok": (res.get("sync") or {}).get("ok") if isinstance(res.get("sync"), dict) else None}}


def _effect_state(err: dict[str, Any] | None) -> str | None:
    if not isinstance(err, dict):
        return None
    data = err.get("data") if isinstance(err.get("data"), dict) else {}
    return data.get("effect_state") or err.get("effect_state")


def _page_state(client: BskClient, session_id: str) -> dict[str, Any]:
    snap = eval_json(client, session_id, EXTRACT_STATE_JS)
    v = snap.get("value") if snap.get("ok") and isinstance(snap.get("value"), dict) else {}
    return {
        "ok": bool(v),
        "page": v.get("current_page_hint"),
        "ids": [str(x) for x in (v.get("unique_ids") or [])],
        "visibility": (v.get("card_stats") or {}).get("document_visibility"),
        "error": None if v else _bsk_error_payload(snap),
    }


_JS_CLICK_FALLBACK = r"""(() => {
  const el = document.querySelector('[data-pr-next="1"]');
  if (!el) return { ok: false, reason: 'marker_gone' };
  el.scrollIntoView({ block: 'center' });
  el.click();
  return { ok: true, path: 'js_click_fallback' };
})()"""


def click_next_page(
    client: BskClient,
    session_id: str,
    *,
    from_page: int | None = None,
    before_ids: list[str] | None = None,
    skip_pager_scroll: bool = False,
    mark_js: str | None = None,
) -> dict[str, Any]:
    """Scroll, re-locate unique enabled next, native bsk click (P5-G verified).

    v4.2.3-p5 (O2, fast scan only): ``skip_pager_scroll`` — the caller's page scan has just ended with a valid read at
    the page bottom, so the separate SCROLL_TO_NEXT + 400 ms wait is skipped: the mark script itself scrolls the chosen
    control into view (block center) and the strict BSK ``scroll-to`` before the click is unchanged. ``mark_js`` =
    MARK_NEXT_FAST_JS refuses a hidden tab before marking. Every action still carries its own fresh strict context;
    defaults are the unchanged p4 behaviour.

    Recovery is bounded to ONE settled resync per turn:
    - mark/scroll refused with a sync-required error -> resync, then redo scroll +
      mark with the fresh context/observation (fresh element marker);
    - no_unique_enabled_next only when the mark script actually ran and found no
      unique enabled button;
    - a failed native click is re-attempted once only when the page is verified to
      still be on from_page with the same IDs AND BSK reported effect_state=none;
      if the page already moved, the click counts as effective (no double click);
      otherwise click_outcome_uncertain (no further click).
    Other errors (rate limit / login / disconnect) are reported, never retried.
    """
    stages: list[dict[str, Any]] = []
    state = {"resync_used": False}
    mark_script = mark_js or MARK_NEXT_JS

    def _scroll_and_mark() -> dict[str, Any]:
        if skip_pager_scroll:
            stages.append({"stage": "scroll_to_next", "skipped": "page_scan_ended_at_bottom_mark_scrolls_control"})
        else:
            sc = eval_json(client, session_id, SCROLL_TO_NEXT_JS)
            stages.append({"stage": "scroll_to_next", "ok": bool(sc.get("ok")), "error": sanitize(_bsk_error_payload(sc))})
            client.run(["wait-ms", "400"], timeout=10)
        mk = eval_json(client, session_id, mark_script)
        stages.append({"stage": "mark_next", "ok": bool(mk.get("ok")), "error": sanitize(_bsk_error_payload(mk))})
        return mk

    def _remark_with(sync: dict[str, Any]) -> dict[str, Any]:
        # Re-locate with the resync's fresh context + observation receipt; the mark
        # script re-marks the element and scrolls it into view (fresh reference).
        mk = eval_json(client, session_id, mark_script,
                       context_id=sync.get("context_id"), observation_id=sync.get("observation_id"))
        stages.append({"stage": "mark_next_after_resync", "ok": bool(mk.get("ok")),
                       "context_id": sync.get("context_id"), "error": sanitize(_bsk_error_payload(mk))})
        return mk

    def _resync() -> dict[str, Any]:
        state["resync_used"] = True
        s = cooperate_sync(client, session_id, settle=True)
        stages.append({"stage": "resync_settle", "ok": bool(s.get("ok")), "context_id": s.get("context_id")})
        return s

    def _mark_result(mark: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        err = _bsk_error_payload(mark)
        if err:
            return None, {
                "ok": False,
                "reason": "mark_sync_refused_after_resync" if is_sync_required_error(err) else "mark_eval_error",
                "failed_stage": "mark_next",
                "error": sanitize(err),
            }
        mv = mark.get("value") if isinstance(mark.get("value"), dict) else {}
        if not mv.get("ok") and mv.get("reason") == "tab_hidden":
            # MARK_NEXT_FAST_JS: hidden tab seen at the moment of marking — nothing marked, nothing clicked.
            return None, {"ok": False, "reason": "tab_hidden", "failed_stage": "mark_next", "mark": sanitize(mark)}
        if not mv.get("ok"):
            # Observation executed and found no unique enabled next button.
            return None, {"ok": False, "reason": "no_unique_enabled_next", "failed_stage": "mark_next", "mark": sanitize(mark)}
        return mv, None

    def _done(out: dict[str, Any]) -> dict[str, Any]:
        out["stages"] = stages
        out["resync_triggered"] = state["resync_used"]
        return out

    mark = _scroll_and_mark()
    first_err = _bsk_error_payload(mark)
    if first_err and is_sync_required_error(first_err):
        s = _resync()
        if not s.get("ok"):
            return _done({"ok": False, "reason": "resync_failed", "failed_stage": "resync_settle",
                          "error": sanitize(s.get("raw")), "first_error": sanitize(first_err)})
        mark = _remark_with(s)
    mv, fail = _mark_result(mark)
    if fail:
        if first_err and state["resync_used"]:
            fail["first_error"] = sanitize(first_err)
        return _done(fail)

    sel = str(mv.get("selector") or '[data-pr-next="1"]')
    base = {"className": mv.get("className"), "selector": sel, "candidate_count": mv.get("candidate_count")}
    run_page_action(client, session_id, ["scroll-to", "--session", session_id, "--selector", sel], timeout=30)
    native = run_page_action(client, session_id, ["click", "--session", session_id, "--selector", sel], timeout=45)
    n_err = _bsk_error_payload(native)
    stages.append({"stage": "click_native", "ok": bool(native.get("ok")), "error": sanitize(n_err)})
    if native.get("ok"):
        return _done({"ok": True, "path": "bsk_click_selector", **base})

    # Native click failed: verify page + ID set before any further click.
    effect = _effect_state(n_err)
    still_here = False
    if from_page is not None and before_ids is not None:
        st = _page_state(client, session_id)
        stages.append({"stage": "verify_after_click_error", "page": st.get("page"),
                       "ids": len(st.get("ids") or []), "effect_state": effect, "state_ok": st.get("ok")})
        if st.get("ok"):
            moved = (isinstance(st.get("page"), int) and st["page"] != from_page) or (
                bool(st.get("ids")) and set(st["ids"]) != set(before_ids)
            )
            if moved:
                return _done({"ok": True, "path": "native_effective_despite_error",
                              "native_error": sanitize(n_err), **base})
            still_here = st.get("page") == from_page and set(st.get("ids") or []) == set(before_ids)
    if not (still_here and effect == "none"):
        return _done({"ok": False, "reason": "click_outcome_uncertain", "failed_stage": "click_native",
                      "effect_state": effect, "native_error": sanitize(n_err), **base})

    # Verified: still on from_page and the first click had no effect -> one more attempt.
    if is_sync_required_error(n_err) and not state["resync_used"]:
        s = _resync()
        if not s.get("ok"):
            return _done({"ok": False, "reason": "resync_failed", "failed_stage": "resync_settle",
                          "error": sanitize(s.get("raw")), **base})
        mv2, fail2 = _mark_result(_remark_with(s))
        if fail2:
            return _done({**fail2, **base})
        sel = str(mv2.get("selector") or sel)
        again = run_page_action(client, session_id, ["click", "--session", session_id, "--selector", sel], timeout=45)
        stages.append({"stage": "click_native_after_resync", "ok": bool(again.get("ok")),
                       "error": sanitize(_bsk_error_payload(again))})
        if again.get("ok"):
            return _done({"ok": True, "path": "bsk_click_selector_after_resync", **base})
        return _done({"ok": False, "reason": "click_failed_after_resync", "failed_stage": "click_native_after_resync",
                      "error": sanitize(_bsk_error_payload(again)), **base})

    # Existing single DOM-click fallback (only after verified no effect).
    fb = eval_json(client, session_id, _JS_CLICK_FALLBACK)
    fv = fb.get("value") if isinstance(fb.get("value"), dict) else {}
    ok_fb = bool(fb.get("ok") and fv.get("ok"))
    stages.append({"stage": "click_js_fallback", "ok": ok_fb, "error": sanitize(_bsk_error_payload(fb))})
    out = {"ok": ok_fb, "path": fv.get("path") or "js_click_fallback", "native_error": sanitize(n_err), **base}
    if not ok_fb:
        out.update({"reason": "click_js_fallback_failed", "failed_stage": "click_js_fallback"})
    return _done(out)


def turn_to_next_page(
    client: BskClient,
    session_id: str,
    *,
    from_page: int,
    before_ids: list[str],
    timeout_s: int = 28,
    prior_state: dict[str, Any] | None = None,
    skip_pager_scroll: bool = False,
    fast: bool = False,
) -> dict[str, Any]:
    """Click 「下一页」 and confirm page label + grid change.

    v4.2.3-p5 (O2, ``fast`` only): ``prior_state`` is the caller's latest valid state read of this same page (its page
    tail read, or the resume walk's read just before). Its DATA replaces the separate pre-turn read; no receipt of it
    is reused — every later action syncs afresh. The visibility safety check moves into MARK_NEXT_FAST_JS, which runs
    immediately before the click. p4 (defaults): unchanged.
    """
    if fast and isinstance(prior_state, dict) and prior_state:
        bv = prior_state
        pre_source = "prior_state_read"
    else:
        before = eval_json(client, session_id, EXTRACT_STATE_JS)
        bv = before.get("value") if isinstance(before.get("value"), dict) else {}
        pre_source = "pre_turn_read"
    hint = bv.get("current_page_hint")
    if isinstance(hint, int) and hint != from_page:
        # Soft: trust observed hint if we are locating; still require advance
        pass
    ids = before_ids or [str(x) for x in (bv.get("unique_ids") or [])]
    pre_turn = {
        "document_visibility": (bv.get("card_stats") or {}).get("document_visibility"),
        "has_focus": (bv.get("card_stats") or {}).get("has_focus"),
        "current_page_hint": hint,
        "next_control": sanitize(bv.get("next_control")),
        "cards": len(ids),
    }
    if fast:
        pre_turn["source"] = pre_source
    if pre_turn["document_visibility"] == "hidden":
        # Hidden Agent Window: lazy load / page turn are unreliable. Do not click; pause.
        return {
            "ok": False,
            "reason": TAB_HIDDEN,
            "reason_zh": "标签页处于隐藏状态（document.visibilityState=hidden），未点击下一页",
            "page_after": None,
            "ids_changed": None,
            "pre_turn": pre_turn,
        }
    click = click_next_page(client, session_id, from_page=from_page, before_ids=ids,
                            skip_pager_scroll=bool(fast and skip_pager_scroll),
                            mark_js=MARK_NEXT_FAST_JS if fast else None)
    if not click.get("ok") and click.get("reason") == "tab_hidden":
        return {
            "ok": False,
            "reason": TAB_HIDDEN,
            "reason_zh": "标签页处于隐藏状态（点击前标记下一页时检测到），未点击下一页",
            "page_after": None,
            "ids_changed": None,
            "pre_turn": pre_turn,
            "click": click,
        }
    if not click.get("ok"):
        return {
            "ok": False,
            "reason": "click_failed",
            "click_failure_reason": click.get("reason"),
            "failed_stage": click.get("failed_stage"),
            "resync_triggered": click.get("resync_triggered"),
            "pre_turn": pre_turn,
            "click": click,
        }
    expect = from_page + 1
    wait = wait_grid_and_page(
        client,
        session_id,
        before_ids=ids,
        before_page=from_page,
        expect_page=expect,
        timeout_s=timeout_s,
    )
    if wait.get("reason") == "SEARCH_RESTRICTED":
        lv = wait.get("value") if isinstance(wait.get("value"), dict) else {}
        return {
            "ok": False,
            "reason": "SEARCH_RESTRICTED",
            "reason_zh": f"翻页后进入京东访问限制/风控页：{risk_tip_from_state(lv)}",
            "page_after": None,
            "ids_changed": None,
            "pre_turn": pre_turn,
            "click": click,
            "wait": sanitize(wait),
        }
    if wait.get("reason") == PAGE_TURN_UNCONFIRMED:
        # Click succeeded but no valid page state confirmed the turn: never count
        # it as advanced or as the original page.
        post_wait = None
        reason, reason_zh = PAGE_TURN_UNCONFIRMED, "翻页未确认：页面状态读取被拒绝"
        if int((wait.get("read_stats") or {}).get("reads") or 0) == 0:
            # wait-for-element used the whole timeout before any read: one read-only
            # sample says what was actually on screen (not a refused read).
            pw = eval_json(client, session_id, EXTRACT_STATE_JS)
            pv = pw.get("value") if isinstance(pw.get("value"), dict) else {}
            post_wait = {
                "read_ok": bool(pv),
                "document_visibility": (pv.get("card_stats") or {}).get("document_visibility"),
                "has_focus": (pv.get("card_stats") or {}).get("has_focus"),
                "current_page_hint": pv.get("current_page_hint"),
                "data_sku_count": pv.get("data_sku_count"),
                "visible_cards": (pv.get("card_stats") or {}).get("visible_now"),
                "restriction_tip": risk_tip_from_state(pv),
                "host": pv.get("host"),
            }
            if post_wait["restriction_tip"]:
                reason, reason_zh = "SEARCH_RESTRICTED", f"翻页后进入京东访问限制/风控页：{post_wait['restriction_tip']}"
            elif post_wait["document_visibility"] == "hidden":
                reason, reason_zh = TAB_HIDDEN, "翻页后标签页处于隐藏状态，未见可见商品卡片"
            else:
                reason_zh = "翻页未确认：点击后等待超时内未出现可见商品卡片（0 次状态读取）"
        return {
            "ok": False,
            "reason": reason,
            "reason_zh": reason_zh,
            "post_wait_state": post_wait,
            "page_after": None,
            "ids_changed": None,
            "read_stats": wait.get("read_stats"),
            "last_read_error": wait.get("last_read_error"),
            "resync_triggered": click.get("resync_triggered"),
            "pre_turn": pre_turn,
            "click": click,
            "wait": sanitize(wait),
        }
    v = wait.get("value") if isinstance(wait.get("value"), dict) else {}
    after_hint = v.get("current_page_hint")
    after_ids = [str(x) for x in (v.get("unique_ids") or [])]
    page_advanced = isinstance(after_hint, int) and after_hint == expect
    new_n = len(set(after_ids) - set(ids))
    grid_updated = len(after_ids) > 0 and (
        new_n > 0 or id_fingerprint(after_ids) != id_fingerprint(ids)
    )
    if page_advanced and not grid_updated:
        return {
            "ok": False,
            "reason": "page_label_ok_grid_stale",
            "page_after": after_hint,
            "ids_changed": False,
            "click": click,
            "wait": sanitize(wait),
        }
    if not page_advanced:
        return {
            "ok": False,
            "reason": "page_not_advanced",
            "page_after": after_hint,
            "ids_changed": grid_updated,
            "read_stats": wait.get("read_stats"),
            "pre_turn": pre_turn,
            "click": click,
            "wait": sanitize(wait),
        }
    if v.get("restriction_tip"):
        return {
            "ok": False,
            "reason": "SEARCH_RESTRICTED",
            "page_after": after_hint,
            "restriction_tip": v.get("restriction_tip"),
            "click": click,
            "wait": sanitize(wait),
        }
    return {
        "ok": True,
        "page_after": after_hint,
        "ids_changed": True,
        "new_count": new_n,
        "resync_triggered": click.get("resync_triggered"),
        "pre_turn": pre_turn,
        "click": click,
        "wait_reason": wait.get("reason"),
        "after_ids_sample": after_ids[:10],
    }


# Trimmed copy of the real protocol-1.9 refusal (batch 20261116T023222Z_batch_f43aa3,
# B913AC page_turn_001.json, mark_next stage).
_P19_REFUSAL = {
    "code": "permission_denied",
    "message": "The action's observed content changed; synchronize and replan",
    "exit_code": 1,
    "data": {
        "effect_state": "none",
        "observed_change": {"change": "added", "part": "region", "phase": "decision"},
        "reason": "cooperation_sync_required",
    },
}


class _ScriptedBsk:
    """Offline fake BSK: per-expression scripted evaluate results (no browser)."""

    def __init__(self, *, mark: list[Any], click: list[Any], states: list[dict[str, Any]] | None = None,
                 state_default: dict[str, Any] | None = None):
        self.exe = Path("fake-bsk")
        self.calls: list[list[str]] = []
        self._mark = list(mark)
        self._click = list(click)
        self._states = list(states or [])
        self._state_default = state_default or {"current_page_hint": 1, "unique_ids": ["a", "b"]}
        self._ctx = 0

    def _next(self, q: list[Any], default: Any) -> Any:
        return q.pop(0) if q else default

    def run(self, args: list[str], *, timeout: int = 120) -> dict[str, Any]:
        self.calls.append(list(args))
        if args[:2] == ["cooperate", "sync"]:
            self._ctx += 1
            return {"ok": True, "data": {"context_id": f"CTX{self._ctx}", "observation_id": f"OBS{self._ctx}"}}
        if args and args[0] == "evaluate":
            expr = args[3] if len(args) > 3 else ""
            if expr == MARK_NEXT_JS:
                r = self._next(self._mark, {"ok": True, "selector": '[data-pr-next="1"]', "className": "n", "candidate_count": 1})
                if isinstance(r, dict) and r.get("code"):
                    return {"ok": False, "exit_code": 1, "data": r}
                return {"ok": True, "data": {"value": r}}
            if expr == EXTRACT_STATE_JS:
                st = self._next(self._states, self._state_default)
                if isinstance(st, dict) and st.get("code"):
                    return {"ok": False, "exit_code": 1, "data": st}
                return {"ok": True, "data": {"value": st}}
            if "js_click_fallback" in expr:
                return {"ok": True, "data": {"value": {"ok": True, "path": "js_click_fallback"}}}
            return {"ok": True, "data": {"value": {"ok": True}}}
        if args[:1] == ["wait-ms"]:
            time.sleep(0.05)  # keep offline wait loops bounded
            return {"ok": True, "data": {}}
        if args and args[0] == "click":
            r = self._next(self._click, None)
            if isinstance(r, dict) and r.get("code"):
                return {"ok": False, "exit_code": 1, "data": r}
            return {"ok": True, "data": {}}
        return {"ok": True, "data": {}}

    def count(self, pred) -> int:
        return sum(1 for c in self.calls if pred(c))


class _VisScriptedBsk:
    """Synthetic BSK client: EXTRACT_STATE_JS returns scripted snapshots in order (last repeats)."""

    def __init__(self, snapshots: list[dict[str, Any]]):
        self.snapshots = snapshots
        self.i = 0
        self.calls: list[list[str]] = []

    def run(self, args: list[str], *, timeout: int = 120) -> dict[str, Any]:
        self.calls.append(list(args))
        if args[:2] == ["cooperate", "sync"]:
            return {"ok": True, "data": {"context_id": "C", "observation_id": "O"}}
        if args and args[0] == "evaluate":
            if "card_stats" in args[3]:
                snap = self.snapshots[min(self.i, len(self.snapshots) - 1)]
                self.i += 1
                return {"ok": True, "data": {"value": snap}}
            return {"ok": True, "data": {"value": {"ok": True}}}
        return {"ok": True, "data": {}}


def _vis_snap(ids: list[str], y: float, vis: str = "visible", focus: bool = True, page: int = 1) -> dict[str, Any]:
    return {
        "cards": [{"jd_product_id": i, "product_id": i, "title": f"t{i}", "ad_marked": None, "card_price_status": "OK",
                   "card_price_main_text": "¥10", "card_shop_status": "OK", "card_shop_name": "s", "card_abs_y": 100 * n}
                  for n, i in enumerate(ids)],
        "duplicate_cards": [], "no_sku_tiles": [], "unique_ids": ids, "data_sku_count": len(ids),
        "card_stats": {"visible_now": len(ids), "animation_pending": 0, "document_visibility": vis, "has_focus": focus},
        "scroll_y": y, "scroll_max": 1000, "loading_hint": False, "pager_near_bottom": True,
        "next_control": {"visible": True, "disabled": False}, "pager_text": "1 2 下一页 共2页",
        "current_page_hint": page, "total_pages_hint": 2, "host": "search.jd.com", "url": "https://search.jd.com/Search",
    }


def run_occurrence_merge_offline_checks() -> list[str]:
    """Synthetic positive/negative cases for drift-aware slot merging."""
    fails: list[str] = []

    def o(pid: str, y: int, sp: int, kind: str = "first_in_snapshot", price: str | None = "OK") -> dict[str, Any]:
        return {"jd_product_id": pid, "card_abs_y": y, "scroll_pass": sp, "occurrence_kind": kind,
                "card_price_status": price, "card_price_main_text": "¥1" if price == "OK" else None, "title": "t"}

    # (1) uniform +44px drift (B913AC p1 pattern): 5 cards re-seen +44, 1 new → 6 slots
    acc: list[dict[str, Any]] = []
    merge_card_occurrences(acc, [o(c, 100 + 432 * i, 0) for i, c in enumerate("abcde")])
    merge_card_occurrences(acc, [o(c, 144 + 432 * i, 3) for i, c in enumerate("abcde")] + [o("f", 2300, 3)])
    if len(acc) != 6 or any(len(r.get("observations") or []) != 2 for r in acc if r["jd_product_id"] in "abcde"):
        fails.append(f"+44px drift must merge (got {len(acc)} slots)")
    # (2) genuine ad/organic repeat 864px apart survives drift
    acc = []
    merge_card_occurrences(acc, [o("a", 100, 0), o("b", 532, 0), o("c", 964, 0), o("r", 400, 0), o("r", 1264, 0, "repeat_in_snapshot")])
    merge_card_occurrences(acc, [o("a", 144, 3), o("b", 576, 3), o("c", 1008, 3), o("r", 444, 3), o("r", 1308, 3, "repeat_in_snapshot")])
    if sorted(r["card_abs_y"] for r in acc if r["jd_product_id"] == "r") != [400, 1264] or len(acc) != 5:
        fails.append(f"two real slots of one id must stay two ({[(r['jd_product_id'], r['card_abs_y']) for r in acc]})")
    # (3) one-row shift (432px) with an id holding two real slots one row apart → still 2 slots
    acc = []
    merge_card_occurrences(acc, [o("a", 100, 0), o("b", 532, 0), o("c", 964, 0), o("x", 1396, 0), o("x", 1828, 0, "repeat_in_snapshot")])
    merge_card_occurrences(acc, [o("a", 532, 3), o("b", 964, 3), o("c", 1396, 3), o("x", 1828, 3), o("x", 2260, 3, "repeat_in_snapshot")])
    xs = [r for r in acc if r["jd_product_id"] == "x"]
    if len(xs) != 2 or len(acc) != 5:
        fails.append(f"row-pitch shift must not merge/duplicate x slots ({[(r['jd_product_id'], r['card_abs_y']) for r in acc]})")
    # (4) too few anchors for a shift, but each id shown once per snapshot → same slot (count rule)
    acc = []
    merge_card_occurrences(acc, [o("a", 100, 0), o("b", 532, 0)])
    merge_card_occurrences(acc, [o("a", 400, 3), o("b", 832, 3)])
    if len(acc) != 2 or any(r["observations"][-1].get("matched_by") != "slot_count_reflow" for r in acc):
        fails.append(f"single-occurrence ids re-read elsewhere must stay one slot ({len(acc)})")
    # (5) non-uniform reflow (B915A p1 pass 8 pattern: 0/-456/-462/-916px) → no new slots
    acc = []
    merge_card_occurrences(acc, [o(c, 800 + 432 * i, 6) for i, c in enumerate("abcdef")])
    merge_card_occurrences(acc, [o("a", 800, 8), o("b", 1232 - 456, 8), o("c", 1664 - 462, 8), o("d", 2096 - 916, 8),
                                 o("e", 2528 - 916, 8), o("f", 2960 - 456, 8)])
    if len(acc) != 6:
        fails.append(f"non-uniform reflow must not create slots ({len(acc)})")
    # (7) two real slots of one id survive a reflow (count 2 in every snapshot → 2 slots)
    acc = []
    merge_card_occurrences(acc, [o("x", 400, 0), o("x", 1700, 0, "repeat_in_snapshot"), o("y", 900, 0)])
    merge_card_occurrences(acc, [o("x", 150, 8), o("x", 1100, 8, "repeat_in_snapshot"), o("y", 640, 8)])
    if sum(1 for r in acc if r["jd_product_id"] == "x") != 2 or len(acc) != 3:
        fails.append(f"two real slots must stay two after reflow ({[(r['jd_product_id'], r['card_abs_y']) for r in acc]})")
    # (8) negative: a genuinely new second slot of an id appearing later IS added
    acc = []
    merge_card_occurrences(acc, [o("x", 400, 0), o("a", 900, 0)])
    merge_card_occurrences(acc, [o("x", 400, 3), o("a", 900, 3), o("x", 2600, 3, "repeat_in_snapshot")])
    if sum(1 for r in acc if r["jd_product_id"] == "x") != 2:
        fails.append("a later extra slot of the same id must be kept")
    # (6) later pass fills a missing price on the drifted slot
    acc = []
    merge_card_occurrences(acc, [o("a", 100, 0, price="MAIN_NODE_MISSING"), o("b", 532, 0), o("c", 964, 0)])
    merge_card_occurrences(acc, [o("a", 144, 3), o("b", 576, 3), o("c", 1008, 3)])
    if len(acc) != 3 or next(r for r in acc if r["jd_product_id"] == "a")["card_price_status"] != "OK":
        fails.append("drifted re-read must fill a missing price into the same slot")
    return fails


def run_risk_detection_offline_checks() -> list[str]:
    """Synthetic: JD risk / verification pages must stop collection (20261119 cfe.m.jd.com)."""
    fails: list[str] = []
    risk = {"host": "cfe.m.jd.com", "url": "https://cfe.m.jd.com/privatedomain/risk_handler/03101900/"}
    if not risk_tip_from_state(risk) or not risk_tip_from_state({"restriction_tip": "验证一下，购物无忧"}):
        fails.append("risk URL / 验证一下 text must be detected")
    if risk_tip_from_state({"host": "search.jd.com", "url": "https://search.jd.com/Search"}) or risk_tip_from_state({}):
        fails.append("normal search page / empty state must not be a restriction")
    if not (risk_tip_from_state({"host": "www.jd.com", "url": "https://www.jd.com/"}) or "").startswith("NON_SEARCH_HOST"):
        fails.append("off-search host must be flagged")
    # mid-page redirect: 2 good reads then risk page → SEARCH_RESTRICTED, earlier cards kept as evidence
    snaps = [_vis_snap(["a", "b"], 0), _vis_snap(["a", "b", "c"], 500), {**_vis_snap([], 0), **risk}]
    r = collect_one_page_bsk(_VisScriptedBsk(snaps), "S", query="q", page_index=1, expected_page=1, log=lambda *_a, **_k: None)
    if r["load_status"] != "SEARCH_RESTRICTED" or r["rows"] or len(r.get("rows_before_restriction") or []) != 3:
        fails.append(f"mid-page risk redirect must stop, page uncounted, evidence kept: {r['load_status']}")
    # risk page after a page-turn click → wait reports SEARCH_RESTRICTED (not a generic timeout)
    w = wait_grid_and_page(_VisScriptedBsk([{**_vis_snap([], 0, page=2), **risk}]), "S",
                           before_ids=["a"], before_page=1, expect_page=2, timeout_s=5)
    if w.get("reason") != "SEARCH_RESTRICTED":
        fails.append(f"risk page after turn must be SEARCH_RESTRICTED: {w.get('reason')}")
    return fails


def run_page_integrity_offline_checks() -> list[str]:
    """Synthetic: stale cards after a page turn vs JD-returned repeats; page-hint-before-grid."""
    fails: list[str] = []
    q = dict(query="q", page_index=2, expected_page=2, log=lambda *_a, **_k: None)
    S = lambda ids, y=1000: _vis_snap(ids, y, page=2)  # noqa: E731
    empty = {**_vis_snap([], 0, page=2), "scroll_max": 0}
    # (1) normal page: nothing transient
    r = collect_one_page_bsk(_VisScriptedBsk([S(["n1", "n2"], 0), S(["n1", "n2", "n3"])]), "S", **q)
    if r["page_integrity"]["transient_count"] or len(r["rows"]) != 3:
        fails.append(f"normal page integrity wrong: {r['page_integrity']}")
    # (2) stale partial: old o1..o3 right after the turn, grid re-renders, final grid without them
    r = collect_one_page_bsk(_VisScriptedBsk([S(["o1", "o2", "o3", "n1"], 0), empty, S(["n1", "n2", "n3", "n4", "n5"])]), "S", **q)
    pi = r["page_integrity"]
    if pi["transient_ids"] != ["o1", "o2", "o3"] or {x["jd_product_id"] for x in r["rows"]} != {"n1", "n2", "n3", "n4", "n5"}:
        fails.append(f"stale cards must be transient, not page rows: {pi} rows={[x['jd_product_id'] for x in r['rows']]}")
    if sum(1 for o in r["card_occurrences"] if o.get("transient_not_in_final_grid")) != 3 or not pi["grid_rerendered_during_scroll"]:
        fails.append("transient occurrences must be kept and flagged")
    # (3) JD-returned repeats: early ids still in the final grid → kept as real results
    r = collect_one_page_bsk(_VisScriptedBsk([S(["o1", "o2", "n1"], 0), empty, S(["o1", "o2", "n1", "n2", "n3"])]), "S", **q)
    if r["page_integrity"]["transient_count"] or {"o1", "o2"} - {x["jd_product_id"] for x in r["rows"]}:
        fails.append(f"real repeats in final grid must be kept: {r['page_integrity']}")
    # (4) shrinking final grid (virtualization) → no transient judgement
    r = collect_one_page_bsk(_VisScriptedBsk([S(["a", "b", "c", "d"], 0), S(["c", "d", "e"])]), "S", **q)
    if r["page_integrity"]["transient_count"]:
        fails.append("shrunk final grid must not mark transient ids")
    # (5) page hint updates first, grid later → wait until ids change
    w = wait_grid_and_page(_VisScriptedBsk([_vis_snap(["p1a", "p1b"], 0, page=2), _vis_snap(["p2a", "p2b"], 0, page=2)]), "S",
                           before_ids=["p1a", "p1b"], before_page=1, expect_page=2, timeout_s=5)
    if not w.get("ok") or (w.get("read_stats") or {}).get("valid_reads") != 2:
        fails.append(f"hint-before-grid must wait for the grid: {w.get('reason')} {w.get('read_stats')}")
    # (6) grid never updates → not confirmed (bounded)
    w = wait_grid_and_page(_VisScriptedBsk([_vis_snap(["p1a", "p1b"], 0, page=1)]), "S",
                           before_ids=["p1a", "p1b"], before_page=1, expect_page=2, timeout_s=2)
    if w.get("ok"):
        fails.append("unchanged grid must never confirm a page turn")
    return fails


def run_visibility_offline_checks() -> list[str]:
    """Synthetic: hidden Agent Window must never yield a CONFIRMED page or a blind page turn."""
    fails: list[str] = []
    q = dict(query="q", page_index=1, expected_page=1, log=lambda *_a, **_k: None)
    # (1) visible (and unfocused) page → normal CONFIRMED
    c1 = _VisScriptedBsk([_vis_snap(["a", "b"], 0, focus=False), _vis_snap(["a", "b", "c"], 500, focus=False),
                       _vis_snap(["a", "b", "c"], 1000, focus=False)])
    r1 = collect_one_page_bsk(c1, "S", **q)
    if r1["page_load_coverage"] != "CONFIRMED" or len(r1["rows"]) != 3:
        fails.append(f"visible+unfocused page must confirm normally: {r1['page_load_coverage']} rows={len(r1['rows'])}")
    if r1["visibility_summary"]["unfocused_visible_reads"] == 0 or r1["visibility_summary"]["hidden_reads"] != 0:
        fails.append(f"hasFocus=false must be recorded but not treated as hidden: {r1['visibility_summary']}")
    # (2) hidden before collection → PAGE_TAB_HIDDEN, nothing counted, no further page actions
    c2 = _VisScriptedBsk([_vis_snap(["a", "b"], 0, vis="hidden")])
    r2 = collect_one_page_bsk(c2, "S", **q)
    if r2["load_status"] != PAGE_TAB_HIDDEN or r2["page_load_coverage"] == "CONFIRMED" or r2["rows"]:
        fails.append(f"hidden at start must stop unconfirmed with no rows: {r2['load_status']} {len(r2['rows'])}")
    if any(c and c[0] == "evaluate" and "no_enabled_next" in " ".join(c) for c in c2.calls):
        fails.append("hidden page must not run scroll-to-next")
    # (3) hidden mid-way → stop, earlier evidence kept
    c3 = _VisScriptedBsk([_vis_snap(["a", "b"], 0), _vis_snap(["a", "b", "c"], 500), _vis_snap(["a", "b", "c", "d"], 800, vis="hidden")])
    r3 = collect_one_page_bsk(c3, "S", **q)
    if r3["load_status"] != PAGE_TAB_HIDDEN or {r["jd_product_id"] for r in r3["rows"]} != {"a", "b", "c"}:
        fails.append(f"hidden mid-way must stop and keep pre-hidden evidence only: {r3['load_status']} {[r['jd_product_id'] for r in r3['rows']]}")
    if r3["visibility_summary"]["hidden_stop_at_pass"] != 2 or len(r3["card_occurrences"]) != 3:
        fails.append(f"hidden stop pass / occurrences wrong: {r3['visibility_summary']} {len(r3['card_occurrences'])}")
    # (4) page turn while hidden → TAB_HIDDEN, no click issued
    c4 = _VisScriptedBsk([_vis_snap(["a", "b"], 1000, vis="hidden")])
    n4 = turn_to_next_page(c4, "S", from_page=1, before_ids=["a", "b"])
    if n4.get("ok") or n4.get("reason") != TAB_HIDDEN or any(c and c[0] == "click" for c in c4.calls):
        fails.append(f"hidden page turn must not click: {n4.get('reason')}")
    return fails


def run_paging_recovery_offline_checks() -> list[str]:
    """Offline: sync-refusal recovery on next-page (no browser, no JD)."""
    fails: list[str] = []
    is_click = lambda c: bool(c) and c[0] == "click"  # noqa: E731
    is_sync = lambda c: c[:2] == ["cooperate", "sync"]  # noqa: E731
    is_settled_sync = lambda c: c[:2] == ["cooperate", "sync"] and "--settle" in c  # noqa: E731
    is_fallback = lambda c: bool(c) and c[0] == "evaluate" and "js_click_fallback" in " ".join(c)  # noqa: E731
    before = ["a", "b"]

    # 1) mark refused once -> one settled resync -> mark ok -> click ok
    fb = _ScriptedBsk(mark=[_P19_REFUSAL], click=[None])
    r = click_next_page(fb, "S", from_page=1, before_ids=before)
    if not (r.get("ok") and r.get("resync_triggered") and r.get("path") == "bsk_click_selector"):
        fails.append(f"paging: refusal then resync must click once: {r.get('reason')} {r.get('path')}")
    if fb.count(is_click) != 1 or fb.count(is_settled_sync) < 1:
        fails.append(f"paging: expected 1 click + settled resync, got clicks={fb.count(is_click)} settled={fb.count(is_settled_sync)}")
    if r.get("reason") == "no_unique_enabled_next":
        fails.append("paging: sync refusal must never be reported as no_unique_enabled_next")

    # 2) refusal persists after the single resync -> real stage/error, no click
    fb = _ScriptedBsk(mark=[_P19_REFUSAL, _P19_REFUSAL], click=[])
    r = click_next_page(fb, "S", from_page=1, before_ids=before)
    if r.get("ok") or r.get("reason") != "mark_sync_refused_after_resync" or r.get("failed_stage") != "mark_next":
        fails.append(f"paging: persistent refusal must report mark_sync_refused_after_resync: {r.get('reason')}")
    if fb.count(is_click) != 0 or fb.count(is_settled_sync) != 1:
        fails.append(f"paging: persistent refusal: clicks={fb.count(is_click)} settled_syncs={fb.count(is_settled_sync)} (want 0/1)")
    if not (r.get("error") or {}).get("code") == "permission_denied":
        fails.append("paging: persistent refusal must carry the BSK error")

    # 3) mark ran and found no button -> no_unique_enabled_next, no resync, no click
    fb = _ScriptedBsk(mark=[{"ok": False, "reason": "no_markable_next"}], click=[])
    r = click_next_page(fb, "S", from_page=1, before_ids=before)
    if r.get("reason") != "no_unique_enabled_next" or r.get("resync_triggered") or fb.count(is_click):
        fails.append(f"paging: genuine no-button must be no_unique_enabled_next without resync/click: {r.get('reason')}")

    # 4) native click errors but page already advanced -> effective, never click again
    fb = _ScriptedBsk(mark=[], click=[{"code": "timeout", "message": "click timed out"}],
                      states=[{"current_page_hint": 2, "unique_ids": ["c", "d"]}])
    r = click_next_page(fb, "S", from_page=1, before_ids=before)
    if not (r.get("ok") and r.get("path") == "native_effective_despite_error"):
        fails.append(f"paging: advanced page after click error must count as effective: {r.get('reason')} {r.get('path')}")
    if fb.count(is_click) != 1 or fb.count(is_fallback):
        fails.append("paging: effective click must not be repeated (no 2nd click / fallback)")

    # 5) click error, still on page, effect unknown -> uncertain, no further click
    fb = _ScriptedBsk(mark=[], click=[{"code": "timeout", "message": "click timed out"}],
                      states=[{"current_page_hint": 1, "unique_ids": ["a", "b"]}])
    r = click_next_page(fb, "S", from_page=1, before_ids=before)
    if r.get("ok") or r.get("reason") != "click_outcome_uncertain" or fb.count(is_click) != 1 or fb.count(is_fallback):
        fails.append(f"paging: uncertain click outcome must not re-click: {r.get('reason')}")

    # 6) click refused (effect_state=none), still on page -> one resync + one more click
    fb = _ScriptedBsk(mark=[], click=[_P19_REFUSAL, None],
                      states=[{"current_page_hint": 1, "unique_ids": ["a", "b"]}])
    r = click_next_page(fb, "S", from_page=1, before_ids=before)
    if not (r.get("ok") and r.get("path") == "bsk_click_selector_after_resync") or fb.count(is_click) != 2:
        fails.append(f"paging: verified no-effect click refusal must resync + click once more: {r.get('reason')} clicks={fb.count(is_click)}")

    # 7) rate limit / other error on mark -> reported, no resync, no click
    fb = _ScriptedBsk(mark=[{"code": "rate_limited", "message": "too many requests"}], click=[])
    r = click_next_page(fb, "S", from_page=1, before_ids=before)
    if r.get("reason") != "mark_eval_error" or r.get("resync_triggered") or fb.count(is_click) or fb.count(is_settled_sync):
        fails.append(f"paging: non-sync error must stop without retry: {r.get('reason')}")

    # 8) full turn: refusal -> recovery -> page 2 with new ids; diagnostics recorded
    fb = _ScriptedBsk(mark=[_P19_REFUSAL], click=[None], states=[
        {"current_page_hint": 1, "unique_ids": ["a", "b"], "card_stats": {"document_visibility": "visible"},
         "next_control": {"status": "FOUND"}},
        {"current_page_hint": 2, "unique_ids": ["c", "d", "e"], "loading_hint": False},
    ])
    nav = turn_to_next_page(fb, "S", from_page=1, before_ids=before, timeout_s=3)
    if not (nav.get("ok") and nav.get("page_after") == 2 and nav.get("new_count") == 3 and nav.get("resync_triggered")):
        fails.append(f"paging: full turn after recovery must reach page 2: {nav.get('reason')} {nav.get('page_after')}")
    if (nav.get("pre_turn") or {}).get("document_visibility") != "visible":
        fails.append("paging: pre-turn visibility must be recorded")
    if fb.count(is_click) != 1:
        fails.append("paging: full turn must click exactly once")

    # ---- post-click wait: refused state reads are NOT empty/original pages ----
    is_scroll_nudge = lambda c: bool(c) and c[0] == "evaluate" and "scrollBy(0, Math.floor(innerHeight*0.8))" in " ".join(c)  # noqa: E731
    pre = {"current_page_hint": 1, "unique_ids": ["a", "b"], "card_stats": {"document_visibility": "visible"}}
    # W1: every read after the click refused (replays B911A2W 20261116T035638Z_collect_0efe2f)
    fb = _ScriptedBsk(mark=[], click=[None], states=[pre], state_default=_P19_REFUSAL)
    nav = turn_to_next_page(fb, "S", from_page=1, before_ids=before, timeout_s=2)
    rs = nav.get("read_stats") or {}
    if nav.get("ok") or nav.get("reason") != PAGE_TURN_UNCONFIRMED or nav.get("page_after") is not None:
        fails.append(f"wait: always-refused must be PAGE_TURN_UNCONFIRMED: {nav.get('reason')}")
    if rs.get("valid_reads") != 0 or (rs.get("refused_reads") or 0) < 2 or rs.get("settled_resyncs", 99) > WAIT_MAX_SETTLED_RESYNCS:
        fails.append(f"wait: always-refused stats wrong: {rs}")
    if fb.count(is_click) != 1 or fb.count(is_scroll_nudge):
        fails.append("wait: refused reads must not trigger re-click or scroll nudges")
    if not (nav.get("last_read_error") or {}).get("code") == "permission_denied":
        fails.append("wait: original refusal must be kept")
    # W2: refused twice, then a valid page-2 read -> confirmed
    fb = _ScriptedBsk(mark=[], click=[None], states=[pre, _P19_REFUSAL, _P19_REFUSAL,
                      {"current_page_hint": 2, "unique_ids": ["c", "d"], "loading_hint": False}])
    nav = turn_to_next_page(fb, "S", from_page=1, before_ids=before, timeout_s=3)
    if not (nav.get("ok") and nav.get("page_after") == 2 and nav.get("new_count") == 2):
        fails.append(f"wait: refusal then valid page 2 must confirm: {nav.get('reason')} {nav.get('page_after')}")
    # W3: valid reads that stay on page 1 -> page_not_advanced (genuine)
    fb = _ScriptedBsk(mark=[], click=[None], states=[pre], state_default={"current_page_hint": 1, "unique_ids": ["a", "b"]})
    nav = turn_to_next_page(fb, "S", from_page=1, before_ids=before, timeout_s=1)
    rs = nav.get("read_stats") or {}
    if nav.get("reason") != "page_not_advanced" or rs.get("refused_reads") != 0 or not rs.get("valid_reads"):
        fails.append(f"wait: valid same-page reads must be page_not_advanced: {nav.get('reason')} {rs}")
    # W4: non-sync error during wait -> stop at once, no retry
    fb = _ScriptedBsk(mark=[], click=[None], states=[pre, {"code": "rate_limited", "message": "too many"}])
    nav = turn_to_next_page(fb, "S", from_page=1, before_ids=before, timeout_s=3)
    rs = nav.get("read_stats") or {}
    if nav.get("reason") != PAGE_TURN_UNCONFIRMED or rs.get("reads") != 1 or rs.get("settled_resyncs") != 0:
        fails.append(f"wait: non-sync error must stop without retry: {nav.get('reason')} {rs}")
    # W5: valid same-page read, then refused until timeout -> unconfirmed (not page_not_advanced)
    fb = _ScriptedBsk(mark=[], click=[None], states=[pre, {"current_page_hint": 1, "unique_ids": ["a", "b"]}],
                      state_default=_P19_REFUSAL)
    nav = turn_to_next_page(fb, "S", from_page=1, before_ids=before, timeout_s=1)
    if nav.get("reason") != PAGE_TURN_UNCONFIRMED:
        fails.append(f"wait: trailing refusals must stay unconfirmed: {nav.get('reason')}")
    return fails


PAGE_MAX_SCROLLS = 18
PAGE_SCROLL_PAUSE_MS = 750
PENDING_RECHECKS = 4
PENDING_RECHECK_WAIT_MS = 1500
PAGE_STABLE_ROUNDS = 3  # idle rounds alone are NOT enough without bottom+pager

VISIBILITY_DIAG_JS = r"""(() => {
  // Read-only: why are [data-sku] cards judged hidden? (no clicks, no style changes)
  const cs = (el) => getComputedStyle(el);
  const rect = (el) => { const r = el.getBoundingClientRect(); return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) }; };
  const why = (el) => {
    const st = cs(el); const r = el.getBoundingClientRect(); const out = [];
    if (r.width <= 0 || r.height <= 0) out.push('zero_size');
    if (st.display === 'none') out.push('display_none');
    if (st.visibility === 'hidden') out.push('visibility_hidden');
    if (Number(st.opacity || '1') <= 0.05) out.push('opacity_low');
    return out;
  };
  const cards = Array.from(document.querySelectorAll('[data-sku]')).filter(e => /^\d{5,}$/.test((e.getAttribute('data-sku') || '').trim()));
  const sample = cards.slice(0, 3).map(el => {
    const chain = []; let n = el; let d = 0;
    while (n && n !== document.documentElement && d < 10) {
      const st = cs(n);
      chain.push({ depth: d, tag: n.tagName, cls: String(n.className || '').slice(0, 60), rect: rect(n),
        display: st.display, visibility: st.visibility, opacity: st.opacity, overflow: st.overflow,
        content_visibility: st.contentVisibility || null, hidden_reasons: why(n) });
      n = n.parentElement; d += 1;
    }
    return { data_sku: el.getAttribute('data-sku'), self_reasons: why(el), chain };
  });
  const se = document.scrollingElement || document.documentElement;
  const box = document.querySelector('.plugin_goodsContainer, [class*="goodsContainer"], [class*="_goodsContainer"]');
  const bs = box ? cs(box) : null;
  return {
    visibility_state: document.visibilityState,
    document_hidden: document.hidden,
    has_focus: document.hasFocus(),
    inner: { w: window.innerWidth, h: window.innerHeight, dpr: window.devicePixelRatio },
    window_scroll: { y: window.scrollY, scroll_height: se.scrollHeight, client_height: se.clientHeight },
    goods_container: box ? { cls: String(box.className || '').slice(0, 80), scroll_top: box.scrollTop, scroll_height: box.scrollHeight,
      client_height: box.clientHeight, overflow_y: bs.overflowY, rect: rect(box) } : null,
    card_total: cards.length,
    card_hidden_reason_counts: cards.reduce((acc, el) => { why(el).forEach(k => { acc[k] = (acc[k] || 0) + 1; }); return acc; }, {}),
    sample,
  };
})()"""

# Separate from EXTRACT_STATE_JS so a normal pager page sends the same reads as p4.
# Run only when a snapshot already looks like a pager-less "1 / 1" page.
SINGLE_PAGE_OBSERVE_JS = r"""(() => {
  const visible = (el) => {
    const st = window.getComputedStyle(el);
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && r.width <= 320 && r.height <= 80
      && st.display !== 'none' && st.visibility !== 'hidden' && Number(st.opacity || '1') > 0.05;
  };
  const LOAD_MORE_RE = /^(加载更多|点击加载更多|查看更多商品|查看更多)$/;
  const chainOf = (el) => {
    const chain = [];
    let n = el;
    for (let i = 0; i < 4 && n; i++) {
      chain.push({
        tag: n.tagName,
        id: String(n.id || '').slice(0, 40),
        className: (typeof n.className === 'string' ? n.className : '').slice(0, 80),
      });
      n = n.parentElement;
    }
    return chain;
  };
  let load_more_control = null;
  let slash = null;
  const all = Array.from(document.querySelectorAll('a, button, span, div, li, em, i, b, strong'));
  for (const el of all) {
    const t = (el.innerText || '').replace(/\s+/g, ' ').trim();
    if (!slash && /^<?\s*1\s*\/\s*1\s*>?$/.test(t) && t.length <= 24) {
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) {
        slash = { text: t, tag: el.tagName, className: (typeof el.className === 'string' ? el.className : '').slice(0, 80), chain: chainOf(el) };
      }
    }
    if (!load_more_control && LOAD_MORE_RE.test(t) && visible(el)) {
      const r = el.getBoundingClientRect();
      load_more_control = { text: t, x: Math.round(r.left), y: Math.round(r.top), visible: true };
    }
  }
  return { load_more_control, slash_class: slash ? slash.className : null, slash };
})()"""

SCROLL_STEP_JS = r"""(() => {
  const box = document.querySelector(
    '.plugin_goodsContainer, [class*="goodsContainer"], [class*="_goodsContainer"]'
  );
  const step = Math.floor(window.innerHeight * 0.85);
  if (box) {
    const cs = getComputedStyle(box);
    if (box.scrollHeight > box.clientHeight + 20 && /(auto|scroll)/.test(cs.overflowY || '')) {
      box.scrollBy(0, step);
      return { host: 'goods_container', y: box.scrollTop, max: box.scrollHeight - box.clientHeight };
    }
  }
  window.scrollBy(0, step);
  const y = window.scrollY || document.documentElement.scrollTop || 0;
  const max = Math.max(0, (document.documentElement.scrollHeight || 0) - window.innerHeight);
  return { host: 'document', y, max };
})()"""

# v4.2.3-p5 fast scan (O1). Scroll so that the area just below the LAST currently rendered product card is inside
# the viewport (its bottom at 60 % of the viewport height). That is where JD's next lazy batch is triggered, so
# no trigger region is jumped over. Never scrolls up. No clicks, no style changes.
SCROLL_JUMP_JS = r"""(() => {
  const cards = Array.from(document.querySelectorAll('[data-sku]'))
    .filter(e => /^\d{5,}$/.test((e.getAttribute('data-sku') || '').trim()));
  let lastBottom = null;
  for (const el of cards) {
    const r = el.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) lastBottom = lastBottom === null ? r.bottom : Math.max(lastBottom, r.bottom);
  }
  const box = document.querySelector('.plugin_goodsContainer, [class*="goodsContainer"], [class*="_goodsContainer"]');
  if (box) {
    const cs = getComputedStyle(box);
    if (box.scrollHeight > box.clientHeight + 20 && /(auto|scroll)/.test(cs.overflowY || '')) {
      const br = box.getBoundingClientRect();
      const before = box.scrollTop;
      const target = lastBottom === null ? box.scrollHeight
        : box.scrollTop + (lastBottom - br.top) - box.clientHeight * 0.6;
      box.scrollTop = Math.max(before, target);
      return { host: 'goods_container', y: box.scrollTop, before, max: box.scrollHeight - box.clientHeight,
               cards: cards.length, last_card_bottom: lastBottom === null ? null : Math.round(lastBottom) };
    }
  }
  const before = window.scrollY || document.documentElement.scrollTop || 0;
  const target = lastBottom === null ? document.documentElement.scrollHeight
    : before + lastBottom - window.innerHeight * 0.6;
  window.scrollTo(0, Math.max(before, target));
  const y = window.scrollY || document.documentElement.scrollTop || 0;
  const max = Math.max(0, (document.documentElement.scrollHeight || 0) - window.innerHeight);
  return { host: 'document', y, before, max, cards: cards.length,
           last_card_bottom_abs: lastBottom === null ? null : Math.round(lastBottom + before) };
})()"""

# v4.2.3-p5 fast scan fallback: back to the top of the result list before the original p4 step-by-step walk.
SCROLL_TOP_JS = r"""(() => {
  const box = document.querySelector('.plugin_goodsContainer, [class*="goodsContainer"], [class*="_goodsContainer"]');
  if (box) {
    const cs = getComputedStyle(box);
    if (box.scrollHeight > box.clientHeight + 20 && /(auto|scroll)/.test(cs.overflowY || '')) {
      box.scrollTop = 0;
      return { host: 'goods_container', y: box.scrollTop };
    }
  }
  window.scrollTo(0, 0);
  return { host: 'document', y: window.scrollY || 0 };
})()"""


SCAN_P4 = "p4"
SCAN_FAST = "fast"
SCAN_PROFILES = (SCAN_P4, SCAN_FAST)
# v4.2.3-p5 fast scan (O1/O4). Bounds only; no JD layout (30/60 cards, row height, batch count) is assumed anywhere.
FAST_MAX_JUMPS = 6             # jumps to the end of the rendered grid before giving up → original p4 walk
FAST_JUMP_PAUSE_MS = 1000      # wait after each jump (p4 waits 750 ms after each 0.85-viewport step)
FAST_MIN_IDLE_MS = 3000        # deliberate waits with an unchanged grid, ending AT THE PAGE BOTTOM, before CONFIRMED
FAST_MAX_READS = 10            # strict state reads of one fast scan before giving up → original p4 walk
FAST_BOTTOM_STEPS = 6          # 0.85-viewport steps (p4's own step) from the grid end down to the page bottom
FAST_SETTLE_POLLS = 3          # O4: passive `read` polls of the [data-sku] count while it is still changing
FAST_SETTLE_POLL_MS = 500
FAST_SETTLE_MAX_NODES = 600
FAST_ROW_GAP_RATIO = 1.6       # a vertical gap > 1.6 × the median row gap = possible unrendered hole → p4 walk
FAST_ROW_CLUSTER_PX = 8
# A normal single result page that JD does not render a pager for. Confirmed only with positive
# slash-widget evidence (visible "1 / 1"), not because the pager was missing or the count was small.
PAGE_LOAD_CONFIRMED = "CONFIRMED"
PAGE_LOAD_SINGLE_PAGE_NO_PAGER = "CONFIRMED_SINGLE_PAGE_NO_PAGER"
CONFIRMED_PAGE_LOADS = frozenset({PAGE_LOAD_CONFIRMED, PAGE_LOAD_SINGLE_PAGE_NO_PAGER})
SINGLE_PAGE_MIN_BOTTOM_READS = 2


def page_load_is_confirmed(coverage: Any) -> bool:
    """True when this page's grid load is confirmed, including a pager-less single page."""
    return coverage in CONFIRMED_PAGE_LOADS


def grid_fingerprint(v: dict[str, Any]) -> str:
    """Product-ID set + raw slot count + repeat slots + no-id tiles of one read. Equal = the grid did not change."""
    ids = [str(x) for x in (v.get("unique_ids") or [])]
    return (f"{id_fingerprint(ids)}|{int(v.get('data_sku_count') or 0)}|{len(v.get('duplicate_cards') or [])}"
            f"|{len(v.get('no_sku_tiles') or [])}")


def fast_grid_checks(t: dict[str, Any], *, seen_ids: set[str], reference_slots: int | None) -> list[str]:
    """Reasons why the fast scan's last read T (at the page bottom, after the idle window) can NOT prove this page
    complete (empty list = proven). Read-only."""
    reasons: list[str] = []
    cards = list(t.get("cards") or [])
    dups = list(t.get("duplicate_cards") or [])
    if not cards:
        return ["no_cards_in_final_grid"]
    if t.get("loading_hint"):
        reasons.append("loading_at_tail")
    y, ymax = float(t.get("scroll_y") or 0), float(t.get("scroll_max") or 0)
    if not (ymax <= 0 or y >= ymax - 48):  # p4's own at_bottom rule
        reasons.append("tail_not_at_bottom")
    if not (t.get("next_control") or t.get("pager_text") or t.get("pager_near_bottom")):
        reasons.append("no_pager_evidence")
    # the pager must sit below every product card (nothing of the grid left under it)
    cand = [c for c in (t.get("next_candidates") or []) if isinstance(c, dict) and c.get("y") is not None]
    ys = [int(c["card_abs_y"]) for c in cards + dups if c.get("card_abs_y") is not None]
    if t.get("scroll_host") == "document" and cand and ys:
        pager_abs = int(cand[0]["y"]) + int(float(t.get("scroll_y") or 0))
        if pager_abs <= max(ys):
            reasons.append("cards_below_pager")
    else:
        reasons.append("pager_position_unmeasured")
    cs = t.get("card_stats") or {}
    if int(cs.get("animation_pending") or 0):
        reasons.append("animation_pending_cards")
    if int(cs.get("hidden_skipped") or 0):
        reasons.append("hidden_cards")
    incomplete = sum(1 for c in cards + dups
                     if c.get("card_price_status") != "OK" or not str(c.get("title") or "").strip())
    if incomplete:
        reasons.append(f"cards_with_missing_title_or_price:{incomplete}")
    rows: list[int] = []
    for y in sorted(set(ys)):
        if not rows or y - rows[-1] > FAST_ROW_CLUSTER_PX:
            rows.append(y)
    if len(rows) >= 3:
        gaps = sorted(b - a for a, b in zip(rows, rows[1:]))
        med = gaps[len(gaps) // 2]
        if med > 0 and gaps[-1] > FAST_ROW_GAP_RATIO * med:
            reasons.append(f"grid_gap:{gaps[-1]}>{FAST_ROW_GAP_RATIO}x{med}")
    final_ids = {str(x) for x in (t.get("unique_ids") or [])}
    if seen_ids - final_ids:
        reasons.append(f"ids_left_final_grid:{len(seen_ids - final_ids)}")
    if reference_slots and pager_from_state(t).get("status") == "FOUND" \
            and int(t.get("data_sku_count") or 0) < int(reference_slots):
        reasons.append(f"fewer_slots_than_reference:{t.get('data_sku_count')}<{reference_slots}")
    return reasons


def observe_single_page_tail(client: BskClient, session_id: str, v: dict[str, Any]) -> None:
    """Record load-more and the slash widget class. Only a pager-less 1/1 snapshot is read again.

    A page that already has a pager, or any other page hint, is left untouched, so its
    BrowserSkill command list stays the original one. A failed read leaves the key absent
    and the page stays unconfirmed.
    """
    if v.get("next_control") or v.get("next_candidates") or v.get("pager_text") or v.get("pager_near_bottom"):
        return
    if v.get("page_source") != "slash_widget" or v.get("current_page_hint") != 1 or v.get("total_pages_hint") != 1:
        return
    if "load_more_control" in v:
        return
    got = eval_json(client, session_id, SINGLE_PAGE_OBSERVE_JS)
    val = got.get("value") if got.get("ok") and isinstance(got.get("value"), dict) else None
    if val is None:
        return
    v["load_more_control"] = val.get("load_more_control")
    v["single_page_observe"] = {
        "load_more_control": val.get("load_more_control"),
        "slash_class": val.get("slash_class"),
        "slash": val.get("slash"),
    }
    cls = val.get("slash_class")
    if cls and isinstance(v.get("page_sources"), list):
        for src in v["page_sources"]:
            if isinstance(src, dict) and src.get("kind") == "slash_widget" and not src.get("className"):
                src["className"] = str(cls)[:80]


def _norm_search_text(value: str) -> str:
    return re.sub(r"\s+", "", value).casefold()


def single_page_no_pager_assessment(
    v: dict[str, Any],
    *,
    query: str,
    page_index: int,
    seen_ids: set[str],
    bottom_stable_reads: int,
    grid_cleared: bool,
    scroll_error_count: int,
    saw_pager: bool,
    saw_multipage_hint: bool,
    reference_slots: int | None,
) -> dict[str, Any]:
    """Whether this read can confirm a normal single search page that has no pager bar.

    Positive evidence required: a slash widget whose visible text is page 1 of 1 (JD's compact
    page indicator, recorded as page_source=slash_widget — not a default). Every other condition
    below is also required. Any one of them failing leaves the page unconfirmed.

    Not sufficient on its own: a small product count, a stable count, a missing pager, being at
    the bottom, a default total of 1, or simply not seeing a next button.
    """
    blockers: list[str] = []
    if page_index != 1:
        blockers.append("not_first_page")
    if saw_multipage_hint:
        blockers.append("multipage_hint_seen")
    if saw_pager:
        blockers.append("pager_seen_earlier")
    if grid_cleared:
        blockers.append("grid_rerendered")
    if scroll_error_count:
        blockers.append("scroll_errors")
    if bottom_stable_reads < SINGLE_PAGE_MIN_BOTTOM_READS:
        blockers.append("grid_not_stable")
    host = str(v.get("host") or "")
    url = str(v.get("url") or "")
    if host and "search.jd.com" not in host:
        blockers.append("non_search_host")
    if "psort=" in url.lower():
        blockers.append("non_default_sort")
    if v.get("restriction_tip"):
        blockers.append("restriction")
    identity = _search_identity(v, query)
    if not identity["ok"]:
        blockers.append(str(identity["reason"]))
    if v.get("page_source") != "slash_widget":
        blockers.append("page_source_not_slash_widget")
    if v.get("current_page_hint") != 1 or v.get("total_pages_hint") != 1:
        blockers.append("hint_not_1_of_1")
    sources = v.get("page_sources")
    slash_texts: list[str] = []
    if "page_sources" in v:
        slashes = [s for s in sources or [] if isinstance(s, dict) and s.get("kind") == "slash_widget"]
        if not slashes:
            blockers.append("slash_sources_missing")
        elif any(s.get("cur") != 1 or s.get("tot") != 1 for s in slashes):
            blockers.append("slash_widget_not_single_page")
        else:
            slash_texts = [str(s.get("text") or "") for s in slashes]
    if "load_more_control" not in v:
        blockers.append("load_more_not_observed")
    elif v.get("load_more_control"):
        blockers.append("load_more_present")
    if v.get("next_control") or v.get("next_candidates") or v.get("pager_text") or v.get("pager_near_bottom"):
        blockers.append("pager_evidence_present")
    final_ids = {str(x) for x in (v.get("unique_ids") or [])}
    if seen_ids != final_ids:
        blockers.append("id_set_not_settled")
    # Grid holes, missing card text, loading, hidden cards, and cards left out of the final grid.
    # The two pager-absence reasons are expected on this path and are not blockers.
    for reason in fast_grid_checks(v, seen_ids=seen_ids, reference_slots=reference_slots):
        if reason not in {"no_pager_evidence", "pager_position_unmeasured"}:
            blockers.append(reason)
    evidence = {
        "rule": "slash_widget_1_of_1_and_bottom_stable_grid",
        "page_source": v.get("page_source"),
        "current_page_hint": v.get("current_page_hint"),
        "total_pages_hint": v.get("total_pages_hint"),
        "slash_texts": slash_texts,
        "slash_class": (v.get("single_page_observe") or {}).get("slash_class"),
        "slash": (v.get("single_page_observe") or {}).get("slash"),
        "search_identity": identity.get("via"),
        "bottom_stable_reads": bottom_stable_reads,
        "product_ids": len(final_ids),
        "load_more_control": v.get("load_more_control"),
    }
    return {"ok": not blockers, "blockers": blockers, "evidence": evidence if not blockers else None}


def _search_identity(v: dict[str, Any], query: str) -> dict[str, Any]:
    """The search box or the search URL keyword must match this run's query. A null search box
    alone is not a match (JD's current box often does not expose #key); the URL keyword is."""
    from urllib.parse import parse_qs, unquote, urlparse

    wanted = _norm_search_text(query)
    if not wanted:
        return {"ok": False, "reason": "search_identity_unverified", "via": None}
    box = v.get("search_keyword_input")
    if box:
        got = _norm_search_text(str(box))
        if wanted not in got and got not in wanted:
            return {"ok": False, "reason": "search_box_mismatch", "via": None}
        return {"ok": True, "reason": None, "via": "search_box"}
    raw = ""
    try:
        raw = unquote((parse_qs(urlparse(str(v.get("url") or "")).query).get("keyword") or [""])[0])
    except (ValueError, TypeError):
        raw = ""
    if not raw:
        return {"ok": False, "reason": "search_identity_unverified", "via": None}
    got = _norm_search_text(raw)
    if wanted not in got and got not in wanted:
        return {"ok": False, "reason": "url_keyword_mismatch", "via": None}
    return {"ok": True, "reason": None, "via": "url_keyword"}


def collect_one_page_bsk(
    client: BskClient,
    session_id: str,
    *,
    query: str,
    page_index: int,
    expected_page: int | None = None,
    log: Any = print,
    scan_profile: str = SCAN_P4,
    reference_slots: int | None = None,
    fast_settle: bool = True,
) -> dict[str, Any]:
    """Scroll-while-collect all observed [data-sku] on the current result page.

    scan_profile "p4" (default): the original step-by-step walk (0.85 viewport per step, bottom + idle + pager).
    scan_profile "fast" (v4.2.3-p5, O1): jump to just below the last rendered card whenever the grid changed; once it
    did not, walk on to the page bottom in p4's own steps; CONFIRMED only when the full grid (ID set, slot count,
    repeats, no-id tiles) stayed identical for FAST_MIN_IDLE_MS of waiting ending with a read at the page bottom and
    fast_grid_checks finds nothing against that read (bottom + idle + pager, as p4). Any doubt → back to the top and
    the original p4 walk, whose result then decides (merged by product ID: nothing counted twice). Same strict reads,
    same stops.
    """
    if scan_profile not in SCAN_PROFILES:
        raise ValueError(f"scan_profile 仅支持 {SCAN_PROFILES}")
    fast = scan_profile == SCAN_FAST
    by_id: dict[str, dict[str, Any]] = {}
    card_occurrences: list[dict[str, Any]] = []  # every slot, incl. same-id repeats
    no_sku_tiles: list[dict[str, Any]] = []
    visibility_trace: list[dict[str, Any]] = []
    # Page-integrity evidence: which ids are in the FINAL rendered grid.
    scroll_meta: list[dict[str, Any]] = []
    scroll_errors: list[dict[str, Any]] = []
    wait_info: dict[str, Any] = {}
    st: dict[str, Any] = {
        "hidden_stop": None, "last_snapshot_ids": set(), "max_snapshot_ids": 0, "grid_cleared": False,
        "load_status": "IN_PROGRESS", "page_load_coverage": "UNCONFIRMED", "stop_reason_detail": "in_progress",
        "scrolls": 0, "v": {}, "state_read_stop": None, "saw_pager": False, "saw_multipage_hint": False,
        "single_page_evidence": None,
    }
    fast_meta: dict[str, Any] | None = {"profile": SCAN_FAST, "jumps": [], "bottom_steps": [], "idle_waits": [], "settle": [],
                                       "outcome": None} if fast else None

    client.run(
        [
            "wait-for-element",
            "--session",
            session_id,
            "--selector",
            "[data-sku]",
            "--state",
            "visible",
            "--timeout",
            "20s",
        ],
        timeout=35,
    )
    client.run(["wait-ms", "500"], timeout=10)
    # v4.2.3-p1: one passive dependency probe per page; every snapshot is a read_search_state() (one bounded
    # settled resync on an observation refusal). A refused read is never counted as an idle/empty read.
    dep_probe = probe_state_dependency(client, session_id)
    state_read_recoveries: list[dict[str, Any]] = []

    def read_pass(scroll_pass: Any, phase_seen: set[str] | None) -> tuple[str, Any]:
        """One strict state read + merge (identical to the p4 loop body before v4.2.3-p5).

        Returns ("ok", {v, added, added_phase}) | ("refused", None) | ("hidden", v) | ("return", page_result).
        ``added`` counts IDs new to this page; ``added_phase`` IDs new to ``phase_seen`` (the p4 fallback walk).
        """
        rs = read_search_state(client, session_id, query=query, dependency=dep_probe["selector"])
        if rs.get("recovery"):  # v4.2.3-p2: every bounded wait (count, ms, page state, outcome) is evidence
            state_read_recoveries.append({"scroll_pass": scroll_pass, **rs["recovery"]})
        if not rs["ok"] and rs["stop_reason"]:
            st["state_read_stop"] = {"scroll_pass": scroll_pass, "stop_reason": rs["stop_reason"],
                                     "error": rs.get("error"), "attempts": rs["attempts"], "recovery": rs.get("recovery")}
            st["load_status"] = "EXTRACTION_FAILED"
            st["page_load_coverage"] = "UNCONFIRMED_STATE_READ_REFUSED"
            st["stop_reason_detail"] = f"state_read_refused_at_scroll_pass_{scroll_pass}"
            st["v"] = {}
            return "refused", None
        if not rs["ok"] and rs.get("restriction_tip"):
            # verification / login-like layer: handed to the existing JD restriction pause below (never waited out)
            v = {"restriction_tip": rs["restriction_tip"]}
        else:
            v = rs["value"] if rs["ok"] and isinstance(rs.get("value"), dict) else {}
        st["v"] = v
        host = str(v.get("host") or "")
        url = str(v.get("url") or "")
        if "passport.jd.com" in host or "/login" in url.lower():
            return "return", {
                "page": page_index,
                "load_status": "SEARCH_RESTRICTED",
                "page_load_coverage": "FAILED_RESTRICTED",
                "restriction": {
                    "observed_tip": "LOGIN_REQUIRED:passport.jd.com",
                    "kind": "LOGIN_REQUIRED",
                },
                "rows": [],
                "scroll_meta": scroll_meta,
                "raw_card_peaks": 0,
                "pager": pager_from_state(v),
                "id_fingerprint": "",
                "collected_at_utc": utc_iso_now(),
                "url_safe": url.split("?")[0],
                **({"scan_profile": SCAN_FAST, "fast_scan": {**fast_meta, "outcome": "STOPPED_RESTRICTED"}} if fast else {}),
            }
        rtip = risk_tip_from_state(v)
        if rtip:
            # Keep what was read before the restriction (evidence, page NOT counted).
            return "return", {
                "page": page_index,
                "load_status": "SEARCH_RESTRICTED",
                "page_load_coverage": "FAILED_RESTRICTED",
                "restriction": {"observed_tip": rtip, "at_scroll_pass": scroll_pass},
                "state_read_recoveries": state_read_recoveries,
                "rows": [],
                "rows_before_restriction": sorted(by_id.values(), key=lambda r: int(r.get("position_on_page") or 0)),
                "card_occurrences_before_restriction": card_occurrences,
                "scroll_meta": scroll_meta,
                "raw_card_peaks": 0,
                "pager": pager_from_state(v),
                "id_fingerprint": "",
                "collected_at_utc": utc_iso_now(),
                "url_safe": url.split("?")[0],
                **({"scan_profile": SCAN_FAST, "fast_scan": {**fast_meta, "outcome": "STOPPED_RESTRICTED"}} if fast else {}),
            }
        vis_now = (v.get("card_stats") or {}).get("document_visibility")
        visibility_trace.append({"scroll_pass": scroll_pass, "visibility": vis_now,
                                 "has_focus": (v.get("card_stats") or {}).get("has_focus")})
        if vis_now == "hidden":
            # Hidden tab: lazy load may not run — this page cannot be confirmed. Keep the
            # evidence of earlier passes; do not merge this snapshot; stop the page.
            st["hidden_stop"] = scroll_pass
            st["load_status"] = PAGE_TAB_HIDDEN
            st["page_load_coverage"] = "UNCONFIRMED_TAB_HIDDEN"
            st["stop_reason_detail"] = f"tab_hidden_at_scroll_pass_{scroll_pass}"
            return "hidden", v
        if expected_page is not None and isinstance(v.get("current_page_hint"), int):
            if v["current_page_hint"] != expected_page and scroll_pass == 0:
                wait_info["page_hint_mismatch"] = {
                    "expected": expected_page,
                    "observed": v["current_page_hint"],
                    "source": v.get("page_source"),
                }
        if v.get("next_control") or v.get("next_candidates") or v.get("pager_text") or v.get("pager_near_bottom"):
            st["saw_pager"] = True
        tot_hint = v.get("total_pages_hint")
        if isinstance(tot_hint, int) and tot_hint > 1:
            st["saw_multipage_hint"] = True
        cards = list(v.get("cards") or [])
        snap_ids = {str(c.get("jd_product_id") or c.get("product_id") or "") for c in cards} - {""}
        if snap_ids:
            if not st["last_snapshot_ids"] and st["max_snapshot_ids"]:
                st["grid_cleared"] = True  # an empty read between non-empty reads: the grid re-rendered
            st["last_snapshot_ids"] = snap_ids
            st["max_snapshot_ids"] = max(st["max_snapshot_ids"], len(snap_ids))
        elif st["max_snapshot_ids"]:
            st["last_snapshot_ids"] = set()
        source_url = str(v.get("url") or "")
        rows = cards_to_rows(
            cards, query=query, page_index=page_index, source_url=source_url
        )
        merge_card_occurrences(
            card_occurrences,
            card_occurrence_rows(v, query=query, page_index=page_index, scroll_pass=scroll_pass),
        )
        merge_no_sku_tiles(no_sku_tiles, v.get("no_sku_tiles") or [])
        added = 0
        added_phase = 0
        for rec in rows:
            pid = str(rec.get("product_id") or "")
            if not pid:
                continue
            if phase_seen is not None and pid not in phase_seen:
                phase_seen.add(pid)
                added_phase += 1
            if pid in by_id:
                prev = by_id[pid]
                sources = prev.setdefault("scroll_passes_seen", [])
                if scroll_pass not in sources:
                    sources.append(scroll_pass)
                if not (prev.get("title") or "").strip() and (rec.get("title") or "").strip():
                    prev["title"] = rec["title"]
                    prev["title_source"] = rec.get("title_source")
                if prev.get("card_price_status") != "OK" and rec.get("card_price_status") == "OK":
                    for k in CARD_PRICE_FIELDS:
                        if k != "card_abs_y":
                            prev[k] = rec.get(k)
                continue
            item = dict(rec)
            item["position_on_page"] = len(by_id) + 1
            item["scroll_pass_first"] = scroll_pass
            item["scroll_passes_seen"] = [scroll_pass]
            by_id[pid] = item
            added += 1
        return "ok", {"v": v, "added": added, "added_phase": added_phase}

    def meta_row(scroll_pass: Any, v: dict[str, Any], added: int, phase: str | None) -> dict[str, Any]:
        scroll_y = float(v.get("scroll_y") or 0)
        scroll_max = float(v.get("scroll_max") or 0)
        card_stats = v.get("card_stats") or {}
        row = {
            "scroll_pass": scroll_pass,
            "raw_rows": len(v.get("cards") or []),
            "new_on_page": added,
            "unique_on_page": len(by_id),
            "data_sku_card_count": v.get("data_sku_count"),
            "with_title": card_stats.get("with_title"),
            "scroll_host": v.get("scroll_host"),
            "scroll_y": scroll_y,
            "scroll_max": scroll_max,
            "at_bottom": scroll_max <= 0 or scroll_y >= scroll_max - 48,
            "loading": bool(v.get("loading_hint")),
            "pager_near_bottom": bool(v.get("pager_near_bottom")),
            "page_hint": v.get("current_page_hint"),
        }
        if phase is not None:
            row["phase"] = phase  # v4.2.3-p5: only fast / fallback rows carry it (p4 rows unchanged)
        scroll_meta.append(row)
        return row

    def assess_single(v: dict[str, Any], bottom_same: int) -> dict[str, Any]:
        observe_single_page_tail(client, session_id, v)
        if v.get("single_page_observe"):
            st["single_page_observe"] = v["single_page_observe"]
        return single_page_no_pager_assessment(
            v, query=query, page_index=page_index, seen_ids=set(by_id),
            bottom_stable_reads=bottom_same, grid_cleared=bool(st["grid_cleared"]),
            scroll_error_count=len(scroll_errors), saw_pager=bool(st["saw_pager"]),
            saw_multipage_hint=bool(st["saw_multipage_hint"]), reference_slots=reference_slots,
        )

    def note_bottom_stability(v: dict[str, Any], at_bottom: bool, loading: bool, fp_prev: str | None,
                              bottom_same: int) -> tuple[str, int]:
        new_fp = grid_fingerprint(v)
        if at_bottom and not loading and new_fp == fp_prev:
            bottom_same += 1
        elif at_bottom and not loading:
            bottom_same = 1
        else:
            bottom_same = 0
        return new_fp, bottom_same

    def walk_p4(phase_seen: set[str] | None, pass_offset: int, phase: str | None) -> dict[str, Any] | None:
        """The original p4 loop. In a fast fallback ``phase_seen`` makes "new" mean new to THIS walk, so its
        stability rule is exactly p4's; the products themselves are still merged by ID into one page result."""
        stable = 0
        fp_prev: str | None = None
        bottom_same = 0
        for i in range(PAGE_MAX_SCROLLS + 1):
            scroll_pass = i + pass_offset
            kind, d = read_pass(scroll_pass, phase_seen)
            if kind == "return":
                return d
            if kind in ("refused", "hidden"):
                break
            v = d["v"]
            added = d["added_phase"] if phase_seen is not None else d["added"]
            m = meta_row(scroll_pass, v, added, phase)
            at_bottom, loading, pager_near = m["at_bottom"], m["loading"], m["pager_near_bottom"]
            fp_prev, bottom_same = note_bottom_stability(v, at_bottom, loading, fp_prev, bottom_same)
            if added == 0 and not loading:
                stable += 1
            else:
                stable = 0
            single_hold = False
            if at_bottom and not loading:
                single = assess_single(v, bottom_same)
                if bottom_same >= SINGLE_PAGE_MIN_BOTTOM_READS and single["ok"]:
                    st["load_status"] = "PAGE_LOAD_STABLE"
                    st["page_load_coverage"] = PAGE_LOAD_SINGLE_PAGE_NO_PAGER
                    st["stop_reason_detail"] = "single_page_slash_widget_stable_at_bottom"
                    st["single_page_evidence"] = single["evidence"]
                    break
                # A tall page can already be "stable" before the first bottom read. The old
                # no-pager exit would fire on that first bottom read and never take the second
                # one this rule needs. Hold only when that second read is the only missing piece.
                if set(single["blockers"]) == {"grid_not_stable"}:
                    single_hold = True
            if at_bottom and not loading and stable >= PAGE_STABLE_ROUNDS and not single_hold:
                pager_ok = pager_near or bool(v.get("next_control")) or bool(
                    v.get("pager_text")
                )
                if pager_ok:
                    st["load_status"] = "PAGE_LOAD_STABLE"
                    st["page_load_coverage"] = "CONFIRMED"
                    st["stop_reason_detail"] = "bottom_idle_with_pager"
                    break
                if stable >= PAGE_STABLE_ROUNDS + 2:
                    st["load_status"] = "PAGE_LOAD_STABLE_SOFT"
                    st["page_load_coverage"] = "UNCONFIRMED_NO_PAGER_EVIDENCE"
                    st["stop_reason_detail"] = "bottom_idle_without_pager"
                    break
            if i >= PAGE_MAX_SCROLLS:
                if at_bottom and not loading:
                    st["load_status"] = "PAGE_LOAD_STABLE_SOFT"
                    st["page_load_coverage"] = "UNCONFIRMED_SCROLL_BUDGET_AT_BOTTOM"
                    st["stop_reason_detail"] = "scroll_budget_at_bottom"
                else:
                    st["load_status"] = "PAGE_SCROLL_BUDGET"
                    st["page_load_coverage"] = "UNCONFIRMED_SCROLL_BUDGET"
                    st["stop_reason_detail"] = "scroll_budget_not_at_bottom"
                break
            scroll_res = eval_json(client, session_id, SCROLL_STEP_JS)
            if not scroll_res.get("ok"):
                scroll_errors.append(
                    {
                        "scroll_pass": scroll_pass,
                        "reason": ((scroll_res.get("raw") or {}).get("data") or {}).get("code")
                        or "scroll_eval_failed",
                    }
                )
            client.run(["wait-ms", str(PAGE_SCROLL_PAUSE_MS)], timeout=15)
            st["scrolls"] += 1
        return None

    def passive_grid_count() -> int | None:
        """Passive `bsk read` (no JavaScript, no control context, consumes nothing): [data-sku] node count."""
        r = client.run(["read", "--session", session_id, "--selector", "[data-sku]", "--max-nodes",
                        str(FAST_SETTLE_MAX_NODES), "--fields-json", '[{"key":"exists","read":"exists"}]'], timeout=60)
        d = r.get("data") if isinstance(r.get("data"), dict) else {}
        items = d.get("items") if isinstance(d.get("items"), list) else None
        if not r.get("ok") or items is None or d.get("truncated"):
            return None
        return len(items)

    def passive_settle(prev_count: int) -> dict[str, Any]:
        """O4: only while the grid is still changing, wait (bounded) until two passive counts agree. A wait only —
        it never decides coverage, never replaces the strict read and never skips its recovery."""
        counts: list[int | None] = [passive_grid_count()]
        if counts[0] is None or counts[0] == prev_count:
            return {"counts": counts, "waited_ms": 0, "settled": counts[0] is not None}
        waited = 0
        for _ in range(FAST_SETTLE_POLLS - 1):
            client.run(["wait-ms", str(FAST_SETTLE_POLL_MS)], timeout=15)
            waited += FAST_SETTLE_POLL_MS
            counts.append(passive_grid_count())
            if counts[-1] is None or counts[-1] == counts[-2]:
                break
        return {"counts": counts, "waited_ms": waited,
                "settled": counts[-1] is not None and len(counts) >= 2 and counts[-1] == counts[-2]}

    def walk_to_bottom(p: int) -> bool:
        """From the grid end down to the page bottom in p4's own 0.85-viewport steps (no region skipped, no read)."""
        for _ in range(FAST_BOTTOM_STEPS):
            r = eval_json(client, session_id, SCROLL_STEP_JS)
            st["scrolls"] += 1
            rv = r.get("value") if isinstance(r.get("value"), dict) else {}
            fast_meta["bottom_steps"].append({"after_pass": p, "ok": bool(r.get("ok")), "y": rv.get("y"),
                                              "max": rv.get("max"), "host": rv.get("host")})
            if not r.get("ok"):
                ev = fast_error_evidence(r, phase="bottom_step", scroll_pass=p)
                fast_meta.setdefault("errors", []).append(ev)
                scroll_errors.append({"scroll_pass": p, "reason": "bottom_step_eval_failed", "bsk_code": ev["code"],
                                      "bsk_reason": ev["reason"], "effect_state": ev["effect_state"]})
                return False
            try:
                if float(rv.get("max") or 0) <= 0 or float(rv.get("y") or 0) >= float(rv.get("max") or 0) - 48:
                    return True
            except (TypeError, ValueError):
                return False
        return False

    def fast_scan() -> tuple[str, Any]:
        """("done", final_state) | ("fallback", reason) | ("return", page_result) | ("halt", None).

        Read → (grid changed: jump to just below the last rendered card | unchanged once: walk on to the page bottom)
        → wait → read, until the full grid (ID set, slots, repeats, no-id tiles) has stayed identical, with no loading
        hint, for FAST_MIN_IDLE_MS of deliberate waiting that ends with a read AT THE PAGE BOTTOM — p4's own proof
        (bottom + idle + pager) — and fast_grid_checks finds nothing against that last read.
        """
        p = 0
        kind, d = read_pass(p, None)
        if kind == "return":
            return "return", d
        if kind in ("refused", "hidden"):
            return "halt", None
        m = meta_row(p, d["v"], d["added"], "fast")
        last_count = int(d["v"].get("data_sku_count") or 0)
        idle_ms = 0  # deliberate waits since the grid last changed
        fp, bottom_same = note_bottom_stability(d["v"], m["at_bottom"], m["loading"], None, 0)
        # Already at the bottom with everything except a second identical read: do not jump away.
        prefer_short_wait = False
        if m["at_bottom"] and not m["loading"]:
            pre = assess_single(d["v"], bottom_same)
            if set(pre["blockers"]) == {"grid_not_stable"}:
                prefer_short_wait = True
        while True:
            if p + 1 >= FAST_MAX_READS:
                return "fallback", "read_budget_exhausted"
            waited = 0
            if prefer_short_wait:
                prefer_short_wait = False
                client.run(["wait-ms", str(FAST_JUMP_PAUSE_MS)], timeout=15)
                waited += FAST_JUMP_PAUSE_MS
                fast_meta["idle_waits"].append({"after_pass": p, "wait_ms": FAST_JUMP_PAUSE_MS,
                                                "single_page_confirm": True})
            elif idle_ms == 0:
                # first read, or the grid just changed: jump to just below the last rendered card, then wait
                if len(fast_meta["jumps"]) >= FAST_MAX_JUMPS:
                    return "fallback", "jump_budget_exhausted"
                jr = eval_json(client, session_id, SCROLL_JUMP_JS)
                st["scrolls"] += 1
                jv = jr.get("value") if isinstance(jr.get("value"), dict) else {}
                fast_meta["jumps"].append({"after_pass": p, "ok": bool(jr.get("ok")), **{k: jv.get(k) for k in (
                    "host", "before", "y", "max", "cards")}})
                if not jr.get("ok"):
                    ev = fast_error_evidence(jr, phase="jump", scroll_pass=p)
                    fast_meta.setdefault("errors", []).append(ev)
                    scroll_errors.append({"scroll_pass": p, "reason": "jump_eval_failed", "bsk_code": ev["code"],
                                          "bsk_reason": ev["reason"], "effect_state": ev["effect_state"]})
                    return "fallback", "jump_eval_failed"
                client.run(["wait-ms", str(FAST_JUMP_PAUSE_MS)], timeout=15)
                waited += FAST_JUMP_PAUSE_MS
            else:
                if not m["at_bottom"] and not walk_to_bottom(p):
                    return "fallback", "page_bottom_not_reached"
                rest = max(0, FAST_MIN_IDLE_MS - idle_ms)
                client.run(["wait-ms", str(rest)], timeout=15)
                waited += rest
                fast_meta["idle_waits"].append({"after_pass": p, "wait_ms": rest})
            if fast_settle:
                ps = passive_settle(last_count)
                waited += int(ps.get("waited_ms") or 0)
                fast_meta["settle"].append({"after_pass": p, **ps})
            p += 1
            kind, d = read_pass(p, None)
            if kind == "return":
                return "return", d
            if kind in ("refused", "hidden"):
                return "halt", None
            m = meta_row(p, d["v"], d["added"], "fast")
            new_fp = grid_fingerprint(d["v"])
            last_count = int(d["v"].get("data_sku_count") or 0)
            if new_fp == fp and not m["loading"]:
                idle_ms += waited
            else:
                idle_ms = 0
            fp, bottom_same = note_bottom_stability(d["v"], m["at_bottom"], m["loading"], fp, bottom_same)
            if m["at_bottom"] and not m["loading"]:
                single = assess_single(d["v"], bottom_same)
                if single["ok"]:
                    fast_meta["single_page_evidence"] = single["evidence"]
                    return "done_single", d["v"]
                if set(single["blockers"]) == {"grid_not_stable"}:
                    prefer_short_wait = True
                    continue
            if idle_ms >= FAST_MIN_IDLE_MS and m["at_bottom"]:
                break
        fast_meta["tail_pass"] = p
        reasons = fast_grid_checks(d["v"], seen_ids=set(by_id), reference_slots=reference_slots)
        if reasons:
            return "fallback", ";".join(reasons)
        return "done", d["v"]

    fv: dict[str, Any]
    ran_p4_tail = True
    if fast:
        outcome, payload = fast_scan()
        if outcome == "return":
            return payload
        if outcome == "done":
            st["load_status"] = "PAGE_LOAD_STABLE"
            st["page_load_coverage"] = "CONFIRMED"
            st["stop_reason_detail"] = "fast_bottom_idle_with_pager"
            fast_meta["outcome"] = "CONFIRMED_FAST"
            fv = payload
            ran_p4_tail = False
        elif outcome == "done_single":
            st["load_status"] = "PAGE_LOAD_STABLE"
            st["page_load_coverage"] = PAGE_LOAD_SINGLE_PAGE_NO_PAGER
            st["stop_reason_detail"] = "single_page_slash_widget_stable_at_bottom"
            st["single_page_evidence"] = fast_meta.get("single_page_evidence")
            fast_meta["outcome"] = PAGE_LOAD_SINGLE_PAGE_NO_PAGER
            fv = payload
            ran_p4_tail = False
        elif outcome == "fallback":
            fast_meta["outcome"] = "FALLBACK_P4"
            fast_meta["fallback_reason"] = payload
            fast_meta["fallback_at_pass"] = len(scroll_meta)
            eval_json(client, session_id, SCROLL_TOP_JS)
            client.run(["wait-ms", str(PAGE_SCROLL_PAUSE_MS)], timeout=15)
            early = walk_p4(set(), len(scroll_meta), "p4_fallback")
            if early is not None:
                early.update({"scan_profile": SCAN_FAST, "fast_scan": fast_meta})
                return early
        else:  # halt: refused read / hidden tab — handled exactly like the p4 loop
            fast_meta["outcome"] = "STOPPED"
    else:
        early = walk_p4(None, 0, None)
        if early is not None:
            return early

    hidden_stop = st["hidden_stop"]
    state_read_stop = st["state_read_stop"]
    if not ran_p4_tail:
        pass
    elif hidden_stop is None and state_read_stop is None:
        eval_json(client, session_id, SCROLL_TO_NEXT_JS)
        client.run(["wait-ms", "400"], timeout=10)
        final = eval_json(client, session_id, EXTRACT_STATE_JS)
        fv = final.get("value") if isinstance(final.get("value"), dict) else {}
    else:
        # hidden: the hidden snapshot itself; refused read: nothing (v == {}). No further page actions.
        fv = st["v"]
    load_status = st["load_status"]
    page_load_coverage = st["page_load_coverage"]
    stop_reason_detail = st["stop_reason_detail"]
    scrolls = st["scrolls"]
    pending_rechecks: list[dict[str, Any]] = []
    # Only animation-pending cards and no visible one: wait on the SAME page (no
    # refresh, no re-search, no style change) and re-read; at most PENDING_RECHECKS.
    # Read-only, so it also runs after a hidden stop; the page status stays hidden.
    for i in range(PENDING_RECHECKS):
        cs_now = fv.get("card_stats") or {}
        if by_id or not int(cs_now.get("animation_pending") or 0):
            break
        client.run(["wait-ms", str(PENDING_RECHECK_WAIT_MS)], timeout=15)
        final = eval_json(client, session_id, EXTRACT_STATE_JS)
        fv = final.get("value") if isinstance(final.get("value"), dict) else {}
        cs_now = fv.get("card_stats") or {}
        rows_rc = cards_to_rows(
            list(fv.get("cards") or []), query=query, page_index=page_index,
            source_url=str(fv.get("url") or ""),
        )
        merge_card_occurrences(
            card_occurrences,
            card_occurrence_rows(fv, query=query, page_index=page_index, scroll_pass=f"pending_recheck_{i + 1}"),
        )
        merge_no_sku_tiles(no_sku_tiles, fv.get("no_sku_tiles") or [])
        for rec in rows_rc:
            pid = str(rec.get("product_id") or "")
            if pid and pid not in by_id:
                item = dict(rec)
                item["position_on_page"] = len(by_id) + 1
                item["scroll_pass_first"] = f"pending_recheck_{i + 1}"
                item["scroll_passes_seen"] = [f"pending_recheck_{i + 1}"]
                by_id[pid] = item
        pending_rechecks.append(
            {
                "recheck": i + 1,
                "visible_now": cs_now.get("visible_now"),
                "animation_pending": cs_now.get("animation_pending"),
                "hidden_reasons": cs_now.get("hidden_reasons"),
                "document_visibility": cs_now.get("document_visibility"),
                "has_focus": cs_now.get("has_focus"),
            }
        )
    final_pending = int((fv.get("card_stats") or {}).get("animation_pending") or 0)
    if final_pending and page_load_is_confirmed(page_load_coverage):
        # future visibility (keyframes) is not evidence that this page finished loading
        page_load_coverage = "UNCONFIRMED_ANIMATION_PENDING"
        stop_reason_detail = "cards_still_animation_pending"
        st["single_page_evidence"] = None
        if fast_meta and fast_meta.get("outcome") == PAGE_LOAD_SINGLE_PAGE_NO_PAGER:
            fast_meta["outcome"] = "UNCONFIRMED_ANIMATION_PENDING"
            fast_meta["single_page_evidence"] = None
    pager = pager_from_state(fv)
    rows_out = sorted(by_id.values(), key=lambda r: int(r.get("position_on_page") or 0))
    # Cards seen early (e.g. right after a page turn) but absent from the final grid are not
    # this page's results. Only judged when the final grid is not smaller than any earlier
    # read (JD search does not recycle DOM; a shrinking grid would be virtualization).
    final_snapshot_ids = st["last_snapshot_ids"]
    max_snapshot_ids = st["max_snapshot_ids"]
    transient_ids: list[str] = []
    if hidden_stop is None and final_snapshot_ids and len(final_snapshot_ids) >= max_snapshot_ids:
        transient_ids = sorted(set(by_id) - final_snapshot_ids)
    if transient_ids:
        tset = set(transient_ids)
        rows_out = [r for r in rows_out if str(r.get("jd_product_id")) not in tset]
        for o in card_occurrences:
            if str(o.get("jd_product_id")) in tset:
                o["transient_not_in_final_grid"] = True  # evidence kept, not counted for this page
    page_integrity = {
        "final_grid_ids": len(final_snapshot_ids),
        "max_grid_ids": max_snapshot_ids,
        "grid_rerendered_during_scroll": st["grid_cleared"],
        "transient_count": len(transient_ids),
        "transient_ids": transient_ids[:60],
        "rule": "id seen on this page but absent from the final rendered grid → transient (not counted)",
    }
    peak = (
        max((m.get("data_sku_card_count") or 0) for m in scroll_meta)
        if scroll_meta
        else 0
    )
    titled_n = sum(1 for r in rows_out if (r.get("title") or "").strip())
    if hidden_stop is None and expected_page is not None and isinstance(fv.get("current_page_hint"), int):
        if fv["current_page_hint"] != expected_page:
            load_status = "PAGE_HINT_MISMATCH"
            page_load_coverage = "FAILED_PAGE_HINT"
            stop_reason_detail = "page_hint_mismatch"
    log(
        f"BSK页{page_index}: unique={len(rows_out)} titled={titled_n} scrolls={scrolls} "
        f"status={load_status} coverage={page_load_coverage} "
        f"pager={pager.get('status')} "
        f"hint={pager.get('current_page_hint')}/{pager.get('total_pages_hint')}"
        + (f" fast={fast_meta.get('outcome')}" if fast else "")
    )
    out = {
        "page": page_index,
        "load_status": load_status,
        "page_load_coverage": page_load_coverage,
        "stop_reason_detail": stop_reason_detail,
        "restriction": None,
        "wait_info": wait_info,
        "rows": rows_out,
        "card_occurrences": card_occurrences,
        "no_sku_tiles": no_sku_tiles,
        "card_fields_version": CARD_FIELDS_VERSION,
        "page_integrity": page_integrity,
        "visibility_trace": visibility_trace,
        "visibility_summary": {
            "reads": len(visibility_trace),
            "hidden_reads": sum(1 for x in visibility_trace if x["visibility"] == "hidden"),
            "unfocused_visible_reads": sum(1 for x in visibility_trace if x["visibility"] == "visible" and x["has_focus"] is False),
            "hidden_stop_at_pass": hidden_stop,
        },
        "scroll_meta": scroll_meta,
        "scroll_errors": scroll_errors,
        "state_read_dependency_probe": dep_probe,
        "state_read_stop": state_read_stop,
        "state_read_recoveries": state_read_recoveries,
        "bsk_stop_reason": (state_read_stop or {}).get("stop_reason"),
        "pending_rechecks": pending_rechecks,
        "visible_candidates": len(by_id),
        "animation_pending_final": final_pending,
        "scroll_effect": {
            "first_scroll_y": scroll_meta[0].get("scroll_y") if scroll_meta else None,
            "max_scroll_y": max((m.get("scroll_y") or 0) for m in scroll_meta) if scroll_meta else None,
            "last_scroll_y": scroll_meta[-1].get("scroll_y") if scroll_meta else None,
            "scroll_max": scroll_meta[-1].get("scroll_max") if scroll_meta else None,
            "reached_bottom": any(m.get("at_bottom") for m in scroll_meta),
            "effective": bool(scroll_meta)
            and max((m.get("scroll_y") or 0) for m in scroll_meta)
            > (scroll_meta[0].get("scroll_y") or 0),
        },
        "scroll_count": scrolls,
        "raw_card_peaks": peak,
        "title_coverage_on_page": {
            "with_title": titled_n,
            "total": len(rows_out),
            "ratio": (titled_n / len(rows_out)) if rows_out else None,
        },
        "id_fingerprint": id_fingerprint([r["jd_product_id"] for r in rows_out]),
        "pager": pager,
        "collected_at_utc": utc_iso_now(),
        "url_safe": (fv.get("url") or "").split("?")[0],
        "page_source": fv.get("page_source"),
        "card_stats_last": fv.get("card_stats"),
    }
    if st.get("single_page_evidence"):
        out["single_page_evidence"] = st["single_page_evidence"]
    if st.get("single_page_observe"):
        out["single_page_observe"] = st["single_page_observe"]
    if fast:
        out["scan_profile"] = SCAN_FAST
        out["fast_scan"] = fast_meta
        out["final_data_sku_count"] = fv.get("data_sku_count")
        # O2: data of this last valid read for the page turn (never its receipt). Popped by p5f, not persisted.
        out["tail_state_for_turn"] = {k: fv.get(k) for k in ("current_page_hint", "unique_ids", "card_stats",
                                                              "next_control", "page_source")} if fv else None
    return out


# ---------------------------------------------------------------- shared-control (cooperate) handling
# BrowserSkill 0.5.x (extension protocol 1.9) — verified against the cli-v0.5.0 / ext-v0.5.0 sources:
# - A context-free `navigate` is allowed only as the *bootstrap* of the untouched initial task tab
#   (exactly about:blank, not held, same tab epoch and Agent Window). Otherwise the extension refuses with
#   code=permission_denied, data.reason=cooperation_sync_required, data.effect_state none|unknown,
#   message "The initial task tab changed; synchronize before acting".
# - Official recovery: `cooperate wait` (bounded, --timeout-ms <= 25000), then `cooperate sync`; act only with the
#   returned context (`--context`; untargeted actions such as navigate also `--observation`, whole-page check).
# - wait reply: {ready, stopped, state:{mode: ready|syncing|acting|human|held|yielding|unavailable}, tab_id}.
# - code=user_aborted (task stopped by the person) / user_moved_tab: stop; never wait, re-plan or resume.
# - effect_state=unknown or a CLI timeout: the action may have happened — inspect, never replay.
# These stop reasons are BrowserSkill control failures, not JD restrictions and not end-of-results.
BSK_PERMISSION_DENIED = "BSK_PERMISSION_DENIED"
BSK_SYNC_FAILED = "BSK_COOPERATION_SYNC_FAILED"
BSK_HUMAN_CONTROL = "BSK_HUMAN_CONTROL"
BSK_SESSION_ENDED = "BSK_SESSION_ENDED"
BSK_TASK_TAB_CHANGED = "BSK_TASK_TAB_CHANGED"
BSK_NAVIGATION_UNCERTAIN = "BSK_NAVIGATION_UNCERTAIN"
BSK_PAGE_LOAD_FAILED = "BSK_PAGE_LOAD_FAILED"
BSK_NAVIGATION_FAILED = "BSK_NAVIGATION_FAILED"
# v4.2.3-p1: control WAS obtained (sync returned context + observation) but the page changed before the read-only
# state evaluate ran (refusal cooperation_sync_required, effect_state none, observed_changes), and one bounded
# settled resync + re-read did not get a stable read. Not "未取得控制权" (that is BSK_SYNC_FAILED).
BSK_OBSERVATION_STALE = "BSK_OBSERVATION_STALE"
# v4.2.3-p2: control WAS obtained; an ordinary self-closing promo popup (e.g. JD's「¥80 无门槛 … 00:29:55后失效 …
# 1 秒后自动关闭」coupon modal, real run 20261203T102936Z_collect_d4e18b page 3) was confirmed but did not go away
# within the bounded wait budget. Never clicked or closed by PriceRadar. Not a JD verification (that stays the
# restriction pause) and not "page kept changing" (BSK_OBSERVATION_STALE).
PROMO_MODAL_TIMEOUT = "PROMO_MODAL_TIMEOUT"
BSK_CONTROL_STOP_ZH = {
    BSK_PERMISSION_DENIED: "BrowserSkill 拒绝了浏览器操作权限",
    BSK_SYNC_FAILED: "BrowserSkill 协作同步失败或超时，未取得任务标签页控制权",
    BSK_HUMAN_CONTROL: "BrowserSkill 任务标签页正由用户操作或暂停中，未抢回控制权",
    BSK_SESSION_ENDED: "BrowserSkill 会话已结束（任务被停止、标签页被移出或关闭）",
    BSK_TASK_TAB_CHANGED: "BrowserSkill 任务标签页已被打开到其他页面，未覆盖",
    BSK_NAVIGATION_UNCERTAIN: "BrowserSkill 无法确认搜索页导航是否已发生，未重复导航",
    BSK_PAGE_LOAD_FAILED: "京东搜索页加载失败（浏览器报告页面无法打开）",
    BSK_NAVIGATION_FAILED: "BrowserSkill 打开京东搜索页失败",
    BSK_OBSERVATION_STALE: "BrowserSkill 已取得任务标签页控制权，但京东页面在读取前持续变化（观察已失效），重新同步后仍未读到稳定页面",
    PROMO_MODAL_TIMEOUT: "京东页面出现普通促销弹窗（如优惠券），在有限等待时间内未自然消失，已安全暂停（未点击、未关闭弹窗）",
}
BSK_CONTROL_STOP_REASONS = frozenset(BSK_CONTROL_STOP_ZH)

COOPERATE_WAIT_MS = 10_000  # per wait; BSK caps a single wait at 25 s
COOPERATE_ROUNDS = 2  # wait+sync rounds before giving up (BSK's own --settle uses at most 2 waits)
HUMAN_MODES = ("human", "held", "yielding")
# Same set the extension treats as an empty initial / new-tab document (ext-v0.5.0 controller.ts).
BLANK_TAB_URLS = frozenset({
    "about:blank", "about:newtab", "chrome://newtab/", "chrome://new-tab-page/",
    "chrome://new-tab-page-third-party/", "edge://newtab/", "brave://newtab/", "vivaldi://newtab/",
    "opera://startpage/",
})


def classify_bsk_failure(res: dict[str, Any] | None) -> dict[str, Any]:
    """Category of a failed BSK CLI result (client.run shape), from the real error fields only.

    category: sync_required | human_stopped | session_ended | page_load_failed | permission_denied |
              timeout | failed
    """
    res = res if isinstance(res, dict) else {}
    data = res.get("data") if isinstance(res.get("data"), dict) else {}
    inner = data.get("data") if isinstance(data.get("data"), dict) else {}
    code = str(data.get("code") or "")
    reason = str(inner.get("reason") or data.get("reason") or "")
    effect = inner.get("effect_state") or data.get("effect_state")
    message = str(data.get("message") or res.get("error") or "")
    blob = json.dumps(data, ensure_ascii=False, default=str) + " " + str(res.get("error") or "")
    out = {"code": code or None, "reason": reason or None, "effect_state": effect, "message": message[:300] or None,
           "hint": data.get("hint"), "recovery": inner.get("recovery"), "exit_code": res.get("exit_code")}
    if str(res.get("error") or "").startswith("timeout"):
        cat = "timeout"
        out["effect_state"] = effect or "unknown"  # the CLI was killed mid-call: effect unknown
    elif code == "user_aborted" or "user_aborted" in reason:
        cat = "human_stopped"
    elif "user_moved_tab" in blob:
        cat = "session_ended"
    elif code == "not_found" and "session" in (message + reason).lower():
        cat = "session_ended"
    elif reason in ("page_load_failed", "frame_unobservable"):
        cat = "page_load_failed"
    elif reason in SYNC_REQUIRED_REASONS or reason == "control_context_invalid":
        cat = "sync_required"
    elif code == "permission_denied":
        cat = "permission_denied"
    elif code == "timeout":
        cat = "timeout"
        out["effect_state"] = effect or "unknown"
    else:
        cat = "failed"
    out["category"] = cat
    return out


_CATEGORY_STOP = {
    "human_stopped": BSK_SESSION_ENDED,
    "session_ended": BSK_SESSION_ENDED,
    "page_load_failed": BSK_PAGE_LOAD_FAILED,
    "permission_denied": BSK_PERMISSION_DENIED,
    "sync_required": BSK_SYNC_FAILED,
    "timeout": BSK_NAVIGATION_UNCERTAIN,
    "failed": BSK_NAVIGATION_FAILED,
}


def cooperate_wait(client: BskClient, session: str, *, timeout_ms: int = COOPERATE_WAIT_MS) -> dict[str, Any]:
    """One bounded `cooperate wait` (read-only; never holds the action queue, never issues a context)."""
    ms = max(1000, min(int(timeout_ms), 25_000))
    res = client.run(["cooperate", "wait", "--session", session, "--timeout-ms", str(ms)], timeout=ms // 1000 + 30)
    data = res.get("data") if isinstance(res.get("data"), dict) else {}
    state = data.get("state") if isinstance(data.get("state"), dict) else {}
    return {
        "ok": bool(res.get("ok")),
        "ready": data.get("ready") is True,
        "stopped": data.get("stopped") is True,
        "mode": state.get("mode"),
        "tab_id": data.get("tab_id"),
        "error": None if res.get("ok") else classify_bsk_failure(res),
        "raw": sanitize(res),
    }


def establish_control(
    client: BskClient,
    session: str,
    *,
    policy: str = "strict",
    rounds: int = COOPERATE_ROUNDS,
    wait_ms: int = COOPERATE_WAIT_MS,
    settle: bool = False,
) -> dict[str, Any]:
    """Bounded wait → sync until this session holds a valid control context for its task tab.

    Never forces control: a person holding the tab, a stopped task or a moved/closed tab ends the attempt.
    ``settle``: `cooperate sync --settle` (BSK's own read-only retry of transient effect_state=none refusals;
    exists in BSK 0.5.0 and 0.6.0). Returns {ok, context_id, observation_id, tab_id, stop_reason?, attempts}.
    """
    attempts: list[dict[str, Any]] = []

    def _fail(stop: str, detail: str, error: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"ok": False, "stop_reason": stop, "detail": detail, "error": error, "attempts": attempts}

    last_err: dict[str, Any] | None = None
    for i in range(max(1, rounds)):
        w = cooperate_wait(client, session, timeout_ms=wait_ms)
        attempts.append({"stage": "cooperate_wait", "round": i + 1, "ok": w["ok"], "ready": w["ready"],
                         "stopped": w["stopped"], "mode": w["mode"], "error": w["error"], "raw": w["raw"]})
        if not w["ok"]:
            cat = (w["error"] or {}).get("category")
            if cat in ("human_stopped", "session_ended"):
                return _fail(BSK_SESSION_ENDED, "cooperate wait: 任务已被停止或会话已结束", w["error"])
            if cat != "sync_required":
                return _fail(BSK_SYNC_FAILED, f"cooperate wait 失败：{(w['error'] or {}).get('message')}", w["error"])
        else:
            if w["stopped"]:
                return _fail(BSK_SESSION_ENDED, "cooperate wait: stopped=true（用户停止了任务）")
            if not w["ready"] and w["mode"] in HUMAN_MODES:
                return _fail(BSK_HUMAN_CONTROL, f"cooperate wait: 用户仍在控制任务标签页（mode={w['mode']}）")
        s = cooperate_sync(client, session, policy=policy, settle=settle)
        sdata = s.get("data") if isinstance(s.get("data"), dict) else {}
        smode = (sdata.get("state") or {}).get("mode") if isinstance(sdata.get("state"), dict) else None
        serr = None if s.get("ok") else classify_bsk_failure(s.get("raw"))
        attempts.append({"stage": "cooperate_sync", "round": i + 1, "ok": bool(s.get("ok")),
                         "context_id": s.get("context_id"), "observation_id": s.get("observation_id"),
                         "tab_id": sdata.get("tab_id"), "mode": smode, "error": serr, "raw": s.get("raw")})
        if s.get("ok"):
            act = sdata.get("activity")
            return {"ok": True, "context_id": s.get("context_id"), "observation_id": s.get("observation_id"),
                    "tab_id": sdata.get("tab_id"), "control_policy": sdata.get("control_policy"),
                    "human_activity": len(act) if isinstance(act, list) else 0, "attempts": attempts,
                    "observation_text": s.get("observation_text")}
        if smode in HUMAN_MODES:
            return _fail(BSK_HUMAN_CONTROL, f"cooperate sync: 用户仍在控制任务标签页（mode={smode}）", serr)
        cat = (serr or {}).get("category")
        if cat in ("human_stopped", "session_ended"):
            return _fail(BSK_SESSION_ENDED, "cooperate sync: 任务已被停止或会话已结束", serr)
        if cat == "page_load_failed":
            return _fail(BSK_PAGE_LOAD_FAILED, f"cooperate sync: 页面无法观察（{(serr or {}).get('reason')}）", serr)
        if cat == "sync_required" and (serr or {}).get("effect_state") in (None, "none"):
            last_err = serr
            continue  # transient refusal: one more bounded wait → sync round
        return _fail(BSK_SYNC_FAILED, f"cooperate sync 失败：{(serr or {}).get('message') or 'no context_id'}", serr)
    return _fail(BSK_SYNC_FAILED, f"cooperate wait/sync {rounds} 轮后仍未取得控制权", last_err)


def task_tab_info(client: BskClient, session: str, tab_id: Any = None) -> dict[str, Any]:
    """Read-only: URL/title of the session's task tab (`tab list --scope agent` needs no control context)."""
    res = client.run(["tab", "list", "--scope", "agent", "--session", session], timeout=60)
    items = res.get("data")
    if isinstance(items, dict):
        items = items.get("tabs") or items.get("items") or []
    tabs = [t for t in (items if isinstance(items, list) else []) if isinstance(t, dict)]
    pick = None
    if tab_id is not None:
        pick = next((t for t in tabs if str(t.get("tab_id") or t.get("id")) == str(tab_id)), None)
    elif len(tabs) == 1:
        pick = tabs[0]
    else:
        act = [t for t in tabs if t.get("active")]
        pick = act[0] if len(act) == 1 else None
    return {"ok": bool(res.get("ok") and pick), "url": (pick or {}).get("url"), "title": (pick or {}).get("title"),
            "tab_id": (pick or {}).get("tab_id") or (pick or {}).get("id"), "tab_count": len(tabs),
            "error": None if res.get("ok") else classify_bsk_failure(res), "raw": sanitize(res)}


def classify_task_url(url: Any, query: str) -> str:
    """target (this query's JD search) | blank (initial/new-tab document) | jd_other | other_search | other."""
    from urllib.parse import parse_qs, urlsplit

    u = str(url or "").strip()
    if not u:
        return "blank"
    try:
        sp = urlsplit(u)
    except ValueError:
        return "other"
    norm = f"about:{sp.path}" if sp.scheme == "about" else f"{sp.scheme}://{sp.netloc}{sp.path or '/'}"
    if norm in BLANK_TAB_URLS:
        return "blank"
    host = (sp.hostname or "").lower()
    if host == "search.jd.com":
        kw = (parse_qs(sp.query).get("keyword") or [""])[0]
        return "target" if kw.replace(" ", "") == query.replace(" ", "") else "other_search"
    if host == "jd.com" or host.endswith(".jd.com"):
        return "jd_other"  # JD redirect (login / verification / risk page): the navigation happened
    return "other"


def _navigate_error_text(res: dict[str, Any]) -> str | None:
    data = res.get("data") if isinstance(res.get("data"), dict) else {}
    return data.get("error_text") or None


def recover_navigation(
    client: BskClient,
    session: str,
    url: str,
    query: str,
    *,
    first_failure: dict[str, Any] | None,
    policy: str = "strict",
    jd_redirect_is_arrival: bool = True,
) -> dict[str, Any]:
    """After a refused / uncertain first navigation: wait → sync → inspect the task tab → at most ONE navigate.

    - task tab already on this query's search page (or JD redirected it): no navigate.
    - task tab still blank AND the refusal proves nothing was dispatched (effect_state=none): one navigate
      with the fresh context + observation.
    - effect unknown and tab not on the target: stop (never replay an uncertain navigation).
    - task tab on an unrelated page the person worked on (sync reports human activity): stop, do not overwrite.
      An unrelated page with no human activity (e.g. a browser start page) gets the same single navigate.
    """
    steps: dict[str, Any] = {"first_failure": first_failure}
    ctl = establish_control(client, session, policy=policy)
    steps["control"] = ctl
    if not ctl.get("ok"):
        return {"ok": False, "stop_reason": ctl["stop_reason"], "detail": ctl.get("detail"), "steps": steps}
    tab = task_tab_info(client, session, ctl.get("tab_id"))
    steps["task_tab"] = {k: tab[k] for k in ("ok", "url", "title", "tab_id", "tab_count", "error")}
    effect = (first_failure or {}).get("effect_state")
    if not tab.get("ok"):
        stop = BSK_NAVIGATION_UNCERTAIN if effect != "none" else BSK_SYNC_FAILED
        return {"ok": False, "stop_reason": stop, "detail": "同步后无法读取任务标签页地址", "steps": steps}
    kind = classify_task_url(tab.get("url"), query)
    steps["task_tab_kind"] = kind
    if kind == "target" or (kind == "jd_other" and jd_redirect_is_arrival):
        return {"ok": True, "navigated": False, "already_on": kind, "steps": steps}
    if effect != "none":
        return {"ok": False, "stop_reason": BSK_NAVIGATION_UNCERTAIN,
                "detail": f"首次导航结果不确定（effect_state={effect}），任务标签页不在搜索页（{kind}），不重放导航",
                "steps": steps}
    if kind != "blank" and ctl.get("human_activity"):
        return {"ok": False, "stop_reason": BSK_TASK_TAB_CHANGED,
                "detail": f"任务标签页已被用户打开到其他页面（{kind}，人工活动 {ctl['human_activity']} 条），不覆盖",
                "steps": steps}
    args = ["navigate", url, "--session", session]
    _append_cooperate_receipt(args, ctl, include_observation=True)
    nav = client.run(args, timeout=90)
    steps["navigate_with_context"] = {"cmd_args": args[:1] + args[2:], "ok": bool(nav.get("ok")), "raw": sanitize(nav)}
    if nav.get("ok") and not _navigate_error_text(nav):
        return {"ok": True, "navigated": True, "steps": steps}
    if nav.get("ok"):
        return {"ok": False, "stop_reason": BSK_PAGE_LOAD_FAILED,
                "detail": f"navigate error_text={_navigate_error_text(nav)}", "steps": steps}
    err = classify_bsk_failure(nav)
    steps["navigate_with_context"]["error"] = err
    stop = _CATEGORY_STOP.get(err["category"], BSK_NAVIGATION_FAILED)
    if err.get("effect_state") == "unknown":
        stop = BSK_NAVIGATION_UNCERTAIN
    return {"ok": False, "stop_reason": stop, "detail": f"同步后导航仍失败：{err.get('message')}", "steps": steps}


# ---------------------------------------------------------------- read-only search-state read (v4.2.3-p1)
# Real failure 20261202T140718Z_collect_b93620 (Windows, BSK 0.6.0): navigate ok → cooperate sync ok (context +
# observation) → JD inserted its「购物灵感 / 分析关键词 / 检索热销商品」block → strict whole-page evaluate refused
# (permission_denied / cooperation_sync_required / effect_state none / observed_changes added 5 changed 35).
#
# Dependency scope (verified in the installed ext 0.6.0 background.js, functions b()/pv()):
#   tool.evaluate + depends_on → only `dependency` scopes are compared (no page scope); each scope is the
#   dependency node's nearest ancestor-or-self with role/tag in {form,dialog,table,list,grid,listbox,menu}, else a
#   modal, else {main,region,section,article}, else position absolute/fixed; with none of those it is the WHOLE
#   page. Page-wide form values and modal layers are always compared too. A selector must resolve (Sd(...)).
# JD evidence (20261027 page1_dom.json, 20261109 visibility diag): `.plugin_goodsContainer` holds the [data-sku]
#   cards and its ancestor chain is ~10 plain DIVs — so its BSK region is most likely the whole page (= the
#   default strict check: never weaker, maybe no narrower). It is declared only when a passive `bsk read`
#   finds it exactly once; the bounded settled resync below is what handles a one-off async insertion.
SEARCH_STATE_DEPENDENCY_CANDIDATES = (".plugin_goodsContainer",)
PROBE_DEPENDENCY = "probe"
# v4.2.3-p2 bounded waiting (only AFTER a refusal — a stable page never waits extra):
#   round 1 (any recoverable refusal): wait 3 s → settled resync → read once with the new receipt;
#   round 2 (ONLY a confirmed ordinary promo popup): poll in 1.25 s steps (each: settled resync, URL + page-state
#   re-check) until the popup is gone, then read once. Deliberate waits per stale event ≤ 8 s in total.
# Real page-3 evidence (20261203T102936Z_collect_d4e18b): the resync observation had `@layers 2` /
# `L1 modal cover=100%`; the re-read was refused by the popup's own countdown (「00:29:56后失效」→「00:29:55后失效」,
# 「¥ 80 无门槛·折上9.5折 … 立即使用 1 秒后自动关闭」); 1.3 s later the screenshot showed no popup.
# Modal layers are always compared by BSK even with --depends-on, so only waiting can help.
STATE_READ_QUIET_MS = 3000
PROMO_EXTRA_WAIT_MS = 5000
STALE_WAIT_BUDGET_MS = STATE_READ_QUIET_MS + PROMO_EXTRA_WAIT_MS  # 8 s
PROMO_POLL_MS = 1250
# Ordinary promo wording (coupon / red packet popups). A countdown alone is not enough (product cards carry
# flash-sale timers); at least one of these words must be seen in the modal layer or in the refused changes.
PROMO_TEXT_RE = re.compile(r"优惠券|领券|无门槛|立即使用|立即领取|后失效|自动关闭|红包|满\d+减|折上")
COUNTDOWN_RE = re.compile(r"\d{1,2}\s*:\s*\d{2}\s*:\s*\d{2}")
# Anything that may be JD verification / login / access restriction — such a layer is NEVER waited out.
# Superset of EXTRACT_STATE_JS's RISK_TEXT.
MODAL_RISK_RE = re.compile(r"验证码|安全验证|验证一下|快速验证|身份验证|滑块|拖动|拼图|人机|captcha|verify|访问频繁|无法搜索|"
                           r"访问受限|请登录|登录后|扫码登录|账号登录|密码登录|passport\.jd\.com|risk_handler", re.I)
_LAYERS_RE = re.compile(r"^@layers\s+(\d+)", re.M)
_LAYER_HEAD_RE = re.compile(r"^L(\d+)\s+(\S+)\s*(.*)$")


def _modal_layers(text: str) -> tuple[int | None, list[dict[str, Any]]]:
    """Non-page layers of a BSK VOM observation text (`@layers N` / `L1 modal cover=100%` blocks)."""
    m = _LAYERS_RE.search(text or "")
    blocks: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for line in (text or "").splitlines():
        h = _LAYER_HEAD_RE.match(line)
        if h:
            cur = {"layer": "L" + h.group(1), "kind": h.group(2), "attrs": h.group(3).strip(), "lines": []}
            blocks.append(cur)
        elif cur is not None:
            cur["lines"].append(line.strip())
    return (int(m.group(1)) if m else None), [b for b in blocks if b["kind"] != "page"]


def _refusal_texts(raw: Any) -> list[str]:
    """name / before / after strings of a refusal's observed_change + observed_changes.examples."""
    d = raw.get("data") if isinstance(raw, dict) and isinstance(raw.get("data"), dict) else {}
    inner = d.get("data") if isinstance(d.get("data"), dict) else {}
    items = [inner.get("observed_change")]
    oc = inner.get("observed_changes") if isinstance(inner.get("observed_changes"), dict) else {}
    items += oc.get("examples") if isinstance(oc.get("examples"), list) else []
    out = []
    for it in items:
        if isinstance(it, dict):
            out += [str(it[k]) for k in ("name", "before", "after") if isinstance(it.get(k), str) and it.get(k)]
    return out


def _snip(texts: list[str], rx: re.Pattern[str]) -> str | None:
    for t in texts:
        m = rx.search(t)
        if m:
            return t[max(0, m.start() - 30):m.end() + 50].strip()
    return None


def classify_page_interference(observation_text: Any, refusal_raws: list[Any] | None = None) -> dict[str, Any]:
    """What stands between the task and a stable read, from BSK's own data only (read-only, no page access).

    verdict:
      risk         — verification / login / restriction wording in a modal layer or in the refused changes → pause
                     through the existing JD verification rule (never waited out, never touched);
      promo_modal  — a non-page layer is present AND ordinary promo wording (coupon …) is seen → bounded wait;
      modal_unknown— a non-page layer without recognisable wording → no extra wait (cannot be confirmed);
      no_modal     — no extra layer (lazy loading / async blocks) → no extra wait.
    `@layers > 1` alone never means "promo".
    """
    text = observation_text if isinstance(observation_text, str) else ""
    n_layers, modals = _modal_layers(text)
    modal_present = bool(modals) or (n_layers or 1) > 1
    modal_texts = [" ".join(b["lines"]) for b in modals]
    change_texts = [t for r in (refusal_raws or []) for t in _refusal_texts(r)]
    scope = modal_texts + change_texts
    promo_hits = sorted({m.group(0) for t in scope for m in PROMO_TEXT_RE.finditer(t)})
    risk_hits = sorted({m.group(0) for t in scope for m in MODAL_RISK_RE.finditer(t)})
    countdown = any(COUNTDOWN_RE.search(t) for t in scope)
    if risk_hits:
        verdict = "risk"
    elif modal_present and promo_hits:
        verdict = "promo_modal"
    elif modal_present:
        verdict = "modal_unknown"
    else:
        verdict = "no_modal"
    return {"verdict": verdict, "layers": n_layers, "observation_available": bool(text),
            "modal_layers": [{"layer": b["layer"], "kind": b["kind"], "attrs": b["attrs"],
                              "text": " ".join(b["lines"])[:240]} for b in modals],
            "promo_hits": promo_hits, "countdown": countdown, "risk_hits": risk_hits,
            "risk_text": _snip(scope, MODAL_RISK_RE) if risk_hits else None,
            "promo_text": _snip(scope, PROMO_TEXT_RE) if promo_hits else None}
_READ_STOP = {"sync_required": BSK_OBSERVATION_STALE, "human_stopped": BSK_SESSION_ENDED,
              "session_ended": BSK_SESSION_ENDED, "permission_denied": BSK_PERMISSION_DENIED,
              "page_load_failed": BSK_PAGE_LOAD_FAILED}
_SYNC_STOP = {"sync_required": BSK_SYNC_FAILED, "human_stopped": BSK_SESSION_ENDED,
              "session_ended": BSK_SESSION_ENDED, "permission_denied": BSK_PERMISSION_DENIED,
              "page_load_failed": BSK_PAGE_LOAD_FAILED}


def probe_state_dependency(client: Any, session: str) -> dict[str, Any]:
    """Passive `bsk read` WITHOUT --context (tool.read is passive_read: consumes no strict context, renews nothing).

    A candidate is declared only if it matches exactly one node now; nothing is guessed. Reads only `exists`
    (the goods container's text would overflow read's byte budget).
    """
    tried: list[dict[str, Any]] = []
    for sel in SEARCH_STATE_DEPENDENCY_CANDIDATES:
        r = client.run(["read", "--session", session, "--selector", sel, "--max-nodes", "3",
                        "--fields-json", '[{"key":"exists","read":"exists"}]'], timeout=60)
        d = r.get("data") if isinstance(r.get("data"), dict) else {}
        items = d.get("items") if isinstance(d.get("items"), list) else None
        tried.append({"selector": sel, "ok": bool(r.get("ok")), "count": None if items is None else len(items),
                      "truncated": d.get("truncated"), "error": None if r.get("ok") else classify_bsk_failure(r)})
        if r.get("ok") and items is not None and len(items) == 1 and not d.get("truncated"):
            return {"selector": sel, "tried": tried}
    return {"selector": None, "tried": tried}


def _sync_summary(s: dict[str, Any]) -> dict[str, Any]:
    d = s.get("data") if isinstance(s.get("data"), dict) else {}
    return {"ok": bool(s.get("ok")), "context_id": s.get("context_id"), "observation_id": s.get("observation_id"),
            "control_policy": d.get("control_policy"), "kind": d.get("kind"), "tab_id": d.get("tab_id"),
            "mode": (d.get("state") or {}).get("mode") if isinstance(d.get("state"), dict) else None,
            "raw": s.get("raw")}


def _eval_summary(ev: dict[str, Any], value_ok: bool) -> dict[str, Any]:
    raw = ev.get("raw") if isinstance(ev.get("raw"), dict) else {}
    v = ev.get("value") if isinstance(ev.get("value"), dict) else {}
    out = {"ok": value_ok, "context_id": ev.get("context_id"), "observation_id": ev.get("observation_id"),
           "depends_on": ev.get("depends_on"), "cmd_flags": [a for a in (raw.get("cmd") or [])
                                                             if isinstance(a, str) and a.startswith("--")]}
    if value_ok:
        out.update({"host": v.get("host"), "data_sku_count": v.get("data_sku_count"),
                    "unique_ids": len(v.get("unique_ids") or []), "restriction_tip": v.get("restriction_tip")})
    else:
        out["error"] = classify_bsk_failure(raw)
        out["raw"] = raw  # the complete refusal (observed_change / observed_changes / recovery) as bsk printed it
    return out


def _dependency_target_error(err: dict[str, Any], dep: str | None) -> bool:
    """A declared dependency that BSK could not resolve (phase target, nothing sent)."""
    return bool(dep) and err.get("effect_state") in (None, "none") and err.get("category") == "failed"


def read_search_state(
    client: Any,
    session: str,
    *,
    query: str | None = None,
    policy: str = "strict",
    dependency: Any = PROBE_DEPENDENCY,
    quiet_ms: int = STATE_READ_QUIET_MS,
    promo_extra_ms: int = PROMO_EXTRA_WAIT_MS,
    poll_ms: int = PROMO_POLL_MS,
) -> dict[str, Any]:
    """Read-only EXTRACT_STATE_JS under strict shared control, with a BOUNDED recovery (at most 2 rounds).

    1. strict `cooperate sync` → context + observation (no context → control NOT obtained: BSK_SYNC_FAILED family);
       evaluate with that receipt (+ `--depends-on` when confirmed, else `--observation`). Success → no wait at all.
    2. only if refused with effect_state none and (cooperation_sync_required | unresolvable dependency):
       round 1: keep the refusal → wait 3 s → `cooperate wait` + `cooperate sync --policy strict --settle` (fresh
       receipt; a person in control / stopped task / moved tab stops here) → task-tab URL re-check (never navigates)
       → classify the new observation + refused changes (classify_page_interference):
         risk → pause as JD verification (restriction_tip; never waited out, nothing clicked);
         promo_modal → round 2 directly (no read while the popup is up);
         otherwise → ONE read with the new receipt; if refused and now a promo popup is confirmed → round 2.
       round 2 (confirmed ordinary promo popup only): poll every ~1.25 s — wait → settled resync → URL + state
       re-check — until no extra layer is left, then ONE read with that receipt. Deliberate waits per event never
       exceed 3 s + 5 s = 8 s; still up → PROMO_MODAL_TIMEOUT.
    Never resubmits an old receipt, never scrolls / navigates / clicks / closes anything, never --unverified.
    The script itself re-checks host / URL / login / verification text at execution time (unchanged).
    ``dependency``: PROBE_DEPENDENCY (passive read per attempt), a selector (already confirmed), or None.
    Returns {ok, value, stop_reason, error, recovered, dependency, attempts, recovery, restriction_tip}.
    """
    attempts: list[dict[str, Any]] = []
    t0 = time.monotonic()
    rec: dict[str, Any] = {"budget_ms": int(quiet_ms) + int(promo_extra_ms), "waits_ms": [], "wait_total_ms": 0,
                           "rounds": 0, "recovery_reads": 0, "page_states": [], "outcome": None}

    def _done(ok: bool, *, value: Any = None, stop: str | None = None, error: Any = None, recovered: bool = False,
              dep: str | None = None, outcome: str | None = None, restriction_tip: str | None = None
              ) -> dict[str, Any]:
        if rec["rounds"]:
            rec["outcome"] = outcome or ("recovered" if ok else (stop or "failed"))
            rec["elapsed_ms"] = int((time.monotonic() - t0) * 1000)
        return {"ok": ok, "value": value, "stop_reason": stop, "error": error, "recovered": recovered,
                "dependency": dep, "attempts": attempts, "recovery": rec if rec["rounds"] else None,
                "restriction_tip": restriction_tip}

    def _dep() -> str | None:
        if dependency != PROBE_DEPENDENCY:
            return dependency or None
        pr = probe_state_dependency(client, session)
        attempts.append({"stage": "dependency_probe", **pr})
        return pr["selector"]

    def _evaluate(ctx: Any, obs: Any, dep: str | None) -> tuple[bool, dict[str, Any], dict[str, Any]]:
        ev = eval_json(client, session, EXTRACT_STATE_JS, context_id=ctx, observation_id=obs,
                       cooperate_policy=policy, depends_on=[dep] if dep else None)
        v = ev.get("value")
        ok = bool(ev.get("ok")) and isinstance(v, dict) and bool(v)
        return ok, ev, (classify_bsk_failure(ev.get("raw") if isinstance(ev.get("raw"), dict) else None)
                        if not ok else {})

    def _wait(ms: int, stage: str) -> None:
        ms = max(0, min(int(ms), rec["budget_ms"] - rec["wait_total_ms"]))
        client.run(["wait-ms", str(ms)], timeout=max(15, ms // 1000 + 10))
        rec["waits_ms"].append(ms)
        rec["wait_total_ms"] += ms
        rec.setdefault("timeline", []).append({"stage": stage, "wait_ms": ms, "wait_total_ms": rec["wait_total_ms"],
                                               "elapsed_ms": int((time.monotonic() - t0) * 1000)})

    def _resync(stage: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Settled resync + task-tab check. Returns (ctl, stop_result_or_None); ctl['tab_kind'] is set."""
        ctl = establish_control(client, session, policy=policy, settle=True)
        attempts.append({"stage": stage, "ok": ctl.get("ok"), "stop_reason": ctl.get("stop_reason"),
                         "detail": ctl.get("detail"), "context_id": ctl.get("context_id"),
                         "observation_id": ctl.get("observation_id"), "tab_id": ctl.get("tab_id"),
                         "human_activity": ctl.get("human_activity"), "attempts": ctl.get("attempts")})
        if not ctl.get("ok"):
            return ctl, _done(False, stop=ctl.get("stop_reason") or BSK_SYNC_FAILED, error=ctl.get("error") or first_err)
        ctl["tab_kind"] = "target"
        if query is not None:
            tab = task_tab_info(client, session, ctl.get("tab_id"))
            kind = classify_task_url(tab.get("url"), query) if tab.get("ok") else None
            attempts.append({"stage": "task_tab_check", "ok": tab.get("ok"), "url": tab.get("url"),
                             "tab_id": tab.get("tab_id"), "kind": kind, "error": tab.get("error")})
            if not tab.get("ok"):
                return ctl, _done(False, stop=BSK_OBSERVATION_STALE, error=first_err, outcome="task_tab_unreadable")
            if kind not in ("target", "jd_other"):
                return ctl, _done(False, stop=BSK_TASK_TAB_CHANGED, error=first_err)
            ctl["tab_kind"] = kind
        return ctl, None

    def _page_state(stage: str, ctl: dict[str, Any], refusals: list[Any]) -> dict[str, Any]:
        ps = classify_page_interference(ctl.get("observation_text"), refusals)
        rec["page_states"].append({"after": stage, **ps})
        rec.setdefault("timeline", []).append({"stage": "page_state", "after": stage, "verdict": ps["verdict"],
                                               "elapsed_ms": int((time.monotonic() - t0) * 1000)})
        return ps

    def _risk_stop(ps: dict[str, Any]) -> dict[str, Any]:
        tip = "页面弹窗疑似京东验证/登录/访问限制：" + str(ps.get("risk_text") or ",".join(ps["risk_hits"]))[:120]
        return _done(False, stop=None, error=first_err, outcome="verification_like_modal", restriction_tip=tip)

    # --- first read
    s1 = cooperate_sync(client, session, policy=policy)
    attempts.append({"stage": "sync_1", **_sync_summary(s1)})
    first_err: dict[str, Any] | None = None
    first_raw: Any = None
    dep1: str | None = None
    if s1.get("ok"):
        dep1 = _dep()
        ok, ev, err = _evaluate(s1["context_id"], s1.get("observation_id"), dep1)
        attempts.append({"stage": "evaluate_1", **_eval_summary(ev, ok)})
        if ok:
            return _done(True, value=ev["value"], dep=dep1)
        first_err, first_raw = err, ev.get("raw")
        recoverable = err.get("effect_state") in (None, "none") and (
            err.get("category") == "sync_required" or _dependency_target_error(err, dep1))
        if not recoverable:
            return _done(False, stop=_READ_STOP.get(err.get("category") or ""), error=err, dep=dep1)
    else:
        err = classify_bsk_failure(s1.get("raw") if isinstance(s1.get("raw"), dict) else None)
        first_err = err
        if not (err.get("category") == "sync_required" and err.get("effect_state") in (None, "none")):
            return _done(False, stop=_SYNC_STOP.get(err.get("category") or "", BSK_SYNC_FAILED), error=err)

    # --- round 1: 3 s, settled resync, one read
    rec["rounds"] = 1
    _wait(quiet_ms, "quiet_wait")
    ctl, stop = _resync("resync")
    if stop:
        return stop
    ps = _page_state("resync", ctl, [first_raw] if first_raw else [])
    if ps["verdict"] == "risk":
        return _risk_stop(ps)
    dep_skip = _dependency_target_error(first_err or {}, dep1)
    promo = ps["verdict"] == "promo_modal" and ctl["tab_kind"] == "target"
    last_err: dict[str, Any] = first_err or {}
    dep2: str | None = None
    if not promo:
        dep2 = None if dep_skip else _dep()
        ok, ev, err = _evaluate(ctl["context_id"], ctl.get("observation_id"), dep2)
        rec["recovery_reads"] += 1
        attempts.append({"stage": "evaluate_2", **_eval_summary(ev, ok)})
        if ok:
            return _done(True, value=ev["value"], recovered=True, dep=dep2)
        last_err = err
        if not (err.get("category") == "sync_required" and err.get("effect_state") in (None, "none")):
            return _done(False, stop=_READ_STOP.get(err.get("category") or "", BSK_OBSERVATION_STALE), error=err,
                         dep=dep2)
        ps = _page_state("evaluate_2", ctl, [ev.get("raw")])
        if ps["verdict"] == "risk":
            return _risk_stop(ps)
        if not (ps["verdict"] == "promo_modal" and ctl["tab_kind"] == "target"):
            # no popup that can be confirmed as ordinary promo: the page itself kept changing (or unknown layer)
            return _done(False, stop=BSK_OBSERVATION_STALE, error=err, dep=dep2,
                         outcome="stale_" + ps["verdict"])

    # --- round 2: confirmed ordinary promo popup — poll until it is gone, within the remaining budget
    rec["rounds"] = 2
    rec["promo_text"] = ps.get("promo_text")
    while rec["wait_total_ms"] < rec["budget_ms"]:
        _wait(min(int(poll_ms), rec["budget_ms"] - rec["wait_total_ms"]), "promo_wait")
        ctl, stop = _resync("promo_resync")
        if stop:
            return stop
        ps = _page_state("promo_resync", ctl, [])
        if ps["verdict"] == "risk":
            return _risk_stop(ps)
        if ps["verdict"] in ("promo_modal", "modal_unknown") and ctl["tab_kind"] == "target":
            continue  # the confirmed popup (or its layer) is still up: keep waiting, touch nothing
        # popup gone (or JD redirected: the read's own login / verification checks take over) → one read
        dep3 = None if dep_skip else _dep()
        ok, ev, err = _evaluate(ctl["context_id"], ctl.get("observation_id"), dep3)
        rec["recovery_reads"] += 1
        attempts.append({"stage": "evaluate_3", **_eval_summary(ev, ok)})
        if ok:
            return _done(True, value=ev["value"], recovered=True, dep=dep3, outcome="recovered_after_promo_wait")
        if not (err.get("category") == "sync_required" and err.get("effect_state") in (None, "none")):
            return _done(False, stop=_READ_STOP.get(err.get("category") or "", BSK_OBSERVATION_STALE), error=err,
                         dep=dep3)
        ps = _page_state("evaluate_3", ctl, [ev.get("raw")])
        if ps["verdict"] == "risk":
            return _risk_stop(ps)
        return _done(False, stop=PROMO_MODAL_TIMEOUT if ps["promo_hits"] else BSK_OBSERVATION_STALE, error=err,
                     dep=dep3, outcome="refused_after_promo_wait")
    return _done(False, stop=PROMO_MODAL_TIMEOUT, error=last_err, dep=dep2, outcome="promo_modal_still_up")


SCROLL_LABELS = frozenset({"evaluate:SCROLL_STEP", "evaluate:SCROLL_TO_NEXT", "evaluate:MARK_NEXT",
                           "evaluate:SCROLL_JUMP", "evaluate:SCROLL_TOP", "evaluate:MARK_NEXT_FAST",
                           "evaluate:inline_scroll", "scroll-to", "scroll", "wheel"})
_LABELED_SCRIPTS = ("EXTRACT_STATE_JS", "SCROLL_STEP_JS", "SCROLL_TO_NEXT_JS", "MARK_NEXT_JS",
                    "SCROLL_JUMP_JS", "SCROLL_TOP_JS", "MARK_NEXT_FAST_JS")


def command_label(args: list[str]) -> str:
    if not args:
        return ""
    if args[0] in ("cooperate", "session", "tab", "extract"):
        return " ".join(args[:2])
    if args[0] == "evaluate":
        expr = next((a for a in args[1:] if not a.startswith("--") and len(a) > 40), "")
        for name in _LABELED_SCRIPTS:
            if expr and expr == globals().get(name):
                return "evaluate:" + name[:-3]
        return "evaluate:inline_scroll" if ("scrollBy" in expr or "scrollIntoView" in expr) else "evaluate:inline"
    return args[0]


# v4.2.3-p5 (P5-0): every issued command falls into exactly one cost category (performance statistics only).
PERF_CATEGORIES = ("sync", "coop_wait", "dom_extract", "scroll", "turn_action", "wait", "wait_element",
                   "passive_read", "navigation", "session", "screenshot", "other")


def command_category(label: str) -> str:
    if label == "cooperate sync":
        return "sync"
    if label == "cooperate wait":
        return "coop_wait"
    if label == "evaluate:EXTRACT_STATE":
        return "dom_extract"
    if label in ("evaluate:MARK_NEXT", "evaluate:MARK_NEXT_FAST", "click"):
        return "turn_action"  # locate / click the visible 「下一页」 control
    if label in SCROLL_LABELS:
        return "scroll"
    if label == "wait-ms":
        return "wait"
    if label == "wait-for-element":
        return "wait_element"
    if label == "read":
        return "passive_read"
    if label in ("navigate", "tab list", "tab borrow", "request-help"):
        return "navigation"
    if label in ("session start", "session stop", "status", "doctor", "browsers"):
        return "session"
    if label == "screenshot":
        return "screenshot"
    return "other"


class RecordingClient:
    """Pass-through BSK client that keeps a log of every command actually issued (evidence).

    v4.2.3-p5 (P5-0): each entry also carries its duration (ms), cost category and the caller's current phase
    (``set_phase``: open_search / resume_walk / page:N / turn:N / session). ``log`` is kept complete in memory for the
    whole invocation (one segment, a few hundred entries); what is written to disk is capped elsewhere, while
    ``counters()`` always covers every command. Recording never changes what is sent to BrowserSkill.
    """

    def __init__(self, inner: Any):
        self.inner = inner
        self.exe = getattr(inner, "exe", None)
        self.log: list[dict[str, Any]] = []
        self.phase = "session"

    def set_phase(self, phase: str) -> None:
        self.phase = str(phase)

    def run(self, args: list[str], *, timeout: int = 120) -> dict[str, Any]:
        at = utc_iso_now()
        t0 = time.monotonic()
        res = self.inner.run(args, timeout=timeout)
        ms = int((time.monotonic() - t0) * 1000)
        flags = [a for a in args if a in ("--context", "--observation", "--depends-on", "--settle", "--unverified")]
        label = command_label(args)
        self.log.append({"at_utc": at, "cmd": label, "flags": flags, "ok": bool(res.get("ok")),
                         "exit_code": res.get("exit_code"), "ms": ms, "cat": command_category(label),
                         "phase": self.phase})
        return res

    def scrolls_issued(self) -> int:
        return sum(1 for e in self.log if e["cmd"] in SCROLL_LABELS)

    def counters(self, entries: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        return summarize_command_entries(self.log if entries is None else entries)


def summarize_command_entries(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Complete counts / durations of recorded commands (no cap): totals, per category, per label."""
    by_cat: dict[str, dict[str, int]] = {}
    by_label: dict[str, dict[str, int]] = {}
    for e in entries:
        cat = e.get("cat") or command_category(str(e.get("cmd") or ""))
        for key, bucket in ((cat, by_cat), (str(e.get("cmd") or ""), by_label)):
            b = bucket.setdefault(key, {"n": 0, "ms": 0, "failed": 0})
            b["n"] += 1
            b["ms"] += int(e.get("ms") or 0)
            b["failed"] += 0 if e.get("ok") else 1
    return {"calls": len(entries), "ms": sum(int(e.get("ms") or 0) for e in entries),
            "failed": sum(1 for e in entries if not e.get("ok")),
            "settled_syncs": sum(1 for e in entries if e.get("cmd") == "cooperate sync" and "--settle" in (e.get("flags") or [])),
            "by_category": by_cat, "by_label": by_label}


def stop_session_verified(client: Any, session_id: str | None, *, agent_window_id: Any = None) -> dict[str, Any]:
    """`session stop` + read-only verification. Window closing itself is not observable from the CLI."""
    if not session_id:
        return {"ok": True, "skipped": True, "close_ok": True}
    res = stop_session(client, session_id)
    st = client.run(["status"], timeout=60)
    sd = st.get("data") if isinstance(st.get("data"), dict) else {}
    sessions = sd.get("sessions") if isinstance(sd.get("sessions"), list) else None
    listed = None if sessions is None else any(
        isinstance(s, dict) and str(s.get("session_id") or s.get("id") or "") == str(session_id) for s in sessions)
    tabs = client.run(["tab", "list", "--scope", "agent", "--session", str(session_id)], timeout=60)
    ok = bool(res.get("ok"))
    cleanup = ("session_ended_agent_window_released" if ok and listed is False else
               "session_still_listed" if listed else "stop_failed" if not ok else "unverified_status_unreadable")
    return {"ok": ok, "session_id": session_id, "agent_window_id": agent_window_id, "stop_raw": res,
            "status_after_ok": bool(st.get("ok")), "session_listed_after_stop": listed,
            "tab_list_after_stop": {"ok": bool(tabs.get("ok")), "error": None if tabs.get("ok") else classify_bsk_failure(tabs)},
            "agent_window_cleanup": cleanup, "close_ok": ok and listed is not True,
            "note": "session stop 由 BrowserSkill 关闭未被用户操作过的 Agent Window；CLI 无法直接观测窗口，此处以会话已不在 status 列表为准",
            "recorded_at_utc": utc_iso_now()}


def start_session(client: BskClient, browser: str, *, focus: bool = False) -> dict[str, Any]:
    start = client.run(
        [
            "session", "start", "--focus" if focus else "--no-focus",
            "--browser", str(browser), "--name", "priceradar-collect-all",
        ]
    )
    data = start.get("data")
    session_id = None
    if isinstance(data, dict):
        session_id = data.get("session_id") or data.get("id") or data.get("session")
    return {"ok": bool(start.get("ok") and session_id), "session_id": session_id, "raw": sanitize(start)}


def stop_session(client: BskClient, session_id: str | None) -> dict[str, Any]:
    if not session_id:
        return {"ok": True, "skipped": True}
    return sanitize(client.run(["session", "stop", session_id]))


def _open_fail(stop: str, detail: Any, session_id: str, evidence: dict[str, Any], raw: Any = None,
               bsk_error: dict[str, Any] | None = None) -> dict[str, Any]:
    """Structured open_search failure: the caller must not scroll, extract or count anything."""
    return {"ok": False, "reason": "navigate_failed", "stop_reason": stop,
            "stop_reason_zh": BSK_CONTROL_STOP_ZH.get(stop, stop), "detail": detail, "bsk_error": bsk_error,
            "session_id": session_id, "evidence": sanitize(evidence), "raw": sanitize(raw)}


def open_search(
    client: BskClient,
    session_id: str,
    query: str,
    *,
    reuse_search_tab: bool = True,
    cooperate_policy: str = "strict",
) -> dict[str, Any]:
    """Put the session's task tab on this query's JD search page, or return ok=False with a BSK stop_reason.

    First navigation follows the official bootstrap (context-free navigate of the untouched initial tab). If
    BrowserSkill refuses it (cooperation_sync_required) or the call times out, recover_navigation() runs the
    bounded wait → sync → inspect → at-most-one-navigate path. Nothing is retried blindly.
    """
    reused = False
    evidence: dict[str, Any] = {}
    if reuse_search_tab:
        tabs = client.run(["tab", "list", "--scope", "user", "--session", session_id])
        tab_items = tabs.get("data")
        if isinstance(tab_items, dict):
            tab_items = tab_items.get("tabs") or tab_items.get("items") or []
        if isinstance(tab_items, list):
            q_compact = query.replace(" ", "")
            for t in tab_items:
                if not isinstance(t, dict):
                    continue
                url = str(t.get("url") or "")
                title = str(t.get("title") or "")
                tid = t.get("id") or t.get("tab_id")
                if tid and "search.jd.com" in url and (
                    "B913A" in url or "B913A" in title or "清风" in title or q_compact[:4] in url
                ):
                    br = client.run(
                        ["tab", "borrow", str(tid), "--session", session_id],
                        timeout=90,
                    )
                    if br.get("ok"):
                        reused = True
                        break
    if not reused:
        url = search_url_for(query)
        before = task_tab_info(client, session_id)
        evidence["task_tab_before"] = {k: before[k] for k in ("ok", "url", "title", "tab_id", "tab_count", "error")}
        evidence["task_tab_before"]["kind"] = classify_task_url(before.get("url"), query) if before.get("ok") else None
        nav = client.run(["navigate", url, "--session", session_id], timeout=90)
        evidence["initial_navigate"] = {"ok": bool(nav.get("ok")), "raw": sanitize(nav)}
        if nav.get("ok") and _navigate_error_text(nav):
            return _open_fail(BSK_PAGE_LOAD_FAILED, f"navigate error_text={_navigate_error_text(nav)}",
                              session_id, evidence, nav)
        if not nav.get("ok"):
            err = classify_bsk_failure(nav)
            evidence["initial_navigate"]["error"] = err
            if err["category"] not in ("sync_required", "timeout"):
                return _open_fail(_CATEGORY_STOP.get(err["category"], BSK_NAVIGATION_FAILED), err.get("message"),
                                  session_id, evidence, nav, err)
            rec = recover_navigation(client, session_id, url, query, first_failure=err, policy=cooperate_policy)
            evidence["recovery"] = rec
            if not rec.get("ok"):
                return _open_fail(rec["stop_reason"], rec.get("detail"), session_id, evidence, nav, err)
            evidence["recovered"] = {"navigated": rec.get("navigated"), "already_on": rec.get("already_on")}
    client.run(
        [
            "wait-for-element",
            "--session",
            session_id,
            "--selector",
            "[data-sku]",
            "--state",
            "visible",
            "--timeout",
            "25s",
        ],
        timeout=40,
    )
    client.run(["wait-ms", "800"], timeout=10)
    # v4.2.3-p1: read-only first state read with one bounded settled resync (see read_search_state). The navigate
    # above is never repeated here; nothing is scrolled.
    rs = read_search_state(client, session_id, query=query, policy=cooperate_policy)
    evidence["state_read"] = {"ok": rs["ok"], "recovered": rs["recovered"], "dependency": rs["dependency"],
                              "stop_reason": rs["stop_reason"], "recovery": rs.get("recovery"),
                              "restriction_tip": rs.get("restriction_tip"), "attempts": rs["attempts"]}
    v = rs["value"] if rs["ok"] and isinstance(rs.get("value"), dict) else {}
    if not rs["ok"] and rs.get("restriction_tip") and not rs.get("stop_reason"):
        v = {"restriction_tip": rs["restriction_tip"]}  # verification-like layer → existing JD restriction pause
    if not rs["ok"]:
        # A control refusal here is a BrowserSkill stop, never an empty result list.
        err = rs.get("error") or {}
        evidence["first_state_read"] = {"ok": False, "error": err}
        ctl_stop = rs.get("stop_reason")
        if ctl_stop:
            last_eval = next((a for a in reversed(rs["attempts"]) if a.get("stage", "").startswith("evaluate")), {})
            resynced = any(a.get("stage") == "resync" for a in rs["attempts"])
            if ctl_stop == PROMO_MODAL_TIMEOUT:
                what = (f"已取得控制权，但京东促销弹窗在 {(rs.get('recovery') or {}).get('wait_total_ms')} 毫秒有限等待内"
                        "未自然消失（未点击、未关闭）")
            elif ctl_stop == BSK_OBSERVATION_STALE:
                what = "已取得控制权，但搜索页状态读取在重新同步后仍被拒绝" if resynced else "搜索页状态读取被拒绝"
            elif ctl_stop in (BSK_SYNC_FAILED, BSK_HUMAN_CONTROL, BSK_SESSION_ENDED):
                what = "搜索页状态读取前未取得控制权"
            else:
                what = "搜索页状态读取失败"
            return _open_fail(ctl_stop, f"{what}：{err.get('message')}", session_id, evidence,
                              last_eval.get("raw"), err)
    host = str(v.get("host") or "")
    url = str(v.get("url") or "")
    login_required = "passport.jd.com" in host or "/login" in url.lower()
    tip = risk_tip_from_state(v) if not login_required else v.get("restriction_tip")
    if login_required and not tip:
        tip = "LOGIN_REQUIRED:passport.jd.com"
    return {
        "ok": True,
        "reused_tab": reused,
        "state": v,
        "restriction_tip": tip,
        "login_required": login_required,
        "page_hint": v.get("current_page_hint"),
        "session_id": session_id,
        "evidence": sanitize(evidence),
    }


def screenshot(client: BskClient, session_id: str, out: Path) -> str | None:
    out.parent.mkdir(parents=True, exist_ok=True)
    res = client.run(
        ["screenshot", "--session", session_id, "--out", str(out)],
        timeout=60,
    )
    return str(out) if res.get("ok") and out.exists() else None
