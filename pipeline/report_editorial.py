#!/usr/bin/env python3
"""
Claude-written editorial for the weekly market report (2026-10-09, user
request: "more natural sounding language and analysis").

market_report.py computes every number exactly as before and passes them
here as a facts pack; one headless `claude -p` call (the locally installed
Claude Code CLI, so it runs on the user's existing subscription during the
Thursday-night refresh) writes the prose around them. The contract keeps
the report trustworthy:

  - the model may only restate numbers from the facts pack, never invent
    figures, causes, or news — observational language only;
  - output is strict JSON of plain-text strings; anything that fails to
    parse or validate is discarded wholesale;
  - returned text is tag-stripped here and HTML-escaped at the injection
    site, so nothing the model writes can reach the page as markup;
  - on ANY failure (no CLI, timeout, bad JSON) the caller keeps the
    templated sentences — the nightly can never be hurt by this step.

Set TCG_REPORT_PROSE=0 to disable.
"""

import json
import os
import re
import shutil
import subprocess
import sys

CLI_FALLBACKS = (
    os.path.expanduser("~/.claude/local/claude"),
    "/opt/homebrew/bin/claude",
    "/usr/local/bin/claude",
)

# Word caps per field — a report lede that runs long reads worse than the
# template it replaced. Oversized fields are dropped individually.
# Headlines are the article titles on /reports (2026-10-29, user request:
# "give the articles a descriptive title"), so they are capped tight.
LIMITS = {"headline": 12, "lede": 70, "overview": 140, "model_note": 50,
          "model_lede": 60, "model_headline": 12}
GAME_LIMIT = 55

# Lore (2026-11-07, user: "Can we mix in some of the character's lore into
# what's discussed about the card? Sparingly."). Shared with the per-game
# articles (article_editorial.py imports it).
LORE = """\
Lore, sparingly: a card is usually a character, a creature, a machine or a \
place from the game's own fiction (the anime, the films, the novels, the \
game's story). You may draw on that lore for colour next to a card's \
number: who the character is, what they are known for, one well-known \
line or moment, read against what the price did. At most two or three \
such touches in the whole piece, never two in one paragraph, one clause or \
sentence each; the number stays the point. Use only lore you are certain \
of and most fans would recognise; when you are not sure who a card \
depicts, or two characters share a name, skip it. Never present lore as \
the reason a price moved, never invent or stretch a detail to fit the \
joke, never describe what the art shows unless the card's name says it. \
Where a card carries an "about" line in the facts (its type, crew, source \
series, traits), that is the universe and the incarnation you are looking at.\
"""

