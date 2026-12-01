#!/usr/bin/env python3
"""
Render weekly market reports as standalone, crawler-visible HTML pages.

Why (2026-08-29): AdSense rejected the site for "low value content" — its
reviewer, like any crawler, saw only the SPA's empty HTML shell. The reports
are the site's original editorial, but they lived as JSON behind the API and
rendered client-side. This writes each report as a complete, self-contained
HTML document that Caddy serves directly at /reports/{slug} (file-first, SPA
fallback), so the content exists without JavaScript.

Runs in two places:
  trainer (Fridays, aws_model_run.sh):  report_pages.py --db  -> scp to prod
  anywhere (backfill):                  report_pages.py --api -> static-content/

The page embeds its own compact stylesheet (dark palette mirroring the site);
the report bodies' inline SVGs already carry hard color fallbacks.
"""

import argparse
import html
import json
import os
import re
import sqlite3
import sys
import urllib.request
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _paths import DATA_DIR as BASE
from static_nav import (nav_html, nav_css, cta_html, next_css, promo_html, first_game_js,
                        CTA_CSS, NAV_JS, FONT_LINKS)

from _paths import PRED_DB
DEFAULT_OUT = os.path.join(BASE, "..", "tcg-predictor", "static-content", "reports")
SITE = "https://cardstock.guide"

# AdSense is OFF until the site is approved (2026-10-29): the loader costs
# about 250 KB and three third-party connections on every page view and
# earns nothing while the application is rejected. Flip to True after
# approval; the client app has the same switch in lib/adsense.ts.
ADSENSE_ENABLED = False
ADS = ('<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=ca-pub-3270328826867583" crossorigin="anonymous"></script>' if ADSENSE_ENABLED else "")

