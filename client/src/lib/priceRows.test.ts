import { describe, expect, it } from 'vitest';
import { priceRows } from './priceRows';

describe('priceRows', () => {
    // The card the user sent on 2026-12-01: Near Mint read from TCGplayer that
    // day, its PriceCharting page last read on 11-27.
    const graded = {
        ungraded: 300.13, grade7: 140.5, grade8: 286.98, grade9: 316,
        grade95: 348, psa10: 375, updatedAt: '2026-11-27',
    };

    it('dates every row by the read of its own price, not one date for the panel', () => {
        const rows = priceRows(117.09, '2026-12-01', graded);
        expect(rows.map(r => [r.label, r.value, r.asOf])).toEqual([
            ['Ungraded', 117.09, '2026-12-01'],
            ['Grade 7', 140.5, '2026-11-27'],
            ['Grade 8', 286.98, '2026-11-27'],
            ['Grade 9', 316, '2026-11-27'],
            ['Grade 9.5', 348, '2026-11-27'],
            ['PSA 10', 375, '2026-11-27'],
        ]);
    });

    it('gives the page ungraded price the page date when there is no Near Mint price', () => {
        const rows = priceRows(null, undefined, graded);
        expect(rows[0]).toEqual({ label: 'Ungraded', value: 300.13, asOf: '2026-11-27' });
    });

    it('never borrows the page date for a Near Mint price with no date of its own', () => {
        expect(priceRows(117.09, undefined, graded)[0].asOf).toBeUndefined();
    });

    it('leaves out the prices the card does not have', () => {
        const rows = priceRows(4.2, '2026-12-01', { psa10: 60, updatedAt: '2026-11-03' });
        expect(rows.map(r => r.label)).toEqual(['Ungraded', 'PSA 10']);
        expect(priceRows(null, undefined, { updatedAt: '2026-11-03' })).toEqual([]);
        expect(priceRows(4.2, '2026-12-01', undefined)).toEqual([]);
    });
});
