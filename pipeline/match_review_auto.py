#!/usr/bin/env python3
"""The card link review, done by a Claude call instead of by eye (2026-12-10).

match_review.py is a page that asked a person to confirm every new or changed
link between one of our cards and its PriceCharting page, and the nightly
opened it whenever anything waited. On 2026-12-10 it held 2,816 links (nearly
all re-pointed by repoint_foil_pages in November, which wrote the override
but never the review mark, so they had sat out of the graded forecasts for
three weeks) and 118 held suggestions, and the user said: "stop doing the
card link review. I just want to do a claude call to review and confirm
those."

The same two queues are now ruled on by a headless `claude -p` call:

  link        a card's page in the match table that is not confirmed at that
              page (pc_match_reviewed.csv). Until it is, forecast_predict
              keeps the card out of the graded models.
                confirm -> a "claude" row in pc_match_reviewed.csv
                doubt   -> left as it is, and not asked again
  suggestion  a page pc_link_suggest found for an unlinked card that the
              nightly matcher would not take on its own
              (pc_link_suggestions.csv, every source but the exact one).
                link    -> an override row and a review mark; the next
                           pc-match links it (what the page's Link button did)
                drop    -> the row leaves the file
                unsure  -> left as it is, and not asked again

A yes from Claude is set aside when code can see it is wrong: the collector
numbers differ, two pages were picked for one card, or the card was linked
by other means in the meantime. A card with an override row is never asked
about: a person or a tool decided it, an unlink (page 0) included, and its
held suggestions leave the file unasked. The costs are not alike, and the prompt says
so: a doubt costs a card its graded forecast or its graded prices, a wrong
yes shows another card's prices.

Every verdict goes to ml_data/pc_link_claude_review.csv with its reason.

    match_review_auto.py                 the night's step: 400 items, 30 minutes
    match_review_auto.py --dry-run       ask and print; write nothing
    match_review_auto.py --limit 5000 --max-minutes 240 --workers 3    a backlog
    match_review_auto.py --again         ask again what was doubted or unsure
"""
import argparse
import csv
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import match_review as mr
from _paths import DATA_DIR as BASE, PC_DB
from games import GAMES, db_path
from report_editorial import _find_cli

LEDGER_CSV = os.path.join(mr.ML_DATA, "pc_link_claude_review.csv")
LEDGER_FIELDS = ["at", "kind", "game", "product_id", "pc_id", "verdict", "applied", "reason"]
EXACT = "page-embedded tcg-id"          # build_pricecharting links these itself
HOLD_PREFIX = "variant page — needs review: "

MODEL = "claude-sonnet-5"               # the model the article writer uses
EFFORT = "high"
CALL_TIMEOUT = 900                      # s for one batch
BATCH = 60                              # items in one call
LIMIT = 400                             # items in one run
MAX_MINUTES = 30                        # no new call starts after this
PRICE_FILE_DAYS = 30                    # a page price older than this is not shown
TITLE_FETCHES = 40                      # pages read in one run for a title not on file

LINK_VERDICTS = ("confirm", "doubt")
SUGGESTION_VERDICTS = ("link", "drop", "unsure")
SETTLED = ("doubt", "unsure")           # asked once; --again asks them again

