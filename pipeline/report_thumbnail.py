#!/usr/bin/env python3
"""
Compose a thumbnail for a weekly report (2026-10-30, user request: "a mix of
cards, graphics, and stats based on the headline").

One JPEG per report, 1200x630, written beside the static article so it ships
with it and is served from /reports/{slug}.jpg. JPEG, not PNG: the card art
is photographic and the index loads a dozen of these at once, which as PNGs
came to roughly 350 KB each. It does triple duty: the hero
on the article, the picture on the reports index card, and the share image a
link preview shows.

Everything in it comes from the report itself: its headline, its kind, the
cards it singled out that week (art from the image CDN) and the numbers its
own lede quotes. Nothing is invented here.

Fonts are the site's own stack resolved to files: the display face falls back
to Impact in CSS, and the mono face to Menlo, so the picture matches the page
without vendoring a webfont.
"""

import hashlib
import io
import os

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont

CDN = "https://d18pzythfo0bgy.cloudfront.net"
W, H = 1200, 630

BG = (16, 22, 35)
TEXT = (232, 236, 244)
MUTED = (139, 150, 173)
LABEL = (178, 188, 206)   # labels under bars and stats: brighter than MUTED,
                          # because the picture is shown at under half size
BRAND = (255, 203, 5)
UP = (63, 217, 138)
DOWN = (255, 122, 122)
# Article kinds (2026-11-06): the per-game set and game reports.
KIND_COLOR = {"market": (127, 176, 234), "model": (198, 120, 221),
              "set": (77, 208, 225), "game": (255, 158, 100), "type": (90, 209, 160)}

# Card art corners (2026-11-07, user: never any white showing on the card
# corners). TCGplayer's scans are a rounded card on a white field, so a card
# drawn as a rectangle shows white triangles at its corners. Every card is
# clipped to its own corner arc, as a share of its width so it holds at any
# size: 6% covers each game's scans (the 90th percentile over 60 cards a game
# sits at 4-6%); Sorcery's are cut deeper, up to 10%, and get their own
# share. The client (base.css), the static pages and the prerender use the
# same two numbers. White-bordered cards stay white at the corners: that is
# the card, not the field.
CORNER = {"sorcery": 0.10}
CORNER_DEFAULT = 0.06


def corner(game):
    return CORNER.get(game, CORNER_DEFAULT)


def _rounded(card, share):
    """The card with its corners clipped to the arc at `share` of its width."""
    mask = Image.new("L", card.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, card.width - 1, card.height - 1], radius=int(card.width * share), fill=255)
    card = card.copy()
    card.putalpha(mask)
    return card

DISPLAY = "/System/Library/Fonts/Supplemental/Impact.ttf"
MONO = "/System/Library/Fonts/Menlo.ttc"
BODY = "/System/Library/Fonts/Helvetica.ttc"


def _font(path, size, index=0):
    try:
        return ImageFont.truetype(path, size, index=index)
    except OSError:
        return ImageFont.load_default(size)


def card_art(game, pid, timeout=20):
    """One card's art from the image CDN, or None when it has none.

    requests, not urllib: the bundled Python has no system trust store here,
    so urllib cannot verify the CDN's certificate (2026-10-30).
    """
    try:
        r = requests.get(f"{CDN}/{game}/{pid}.jpg", timeout=timeout)
        if r.status_code != 200:
            return None
        return Image.open(io.BytesIO(r.content)).convert("RGBA")
    except Exception:
        return None


def _wrap(draw, text, font, width, max_lines):
    words, lines, line = text.split(), [], ""
    for w in words:
        trial = f"{line} {w}".strip()
        if draw.textlength(trial, font=font) <= width or not line:
            line = trial
        else:
            lines.append(line)
            line = w
            if len(lines) == max_lines:
                break
    if line and len(lines) < max_lines:
        lines.append(line)
    if len(lines) == max_lines and words:
        # Ellipsis rather than a sentence that stops mid-word.
        while lines and draw.textlength(lines[-1] + "…", font=font) > width:
            lines[-1] = lines[-1].rsplit(" ", 1)[0]
        joined = " ".join(lines)
        if len(joined) < len(text):
            lines[-1] += "…"
    return lines


