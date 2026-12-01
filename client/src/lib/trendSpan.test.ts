import { describe, expect, it } from 'vitest'
import { pastSpan, pastSpanTitle } from './trendSpan'

describe('pastSpan', () => {
    it('names the window when the card is older than it', () => {
        expect(pastSpan({ trendPeriod: '6m' })).toBe('6M')
        expect(pastSpan({ trendPeriod: '1y', trendDays: null })).toBe('1Y')
        expect(pastSpan({})).toBe('1M')
        expect(pastSpan({}, '1y')).toBe('1Y')
    })

    it('names the real span for a card newer than the window', () => {
        expect(pastSpan({ trendPeriod: '6m', trendDays: 1 })).toBe('1D')
        expect(pastSpan({ trendPeriod: '6m', trendDays: 0 })).toBe('1D')
        expect(pastSpan({ trendPeriod: '6m', trendDays: 13 })).toBe('13D')
        expect(pastSpan({ trendPeriod: '6m', trendDays: 21 })).toBe('3W')
        expect(pastSpan({ trendPeriod: '6m', trendDays: 62 })).toBe('9W')
        expect(pastSpan({ trendPeriod: '1y', trendDays: 122 })).toBe('4M')
    })
})

describe('pastSpanTitle', () => {
    it('stays the window for an older card', () => {
        expect(pastSpanTitle({ trendPeriod: '6m' })).toBe('6M')
    })

    it('spells the span out and says why for a newer card', () => {
        expect(pastSpanTitle({ trendPeriod: '6m', trendDays: 21 }))
            .toBe('3 weeks (this card is newer than the 6M window; its launch weeks are left out)')
        expect(pastSpanTitle({ trendPeriod: '1m', trendDays: 1 })).toMatch(/^1 day \(/)
        expect(pastSpanTitle({ trendPeriod: '1y', trendDays: 30.44 * 1 + 40 })).toMatch(/^2 months \(/)
    })
})