CSS = """
:root{--bg:#101623;--panel:#161e2e;--text:#e6ebf4;--text-muted:#8b96ad;
--border:#2e3a52;--brand:#3d7dca;--report-up:#4caf7d;--report-down:#e05c5c;
--accent:#c678dd}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);
font:16px/1.6 -apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif}
.wrap{max-width:760px;margin:0 auto;padding:24px 16px 48px}
a{color:var(--brand);text-decoration:none}a:hover{text-decoration:underline}
header.site{display:flex;gap:16px;align-items:baseline;border-bottom:1px solid var(--border);
padding-bottom:12px;margin-bottom:20px}header.site .logo{font-weight:800;font-size:19px;color:var(--text)}
header.site nav{display:flex;gap:14px;font-size:14px}
h1{font-size:26px;line-height:1.25;margin:8px 0 4px}
h2{font-size:19px;margin:40px 0 14px}h3{font-size:16.5px;margin:30px 0 10px}
p{margin:15px 0}ul{margin:15px 0}li{margin:6px 0}
.published{color:var(--text-muted);font-size:13.5px;margin:0 0 18px}
.report-lede{color:var(--text-muted);font-size:17px}
.report-note{color:var(--text-muted);font-size:13.5px;border-left:3px solid var(--border);
padding-left:10px}
.report-trendline{margin:8px 0}
.report-up{color:var(--report-up)}.report-down{color:var(--report-down)}
.report-table{width:100%;border-collapse:collapse;font-size:14.5px;margin:15px 0}
.report-table th{text-align:left;color:var(--text-muted);font-weight:600;font-size:13px}
.report-table th,.report-table td{padding:6px 10px 6px 0;border-bottom:1px solid var(--border)}
.report-chart{display:block;margin:20px 0}
/* Each chart is drawn twice (market_report.phone_twin, 2026-12-01): the wide
   drawing, and a narrow one whose type lands near 11 px on a phone. */
.report-narrow{display:none}
@media (max-width:640px){svg.report-chart--wide{display:none}.report-narrow{display:block}
.report-narrow .report-chart,.report-narrow .report-compare-chart{width:100%}
.report-compare-row .report-narrow{grid-column:1/-1}}
.report-hero-svg{display:block;width:100%;height:auto;border-radius:12px;margin:0 0 18px;
border:1px solid var(--border)}
/* Hero interactivity: the pointed-at card lifts out of the fan, the rest
   step back, and whatever is hovered names itself in the picture. */
.report-hero-card,.report-hero-bar{cursor:pointer}
.report-hero-cardname,.report-hero-barvalue{opacity:0;transition:opacity .15s ease}
.report-hero-svg .report-hero-card{transition:opacity .15s ease,filter .15s ease}
.report-hero-svg:hover .report-hero-card{opacity:.4}
.report-hero-svg .report-hero-card:hover{opacity:1;
filter:drop-shadow(0 8px 20px rgba(255,203,5,.45))}
.report-hero-card:hover .report-hero-cardname{opacity:1}
.report-hero-svg a:hover .report-hero-bar{opacity:.8}
.report-hero-svg a:hover .report-hero-barvalue{opacity:1}
.report-game-sec{border:1px solid var(--border);border-radius:10px;padding:0 15px;margin:10px 0}
.report-game-sec summary{display:flex;align-items:center;gap:10px;min-height:38px;
cursor:pointer;list-style:none;font-size:16.5px}
.report-game-sec summary::-webkit-details-marker{display:none}
.report-game-sec summary::before{content:'▸';color:var(--text-muted);transition:transform .15s}
.report-game-sec[open] summary::before{transform:rotate(90deg)}
.report-game-teaser{margin-left:auto;color:var(--text-muted);font-size:12px;white-space:nowrap}
.report-game-sec > :last-child{margin-bottom:15px}
.report-model-corner{background:#1c2438;border:1px solid var(--border);
border-left:4px solid #ffcb05;border-radius:10px;padding:2px 18px 6px;margin:40px 0}
.report-model-corner h2{margin:14px 0 10px}
.card-peek{position:fixed;z-index:1000;width:240px;pointer-events:none;
opacity:0;transition:opacity .12s ease}
.card-peek--on{opacity:1}
.card-peek img{display:block;width:100%;border-radius:12px;
border:1px solid var(--border);background:var(--panel);
box-shadow:0 12px 30px rgba(0,0,0,.5)}
svg{max-width:100%;height:auto}
/* Per-game articles (2026-11-06): card-art tiles and picture captions. */
.report-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px;margin:20px 0 10px}
.report-card{display:flex;flex-direction:column;gap:6px;color:var(--text);text-decoration:none}
.report-card:hover{text-decoration:none}.report-card:hover .report-card-name{text-decoration:underline}
.report-card img{display:block;width:100%;aspect-ratio:5/7;object-fit:cover;border-radius:6%/4.3%;
border:1px solid var(--border);background:var(--panel)}
.report-card img[src*="/sorcery/"]{border-radius:10%/7.2%}
.report-card-name{font-size:13px;line-height:1.3;display:-webkit-box;-webkit-line-clamp:2;
-webkit-box-orient:vertical;overflow:hidden}
.report-card-meta{font-family:ui-monospace,Menlo,monospace;font-size:12px;color:var(--text-muted)}
.report-caption{margin:-6px 0 24px;color:var(--text-muted);font-size:13px}
@media (max-width:540px){.report-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
/* Chase cards beside the earlier cards most like them (2026-11-10). */
.report-compare{display:flex;flex-direction:column;gap:12px;margin:18px 0 10px}
.report-compare-row{display:grid;grid-template-columns:88px minmax(0,1fr);gap:16px;align-items:start;
padding:14px;border:1px solid var(--border);border-radius:12px;background:rgba(255,255,255,.025)}
.report-picker{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:16px;margin:18px 0 10px;padding:16px;border:1px solid var(--border);border-radius:12px;background:rgba(255,255,255,.025)}
.report-picker-list{max-height:420px;overflow-y:auto;overscroll-behavior:contain;display:flex;flex-direction:column}
.report-picker-item{display:grid;grid-template-columns:minmax(0,1fr) auto auto;gap:10px;align-items:baseline;padding:9px 10px;border-left:3px solid transparent;border-bottom:1px solid var(--border);color:var(--text);text-decoration:none;cursor:pointer}
.report-picker-item:hover{background:rgba(255,255,255,.04);text-decoration:none}
.report-picker-item.report-picker-on{border-left-color:#ffcb05;background:rgba(255,203,5,.08)}
.report-picker-item .report-picker-detail{display:none}
.report-picker-name{min-width:0;line-height:1.3}
.report-picker-price,.report-picker-move{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.85em;color:var(--text-muted);text-align:right}
.report-picker-move{min-width:4.5em}
/* The picked card (2026-12-01): its art with the name and price beside it,
   then the facts across the panel's whole width. The facts used to share the
   narrow column beside the art, where "World Convergence" ran 21 px past the
   panel's border and a date broke in two. */
.report-picker-view{order:2;display:grid;grid-template-columns:120px minmax(0,1fr);column-gap:16px;align-content:start}
.report-picker-view img{grid-row:1 / span 2;display:block;width:120px;aspect-ratio:5/7;object-fit:cover;border-radius:6%/4.3%;border:1px solid var(--border)}
.report-picker-info{display:contents}
.report-picker-title{display:block;align-self:end;font-weight:600;line-height:1.3;overflow-wrap:break-word;min-width:0}
.report-picker-big{display:block;align-self:start;margin:6px 0 2px;font-size:1.6em;font-weight:700;color:#ffcb05}
.report-picker-facts{grid-column:1/-1;display:grid;grid-template-columns:auto minmax(0,1fr);gap:3px 14px;margin:14px 0 12px;font-size:.9em}
.report-picker-facts span{min-width:0;overflow-wrap:break-word}
.report-picker-key{color:var(--text-muted)}
.report-picker-open{grid-column:1/-1;justify-self:start;display:inline-block;padding:7px 14px;border:1px solid #ffcb05;border-radius:999px;color:#ffcb05;font-weight:600;text-decoration:none;white-space:nowrap}
@media (max-width:760px){.report-picker{grid-template-columns:minmax(0,1fr)}.report-picker-view{order:-1;grid-template-columns:104px minmax(0,1fr)}.report-picker-view img{width:104px}.report-picker-list{max-height:320px}}
@media (min-width:641px){.report-compare-row--solo .report-compare-card{grid-row:1 / span 2}.report-compare-row--solo .report-compare-chart{grid-column:2;margin-top:0}}
.report-compare-card,.report-compare-peer{display:flex;flex-direction:column;gap:4px;color:var(--text);text-decoration:none}
.report-compare-card:hover,.report-compare-peer:hover{text-decoration:none}
.report-compare-card:hover .report-compare-name,.report-compare-peer:hover .report-compare-peer-name{text-decoration:underline}
.report-compare-card img{display:block;width:88px;aspect-ratio:5/7;object-fit:cover;border-radius:6%/4.3%;
border:1px solid var(--border);background:var(--panel)}
.report-compare-name{font-size:13px;line-height:1.3}
.report-compare-meta,.report-compare-peer-meta,.report-compare-label{font-family:ui-monospace,Menlo,monospace;
font-size:11.5px;color:var(--text-muted)}
.report-compare-label{display:block;letter-spacing:.06em;text-transform:uppercase;margin-bottom:6px}
.report-compare-like{min-width:0}
.report-compare-peer{flex-direction:row;align-items:center;gap:10px;padding:6px 0;border-top:1px solid var(--border)}
.report-compare-peer:first-of-type{border-top:0}
.report-compare-peer img{display:block;width:34px;aspect-ratio:5/7;object-fit:cover;border-radius:6%/4.3%;
border:1px solid var(--border);background:var(--panel);flex:none}
.report-compare-peer img[src*="/sorcery/"],.report-compare-card img[src*="/sorcery/"]{border-radius:10%/7.2%}
.report-compare-peer-text{display:flex;flex-direction:column;gap:2px;min-width:0}
.report-compare-peer-name{font-size:13px;line-height:1.25}
.report-compare-swatch-own,.report-compare-swatch-a,.report-compare-swatch-b,.report-compare-swatch-c{display:inline-block;
width:14px;height:0;border-top:2px solid var(--text-muted);vertical-align:middle;margin:0 7px 2px 0}
.report-compare-swatch-own{border-top-color:#ffcb05}.report-compare-swatch-a{border-top-color:#7aa7e6}
.report-compare-swatch-b{border-top-color:#e08a7a}.report-compare-swatch-c{border-top-color:#6cc3b8}
.report-compare-chart{grid-column:1/-1;display:block;width:100%;height:auto;margin-top:2px}
/* Articles written before 2026-11-10 still carry the small spark; it keeps its own row. */
.report-compare-spark{grid-column:1/-1;display:block;width:240px;max-width:100%;height:auto}
@media (max-width:640px){.report-compare-row{grid-template-columns:72px minmax(0,1fr)}
.report-compare-card img{width:72px}
/* SVG text is in viewBox units, so phone widths need bigger numbers to read at the same size */
.report-compare-tick{font-size:15px}.report-compare-num{font-size:16px}
/* ...which is for the wide drawing an older article has alone. The phone drawing
   (market_report.phone_twin) is laid out for the type it names: 11 and 12 units. */
.report-narrow .report-compare-tick{font-size:11px}.report-narrow .report-compare-num{font-size:12px}}
@media (max-width:480px){.report-table{font-size:12px}
.report-table th,.report-table td{padding-right:5px}}
footer.site{border-top:1px solid var(--border);margin-top:36px;padding-top:14px;
color:var(--text-muted);font-size:13.5px}
"""


