import { useEffect, useMemo, useState, type CSSProperties } from "react";
import { Link } from "react-router-dom";
import { usePageMeta } from "../../lib/usePageMeta";
import { gameColor } from "../../lib/games";
import { useFetchScorecardQuery, type ModelScore, type WeekScore } from "../home/homeApi";
import { useInView, useCountUp, compact, pct } from "../home/glanceHooks";

// About (2026-10-24): infographics of how every model has actually done.
// Every forecast is archived the day it is issued and graded when its date
// arrives; the numbers here are that whole record, misses included, from
// GET home/scorecard. Model = one (game, condition tier, horizon).

const TIERS: { key: string; label: string }[] = [
    { key: 'ungraded', label: 'Near Mint' },
    { key: 'grade7', label: 'Grade 7' },
    { key: 'grade8', label: 'Grade 8' },
    { key: 'grade9', label: 'Grade 9' },
    { key: 'grade95', label: 'Grade 9.5' },
    { key: 'psa10', label: 'PSA 10' },
];
const HORIZONS: { key: string; label: string }[] = [
    { key: '1m', label: '1 month' },
    { key: '6m', label: '6 months' },
    { key: '12m', label: '1 year' },
    { key: 'launch1m', label: 'Early' },
];
const tierLabel = (t: string) => TIERS.find(x => x.key === t)?.label ?? t;
const hzLabel = (h: string) => HORIZONS.find(x => x.key === h)?.label ?? h;
// Fewer graded calls than this and a cell is shown as "still grading".
const MIN_N = 100;
// Weeks thinner than this stay off the trend lines (cohorts land in lumps).
const MIN_WEEK = 1000;
// Early estimates are a far smaller cohort (cards too new for the standard
// model), so their weekly lines accept smaller landing weeks.
const MIN_WEEK_EARLY = 250;

const fmtDate = (d?: string | null) =>
    d ? new Date(d + (d.length === 10 ? 'T12:00:00Z' : '')).toLocaleDateString('en-US', { month: 'long', day: 'numeric', year: 'numeric' }) : '';
const fmtWeek = (d: string) =>
    new Date(d + 'T12:00:00Z').toLocaleDateString('en-US', { month: 'short', day: 'numeric' });

// Graded-weighted mean of a field over a set of model rows.
function weighted(rows: ModelScore[], f: (m: ModelScore) => number) {
    const n = rows.reduce((s, r) => s + r.graded, 0);
    return n ? rows.reduce((s, r) => s + r.graded * f(r), 0) / n : 0;
}

// Colour for a band-hit rate: 80% is the calibration target.
function hitColor(hit: number) {
    const t = Math.max(0, Math.min(1, (hit - 0.5) / 0.4));   // 50% → 0, 90% → 1
    const hue = 8 + t * 130;                                  // red → green
    return `hsl(${hue.toFixed(0)} 62% 48%)`;
}

// ----- headline tiles --------------------------------------------------------
function Tile({ value, label, note, tone }: { value: string; label: string; note?: string; tone?: 'up' | 'down' }) {
    return (
        <div className="panel score-tile">
            <div className={`glance__big${tone === 'up' ? ' glance__big--up' : tone === 'down' ? ' glance__big--down' : ''}`}>{value}</div>
            <div className="mono score-tile__label">{label}</div>
            {note && <div className="score-tile__note">{note}</div>}
        </div>
    );
}

function Headline({ models, updatedAt }: { models: ModelScore[]; updatedAt?: string | null }) {
    const { ref, inView } = useInView<HTMLDivElement>();
    const nm1m = models.filter(m => m.target === 'ungraded' && m.horizon === '1m');
    const total = models.reduce((s, m) => s + m.graded, 0);
    const hit = weighted(nm1m, m => m.bandHit) * 100;
    const miss = pct(weighted(nm1m, m => m.mae));
    const tracked = models.filter(m => m.graded >= MIN_N).length;
    const vTotal = useCountUp(total, inView);
    const vHit = useCountUp(hit, inView);
    const vMiss = useCountUp(miss, inView);
    const vTracked = useCountUp(tracked, inView);
    return (
        <div ref={ref} className="score-tiles" data-in={inView ? 1 : 0}>
            <Tile value={compact(vTotal)} label="forecasts checked" note="every game, condition and timeframe, since we started keeping score" />
            <Tile value={`${vHit.toFixed(1)}%`} label="price landed inside our range" tone="up"
                note="1-month forecasts on raw cards · we aim for 80%, not higher" />
            <Tile value={`±${vMiss.toFixed(1)}%`} label="typical miss" note="1-month forecasts on raw cards · how far off we usually are" />
            <Tile value={`${Math.round(vTracked)}`} label="models with a record" note={`${MIN_N}+ checked forecasts · through ${fmtDate(updatedAt)}`} />
        </div>
    );
}