PROMPT = """You are checking links between trading cards in a price guide's catalog \
(the names come from TCGplayer) and the PriceCharting page each card is tied to. The \
graded prices a card shows come from its PriceCharting page, so a link to the wrong \
page shows another card's prices. Rule on every item below.

Two kinds of item:
- "link": the card is already tied to this page and nobody has confirmed it. Answer \
"confirm" or "doubt".
- "suggestion": the card has no page yet and this one was found for it. Answer \
"link", "drop" or "unsure".

Each item gives our card (name, set, number, rarity, its printings, the printing its \
main price is for as "priced_on", that price as "our_price"), the page (title, set, \
its ungraded price as "page_price" when known), whether the page itself names our \
TCGplayer product ("page_lists_our_product"), and a note on why it is asked.

It is the right page when all of these hold:
1. The same card. The names agree apart from spelling, case, punctuation and how a \
variant is written. PriceCharting writes a variant in [brackets], TCGplayer in \
(parentheses): "(Borderless)" is "[Borderless]", "(Extended Art)" is "[Extended Art]", \
"(Showcase)" is "[Showcase]", "(Alternate Art)" is "[Alternate Art]" or "[Alt Art]". \
A four-digit "(0324)" in our name is only the collector number.
2. The same set, allowing for how each site names it.
3. The same collector number where both show one ("207/204" is "#207").
4. The same variant. A plain page is wrong for a card whose name says it is a \
showcase, borderless, extended-art, alternate-art, serialized, signed, stamped, \
event, prize, promo or 1st-edition copy, and the other way round. A signed card's \
page is titled "[... Autograph]". A rarity in our name is a variant too, \
"(Starlight Rare)", "(Collector's Rare)", "(Ultimate Rare)", "(Quarter Century \
Secret Rare)", or shortened as in "(UTR)" for Ultimate Rare: its page carries that \
rarity in [brackets], "[Ultimate Rare 1st Edition]", and a page without it is the \
ordinary printing's page, whatever its edition.
   Magic is the exception to reading the label alone: there every variant of a card \
has its own collector number within its set. When our number and the page's number \
are both shown and equal, the set agrees and the two prices are within about twice \
of each other, the page is the right one even if it words the variant differently or \
not at all: PriceCharting titles many of our "(Borderless)" cards "[Extended Art]", \
and some variant pages carry no bracket. With the numbers equal but the prices far \
apart, or the sets different, doubt it. This holds for Magic only: in Yu-Gi-Oh! every \
rarity of a card shares one number.
5. The same finish. PriceCharting often has one page for the plain card and one \
titled "[Foil]" (or "[... Foil]") for its foil printing.
   - priced_on is "Normal" and the card also has a foil printing: the foil page is \
the WRONG page, it carries the foil's prices. The plain page is the right one.
   - priced_on is a foil printing, or foil is the card's only printing, or its name \
says it is the foil ("(Surge Foil)"): the foil page is right and the plain page wrong.
   - the card has ONE printing, not a foil one, and the page says Foil: it can still \
be the card's own page. Accept it only when page_price is given and is within about \
three times our_price either way.
   - other printing names work the same way: "1st Edition" against "Unlimited", \
"Cold Foil", "Holofoil", "Reverse Holofoil". The page must be for the printing in \
priced_on.
6. The prices do not contradict it. When both prices are given, our_price is 2 or \
more, and one is over five times the other, accept the page only if everything else \
matches exactly, and never across a difference in finish or variant.

"page_lists_our_product": true means PriceCharting itself ties that page to our \
product. That is strong evidence about the CARD and none about the finish or the \
variant: PriceCharting hangs a showcase or signed copy on the plain card's page, and \
lists one product on both its plain and its foil page. false means the page names a \
different product: doubt it unless the titles match exactly.

Items that share a "same_card_as" list are two pages for one card. Link at most one \
of them, the one for the printing in priced_on, and drop the other. If you cannot \
tell which, answer unsure for all of them.

When the facts do not settle it, answer "doubt" or "unsure". A card left unconfirmed \
only goes without graded forecasts; a wrong yes puts another card's prices on its \
page. Do not look anything up and do not use tools: rule from the facts given.

Answer with ONLY a JSON object and no markdown fence:
{{"verdicts": [{{"id": 1, "verdict": "confirm", "reason": "at most 15 words"}}]}}
One entry per item, every id present.

ITEMS
{items}
"""


def now_utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def money(s):
    try:
        return round(float(str(s).replace("$", "").replace(",", "").strip()), 2)
    except ValueError:
        return None


# ------------------------------------------------------------------ the facts