# Chart draw-in (2026-10-09): the static pages are what humans get on any
# direct load or refresh (Caddy serves /reports/* file-first), so they carry
# the same animation the SPA has — bars grow out of the zero line, lines
# trace, value labels fade in — as a dependency-free inline script.
# IntersectionObserver instead of scroll math: a chart inside a closed
# <details> has no boxes so it simply never intersects until opened, and
# page-length changes from toggling dropdowns can't leave positions stale.
# First-party page-view beacon, the same ping the app sends from
# client/src/lib/pageview.ts (2026-11-06): these static pages are what a
# shared link lands on (Caddy serves them file-first), and without the ping
# every click from a Reddit post or a search result was invisible to
# deploy/traffic.sh. Caddy answers /px itself with 204; the path, the outside
# referrer and any utm tags ride along, nothing else.
PX = ('<script>(function(){try{var q=new URLSearchParams({p:location.pathname});'
      'var r=document.referrer;if(r&&r.indexOf(location.host)<0)q.set("r",r);'
      'var u=location.search.match(/utm_[a-z]+=[^&]+/g);if(u)q.set("u",u.join("&"));'
      'fetch("/px?"+q.toString(),{method:"GET",keepalive:true,cache:"no-store"})'
      '.catch(function(){})}catch(e){}})()</script>')

