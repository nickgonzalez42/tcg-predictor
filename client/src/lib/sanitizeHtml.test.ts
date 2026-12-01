import { describe, expect, it } from 'vitest'
import { sanitizeHtml, sanitizeReportHtml, sanitizeReportSections } from './sanitizeHtml'

describe('sanitizeHtml (card text)', () => {
    it('keeps light formatting and drops every attribute', () => {
        expect(sanitizeHtml('<em onclick="x()">Flip</em> a coin.<br>Then <strong class="a">draw</strong>.'))
            .toBe('<em>Flip</em> a coin.<br>Then <strong>draw</strong>.')
    })

    it('drops scripts and styles with their contents, and unwraps unknown tags', () => {
        expect(sanitizeHtml('a<script>alert(1)</script>b<style>p{}</style><iframe src="x">c</iframe><div>d</div>'))
            .not.toMatch(/script|alert|style|iframe|<div/)
        expect(sanitizeHtml('<div>d</div>')).toBe('d')
    })

    it('escapes text, so markup written as text stays text', () => {
        expect(sanitizeHtml('5 &lt; 6 &amp; "quoted"')).toBe('5 &lt; 6 &amp; &quot;quoted&quot;')
    })

    it('does not keep report-only tags', () => {
        expect(sanitizeHtml('<a href="/catalog">x</a><svg><rect width="1"/></svg>')).toBe('x')
    })
})

describe('sanitizeReportHtml (our own report and article bodies)', () => {
    it('keeps site-relative links and drops every other href', () => {
        expect(sanitizeReportHtml('<a href="/catalog/pokemon/1">ok</a>')).toBe('<a href="/catalog/pokemon/1">ok</a>')
        expect(sanitizeReportHtml('<a href="https://evil.example/">x</a>')).toBe('<a>x</a>')
        expect(sanitizeReportHtml('<a href="//evil.example/">x</a>')).toBe('<a>x</a>')
        expect(sanitizeReportHtml('<a href="javascript:alert(1)">x</a>')).toBe('<a>x</a>')
    })

    it('lets images come from the card CDN only', () => {
        const ok = sanitizeReportHtml('<img src="https://d18pzythfo0bgy.cloudfront.net/pokemon/84186.jpg" alt="Charizard">')
        expect(ok).toContain('src="https://d18pzythfo0bgy.cloudfront.net/pokemon/84186.jpg"')
        expect(sanitizeReportHtml('<img src="https://evil.example/a.jpg">')).toBe('<img>')
        expect(sanitizeReportHtml('<img src="https://d18pzythfo0bgy.cloudfront.net/../x.jpg">')).toBe('<img>')
    })

    it('keeps only report-* classes', () => {
        expect(sanitizeReportHtml('<p class="report-lede">a</p>')).toBe('<p class="report-lede">a</p>')
        expect(sanitizeReportHtml('<p class="report-chart report-chart--wide">a</p>'))
            .toBe('<p class="report-chart report-chart--wide">a</p>')
        expect(sanitizeReportHtml('<p class="navbar">a</p>')).toBe('<p>a</p>')
    })

    // 2026-12-01: the quoted font names made the whole attribute fail the
    // value pattern, the headline fell back to the page font and ran across
    // the card art in the Reports and Articles lists.
    it("keeps the hero headline's quoted font-family and its measured width", () => {
        const out = sanitizeReportHtml(
            `<svg viewBox="0 0 1200 630"><text x="64" y="166" font-size="66" textLength="512.4" ` +
            `lengthAdjust="spacingAndGlyphs" font-family="'Big Shoulders Display', Impact, 'Arial Narrow', sans-serif">HEAD</text></svg>`)
        expect(out).toContain(`font-family="'Big Shoulders Display', Impact, 'Arial Narrow', sans-serif"`)
        expect(out).toContain('textLength="512.4"')
        expect(out).toContain('lengthAdjust="spacingAndGlyphs"')
        expect(out).toContain('viewBox="0 0 1200 630"')
    })

    it('drops svg attributes that carry a url, a script or anything unlisted', () => {
        const out = sanitizeReportHtml(
            '<svg><rect fill="url(#x)" width="10" onload="x()" style="color:red"/>' +
            `<text font-family="x;background:url(//evil)">t</text></svg>`)
        expect(out).not.toMatch(/url|onload|style|evil/)
        expect(out).toContain('width="10"')
    })

    it('keeps a clip path only in the pipeline’s own id pattern', () => {
        const ok = sanitizeReportHtml(
            '<svg><clipPath id="hc-0a1b2c3d-1"><rect width="1" height="1"/></clipPath>' +
            '<image href="https://d18pzythfo0bgy.cloudfront.net/magic/5.jpg" clip-path="url(#hc-0a1b2c3d-1)"/></svg>')
        expect(ok).toContain('id="hc-0a1b2c3d-1"')
        expect(ok).toContain('clip-path="url(#hc-0a1b2c3d-1)"')
        expect(sanitizeReportHtml('<svg><clipPath id="evil"></clipPath></svg>')).not.toContain('id=')
    })

    // 2026-12-01: each chart's phone-size drawing is stored in a template.
    it("turns a chart's phone drawing from a template into a div", () => {
        const out = sanitizeReportHtml(
            `<svg class='report-chart report-chart--wide' viewBox='0 0 860 300'><text x='1' y='2'>wide</text></svg>` +
            `<template class='report-narrow'><svg class='report-chart' viewBox='0 0 360 300'><text x='1' y='2' font-size='11'>narrow</text></svg></template>`)
        expect(out).toContain('<div class="report-narrow"><svg class="report-chart"')
        expect(out).toContain('narrow</text>')
        expect(out).toContain('class="report-chart report-chart--wide"')
    })

    it('returns nothing for any other template', () => {
        expect(sanitizeReportHtml('<template class="x"><p>hidden</p></template>')).toBe('')
        expect(sanitizeReportHtml('<template><script>alert(1)</script></template>')).toBe('')
    })
})

describe('sanitizeReportSections', () => {
    it('cuts the body before its first top-level h2', () => {
        const [opening, rest] = sanitizeReportSections('<p>lede</p><h2>One</h2><p>a</p><h2>Two</h2>')
        expect(opening).toBe('<p>lede</p>')
        expect(rest).toBe('<h2>One</h2><p>a</p><h2>Two</h2>')
    })

    it('treats a body without a heading as all opening', () => {
        expect(sanitizeReportSections('<p>only</p>')).toEqual(['<p>only</p>', ''])
    })
})