PROMPT = """You are the editor of CardStock's weekly trading-card market \
report, read by collectors. Below is this week's complete, machine-computed \
facts pack (JSON). Write the editorial prose around those numbers.

Voice (see docs/VOICE.md, "a sharp collector talking to another collector, \
with receipts"):
- Cold-open the lede with the week's most striking number or move, as a \
short punchy sentence, then explain it.
- Write price moves as journeys, never points: from, to, over what span, \
using the week-over-week percentages given.
- Kinetic verbs (climbed, leapt, slid, popped back, on a tear, bucked the \
trend), at most ONE metaphor per sentence, and none when listing numbers.
- "We" means the hobby ("the strongest week we've tracked"); "the model" \
means the math. Confident verdicts where the data is in; plain statements \
of weakness where it isn't.
- No hype, no buy/sell advice, no exclamation points, no urgency.
- NEVER use an em dash or en dash anywhere. Use a period, comma, colon, \
semicolon, or parentheses instead.

{lore}

Hard rules:
- Use ONLY numbers present in the facts pack, rounded exactly as given. \
Never invent a figure, a cause, a news event, or a reason for a move; you \
may describe WHAT moved and set facts from the pack side by side, but never \
assert an outside explanation.
- Plain text only: no HTML, no markdown, no links. Name cards and groups in \
ordinary words.
- Percent moves in the facts are week-over-week unless labeled otherwise.

Return ONLY a JSON object (no code fences, no commentary) with:
- "headline": the market report's title, max {headline} words: the state \
of the market AS A WHOLE this week, in plain words. Use the totals: how \
many cards rose against how many fell, how far each side moved on average, \
whether the week was broad or narrow, calm or violent. Do NOT headline a \
single card, set or game, and do not name one; the body covers those. \
Sentence case, no date, no label like "Weekly Market Report", no \
colon-prefixed prefix, no quotation marks, no final period. Example \
shapes: "Sellers took the week, 10,645 cards down against 9,263 up", \
"A calm week either way, with both sides moving under 3%".
- "lede": 2-3 sentences opening the report, the week's headline story \
(max {lede} words).
- "overview": one paragraph after the lede telling the cross-game story: \
where the week's strength and weakness concentrated, notable rotations, \
what the drift chart will show (max {overview} words).
- "games": object mapping each game key (exactly the keys under "games" in \
the facts) to 1-2 sentences on that game's week, its trends and standout \
cards, grounded in its numbers (max {game} words each). Every game key \
must be present.
- "model_note": one sentence on the forecast model's live record given the \
"model" facts, honest about weak spots (max {model_note} words).
- "model_headline": the model article's title, max {model_headline} words: \
what the model got RIGHT this week, in plain words a collector understands: \
how often it called the direction, the share of prices that landed inside \
its range, any game where it beat a flat guess. The title never leads with \
a miss; the weak spots belong in the lede and the note. No date, no label \
like "Model Report", no colon prefix, no quotation marks, no final period, \
and never the words "graded", "calibration" or "cohort". Example shapes: \
"Direction right 65% of the time, 78% of prices inside the range", \
"Our one-month forecasts beat a flat guess in five games".
- "model_lede": 2 sentences opening a separate article about the model's \
record: the headline numbers from the "model" facts in plain words, for a \
collector who has never heard of a calibration band (max {model_lede} words). \
Open with what went right (the direction record, the share inside the \
range), then the typical miss against the flat baseline as a plain fact, \
not a verdict. Say "forecasts" and "checked", never "calls", "graded" or \
"calibration"; "we" is the site, "the model" is fine.

FACTS:
{facts}
"""


# The writer is the Claude Code CLI, and it thinks for minutes before it
# writes: 4 to 9 minutes a call over thirty nightly calls (2026-11-13..27),
# because it ran at whatever effort ~/.claude/settings.json set for the
# interactive sessions (xhigh). The article limit was 600 s and the report's
# 300 s: two of four articles ran past theirs on 2026-11-26/27 and shipped
# with templated text, and the Friday report's call took 250 and 288 s.
# The effort is named here, so the nightly does not change when the
# interactive setting does, and the limit leaves room above the slowest
# call seen.
#
# "high", not the "xhigh" it had inherited: at xhigh a call spends 43 to 58
# thousand output tokens thinking, and on 2026-11-27 one reached the 64,000
# ceiling mid-answer; the CLI went on in a second message and printed only
# that tail ("bad JSON", templated article). The same request measured at
# each setting: xhigh 629 s and cut off; high 385 s, 36,255 tokens, every
# section inside its limit, every number from the facts; medium 169 s,
# 16,804 tokens, but all five sections over their limit and looser claims.
WRITER_EFFORT = "high"
WRITER_TIMEOUT = 900


def writer_cmd(cli):
    """No tools and no MCP servers (2026-12-10): the prompt carries card and
    set names written by outside sites, and a headless session otherwise
    starts with this machine's allow rules. The writer only ever needed to
    answer with text."""
    return [cli, "-p", "--model", "claude-sonnet-5",
            "--effort", os.environ.get("TCG_PROSE_EFFORT", WRITER_EFFORT),
            "--tools", "", "--strict-mcp-config",
            "--output-format", "text"]


def cli_said(out):
    """Why a call failed, for the log. The CLI prints its reason ("Not logged
    in", a usage limit) on STDOUT; the log used to quote stderr alone, so
    three nights of 2026-12-06..08 read "CLI exit 1:" with nothing after it."""
    return " ".join((out.stderr.strip() or out.stdout.strip()).split())[-200:]