JS = """
(function () {
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  var ease = function (t) { return 1 - Math.pow(1 - t, 3); };
  function tween(dur, step) {
    var t0 = null;
    requestAnimationFrame(function frame(now) {
      if (t0 === null) t0 = now;
      var p = Math.min((now - t0) / dur, 1);
      step(ease(p));
      if (p < 1) requestAnimationFrame(frame);
    });
  }
  var charts = [].slice.call(document.querySelectorAll('svg.report-chart'));
  charts.forEach(function (svg) {
    // Hide the marks up front (runs pre-paint, so nothing flashes). Bars are
    // anchored to the zero line when the chart has one; original geometry is
    // stashed in data- attributes. Static labels (text-anchor="end") and the
    // caption stay visible; value/series labels fade in with the marks.
    var zero = svg.querySelector('line');
    var zx = zero ? zero.getAttribute('x1') : null;
    [].forEach.call(svg.querySelectorAll('rect'), function (r) {
      r.dataset.x = r.getAttribute('x');
      r.dataset.w = r.getAttribute('width');
      r.setAttribute('x', zx === null ? r.dataset.x : zx);
      r.setAttribute('width', 0);
    });
    [].forEach.call(svg.querySelectorAll('polyline'), function (l) {
      var len = 0;
      try { len = l.getTotalLength(); } catch (e) {}
      if (!len) return;
      l.dataset.len = len;
      l.style.strokeDasharray = len;
      l.style.strokeDashoffset = len;
    });
    [].forEach.call(svg.querySelectorAll('text'), function (t) {
      if (t.getAttribute('text-anchor') === 'end' ||
          (t.getAttribute('class') || '').indexOf('report-chart-title') >= 0) return;
      t.style.opacity = 0;
      t.dataset.fade = 1;
    });
  });
  function reveal(svg) {
    [].forEach.call(svg.querySelectorAll('rect'), function (r) {
      var x = parseFloat(r.dataset.x), w = parseFloat(r.dataset.w);
      var zx = x, zero = svg.querySelector('line');
      if (zero) zx = parseFloat(zero.getAttribute('x1'));
      tween(600, function (p) {
        r.setAttribute('x', zx + (x - zx) * p);
        r.setAttribute('width', w * p);
      });
    });
    [].forEach.call(svg.querySelectorAll('polyline'), function (l) {
      var len = parseFloat(l.dataset.len || 0);
      if (!len) return;
      tween(900, function (p) { l.style.strokeDashoffset = len * (1 - p); });
    });
    setTimeout(function () {
      [].forEach.call(svg.querySelectorAll('text'), function (t) {
        if (!t.dataset.fade) return;
        tween(350, function (p) { t.style.opacity = p; });
      });
    }, 350);
  }
  var io = new IntersectionObserver(function (entries) {
    entries.forEach(function (e) {
      if (!e.isIntersecting) return;
      io.unobserve(e.target);
      reveal(e.target);
    });
  }, { rootMargin: '0px 0px -12% 0px' });
  charts.forEach(function (svg) { io.observe(svg); });
})();

// Hover card preview: hovering a card link floats that card's art beside
// the cursor (pointer devices only; shown once the image loads). Card links
// are /catalog/{game}/{id}; art lives on the public image CDN (the same
// one the API's own responses point at).
(function () {
  if (!matchMedia('(hover: hover)').matches) return;
  var peek = document.createElement('div');
  peek.className = 'card-peek';
  var img = document.createElement('img');
  img.alt = '';
  peek.appendChild(img);
  document.body.appendChild(peek);
  var current = '';
  function place(e) {
    var w = peek.offsetWidth || 244, h = peek.offsetHeight || 344;
    var x = e.clientX + 16, y = e.clientY + 16;
    if (x + w > innerWidth - 8) x = e.clientX - w - 16;
    if (y + h > innerHeight - 8) y = Math.max(8, innerHeight - h - 8);
    peek.style.left = x + 'px';
    peek.style.top = y + 'px';
  }
  function linkOf(t) {
    var a = t && t.closest ? t.closest('a[href*="/catalog/"]') : null;
    // The hero shows the card full size and names it already; a floating
    // copy on top of it is just clutter.
    return a && a.closest('.report-hero-svg') ? null : a;
  }
  document.addEventListener('mouseover', function (e) {
    var a = linkOf(e.target);
    if (!a) return;
    var m = a.getAttribute('href').match(/\\/catalog\\/([a-z]+)\\/(\\d+)/);
    if (!m) return;
    var src = 'https://d18pzythfo0bgy.cloudfront.net/' + m[1] + '/' + m[2] + '.jpg';
    current = src;
    img.onload = function () {
      if (current === src) peek.classList.add('card-peek--on');
    };
    if (img.getAttribute('src') !== src) {
      peek.classList.remove('card-peek--on');
      img.src = src;
    } else if (img.complete && img.naturalWidth) {
      peek.classList.add('card-peek--on');
    }
    place(e);
  });
  document.addEventListener('mouseout', function (e) {
    var from = linkOf(e.target);
    if (from && linkOf(e.relatedTarget) !== from) {
      current = '';
      peek.classList.remove('card-peek--on');
    }
  });
  document.addEventListener('mousemove', function (e) {
    if (peek.classList.contains('card-peek--on')) place(e);
  });
})();
"""