def card_facts(game, pids):
    """product_id -> our card as the catalog has it."""
    out = {}
    pids = list(pids)
    if not pids:
        return out
    conn = sqlite3.connect(f"file:{db_path(game)}?mode=ro", uri=True, timeout=30)
    try:
        for i in range(0, len(pids), 800):
            part = pids[i:i + 800]
            marks = ",".join("?" * len(part))
            try:
                rows = conn.execute(
                    f"SELECT product_id, name, set_name, card_number, rarity, near_mint_price, "
                    f"printings, base_printing FROM cards WHERE product_id IN ({marks})", part).fetchall()
            except sqlite3.OperationalError:          # a game without the printing columns
                rows = [r + (None, None) for r in conn.execute(
                    f"SELECT product_id, name, set_name, card_number, rarity, near_mint_price "
                    f"FROM cards WHERE product_id IN ({marks})", part)]
            for pid, name, set_name, number, rarity, nm, printings, base in rows:
                try:
                    prs = json.loads(printings) if printings else []
                except ValueError:
                    prs = []
                out[pid] = {"name": name, "set": set_name, "number": number, "rarity": rarity,
                            "price": nm, "printings": prs if isinstance(prs, list) else [],
                            "base": base}
    finally:
        conn.close()
    return out


_PAGES = {}


