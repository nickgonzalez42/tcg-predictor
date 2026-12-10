#!/usr/bin/env python3
"""
Claude-written prose for the per-game articles (2026-11-06, user request:
"two reports per game, per week ... a bit more like a traditional article
with a mix of images, infographics, and text").

Same contract as report_editorial.py: game_articles.py computes every number
and hands them over as a facts pack; one headless `claude -p` call writes the
headline, the lede, one paragraph per section, a header per section, the
picture captions and the closing line. The model may only restate numbers
from the pack, never invent a figure, a cause or a news event; the output is
strict JSON of plain-text strings, tag-stripped here and HTML-escaped at the
injection site; any failure leaves the caller on its templated sentences.

Voice: dry and plain since 2026-12-10 (user: "remove all mannered prose, lose
the jokes but keep the tone"). Until then it was the classic Cracked.com
house style installed on 2026-11-06: a governing metaphor in the first
sentence, one comic swerve per fact, a refrain, captions as a second joke
track, headers that were jokes. The deadpan, done-the-reading tone is kept;
the metaphor, the jokes, the refrain and the punch-line fragments are gone,
and the answer's format no longer asks for any of them. The weekly reports
(report_editorial.py) have their own prompt and were not changed.

Set TCG_REPORT_PROSE=0 to disable (shared switch with the weekly reports).
"""

import json
import os
import re
import subprocess
import sys

from report_editorial import _clean, _find_cli, _headline, cli_said, writer_cmd, writer_timeout

LIMITS = {"headline": 12, "lede": 85, "closer": 32}
SECTION_LIMIT = 95
# The writer is told the limits above and lands on them: the median section
# in 66 saved replies (2026-11-07..27) is 93 words. A field over its limit
# is dropped whole and the templated line stands in, which threw away 23 of
# 405 written sections, 16 of them for being 1 to 10 words over (the stub
# paragraphs in the Pokemon Secret and Flesh and Blood Marvel articles). A
# section or a lede may run this many words over. A section longer still is
# cut back to the whole sentences that fit (a 119-word sales paragraph was
# two sentences of 104 words and a closing line); only when too little is
# left, under KEEP_LEAST of the limit, does it drop, and it says so.
OVER = 10
KEEP_LEAST = 0.6
_ABBREV = re.compile(r"\b(?:Mr|Mrs|Ms|Dr|St|Jr|Sr|vs|No)\.$")


def _trim(text, limit):
    """text cut back to whole sentences within limit words; None when fewer
    than KEEP_LEAST of SECTION_LIMIT would be left or nothing can be cut."""
    sents = re.split(r"(?<=[.!?])\s+", text.strip())
    while len(sents) > 1:
        sents.pop()
        kept = " ".join(sents)
        if _ABBREV.search(kept):                  # "... from Dr." is not an ending
            continue
        if len(kept.split()) <= limit:
            return kept if len(kept.split()) >= KEEP_LEAST * SECTION_LIMIT else None
    return None
CAPTION_LIMIT = 20
HEADER_LIMIT = 9

VOICE = """\
Voice (user rule, 2026-12-10: "remove all mannered prose, lose the jokes but \
keep the tone"). The tone is a dry, level explainer who has done the reading \
and is not selling anything: deadpan, exact, unimpressed by hype, at ease \
saying that a number is small or that the model was wrong. That stays. The \
performance goes. No jokes and no punch lines. No metaphors, similes or \
governing image. No refrain or callback. No sentence fragments or one-word \
sentences for effect. No pop-culture references. No imagined lines from a \
card, no reading a card's name against its price, no rhetorical questions, \
no teasing the reader, no winking asides in parentheses. \
Write plain declarative sentences: a checkable fact, then the fact that \
gives it meaning (the same cards a month or a year earlier, the game's other \
cards, the earlier sets at the same age). Concrete nouns, ordinary verbs, \
the numbers doing the work. "You" is the collector reading; "we" is \
CardStock. A plain observation may stand on its own without a kicker. \
Headers are Title Case statements of what the section found. Captions say \
what the picture or chart shows. End on a fact: no summary, no moral, no \
"in conclusion". Never a real company or player by name.\
"""

