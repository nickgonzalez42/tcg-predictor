// The stretch of time a tile's past-change figure covers, as its short label:
// the window itself ("6M") for a card older than the window, and the real span
// ("5W", "9D", "3M") for a newer one. The API sends trendDays only in that
// second case (2026-12-01): a five-week-old card under "PAST 6M" claimed a
// history it does not have.
type Trended = { trendPeriod?: string; trendDays?: number | null };

export function pastSpan(card: Trended, fallback = '1m'): string {
    const d = card.trendDays;
    if (d == null) return (card.trendPeriod ?? fallback).toUpperCase();
    if (d < 14) return `${Math.max(d, 1)}D`;
    if (d < 63) return `${Math.round(d / 7)}W`;
    return `${Math.round(d / 30.44)}M`;
}

// The same span in words, for tooltips: "6M" stays as it is, a young card
// reads "5 weeks (this card is newer than the 6M window; its launch weeks are
// left out)".
export function pastSpanTitle(card: Trended, fallback = '1m'): string {
    const window = (card.trendPeriod ?? fallback).toUpperCase();
    const d = card.trendDays;
    if (d == null) return window;
    const plural = (n: number, unit: string) => `${n} ${unit}${n === 1 ? '' : 's'}`;
    const words = d < 14 ? plural(Math.max(d, 1), 'day')
        : d < 63 ? plural(Math.round(d / 7), 'week')
        : plural(Math.round(d / 30.44), 'month');
    return `${words} (this card is newer than the ${window} window; its launch weeks are left out)`;
}
