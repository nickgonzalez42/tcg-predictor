using API.Data;
using API.DTOS;
using API.Entities;
using API.RequestHelpers;
using Microsoft.Data.Sqlite;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Caching.Memory;
using System.Globalization;

namespace API.Services;

// A card's expected move for one (forecast target, horizon): the % and $
// change plus the from (current) and to (forecast) prices.
public readonly record struct ForecastChange(double Pct, double Usd, double From, double To);

// A card's actual price movement over one trend window. No value floor: the
// catalog's default $10 minimum-price filter is what keeps penny-card noise
// out of the default view, so the ranking itself stays honest.
public readonly record struct HistoryChange(double Pct, double Usd);

// Market context for card DTOs. Cards live in per-game DBs, price history in
// pricecharting.db, and model forecasts in predictions.db — this service owns
// every lookup that joins them and the decoration the tiles/screener rows use.
public class CardMarketData(PredictionsContext predictions, PriceChartingContext priceCharting,
                            IMemoryCache cache)
{
    // One row per trend window: when the window starts, and which trained
    // forecast horizon a tile's headline forecast should use. History points
    // are monthly, so short windows read as "the last known price N ago".
    private static readonly Dictionary<string, (Func<DateTime> Start, string FcstHorizon)> TrendWindows = new()
    {
        // 1w forecasts retired 2026-08-14 (were the 1m pro-rated to 7 days);
        // the 1W trend window keeps its 7-day price change but headlines the
        // 1m forecast — the shortest trained horizon.
        ["1w"] = (() => DateTime.UtcNow.AddDays(-7), "1m"),
        ["1m"] = (() => DateTime.UtcNow.AddMonths(-1), "1m"),
        ["6m"] = (() => DateTime.UtcNow.AddMonths(-6), "6m"),
        ["1y"] = (() => DateTime.UtcNow.AddYears(-1), "12m"),
    };

    // Public: the movers cache keys on the same normalization, so unknown
    // trend values collapse onto their effective entry.
    public static string NormalizeTrend(string? trend) =>
        trend != null && TrendWindows.ContainsKey(trend.ToLowerInvariant()) ? trend.ToLowerInvariant() : "1m";

    // The trained forecast horizon a trend window displays — the same mapping
    // the tiles use, so filters keyed on "the shown forecast" agree with it.
    public static string ForecastHorizon(string? trend) =>
        TrendWindows[NormalizeTrend(trend)].FcstHorizon;

    // Products whose forecast at (target, horizon) carries one of the given
    // confidence levels — the id-set behind the catalog's confidence filter.
    public async Task<HashSet<int>> ConfidenceIds(
        string game, string target, string horizon, string[] levels)
    {
        var ids = await predictions.Forecasts
            .Where(f => f.Game == game && f.Target == target && f.Horizon == horizon
                        && f.Confidence != null && levels.Contains(f.Confidence))
            .Select(f => f.ProductId)
            .ToListAsync();
        return ids.ToHashSet();
    }

    // ----- Pre-release estimates (2026-10-10) -----
    // Trait-only launch-price estimates for cards with no market price yet
    // (pipeline/forecast_prerelease.py). The table arrives with the first
    // model run that includes that step; against an older predictions.db the
    // query throws "no such table" and we serve none rather than fail a page.
    public async Task<Dictionary<int, PrereleaseEstimate>> PrereleaseEstimates(
        string game, List<int>? ids = null)
    {
        if (ids is { Count: 0 }) return [];
        try
        {
            var q = predictions.Prerelease.Where(e => e.Game == game);
            if (ids != null && ids.Count <= IdBatch) q = q.Where(e => ids.Contains(e.ProductId));
            var rows = await q.ToListAsync();
            if (ids != null && ids.Count > IdBatch)
            {
                var wanted = ids.ToHashSet();
                rows = rows.Where(r => wanted.Contains(r.ProductId)).ToList();
            }
            return rows.ToDictionary(r => r.ProductId);
        }
        catch (Microsoft.Data.Sqlite.SqliteException)
        {
            return [];   // predictions.db predates the prerelease_estimates table
        }
    }

    // Decorate UNPRICED cards with their estimate. Priced cards are left alone:
    // the estimate only ever shows where there is no market price, so nothing
    // downstream can mistake it for one.
    public async Task ApplyPrerelease(List<CardDto> cards, string game)
    {
        var unpriced = cards.Where(c => c.Price == null).Select(c => c.Id).ToList();
        if (unpriced.Count == 0) return;
        ApplyPrerelease(cards, await PrereleaseEstimates(game, unpriced));
    }

    public static void ApplyPrerelease(List<CardDto> cards, Dictionary<int, PrereleaseEstimate> estimates)
    {
        foreach (var card in cards)
        {
            if (card.Price != null || !estimates.TryGetValue(card.Id, out var e)) continue;
            card.IsPrerelease = true;
            card.PredictedPrice = e.Predicted;
            card.PredictedLow = e.Low;
            card.PredictedHigh = e.High;
            card.PredictedConfidence = e.Confidence;
            card.PredictedReason = e.Reason;
            card.PredictedAsOf = e.AsOf;
            card.PredictedMissPct = e.ValMissPct;
            card.ReleaseDate = e.ReleaseDate;
        }
    }

    private static string WindowStart(string window) =>
        TrendWindows[window].Start().ToString("yyyy-MM-dd");

    // The first day a card's past change is measured from when the window
    // reaches back past it: the end of its launch weeks, by the nightly
    // table's rule (build_card_trends.launch_end_of: a week after the release
    // date where the catalog has one, else two weeks after the first price),
    // or the first stored price when collection began after that.
    private static string MeasuredFrom(string firstDate, string? released)
    {
        const string F = "yyyy-MM-dd";
        var first = firstDate.Length >= 10 ? firstDate[..10] : firstDate;
        string? launchEnd = null;
        if (released is { Length: >= 10 } && DateTime.TryParseExact(released[..10], F,
                CultureInfo.InvariantCulture, DateTimeStyles.None, out var rel))
            launchEnd = rel.AddDays(ReleaseSettleDays).ToString(F);
        else if (DateTime.TryParseExact(first, F, CultureInfo.InvariantCulture,
                     DateTimeStyles.None, out var f0))
            launchEnd = f0.AddDays(LaunchSkipDays).ToString(F);
        return launchEnd != null && string.CompareOrdinal(launchEnd, first) > 0 ? launchEnd : first;
    }

    // Id-keyed queries run in batches: the catalog's unfiltered paths pass a
    // whole game's ids (magic is 113k+), and composing those into one IN-list
    // blows SQLite's 32,766-parameter limit. Batches partition the ids, so
    // per-product grouping within one batch still sees complete series.
    private const int IdBatch = 8000;

    private static IEnumerable<List<int>> Batches(List<int> ids)
    {
        for (var i = 0; i < ids.Count; i += IdBatch)
            yield return ids.GetRange(i, Math.Min(IdBatch, ids.Count - i));
    }

    // Latest (most recent date) price per product at one condition tier.
    public async Task<Dictionary<int, double>> LatestTierPrices(string game, string? grade, List<int> ids)
    {
        if (ids.Count == 0) return [];
        var tier = GradeTiers.PriceTier(grade);

        // A whole game's ids (the catalog sorted or ranged on a graded tier):
        // the day's trend table already holds every series' newest price, in
        // memory after its first read (2026-12-01). The loop below reads each
        // card's entire history to find one row, which for Pokémon's PSA 10
        // tier is a few million rows off the disk: 11 s on the server.
        if (ids.Count > IdBatch)
        {
            var trends = await TierTrends(game, tier);
            if (trends.Count > 0 && trends.Values.Any(r => r.Latest != null))
            {
                var fromTable = new Dictionary<int, double>(Math.Min(ids.Count, trends.Count));
                foreach (var id in ids)
                    if (trends.TryGetValue(id, out var row) && row.Latest is { } p) fromTable[id] = p;
                return fromTable;
            }
        }

        var latest = new Dictionary<int, double>();
        foreach (var batch in Batches(ids))
        {
            var rows = await priceCharting.History
                .Where(h => h.Game == game && h.Grade == tier && batch.Contains(h.ProductId))
                .Select(h => new { h.ProductId, h.Date, h.Price })
                .ToListAsync();
            foreach (var g in rows.GroupBy(r => r.ProductId))
                latest[g.Key] = g.OrderByDescending(r => r.Date).First().Price;
        }
        return latest;
    }

    // Products with a current price at the tier, from the snapshot table (one
    // row per card, so this is a single cheap scan).
    public async Task<HashSet<int>> TierPricedIds(string game, string tier)
    {
        var q = priceCharting.GradedPrices.Where(x => x.Game == game);
        q = tier switch
        {
            "grade7" => q.Where(x => x.Grade7 != null),
            "grade8" => q.Where(x => x.Grade8 != null),
            "grade9" => q.Where(x => x.Grade9 != null),
            "grade95" => q.Where(x => x.Grade95 != null),
            "psa10" => q.Where(x => x.Psa10 != null),
            "bgs10" => q.Where(x => x.Bgs10 != null),
            "cgc10" => q.Where(x => x.Cgc10 != null),
            "sgc10" => q.Where(x => x.Sgc10 != null),
            _ => q.Where(x => x.Ungraded != null),
        };
        return (await q.Select(x => x.ProductId).ToListAsync()).ToHashSet();
    }

    // Actual price movement per product over one trend window, on the tier's
    // history, from the nightly card_trends table (anchor rule in
    // build_card_trends.window_change). The tiles show the same numbers
    // (ApplyMarket), so orderings agree with displays.
    public async Task<Dictionary<int, HistoryChange>> HistoryChanges(
        string game, string tier, List<int> ids, string window)
    {
        if (ids.Count == 0) return [];
        var all = await TierTrends(game, tier);
        var want = ids.ToHashSet();
        var changes = new Dictionary<int, HistoryChange>(Math.Min(want.Count, all.Count));
        foreach (var (pid, row) in all)
        {
            if (!want.Contains(pid)) continue;
            if (row.For(window) is { } c) changes[pid] = c;
        }
        return changes;
    }

    // A card's change over each window; null where the series had no usable
    // anchor price. Mirrors one card_trends row.
    private sealed record TrendRow(
        double? Pct1w, double? Usd1w, double? Pct1m, double? Usd1m,
        double? Pct6m, double? Usd6m, double? Pct1y, double? Usd1y,
        double? Latest = null)   // the series' newest price
    {
        public HistoryChange? For(string window) => window switch
        {
            "1w" => Pct1w is { } p ? new HistoryChange(p, Usd1w ?? 0) : null,
            "1m" => Pct1m is { } p ? new HistoryChange(p, Usd1m ?? 0) : null,
            "6m" => Pct6m is { } p ? new HistoryChange(p, Usd6m ?? 0) : null,
            "1y" => Pct1y is { } p ? new HistoryChange(p, Usd1y ?? 0) : null,
            _ => null,
        };
    }

    // Every card's past change for one game + tier, all four windows at once.
    // Source of truth is the nightly card_trends table (build_card_trends.py);
    // until the first nightly after a deploy ships it — or if a night's build
    // fails — the same numbers are derived here from the price history, once
    // per process (the nightly push restarts the API). Either way the result
    // is held in memory for the day: a catalog sort used to re-read a whole
    // game's history on every request (28 s for Magic, 2026-10-26 load test).
    private async Task<Dictionary<int, TrendRow>> TierTrends(string game, string tier)
    {
        var key = $"trends:{game}:{tier}";
        if (cache.TryGetValue(key, out Dictionary<int, TrendRow>? hit) && hit != null) return hit;

        Dictionary<int, TrendRow> map;
        try
        {
            map = await predictions.CardTrends
                .Where(t => t.Game == game && t.Grade == tier)
                .Select(t => new { t.ProductId, Row = new TrendRow(
                    t.Pct1w, t.Usd1w, t.Pct1m, t.Usd1m, t.Pct6m, t.Usd6m, t.Pct1y, t.Usd1y,
                    t.LatestPrice) })
                .ToDictionaryAsync(x => x.ProductId, x => x.Row);
        }
        catch (SqliteException) { map = []; }     // predictions.db predates the table
        if (map.Count == 0) map = await ComputeTierTrends(game, tier);

        cache.Set(key, map, new MemoryCacheEntryOptions
        {
            AbsoluteExpirationRelativeToNow = TimeSpan.FromHours(24),
            Priority = CacheItemPriority.NeverRemove,
        });
        return map;
    }

    // Fallback: one ordered pass over the tier's base-printing history,
    // streamed so a 3M-row game never sits in memory, with the nightly
    // table's anchor rule per window (WindowChange).
    private async Task<Dictionary<int, TrendRow>> ComputeTierTrends(string game, string tier)
    {
        var cut = new Dictionary<string, string>();
        foreach (var w in new[] { "1w", "1m", "6m", "1y" }) cut[w] = WindowStart(w);
        var today = DateTime.UtcNow.Date;
        var map = new Dictionary<int, TrendRow>();

        int? curPid = null;
        var pts = new List<TrendPoint>();
        void Flush()
        {
            if (curPid == null || pts.Count == 0) return;
            var c1w = WindowChange(pts, cut["1w"], today);
            var c1m = WindowChange(pts, cut["1m"], today);
            var c6m = WindowChange(pts, cut["6m"], today);
            var c1y = WindowChange(pts, cut["1y"], today);
            map[curPid.Value] = new TrendRow(c1w?.Pct, c1w?.Usd, c1m?.Pct, c1m?.Usd,
                                             c6m?.Pct, c6m?.Usd, c1y?.Pct, c1y?.Usd,
                                             pts[^1].Price);
        }

        var rows = priceCharting.History
            .Where(h => h.Game == game && h.Grade == tier)
            .OrderBy(h => h.ProductId).ThenBy(h => h.Date)
            .Select(h => new { h.ProductId, h.Date, h.Price, h.Source })
            .AsAsyncEnumerable();
        await foreach (var r in rows)
        {
            if (r.ProductId != curPid)
            {
                Flush();
                curPid = r.ProductId;
                pts = [];
            }
            pts.Add(new TrendPoint(r.Date, r.Price, r.Source ?? ""));
        }
        Flush();
        return map;
    }

    private readonly record struct TrendPoint(string Date, double Price, string Source);

    // The nightly table's rule (build_card_trends.window_change), kept in step
    // for the fallback: a card's launch weeks are skipped, a stray anchor point
    // gives way to its neighbours' median, the PriceCharting -> TCGplayer seam
    // is checked, and nothing is measured across a step that changed what the
    // series tracks. Null where the window has no trustworthy number.
    private const int LaunchSkipDays = 14;
    private const int ReleaseSettleDays = 7;   // build_card_trends.RELEASE_SETTLE_DAYS
    private const double SeamMaxStep = 2.0, StepBreak = 10.0;

    private static HistoryChange? WindowChange(List<TrendPoint> pts, string cutoff, DateTime today)
    {
        var last = pts.Count - 1;
        var latest = pts[last];
        var launchEnd = DateTime.ParseExact(pts[0].Date[..10], "yyyy-MM-dd", CultureInfo.InvariantCulture)
            .AddDays(LaunchSkipDays).ToString("yyyy-MM-dd");
        if (string.CompareOrdinal(launchEnd, latest.Date[..10]) >= 0) return null;
        var launch = string.CompareOrdinal(cutoff, launchEnd) < 0;
        var anchorAt = launch ? launchEnd : cutoff;
        var i = Math.Max(pts.FindLastIndex(p => string.CompareOrdinal(p.Date, anchorAt) <= 0), 0);
        if (string.CompareOrdinal(pts[i].Date, launchEnd) < 0)
        {
            // Only a launch-week price stands at the window's start (the stored
            // series keeps month-end points). The nightly table reads the daily
            // series here; this fallback measures from the first stored price
            // after the launch weeks.
            var j = pts.FindIndex(p => string.CompareOrdinal(p.Date, launchEnd) >= 0);
            if (j < 0 || j >= last || pts[j].Price <= 0) return null;
            return new HistoryChange((latest.Price / pts[j].Price - 1) * 100, latest.Price - pts[j].Price);
        }

        if (pts[i].Source != latest.Source)
        {
            var j = pts.FindIndex(i + 1, p => p.Source == latest.Source);
            var head = new List<double>();
            for (var k = j; k < Math.Min(j + 3, last); k++) head.Add(pts[k].Price);
            if (head.Count == 0) return null;
            head.Sort();
            var start = head.Count % 2 == 1 ? head[head.Count / 2]
                : (head[head.Count / 2 - 1] + head[head.Count / 2]) / 2;
            var prev = pts[j - 1].Price;
            var step = prev > 0 ? start / prev : double.PositiveInfinity;
            if (step > SeamMaxStep || step < 1 / SeamMaxStep)
            {
                var c = DateTime.ParseExact(cutoff, "yyyy-MM-dd", CultureInfo.InvariantCulture);
                var half = c.AddDays(Math.Floor((today - c).TotalDays / 2)).ToString("yyyy-MM-dd");
                if (string.CompareOrdinal(pts[j].Date, half) > 0 || start <= 0
                    || Broken(pts, j, start)) return null;
                return new HistoryChange((latest.Price / start - 1) * 100, latest.Price - start);
            }
        }
        var anchor = pts[i].Price;
        if (!launch && i > 0 && i < last - 1
            && pts[i - 1].Source == pts[i].Source && pts[i + 1].Source == pts[i].Source)
        {
            double x = pts[i - 1].Price, z = pts[i + 1].Price;
            anchor = Math.Max(Math.Min(x, anchor), Math.Min(Math.Max(x, anchor), z));
        }
        // The break scan starts from the anchor as read, so a stray anchor
        // point that the median replaced does not count as a step of its own.
        if (anchor <= 0 || Broken(pts, i, anchor)) return null;
        return new HistoryChange((latest.Price / anchor - 1) * 100, latest.Price - anchor);
    }

    // A step of more than StepBreak between consecutive points from i on (point
    // i read as `first`) that the series keeps; a single stray point the next
    // one undoes is not a break.
    private static bool Broken(List<TrendPoint> pts, int i, double first)
    {
        var last = pts.Count - 1;
        double P(int k) => k == i ? first : pts[k].Price;
        var k = i;
        while (k < last)
        {
            double a = P(k), b = P(k + 1);
            if (a > 0 && b > 0 && (b / a > StepBreak || b / a < 1 / StepBreak))
            {
                if (k + 1 == last) return true;
                var c = P(k + 2);
                if (c > 0 && c / a >= 1.0 / 3 && c / a <= 3) { k += 2; continue; }
                return true;
            }
            k++;
        }
        return false;
    }

    // ----- selected printing (2026-10-20) ------------------------------------
    // Every price/forecast context carries a global `Printing == ""` filter, so
    // the catalog reads BASE prices no matter what the Printing filter says —
    // selecting Lorcana's Cold Foil used to narrow the card list but leave
    // Normal prices, forecasts and sorts in place. These helpers opt into one
    // labeled series, with the same rule the card page uses: a card whose own
    // base printing IS the selection keeps the '' series, because that is where
    // its prices live (only 24 Lorcana cards carry an explicit "Normal" row;
    // the other ~2,900 keep theirs under '').

    // The single selected printing, or null when none / several are selected
    // (several stays a plain filter — there is no one series to show).
    public static string? SelectedPrinting(string? printings)
    {
        var parts = (printings ?? "").Split(
            ',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
        return parts.Length == 1 ? parts[0] : null;
    }

    private IQueryable<Forecast> Fc(string? printing) =>
        printing == null ? predictions.Forecasts : predictions.Forecasts.IgnoreQueryFilters();

    // Cards with a dated NM price for this printing (the catalog hides the rest
    // rather than showing them at a price that is not the one asked for).
    public async Task<HashSet<int>> PrintingPricedIds(string game, string printing) =>
        new((await PrintingLatest(game, printing)).Daily);   // a copy: callers add to it

    private sealed class LatestRow
    {
        public int ProductId { get; set; }
        public string D { get; set; } = "";
        public double Price { get; set; }
    }

    // One printing's newest price for every card of a game, and which cards
    // have a daily price at it at all (2026-12-01). The catalog's Printing
    // filter used to read every daily row of every card it listed to find
    // each one's newest (7.5 million rows built into objects for Magic's
    // Foil: 20 s on a laptop, and a real threat to a 1.9 GB server). SQLite
    // now picks each card's newest row itself (a bare column beside MAX()
    // comes from the row that holds the maximum), in one pass per table,
    // and the answer is kept for the day like the trend table: the price
    // tables only change with the nightly push, which restarts this process.
    // Newest of the daily row and the blended history's row, the daily one
    // on a tie: the rule LatestPrintingPrices applies to a page of cards.
    private async Task<(Dictionary<int, double> Latest, HashSet<int> Daily)> PrintingLatest(
        string game, string printing)
    {
        var key = $"printing-latest:{game}:{printing}";
        if (cache.TryGetValue(key, out (Dictionary<int, double> Latest, HashSet<int> Daily) hit)
            && hit.Latest != null) return hit;

        var daily = await priceCharting.Database.SqlQuery<LatestRow>($"""
            SELECT product_id AS "ProductId", MAX(date) AS "D", price AS "Price"
            FROM tcg_nm_history
            WHERE game = {game} AND printing = {printing}
            GROUP BY product_id
            """).ToListAsync();
        var blended = await priceCharting.Database.SqlQuery<LatestRow>($"""
            SELECT product_id AS "ProductId", MAX(date) AS "D", price AS "Price"
            FROM price_history_unified
            WHERE game = {game} AND printing = {printing} AND grade = 'ungraded'
            GROUP BY product_id
            """).ToListAsync();

        var best = new Dictionary<int, (string D, double Price)>(daily.Count);
        foreach (var r in daily) best[r.ProductId] = (r.D, r.Price);
        foreach (var r in blended)
            if (!best.TryGetValue(r.ProductId, out var cur) || string.CompareOrdinal(r.D, cur.D) > 0)
                best[r.ProductId] = (r.D, r.Price);

        var result = (Latest: best.ToDictionary(kv => kv.Key, kv => kv.Value.Price),
                      Daily: daily.Select(r => r.ProductId).ToHashSet());
        cache.Set(key, result, new MemoryCacheEntryOptions
        {
            AbsoluteExpirationRelativeToNow = TimeSpan.FromHours(24),
            Priority = CacheItemPriority.NeverRemove,
        });
        return result;
    }

    // Latest labeled price per product. Cards shown as their own base printing
    // are absent here and keep the near_mint_price column.
    // The newest of the daily row and the blended history's ungraded row
    // (2026-11-12): on the server the daily table only moves on a full push,
    // the blended one every night, so the daily rows alone served a price up
    // to a week old (a Foil at $6.00 under a headline of $5.77, and its
    // forecast drawn from the wrong price).
    public async Task<Dictionary<int, double>> LatestPrintingPrices(
        string game, string printing, List<int> ids)
    {
        if (ids.Count == 0) return [];
        // A whole game's list: the day's per-printing table (PrintingLatest).
        if (ids.Count > IdBatch)
        {
            var all = (await PrintingLatest(game, printing)).Latest;
            var fromTable = new Dictionary<int, double>(Math.Min(ids.Count, all.Count));
            foreach (var id in ids)
                if (all.TryGetValue(id, out var p)) fromTable[id] = p;
            return fromTable;
        }
        var latest = new Dictionary<int, double>();
        foreach (var batch in Batches(ids))
        {
            var rows = await priceCharting.NmDaily.IgnoreQueryFilters()
                .Where(p => p.Game == game && p.Printing == printing
                            && batch.Contains(p.ProductId))
                .Select(p => new { p.ProductId, p.Date, p.Price })
                .ToListAsync();
            rows.AddRange(await priceCharting.History.IgnoreQueryFilters()
                .Where(h => h.Game == game && h.Printing == printing && h.Grade == "ungraded"
                            && batch.Contains(h.ProductId))
                .Select(h => new { h.ProductId, h.Date, h.Price })
                .ToListAsync());
            foreach (var g in rows.GroupBy(r => r.ProductId))
                latest[g.Key] = g.OrderByDescending(r => r.Date).First().Price;
        }
        return latest;
    }

    // Swap the headline price onto the selected printing, for the page's cards.
    public async Task ApplyPrintingPrice(List<CardDto> cards, string game, string? printing)
    {
        if (printing == null || cards.Count == 0) return;
        var labeled = cards.Where(c => c.BasePrinting != printing).Select(c => c.Id).ToList();
        var prices = await LatestPrintingPrices(game, printing, labeled);
        foreach (var card in cards)
        {
            if (card.BasePrinting == printing) continue;   // '' series is already its price
            card.Price = prices.TryGetValue(card.Id, out var p) ? p : null;
            card.SelectedPrinting = printing;
        }
    }

    // Expected model change per product for one (target, horizon).
    // `printing` (2026-10-20) selects a labeled series instead of the base one;
    // ids in `baseIsSelected` are cards whose OWN base printing is the
    // selection, so their numbers live under '' — see SelectedPrinting.
    // `shownBase` (2026-10-20) is the price the catalog is DISPLAYING, which
    // differs from the forecast's own anchor for about a third of cards
    // (magic 33,429 of 109,494): the anchor is the price at model time and
    // the column updates nightly. The metric is the model's RETURN, and the
    // dollar pair applies that return to the shown price, so the rank and
    // the row always agree (2026-11-06; see Add below for what went wrong
    // when the percentage was instead the stored target over the shown price).
    public async Task<Dictionary<int, ForecastChange>> ForecastChanges(
        string game, string target, string horizon, List<int> ids,
        string? printing = null, HashSet<int>? baseIsSelected = null,
        Dictionary<int, double>? shownBase = null)
    {
        if (ids.Count == 0) return [];
        var changes = new Dictionary<int, ForecastChange>();
        // The model's call is a RETURN from the price it saw (its anchor).
        // Against the shown price, the percentage IS that return and the
        // dollar figures apply it to the shown price. Until 2026-11-06 the
        // percentage divided the stored dollar target by the shown price, so
        // a card that fell 30% in the days after its 6-month call was made
        // ranked as a +43% "rebound" toward a target set at the old price,
        // while its own page showed the model's flat call (Hibari, Treasure
        // Cup August 2025, in the One Piece slide of that week).
        void Add(int pid, double shown, double anchor, double fcst)
        {
            var ratio = anchor > 0 ? fcst / anchor : 1.0;
            var from = shown > 0 ? shown : anchor;
            changes[pid] = new ForecastChange(
                Pct: (ratio - 1) * 100, Usd: from * (ratio - 1), From: from, To: from * ratio);
        }
        // Keep only the row for the printing this card is being SHOWN as.
        // EARLY rows (2026-10-23) join the sort only for cards that have no
        // standard row at this horizon: collected apart and merged last. Until
        // 2026-11-04 they joined the 1m sort alone, so a game with no 6m/12m
        // rows at all (the four CSV-only games) came back in id order under
        // the default "6 months, % gain" sort while every tile showed its
        // EARLY call — ApplyMarket falls back to that row for ANY catalog window.
        var early = new Dictionary<int, (double S, double B, double F)>();
        void Take(int pid, string pr, string hz, double b, double f)
        {
            var want = printing == null || (baseIsSelected?.Contains(pid) ?? false) ? "" : printing;
            if (pr != want) return;
            // The shown price when the card has one; the forecast's own anchor
            // otherwise (the figures then read exactly as the model issued them).
            var shown = shownBase != null && shownBase.TryGetValue(pid, out var sp) && sp > 0
                ? sp : b;
            if (hz == "launch1m") early[pid] = (shown, b, f);
            else Add(pid, shown, b, f);
        }
        Dictionary<int, ForecastChange> Finish()
        {
            foreach (var (pid, (sh, b, f)) in early)
                if (!changes.ContainsKey(pid)) Add(pid, sh, b, f);
            return changes;
        }

        // A whole-game id list (the catalog's unfiltered forecast sorts) is
        // served faster by one scan of the (game, target, horizon) slice plus
        // a hash filter than by thousands of point lookups; page-sized lists
        // (tile decoration) keep the indexed IN path.
        if (ids.Count > IdBatch)
        {
            var idSet = ids.ToHashSet();
            var rows = await Fc(printing)
                .Where(f => f.Game == game && f.Target == target
                            && (f.Horizon == horizon || f.Horizon == "launch1m")
                            && f.BasePrice > 0)
                .Select(f => new { f.ProductId, f.Printing, f.Horizon, f.BasePrice, f.ForecastPrice })
                .ToListAsync();
            foreach (var r in rows)
                if (idSet.Contains(r.ProductId))
                    Take(r.ProductId, r.Printing, r.Horizon, r.BasePrice, r.ForecastPrice);
            return Finish();
        }

        foreach (var batch in Batches(ids))
        {
            var rows = await Fc(printing)
                .Where(f => f.Game == game && f.Target == target
                            && (f.Horizon == horizon || f.Horizon == "launch1m")
                            && f.BasePrice > 0 && batch.Contains(f.ProductId))
                .Select(f => new { f.ProductId, f.Printing, f.Horizon, f.BasePrice, f.ForecastPrice })
                .ToListAsync();
            foreach (var r in rows)
                Take(r.ProductId, r.Printing, r.Horizon, r.BasePrice, r.ForecastPrice);
        }
        return Finish();
    }

    // Fill the "expected change" screener columns from a forecast-sorted query.
    public static void ApplyExpected(CardDto card, ForecastChange change, ForecastSort sort)
    {
        card.ExpectedChange = sort.Metric == "pct" ? change.Pct : change.Usd;
        card.ExpectedUnit = sort.Metric == "pct" ? "percent" : "usd";
        card.ExpectedHorizon = sort.Horizon;
        card.ExpectedFrom = change.From;
        card.ExpectedTo = change.To;
    }

    // When a grade/condition tier is explicitly selected, override the headline
    // with that tier's latest price (same source as the forecast "Current").
    // The default Near Mint price is the near_mint_price column, set in ToDto.
    public async Task ApplyGradePrice(List<CardDto> cards, string game, string? grade)
    {
        if (string.IsNullOrEmpty(grade) || cards.Count == 0) return;

        var latest = await LatestTierPrices(game, grade, cards.Select(c => c.Id).ToList());
        foreach (var card in cards)
            card.Price = latest.TryGetValue(card.Id, out var p) ? p : null;
    }

    // ---- When a PriceCharting price was read ---------------------------------
    // `pricecharting.updated_at` only moves when a price CHANGES and a month
    // bucket is dated the 1st, so a card read every few weeks at the same
    // price looked a month stale on its own page (2026-12-01). graded_crawled
    // holds the last read of each card's page, changed or not.

    // The pipeline's dates are the Mac's local day (US Central); a read stamped
    // 00:30 UTC belongs to the evening before, not to a day that has not
    // started for anyone looking at the page.
    private static readonly TimeZoneInfo? PipelineZone = FindZone("America/Chicago");

    private static TimeZoneInfo? FindZone(string id)
    {
        try { return TimeZoneInfo.FindSystemTimeZoneById(id); }
        catch (Exception) { return null; }
    }

    // A crawl timestamp ("2026-11-27T09:37:51.001478+00:00") as the pipeline's
    // calendar day, or null when it cannot be read.
    public static string? ReadDay(string? crawledAt)
    {
        if (!DateTimeOffset.TryParse(crawledAt, System.Globalization.CultureInfo.InvariantCulture,
                System.Globalization.DateTimeStyles.AssumeUniversal, out var at))
            return null;
        var local = PipelineZone != null ? TimeZoneInfo.ConvertTime(at, PipelineZone) : at.ToUniversalTime();
        return local.ToString("yyyy-MM-dd", System.Globalization.CultureInfo.InvariantCulture);
    }

    // True when `read` (a day) is the real date of the price stored at
    // `bucket`: a PriceCharting month bucket (dated the 1st) of the month the
    // page was read in. An older bucket is a price the page no longer
    // carried a newer point for; its date stays.
    public static bool ReadDates(string? read, string? bucket) =>
        read is { Length: 10 } && bucket is { Length: >= 10 }
        && bucket[..10].EndsWith("-01") && read[..7] == bucket[..7]
        && string.CompareOrdinal(read, bucket[..10]) > 0;

    // The day each card's PriceCharting page (base printing) was last read;
    // cards with no read on record are absent. Never fatal: a page must not
    // fail over a freshness date.
    public async Task<Dictionary<int, string>> ReadDays(string game, List<int> ids)
    {
        var days = new Dictionary<int, string>();
        if (ids.Count == 0) return days;
        try
        {
            var rows = await priceCharting.GradedReads
                .Where(r => r.Game == game && ids.Contains(r.ProductId))
                .Select(r => new { r.ProductId, r.CrawledAt })
                .ToListAsync();
            foreach (var r in rows)
                if (ReadDay(r.CrawledAt) is { } day) days[r.ProductId] = day;
        }
        catch (Microsoft.Data.Sqlite.SqliteException) { }   // a copy without the table: dates stay as stored
        return days;
    }

    // Lightweight per-card market context for tiles / screener rows: a sparkline
    // and price movement over ONE shared trend window (so the graph and the
    // "$from → $to" figures always agree), plus the 6m/12m forecast changes.
    // Everything is computed for the SHOWN condition tier (Near Mint when none is
    // selected; conditions without their own forecast, like LP/MP, fall back to
    // the ungraded forecast). One history + one forecast query per page.
    // ownHorizonOnly (the home page's slots, 2026-11-13): the headline call is
    // one at the shown horizon or none, and FcstHorizon names that horizon
    // either way (see the EARLY fallback below).
    public async Task ApplyMarket(
        List<CardDto> cards, string game, string? grade = null, string? trend = null,
        string? fcstOverride = null, string? printing = null, bool ownHorizonOnly = false)
    {
        if (cards.Count == 0) return;
        // Which series each card is being SHOWN as: the selected printing,
        // except for cards whose own base printing IS that selection.
        string Pr(CardDto c) => printing == null || c.BasePrinting == printing ? "" : printing;
        var ids = cards.Select(c => c.Id).Distinct().ToList();
        var tier = GradeTiers.PriceTier(grade ?? "");
        var target = GradeTiers.ForecastTarget(grade);
        // Played conditions (LP/MP) have their own price history but no forecasts;
        // decorating an LP price with the Near Mint forecast would be misleading,
        // so those tiers show history only.
        var tierHasForecast = tier == "ungraded" || GradeTiers.Graded.Contains(tier);
        var period = NormalizeTrend(trend);
        var window = TrendWindows[period];
        var cutoff = WindowStart(period);

        var hist = await (printing == null
                ? priceCharting.History
                : priceCharting.History.IgnoreQueryFilters()
                    .Where(h => h.Printing == "" || h.Printing == printing))
            .Where(h => h.Game == game && h.Grade == tier && ids.Contains(h.ProductId))
            .Select(h => new { h.ProductId, h.Printing, h.Date, h.Price, h.Source })
            .ToListAsync();
        var seriesById = hist
            .GroupBy(h => (h.ProductId, h.Printing))
            .ToDictionary(g => g.Key, g => g.OrderBy(r => r.Date).Select(r => (r.Date, r.Price)).ToList());
        // Base-printing cards whose shown price is a PriceCharting one: its
        // date is the day the page was last read (see ReadDates), looked up
        // once per page and only when the page has such a card.
        var pcPriced = hist
            .Where(h => h.Printing == "")
            .GroupBy(h => h.ProductId)
            .Where(g => g.MaxBy(r => r.Date)!.Source == "pricecharting")
            .Select(g => g.Key).ToList();
        var readDays = await ReadDays(game, pcPriced);

        // 6m/12m always load for the screener columns; the tile's headline
        // forecast follows the window's mapped horizon unless overridden
        // (movers rank on 1m but keep the year-long sparkline window — a 1m
        // window would leave monthly history with too few points to draw).
        var fcstHorizon = fcstOverride ?? window.FcstHorizon;
        // 'launch1m' (2026-10-23) is the EARLY tier: a single-bucket card's
        // first-month call, published by the model under its own horizon. The
        // catalog shows it only where the window's horizon has no row.
        var horizons = new[] { "6m", "12m", fcstHorizon, "launch1m" }.Distinct().ToArray();
        var fc = tierHasForecast
            ? await (printing == null
                    ? predictions.Forecasts
                    : predictions.Forecasts.IgnoreQueryFilters()
                        .Where(f => f.Printing == "" || f.Printing == printing))
                .Where(f => f.Game == game && f.Target == target && horizons.Contains(f.Horizon)
                            && ids.Contains(f.ProductId))
                .Select(f => new { f.ProductId, f.Printing, f.Horizon, f.BasePrice,
                                   f.ForecastPrice, f.Confidence })
                .ToListAsync()
            : [];
        var fcById = fc.ToLookup(f => (f.ProductId, f.Printing));
        var trends = await TierTrends(game, tier);

        // Liquidity honesty (2026-09-13), details page only: when did the base
        // NM price last actually CHANGE? A price frozen for weeks is usually a
        // listing, not sales (the site's own pricing policy) — the card page
        // says so instead of presenting it with daily-fresh confidence.
        if (cards.Count == 1 && tier == "ungraded")
        {
            var recent = await priceCharting.NmDaily
                .Where(p => p.Game == game && p.ProductId == cards[0].Id)
                .OrderByDescending(p => p.Date)
                .Select(p => new { p.Date, p.Price })
                .Take(120)
                .ToListAsync();
            if (recent.Count > 1)
            {
                var current = recent[0].Price;
                var movedAt = recent[0].Date;
                foreach (var p in recent.Skip(1))
                {
                    if (Math.Abs(p.Price - current) > 0.005) break;
                    movedAt = p.Date;   // earliest date still carrying today's price
                }
                cards[0].PriceMovedAt = movedAt;
            }
        }

        foreach (var card in cards)
        {
            if (seriesById.TryGetValue((card.Id, Pr(card)), out var series))
            {
                card.HistoryMonths = series.Count;   // full depth, for confidence
                card.PriceAsOf = series[^1].Date;    // freshness of the shown price
                if (Pr(card) == "" && readDays.TryGetValue(card.Id, out var readDay)
                    && ReadDates(readDay, card.PriceAsOf))
                    card.PriceAsOf = readDay;

                // Span = the anchor (last point at-or-before the window start,
                // i.e. the price as it stood back then) + everything after it.
                var anchorIdx = series.FindLastIndex(p => string.CompareOrdinal(p.Date, cutoff) <= 0);
                var span = series.Skip(Math.Max(anchorIdx, 0)).ToList();
                if (span.Count > 0)
                {
                    // No new point inside the window means the price hasn't moved
                    // (carry-forward) — draw that as a flat line, not an empty one.
                    card.Sparkline = span.Count == 1
                        ? [span[0].Price, span[0].Price]
                        : span.Select(p => p.Price).ToList();
                    card.TrendPct = span[0].Price > 0
                        ? (span[^1].Price / span[0].Price - 1) * 100
                        : null;
                    card.TrendPeriod = period;
                    // A base printing shows the nightly table's number, the one
                    // the past-change sorts order by, so a sorted list always
                    // reads in order (null where the window's history can't be
                    // trusted: launch asks, the source seam, a broken series).
                    var nightly = false;
                    if (Pr(card) == "" && trends.TryGetValue(card.Id, out var tr))
                    {
                        nightly = true;
                        card.TrendPct = tr.For(period)?.Pct;
                    }

                    // A card newer than the window (2026-12-01). The nightly
                    // figure leaves a new card's launch weeks out (presale and
                    // first-day asks: a $5 listing on a card that settles at
                    // $0.45) and measures from the day after them, while the
                    // line used to start at the first stored price. Half the
                    // tiles of a new set showed a gain beside a line that fell
                    // off a cliff, under a "PAST 6M" label on a card five
                    // weeks old. The line now starts at the price the figure
                    // is measured from, and the tile is told how many days
                    // that really covers.
                    var from = MeasuredFrom(series[0].Date, card.ReleasedOn);
                    if (string.CompareOrdinal(from, cutoff) > 0)
                    {
                        var latest = series[^1];
                        if (nightly && card.TrendPct is { } pct && pct > -100
                            && string.CompareOrdinal(from, series[0].Date) > 0)
                        {
                            var line = new List<double> { latest.Price / (1 + pct / 100) };
                            line.AddRange(series.Where(p => string.CompareOrdinal(p.Date, from) > 0)
                                .Select(p => p.Price));
                            if (line.Count == 1) line.Add(latest.Price);
                            card.Sparkline = line;
                        }
                        if (card.TrendPct != null
                            && DateTime.TryParseExact(from, "yyyy-MM-dd", CultureInfo.InvariantCulture,
                                DateTimeStyles.None, out var d0)
                            && DateTime.TryParseExact(latest.Date.Length >= 10 ? latest.Date[..10] : latest.Date,
                                "yyyy-MM-dd", CultureInfo.InvariantCulture, DateTimeStyles.None, out var d1)
                            && d1 > d0)
                            card.TrendDays = (int)(d1 - d0).TotalDays;
                    }
                }
            }
            var rowsFor = fcById[(card.Id, Pr(card))];
            // Forecast dollars apply the model's return to the SHOWN price, the
            // basis ForecastChanges ranks on (2026-11-06): a target the model
            // set before this week's drop is not a rebound call, and the tile's
            // percentage (forecast over price) must equal the model's own.
            double Scaled(double anchor, double fcst) =>
                card.Price is double shown && shown > 0 && anchor > 0 ? shown * fcst / anchor : fcst;
            foreach (var f in rowsFor)
            {
                var pct = f.BasePrice > 0 ? (f.ForecastPrice / f.BasePrice - 1) * 100 : 0;
                if (f.Horizon == "6m") card.Fcst6Pct = pct;
                else if (f.Horizon == "12m")
                {
                    card.Fcst12Pct = pct;
                    card.Fcst12To = Scaled(f.BasePrice, f.ForecastPrice);
                }
                if (f.Horizon == fcstHorizon)
                {
                    card.FcstTo = Scaled(f.BasePrice, f.ForecastPrice);
                    card.FcstHorizon = fcstHorizon;
                    card.FcstConfidence = f.Confidence;
                }
            }
            // No row at the window's horizon: a card too new for the standard
            // model shows its EARLY call instead, badged by the client. The
            // catalog does this at every window (its forecast sorts rank on the
            // same row, see ForecastChanges). The home page's slots take it at
            // 1m only (2026-11-13): it is a one-month call, and Cyberpunk, with
            // nothing but EARLY rows, had it riding the hero's 6M and 1Y
            // featured scenes, which the client then filed with the 1M ones.
            // A slot left without a call of its own still names its horizon,
            // so the hero reads "no 6M call yet" and keeps the card in its run.
            if (card.FcstTo == null && (!ownHorizonOnly || fcstHorizon == "1m"))
            {
                var early = rowsFor.FirstOrDefault(f => f.Horizon == "launch1m");
                if (early != null)
                {
                    card.FcstTo = Scaled(early.BasePrice, early.ForecastPrice);
                    card.FcstHorizon = "launch1m";
                    card.FcstConfidence = early.Confidence;
                }
            }
            if (ownHorizonOnly) card.FcstHorizon ??= fcstHorizon;
        }
    }

    // Which forecast horizons the model publishes for a game (2026-11-05, user:
    // "if the game is missing any model predictions, show those aren't
    // available"): standard rows at 1m / 6m / 12m, plus whether EARLY
    // (launch1m) rows exist. A game with no 6m rows yet (the four TCGplayer-
    // only games until their first monthly retrain; a brand-new game until
    // its first night) can't serve the catalog's 6M view, so the client
    // disables that window's chip and hides its sorts instead of letting the
    // tiles fall back to the early row. Cached for the process lifetime like
    // the facets: the nightly push restarts the API.
    public async Task<(List<string> Horizons, bool HasEarly)> ForecastHorizons(string game)
    {
        return await cache.GetOrCreateAsync($"horizons:{game}", async entry =>
        {
            entry.AbsoluteExpirationRelativeToNow = TimeSpan.FromDays(7);
            entry.Priority = CacheItemPriority.NeverRemove;
            var horizons = new List<string>();
            foreach (var h in new[] { "1m", "6m", "12m" })
                if (await predictions.Forecasts.AnyAsync(f => f.Game == game && f.Horizon == h))
                    horizons.Add(h);
            var hasEarly = await predictions.Forecasts
                .AnyAsync(f => f.Game == game && f.Horizon == "launch1m");
            return (horizons, hasEarly);
        });
    }
}