def long_date(iso):
    """2026-10-23 -> October 23, 2026 (the byline's human form)."""
    try:
        return date.fromisoformat(iso[:10]).strftime("%B %-d, %Y")
    except ValueError:
        return iso


# Card picker (2026-11-14, card type reports): picking a row of the card
# list shows that card's detail block in the panel instead of following the
# row's link to the card page. Same behaviour as the app's
# useReportBodyEffects.
PICKER_JS = """
document.addEventListener('click', function (e) {
  var item = e.target.closest && e.target.closest('.report-picker-item');
  if (!item) return;
  var picker = item.closest('.report-picker');
  var view = picker && picker.querySelector('.report-picker-view');
  var detail = item.querySelector('.report-picker-detail');
  if (!view || !detail) return;
  e.preventDefault();
  picker.querySelectorAll('.report-picker-on').forEach(function (n) { n.classList.remove('report-picker-on'); });
  item.classList.add('report-picker-on');
  view.innerHTML = detail.innerHTML;
});
"""


def thumbnail(slug, thumb_json, title, published_at, out_dir, base="reports"):
    """Draw this report's picture next to its page. Returns its URL path, or
    None when the report carries nothing to draw from or the draw fails — a
    missing picture must never cost the article its page."""
    if not thumb_json:
        return None
    try:
        import json as _json
        from report_thumbnail import render
        t = _json.loads(thumb_json)
        render(os.path.join(out_dir, f"{slug}.jpg"),
               t.get("kind", "market"), t.get("headline") or title, long_date(published_at),
               stats=[tuple(x) for x in t.get("stats", [])],
               cards=[tuple(x) for x in t.get("cards", [])],
               spark=[tuple(x) for x in t.get("spark", [])],
               label=t.get("label"), spark_line=t.get("spark_line"))
        return f"/{base}/{slug}.jpg"
    except Exception as e:
        print(f"  thumbnail for {slug} skipped: {type(e).__name__}: {e}")
        return None


