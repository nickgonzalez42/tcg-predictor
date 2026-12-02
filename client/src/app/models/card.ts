export type Card = {
    id: number
    name: string
    game: string
    setName?: string
    setPage?: string      // the set's price guide, a static page outside the app
    rarity?: string
    cardNumber?: string
    cardType?: string
    description?: string
    price?: number
    pictureUrl?: string
    attributes: Record<string, string>
    gradedPrices?: GradedPrices
    printings?: string[]        // variant names, base first (absent = single printing)
    basePrinting?: string
    showcase?: 'featured' | 'expected'   // home-page picks: a past move the market made, or a forecast
    selectedPrinting?: string   // movers rows: this row IS that printing
    ownedCopies?: OwnedCopy[]   // present only in the Owned list; the copies at ownedGrade
    ownedGrade?: string         // Owned list: the condition this tile represents ('' -> undefined)
    ownedQuantity?: number      // Owned list: number of copies at that condition
    expectedChange?: number     // set only when sorting by forecast: the sorted metric's value
    expectedUnit?: 'percent' | 'usd'
    expectedHorizon?: string    //// '1m' | '6m' | '12m' ('1w' legacy)| '12m'
    expectedFrom?: number       // the shown price
    expectedTo?: number         // the model's call applied to the shown price
    // Market context for tiles / screener rows, computed for the shown condition
    // tier over the requested trend window (1w|1m|6m|1y).
    priceAsOf?: string          // date of the shown price's latest history point
    priceMovedAt?: string       // date the base NM price last CHANGED (liquidity caveat)
    sparkline?: number[]        // prices inside the trend window, oldest first
    historyMonths?: number      // months of history, full series (confidence proxy)
    trendPct?: number           // % change across the window
    trendPeriod?: string        // normalized window this was computed for
    trendDays?: number | null   // days the change really covers, when the card is newer than the window
    fcst6Pct?: number           // 6m forecast % change
    fcst12Pct?: number          // 12m forecast % change
    fcst12To?: number           // 12m forecast price
    fcstTo?: number             // forecast price matched to the trend window
    fcstHorizon?: string        // '1m' | '6m' | '12m' ('1w' legacy)
    fcstConfidence?: string     // model-reported: high | med | low
    // Wishlist rows only.
    watchedAtPrice?: number     // price when the card was wishlisted
    watchedSince?: string       // when the card was wishlisted
    // Pre-release (2026-10-10): no market price yet; a trait-only launch-price
    // estimate stands in. `price` stays undefined so nothing reads it as market.
    isPrerelease?: boolean
    predictedPrice?: number     // expected price over the first ~2 months of trading
    predictedLow?: number       // 80% range from held-out past launches
    predictedHigh?: number
    predictedConfidence?: string // low | med
    predictedReason?: string    // plain-English basis + the method's typical miss
    predictedAsOf?: string
    predictedMissPct?: number   // typical miss on the game's held-out sets (%)
    releaseDate?: string        // ISO date the set releases / released
}

// One owned physical copy of a card (grade/purchase detail all optional).
export type OwnedCopy = {
    id: number
    grade?: string
    purchasePrice: number    // never null: 0 = no data at the acquired date
    acquiredAt: string       // never null: defaults to addedAt
    autoPrice: boolean       // price tracks the acquired date's market price
    note?: string
    addedAt: string
    source: 'pack' | 'paid'  // opened in a pack (default) vs bought individually
    printing?: string        // '' = base printing
    listedAt?: string        // listed for sale since (absent = not listed)
}

export type Forecast = {
    target: string
    horizon: string
    asOf?: string
    basePrice: number      // what the card costs now; forecastPrice/low/high apply the model's call to it
    anchorPrice?: number   // what the card cost when the model made the call (2026-11-06)
    forecastPrice: number
    low: number
    high: number
    ret: number
    reason?: string
    confidence?: string  // model-reported: high | med | low
    months?: number
}

// An archived forecast whose horizon has elapsed — "what the model said back
// then", plotted on the chart at its target date for accuracy review.
export type PastForecast = {
    target: string
    horizon: string       // 1w | 1m | 6m | 12m
    targetDate: string    // yyyy-MM-dd the forecast was aiming at
    forecastPrice: number
    low?: number
    high?: number
    basePrice?: number
    asOf?: string
    issuedAt?: string     // yyyy-MM-dd the model actually generated it (scored_at)
    scoredAt?: string     // when it was issued
    realizedPrice?: number
}

// Weekly TCGplayer sales for the printing the page is on (2026-11-09): Near
// Mint copies and the orders they came from, with every condition summed
// alongside. The newest week is the one still in progress when the crawl
// last looked (asOf); the crawl revisits each card about every four weeks.
export type SalesWeek = {
    weekStart: string          // the bucket's first day
    sold: number               // Near Mint copies sold that week
    orders: number
    low?: number
    high?: number
    market?: number            // TCGplayer market price at the time
    soldAllConditions: number
}

export type CardSales = {
    game: string
    productId: number
    variant?: string           // the TCGplayer printing the figures are for
    condition: string
    asOf?: string              // YYYY-MM-DD the crawl last fetched this card
    weeks: SalesWeek[]         // oldest first
}

export type GradedPrices = {
    ungraded?: number
    grade7?: number
    grade8?: number
    grade9?: number
    grade95?: number
    psa10?: number
    bgs10?: number
    cgc10?: number
    sgc10?: number
    salesVolume?: number
    updatedAt?: string   // the day the card's PriceCharting page was last read (one read gives every graded price)
}
