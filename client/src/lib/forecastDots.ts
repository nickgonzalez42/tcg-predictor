// An earlier forecast is drawn so it can be compared with what the price did.
// One whose day has come, but falls after the last real price on the chart,
// has nothing to stand next to yet: on a tier priced once a month it sat alone
// to the right of the line, "landing" on a day with no price (2026-12-01).
// It is left out until a price at or after its day exists. A forecast whose
// day is still ahead stays; the chart draws it as one that has not landed.
// All three are YYYY-MM-DD, so plain string order is date order.
export function hasPriceToMeet(targetDate: string, lastPriceDate: string, today: string): boolean {
    return targetDate <= lastPriceDate || targetDate > today;
}