def writer_timeout():
    return int(os.environ.get("TCG_PROSE_TIMEOUT", WRITER_TIMEOUT))


def _find_cli():
    path = shutil.which("claude")
    if path:
        return path
    for p in CLI_FALLBACKS:
        if os.path.exists(p):
            return p
    return None


def _clean(text, cap):
    """Plain text in, plain text out: strip tags, collapse whitespace,
    enforce the word cap. Returns None when the field should be dropped."""
    if not isinstance(text, str):
        return None
    text = re.sub(r"<[^>]*>", "", text)
    # No em/en dashes on the page (2026-10-14, user decision). The prompt
    # forbids them; this guarantees it even when the model slips.
    text = text.replace(" — ", ", ").replace(" – ", ", ")
    text = text.replace("—", "-").replace("–", "-")
    text = re.sub(r"\s+", " ", text).strip()
    if not text or len(text.split()) > cap:
        return None
    return text


LABEL_PREFIX = re.compile(r"^(weekly\s+)?(market|model)\s+report\s*[:\u2013-]\s*",
                          re.I)


def _headline(text):
    """Title-shaped: no wrapping quotes, no label prefix, no final period."""
    if not text:
        return None
    text = text.strip().strip('"\u201c\u201d\'')
    text = LABEL_PREFIX.sub("", text).strip()
    text = text.rstrip(".").strip()
    # A headline that lost its substance to the strippers above is no headline.
    return text if len(text) >= 12 else None


def write_editorial(facts):
    """facts dict -> {'lede','overview','games':{...},'model_note'} or None."""
    if os.environ.get("TCG_REPORT_PROSE", "1") == "0":
        print("report_editorial: disabled via TCG_REPORT_PROSE=0")
        return None
    cli = _find_cli()
    if not cli:
        print("report_editorial: claude CLI not found — keeping templated text")
        return None

    prompt = PROMPT.format(lore=LORE, facts=json.dumps(facts, indent=1),
                           headline=LIMITS["headline"], lede=LIMITS["lede"],
                           overview=LIMITS["overview"],
                           game=GAME_LIMIT, model_note=LIMITS["model_note"],
                           model_lede=LIMITS["model_lede"],
                           model_headline=LIMITS["model_headline"])
    try:
        out = subprocess.run(
            writer_cmd(cli), input=prompt, capture_output=True, text=True,
            timeout=writer_timeout())
    except (subprocess.TimeoutExpired, OSError) as e:
        print(f"report_editorial: CLI failed ({type(e).__name__}) — "
              "keeping templated text", file=sys.stderr)
        return None
    if out.returncode != 0:
        print(f"report_editorial: CLI exit {out.returncode}: "
              f"{cli_said(out)} — keeping templated text",
              file=sys.stderr)
        return None

    raw = out.stdout.strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw)
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        print("report_editorial: no JSON in reply — keeping templated text",
              file=sys.stderr)
        return None
    try:
        data = json.loads(raw[start:end + 1])
    except ValueError:
        print("report_editorial: bad JSON — keeping templated text",
              file=sys.stderr)
        return None

    prose = {k: _clean(data.get(k), cap) for k, cap in LIMITS.items()}
    # Headlines double as <title> and link text: strip the wrapping quotes and
    # trailing period models like to add, and the label prefixes the prompt
    # forbids but which still slip through ("Market report: ...").
    for k in ("headline", "model_headline"):
        prose[k] = _headline(prose.get(k))
    games = data.get("games")
    prose["games"] = ({g: t for g, t in
                       ((g, _clean(v, GAME_LIMIT)) for g, v in games.items())
                       if t and g in facts.get("games", {})}
                      if isinstance(games, dict) else {})
    kept = sum(1 for k in LIMITS if prose[k]) + len(prose["games"])
    print(f"report_editorial: kept {kept} prose field(s) "
          f"({len(prose['games'])}/{len(facts.get('games', {}))} games)")
    return prose