# Favicon set (2026-11-02). Google Search reads the icon from the HOME page
# only, and crawlers get THIS prerendered copy, which used to declare no
# icon at all; Google then fell back to /favicon.ico and got the SPA shell.
# Search supports ICO/PNG but not SVG, so the raster files come first.
ICONS = """<link rel="icon" href="/favicon.ico" sizes="48x48">
<link rel="icon" type="image/png" sizes="96x96" href="/favicon-96.png">
<link rel="icon" type="image/svg+xml" href="/favicon.svg">
<link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png">"""

def mid_cta(body_html, cta):
    """(body with the CTA spliced in before its middle <h2>, what is left to
    place after the article)."""
    import re as _re
    heads = [m.start() for m in _re.finditer(r"<h2[ >]", body_html)]
    if len(heads) < 2:
        return body_html, cta
    # the middle by reading length: text only (charts and card art weigh
    # nothing to a reader scrolling), never above the first section
    text_len = lambda h: len(_re.sub(r"<svg.*?</svg>|<[^>]+>", "", h, flags=_re.S))
    half = text_len(body_html) / 2
    at = min(heads[1:], key=lambda i: abs(text_len(body_html[:i]) - half))
    return body_html[:at] + cta + body_html[at:], ""


def after_opening(body_html, block):
    """The body with `block` spliced in before its first top-level <h2>, the
    end of the opening section. A body without one comes back unchanged.
    Charts are skipped whole; a heading inside a box (the model corner) is
    never the opening section's end."""
    import re as _re
    depth, i = 0, 0
    tag = _re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9]*)\b[^>]*?(/?)>")
    while True:
        m = tag.search(body_html, i)
        if not m:
            return body_html
        close, name, self_closing = m.group(1), m.group(2).lower(), m.group(3)
        i = m.end()
        if name == "svg" and not close:
            end = body_html.find("</svg>", i)
            if end < 0:
                return body_html
            i = end + len("</svg>")
        elif name == "h2" and not close and depth == 0:
            return body_html[:m.start()] + block + body_html[m.start():]
        elif not self_closing and name not in ("br", "img", "hr", "wbr", "input"):
            depth += -1 if close else 1