RULES = """\
Hard rules:
- Use ONLY numbers present in the facts pack, rounded exactly as given. \
Never invent a figure, a cause, a news event, a tournament result, a ban, a \
reprint, or any reason for a move. You may set facts from the pack side by \
side; you may not assert an outside explanation.
- No profanity of any kind, no slurs, no sexual content. No buy, sell or \
hold advice, no "now is the time", no urgency, no exclamation points.
- NEVER use an em dash or an en dash anywhere. Use a period, comma, colon, \
semicolon, or parentheses instead.
- Plain text only: no HTML, no markdown, no links, no quotation marks \
around card names. Name cards exactly as the pack spells them.
- Never use the words "graded", "horizon", "cohort", "calibration", "P/L" \
or "cost basis" (a card or set name that contains one is spelled as the pack \
spells it). Say "forecast" or "call", "checked", "window", "inside the range".
- Numbers in one style: a percentage is the figure and the word percent \
(16.9 percent), a fall is "down 16.9 percent" or "-16.9 percent", never \
"negative 16.9" and never the % sign; money is $1,594, never "1,594 dollars".
- Never end a paragraph, the lede or the closer on a short tag line that \
begins with "Still" ("Still undercard.", "Still falling."). End on the fact.
- Write a date the way a reader would (June 1, 2026, or the week of June 1), \
never as the pack stores it (2026-06-01).
- "We" is CardStock; "the model" is our price forecaster, and it is allowed \
to be wrong in print.\
"""

# The user's own sentence, in every article's prompt word for word since
# 2026-12-10 ("For all of our articles, add this prompt: Please remove all
# mannered prose."). The same afternoon the voice notes were rewritten to
# agree with it; before that the first article written with it still opened
# on a metaphor, because the notes above asked for one.
PLAIN = "Please remove all mannered prose."

# What a card IS, for the writer. The reports' LORE block invites two or
# three touches of a character's story "for colour", read against the price;
# that is a flourish, so articles get only this.
ABOUT = """\
Where a card carries an "about" line in the facts (its type, crew, source \
series, traits), that says which character or thing the card is. You may \
use it to say in a few plain words what a card is when that helps a reader \
place it. Do not tell its story, and never give it as a reason a price moved.\
"""

PROMPT = """You are the editor of CardStock, a trading-card price site, writing one \
article for collectors. Below is the complete, machine-computed facts pack \
(JSON) for this article. Write the prose around those numbers.

{voice}

{rules}

{lore}

The article is a {kind_desc}. Its sections, in order, each with a picture \
or a chart the caption goes under:
{sections}

{recent}CLAIMS: say only what the facts measure (user rule, 2026-11-11). A comparison \
is named by what it covers ("the last five releases", "the six sets we can \
compare at this age"); never "every", "all" or "any" earlier set, never "ever", \
"of all time", "in history" or "record", unless a fact states exactly that.

{plain}

Return ONLY a JSON object (no code fences, no commentary) with:
- "headline": the article title, max {headline} words, Title Case, no final \
period, no quotation marks, no date. It must name {headline_names} and carry \
one real number from the pack. The title is straight (user rule, 2026-11-10: \
"tone down the snarkiness on the titles"): a plain, factual statement of the \
main finding, the kind a newspaper's markets page would run; the voice lives \
in the body. No tag line after a comma, no "Probably", "Somehow", "As \
Advertised" or "Nobody Sends Help", no joke. When the facts carry "context" \
(user rule, 2026-11-10: most sets fall after release, so a drop alone is not \
news), the title states the set's standing against the earlier sets at the \
same age, better or worse than typical, with the number: "Heroines Vol. 2 Is \
Down 16.9 Percent, Holding Up Better Than Most One Piece Sets at Day 8", \
"Reality Fracture Is Down 44 Percent, Worse Than Every Recent Magic Set at \
This Age", "Hyperia City Is Tracking a Typical Lorcana Set a Month In". \
Without "context": "Reality Fracture's Chase Cards Fell 44.3 Percent in a \
Month".
- "lede": 3 to 4 sentences opening the article (max {lede} words): the \
headline numbers from "totals", stated plainly with what they cover, and, \
when "context" is present, the standing against the earlier sets at this age \
in plain words (what a typical set of this game had done by now, and where \
this one sits). No scene-setting and no image.
- "sections": object mapping each section key above to one paragraph of 3 \
to 5 sentences (max {section} words each) grounded in that section's facts.
- "headers": object mapping each section key to its Title Case header (max \
{header} words): a plain statement of what the section found.
- "captions": object mapping each section key to one caption for its picture \
or chart (max {caption} words): what it shows.
- "closer": one or two plain sentences that end the article on a fact from \
the pack worth remembering (max {closer} words). No joke, no moral, no \
summary of the piece.

FACTS:
{facts}
"""