def _dots(img):
    """The site's dot field, faded out to the right so art reads clearly."""
    dots = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(dots)
    for y in range(0, H, 7):
        for x in range(0, W, 7):
            d.point((x, y), fill=(255, 255, 255, 16))
    mask = Image.linear_gradient("L").rotate(270, expand=True).resize((W, H))
    dots.putalpha(Image.eval(mask, lambda v: int(v * 0.75)))
    img.alpha_composite(dots)


def _chip(draw, xy, label, color, font):
    x, y = xy
    tw = draw.textlength(label, font=font)
    draw.rounded_rectangle([x, y, x + tw + 28, y + 36], radius=18, outline=color, width=2)
    draw.text((x + 14, y + 9), label, font=font, fill=color)
    return y + 36


def _spark(draw, xy, series, width=600, height=74):
    """A diverging bar per game: how far it moved that week, up above the
    line and down below it. Real numbers from the report, not decoration."""
    x0, y0 = xy
    if not series:
        return
    peak = max(abs(item[1]) for item in series) or 1.0
    mid = y0 + height / 2
    slot = width / len(series)
    bar = min(26, slot * 0.6)
    draw.line([x0, mid, x0 + width, mid], fill=(46, 58, 82), width=1)
    f = _font(MONO, 18, index=0)
    for i, item in enumerate(series):
        label, value = item[0], item[1]
        cx = x0 + slot * (i + 0.5)
        h = (abs(value) / peak) * (height / 2 - 10)
        top, bottom = (mid - h, mid) if value >= 0 else (mid, mid + h)
        draw.rounded_rectangle([cx - bar / 2, top, cx + bar / 2, bottom], radius=3,
                               fill=UP if value >= 0 else DOWN)
        name = label[:3].upper()
        draw.text((cx - draw.textlength(name, font=f) / 2, y0 + height + 8), name,
                  font=f, fill=LABEL)


def _spark_line(draw, xy, line, width=600, height=74):
    """The week's price index as ONE line (an article's hero, 2026-11-08,
    user: no bar charts on the articles): the strip the reports fill with a
    bar per game carries the set's or game's own day-by-day path instead,
    its closing value at the end. Real numbers from the article."""
    x0, y0 = xy
    dates, values = list(line[0]), list(line[1])
    pts = [(i, v) for i, v in enumerate(values) if v is not None]
    if len(pts) < 2 or len(dates) != len(values):
        return
    lo = min(min(v for _, v in pts), 0.0)
    hi = max(max(v for _, v in pts), 0.0)
    if hi - lo < 0.5:
        hi, lo = hi + 0.25, lo - 0.25
    X = lambda i: x0 + width * i / max(len(values) - 1, 1)
    Y = lambda v: y0 + height - 6 - (v - lo) / (hi - lo) * (height - 16)
    last = pts[-1][1]
    colour = UP if last >= 0 else DOWN
    draw.line([x0, Y(0), x0 + width, Y(0)], fill=(46, 58, 82), width=1)
    draw.line([(X(i), Y(v)) for i, v in pts], fill=colour, width=4, joint="curve")
    f = _font(MONO, 18, index=0)
    start, end = _line_dates(dates[0], dates[-1])
    draw.text((x0, y0 + height + 8), start, font=f, fill=LABEL)
    draw.text((x0 + width - draw.textlength(end, font=f), y0 + height + 8), end, font=f, fill=LABEL)
    draw.text((x0 + width + 8, Y(last) - 10), f"{last:+.1f}%", font=f, fill=colour)