def narrow_charts(body_html):
    """Each chart's phone drawing out of its <template> and into a <div> the
    stylesheet can show (market_report.phone_twin). The stored body keeps the
    template, which the app's sanitizer reads as nothing."""
    return (body_html.replace("<template class='report-narrow'>", "<div class='report-narrow'>")
            .replace("</template>", "</div>"))


def page(slug, title, published_at, summary, body_html, thumb_url=None, hero_svg=None,
         base="reports", section=None, lead_html="", end_html="", game=None):
    t, s = html.escape(title), html.escape(summary)
    body_html = narrow_charts(body_html)
    # Article type (2026-10-29): it tags the page for crawlers and share
    # cards, but no longer prints above the headline. The headline is
    # descriptive now and the /reports filter carries the type.
    # `base` + `section` (2026-11-06): the per-game articles reuse this
    # template at /articles/{slug} (article_pages.py).
    section = section or ("Model report" if slug.startswith("model-report") else "Market report")
    url = f"{SITE}/{base}/{slug}"
    # The report's own picture is its share card; the site card is the
    # fallback for reports written before thumbnails existed.
    image = f"{SITE}{thumb_url}" if thumb_url else f"{SITE}/og-image.png?v=4"
    # The interactive hero leads the article; the JPEG only stands in when a
    # link preview is doing the rendering.
    hero = hero_svg or ""
    # The app's nav and the front-page call to action (static_nav.py,
    # 2026-11-09): the header marks this page's section as the active link.
    nav, nav_style, cta = nav_html(active=base), nav_css(), cta_html()
    # 2026-11-11, user: the front-page call to action sits near the middle
    # of the piece, before the section header closest to halfway through
    # the body; a body without section headers keeps it at the end.
    body_html, cta = mid_cta(body_html, cta)
    # An article's next steps (article_pages.py, 2026-11-13): `lead_html`
    # closes the opening section, `end_html` follows the piece. Spliced in
    # after the call to action above has found its place, so it lands where
    # it did before. Reports pass neither.
    next_style = next_css() if (lead_html or end_html) else ""
    if lead_html:
        body_html = after_opening(body_html, lead_html)
    # One NewsArticle block per report: Google's article rich results need the
    # headline, the dates and a publisher, none of which it can infer from a
    # body of tables and inline SVG.
    schema = json.dumps({
        "@context": "https://schema.org",
        "@type": "NewsArticle",
        "headline": title,
        "description": summary,
        "image": [image],
        "datePublished": published_at[:10],
        "dateModified": published_at[:10],
        "articleSection": section,
        "mainEntityOfPage": {"@type": "WebPage", "@id": url},
        "url": url,
        "isAccessibleForFree": True,
        "author": {"@type": "Organization", "name": "CardStock", "url": SITE},
        "publisher": {"@type": "Organization", "name": "CardStock",
                      "url": SITE,
                      "logo": {"@type": "ImageObject",
                               "url": f"{SITE}/og-image.png"}},
    }).replace("</", "<\\/")
    # Where the page sits, for the breadcrumb line under a search result.
    crumbs = json.dumps({
        "@context": "https://schema.org", "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "CardStock", "item": f"{SITE}/"},
            {"@type": "ListItem", "position": 2,
             "name": "Articles" if base == "articles" else "Weekly reports",
             "item": f"{SITE}/{base}"},
            {"@type": "ListItem", "position": 3, "name": title, "item": url}],
    }).replace("</", "<\\/")
    # The <title> is what a search result shows, and a weekly report's
    # headline alone ("Decliners outnumbered gainers, 15,102 to 12,938...")
    # never says what it is a report ON. The tag leads with that; the
    # headline on the page and on share cards is untouched (2026-11-24).
    # Articles already name their game and set in the headline.
    doc_title = t
    if base == "reports":
        kind = ("Card Price Forecast Accuracy" if slug.startswith("model-report")
                else "Trading Card Market Report")
        try:
            d = date.fromisoformat(published_at[:10])
            doc_title = f"{kind}, {d:%b} {d.day}, {d.year}: {t}"
        except ValueError:
            doc_title = f"{kind}: {t}"
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{doc_title} | CardStock</title>
<meta name="description" content="{s}">
<link rel="canonical" href="{url}">
{ICONS}
<meta name="author" content="CardStock">
<meta name="robots" content="max-image-preview:large">
<meta property="og:type" content="article">
<meta property="og:title" content="{t}">
<meta property="og:description" content="{s}">
<meta property="og:url" content="{url}">
<meta property="og:site_name" content="CardStock">
<meta property="og:locale" content="en_US">
<meta property="og:image" content="{image}">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="CardStock: the stock market for trading cards">
<meta property="article:published_time" content="{published_at[:10]}">
<meta property="article:modified_time" content="{published_at[:10]}">
<meta property="article:section" content="{section}">
<meta property="article:publisher" content="{SITE}">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{t}">
<meta name="twitter:description" content="{s}">
<meta name="twitter:image" content="{image}">
<script type="application/ld+json">{schema}</script>
<script type="application/ld+json">{crumbs}</script>
{ADS}
{FONT_LINKS}
<style>{CSS}</style>
<style>{nav_style}{CTA_CSS}{next_style}</style>
</head>
<body>
<div class="wrap">
{nav}
<article>
{hero}
<h1>{t}</h1>
<p class="published">Published {html.escape(long_date(published_at))}</p>
{body_html}
</article>
{end_html}{cta}{promo_html()}
<footer class="site">
  <p>CardStock tracks trading card prices and publishes model forecasts with a
  public track record. Not financial advice.
  <a href="{SITE}/about">How the forecasts work</a> ·
  <a href="{SITE}/reports">All reports</a> ·
  <a href="{SITE}/articles">Game articles</a> ·
  <a href="{SITE}/privacy">Privacy</a> · <a href="{SITE}/terms">Terms</a></p>