KIND_DESC = {
    "set": ("report on how ONE card set (the game's newest set with at least a week of prices) "
            "is doing: its chase cards, this week's movers, the rarities, its path since release "
            "and what the model expects next"),
    "game": ("weekly report on ONE game's whole market: how the week went, which sets moved, the "
             "biggest movers, the groups that moved together, where the prices sit, and how the "
             "model has been doing on this game"),
    # 2026-11-07: the set slot's other focus, see game_articles.build_recent_article.
    "recent": ("report on ONE game's OTHER new cards: every priced card released in the last three "
               "months that is NOT in the newest set (the pack's scope says exactly): promos, "
               "starter decks, side products and the set before it; their chase cards, this week's "
               "movers, the releases they come from, where the prices sit and what the model expects "
               "next. The newest set has its own article; this one is about everything else new"),
    # 2026-11-14: one kind of chase card across every set, see type_articles.py.
    "type": ("report on ONE KIND of card in one game (card_type, what_it_is), followed over its whole "
             "priced history rather than one week: what the group is worth today, its price index month "
             "by month against the game's other expensive cards, how each release's cards have done and "
             "the typical path by age, a few example cards, and what the model expects next. There is no "
             "'this week' here; the time spans are months and years, named as the pack names them. The "
             "headline names the game and the card type and states ONE figure, the one the pack gives as "
             "headline_figure (its 'what' says what it measures, so the wording matches: a change over "
             "the past year, a change since a named month, or a median price); the picture above the "
             "article shows that same figure, so no other number goes in the headline. what_it_is is "
             "our own one-line description of the kind of card, not a measurement: use it to say what "
             "the card is, and take every count and date from totals and per_set. index.comparison is "
             "the game's OTHER cards above a price floor (its 'group' and 'basis' say exactly which): "
             "name it that way (\"Other $20+ Cards\" in the headline, \"other $20+ cards\" inside a "
             "sentence), never as \"pricier\", "
             "\"expensive\" or \"more expensive\" cards, since it is not a group that costs more than "
             "this type. A card or total flagged as an asking price (price_is_an_asking_price, "
             "dearest_usd_is_an_asking_price, group_value_usd_from_asking_prices) has had no recent sale: "
             "wherever you state that price, call it an asking price, never what the card is worth or "
             "sells for, and never \"the top prize\". When past_year carries a note, follow it"),
}


# What the last few articles already used (2026-11-24). Every article is
# written alone, so the same lines kept coming back: "Three Cards, Three Very
# Different Years" headed three card-type articles in a week, "Most of X
# Costs Less Than a Dollar" five game reports, and nine of the last twenty
# articles took a "Still ___." refrain. game_articles.recent_phrases reads
# the stored articles and sets this before each one is written.
_RECENT = {}
RECENT_BLOCK = """\
ALREADY USED by our last few articles. Do not reuse any of these, and do not \
reuse one with a word swapped ("Most of Lorcana Costs Less Than a Dollar" \
after "Most of Gundam's Cards Live Under a Dollar" is the same header). Find \
a header that says what THIS section found, and do not repeat a short line:
- headers: {headers}
- short lines: {refrains}

"""


def set_recent(used):
    """used = {"headers": [...], "refrains": [...]} or None."""
    _RECENT.clear()
    _RECENT.update(used or {})


def _recent_block():
    headers, refrains = _RECENT.get("headers") or [], _RECENT.get("refrains") or []
    if not headers and not refrains:
        return ""
    return RECENT_BLOCK.format(headers=" | ".join(headers) or "(none)",
                               refrains=" | ".join(refrains) or "(none)")


# One style for numbers and words, whatever the writer sent (2026-11-24). The
# rules ask for it; this makes sure. Across the first 34 articles the same
# paragraph could carry "16.9 percent", "63.5%", "624.12 dollars" and
# "negative 2.1 percent", and "graded" got through in a caption. Our own
# sentences say "+1.2 percent" and "$624.12", so that is the style.
_SWAPS = (("graded", "checked"), ("cohorts", "groups"), ("cohort", "group"))


# The writer's stock closer: "Still undercard." ended the lede, two
# sections and the closer of one article (2026-11-27), after the review of
# 2026-11-24 had found it across articles. The rule forbids it; this takes
# out the ones that slip through. Only a whole sentence of "Still" and one
# to three plain words goes: "Still, the index is up" and "Still up 4.1
# percent." stay.
_STILL = re.compile(r"(?:(?<=[.!?:;])\s+|^)Still(?: [A-Za-z'’-]+){1,3}\.(?=\s|$)")


_ISO_DAY = re.compile(r"\b(20\d\d)-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])\b")


def _reader_date(m):
    """2026-06-01 -> June 1, 2026 (the facts pack stores dates the first way,
    and "last sold 2026-06-01" reached a published paragraph, 2026-12-01)."""
    import datetime
    try:
        d = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return m.group(0)
    return f"{d:%B} {d.day}, {d.year}"