// ----- what the range means --------------------------------------------------
// The 80% aim is the one number on this page people misread as a grade out
// of 100 (user, 2026-10-29: "I don't understand"), so it gets its own panel
// before any chart uses it.
function RangeExplainer() {
    return (
        <section className="panel score-section">
            <div className="band">
                <span className="band__title">What the range means</span>
                <span className="mono">why we aim for 80% instead of 100%</span>
            </div>
            <div className="score-section__intro">
                <p className="glance__text">
                    Every forecast comes with a price and a low-to-high range around it. The range is built
                    so the real price lands inside it four times out of five. The fifth time it lands
                    outside. That is the deal we are offering, not a mistake we are hiding.
                </p>
            </div>
            <div className="score-method__cols">
                <div>
                    <h3>Four times in five</h3>
                    <p>
                        When we say a card lands between $12 and $19, read it as a four-in-five bet on that
                        span. Hitting 80% means the width is honest: wide enough to be right most of the
                        time, tight enough to be worth reading.
                    </p>
                </div>
                <div>
                    <h3>Why higher is worse</h3>
                    <p>
                        A range that catches 95% of prices is too wide to tell you anything. Say a card will
                        land between $5 and $500 and you are never wrong and never useful. Above 80% we are
                        being too cautious, so we tighten.
                    </p>
                </div>
                <div>
                    <h3>Why lower is worse</h3>
                    <p>
                        A range that catches 60% is too narrow. It looks confident and it is overselling
                        what we know, which is the worse way to be wrong. Below 80% we widen until the
                        record earns the width back.
                    </p>
                </div>
            </div>
            <div className="glance__foot">
                This is a promise about the range, not about the price in the middle of it. How close that
                single price usually lands is the typical miss above, and the two are worth reading together:
                a tight range you can trust beats a confident guess you cannot.
            </div>
        </section>
    );
}

// ----- accuracy over time ----------------------------------------------------
type Pt = { week: string; n: number; hit: number; mae: number; flat: number; dir?: number | null };

// Phones get a narrower drawing box so the axis text keeps its size on screen.
function useNarrow() {
    const [narrow, setNarrow] = useState(() => typeof window !== 'undefined' && window.matchMedia('(max-width: 767px)').matches);
    useEffect(() => {
        const mq = window.matchMedia('(max-width: 767px)');
        const on = () => setNarrow(mq.matches);
        mq.addEventListener('change', on);
        return () => mq.removeEventListener('change', on);
    }, []);
    return narrow;
}