def page_facts(game):
    """pc_id -> (set, title, ungraded price, tcg id) from the newest price file
    the sweep left for the game; {} when there is none or it is old."""
    if game in _PAGES:
        return _PAGES[game]
    out = {}
    files = [os.path.join(BASE, f"pricecharting_{game}{s}.csv") for s in ("_scraped", "")]
    files = [f for f in files if os.path.exists(f)]
    if files:
        path = max(files, key=os.path.getmtime)
        if time.time() - os.path.getmtime(path) < PRICE_FILE_DAYS * 86400:
            with open(path, newline="", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    try:
                        pc = int(r["id"])
                    except (KeyError, ValueError):
                        continue
                    tcg = (r.get("tcg-id") or "").strip()
                    out[pc] = (r.get("console-name") or "", r.get("product-name") or "",
                               money(r.get("loose-price")), int(tcg) if tcg.isdigit() else None)
    _PAGES[game] = out
    return out


def load_overrides():
    """(game, product_id) -> (pc_id, note); a later row wins, as pc-match reads it."""
    out = {}
    if os.path.exists(mr.OVERRIDES_CSV):
        with open(mr.OVERRIDES_CSV, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                try:
                    out[(r["game"], int(r["product_id"]))] = (int(r["pc_id"]), r.get("note") or "")
                except (KeyError, ValueError):
                    continue
    return out


def linked_now(game):
    conn = sqlite3.connect(f"file:{PC_DB}?mode=ro", uri=True, timeout=60)
    try:
        return {pid: (pc, name, console, ungraded) for pid, pc, name, console, ungraded in conn.execute(
            "SELECT product_id, pc_id, pc_name, pc_console, ungraded FROM pricecharting "
            "WHERE game=? AND pc_id IS NOT NULL", (game,))}
    finally:
        conn.close()


def load_ledger():
    """(kind, game, product_id, pc_id) -> the last verdict on file."""
    out = {}
    if os.path.exists(LEDGER_CSV):
        with open(LEDGER_CSV, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                try:
                    out[(r["kind"], r["game"], int(r["product_id"]), int(r["pc_id"]))] = r["verdict"]
                except (KeyError, ValueError):
                    continue
    return out


def append_ledger(rows):
    if not rows:
        return
    new = not os.path.exists(LEDGER_CSV)
    with open(LEDGER_CSV, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LEDGER_FIELDS)
        if new:
            w.writeheader()
        w.writerows(rows)


def load_held():
    """The suggestions the matcher will not take on its own."""
    if not os.path.exists(mr.SUGGEST_CSV):
        return []
    with open(mr.SUGGEST_CSV, newline="", encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if r.get("source") != EXACT]


# ------------------------------------------------------------------ the queue

_PAGE_NUM = re.compile(r"#\s*0*(\d+)\s*$")


def number_conflict(our_number, our_name, page_title):
    """Both sides show a plain collector number and they differ (the check
    build_pricecharting.vet_exact makes before it links a page unseen)."""
    ours = re.sub(r"^0+", "", (our_number or "").split("/")[0].strip())
    m = _PAGE_NUM.search(page_title or "")
    return bool(ours.isdigit() and m and m.group(1) != ours
                and "token" not in (our_name or "").lower())


def gather(games, again=False):
    """-> (items, spent). items: every link and held suggestion waiting for a
    ruling, with its facts. spent: held suggestions whose card has been linked
    or decided by an override since; they leave the file without a call."""
    reviewed = mr.load_reviewed()
    overrides = load_overrides()
    ledger = {} if again else load_ledger()
    held = load_held()
    items, spent = [], []
    for game in games:
        linked = linked_now(game)
        pages = page_facts(game)
        todo = [(pid, row) for pid, row in linked.items() if reviewed.get((game, pid)) != row[0]]
        mine = [r for r in held if r["game"] == game]
        cards = card_facts(game, {pid for pid, _ in todo} | {int(r["product_id"]) for r in mine})

        for pid, (pc_id, pc_name, pc_console, ungraded) in sorted(todo, reverse=True):
            if ledger.get(("link", game, pid, pc_id)) in SETTLED:
                continue
            card = cards.get(pid)
            if not card:
                continue                        # the card left the catalog
            console, title, loose, tcg = pages.get(pc_id, (None, None, None, None))
            was = reviewed.get((game, pid))
            notes = []
            if was is not None:
                old = pages.get(was)
                notes.append(f"the link changed since its last review (it was page {was}"
                             + (f", \"{old[1]}\"" if old and old[1] else "") + ")")
            else:
                notes.append("a new link")
            ov = overrides.get((game, pid))
            if ov and ov[0] == pc_id and ov[1]:
                notes.append("set by hand or by a tool: " + ov[1][:160])
            if card["name"] and mr.EVENT_QUALIFIER.search(card["name"]) and "[" not in (title or pc_name or ""):
                notes.append("our name carries an event or promo qualifier and the page title has no [variant]")
            # A link made from an override has no page row to copy a title
            # from: pc-match stores our own name in its place. Comparing that
            # with our name proves nothing, so the page is read for its title.
            untitled = not title and (not pc_name or pc_name == card["name"])
            items.append({"kind": "link", "game": game, "product_id": pid, "pc_id": pc_id,
                          "card": card, "page_title": None if untitled else (title or pc_name),
                          "page_set": console or pc_console,
                          "page_price": loose if loose is not None else ungraded,
                          "lists_ours": None if tcg is None else tcg == pid,
                          "note": "; ".join(notes), "untitled": untitled})

        for r in mine:
            pid, pc_id = int(r["product_id"]), int(r["pc_id"])
            ov = overrides.get((game, pid))
            if pid in linked:
                spent.append((r, f"the card is linked to page {linked[pid][0]}"))
                continue
            if ov:
                # An override decides its card, a hand-made unlink (page 0)
                # included: the matcher drops an exact suggestion for such a
                # card too. First run, 2026-12-10: three Ultimate Rares that
                # were taken off the ordinary card's page by hand got its
                # [1st Edition] page suggested, and the answer was "link".
                spent.append((r, f"an override ties the card to page {ov[0]}" if ov[0]
                              else "the card was unlinked by hand; its override row decides it"))
                continue
            if ledger.get(("suggestion", game, pid, pc_id)) in SETTLED:
                continue
            card = cards.get(pid)
            if not card:
                spent.append((r, "the card is not in the catalog"))
                continue
            console, title, loose, _tcg = pages.get(pc_id, (None, None, None, None))
            why = r.get("source") or ""
            why = why[len(HOLD_PREFIX):] if why.startswith(HOLD_PREFIX) else why
            notes = ["held because: " + why] if why else []
            items.append({"kind": "suggestion", "game": game, "product_id": pid, "pc_id": pc_id,
                          "card": card, "page_title": r.get("pc_name") or title,
                          "page_set": console or r.get("console") or None, "page_price": loose,
                          "lists_ours": True,          # the suggestion came from the page's own TCGplayer id
                          "note": "; ".join(notes), "row": r})
    return items, spent


def read_page(pc_id):
    """(the page's title, the TCGplayer ids it names) or (None, None)."""
    from pc_link_suggest import page_ids_and_title     # imports the crawler; only when needed
    ids, title, _status = page_ids_and_title(pc_id)
    return (title, ids) if ids is not None and title else (None, None)


def fill_titles(items, limit=TITLE_FETCHES):
    """Read the page of each link whose title is not on file. -> the items
    that can be asked about; one whose page could not be read waits for the
    next run (it is not ruled on, so it is not settled either)."""
    out, read = [], 0
    for it in items:
        if it.get("untitled"):
            title = ids = None
            if read < limit:
                read += 1
                title, ids = read_page(it["pc_id"])
            if not title:
                continue
            it["page_title"], it["lists_ours"], it["untitled"] = title, it["product_id"] in ids, False
        out.append(it)
    return out


def batches(items, size=BATCH):
    """Lists of at most `size` items, one game each, with a card's pages kept
    together (two suggestions for one card are ruled on as a pair)."""
    groups = {}
    for it in items:
        groups.setdefault((it["game"], it["kind"], it["product_id"]), []).append(it)
    out, cur, game = [], [], None
    for (g, _kind, _pid), group in groups.items():
        if cur and (g != game or len(cur) + len(group) > size):
            out.append(cur)
            cur = []
        game = g
        cur += group
    if cur:
        out.append(cur)
    return out


def describe(batch):
    """The batch as Claude gets it: one compact JSON object per line."""
    same = {}
    for n, it in enumerate(batch, 1):
        if it["kind"] == "suggestion":
            same.setdefault(it["product_id"], []).append(n)
    lines = []
    for n, it in enumerate(batch, 1):
        c = it["card"]
        d = {"id": n, "kind": it["kind"], "game": GAMES[it["game"]]["label"],
             "our_card": c["name"], "our_set": c["set"], "our_number": c["number"],
             "our_rarity": c["rarity"], "our_printings": c["printings"] or None,
             "priced_on": c["base"], "our_price": c["price"],
             "page_title": it["page_title"], "page_set": it["page_set"],
             "page_price": it["page_price"], "page_lists_our_product": it["lists_ours"],
             "note": it["note"] or None}
        if it["kind"] == "suggestion" and len(same[it["product_id"]]) > 1:
            d["same_card_as"] = [m for m in same[it["product_id"]] if m != n]
        lines.append(json.dumps({k: v for k, v in d.items() if v is not None}, ensure_ascii=False))
    return "\n".join(lines)


# ------------------------------------------------------------------ the call

def claude_cmd(cli):
    """The call has no tools at all (--tools "", no MCP servers). Its prompt
    carries page titles written by an outside site, and a headless session
    otherwise starts with this machine's allow rules; checked 2026-12-10 that
    with the flags a request to write a file writes none."""
    return [cli, "-p", "--model", os.environ.get("TCG_LINK_REVIEW_MODEL", MODEL),
            "--effort", os.environ.get("TCG_LINK_REVIEW_EFFORT", EFFORT),
            "--tools", "", "--strict-mcp-config",
            "--output-format", "text"]


def ask(cli, prompt):
    """-> (reply text, None) or (None, what went wrong). The CLI prints its
    reason for a failure on stdout, so both streams are kept."""
    try:
        out = subprocess.run(claude_cmd(cli), input=prompt, capture_output=True, text=True,
                             timeout=int(os.environ.get("TCG_LINK_REVIEW_TIMEOUT", CALL_TIMEOUT)))
    except (subprocess.TimeoutExpired, OSError) as e:
        return None, type(e).__name__
    if out.returncode != 0:
        said = (out.stderr.strip() or out.stdout.strip())[-200:]
        return None, f"exit {out.returncode}: {said}"
    return out.stdout, None


def parse(reply, batch):
    """{position in the batch: (verdict, reason)} for every answer that names
    an item of this batch and a verdict its kind allows."""
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", (reply or "").strip())
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        return {}
    try:
        data = json.loads(raw[start:end + 1])
    except ValueError:
        return {}
    out = {}
    answers = data.get("verdicts") if isinstance(data, dict) else None
    for v in answers if isinstance(answers, list) else []:
        if not isinstance(v, dict):
            continue
        try:
            n = int(v.get("id"))
        except (TypeError, ValueError):
            continue
        if not 1 <= n <= len(batch) or (n - 1) in out:
            continue
        verdict = str(v.get("verdict") or "").strip().lower()
        allowed = LINK_VERDICTS if batch[n - 1]["kind"] == "link" else SUGGESTION_VERDICTS
        if verdict in allowed:
            out[n - 1] = (verdict, " ".join(str(v.get("reason") or "").split())[:200])
    return out


# ------------------------------------------------------------------ the rulings

def rule(batch, verdicts):
    """What to do with each answered item. -> [(item, verdict, action, reason)],
    action one of confirm, link, drop, keep. A yes that code can see is wrong
    becomes a keep, with why in the reason."""
    picked = {}
    for i, (verdict, _) in verdicts.items():
        if verdict == "link":
            picked.setdefault(batch[i]["product_id"], []).append(i)
    out = []
    for i, (verdict, reason) in sorted(verdicts.items()):
        it = batch[i]
        action = {"confirm": "confirm", "link": "link", "drop": "drop"}.get(verdict, "keep")
        if action in ("confirm", "link") and number_conflict(
                it["card"]["number"], it["card"]["name"], it["page_title"]):
            verdict, action = ("doubt" if it["kind"] == "link" else "unsure"), "keep"
            reason = "set aside, the collector numbers differ. Claude said: " + reason
        elif action == "link" and len(picked[it["product_id"]]) > 1:
            verdict, action = "unsure", "keep"
            reason = "set aside, two pages were picked for one card. Claude said: " + reason
        out.append((it, verdict, action, reason))
    return out


def apply(rulings, dry=False):
    """Carry the rulings out. -> [(item, ledger row)], the row as written."""
    stamp, rows, done_items = now_utc(), [], []
    linked_cards = set()
    for it, verdict, action, reason in rulings:
        game, pid, pc_id = it["game"], it["product_id"], it["pc_id"]
        done = {"confirm": "confirmed", "link": "linked", "drop": "dropped", "keep": "left"}[action]
        if action == "link":
            ov = load_overrides().get((game, pid))
            if (game, pid) in linked_cards or ov:
                verdict, action, done = "unsure", "keep", "left"
                reason = "set aside, the card was linked by other means. Claude said: " + reason
        if not dry:
            if action == "confirm":
                mr.append_reviewed([[game, pid, pc_id, "claude", stamp]])
            elif action == "link":
                mr.append_override(game, pid, pc_id,
                                   f"linked by the Claude review {stamp[:10]}: {reason}"[:240])
                mr.append_reviewed([[game, pid, pc_id, "linked", stamp]])
                mr.drop_suggestions(lambda r: not (r["game"] == game and int(r["product_id"]) == pid))
            elif action == "drop":
                mr.drop_suggestions(lambda r: not (r["game"] == game and int(r["product_id"]) == pid
                                                   and int(r["pc_id"]) == pc_id))
        if action == "link":
            linked_cards.add((game, pid))
        rows.append({"at": stamp, "kind": it["kind"], "game": game, "product_id": pid, "pc_id": pc_id,
                     "verdict": verdict, "applied": done, "reason": reason})
        done_items.append(it)
    if not dry:
        append_ledger(rows)
    return list(zip(done_items, rows))


def clear_spent(spent, dry=False):
    if not spent:
        return []
    stamp = now_utc()
    gone = {(r["game"], int(r["product_id"]), int(r["pc_id"])) for r, _ in spent}
    rows = [{"at": stamp, "kind": "suggestion", "game": r["game"], "product_id": int(r["product_id"]),
             "pc_id": int(r["pc_id"]), "verdict": "spent", "applied": "dropped", "reason": why}
            for r, why in spent]
    if not dry:
        mr.drop_suggestions(lambda r: (r["game"], int(r["product_id"]), int(r["pc_id"])) not in gone)
        append_ledger(rows)
    return rows


def name_of(it):
    return f"[{it['game']}] {it['product_id']} {it['card']['name']} -> {it['pc_id']} {it['page_title']}"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--games", help="comma-separated (default: every game)")
    ap.add_argument("--limit", type=int, default=LIMIT, help="most items to ask about in this run")
    ap.add_argument("--max-minutes", type=float, default=MAX_MINUTES,
                    help="start no new call after this long")
    ap.add_argument("--batch", type=int, default=BATCH, help="items in one call")
    ap.add_argument("--workers", type=int, default=1, help="calls running at once")
    ap.add_argument("--again", action="store_true", help="ask again what was doubted or unsure")
    ap.add_argument("--dry-run", action="store_true", help="ask and print; write nothing")
    args = ap.parse_args()
    games = [g for g in (args.games.split(",") if args.games else GAMES) if g in GAMES]

    items, spent = gather(games, again=args.again)
    cleared = clear_spent(spent, dry=args.dry_run)
    if cleared:
        print(f"match_review_auto: {len(cleared)} held suggestion(s) dropped, their card is already decided")
    waiting = len(items)
    if not waiting:
        print("card links: nothing to review")
        return
    cli = _find_cli()
    if not cli:
        print(f"match_review_auto: the Claude call failed (no claude CLI found); {waiting} item(s) wait")
        return
    work = batches(fill_titles(items[:args.limit]), args.batch)
    stop_at = time.time() + args.max_minutes * 60

    def one(batch):
        if time.time() > stop_at:
            return batch, None, "out of time"
        reply, err = ask(cli, PROMPT.format(items=describe(batch)))
        return batch, reply, err

    count = {"confirmed": 0, "doubt": 0, "linked": 0, "dropped": 0, "unsure": 0}
    asked = failed = 0
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        for batch, reply, err in pool.map(one, work):
            if err == "out of time":
                continue
            asked += len(batch)
            if err:
                failed += 1
                print(f"match_review_auto: the Claude call failed ({err}); {len(batch)} item(s) wait")
                continue
            verdicts = parse(reply, batch)
            if not verdicts:
                failed += 1
                print(f"match_review_auto: no usable answer for {len(batch)} item(s); they wait")
                continue
            for it, row in apply(rule(batch, verdicts), dry=args.dry_run):
                key = row["applied"] if row["applied"] != "left" else row["verdict"]
                count[key] = count.get(key, 0) + 1
                if row["applied"] != "confirmed" or args.dry_run:
                    print(f"  {row['verdict']:8} {name_of(it)}: {row['reason']}")
            sys.stdout.flush()
    ruled = sum(count.values())
    left = waiting - ruled
    print(f"card links: {count['confirmed']:,} confirmed, {count['doubt']:,} doubted; "
          f"suggestions: {count['linked']:,} linked, {count['dropped']:,} dropped, "
          f"{count['unsure']:,} unsure; {left:,} left for the next run"
          + (" (DRY RUN, nothing written)" if args.dry_run else ""))


if __name__ == "__main__":
    main()