def _style(text, title=False):
    if not text:
        return text
    text = _ISO_DAY.sub(_reader_date, text)
    text = re.sub(r"(\d)\s?%", r"\1 Percent" if title else r"\1 percent", text)
    text = re.sub(r"\b(\d[\d,]*(?:\.\d+)?) dollars\b", r"$\1", text, flags=re.I)
    text = re.sub(r"\bnegative (?=\d)", "-", text, flags=re.I)
    text = re.sub(r"\bpositive (?=\d)", "+", text, flags=re.I)
    for bad, good in _SWAPS:
        text = re.sub(rf"\b{bad}\b", good, text)
        text = re.sub(rf"\b{bad.capitalize()}\b", good.capitalize(), text)
    # Lower case only: "Modern Horizons 3" is a set's name.
    text = re.sub(r"\bhorizon(s?)\b", r"window\1", text)
    if not title:
        text = _STILL.sub("", text).strip()
    return text


def _write(kind, facts, sections, headline_names):
    """kind 'set' | 'game' | 'recent' | 'type'; sections = [(key, description)]; returns dict or None."""
    if os.environ.get("TCG_REPORT_PROSE", "1") == "0":
        print("article_editorial: disabled via TCG_REPORT_PROSE=0")
        return None
    cli = _find_cli()
    if not cli:
        print("article_editorial: claude CLI not found, keeping templated text")
        return None
    prompt = PROMPT.format(
        voice=VOICE, rules=RULES, lore=ABOUT, plain=PLAIN, kind_desc=KIND_DESC[kind],
        sections="\n".join(f'- "{k}": {d}' for k, d in sections),
        headline=LIMITS["headline"], lede=LIMITS["lede"], section=SECTION_LIMIT,
        header=HEADER_LIMIT, caption=CAPTION_LIMIT, closer=LIMITS["closer"],
        headline_names=headline_names, facts=json.dumps(facts, indent=1),
        recent=_recent_block())
    try:
        out = subprocess.run(
            writer_cmd(cli), input=prompt, capture_output=True, text=True,
            timeout=writer_timeout())
    except (subprocess.TimeoutExpired, OSError) as e:
        print(f"article_editorial: CLI failed ({type(e).__name__}), keeping templated text",
              file=sys.stderr)
        return None
    if out.returncode != 0:
        print(f"article_editorial: CLI exit {out.returncode}: {cli_said(out)}",
              file=sys.stderr)
        return None
    raw = out.stdout.strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw)
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        print("article_editorial: no JSON in reply, keeping templated text", file=sys.stderr)
        return None
    try:
        data = json.loads(raw[start:end + 1])
    except ValueError:
        print("article_editorial: bad JSON, keeping templated text", file=sys.stderr)
        return None

    compared = ((facts.get("context") or {}).get("compared_against") if isinstance(facts, dict) else None)
    prose = {k: _guard(_style(_clean(data.get(k), cap + (OVER if k == "lede" else 0)),
                              title=(k == "headline")), compared)
             for k, cap in LIMITS.items()}
    prose["headline"] = _headline(prose.get("headline"))
    keys = [k for k, _ in sections]

    def pick(field, cap, over=0):
        src = data.get(field)
        if not isinstance(src, dict):
            return {}
        title = field == "headers"
        out = {}
        for k in keys:
            text = _clean(src.get(k), cap + over)
            if text is None and field == "sections" and isinstance(src.get(k), str) and src[k].strip():
                whole = _clean(src[k], 10 ** 6) or ""
                text = _trim(whole, cap + over)
                if text:
                    print(f"article_editorial: section '{k}' cut to its first {len(text.split())} "
                          f"of {len(whole.split())} words", file=sys.stderr)
                else:
                    print(f"article_editorial: section '{k}' ran {len(whole.split())} words against "
                          f"{cap} (+{over}), keeping templated text", file=sys.stderr)
            text = (_guard_section if field == "sections" else _guard)(_style(text, title), compared)
            if text:
                out[k] = text
        return out

    prose["sections"] = pick("sections", SECTION_LIMIT, OVER)
    prose["headers"] = {k: _headline(v) or v for k, v in pick("headers", HEADER_LIMIT).items()}
    prose["captions"] = pick("captions", CAPTION_LIMIT)
    kept = sum(1 for k in LIMITS if prose[k]) + sum(
        len(prose[f]) for f in ("sections", "headers", "captions"))
    print(f"article_editorial: kept {kept} prose field(s) "
          f"({len(prose['sections'])}/{len(keys)} sections)")
    return prose


