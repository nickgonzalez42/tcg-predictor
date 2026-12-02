import { useEffect, useRef, useState } from "react";
import { createChart, AreaSeries, LineSeries, ColorType, LineStyle } from "lightweight-charts";
import type { IChartApi, ISeriesApi, SeriesType, Time, ISeriesPrimitive, SeriesAttachedParameter, IPrimitivePaneView, IPrimitivePaneRenderer } from "lightweight-charts";
import { useFetchCardHistoryQuery, useFetchCardForecastHistoryQuery } from "./catalogApi";
import type { Forecast, PastForecast } from "../../app/models/card";
import { GRADE_TIERS, GRADE_TIER_LABEL } from "../watchlist/grades";
import Modal from "../../app/shared/components/Modal";
import { hasPriceToMeet } from "../../lib/forecastDots";

const RANGES: { key: string; label: string; months?: number }[] = [
    { key: '1m', label: '1M', months: 1 },
    { key: '6m', label: '6M', months: 6 },
    { key: '1y', label: '1Y', months: 12 },
    { key: 'all', label: 'ALL' },
];

// The opening window follows how much history the card has (2026-11-08,
// user rule): under 4 months of prices -> 1M, under 8 -> 6M, otherwise 1Y.
// Never ALL: on a young card ALL is the same picture as 1M, and on an old one
// the forecast chain's year-ahead endpoint stretched the price axis to twice
// the card's price and squashed the history into the bottom third (the
// 2026-10-28 phone complaint, which opened phones on 1Y for that reason).
// Horizon names under the forecast dots (2026-11-08). The dots are spread
// evenly rather than by time and the dates beneath them are blanked, so each
// dot names its own horizon. A series primitive, redrawn with every frame;
// the library's series markers size their text from a visible shape, so a
// shapeless marker rendered its text tiny in the plot's corner.
type HorizonLabel = { time: Time; value: number; text: string };
class HorizonLabelsPrimitive implements ISeriesPrimitive<Time> {
    private params: SeriesAttachedParameter<Time> | null = null;
    private readonly view: IPrimitivePaneView;
    private readonly labels: HorizonLabel[];
    private readonly color: string;
    private readonly halo: string;
    constructor(labels: HorizonLabel[], color: string, halo: string) {
        this.labels = labels;
        this.color = color;
        this.halo = halo;
        const renderer: IPrimitivePaneRenderer = {
            draw: target => {
                const p = this.params;
                if (!p) return;
                const ts = p.chart.timeScale();
                const { fontSize, fontFamily } = p.chart.options().layout;
                target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
                    ctx.font = `${fontSize}px ${fontFamily}`;
                    ctx.textAlign = 'center';
                    ctx.textBaseline = 'top';
                    ctx.fillStyle = this.color;
                    // A halo in the panel colour keeps a label legible where
                    // the dashed line runs through it (steep last segment on
                    // a phone).
                    ctx.strokeStyle = this.halo;
                    ctx.lineWidth = 4;
                    ctx.lineJoin = 'round';
                    for (const l of this.labels) {
                        const x = ts.timeToCoordinate(l.time);
                        const y = p.series.priceToCoordinate(l.value);
                        if (x == null || y == null) continue;
                        // The last dot sits on the window's right edge, so a
                        // centred label would be cut in half: keep it inside.
                        const half = ctx.measureText(l.text).width / 2;
                        const cx = Math.min(Math.max(x, half + 2), mediaSize.width - half - 2);
                        ctx.strokeText(l.text, cx, y + 8);
                        ctx.fillText(l.text, cx, y + 8);   // clear of the 3px dot
                    }
                });
            },
        };
        this.view = { zOrder: () => 'top', renderer: () => renderer };
    }
    attached(params: SeriesAttachedParameter<Time>) { this.params = params; }
    detached() { this.params = null; }
    paneViews() { return [this.view]; }
}

function defaultRange(series?: { date: string }[]): string {
    if (!series?.length) return '1y';
    const months = (Date.parse(series[series.length - 1].date) - Date.parse(series[0].date))
        / (30.4375 * 86400e3);
    return months < 4 ? '1m' : months < 8 ? '6m' : '1y';
}

type Props = {
    printing?: string;
    game: string;
    id: number;
    forecasts?: Forecast[];   // model forecasts; the tier matching the shown grade is drawn dashed
};

function addMonths(date: string, months: number) {
    const d = new Date(date + 'T00:00:00Z');
    d.setUTCMonth(d.getUTCMonth() + months);
    return d.toISOString().slice(0, 10);
}

function addDays(date: string, days: number) {
    const d = new Date(date + 'T00:00:00Z');
    d.setUTCDate(d.getUTCDate() + days);
    return d.toISOString().slice(0, 10);
}

// Each forecast horizon's REAL target date, from the last real point (tooltip
// and modal). Where its dot is DRAWN is decided in the chain builder below.
// Fixed week-based lengths (4/26/52 weeks): month arithmetic has no answer for
// "Aug 31 + 1 month" (setUTCMonth would roll it into October). The site serves
// 1m/6m/12m only (1w is pipeline-internal; the weekly model was retired
// permanently 2026-09-29 — twice-weekly crawls ended daily price accrual).
const HORIZON_OFFSET: Record<string, (date: string) => string> = {
    '1m': d => addDays(d, 28),
    '6m': d => addDays(d, 182),
    '12m': d => addDays(d, 364),
    // The early estimate (2026-11-12, user: "I want it to" show on the chart):
    // a card too new for the usual forecast carries this one-month first
    // guess instead, drawn as the chain's only dot until the 1M replaces it.
    'launch1m': d => addDays(d, 28),
};

// Past forecasts for the shown tier, as dots placed at the date each forecast
// was aiming at (a 1M generated June 20 plots 28 days later on July 18, right
// against what the price actually did). The API only returns matured ones
// (target date already passed, so a 1Y only appears once it is over a year
// old). The view picker
// chooses what to plot: "latest" = the most recently matured one per horizon
// (e.g. the 1M issued a month ago); a horizon key = every matured forecast of
// that one category.
const PAST_HORIZONS = ['1m', '6m', '12m'];
const HORIZON_LABEL: Record<string, string> = { '1m': '1M', '6m': '6M', '12m': '1Y', 'launch1m': 'EARLY' };
// The early estimate stands in for a 1M the card does not have yet; once the
// tier carries a real 1M the chain (like the table) shows that one only.
const chainForecasts = (forecasts: Forecast[] | undefined, grade: string) => {
    const tier = (forecasts ?? []).filter(f => f.target === grade && HORIZON_OFFSET[f.horizon]);
    return tier.some(f => f.horizon === '1m') ? tier.filter(f => f.horizon !== 'launch1m') : tier;
};
const HORIZON_WORDS: Record<string, string> = { '1m': '1-month', '6m': '6-month', '12m': '1-year', 'launch1m': 'early' };
const CONF_LABEL: Record<string, string> = { high: 'High', med: 'Medium', low: 'Low' };

// What a click on a forecast point opens (2026-10-28): a future point on the
// dashed chain, or an earlier forecast's dot with its outcome.
type FocusModal =
    | { kind: 'future'; f: Forecast; time: string; baseDate: string }
    | { kind: 'past'; p: PastForecast };

// Coarse pointer = fingers. Decided once: it drives the default window, the
// tap handling and the one-time hint (2026-10-28 touch pass).
const IS_COARSE = typeof window !== 'undefined' && !!window.matchMedia?.('(pointer: coarse)').matches;
const HINT_KEY = 'chart-touch-hint-seen';
const hintSeen = () => { try { return localStorage.getItem(HINT_KEY) === '1'; } catch { return false; } };
const markHintSeen = () => { try { localStorage.setItem(HINT_KEY, '1'); } catch { /* private mode */ } };

