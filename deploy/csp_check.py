#!/usr/bin/env python3
"""What the site's Content-Security-Policy refuses (2026-12-10).

Opens the public pages in a headless Chrome at desktop and phone width, uses
each one a little, and lists everything the browser refused to load or run
under the policy. Run it after a deploy, and before one with --inject:

    ../one-piece/.venv/bin/python deploy/csp_check.py            the live site, as served
    ../one-piece/.venv/bin/python deploy/csp_check.py --inject   the live site, with the policy
                                                                 in deploy/Caddyfile added to
                                                                 each page (try a change first)
    ... --site http://localhost:4173 --inject                    a local build

Read-only: plain page loads. The page-view beacon is blocked, so a run is
not counted as a visitor, and no link that leaves the site is clicked.
Exit 1 when anything was refused.
"""
import argparse
import os
import re
import sys

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
PAGES = ["/", "/catalog", "/catalog?game=magic", "/catalog/onepiece/620747", "/catalog/pokemon/233226",
         "/about", "/reports", "/articles", "/sets", "/sets/onepiece", "/guides", "/guides/faq",
         "/guides/psa-10-vs-raw", "/login", "/register", "/portfolio", "/privacy", "/terms", "/contact",
         "/no-such-page"]
# The newest written pages change every week; these two kinds are found on the site itself.
FIND = [("/articles", r'href="(?:https://cardstock\.guide)?(/articles/[a-z0-9-]+)"'),
        ("/reports", r'href="(?:https://cardstock\.guide)?(/reports/[a-z0-9-]+)"')]
LISTEN = """
window.__csp = [];
document.addEventListener('securitypolicyviolation', e => window.__csp.push(
  e.violatedDirective + ' | ' + (e.blockedURI || 'inline').slice(0, 90) + ' | '
  + (e.sourceFile || '').slice(-50) + ':' + e.lineNumber));
"""


def policy_in_caddyfile():
    with open(os.path.join(HERE, "Caddyfile"), encoding="utf-8") as f:
        m = re.search(r'Content-Security-Policy "([^"]+)"', f.read())
    if not m:
        sys.exit("no Content-Security-Policy line in deploy/Caddyfile")
    return m.group(1)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--site", default="https://cardstock.guide")
    ap.add_argument("--inject", action="store_true",
                    help="add the Caddyfile's policy to every page instead of trusting the server's header")
    args = ap.parse_args()
    site = args.site.rstrip("/")
    policy = policy_in_caddyfile()
    if site.startswith("http://"):
        # this directive would turn a local http build's own files into https requests
        policy = policy.replace("; upgrade-insecure-requests", "")

    def with_policy(route):
        req = route.request
        if req.resource_type == "document" and req.url.startswith(site):
            r = route.fetch()
            route.fulfill(response=r, headers={**r.headers, "content-security-policy": policy})
        else:
            route.continue_()

    refused, unprotected = {}, []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        pages = list(PAGES)
        for label, view in (("desktop", {"width": 1440, "height": 900}), ("phone", {"width": 390, "height": 844})):
            ctx = browser.new_context(viewport=view)
            ctx.route("**/px*", lambda r: r.abort())
            if args.inject:
                ctx.route("**/*", with_policy)
            ctx.add_init_script(LISTEN)
            if label == "desktop":                     # find one written article and one report to open
                for index, pattern in FIND:
                    page = ctx.new_page()
                    try:
                        page.goto(site + index, wait_until="networkidle", timeout=45000)
                        found = re.findall(pattern, page.content())
                        pages += found[:1]
                    except Exception:
                        pass
                    page.close()
            for path in pages:
                page = ctx.new_page()
                said = []
                page.on("console", lambda m: said.append(m.text[:220])
                        if "Content Security Policy" in m.text else None)
                try:
                    resp = page.goto(site + path, wait_until="networkidle", timeout=45000)
                    if not args.inject and resp and "content-security-policy" not in resp.headers:
                        unprotected.append(path)
                    page.mouse.wheel(0, 2500)
                    page.wait_for_timeout(500)
                    # Open what opens: the game picker, menus, tabs. The logo
                    # is a link home on a desktop, so it is only tapped on a phone.
                    taps = [".game-picker button", "button[aria-haspopup]", ".tabs button", "[role=tab]"]
                    if label == "phone":
                        taps.insert(0, ".navbar__brand")
                    for sel in taps:
                        for el in page.query_selector_all(sel)[:3]:
                            try:
                                el.click(timeout=800)
                                page.wait_for_timeout(200)
                            except Exception:
                                pass
                    page.wait_for_timeout(400)
                    for v in set(page.evaluate("window.__csp || []")) | set(said):
                        refused.setdefault(v, []).append(f"{label} {path}")
                except Exception as e:
                    refused.setdefault("could not load: " + str(e)[:100], []).append(f"{label} {path}")
                page.close()
            ctx.close()
        browser.close()

    print(f"{len(pages)} pages x 2 widths on {site}" + (" (policy injected)" if args.inject else ""))
    for path in sorted(set(unprotected)):
        print(f"NO POLICY  {path} was served without a Content-Security-Policy header")
    for what, where in sorted(refused.items(), key=lambda kv: -len(kv[1])):
        print(f"REFUSED  x{len(where)}  {what}\n         first on: {where[0]}")
    if refused or unprotected:
        sys.exit(1)
    print("nothing refused")


if __name__ == "__main__":
    main()
