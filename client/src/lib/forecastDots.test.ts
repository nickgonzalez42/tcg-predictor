import { describe, expect, it } from 'vitest';
import { hasPriceToMeet } from './forecastDots';

describe('hasPriceToMeet', () => {
    // The card the user sent: PSA 10 last priced 11-27, looked at on 12-01.
    const last = '2026-11-27';
    const today = '2026-12-01';

    it('keeps a forecast that landed on or before the last real price', () => {
        expect(hasPriceToMeet('2026-11-01', last, today)).toBe(true);
        expect(hasPriceToMeet('2026-11-27', last, today)).toBe(true);
    });

    it('leaves out a forecast whose day has come but has no price yet', () => {
        expect(hasPriceToMeet('2026-11-28', last, today)).toBe(false);
        expect(hasPriceToMeet('2026-12-01', last, today)).toBe(false);   // "lands on today"
    });

    it('keeps a forecast whose day is still ahead', () => {
        expect(hasPriceToMeet('2026-12-02', last, today)).toBe(true);
        expect(hasPriceToMeet('2027-05-01', last, today)).toBe(true);
    });

    it('keeps everything due once the series is priced through today', () => {
        expect(hasPriceToMeet('2026-12-01', '2026-12-01', today)).toBe(true);
    });
});