const fmtLongDate = (d: string) =>
    new Date(d + 'T00:00:00Z').toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' });
const money = (v: number) => `$${v.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const signedPct = (v: number) => `${v >= 0 ? '+' : ''}${v.toFixed(1)}%`;

// At most one dot per 28-day slot, slots anchored at today (today−28d,
// today−56d, …; "a month" is always exactly 28 days — calendar months vary and
// can name impossible dates). Each slot takes the not-yet-used forecast whose
// issue date is closest to it (within 14 days, so the slots tile the timeline
// with no gaps); when two forecasts were issued days apart, the one nearest a
// whole 28-day step from today wins and the rest stay hidden.
function monthlyIncrements(candidates: PastForecast[], stepDays = 28): PastForecast[] {
    const dated = candidates.filter(f => f.asOf);
    if (dated.length <= 1) return dated;
    const STEP = stepDays * 86400e3;
    const HALF_STEP = (stepDays / 2) * 86400e3;
    const oldest = Math.min(...dated.map(f => Date.parse(f.asOf!)));
    const today = Date.now();
    const used = new Set<PastForecast>();
    const picks: PastForecast[] = [];
    for (let k = 1; ; k++) {
        const slot = today - k * STEP;
        if (slot < oldest - HALF_STEP) break;
        let best: PastForecast | undefined;
        let bestDist = HALF_STEP;
        for (const f of dated) {
            if (used.has(f)) continue;
            const dist = Math.abs(Date.parse(f.asOf!) - slot);
            if (dist <= bestDist) { best = f; bestDist = dist; }
        }
        if (best) { used.add(best); picks.push(best); }
    }
    return picks.sort((a, b) => (a.asOf! < b.asOf! ? -1 : 1));
}

// stepDays: how densely a horizon view tiles its dots — the 1M range view
// uses 7-day slots (nightly cohorts support up to daily), wider views 28.
function pickPastForecasts(past: PastForecast[], grade: string, view: string,
                           stepDays = 28): PastForecast[] {
    if (view !== 'latest')
        return monthlyIncrements(past.filter(f => f.target === grade && f.horizon === view), stepDays);
    return PAST_HORIZONS.flatMap(horizon => {
        const candidates = past.filter(f => f.target === grade && f.horizon === horizon);
        if (!candidates.length) return [];
        // Month-bucket cohorts (graded tiers) issue a forecast every day that
        // all aim at the same next-month date, so "latest targetDate" alone is
        // an 18-way tie. Break it toward the EARLIEST issue: the dot shown is
        // the full-horizon forecast, not one made the day before it landed.
        const issued = (f: PastForecast) => f.asOf ?? f.issuedAt ?? '9999-12-31';
        const latest = candidates.reduce((m, f) => (f.targetDate > m ? f.targetDate : m),
                                         candidates[0].targetDate);
        return [candidates
            .filter(f => f.targetDate === latest)
            .reduce((a, b) => (issued(a) <= issued(b) ? a : b))];
    });
}

export default function PriceHistoryChart({ game, id, printing, forecasts }: Props) {
    const { data, isLoading } = useFetchCardHistoryQuery({ game, id, printing });
    const { data: pastData } = useFetchCardForecastHistoryQuery({ game, id, printing });
    const containerRef = useRef<HTMLDivElement>(null);
    const [grade, setGrade] = useState('ungraded');
    // The tab the user picked, or null for the card's own default (see
    // defaultRange); derived below once the history is known, so the first
    // build already uses the right window and nothing flashes.
    const [pickedRange, setRange] = useState<string | null>(null);
    const [showHint, setShowHint] = useState(() => IS_COARSE && !hintSeen());
    const [hidden, setHidden] = useState<Set<string>>(new Set());
    // 'latest' = most recent matured per horizon; a horizon key = all of that category.
    const [pastView, setPastView] = useState('latest');

    const toggleKey = (id_: string) => setHidden(prev => {
        const next = new Set(prev);
        if (next.has(id_)) next.delete(id_); else next.add(id_);
        return next;
    });

    // Live handles to the drawn series, so hovering a legend key can thicken
    // its line in place (applyOptions) without rebuilding the chart.
    const seriesByKey = useRef<Record<string, ISeriesApi<SeriesType>[]>>({});
    // User's zoom/pan survives effect rebuilds (2026-08-27: a click re-renders
    // the parent, new prop identities re-run the effect, and the rebuilt chart
    // snapped back to the tab window — reported as "click resets the zoom").
    // Cleared only when the user intentionally changes view (grade/range tab).
    const savedRange = useRef<{ from: Time; to: Time } | null>(null);
    const viewKey = useRef('');
    const [focusModal, setFocusModal] = useState<FocusModal | null>(null);

    const highlightKey = (key: string | null) => {
        for (const [k, list] of Object.entries(seriesByKey.current)) {
            const hot = k === key;
            for (const s of list) {
                if (k === 'history' || k === 'forecast')
                    s.applyOptions({ lineWidth: hot ? 4 : 2 });
                else
                    s.applyOptions({ pointMarkersRadius: hot ? 5 : 3 });   // past-forecast dots
            }
        }
    };

    const grades = data ? GRADE_TIERS.filter(g => data.series[g]?.length) : [];
    const range = pickedRange
        ?? defaultRange(data?.series[grades.includes(grade) ? grade : grades[0] ?? '']);

    // A new card starts from its own default window, not the last card's tab
    // (state adjusted during render, the React-sanctioned reset-on-prop-change).
    const cardKey = `${game}/${id}/${printing ?? ''}`;
    const [rangeCard, setRangeCard] = useState(cardKey);
    if (rangeCard !== cardKey) { setRangeCard(cardKey); setRange(null); }

    // default to the first available tier once data arrives
    if (grades.length && !grades.includes(grade)) setGrade(grades[0]);

    // A category view resets when switching tiers (that horizon may not exist there).
    const [viewTier, setViewTier] = useState(grade);
    if (viewTier !== grade) { setViewTier(grade); setPastView('latest'); }

    useEffect(() => {
        const el = containerRef.current;
        const all = data?.series[grade];
        if (!el || !all?.length) return;

        // Mobile pass (2026-09-13): narrow screens get a shorter chart, a
        // history-dominated 1M window, bigger touch targets, and a docked
        // tooltip; coarse pointers get bigger dots and a fatter hit radius.
        const narrow = el.clientWidth < 520;
        const coarse = typeof window !== 'undefined'
            && !!window.matchMedia?.('(pointer: coarse)').matches;
        const dotR = coarse ? 5 : 3;
        // Source per date, for the line tooltip and the source-era overlay
        // (2026-09-13 honesty pass: PriceCharting-era history and injected
        // forecast-base points must be tellable from daily TCGplayer market
        // data — a mixed line with no provenance reads as broken).
        const sourceByDate = new Map<string, string>(
            all.map(p => [p.date, (p as { source?: string }).source ?? 'tcgplayer']));

        // Level-of-detail tiers (2026-08-22): the served series mixes monthly
        // history with the daily fleet tail, which made the last month read as
        // a different, denser line than the rest. The DRAWN line is uniform —
        // one cadence for the whole visible window — and zooming swaps tiers,
        // so daily detail is on demand instead of always-on.
        //   > ~14 months visible: monthly (last point per calendar month)
        //   ~3.5-14 months:       weekly  (last point per 7-day slot)
        //   under ~3.5 months:    daily   (every served point)
        const lastDate = all[all.length - 1].date;
        const day0 = Date.parse(lastDate);
        // The range tabs set the visible WINDOW (zoom then roams freely over
        // the full series); dots outside the window no longer stretch the axis
        // because nothing calls fitContent on a windowed view.
        const months = RANGES.find(r => r.key === range)?.months;
        const cutoff = months ? addMonths(lastDate, -months) : null;

        // Past forecasts are picked BEFORE the line tiers are built: every
        // visible dot's true context — the price on its generation day and
        // the price that landed on its target day — is injected into EVERY
        // tier, so a downsampled line still passes through the exact prices
        // a forecast is judged against (2026-08-27: on the monthly tier the
        // line read ~$113 where a forecast's real base was $38).
        const dotStep = range === '1m' ? 7 : 28;
        // Only forecasts with a real price to stand next to (or still ahead):
        // see hasPriceToMeet. Filtered BEFORE the pick, so the "latest" view
        // falls back to the newest forecast that has landed on a price.
        const todayStr = new Date().toISOString().slice(0, 10);
        const comparable = (pastData?.forecasts ?? [])
            .filter(f => hasPriceToMeet(f.targetDate, lastDate, todayStr));
        const pastPicks = pickPastForecasts(comparable, grade, pastView, dotStep)
            .filter(p => !hidden.has(p.horizon))
            .filter(p => p.asOf && (!cutoff || p.targetDate >= cutoff));
        const inject = new Map<string, number>();
        for (const p of pastPicks) {
            const t = p.issuedAt ?? p.asOf;
            // Never past the last real price (2026-12-01). A series priced once
            // a month keeps its latest point on the 1st while forecasts are
            // made all month, so a starting price from the 3rd was appended
            // AFTER the latest real point: the line ended on that old price
            // and the forecast chain started from it ($5,975 on a card shown
            // at $4,988, drawing a fall under a table that said +4%).
            if (t && p.basePrice != null && t < p.targetDate && t <= lastDate) inject.set(t, p.basePrice);
            if (p.realizedPrice != null && p.targetDate <= lastDate)
                inject.set(p.targetDate, p.realizedPrice);
        }
        // Injected points that aren't real series dates get their own muted
        // markers + a tooltip label, so a cross-era forecast base can't
        // masquerade as a market print.
        const injectedOnly = [...inject].filter(([d]) => !sourceByDate.has(d));
        for (const [d] of injectedOnly) sourceByDate.set(d, 'forecast reference');
        const bucketLast = (keyOf: (d: string) => string) => {
            const m = new Map<string, typeof all[number]>();
            for (const p of all) m.set(keyOf(p.date), p);   // later points win
            return [...m.values()].sort((a, b) => (a.date < b.date ? -1 : 1));
        };
        const enrich = (pts: typeof all) => {
            const have = new Set(pts.map(p => p.date));
            const extra = [...inject]
                .filter(([d]) => !have.has(d))
                .map(([date, price]) => ({ ...pts[0], date, price }));
            return extra.length ? [...pts, ...extra].sort((a, b) => (a.date < b.date ? -1 : 1)) : pts;
        };
        const tiers = {
            daily: enrich(all),
            weekly: enrich(bucketLast(d => String(Math.floor((day0 - Date.parse(d)) / (7 * 86400e3))))),
            monthly: enrich(bucketLast(d => d.slice(0, 7))),
        };
        const tierFor = (spanDays: number): keyof typeof tiers =>
            spanDays <= 105 ? 'daily' : spanDays <= 420 ? 'weekly' : 'monthly';

        // Same view as last build -> restore the user's zoom; a real tab or
        // grade change starts fresh from the tab window. So does the forecast
        // chain arriving (or being switched off): the history often lands
        // first, and a zoom saved from that chain-less build cut the chain
        // off at the right edge (2026-11-12, a five-day-old card on a phone).
        const key = grade + '|' + range + '|' + (hidden.has('forecast') ? 0 : chainForecasts(forecasts, grade).length);
        const keep = viewKey.current === key ? savedRange.current : null;
        viewKey.current = key;
        if (!keep) savedRange.current = null;
        const spanFrom = keep ? String(keep.from) : (cutoff ?? all[0].date);
        const spanTo = keep ? Date.parse(String(keep.to)) : day0;
        let tier = tierFor((spanTo - Date.parse(spanFrom)) / 86400e3);
        const points = tiers[tier];
        if (!points.length) return;

        // Theme colors come from the CSS variables so both palettes stay in sync.
        const css = getComputedStyle(el);
        const v = (name: string, fallback: string) => css.getPropertyValue(name).trim() || fallback;
        const history = v('--chart-history', '#3d7dca');
        const forecastColor = v('--chart-forecast', '#e0b000');
        const textMuted = v('--text-muted', '#8b96ad');
        const panelBg = (() => {
            for (let n: HTMLElement | null = el; n; n = n.parentElement) {
                const bg = getComputedStyle(n).backgroundColor;
                if (bg && bg !== 'transparent' && !/^rgba\(\s*\d+,\s*\d+,\s*\d+,\s*0\)$/.test(bg)) return bg;
            }
            return '#0f172a';
        })();
        const border = v('--border', '#2e3a52');

        // A date label is centred on its tick, so one closer to the plot's
        // left edge than half its own width is cut by that edge ("an 1" for
        // "Jan 1" on a phone, 2026-12-02). In the view the chart opens on,
        // such a label is left out. The stretch of days it covers is measured
        // once, at the first paint (`made` is the chart, which exists by
        // then), and kept: the library keeps each label's text after asking
        // for it, so a rule that followed the pan would blank every label
        // that entered from the left. (Clearing the kept text by re-applying
        // the time scale's options resets the view; tried and dropped.)
        let made: IChartApi | null = null;
        const LABEL_ROOM = 20;
        let cutFrom: string | null = null, cutTo = '';

        const chart = createChart(el, {
            height: narrow ? 320 : 340,
            autoSize: true,
            layout: { background: { type: ColorType.Solid, color: 'transparent' }, textColor: textMuted },
            grid: { vertLines: { color: border }, horzLines: { color: border } },
            rightPriceScale: { borderColor: border },
            // The library's default crosshair is a dashed grey vertical +
            // horizontal pair with axis labels, drawn on every hover
            // ("the grey line keeps appearing", 2026-10-28). Gone: the focus
            // marker and tooltip below do the pointing instead.
            crosshair: {
                vertLine: { visible: false, labelVisible: false },
                horzLine: { visible: false, labelVisible: false },
            },
            timeScale: {
                borderColor: border,
                // The daily whitespace grid (below) can put thousands of
                // slots on a multi-year card; the default 0.5px minimum bar
                // width would stop "ALL" from fitting on narrow charts.
                minBarSpacing: 0.05,
                // The library spaces its date labels for eight characters; ours
                // are six ("Sep 29"). On a phone that left room for one label
                // across a year of history (2026-12-01).
                tickMarkMaxCharacterLength: narrow ? 6 : 8,
                // Uniform tick labels (2026-10-01, user request): always
                // "Sep 29". The library's default mixes "Sep", "29" and
                // "2027" marks, which read as equal spans side by side.
                // No dates under the forecast stretch (2026-11-08): its dots
                // are spread evenly, not by time, and each carries its label.
                tickMarkFormatter: (t: Time) => {
                    const day = String(t);
                    if (day > lastDate) return '';
                    if (cutFrom === null && made) {
                        const ts = made.timeScale();
                        const left = ts.coordinateToTime(0), room = ts.coordinateToTime(LABEL_ROOM);
                        cutFrom = left ? String(left) : '';
                        cutTo = left && room ? String(room) : '';
                    }
                    if (cutFrom && day >= cutFrom && day < cutTo) return '';
                    return new Date(String(t) + 'T00:00:00Z').toLocaleDateString('en-US',
                        { month: 'short', day: 'numeric', timeZone: 'UTC' });
                },
            },
            // Zoom is a first-class control (2026-08-22): wheel zooms around
            // the cursor, pinch zooms on touch, horizontal drag pans. Vertical
            // touch drag stays OFF so the page still scrolls over the chart.
            handleScroll: { pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false, mouseWheel: false },
            handleScale: { mouseWheel: true, pinch: true, axisPressedMouseMove: true, axisDoubleClickReset: true },
        });
        made = chart;
        seriesByKey.current = {};
        const cleanups: (() => void)[] = [];
        const track = (key: string, s: ISeriesApi<SeriesType>) =>
            (seriesByKey.current[key] ??= []).push(s);

        // Steady price axis (2026-11-09, user: "the chart moves around too
        // much vertically when you scroll through horizontally"). The library
        // re-fits the price axis to whatever is in view on EVERY pan step, so
        // the line leapt under the cursor. The axis is ours now: every series
        // opts out of autoscale and the day-grid series (always present, and
        // valued on every day because the library skips a series with no
        // valued row in view when it scales) reports one range, `shown`,
        // which only changes when the data in view leaves
        // it or fills less than about half of it, and then eases to the new
        // range instead of jumping (settleScale, below the series).
        const noScale = { autoscaleInfoProvider: () => null };
        let shown: { min: number; max: number } | null = null;

        let historySeries: ISeriesApi<SeriesType> | null = null;
        if (!hidden.has('history')) {
            const series = chart.addSeries(AreaSeries, {
                ...noScale,
                lineColor: history,
                topColor: 'rgba(61, 125, 202, 0.30)',
                bottomColor: 'rgba(61, 125, 202, 0.02)',
                lineWidth: 2,
                priceFormat: { type: 'price', precision: 2, minMove: 0.01 },
            });
            series.setData(points.map(p => ({ time: p.date, value: p.price })));
            track('history', series);
            historySeries = series;
        }

        // The PriceCharting-era overlay (a grey line over the spliced stretch,
        // 2026-09-13) is gone (2026-11-09, user: "I'm still seeing grey-ish
        // line on the chart sometimes"): with no legend entry it read as a
        // broken line. The per-point tooltip still names the source.

        // Injected forecast-base/realized points: muted standalone markers.
        if (injectedOnly.length && !hidden.has('history')) {
            const inj = chart.addSeries(LineSeries, {
                ...noScale,
                color: textMuted,
                lineVisible: false,
                pointMarkersVisible: true,
                pointMarkersRadius: coarse ? 3.5 : 2.5,
                priceLineVisible: false,
                lastValueVisible: false,
                crosshairMarkerVisible: false,
            });
            inj.setData(injectedOnly
                .map(([date, price]) => ({ time: date, value: price }))
                .sort((a, b) => (a.time < b.time ? -1 : 1)));
        }

        // Dashed gold forecast chain: one SEGMENT per period, each continuing
        // from the previous horizon's endpoint — last real point -> 1m -> 6m
        // -> 12m — with a dot marking each horizon along the way.
        const tierFc = hidden.has('forecast') ? [] : chainForecasts(forecasts, grade);
        const last = points[points.length - 1];
        // Each future point keeps its forecast: it is hoverable (focus +
        // tooltip) and clickable (modal) like the earlier-forecast dots.
        // `time` is the REAL target date (tooltip, modal); `slot` is where the
        // dot is DRAWN. Equal segments (2026-11-08, user: "make the forecast
        // lengths on the chart equal lengths horizontally"): on the
        // time-proportional axis the 1M dot sat a hair past today while 6M
        // and 1Y stretched across the rest, so the dots are now spread evenly
        // over the same total width the real chain would take. The dates
        // under that stretch are blanked (tickMarkFormatter) and each dot
        // carries its horizon label instead, so the axis never implies a
        // linear scale it no longer has there.
        const sorted = tierFc
            .map(f => ({ f, time: HORIZON_OFFSET[f.horizon](last.date), value: f.forecastPrice }))
            .sort((a, b) => a.time.localeCompare(b.time));
        const spanDays = sorted.length
            ? Math.round((Date.parse(sorted[sorted.length - 1].time) - Date.parse(last.date)) / 86400e3)
            : 0;
        // On the 1M tab the WHOLE chain is as wide as the month of history
        // it follows (user, 2026-11-08, after 28-day segments still read as
        // too long: "whole forecast = one month"), so history and forecast
        // split the plot in half and each segment is a third of a month.
        // The other tabs keep the natural size: equal shares of the real
        // chain's span.
        // A card younger than the tab's month has only its own days on
        // screen, so the chain is as wide as those (2026-11-12: a five-day-old
        // card's month-wide early estimate squeezed its history into a sliver).
        const histFrom = cutoff && cutoff > all[0].date ? cutoff : all[0].date;
        const histDays = cutoff
            ? Math.max(3, Math.round((day0 - Date.parse(histFrom)) / 86400e3))
            : spanDays;
        const segDays = !sorted.length ? 0
            : Math.max(1, Math.round((range === '1m' ? histDays : spanDays) / sorted.length));
        const chainFc = sorted.map((c, i) => ({ ...c, slot: addDays(last.date, segDays * (i + 1)) }));
        const chainPts = [
            { time: last.date, value: last.price },
            ...chainFc.map(c => ({ time: c.slot, value: c.value })),
        ];
        for (let i = 0; i + 1 < chainPts.length; i++) {
            const seg = chart.addSeries(LineSeries, {
                ...noScale,
                color: forecastColor,
                lineWidth: 2,
                lineStyle: LineStyle.Dashed,
                pointMarkersVisible: true,
                pointMarkersRadius: 3,
                priceLineVisible: false,
                lastValueVisible: false,
                crosshairMarkerVisible: false,
            });
            seg.setData([chainPts[i], chainPts[i + 1]]);
            track('forecast', seg);
            // The horizon names under the dots stand in for the blanked dates.
            if (i === 0) seg.attachPrimitive(new HorizonLabelsPrimitive(chainFc.map(c => ({
                time: c.slot as Time, value: c.value, text: HORIZON_LABEL[c.f.horizon] ?? c.f.horizon,
            })), textMuted, panelBg));
        }

        // Past-forecast review: each matured prediction is a single dot placed
        // at (the date it predicted FOR, the price it predicted) — the vertical
        // gap to the history line at that date IS the miss. Coloured by horizon,
        // line hidden — the point is the whole mark. Its details (horizon,
        // generation date, price) show on hover / tap via the tooltip.
        const pastColors: Record<string, string> = {
            '1m': v('--chart-past-1m', '#c678dd'),
            '6m': v('--chart-past-6m', '#ff9e64'),
            '12m': v('--chart-past-12m', '#f06292'),
        };
        // A past forecast's anchor is its own record: the price it was
        // computed FROM (basePrice) on the day it was generated (issuedAt).
        // Do NOT snap onto the drawn price line — sparse series interpolate
        // between distant points, so the line's height on the issue date can
        // be far from the true generation-day price, and snapping drew the
        // trajectory from a price the forecast never saw (user report
        // 2026-08-14). If the tail floats off the line, the LINE is the
        // approximation there, not the anchor.
        const anchorOf = (p: { asOf?: string, issuedAt?: string, basePrice?: number, targetDate: string }) => {
            // Anchor must sit STRICTLY BEFORE the dot on the time axis —
            // descending setData times throw and kill every series.
            const t = p.issuedAt ?? p.asOf;
            return t && p.basePrice != null && t < p.targetDate
                ? { time: t, value: p.basePrice } : null;
        };
        type PointMeta = {
            series: ISeriesApi<SeriesType>; horizon: string; asOf: string; issuedAt?: string;
            targetDate: string; price: number; realizedPrice?: number;
            anchorTime?: string; anchorValue?: number;
        };
        const pastPointMeta: PointMeta[] = [];
        // pastPicks computed above, before the tiers — its anchor/realized
        // prices are injected into every tier's line.
        for (const p of pastPicks) {
            // Permanently inkless anchor holding this forecast's generation
            // date (and base price) on the time axis. The hover trajectory is
            // drawn by ONE shared overlay series below — but if these times
            // only appeared when hovered, the index-based axis would re-space
            // mid-hover and slide the dots out from under the cursor.
            const a = anchorOf(p);
            if (a) {
                const anchor = chart.addSeries(LineSeries, {
                    ...noScale,
                    lineVisible: false,
                    pointMarkersVisible: false,
                    priceLineVisible: false,
                    lastValueVisible: false,
                    crosshairMarkerVisible: false,
                });
                anchor.setData([a, { time: p.targetDate, value: p.forecastPrice }]);
            }
            const dot = chart.addSeries(LineSeries, {
                ...noScale,
                color: pastColors[p.horizon] ?? '#c678dd',
                lineVisible: false,          // markers only — no connecting line
                pointMarkersVisible: true,
                pointMarkersRadius: dotR,
                priceLineVisible: false,
                lastValueVisible: false,
                crosshairMarkerVisible: false,
            });
            dot.setData([{ time: p.targetDate, value: p.forecastPrice }]);
            track(p.horizon, dot);
            pastPointMeta.push({ series: dot, horizon: p.horizon, asOf: p.asOf!, issuedAt: p.issuedAt,
                                 targetDate: p.targetDate, price: p.forecastPrice,
                                 realizedPrice: p.realizedPrice,
                                 anchorTime: a?.time, anchorValue: a?.value });
        }

        // One shared overlay draws the hovered dot's trajectory (generation
        // point -> predicted point) by swapping its data; empty data = hidden.
        // Its times always exist via the anchors, so the axis never moves.
        const traj = chart.addSeries(LineSeries, {
            ...noScale,
            color: '#c678dd',
            lineWidth: 1,
            lineStyle: LineStyle.Dotted,
            pointMarkersVisible: true,
            pointMarkersRadius: 2,
            priceLineVisible: false,
            lastValueVisible: false,
            crosshairMarkerVisible: false,
        });
        // Focus marker (2026-10-28, "gravity"): ONE overlay point that jumps
        // to whichever point is nearest the cursor — a point on the price
        // line, a future forecast point, or an earlier forecast's dot — and
        // grows as the cursor closes in. Its times are always existing slots
        // (series data or the day grid), so the axis never re-spaces.
        const focus = chart.addSeries(LineSeries, {
            ...noScale,
            lineVisible: false,
            pointMarkersVisible: true,
            pointMarkersRadius: 4,
            color: history,
            priceLineVisible: false,
            lastValueVisible: false,
            crosshairMarkerVisible: false,
        });
        let focusKey = '';
        const setFocus = (time: string | null, value: number, color: string, r: number) => {
            const k = time ? `${time}|${value}|${color}|${r.toFixed(1)}` : '';
            if (k === focusKey) return;
            focusKey = k;
            if (!time) { focus.setData([]); return; }
            focus.applyOptions({ color, pointMarkersRadius: r });
            focus.setData([{ time: time as Time, value }]);
        };
        let shownTraj: PointMeta | null = null;
        const showLink = (m: PointMeta | null) => {
            if (m === shownTraj) return;
            shownTraj = m;
            if (!m || m.anchorTime == null || m.anchorValue == null) { traj.setData([]); return; }
            traj.applyOptions({ color: pastColors[m.horizon] ?? '#c678dd' });
            traj.setData([{ time: m.anchorTime, value: m.anchorValue },
                          { time: m.targetDate, value: m.price }]);
        };

        // The price range the axis should show for a time window: everything
        // drawn in it (the history line at the tier on screen, its injected
        // reference prices, the forecast chain at its drawn slots, the
        // earlier-forecast dots and their anchors), with a little room at
        // both ends. The library's own scale margins apply on top, as before.
        // A hidden line is left out, as it is from the drawing.
        const SCALE_PAD = 0.04, GROW = 0.12, LEAD = 0.18, KEEP_FILL = 0.55, EASE_MS = 260;
        const targetFor = (from: string, to: string, drawn: keyof typeof tiers = tier) => {
            let lo = Infinity, hi = -Infinity;
            const take = (v: number) => { if (Number.isFinite(v)) { if (v < lo) lo = v; if (v > hi) hi = v; } };
            if (historySeries) {
                for (const p of tiers[drawn]) if (p.date >= from && p.date <= to) take(p.price);
                for (const [d, v] of inject) if (d >= from && d <= to) take(v);
            }
            for (const c of chainPts) if (c.time >= from && c.time <= to) take(c.value);
            for (const m of pastPointMeta) {
                if (m.targetDate >= from && m.targetDate <= to) take(m.price);
                if (m.anchorTime != null && m.anchorValue != null
                    && String(m.anchorTime) >= from && String(m.anchorTime) <= to) take(m.anchorValue);
            }
            if (!Number.isFinite(lo)) return null;
            const span = Math.max(hi - lo, Math.abs(hi) * 0.02, 0.01);
            return { min: lo - span * SCALE_PAD, max: hi + span * SCALE_PAD };
        };
        let easing: number | null = null;
        // Any right-scale option change makes the library re-ask the provider.
        const repaintScale = () => chart.priceScale('right').applyOptions({ autoScale: true });
        const easeTo = (t: { min: number; max: number }) => {
            if (easing != null) cancelAnimationFrame(easing);
            const from = shown ?? t;
            const t0 = performance.now();
            const step = (now: number) => {
                const k = Math.min(1, (now - t0) / EASE_MS);
                const e = 1 - Math.pow(1 - k, 3);
                shown = { min: from.min + (t.min - from.min) * e, max: from.max + (t.max - from.max) * e };
                repaintScale();
                easing = k < 1 ? requestAnimationFrame(step) : null;
            };
            easing = requestAnimationFrame(step);
        };
        // Hysteresis: keep the shown range while the data in view stays inside
        // it and fills at least KEEP_FILL of it; otherwise ease to the fit,
        // with GROW headroom at both ends and LEAD more on the side the data
        // just broke through, since a pan that is revealing higher (or lower)
        // prices tends to keep doing so: the axis settles once instead of
        // nudging on every step. The first call (no range yet) lands at once,
        // so the first paint is right without an animation.
        const settleScale = (from: string, to: string, drawn: keyof typeof tiers = tier) => {
            const t = targetFor(from, to, drawn);
            if (!t) return;
            if (!shown) { shown = t; repaintScale(); return; }
            const span = t.max - t.min;
            const over = t.max > shown.max, under = t.min < shown.min;
            const fill = span / (shown.max - shown.min);
            if (!over && !under && fill >= KEEP_FILL) return;
            easeTo({ min: t.min - span * (GROW + (under ? LEAD : 0)),
                     max: t.max + span * (GROW + (over ? LEAD : 0)) });
        };
        // The library reports intermediate windows while it lays a new range
        // out (and several per frame during a drag); settling on each one
        // eased the axis to windows nobody saw. A short wait coalesces them.
        let settleTimer: number | null = null;
        const settleSoon = (from: string, to: string) => {
            if (settleTimer != null) clearTimeout(settleTimer);
            settleTimer = window.setTimeout(() => { settleTimer = null; settleScale(from, to); }, 80);
        };
        cleanups.push(() => {
            if (easing != null) cancelAnimationFrame(easing);
            if (settleTimer != null) clearTimeout(settleTimer);
        });

        // Hover (desktop) / tap (touch) tooltip for the past-forecast dots.
        // lightweight-charts fires crosshair moves for taps too, so one handler
        // covers both. seriesData only carries a dot's series at its own time.
        el.style.position = 'relative';
        const tip = document.createElement('div');
        tip.className = 'chart-tip' + (narrow ? ' chart-tip--docked' : '');
        tip.style.display = 'none';
        el.appendChild(tip);
        const fmtDate = (d: string) =>
            new Date(d + 'T00:00:00Z').toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' });

        const renderTip = (m: PointMeta, x: number, y: number) => {
            // Fulfilled dots show the forecast NEXT TO the price that actually
            // landed on that date — the miss in dollars, not just as a visual
            // gap. Pending dots say when they land instead.
            const due = m.targetDate <= new Date().toISOString().slice(0, 10);
            const outcome = m.realizedPrice != null
                ? `<span>actual $${m.realizedPrice.toFixed(2)} on ${fmtDate(m.targetDate)}</span>`
                : due
                    ? `<span>for ${fmtDate(m.targetDate)}; no price for that day yet</span>`
                    : `<span>lands ${fmtDate(m.targetDate)}</span>`;
            tip.innerHTML =
                `<strong>${HORIZON_LABEL[m.horizon] ?? m.horizon} forecast</strong>` +
                `<span>generated ${fmtDate(m.issuedAt ?? m.asOf)}</span>` +
                `<span>$${m.price.toFixed(2)}</span>` +
                outcome +
                `<span class="chart-tip__hint">${coarse ? 'tap' : 'click'} for details</span>`;
            tip.style.display = 'flex';   // matches .chart-tip's column layout — 'block' would collapse the lines
            if (narrow) return;           // docked: CSS pins it below the plot
            const left = Math.min(Math.max(x + 12, 4), el.clientWidth - tip.offsetWidth - 4);
            tip.style.left = `${left}px`;
            tip.style.top = `${Math.max(y - tip.offsetHeight - 10, 4)}px`;
        };

        // Line readout (2026-09-13): hovering/tapping the price line itself
        // shows date, price, and PROVENANCE — TCGplayer market, PriceCharting
        // sales, or an injected forecast-reference point.
        const SOURCE_LABEL: Record<string, string> = {
            tcgplayer: 'TCGplayer market price',
            pricecharting: 'PriceCharting sales',
            'forecast reference': 'forecast reference point',
        };
        const renderFutureTip = (c: { f: Forecast; time: string }, x: number, y: number) => {
            const f = c.f;
            const pct = f.basePrice > 0 ? (f.forecastPrice / f.basePrice - 1) * 100 : null;
            tip.innerHTML =
                `<strong>${f.horizon === 'launch1m' ? 'Early estimate' : `${HORIZON_LABEL[f.horizon] ?? f.horizon} forecast`}</strong>` +
                `<span>$${f.forecastPrice.toFixed(2)}${pct != null ? ` (${signedPct(pct)})` : ''}</span>` +
                `<span>range $${f.low.toFixed(2)} to $${f.high.toFixed(2)}</span>` +
                `<span>for ${fmtDate(c.time)}</span>` +
                `<span class="chart-tip__hint">${coarse ? 'tap' : 'click'} for details</span>`;
            tip.style.display = 'flex';
            if (narrow) return;
            const left = Math.min(Math.max(x + 12, 4), el.clientWidth - tip.offsetWidth - 4);
            tip.style.left = `${left}px`;
            tip.style.top = `${Math.max(y - tip.offsetHeight - 10, 4)}px`;
        };

        const renderLineTip = (time: string, price: number, x: number, y: number) => {
            const src = sourceByDate.get(time);
            tip.innerHTML =
                `<strong>$${price.toFixed(2)}</strong>` +
                `<span>${fmtDate(time)}</span>` +
                (src ? `<span>${SOURCE_LABEL[src] ?? src}</span>` : '');
            tip.style.display = 'flex';
            if (narrow) return;
            const left = Math.min(Math.max(x + 12, 4), el.clientWidth - tip.offsetWidth - 4);
            tip.style.left = `${left}px`;
            tip.style.top = `${Math.max(y - tip.offsetHeight - 10, 4)}px`;
        };

        // Nearest point to the cursor, in pixels, across everything a person
        // can point at: the drawn price line's points, the future forecast
        // points and the earlier-forecast dots. The crosshair's own
        // seriesData only reports series with data at the hovered time slot,
        // which skipped dots on slots no other series shares; coordinates
        // treat every point alike.
        type Hit = { d: number; x: number; y: number; time: string; value: number; color: string }
            & ({ kind: 'line' } | { kind: 'future'; c: typeof chainFc[number] } | { kind: 'past'; m: PointMeta });
        const hitR = coarse ? 36 : 24;
        const nearest = (px: number, py: number): Hit | null => {
            // A holder, not a bare let: TypeScript does not see assignments
            // made inside the closure and would narrow a let to null/never.
            const acc: { best: Hit | null } = { best: null };
            const consider = (h: Hit) => { if (!acc.best || h.d < acc.best.d) acc.best = h; };
            const ts = chart.timeScale();
            for (const m of pastPointMeta) {
                const x = ts.timeToCoordinate(m.targetDate as Time);
                const y = m.series.priceToCoordinate(m.price);
                if (x == null || y == null) continue;
                consider({ kind: 'past', m, d: Math.hypot(x - px, y - py), x, y,
                           time: m.targetDate, value: m.price, color: pastColors[m.horizon] ?? '#c678dd' });
            }
            const scaleSeries = historySeries ?? focus;
            for (const c of chainFc) {
                const x = ts.timeToCoordinate(c.slot as Time);   // drawn position, not the real date
                const y = scaleSeries.priceToCoordinate(c.value);
                if (x == null || y == null) continue;
                // `time` here is where the focus marker is DRAWN, so it is the
                // slot: the real target date (c.time, for the tooltip and the
                // modal) lies past the day grid's end and would add a stray
                // slot to the axis, putting the marker off the dot.
                consider({ kind: 'future', c, d: Math.hypot(x - px, y - py), x, y,
                           time: c.slot, value: c.value, color: forecastColor });
            }
            if (historySeries) {
                for (const p of tiers[tier]) {
                    const x = ts.timeToCoordinate(p.date as Time);
                    if (x == null || Math.abs(x - px) > hitR) continue;
                    const y = historySeries.priceToCoordinate(p.price);
                    if (y == null) continue;
                    consider({ kind: 'line', d: Math.hypot(x - px, y - py), x, y,
                               time: p.date, value: p.price, color: history });
                }
            }
            return acc.best && acc.best.d <= hitR ? acc.best : null;
        };

        chart.subscribeCrosshairMove(param => {
            if (!param.point) { tip.style.display = 'none'; showLink(null); setFocus(null, 0, '', 0); return; }
            const hit = nearest(param.point.x, param.point.y);
            if (!hit) { tip.style.display = 'none'; showLink(null); setFocus(null, 0, '', 0); return; }
            // Gravity: the marker swells as the cursor closes in on the point.
            const closeness = 1 - hit.d / hitR;
            const base = hit.kind === 'line' ? 3 : dotR;
            setFocus(hit.time, hit.value, hit.color, base + 1 + 4 * closeness);
            if (hit.kind === 'past') { renderTip(hit.m, hit.x, hit.y); showLink(hit.m); return; }
            showLink(null);
            if (hit.kind === 'future') { renderFutureTip(hit.c, hit.x, hit.y); return; }
            renderLineTip(hit.time, hit.value, hit.x, hit.y);
        });

        // A click (or tap) on a forecast point opens its details.
        chart.subscribeClick(param => {
            if (!param.point) return;
            const hit = nearest(param.point.x, param.point.y);
            if (!hit || hit.kind === 'line') return;
            if (hit.kind === 'future') setFocusModal({ kind: 'future', f: hit.c.f, time: hit.c.time, baseDate: last.date });
            else {
                const p = pastPicks.find(q => q.targetDate === hit.m.targetDate && q.horizon === hit.m.horizon
                                              && q.forecastPrice === hit.m.price);
                if (p) setFocusModal({ kind: 'past', p });
            }
        });

        // Initial window: the user's preserved zoom if this is a prop-churn
        // rebuild, else the tab window. The tab window's right edge includes
        // the dashed forecast chain (it can reach a year past the last real
        // point), matching the old fitContent.
        const chainEnd = chainPts.length > 1 ? String(chainPts[chainPts.length - 1].time) : lastDate;

        // Time-proportional axis (2026-10-01): lightweight-charts spaces
        // BARS equally, not time — a monthly point, a lone daily print and a
        // next-month forecast each took one slot, so "Sep", "29" and "Oct"
        // read as equal gaps. This invisible series owns a slot for EVERY
        // calendar day from the first drawn point through the forecast
        // chain's end; the real series stay sparse and draw across the
        // whitespace, so horizontal distance equals elapsed time in every
        // tier and at every zoom.
        const grid = chart.addSeries(LineSeries, {
            // The one series that scales the axis: it reports `shown` (see noScale).
            autoscaleInfoProvider: () => shown ? { priceRange: { minValue: shown.min, maxValue: shown.max } } : null,
            lineVisible: false,
            pointMarkersVisible: false,
            priceLineVisible: false,
            lastValueVisible: false,
            crosshairMarkerVisible: false,
        });
        {
            const gridEnd = Date.parse(chainEnd > lastDate ? chainEnd : lastDate);
            // Every day carries the same (never drawn) value: the library only
            // asks a series for its autoscale range when that series has a
            // valued row at or after the left edge of the view, so a bare
            // whitespace grid would leave the axis with no range at all.
            const days: { time: Time; value: number }[] = [];
            const flat = all[all.length - 1].price;
            for (let t = Date.parse(all[0].date); t <= gridEnd; t += 86400e3)
                days.push({ time: new Date(t).toISOString().slice(0, 10) as Time, value: flat });
            grid.setData(days);
        }

        // Every tab, at every width, shows its slice of history and then the
        // WHOLE forecast chain (user, 2026-11-08: "each view to show the
        // historical timeline and then the full forecast"). The old phone
        // 1M cap at four weeks past the last point went with the year-long
        // chain it was protecting against: on 1M the chain is one month wide.
        const windowEnd = chainEnd > lastDate ? chainEnd : lastDate;
        if (keep) chart.timeScale().setVisibleRange(keep);
        else if (cutoff) chart.timeScale().setVisibleRange({ from: cutoff as Time, to: windowEnd as Time });
        else chart.timeScale().fitContent();
        {
            // The first range is measured at the tier the window will be drawn
            // at (the range handler below switches to it a moment later; the
            // tier chosen above looked at the history alone, not the chain).
            const f = keep ? String(keep.from) : (cutoff ?? all[0].date);
            const t = keep ? String(keep.to) : windowEnd;
            settleScale(f, t, tierFor((Date.parse(t) - Date.parse(f)) / 86400e3));
        }

        // Touch (2026-10-28): the library shows its crosshair on touch only in
        // a hold-and-drag tracking mode, so a plain tap did nothing and the
        // price line was unreachable by finger (285 emulated taps, zero
        // readouts). A tap now reads the nearest point exactly as a hover
        // does: focus marker + docked readout, kept until the next tap. A
        // drag still pans, pinch still zooms, and a double-tap on the plot
        // resets the zoom to the tab window (the library only resets from
        // the axes). The hold-and-drag scrub keeps working through the
        // crosshair handler above.
        if (coarse) {
            let t0 = 0, x0 = 0, y0 = 0, lastTap = 0, lastX = 0, lastY = 0;
            const onStart = (e: TouchEvent) => {
                const t = e.touches[0];
                if (!t) return;
                t0 = Date.now(); x0 = t.clientX; y0 = t.clientY;
            };
            const onEnd = (e: TouchEvent) => {
                const t = e.changedTouches[0];
                if (!t) return;
                if (Date.now() - t0 > 400 || Math.hypot(t.clientX - x0, t.clientY - y0) > 10) return;   // a drag, not a tap
                const now = Date.now();
                if (now - lastTap < 320 && Math.hypot(t.clientX - lastX, t.clientY - lastY) < 24) {
                    lastTap = 0;
                    savedRange.current = null;
                    // A stray drag on the price axis switches its autoscale off
                    // and a pinch there can zoom prices to a cents-wide band
                    // (seen under an emulated tap storm, 2026-10-28); the reset
                    // restores the price scale as well as the time window.
                    chart.priceScale('right').applyOptions({ autoScale: true });
                    if (cutoff) chart.timeScale().setVisibleRange({ from: cutoff as Time, to: windowEnd as Time });
                    else chart.timeScale().fitContent();
                    return;
                }
                lastTap = now; lastX = t.clientX; lastY = t.clientY;
                const r = el.getBoundingClientRect();
                const hit = nearest(t.clientX - r.left, t.clientY - r.top);
                if (!hit) { tip.style.display = 'none'; showLink(null); setFocus(null, 0, '', 0); return; }
                setFocus(hit.time, hit.value, hit.color, (hit.kind === 'line' ? 3 : dotR) + 4);
                if (hit.kind === 'past') { renderTip(hit.m, hit.x, hit.y); showLink(hit.m); }
                else {
                    showLink(null);
                    if (hit.kind === 'future') renderFutureTip(hit.c, hit.x, hit.y);
                    else renderLineTip(hit.time, hit.value, hit.x, hit.y);
                }
                if (!hintSeen()) { markHintSeen(); setShowHint(false); }
            };
            el.addEventListener('touchstart', onStart, { passive: true });
            el.addEventListener('touchend', onEnd, { passive: true });
            cleanups.push(() => {
                el.removeEventListener('touchstart', onStart);
                el.removeEventListener('touchend', onEnd);
            });
        }

        chart.timeScale().subscribeVisibleTimeRangeChange(r => {
            if (!r) return;
            savedRange.current = { from: r.from, to: r.to };
            settleSoon(String(r.from), String(r.to));

            if (!historySeries) return;
            const span = (Date.parse(String(r.to)) - Date.parse(String(r.from))) / 86400e3;
            const want = tierFor(span);
            if (want === tier) return;
            tier = want;
            const vr = chart.timeScale().getVisibleRange();
            historySeries.setData(tiers[tier].map(p => ({ time: p.date, value: p.price })));
            if (vr) chart.timeScale().setVisibleRange(vr);   // setData must not jump the viewport
        });

        return () => {
            for (const c of cleanups) c();
            seriesByKey.current = {};
            tip.remove();
            chart.remove();
        };
    }, [data, grade, range, forecasts, pastData, hidden, pastView]);

    if (isLoading) return <div>Loading chart…</div>;
    if (!grades.length) return <div className="est-note">No price history yet for this card.</div>;

    const chainNow = chainForecasts(forecasts, grade);
    const hasForecast = chainNow.length > 0;
    const earlyOnly = hasForecast && chainNow.every(f => f.horizon === 'launch1m');
    const pastPicks = pickPastForecasts(pastData?.forecasts ?? [], grade, pastView,
                                        range === '1m' ? 7 : 28);
    const hasPast = (pastData?.forecasts ?? []).some(f => f.target === grade);

    // Clickable legend: one key per drawn series; clicking toggles that line.
    // Split into rows: history/forecast, then the past-forecast horizons.
    const mainKeys = [
        { id: 'history', label: 'History', color: 'var(--chart-history)' },
        ...(hasForecast ? [{ id: 'forecast', label: earlyOnly ? 'Early estimate' : 'Forecast', color: 'var(--chart-forecast)' }] : []),
    ];
    // One key per horizon that has any plotted dot (not one per dot).
    const pastKeys = PAST_HORIZONS.filter(h => pastPicks.some(p => p.horizon === h)).map(h => ({
        id: h,
        label: HORIZON_LABEL[h] ?? h,
        color: `var(--chart-past-${h})`,
    }));

    const renderKey = (k: { id: string; label: string; color: string }) => (
        <button
            key={k.id}
            className={`chart-legend__key${hidden.has(k.id) ? ' chart-legend__key--off' : ''}`}
            onClick={() => toggleKey(k.id)}
            onMouseEnter={() => highlightKey(k.id)}
            onMouseLeave={() => highlightKey(null)}
            title={hidden.has(k.id) ? 'Show this line' : 'Hide this line'}
        >
            <span className="chart-legend__swatch" style={{ background: k.color }} />
            {k.label}
        </button>
    );

    return (
        <div>
            <div className="chart-tabs">
                <div className="grade-tabs">
                    {grades.map(g => (
                        <button
                            key={g}
                            className={`btn btn--outline range-tab${g === grade ? ' btn--active' : ''}`}
                            onClick={() => setGrade(g)}
                        >
                            {GRADE_TIER_LABEL[g] ?? g}
                        </button>
                    ))}
                </div>
                <div className="range-tabs" role="group" aria-label="Time range">
                    {RANGES.map(r => (
                        <button
                            key={r.key}
                            className={`btn btn--outline range-tab${r.key === range ? ' btn--active' : ''}`}
                            onClick={() => setRange(r.key)}
                        >
                            {r.label}
                        </button>
                    ))}
                </div>
            </div>
            <div ref={containerRef} style={{ width: '100%' }} />
            {showHint && (
                <div className="chart-hint mono" role="note">
                    Tap a point to read it. Hold and drag to scrub. Double-tap to reset the zoom.
                </div>
            )}
            <div className="chart-legend mono">
                {mainKeys.map(renderKey)}
            </div>
            {pastKeys.length > 0 && (
                <div className="chart-legend mono">
                    <span className="chart-legend__label">Earlier forecasts:</span>
                    {pastKeys.map(renderKey)}
                </div>
            )}
            {focusModal && <ForecastPointModal item={focusModal} onClose={() => setFocusModal(null)} />}
            {hasPast && (
                <div className="chart-legend mono">
                    <select className="chart-pastview" value={pastView}
                        aria-label="Earlier forecasts shown"
                        title="Which earlier forecasts to plot. Only ones whose date has already arrived are shown."
                        onChange={e => setPastView(e.target.value)}>
                        <option value="latest">Latest for each timeframe</option>
                        {PAST_HORIZONS
                            .filter(h => (pastData?.forecasts ?? []).some(f => f.target === grade && f.horizon === h))
                            .map(h => (
                                <option key={h} value={h}>All {HORIZON_LABEL[h] ?? h}</option>
                            ))}
                    </select>
                </div>
            )}
        </div>
    );
}


// Details for one forecast point on the chart (2026-10-28).
function ForecastPointModal({ item, onClose }: { item: FocusModal; onClose: () => void }) {
    if (item.kind === 'future') {
        const f = item.f;
        const pct = f.basePrice > 0 ? (f.forecastPrice / f.basePrice - 1) * 100 : null;
        const word = HORIZON_WORDS[f.horizon] ?? f.horizon;
        return (
            <Modal title={f.horizon === 'launch1m' ? 'Our early estimate' : `Our ${word} forecast`} onClose={onClose}>
                <dl className="chart-modal">
                    <dt>Forecast</dt><dd><strong>{money(f.forecastPrice)}</strong>{pct != null && <span className={`chart-modal__pct ${pct >= 0 ? 'up' : 'down'}`}>{signedPct(pct)}</span>}</dd>
                    <dt>For</dt><dd>{fmtLongDate(item.time)}</dd>
                    <dt>Likely range</dt><dd>{money(f.low)} to {money(f.high)}</dd>
                    <dt>Starting from</dt><dd>{money(f.basePrice)} now</dd>
                    {f.anchorPrice != null && f.basePrice > 0 && Math.abs(f.anchorPrice / f.basePrice - 1) > 0.01 && (
                        <><dt>Call made</dt><dd>{fmtLongDate(f.asOf ?? item.baseDate)} at {money(f.anchorPrice)}</dd></>
                    )}
                    {f.confidence && <><dt>Confidence</dt><dd>{CONF_LABEL[f.confidence] ?? f.confidence}</dd></>}
                </dl>
                {f.reason && (
                    <>
                        <h5 className="mono chart-modal__h">Why we think so</h5>
                        <p className="chart-modal__reason">{f.reason}</p>
                    </>
                )}
                <p className="est-note">The range is where we expect the price to land about 8 times in 10. Not financial advice.</p>
            </Modal>
        );
    }
    const p = item.p;
    const word = HORIZON_WORDS[p.horizon] ?? p.horizon;
    const made = p.issuedAt ?? p.asOf;
    const landed = p.realizedPrice != null;
    const missUsd = landed ? p.realizedPrice! - p.forecastPrice : null;
    const missPct = landed && p.forecastPrice > 0 ? (p.realizedPrice! / p.forecastPrice - 1) * 100 : null;
    const inRange = landed && p.low != null && p.high != null
        ? p.realizedPrice! >= p.low && p.realizedPrice! <= p.high : null;
    return (
        <Modal title={`Our ${word} forecast from ${made ? fmtLongDate(made) : 'earlier'}`} onClose={onClose}>
            <dl className="chart-modal">
                <dt>We said</dt><dd><strong>{money(p.forecastPrice)}</strong> for {fmtLongDate(p.targetDate)}</dd>
                {p.low != null && p.high != null && <><dt>Likely range</dt><dd>{money(p.low)} to {money(p.high)}</dd></>}
                {p.basePrice != null && <><dt>Starting from</dt><dd>{money(p.basePrice)}</dd></>}
                <dt>What happened</dt>
                <dd>
                    {landed
                        ? <><strong>{money(p.realizedPrice!)}</strong> on that day
                            {missUsd != null && missPct != null && (
                                <span className={`chart-modal__pct ${Math.abs(missPct) <= 10 ? 'up' : 'down'}`}>
                                    {missUsd >= 0 ? 'above' : 'below'} our call by {money(Math.abs(missUsd))} ({signedPct(missPct)})
                                </span>
                            )}
                        </>
                        : p.targetDate <= new Date().toISOString().slice(0, 10)
                            ? <>We don't have a market price for {fmtLongDate(p.targetDate)} yet, so this one is still unchecked.</>
                            : <>Not yet. It lands {fmtLongDate(p.targetDate)}.</>}
                </dd>
                {inRange != null && <><dt>Inside the range?</dt><dd>{inRange ? 'Yes' : 'No'}</dd></>}
            </dl>
            <p className="est-note">Every forecast is saved the day we make it and checked against the real price when its date comes. The misses count too.</p>
        </Modal>
    );
}