def render(out_path, kind, headline, published, stats=(), cards=(), spark=(), label=None,
           spark_line=None):
    """Write one report's thumbnail.

    kind        'market' | 'model' | 'set' | 'game'
    stats       (value, label, tone) triples, tone 'up' | 'down' | None
    cards       (game, product_id) candidates; the first three with art are used
    spark       (label, value) pairs drawn as a diverging bar per game (reports)
    spark_line  (dates, values): the week's price index as one line, drawn
                in the strip instead of the bars (articles, 2026-11-08)
    label       chip text; defaults to the report kind
    """
    img = Image.new("RGBA", (W, H), BG + (255,))
    _dots(img)
    draw = ImageDraw.Draw(img)

    f_head = _font(DISPLAY, 66)
    f_mono = _font(MONO, 19, index=1)
    f_small = _font(MONO, 20, index=0)
    f_stat = _font(DISPLAY, 46)
    f_label = _font(MONO, 20, index=0)

    # Card art first: it sits behind the text column's right edge.
    art, used = [], []
    for card in cards:
        game, pid = card[0], card[1]
        a = card_art(game, pid)
        if a is not None:
            art.append(a)
            used.append(card)
        if len(art) == 3:
            break
    # A fan of up to three, the first on top. Positions are centres so the
    # rotation's wider bounding box cannot push a card off the canvas.
    spots = [((842, 296), -9), ((948, 332), 0), ((1046, 292), 9)][:len(art)]
    for n in range(len(art) - 1, -1, -1):
        (cx, cy), angle = spots[n]
        a = art[n]
        card = a.resize((228, int(228 * a.height / a.width)), Image.LANCZOS)
        card = _rounded(card, corner(used[n][0]))
        card = card.rotate(angle, expand=True, resample=Image.BICUBIC)
        # The shadow is the card's own silhouette, blurred — a rectangle
        # behind a rotated card reads as a mistake.
        shadow = Image.new("RGBA", card.size, (0, 0, 0, 0))
        shadow.putalpha(card.getchannel("A").point(lambda v: int(v * 0.55)))
        shadow = shadow.filter(ImageFilter.GaussianBlur(9))
        pos = (cx - card.size[0] // 2, cy - card.size[1] // 2)
        img.alpha_composite(shadow, (pos[0] + 6, pos[1] + 14))
        img.alpha_composite(card, pos)

    # Brand rule across the top, as on the site's nav.
    draw.rectangle([0, 0, W, 6], fill=BRAND)

    y = 56
    # `label` (2026-11-06) lets a promo picture name a set or a game in the
    # chip instead of the report kind; the colour still follows `kind`.
    label = label or ("MARKET REPORT" if kind == "market" else "MODEL REPORT")
    y = _chip(draw, (64, y), label, KIND_COLOR.get(kind, MUTED), f_mono) + 26

    # 640 keeps the longest line clear of the card fan, which starts at ~728.
    # A long headline steps the type down rather than losing its ending.
    head_text = headline.upper()
    for size, step in ((66, 70), (58, 62), (50, 54), (44, 48)):
        f_head = _font(DISPLAY, size)
        lines = _wrap(draw, head_text, f_head, 640, 3)
        if not lines[-1].endswith("…") or size == 44:
            break
    for line in lines:
        draw.text((64, y), line, font=f_head, fill=TEXT,
                  stroke_width=3, stroke_fill=(10, 14, 24))
        y += step
    y += 6
    draw.text((64, y), published.upper(), font=f_small, fill=LABEL)

    if spark_line:
        _spark_line(draw, (64, 392), spark_line)
    elif spark:
        _spark(draw, (64, 392), list(spark)[:12])

    # Stats along the bottom, each a number over its label. A figure the
    # headline already quotes is dropped rather than printed twice.
    # Only long figures count as duplicates: a bare "8" appears inside
    # almost any headline that quotes a number.
    flat = headline.replace(",", "")
    def already(v):
        v = str(v).replace(",", "").strip("±%+")
        return len(v) >= 3 and v in flat
    fresh = [s for s in stats if not already(s[0])]
    # Headlines about breadth quote the same counts the stats would, which
    # can leave a single lonely figure. Below two, the dropped ones come
    # back: a little repetition beats an empty row.
    shown = fresh if len(fresh) >= 2 else fresh + [s for s in stats if s not in fresh]
    x = 64
    for value, slabel, tone in shown[:3]:
        colour = UP if tone == "up" else DOWN if tone == "down" else BRAND
        draw.text((x, H - 136), str(value), font=f_stat, fill=colour)
        draw.text((x, H - 80), slabel.upper(), font=f_label, fill=LABEL)
        x += max(draw.textlength(str(value), font=f_stat),
                 draw.textlength(slabel.upper(), font=f_label)) + 56

    draw.text((W - 250, H - 46), "CARDSTOCK.GUIDE", font=f_small, fill=MUTED)

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    img.convert("RGB").save(out_path, "JPEG", quality=72, optimize=True,
                            progressive=True)
    return used    # the cards that actually had art, for the SVG twin


# ---- the interactive twin ---------------------------------------------------
# The article shows an SVG rather than the JPEG (2026-10-30, user request):
# the same picture, but every card and every game bar is a link that names
# itself on hover. The JPEG stays for link previews, which cannot render SVG.
#
# It is inline markup, not a file: an <img> pointing at an SVG refuses to
# load the card art (another origin) and takes no clicks. The markup rides in
# the report body, so the static page and the app both get it, the app
# through the report sanitizer's SVG allowlist.

SVG_FONT = "'Big Shoulders Display', Impact, 'Arial Narrow', sans-serif"
SVG_MONO = "'IBM Plex Mono', ui-monospace, Menlo, monospace"


def _esc(t):
    return (str(t).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


# Stats that are shares of something, by their label: never over 100%.
SHARE_LABELS = ("inside the range", "direction right")


def stat_faults(stats):
    """What is wrong with a picture's stats, as sentences; [] when nothing.
    The 10-30 model report's hero read "143215800% INSIDE THE RANGE" for a
    month (a count, 1,432,158 calls, formatted as a share by that day's
    code): an empty figure, a share outside 0 to 100%, or a percentage past
    +/-1000% is a fault whatever wrote it."""
    out = []
    for st in stats or ():
        value, label = str(st[0] if len(st) else "").strip(), str(st[1] if len(st) > 1 else "").strip()
        if not value or not label:
            out.append(f"an empty stat ({value!r}, {label!r})")
            continue
        if value.endswith("%"):
            try:
                v = float(value.rstrip("%").replace(",", "").lstrip("±+"))
            except ValueError:
                out.append(f"{value} {label}: not a number")
                continue
            if label.lower() in SHARE_LABELS and not 0 <= v <= 100:
                out.append(f"{value} {label}: a share cannot be outside 0 to 100%")
            elif abs(v) > 1000:
                out.append(f"{value} {label}: not a believable percentage")
    return out


def _line_dates(first, last):
    """The line's two date labels: MM-DD inside one week or month, month and
    year when the line runs longer (a card type's year, 2026-11-14)."""
    from datetime import date as _d
    try:
        a, b = _d.fromisoformat(first[:10]), _d.fromisoformat(last[:10])
    except ValueError:
        return first[5:], last[5:]
    if (b - a).days > 62:
        return a.strftime("%b %Y"), b.strftime("%b %Y")
    return first[5:], last[5:]


def render_svg(kind, headline, published, stats=(), cards=(), spark=(), label=None,
               spark_line=None):
    """Inline SVG twin of the thumbnail. `cards` are (game, pid[, name]);
    `label` overrides the chip text (an article names its game and kind);
    `spark_line` (dates, values) replaces the bar strip with the week's
    price index as one line (articles, 2026-11-08)."""
    from PIL import Image as _I, ImageDraw
    measure = ImageDraw.Draw(_I.new("RGB", (1, 1)))
    kind_colour = {"market": "#7fb0ea", "model": "#c678dd", "set": "#4dd0e1",
                   "game": "#ff9e64", "type": "#5ad1a0"}.get(kind, "#8b96ad")
    label = label or ("MARKET REPORT" if kind == "market" else "MODEL REPORT")
    out = [f'<svg class="report-hero-svg" viewBox="0 0 {W} {H}" role="img" '
           f'xmlns="http://www.w3.org/2000/svg">',
           f'<title>{_esc(headline)}</title>',
           f'<rect x="0" y="0" width="{W}" height="{H}" fill="#101623"/>',
           f'<rect x="0" y="0" width="{W}" height="6" fill="#ffcb05"/>']

    spots = [(842, 296, -9), (948, 332, 0), (1046, 292, 9)]
    # Clip ids must be unique on a page that shows several heroes (the
    # indexes do), so they carry a hash of this picture's own identity.
    uid = hashlib.md5(f"{kind}|{headline}|{published}".encode()).hexdigest()[:8]
    for n in range(min(len(cards), 3) - 1, -1, -1):
        card = cards[n]
        game, pid = card[0], int(card[1])
        name = card[2] if len(card) > 2 and card[2] else "Open this card"
        # The visible label is trimmed to fit the canvas; the tooltip keeps
        # the whole name.
        shown_name = name if len(name) <= 30 else name[:29].rstrip(" ·-") + "\u2026"
        cx, cy, angle = spots[n]
        cw, ch = 228, 319
        # The clip shares the image's coordinates, so it turns with it.
        rx = round(cw * corner(game), 1)
        cid = f"hc-{uid}-{n}"
        out.append(
            f'<a class="report-hero-card" href="/catalog/{_esc(game)}/{pid}">'
            f'<title>{_esc(name)}</title>'
            f'<clipPath id="{cid}"><rect x="{cx - cw // 2}" y="{cy - ch // 2}" '
            f'width="{cw}" height="{ch}" rx="{rx}" ry="{rx}"/></clipPath>'
            f'<image href="{CDN}/{_esc(game)}/{pid}.jpg" x="{cx - cw // 2}" '
            f'y="{cy - ch // 2}" width="{cw}" height="{ch}" '
            f'preserveAspectRatio="xMidYMid slice" clip-path="url(#{cid})" '
            f'transform="rotate({angle} {cx} {cy})"/>'
            # Named in the picture itself while the pointer is on it; the
            # stylesheet fades this in, so it costs nothing at rest.
            f'<text class="report-hero-cardname" x="920" y="{H - 40}" '
            f'font-family="{SVG_MONO}" font-size="21" fill="#e8ecf4" '
            f'stroke="#0a0e18" stroke-width="4" stroke-linejoin="round" '
            f'paint-order="stroke" text-anchor="middle">{_esc(shown_name)}</text></a>')

    chip_w = int(measure.textlength(label, font=_font(MONO, 19, index=1))) + 28
    out.append(f'<rect x="64" y="56" width="{chip_w}" height="36" rx="18" fill="none" '
               f'stroke="{kind_colour}" stroke-width="2"/>')
    out.append(f'<text x="78" y="81" font-family="{SVG_MONO}" font-size="19" '
               f'fill="{kind_colour}">{_esc(label)}</text>')

    y, size, step, lines = 166, 66, 70, [headline.upper()]
    for size, step in ((66, 70), (58, 62), (50, 54), (44, 48)):
        lines = _wrap(measure, headline.upper(), _font(DISPLAY, size), 640, 3)
        if not lines[-1].endswith("…") or size == 44:
            break
    # Each line carries the width it was measured at (2026-12-01). The lines
    # are wrapped to 640 px in Impact's metrics; a reader whose browser has
    # neither Big Shoulders Display nor Impact (every phone, and the app,
    # whose sanitizer dropped the quoted font-family) drew them in a sans a
    # third wider, straight over the card art. textLength makes any font fit
    # the measured width: Impact unchanged, Big Shoulders 2 to 5% wider than
    # it draws by itself, a wide fallback squeezed instead of overflowing.
    head_font = _font(DISPLAY, size)
    for line in lines:
        width = int(round(measure.textlength(line, font=head_font)))
        out.append(f'<text x="64" y="{y}" font-family="{SVG_FONT}" font-weight="900" '
                   f'font-size="{size}" textLength="{width}" lengthAdjust="spacingAndGlyphs" '
                   f'fill="#e8ecf4" stroke="#0a0e18" '
                   f'stroke-width="5" stroke-linejoin="round" paint-order="stroke">'
                   f'{_esc(line)}</text>')
        y += step
    out.append(f'<text x="64" y="{y - step + 32}" font-family="{SVG_MONO}" font-size="20" '
               f'fill="#b2bcce">{_esc(published.upper())}</text>')

    line = None
    if spark_line:
        dts, vals = list(spark_line[0]), list(spark_line[1])
        pts = [(i, v) for i, v in enumerate(vals) if v is not None]
        if len(pts) >= 2 and len(dts) == len(vals):
            line = (dts, vals, pts)
    series = [] if spark_line else list(spark)[:12]
    if line:
        dts, vals, pts = line
        x0, y0, width, height = 64, 392, 600, 74
        lo = min(min(v for _, v in pts), 0.0)
        hi = max(max(v for _, v in pts), 0.0)
        if hi - lo < 0.5:
            hi, lo = hi + 0.25, lo - 0.25
        X = lambda i: x0 + width * i / max(len(vals) - 1, 1)
        Y = lambda v: y0 + height - 6 - (v - lo) / (hi - lo) * (height - 16)
        last = pts[-1][1]
        colour = "#3fd98a" if last >= 0 else "#ff7a7a"
        points = " ".join(f"{X(i):.1f},{Y(v):.1f}" for i, v in pts)
        d_first, d_last = _line_dates(dts[0], dts[-1])
        out.append(f'<g class="report-hero-line"><title>Price index, against '
                   f'{_esc(dts[0])}: {last:+.1f}%</title>'
                   f'<line x1="{x0}" y1="{Y(0):.1f}" x2="{x0 + width}" y2="{Y(0):.1f}" stroke="#2e3a52"/>'
                   f'<polyline points="{points}" fill="none" stroke="{colour}" stroke-width="3" '
                   f'stroke-linejoin="round" stroke-linecap="round"/>'
                   f'<text x="{x0}" y="{y0 + height + 24}" font-family="{SVG_MONO}" font-size="18" '
                   f'fill="#b2bcce">{_esc(d_first)}</text>'
                   f'<text x="{x0 + width}" y="{y0 + height + 24}" font-family="{SVG_MONO}" '
                   f'font-size="18" fill="#b2bcce" text-anchor="end">{_esc(d_last)}</text>'
                   f'<text x="{x0 + width + 8}" y="{Y(last) + 6:.1f}" font-family="{SVG_MONO}" '
                   f'font-size="18" fill="{colour}">{last:+.1f}%</text></g>')
    if series:
        peak = max(abs(v) for _l, v, *_rest in series) or 1.0
        mid, slot = 429, 600 / len(series)
        bw = min(26, slot * 0.6)
        out.append(f'<line x1="64" y1="{mid}" x2="664" y2="{mid}" stroke="#2e3a52"/>')
        for i, item in enumerate(series):
            name, value = item[0], item[1]
            key = item[2] if len(item) > 2 else ""
            # A 4th element is the full name behind a short label (an
            # article's set strip, 2026-11-06); the tooltip shows it.
            full = item[3] if len(item) > 3 and item[3] else name
            cx = 64 + slot * (i + 0.5)
            h = max((abs(value) / peak) * 27, 2)
            top = mid - h if value >= 0 else mid
            colour = "#3fd98a" if value >= 0 else "#ff7a7a"
            body = (f'<title>{_esc(full)} {value:+.1f}% this week</title>'
                    f'<rect class="report-hero-bar" x="{cx - bw / 2:.0f}" y="{top:.0f}" '
                    f'width="{bw:.0f}" height="{h:.0f}" rx="3" fill="{colour}"/>'
                    f'<text x="{cx:.0f}" y="{mid + 56:.0f}" font-family="{SVG_MONO}" '
                    f'font-size="18" fill="#b2bcce" text-anchor="middle">'
                    f'{_esc(name[:3].upper())}</text>'
                    f'<text class="report-hero-barvalue" x="{cx:.0f}" '
                    f'y="{mid - 40:.0f}" font-family="{SVG_MONO}" font-size="19" '
                    f'fill="{colour}" text-anchor="middle">{value:+.1f}%</text>')
            out.append(f'<a href="/catalog?game={_esc(key)}">{body}</a>' if key else body)

    flat = headline.replace(",", "")

    def already(v):
        v = str(v).replace(",", "").strip("±%+")
        return len(v) >= 3 and v in flat

    fresh = [st for st in stats if not already(st[0])]
    shown = fresh if len(fresh) >= 2 else fresh + [st for st in stats if st not in fresh]
    x = 64
    for value, slabel, tone in shown[:3]:
        colour = "#3fd98a" if tone == "up" else "#ff7a7a" if tone == "down" else "#ffcb05"
        # The same guard on the stat figures: each column's width is set
        # from Impact's metrics, so a wider font ran one figure into the next.
        value_w = measure.textlength(str(value), font=_font(DISPLAY, 46))
        out.append(f'<text x="{x:.0f}" y="{H - 96}" font-family="{SVG_FONT}" '
                   f'font-weight="900" font-size="46" textLength="{int(round(value_w))}" '
                   f'lengthAdjust="spacingAndGlyphs" fill="{colour}">{_esc(value)}</text>')
        out.append(f'<text x="{x:.0f}" y="{H - 64}" font-family="{SVG_MONO}" font-size="20" '
                   f'fill="#b2bcce">{_esc(str(slabel).upper())}</text>')
        x += max(value_w, measure.textlength(str(slabel).upper(), font=_font(MONO, 20))) + 56
    out.append("</svg>")
    return "".join(out)
