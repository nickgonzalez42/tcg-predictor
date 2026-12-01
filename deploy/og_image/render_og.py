"""The site's default share image (client/public/og-image.png), 1200x630.

Rendered from og.html beside this file with headless Chrome, so the picture
can be redrawn when the look or the words change (2026-12-01: the old one was
a July screenshot of a home page that no longer existed, with "six TCGs",
"P/L" and "1M FCST" in it). It carries no prices and no counts on purpose: a
share image sits unchanged for months.

    <venv python> deploy/og_image/render_og.py [out.png] [left] [front] [right]

The three cards are "<game>/<product id>" on the image CDN; the defaults are
Elsa (Lorcana), the Skyridge Charizard and a Magic card. After replacing the
image, raise the ?v= number on every og-image.png reference (client/index.html
and the pipeline's page writers) so previewers fetch it again.
"""
import os
import sys

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_OUT = os.path.join(HERE, "..", "..", "client", "public", "og-image.png")
CARDS = ("lorcana/510153", "pokemon/84186", "magic/514326")


def main():
    args = sys.argv[1:]
    out = os.path.abspath(args[0]) if args else os.path.abspath(DEFAULT_OUT)
    cards = tuple(args[1:4]) if len(args) >= 4 else CARDS
    html = open(os.path.join(HERE, "og.html"), encoding="utf-8").read()
    for slot, card in zip(("__C1__", "__C2__", "__C3__"), cards):
        html = html.replace(slot, card)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": 1200, "height": 630}, device_scale_factor=1)
        page.set_content(html, wait_until="networkidle")
        page.evaluate("document.fonts.ready")
        page.wait_for_function("[...document.images].every(i => i.complete && i.naturalWidth > 0)",
                               timeout=30000)
        page.wait_for_timeout(500)
        page.screenshot(path=out)
        browser.close()
    print(out, os.path.getsize(out), "bytes")


if __name__ == "__main__":
    main()