function WeeklyChart({ pts }: { pts: Pt[] }) {
    const { ref, inView } = useInView<HTMLDivElement>();
    const narrow = useNarrow();
    const W = narrow ? 420 : 1000, H = narrow ? 240 : 230, L = 48, R = 20, T = 18, B = 34;
    const x = (i: number) => L + (pts.length > 1 ? (i / (pts.length - 1)) * (W - L - R) : (W - L - R) / 2);
    // The range chart plots 50%..100% over the full height (nothing lands below).
    const yHit = (v: number) => T + (1 - (v - 0.5) / 0.5) * (H - T - B);
    const maxN = Math.max(...pts.map(p => p.n), 1);
    const missMax = Math.max(...pts.map(p => Math.max(pct(p.mae), pct(p.flat))), 1) * 1.15;
    const yMiss = (v: number) => T + (1 - v / missMax) * (H - T - B);
    const line = (f: (p: Pt) => number) => pts.map((p, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)} ${f(p).toFixed(1)}`).join(' ');
    if (pts.length < 2) {
        return <div className="glance__text">The weekly record fills in as forecasts come due. Check back after the next refresh.</div>;
    }
    const maxTicks = narrow ? 4 : 8;
    const ticks = pts.map((p, i) => ({ i, label: fmtWeek(p.week) }))
        .filter((_, i) => pts.length <= maxTicks || i % Math.ceil(pts.length / maxTicks) === 0 || i === pts.length - 1);
    return (
        <div ref={ref} className="score-charts" data-in={inView ? 1 : 0}>
            <figure className="score-chart">
                <figcaption className="mono">Inside the range, by the week it came due</figcaption>
                <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Share of forecasts that landed inside the model's range, week by week">
                    {[0.5, 0.6, 0.7, 0.8, 0.9, 1].map(v => (
                        <g key={v}>
                            <line className="score-grid" x1={L} x2={W - R} y1={yHit(v)} y2={yHit(v)} />
                            <text className="score-axis" x={L - 6} y={yHit(v) + 3} textAnchor="end">{Math.round(v * 100)}%</text>
                        </g>
                    ))}
                    <line className="score-target" x1={L} x2={W - R} y1={yHit(0.8)} y2={yHit(0.8)} />
                    <text className="score-axis score-axis--target" x={L + 6} y={yHit(0.8) - 5}>80% target</text>
                    <path className="score-line score-line--hit" d={line(p => yHit(Math.max(0.5, p.hit)))} />
                    {pts.map((p, i) => (
                        <circle key={p.week} className="score-dot score-dot--hit" cx={x(i)} cy={yHit(Math.max(0.5, p.hit))}
                            r={3 + 5 * Math.sqrt(p.n / maxN)} style={{ '--i': i } as CSSProperties}>
                            <title>{`Week of ${fmtWeek(p.week)}: ${(p.hit * 100).toFixed(1)}% inside the range · ${p.n.toLocaleString()} checked`}</title>
                        </circle>
                    ))}
                    {ticks.map(t => (
                        <text key={t.i} className="score-axis" x={x(t.i)} y={H - 12} textAnchor="middle">{t.label}</text>
                    ))}
                </svg>
                <div className="score-chart__note">Bigger dots mean more forecasts came due that week.</div>
            </figure>
            <figure className="score-chart">
                <figcaption className="mono">Typical miss vs. assuming no change, by the week it came due</figcaption>
                <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="The model's typical miss compared with assuming no change, week by week">
                    {[0, 0.25, 0.5, 0.75, 1].map(f => (
                        <g key={f}>
                            <line className="score-grid" x1={L} x2={W - R} y1={yMiss(f * missMax)} y2={yMiss(f * missMax)} />
                            <text className="score-axis" x={L - 6} y={yMiss(f * missMax) + 3} textAnchor="end">±{Math.round(f * missMax)}%</text>
                        </g>
                    ))}
                    <path className="score-line score-line--flat" d={line(p => yMiss(pct(p.flat)))} />
                    <path className="score-line score-line--miss" d={line(p => yMiss(pct(p.mae)))} />
                    {pts.map((p, i) => (
                        <circle key={p.week} className="score-dot score-dot--miss" cx={x(i)} cy={yMiss(pct(p.mae))} r={3.5}
                            style={{ '--i': i } as CSSProperties}>
                            <title>{`Week of ${fmtWeek(p.week)}: our forecast ±${pct(p.mae).toFixed(1)}% · assuming no change ±${pct(p.flat).toFixed(1)}%`}</title>
                        </circle>
                    ))}
                    {ticks.map(t => (
                        <text key={t.i} className="score-axis" x={x(t.i)} y={H - 12} textAnchor="middle">{t.label}</text>
                    ))}
                </svg>
                <div className="score-chart__note">
                    <span><span className="glance__dot glance__dot--brand" />our forecast</span>
                    <span><span className="glance__dot glance__dot--bench" />assuming no change</span>
                </div>
            </figure>
        </div>
    );
}

const toPts = (weekly: WeekScore[], slice: 'all' | '10', min: number): Pt[] => weekly
    .map(w => slice === 'all'
        ? { week: w.week, n: w.n, hit: w.bandHit ?? 0, mae: w.mae ?? 0, flat: w.flatMae ?? 0, dir: w.dirHit }
        : { week: w.week, n: w.n10 ?? 0, hit: w.bandHit10 ?? 0, mae: w.mae10 ?? 0, flat: w.flatMae10 ?? 0, dir: w.dirHit })
    .filter(p => p.n >= min);

function OverTime({ weekly, weeklyEarly = [] }: { weekly: WeekScore[]; weeklyEarly?: WeekScore[] }) {
    const [slice, setSlice] = useState<'all' | '10'>('all');
    const pts: Pt[] = useMemo(() => toPts(weekly, slice, MIN_WEEK), [weekly, slice]);
    // Early estimates (2026-11-05, user: "add an early chart to the accuracy
    // over time"): the same charts for the early tier, under the standard
    // ones, so each line stays one series. The $10+ toggle applies to both.
    const earlyPts: Pt[] = useMemo(() => toPts(weeklyEarly, slice, MIN_WEEK_EARLY), [weeklyEarly, slice]);
    const earlyLatest = earlyPts[earlyPts.length - 1];
    const earlyAllFlat = earlyPts.length > 0 && earlyPts.every(p => Math.abs(p.mae - p.flat) < 1e-6);
    const earlyBeatsFlat = earlyPts.filter(p => p.mae < p.flat).length;
    const latest = pts[pts.length - 1];
    const beatsFlat = pts.filter(p => p.mae < p.flat).length;
    const gap = pts.length ? pts.reduce((s, p) => s + Math.abs(pct(p.mae) - pct(p.flat)), 0) / pts.length : 0;
    return (
        <section className="panel score-section">
            <div className="band">
                <span className="band__title">Accuracy over time</span>
                <span className="mono">1-month forecasts on raw cards · by the week they came due</span>
            </div>
            <div className="score-section__intro">
                <p className="glance__text">
                    Every night we forecast where every priced raw card will be in a month. Twenty-eight days
                    later we check each one against the real price. Grouping those checks by the week they came
                    due shows whether our ranges are staying honest and whether our forecasts beat simply
                    assuming nothing changes. The flat line marks the 80% we aim for: a week above it means
                    our ranges were wider than they needed to be, a week below it means they were too tight.
                    {latest && ` Latest full week: ${(latest.hit * 100).toFixed(0)}% inside the range across ${latest.n.toLocaleString()} forecasts.`}
                </p>
                <div className="score-tabs" role="tablist" aria-label="Which cards">
                    <button type="button" role="tab" aria-selected={slice === 'all'} className="score-tab" onClick={() => setSlice('all')}>All cards</button>
                    <button type="button" role="tab" aria-selected={slice === '10'} className="score-tab" onClick={() => setSlice('10')}>Cards $10+</button>
                </div>
            </div>
            <WeeklyChart pts={pts} />
            {pts.length > 1 && (
                <div className="glance__foot">
                    Across the weeks shown our typical miss ran {gap.toFixed(1)} points from assuming no change and
                    beat it in {beatsFlat} of {pts.length}. A forecast is pulled toward today's price wherever our
                    edge is weak, so the two track closely; the ranges, checked above, are where the forecasts
                    earn their keep. Weeks with fewer than {MIN_WEEK.toLocaleString()} landed forecasts are left off the lines.
                </div>
            )}

            <div className="band score-band--sub">
                <span className="band__title">Early estimates</span>
                <span className="mono">cards too new for the standard model · checked the same way</span>
            </div>
            <p className="glance__text">
                A card with only a few weeks of prices gets an early estimate instead of a standard forecast:
                a first guess from its set, rarity, art and the recent drift of cards like it, inside a wide
                range taken from how new cards have moved before. Each one is checked against the real price
                28 days later, exactly like the forecasts above.
                {earlyLatest && ` Latest full week: ${(earlyLatest.hit * 100).toFixed(0)}% inside the range across ${earlyLatest.n.toLocaleString()} estimates.`}
            </p>
            {earlyPts.length > 1 ? (
                <>
                    <WeeklyChart pts={earlyPts} />
                    <div className="glance__foot">
                        {earlyAllFlat
                            ? "Every early estimate checked so far sat at today's price, so its typical miss is the same as assuming no change. "
                              + "Newer estimates lean on the recent drift of similar cards and come due a month after they are issued. "
                            : `Across the weeks shown the early estimates beat assuming no change in ${earlyBeatsFlat} of ${earlyPts.length}. `}
                        Weeks with fewer than {MIN_WEEK_EARLY} landed estimates are left off the lines.
                    </div>
                </>
            ) : (
                <div className="glance__text">No early estimates have come due yet. Check back after the next refresh.</div>
            )}
        </section>
    );
}

// ----- every model: the heatmap ----------------------------------------------
function Heatmap({ models }: { models: ModelScore[] }) {
    const { ref, inView } = useInView<HTMLDivElement>();
    const [tier, setTier] = useState('ungraded');
    const tiers = TIERS.filter(t => models.some(m => m.target === t.key));
    const rows = models.filter(m => m.target === tier);
    const games = [...new Map(rows.map(m => [m.game, m.label])).entries()].sort((a, b) => a[1].localeCompare(b[1]));
    const cols = HORIZONS.filter(h => rows.some(m => m.horizon === h.key));
    const cell = (game: string, hz: string) => rows.find(m => m.game === game && m.horizon === hz);
    return (
        <section ref={ref} className="panel score-section" data-in={inView ? 1 : 0}>
            <div className="band">
                <span className="band__title">Every model</span>
                <span className="mono">how often the price landed inside our range</span>
            </div>
            <div className="score-section__intro">
                <p className="glance__text">
                    We train one model per game, condition and timeframe. Each cell shows how often the real
                    price landed inside that model's low-to-high range. Every one of them aims for 80%, so read
                    these as distance from that mark rather than as scores out of 100: above it the range was too
                    wide, below it too confident. Under each figure is how many forecasts were checked.
                    The longer timeframes are still young, since a 1-year forecast made when we started is only
                    now coming due.
                </p>
                <div className="score-tabs" role="tablist" aria-label="Condition tier">
                    {tiers.map(t => (
                        <button type="button" role="tab" key={t.key} aria-selected={tier === t.key} className="score-tab"
                            onClick={() => setTier(t.key)}>{t.label}</button>
                    ))}
                </div>
            </div>
            <div className="score-heat" style={{ '--cols': cols.length } as CSSProperties}>
                <div className="score-heat__corner" />
                {cols.map(c => <div key={c.key} className="mono score-heat__col">{c.label}</div>)}
                {games.map(([game, label], gi) => (
                    <div className="score-heat__row" key={game} style={{ '--i': gi } as CSSProperties}>
                        <div className="score-heat__game"><span className="glance__dot" style={{ background: gameColor(game) }} />{label}</div>
                        {cols.map(c => {
                            const m = cell(game, c.key);
                            if (!m) return <div key={c.key} className="score-heat__cell score-heat__cell--none" title="No forecasts issued yet">·</div>;
                            const thin = m.graded < MIN_N;
                            return (
                                <div key={c.key} className={`score-heat__cell${thin ? ' score-heat__cell--thin' : ''}`}
                                    style={thin ? undefined : { '--c': hitColor(m.bandHit) } as CSSProperties}
                                    title={`${label} · ${tierLabel(m.target)} · ${hzLabel(m.horizon)}: ${(m.bandHit * 100).toFixed(1)}% inside the range, typical miss ±${pct(m.mae).toFixed(1)}%, runs ${pct(m.bias).toFixed(1)}% ${m.bias > 0 ? 'hot' : 'cold'}, ${m.graded.toLocaleString()} checked`}>
                                    <span className="score-heat__val">{thin ? 'still checking' : `${Math.round(m.bandHit * 100)}%`}</span>
                                    <span className="mono score-heat__n">{m.graded.toLocaleString()} checked</span>
                                </div>
                            );
                        })}
                    </div>
                ))}
            </div>
            <div className="score-heat__legend mono">
                <span>over-confident</span>
                <span className="score-heat__scale" />
                <span>calibrated (80%)</span>
                <span className="score-heat__scale score-heat__scale--hi" />
                <span>over-cautious</span>
            </div>
        </section>
    );
}

// ----- by condition tier -----------------------------------------------------
function ByTier({ models }: { models: ModelScore[] }) {
    const { ref, inView } = useInView<HTMLDivElement>();
    const rows = TIERS.map(t => {
        const r = models.filter(m => m.target === t.key && m.horizon === '1m');
        return { ...t, graded: r.reduce((s, m) => s + m.graded, 0), hit: weighted(r, m => m.bandHit), miss: pct(weighted(r, m => m.mae)) };
    }).filter(r => r.graded >= MIN_N);
    const missMax = Math.max(...rows.map(r => r.miss), 1);
    return (
        <section ref={ref} className="panel score-section score-section--half" data-in={inView ? 1 : 0}>
            <div className="band">
                <span className="band__title">By condition</span>
                <span className="mono">1 month · all games</span>
            </div>
            <p className="glance__text">
                Raw cards are priced from daily TCGplayer sales and graded cards from PriceCharting's per-grade
                history. Every condition scores about the same, so the method matters more than where the prices
                come from.
            </p>
            <div className="score-tier">
                <div className="mono score-tier__head"><span>condition</span><span>inside range</span><span>typical miss</span><span>checked</span></div>
                {rows.map((r, i) => (
                    <div className="score-tier__row" key={r.key} style={{ '--i': i } as CSSProperties}>
                        <span className="score-tier__label">{r.label}</span>
                        <span className="glance__track"><span className="glance__fill" style={{ '--w': r.hit, '--c': hitColor(r.hit) } as CSSProperties} /><span className="score-tier__target" /></span>
                        <span className="score-tier__val mono">{(r.hit * 100).toFixed(1)}%</span>
                        <span className="glance__track"><span className="glance__fill" style={{ '--w': r.miss / missMax, '--c': '#5b6782' } as CSSProperties} /></span>
                        <span className="score-tier__val mono">±{r.miss.toFixed(1)}%</span>
                        <span className="score-tier__n mono">{compact(r.graded)}</span>
                    </div>
                ))}
            </div>
            <div className="glance__foot">The tick on each range bar marks the 80% target.</div>
        </section>
    );
}

// ----- which way it misses ---------------------------------------------------
function Bias({ models }: { models: ModelScore[] }) {
    const { ref, inView } = useInView<HTMLDivElement>();
    const rows = models.filter(m => m.target === 'ungraded' && m.horizon === '1m' && m.graded >= MIN_N)
        .map(m => ({ ...m, biasPct: (Math.exp(m.bias) - 1) * 100 }))
        .sort((a, b) => b.biasPct - a.biasPct);
    const lim = Math.max(...rows.map(r => Math.abs(r.biasPct)), 1) * 1.1;
    return (
        <section ref={ref} className="panel score-section score-section--half" data-in={inView ? 1 : 0}>
            <div className="band">
                <span className="band__title">Which way we miss</span>
                <span className="mono">1 month · raw cards · high or low</span>
            </div>
            <p className="glance__text">
                Whether our forecasts for each game tend to land above or below the real price. Right of
                centre we've been guessing high; left of centre, low. A well-tuned model sits near zero, and
                every night we nudge each game back toward it.
            </p>
            <div className="score-bias">
                {rows.map((r, i) => (
                    <div className="score-bias__row" key={r.game} style={{ '--i': i } as CSSProperties}
                        title={`${r.label}: runs ${Math.abs(r.biasPct).toFixed(1)}% ${r.biasPct > 0 ? 'hot' : 'cold'} over ${r.graded.toLocaleString()} checked`}>
                        <span className="score-bias__label">{r.label}</span>
                        <span className="score-bias__track">
                            <span className="score-bias__zero" />
                            <span className={`score-bias__bar${r.biasPct >= 0 ? ' score-bias__bar--hot' : ' score-bias__bar--cold'}`}
                                style={{ '--w': Math.abs(r.biasPct) / lim / 2, '--c': gameColor(r.game) } as CSSProperties} />
                        </span>
                        <span className="mono score-bias__val">{r.biasPct >= 0 ? '+' : '−'}{Math.abs(r.biasPct).toFixed(1)}% {r.biasPct >= 0 ? 'hot' : 'cold'}</span>
                    </div>
                ))}
            </div>
            <div className="score-bias__axis mono">
                <span />
                <span className="score-bias__axis-track"><span>◂ cold</span><span>0</span><span>hot ▸</span></span>
                <span />
            </div>
        </section>
    );
}

// ----- the early tier --------------------------------------------------------
function Early({ models }: { models: ModelScore[] }) {
    const { ref, inView } = useInView<HTMLDivElement>();
    const rows = models.filter(m => m.horizon === 'launch1m' && m.target === 'ungraded');
    const graded = rows.reduce((s, m) => s + m.graded, 0);
    const hit = weighted(rows, m => m.bandHit) * 100;
    const miss = pct(weighted(rows, m => m.mae));
    const vGraded = useCountUp(graded, inView);
    if (!graded) return null;
    return (
        <section ref={ref} className="panel score-section" data-in={inView ? 1 : 0}>
            <div className="band">
                <span className="band__title">Brand-new cards</span>
                <span className="mono">the early estimate · first month</span>
            </div>
            <div className="score-early">
                <div className="score-early__stats">
                    <div className="glance__stat"><div className="glance__big">{compact(vGraded)}</div><div className="mono">early estimates checked</div></div>
                    <div className="glance__stat"><div className={`glance__big${hit >= 70 ? ' glance__big--up' : ' glance__big--down'}`}>{hit.toFixed(0)}%</div><div className="mono">inside the range</div></div>
                    <div className="glance__stat"><div className="glance__big">±{miss.toFixed(0)}%</div><div className="mono">typical miss</div></div>
                </div>
                <p className="glance__text">
                    A card with under two months of prices gets an <strong>EARLY</strong> estimate instead of a
                    regular forecast: our first-month guess, marked low confidence and kept out of the movers. We
                    check it the same way, and the record is what you'd expect from a guess made on a week of
                    sales: wide misses, useful for ranking a new set's chase cards, not for pricing them.
                </p>
                <ul className="glance__bars">
                    {rows.filter(m => m.graded >= 20).sort((a, b) => b.bandHit - a.bandHit).map((m, i) => (
                        <li key={m.game} className="glance__barrow" style={{ '--i': i } as CSSProperties}
                            title={`${m.label}: ${(m.bandHit * 100).toFixed(0)}% inside the range over ${m.graded.toLocaleString()} early estimates`}>
                            <span className="glance__barlabel">{m.label}</span>
                            <span className="glance__track"><span className="glance__fill" style={{ '--w': m.bandHit, '--c': gameColor(m.game) } as CSSProperties} /></span>
                            <span className="mono glance__barval">{Math.round(m.bandHit * 100)}%</span>
                        </li>
                    ))}
                </ul>
            </div>
        </section>
    );
}

// ----- page ------------------------------------------------------------------
export default function AboutPage() {
    usePageMeta("Our track record", "How CardStock's price forecasts have actually done: every forecast checked against the real price, week by week.");
    const { data, isError } = useFetchScorecardQuery();
    const models = data?.models ?? [];
    return (
        <article className="article article--wide full-span score">
            <header className="article__head">
                <span className="kicker">Our track record</span>
                <h1 className="article__title display">How the forecasts have actually done</h1>
                <div className="mono article__meta">
                    {data?.updatedAt ? `Checked through ${fmtDate(data.updatedAt)} · ` : ''}updated with every refresh · model forecast-deep-v4.5
                </div>
                <p className="article__lede">
                    Every forecast we publish is saved the day we make it, then checked against the real price
                    when that day comes. Nothing gets re-scored or quietly dropped: the numbers count every
                    forecast we've ever checked. What follows is the whole record, misses included.
                </p>
            </header>

            {isError && <div className="panel score-section glance__text">The scorecard is not available right now. Try again in a moment.</div>}
            {!data && !isError && <div className="panel score-section glance__text">Loading the record…</div>}

            {data && (
                <>
                    <Headline models={models} updatedAt={data.updatedAt} />
                    <RangeExplainer />
                    <OverTime weekly={data.weekly} weeklyEarly={data.weeklyEarly} />
                    <Heatmap models={models} />
                    <div className="score-pair">
                        <ByTier models={models} />
                        <Bias models={models} />
                    </div>
                    <Early models={models} />
                </>
            )}

            <section className="panel score-section score-method">
                <div className="band">
                    <span className="band__title">How we keep score</span>
                    <span className="mono">and what the model actually is</span>
                </div>
                <div className="score-method__cols">
                    <div>
                        <h3>The forecast</h3>
                        <p>
                            For each game, condition and timeframe, a model learns from a card's price history, its
                            set, its game, the hobby as a whole, its rarity, its name and text, its printed stats and
                            its artwork, how many copies sell each week and how many are listed for sale, plus its own
                            past misses, to predict where the price goes next. Two companion models sketch the
                            optimistic and pessimistic cases, and that low-to-high range is stretched on past errors
                            until it catches about 8 outcomes in 10.
                        </p>
                    </div>
                    <div>
                        <h3>The check</h3>
                        <p>
                            A 1-month forecast comes due 28 days after we make it; longer ones at their month. We
                            compare it with the card's real market price on that day. <em>Inside the range</em> means
                            the real price fell between our low and high. <em>Typical miss</em> is the average gap
                            between our forecast and the real price, and <em>assuming no change</em> is the same gap
                            if you had just expected today's price to hold.
                        </p>
                    </div>
                    <div>
                        <h3>What we learn</h3>
                        <p>
                            Every checked forecast feeds the next round of training, and each game's forecasts are
                            scaled to what its recent record supports. The Friday <Link to="/reports">market report</Link>
                            publishes the same scorecard. None of this is financial advice: no forecast can know about
                            a reprint, a ban or next month's tournament results.
                        </p>
                    </div>
                </div>
            </section>
        </article>
    );
}
