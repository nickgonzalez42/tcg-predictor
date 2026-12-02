import type { GradedPrices } from '../app/models/card';

export type PriceRow = { label: string; value: number; asOf?: string };

// The "All prices" rows of a card page, each with the day ITS OWN price was
// last read, whether or not the price moved (the user, 2026-12-01: "I want
// them to say when their price was last crawled, regardless of if it was the
// same"). One date for the whole panel was wrong: two reads feed it.
//   - Ungraded is the Near Mint market price in the page's head, read from
//     TCGplayer every day (`priceAsOf`).
//   - The graded prices all come from ONE read of the card's PriceCharting
//     page, made on rotation (`graded.updatedAt`), so they share its day.
// A card with no Near Mint price falls back to that page's own ungraded
// price, which then carries the page's day too.
export function priceRows(price: number | null | undefined, priceAsOf: string | undefined,
                          graded: GradedPrices | null | undefined): PriceRow[] {
    if (!graded) return [];
    const pageRead = graded.updatedAt;
    const rows: { label: string; value?: number | null; asOf?: string }[] = [
        price != null
            ? { label: 'Ungraded', value: price, asOf: priceAsOf }
            : { label: 'Ungraded', value: graded.ungraded, asOf: pageRead },
        { label: 'Grade 7', value: graded.grade7, asOf: pageRead },
        { label: 'Grade 8', value: graded.grade8, asOf: pageRead },
        { label: 'Grade 9', value: graded.grade9, asOf: pageRead },
        { label: 'Grade 9.5', value: graded.grade95, asOf: pageRead },
        { label: 'PSA 10', value: graded.psa10, asOf: pageRead },
    ];
    return rows.filter((r): r is PriceRow => r.value != null);
}