# Overreach guard (2026-11-11, user: "Put in a block against this sort of
# overreaching"). A title said "Worse Than Every Earlier Set" when the facts
# compared five releases. A universal claim about earlier sets is rewritten
# to the comparison the facts name ("the last five releases"); one with no
# such name, or an "ever"/"of all time" superlative, drops that field so the
# templated text stands in.
_UNIVERSAL = re.compile(
    r"\b(?:every|all(?: of the)?|any)(?: single)? (?:earlier|previous|prior|other|past)"
    r"(?: [A-Z][\w.'-]*)*(?: sets?| releases?| expansions?)\b", re.I)
# "ever" alone is ordinary English ("ever since", "without ever"); only a
# superlative paired with it, or an all-time claim, is an overreach.
_SUPERLATIVE = re.compile(
    r"\b(?:best|worst|biggest|largest|steepest|sharpest|highest|lowest|strongest|weakest|fastest|deepest|"
    r"greatest|smallest|slowest)\b[^.;:]{0,40}?\bever\b|\bever (?:recorded|seen)\b|\bof all time\b|"
    r"\ball-time\b|\bin (?:the )?history of\b", re.I)


# "better than most sets" is only measured when the facts carry a context
# standing (game_articles.STANDING_MIN_PEERS earlier releases or more).
_MOST = re.compile(r"\b(?:better|worse|stronger|weaker|ahead of|behind|beat(?:s|ing)?|outperform(?:s|ing)?|trail(?:s|ing)?|lag(?:s|ging)?) (?:than )?most\b", re.I)


# A claim fenced to what the article shows ("every other set in this ranking")
# is about the table beside it, not about history, and the facts back it.
_FENCED = re.compile(r"\s+(?:in|on) (?:this|that|the) (?:ranking|list|table|chart|board)\b", re.I)


def _universal(text):
    """The first universal claim about other sets that is not fenced to the
    article's own table, or None."""
    for m in _UNIVERSAL.finditer(text):
        if not _FENCED.match(text, m.end()):
            return m
    return None


def _flagged(text, compared):
    """True when the guard drops this text outright (nothing to rewrite it to)."""
    return bool((not compared and _MOST.search(text)) or _SUPERLATIVE.search(text)
                or (not compared and _universal(text)))


def _sentences(text):
    out = []
    for part in re.split(r"(?<=[.!?])\s+", text.strip()):
        if out and _ABBREV.search(out[-1]):
            out[-1] += " " + part
        else:
            out.append(part)
    return out


def _guard_section(text, compared):
    """A section makes several claims: the overreaching sentence is removed and
    the rest stands. It falls to its templated line only when under KEEP_LEAST
    of the limit would be left. (2026-11-28: one sentence, 'Every other set in
    this ranking fell.', cost a Pokemon report its whole 95-word paragraph.)"""
    if not text or not _flagged(text, compared):
        return _guard(text, compared)
    sents = _sentences(text)
    out = " ".join(s for s in sents if not _flagged(s, compared))
    if len(out.split()) < KEEP_LEAST * SECTION_LIMIT or _flagged(out, compared):
        return _guard(text, compared)
    for s in sents:
        if _flagged(s, compared):
            print(f"article_editorial: overreach sentence removed: {s[:90]!r}", file=sys.stderr)
    return _guard(out, compared)


def _guard(text, compared):
    if not text:
        return text
    if _flagged(text, compared):
        print(f"article_editorial: overreach dropped: {text[:90]!r}", file=sys.stderr)
        return None
    if _universal(text):
        def repl(m):
            if _FENCED.match(m.string, m.end()):
                return m.group(0)
            words = m.group(0).split()
            if len(words) > 1 and words[0][0].isupper() and words[1][0].isupper():
                return " ".join(w if w == "the" else w[0].upper() + w[1:] for w in compared.split())   # a Title Case line
            return compared[0].upper() + compared[1:] if words[0][0].isupper() else compared
        starts_upper = text[:1].isupper()
        text = _UNIVERSAL.sub(repl, text)
        if starts_upper:
            text = text[:1].upper() + text[1:]
    return text


def write_set_article(facts, sections):
    return _write("set", facts, sections, "the set (its short name is fine)")


def write_game_article(facts, sections):
    return _write("game", facts, sections, "the game")


def write_type_article(facts, sections):
    return _write("type", facts, sections, "the game and the card type (One Piece Manga Cards)")


def write_recent_article(facts, sections):
    return _write("recent", facts, sections, "the game (naming one of the releases is fine)")