</footer>
</div>
{PX}
<script>{JS}</script>
<script>{PICKER_JS}</script>
{first_game_js(game)}
<script>{NAV_JS}</script>
</body>
</html>
"""


def from_db(path):
    conn = sqlite3.connect(path)
    try:
        try:
            rows = conn.execute(
                "SELECT slug, title, published_at, summary, body_html, thumb, hero "
                "FROM reports").fetchall()
        except sqlite3.OperationalError:
            rows = [(*r, None, None) for r in conn.execute(
                "SELECT slug, title, published_at, summary, body_html FROM reports")]
    except sqlite3.OperationalError:
        rows = []
    conn.close()
    return rows


def from_api():
    import requests
    def get(url):
        r = requests.get(url, timeout=60)
        r.raise_for_status()
        return r.json()
    rows = []
    for item in get(f"{SITE}/api/market-reports"):
        full = get(f"{SITE}/api/market-reports/{item['slug']}")
        rows.append((full["slug"], full["title"], full["publishedAt"],
                     full["summary"], full["bodyHtml"], None, full.get("hero")))
    return rows


def main():
    ap = argparse.ArgumentParser(description="Render standalone report pages")
    ap.add_argument("--db", nargs="?", const=PRED_DB,
                    help="read reports from this predictions.db (default: the live one)")
    ap.add_argument("--api", action="store_true",
                    help="fetch reports from the public site API (backfill)")
    ap.add_argument("--out", default=DEFAULT_OUT)
    args = ap.parse_args()

    rows = from_api() if args.api else from_db(args.db or PRED_DB)
    os.makedirs(args.out, exist_ok=True)
    for slug, title, published_at, summary, body_html, thumb, hero in rows:
        thumb_url = thumbnail(slug, thumb, title, published_at[:10], args.out)
        with open(os.path.join(args.out, f"{slug}.html"), "w", encoding="utf-8") as f:
            f.write(page(slug, title, published_at[:10], summary, body_html,
                         thumb_url, hero))
    print(f"wrote {len(rows)} report page(s) -> {args.out}")


if __name__ == "__main__":
    main()
