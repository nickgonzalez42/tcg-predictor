using API.Data;
using API.Entities;
using API.DTOS;
using API.Extensions;
using API.RequestHelpers;
using Microsoft.EntityFrameworkCore;

namespace API.Services;

// Picks the top movers by ungraded forecast change — the market ticker and the
// home page tiles. Movers are showcased visually, so a card only qualifies once
// its art has landed (ImagePath set = fetchable from the image CDN).
public class MoverService(
    CardSources sources, PredictionsContext predictions, CardMarketData market,
    PriceChartingContext priceCharting, StoreContext store)
{
    // Cards shown yesterday, loaded once per recompute. Everything below
    // PREFERS a card outside this set and falls back to one inside it rather
    // than return fewer cards or drop a game from the showcase.
    private HashSet<(string Game, int ProductId)> _seen = [];

    // Showcase history is kept for a fortnight: long enough to debug a
    // repeat, short enough that the table stays trivial.
    private const int HistoryDays = 14;

    private static bool Fresh(HashSet<(string, int)> seen, string game, int productId)
        => !seen.Contains((game, productId));

    private sealed record Pick(string Game, int ProductId, double BasePrice, double ForecastPrice, string Printing = "");

    // The smallest call, as a share of the price, that the tiles and the
    // ticker may show as an expected move: pick_showcase.py's MIN_EXPECTED,
    // for the lists ranked here on request (one game's own page). After the
    // 2026-12-01 refits Magic's page showed 16 of its 24 "biggest expected
    // moves" under 1%, most of them "+0%". The hero's mix feed is exempt: it
    // promises every game at every length and shows a flat call as "0%".
    private const double MinMove = 0.01;

    // Forecast/base ratio band a card must sit in to headline the home page
    // and ticker: -50% .. +120%. Wider swings still show on the card page.
    private const double SaneLo = 0.5, SaneHi = 2.2;

    // imageUrl builds the absolute art URL (host-dependent, so the controller
    // supplies it). trend overrides the displayed history window (sparkline +
    // PAST pill); default stays the year-long view. perGame > 0 (with mix)
    // guarantees every game that many cards at each horizon. onlyGame
    // (2026-11-14, the per-game home page) ranks one game's cards alone: the
    // nightly all-games picks do not apply and nothing is recorded as shown.
    public async Task<List<CardDto>> TopMovers(
        int count, string? horizon, string? trend, int perGame, Func<string, int, string> imageUrl,
        string? onlyGame = null)
    {
        var today = DateTime.UtcNow.ToString("yyyy-MM-dd");
        var yesterday = DateTime.UtcNow.AddDays(-1).ToString("yyyy-MM-dd");
        try
        {
            _seen = (await store.ShownMovers.AsNoTracking().Where(s => s.Day == yesterday)
                    .Select(s => new { s.Game, s.ProductId }).ToListAsync())
                .Select(s => (s.Game, s.ProductId)).ToHashSet();
        }
        catch (Microsoft.Data.Sqlite.SqliteException)
        {
            _seen = [];   // table not migrated yet: rank as before
        }
        // Nightly picks (2026-11-09): when pick_showcase.py has decided the
        // lists, they are served as they stand; the on-request ranking below
        // remains the fallback for a database without them.
        if (onlyGame != null) return await Rank(count, horizon, trend, perGame, imageUrl, onlyGame);
        var picked = await FromShowcase(count, horizon, trend, perGame, imageUrl);
        if (picked != null) return picked;
        var ranked = await Rank(count, horizon, trend, perGame, imageUrl);
        await Record(ranked, today);
        return ranked;
    }

    // Remember what this showcase featured, so tomorrow's ranking can step
    // around it. Failures here never cost the caller its movers: a missed
    // write only means a card may repeat once.
    private async Task Record(List<CardDto> movers, string today)
    {
        if (movers.Count == 0) return;
        try
        {
            foreach (var m in movers.DistinctBy(m => (m.Game, m.Id)))
                await store.Database.ExecuteSqlRawAsync(
                    "INSERT OR IGNORE INTO \"ShownMovers\" (\"Day\", \"Game\", \"ProductId\") VALUES ({0}, {1}, {2})",
                    today, m.Game, m.Id);
            await store.Database.ExecuteSqlRawAsync(
                "DELETE FROM \"ShownMovers\" WHERE \"Day\" < {0}",
                DateTime.UtcNow.AddDays(-HistoryDays).ToString("yyyy-MM-dd"));
        }
        catch (Microsoft.Data.Sqlite.SqliteException) { /* showcase still served */ }
    }

    // The showcase table's lists (see ShowcasePick). The hero's mix feed is the
    // 'featured' kind: every game's biggest past gainer and loser at each
    // window, with the window as the card's trend and the matching forecast
    // horizon beside it: that horizon's call or none, never a shorter one (a
    // game with only EARLY calls reads "no 6M call yet" in a 6M scene).
    // Everything else (tiles, ticker) is the 'expected' kind: each game's
    // strongest 1-month gainer and loser first, then the global ranking, cut
    // to `count`. Null when the table has no rows of the kind asked for, so
    // the caller falls back to ranking on request.
    private async Task<List<CardDto>?> FromShowcase(
        int count, string? horizon, string? trend, int perGame, Func<string, int, string> imageUrl)
    {
        List<ShowcasePick> rows;
        try
        {
            rows = await predictions.Showcase.AsNoTracking().OrderBy(r => r.Rank).ToListAsync();
        }
        catch (Microsoft.Data.Sqlite.SqliteException)
        {
            return null;   // predictions.db predates the table
        }
        if (horizon == "mix")
        {
            var feat = rows.Where(r => r.Kind == "featured").ToList();
            if (feat.Count == 0) return null;
            var picks = feat.Select(r => new Pick(r.Game, r.ProductId, r.Price ?? 0, r.Price ?? 0, r.Printing)).ToList();
            var movers = await ToCardDtos(picks, imageUrl);
            var byKey = feat.ToDictionary(r => (r.Game, r.ProductId, r.Printing));
            foreach (var m in movers) m.Showcase = "featured";
            foreach (var g in feat.GroupBy(r => (r.Game, r.Slot)))
            {
                var set = movers.Where(m => m.Game == g.Key.Game
                                            && byKey.TryGetValue((m.Game!, m.Id, m.SelectedPrinting ?? ""), out var r)
                                            && r.Slot == g.Key.Slot).ToList();
                var hz = g.First().Horizon;
                await market.ApplyMarket(set, g.Key.Game, trend: g.Key.Slot,
                    fcstOverride: hz is "1m" or "6m" ? hz : null, ownHorizonOnly: true);
            }
            return movers;
        }
        var exp = rows.Where(r => r.Kind == "expected").ToList();
        if (exp.Count == 0) return null;
        var ordered = exp.Where(r => r.Slot == "game").Concat(exp.Where(r => r.Slot == "global"))
            .DistinctBy(r => (r.Game, r.ProductId, r.Printing))
            .ToList();
        var guaranteed = ordered.Count(r => r.Slot == "game");
        var chosen = ordered.Take(Math.Max(count, guaranteed))
            .Select(r => new Pick(r.Game, r.ProductId, r.Price ?? 0, r.Price ?? 0, r.Printing)).ToList();
        var cards = await ToCardDtos(chosen, imageUrl);
        foreach (var m in cards) m.Showcase = "expected";
        var gamesWith12m = (await predictions.Forecasts
            .Where(f => f.Target == "ungraded" && f.Horizon == "12m")
            .Select(f => f.Game).Distinct().ToListAsync()).ToHashSet();
        foreach (var game in cards.Select(m => m.Game).Distinct())
            await Decorate(cards.Where(m => m.Game == game).ToList(), game,
                trend ?? (gamesWith12m.Contains(game) ? "1y" : "6m"), "1m");
        return cards;
    }

    // Trend and forecast fields for one game's picks. A pick on a labeled
    // printing (a Foil whose Normal is the card's base) takes them from ITS
    // OWN history and forecast. Left to the base printing's rows, the tile
    // put the Normal's call on the Foil's price: on 2026-12-03 Riftbound's
    // Chaos Rune (Foil), picked for a 15% drop, read "$10.02, +0%" because
    // its nine-cent Normal was called flat.
    private async Task Decorate(List<CardDto> cards, string game, string? trend, string? fcstOverride)
    {
        foreach (var g in cards.GroupBy(m => m.SelectedPrinting))
            await market.ApplyMarket(g.ToList(), game, trend: trend, fcstOverride: fcstOverride,
                printing: g.Key, ownHorizonOnly: true);
    }

    private async Task<List<CardDto>> Rank(
        int count, string? horizon, string? trend, int perGame, Func<string, int, string> imageUrl,
        string? onlyGame = null)
    {
        count = Math.Clamp(count, 1, 24);
        perGame = Math.Clamp(perGame, 0, 6);

        // horizon=mix (the homepage hero): each card carries its own
        // horizon's forecast fields.
        if (horizon == "mix")
        {
            // perGame: every game contributes up to N cards AT EACH horizon
            // (1m, 6m, 12m), drawn from its strongest gainer/loser for that
            // horizon (the per-game guarantee inside PickMovers). The feed is
            // the per-horizon lists back to back, each card stamped with the
            // horizon it was picked on (FcstHorizon), so the hero can rotate
            // short → long and still show every game at every length (user
            // request 2026-10-24). A card is spent once featured: a later
            // horizon prefers a game's other picks and repeats a card only
            // when that game has nothing else at that length — the same
            // card at a different horizon is still a different forecast.
            // Display order is the client's concern.
            if (perGame > 0)
            {
                var all = new List<CardDto>();
                var featured = new HashSet<(string Game, int Id)>();
                foreach (var h in new[] { "1m", "6m", "12m" })
                {
                    var picks = await PickMovers(
                        h, GameRegistry.Keys.Length * 2, guaranteeGames: true, trend, imageUrl,
                        flatFallback: true, onlyGame: onlyGame);
                    foreach (var g in picks.DistinctBy(m => (m.Game, m.Id)).GroupBy(m => m.Game))
                    {
                        var chosen = g.Where(m => !featured.Contains((m.Game, m.Id)))
                            .Concat(g.Where(m => featured.Contains((m.Game, m.Id))))
                            .Take(perGame)
                            .ToList();
                        foreach (var m in chosen) featured.Add((m.Game, m.Id));
                        all.AddRange(chosen);
                    }
                }
                return all;
            }

            // Legacy mix: one small slice per category, deduped; the per-game
            // guarantee is skipped and the cross-category spread supplies the
            // variety.
            var mixed = new List<CardDto>();
            foreach (var h in new[] { "1m", "6m", "12m" })
                mixed.AddRange(await PickMovers(h, Math.Max(2, count / 3), guaranteeGames: false, trend, imageUrl,
                    onlyGame: onlyGame));
            return mixed.DistinctBy(m => (m.Game, m.Id)).ToList();
        }

        // Single ranking horizon (1m | 6m | 12m). The default 12m keeps the
        // legacy behavior where games without year-deep data fall back to 6m;
        // an explicit horizon applies to every game (all games train them).
        var hz = horizon is "1m" or "6m" ? horizon : "12m";
        var ranked = await PickMovers(hz, count, guaranteeGames: true, trend, imageUrl, onlyGame: onlyGame,
            minMove: MinMove);
        // One game with nothing at this length yet falls back to its
        // one-month list (early estimates included).
        if (onlyGame != null && ranked.Count == 0 && hz != "1m")
            ranked = await PickMovers("1m", count, guaranteeGames: true, trend, imageUrl, onlyGame: onlyGame,
                minMove: MinMove);
        return ranked;
    }

    // flatFallback (the hero's mix feed): a game whose every call at this
    // horizon is flat still contributes a card — see FlatPick.
    // minMove: a call smaller than this share of the price is on neither
    // side (see MinMove); 0 keeps every call that is not exactly flat.
    private async Task<List<CardDto>> PickMovers(
        string hz, int count, bool guaranteeGames, string? trend, Func<string, int, string> imageUrl,
        bool flatFallback = false, string? onlyGame = null, double minMove = 0)
    {
        var gamesWith12m = (await predictions.Forecasts
            .Where(f => f.Target == "ungraded" && f.Horizon == "12m")
            .Select(f => f.Game).Distinct().ToListAsync()).ToHashSet();

        // Small floor price so penny cards' huge percentages don't drown out
        // everything. The default 12m falls back to a game's longest horizon
        // (6m for young games — digimon/gundam have <14 months of history).
        var moverPool = predictions.Forecasts.IgnoreQueryFilters()
            .Where(f => f.Target == "ungraded" && f.BasePrice >= 10);
        if (onlyGame != null) moverPool = moverPool.Where(f => f.Game == onlyGame);
        // One game alone, with no one-month model yet (the newest games):
        // its early estimates stand in, as they do for its guaranteed pick.
        var poolHz = hz;
        if (onlyGame != null && hz == "1m" && !await predictions.Forecasts.AnyAsync(
                f => f.Game == onlyGame && f.Target == "ungraded" && f.Horizon == "1m"))
            poolHz = "launch1m";
        moverPool = hz == "12m"
            ? moverPool.Where(f => f.Horizon == "12m"
                                   || (f.Horizon == "6m" && !gamesWith12m.Contains(f.Game)))
            : moverPool.Where(f => f.Horizon == poolHz);
        // Showcase sanity (2026-10-25, launch review): the ticker led with
        // 1-year calls of -94%/-95% — the model's least trustworthy output as
        // the first thing a visitor sees. The global ranking skips calls the
        // model itself marks low confidence and anything beyond the SANE
        // band; the per-game guarantee below applies the same band and only
        // falls back to low-confidence calls when a game has nothing else.
        // One game alone keeps its low-confidence calls (2026-11-14): the
        // per-game guarantee already falls back to them, every one-month
        // call is marked low today, and a game's own page with two cards on
        // it is no page. The band, the fresh price and the recent sales
        // still apply.
        var allowLow = onlyGame != null;
        var baseQuery = moverPool
            .Where(f => (allowLow || f.Confidence != "low")
                        && f.ForecastPrice >= f.BasePrice * SaneLo
                        && f.ForecastPrice <= f.BasePrice * SaneHi)
            .Select(f => new { f.Game, f.ProductId, f.Printing, f.BasePrice, f.ForecastPrice });
        // 2x buffer per side: candidates without local art are filtered below.
        // One game alone needs a much deeper pool: its extreme calls are
        // mostly cards with no recent sales, which the showcase gate drops.
        var pool = count * (onlyGame != null ? 12 : 2);
        var gainers = await baseQuery.OrderByDescending(f => f.ForecastPrice / f.BasePrice).Take(pool).ToListAsync();
        var losers = await baseQuery.OrderBy(f => f.ForecastPrice / f.BasePrice).Take(pool).ToListAsync();

        // Balanced mix, alternating up/down: ordering purely by |change| lets the
        // triple-digit gainers crowd every loser out of the ticker. Only genuine
        // movers qualify for each side; if one side runs dry the other fills in.
        var ups = gainers.Where(f => f.ForecastPrice > f.BasePrice
                                     && f.ForecastPrice >= f.BasePrice * (1 + minMove));
        var downs = losers.Where(f => f.ForecastPrice < f.BasePrice
                                      && f.ForecastPrice <= f.BasePrice * (1 - minMove));
        var candidates = ups.Select((f, i) => (f, rank: i * 2))
            .Concat(downs.Select((f, i) => (f, rank: i * 2 + 1)))
            .OrderBy(x => x.rank)
            .Select(x => x.f)
            .DistinctBy(f => (f.Game, f.ProductId, f.Printing))
            .ToList();
        var showable = new Dictionary<string, HashSet<int>>();
        foreach (var g in candidates.Select(f => f.Game).Distinct())
            showable[g] = await ShowcaseIds(g, candidates.Where(f => f.Game == g).Select(f => f.ProductId));
        var globalPicks = candidates
            .Where(f => showable[f.Game].Contains(f.ProductId))
            .Select(f => new Pick(f.Game, f.ProductId, f.BasePrice, f.ForecastPrice, f.Printing))
            // Yesterday's cards sink beneath today's, keeping their order
            // within each group (OrderBy is stable), so they fill the tail
            // only when there are too few fresh ones to go round.
            .OrderBy(p => Fresh(_seen, p.Game, p.ProductId) ? 0 : 1)
            .ToList();

        // The horizon a game's cards rank on: hz, except that the default 12m
        // falls back to 6m for a game with no 12m rows yet.
        string RankHorizon(string game) => hz != "12m" ? hz : gamesWith12m.Contains(game) ? "12m" : "6m";

        // Every game with forecasts is GUARANTEED two movers (its strongest
        // gainer + strongest loser) so no game monopolizes the showcase; the
        // remaining slots come from the global ranking.
        var guaranteed = new List<Pick>();
        var guaranteedGames = !guaranteeGames ? [] : onlyGame != null ? new[] { onlyGame } : GameRegistry.Keys;
        foreach (var game in guaranteedGames)
        {
            var gameHorizon = RankHorizon(game);
            var gainer = await BestMover(game, gameHorizon, gainerSide: true, minMove);
            var loser = await BestMover(game, gameHorizon, gainerSide: false, minMove);
            // A game with no 1m mover at all (the new games and brand-new
            // sets carry only the EARLY tier, 'launch1m') takes its strongest
            // early call instead, so the home page can show one card per
            // game (user request 2026-10-23). ApplyMarket then reports the
            // card's horizon as launch1m and the tile labels it EARLY.
            if (gainer == null && loser == null && hz == "1m")
            {
                gainer = await BestMover(game, "launch1m", gainerSide: true, minMove);
                loser = await BestMover(game, "launch1m", gainerSide: false, minMove);
            }
            if (gainer == null && loser == null && flatFallback)
                gainer = await FlatPick(game, gameHorizon);
            if (gainer != null) guaranteed.Add(gainer);
            if (loser != null) guaranteed.Add(loser);
        }

        var picked = guaranteed
            .Concat(globalPicks)
            .DistinctBy(f => (f.Game, f.ProductId, f.Printing))
            .Take(Math.Max(count, guaranteed.Count))
            .ToList();

        var movers = await ToCardDtos(picked, imageUrl);

        // Sparkline/trend default to the year window (6m for young games) so
        // the tiles have enough monthly points to draw; an explicit trend
        // (e.g. the homepage's PAST 1M tiles) overrides it. The headline
        // forecast fields (FcstTo/FcstHorizon) follow the ranking horizon,
        // named outright: left to the trend window, a 1-year list asked for
        // with trend=1m headlined every card's 1-month call.
        foreach (var game in GameRegistry.Keys)
            await Decorate(movers.Where(m => m.Game == game).ToList(), game,
                trend ?? (gamesWith12m.Contains(game) ? "1y" : "6m"), RankHorizon(game));

        // The band above is measured against the forecast's OWN base price;
        // the tile shows the move against TODAY's price, which drifts apart
        // when a card has run since the forecast was issued (a -94% display
        // from a -60% call, 2026-10-25). Re-apply the band to what the
        // visitor actually reads, keeping the per-game guarantee: a game is
        // only emptied if every one of its picks is out of band.
        bool InBand(CardDto m)
        {
            var now = m.Price ?? 0;
            var to = m.FcstTo ?? m.Fcst12To;
            return now <= 0 || to == null || (to >= now * SaneLo && to <= now * SaneHi);
        }
        var shown = movers.Where(InBand).ToList();
        foreach (var g in movers.GroupBy(m => m.Game))
            if (!shown.Any(m => m.Game == g.Key))
                shown.Add(g.OrderBy(m => Math.Abs((m.FcstTo ?? m.Price ?? 0) / Math.Max(m.Price ?? 1, 0.01) - 1)).First());

        return movers.Where(m => shown.Contains(m)).ToList();
    }

    // A game's strongest gainer or loser (with art) at one horizon.
    // Progressive price floor: prefer $10+ movers, but a game whose whole
    // ungraded market sits below that (e.g. Digimon) still gets its pick.
    private async Task<Pick?> BestMover(string game, string horizon, bool gainerSide, double minMove = 0)
    {
        double up = 1 + minMove, down = 1 - minMove;
        Pick? repeat = null;   // best candidate that DID run yesterday
        foreach (var (floor, allowLow) in new[] { (10.0, false), (1.0, false), (10.0, true), (1.0, true) })
        {
            var q = predictions.Forecasts.IgnoreQueryFilters()
                .Where(f => f.Game == game && f.Target == "ungraded" && f.Horizon == horizon
                            && f.BasePrice >= floor
                            && f.ForecastPrice >= f.BasePrice * SaneLo
                            && f.ForecastPrice <= f.BasePrice * SaneHi)
                .Where(f => allowLow || f.Confidence != "low")
                .Where(f => gainerSide
                    ? f.ForecastPrice > f.BasePrice && f.ForecastPrice >= f.BasePrice * up
                    : f.ForecastPrice < f.BasePrice && f.ForecastPrice <= f.BasePrice * down);
            q = gainerSide
                ? q.OrderByDescending(f => f.ForecastPrice / f.BasePrice)
                : q.OrderBy(f => f.ForecastPrice / f.BasePrice);
            // Buffer because art-less and prize-card candidates are skipped.
            var top = await q.Take(10).ToListAsync();
            var ok = await ShowcaseIds(game, top.Select(f => f.ProductId));
            // A game's pick skips whatever it showed yesterday; if every
            // candidate at every price floor ran yesterday, the strongest of
            // them comes back rather than leaving the game unrepresented.
            var hit = top.FirstOrDefault(f => ok.Contains(f.ProductId) && Fresh(_seen, game, f.ProductId));
            if (hit != null) return new Pick(hit.Game, hit.ProductId, hit.BasePrice, hit.ForecastPrice, hit.Printing);
            var seenHit = top.FirstOrDefault(f => ok.Contains(f.ProductId));
            if (seenHit != null)
                repeat ??= new Pick(seenHit.Game, seenHit.ProductId, seenHit.BasePrice,
                                    seenHit.ForecastPrice, seenHit.Printing);
        }
        return repeat;
    }

    // A game whose WHOLE segment at one horizon is flat — the model shrank
    // every call to "no change" (gundam 6m on 2026-10-24; the soft floor can
    // do this to any small game's long horizon) — has no gainer or loser to
    // feature. The hero promises every game at every forecast length, so it
    // shows the game's most valuable showable card with its flat call
    // instead: "0%" is the model's honest answer there. Never for the EARLY
    // tier — the catalog-only games carry nothing but flat launch1m rows and
    // shouldn't headline on that.
    private async Task<Pick?> FlatPick(string game, string horizon)
    {
        if (horizon == "launch1m") return null;
        var top = await predictions.Forecasts.IgnoreQueryFilters()
            .Where(f => f.Game == game && f.Target == "ungraded" && f.Horizon == horizon
                        && f.BasePrice >= 10)
            .OrderByDescending(f => f.BasePrice)
            .Take(10).ToListAsync();
        var ok = await ShowcaseIds(game, top.Select(f => f.ProductId));
        var hit = top.FirstOrDefault(f => ok.Contains(f.ProductId) && Fresh(_seen, game, f.ProductId))
                  ?? top.FirstOrDefault(f => ok.Contains(f.ProductId));
        return hit == null ? null : new Pick(hit.Game, hit.ProductId, hit.BasePrice, hit.ForecastPrice, hit.Printing);
    }

    // Of these product ids, the ones fit for the showcase (cross-DB, so the
    // per-game card DB is asked directly): art has landed, the card's price is
    // current (see FreshPricedIds), and the name isn't a tournament prize
    // card — those trade at outlier prices that would otherwise dominate every
    // movers list. "Place" is matched as the ordinals prize cards actually
    // use; bare "place" also hits legitimate cards (Lorcana locations,
    // Displacer Kitten, Trading Places).
    private async Task<HashSet<int>> ShowcaseIds(string game, IEnumerable<int> ids)
    {
        var list = (await FreshPricedIds(game, ids.Distinct().ToList())).ToList();
        if (list.Count == 0) return [];
        var sold = await RecentlySoldIds(game, list);
        if (sold != null) list = list.Where(sold.Contains).ToList();
        if (list.Count == 0) return [];
        return (await sources.Cards(game).WithArt()
            .Where(c => list.Contains(c.Id))
            .Where(c => !EF.Functions.Like(c.Name!, "%tournament%")
                        && !EF.Functions.Like(c.Name!, "%winner%")
                        && !EF.Functions.Like(c.Name!, "%1st place%")
                        && !EF.Functions.Like(c.Name!, "%2nd place%")
                        && !EF.Functions.Like(c.Name!, "%3rd place%")
                        && !EF.Functions.Like(c.Name!, "%treasure cup%")
                        && !EF.Functions.Like(c.Name!, "%regional%")
                        // "finalist"/"finals" only: bare "final" would hit real
                        // cards (Final Destiny, Finally King, Final Fantasy).
                        && !EF.Functions.Like(c.Name!, "%finalist%")
                        && !EF.Functions.Like(c.Name!, "%finals%"))
            .Select(c => c.Id).ToListAsync()).ToHashSet();
    }

    // Freshness bar for the showcase: a card qualifies only if its ungraded
    // series has a price point within the last two weeks — the same series
    // whose newest date the card page shows as "as of". PriceCharting-matched
    // cards get a daily snapshot point, so they always pass; cards priced only
    // by TCGplayer refresh on the weekly sweep; cards that fell out of both
    // (delisted, no live listings, unmatched) age out and stop headlining the
    // front page. They keep their forecasts and stay in the catalog — a
    // "current price" this old just isn't showcase material.
    private async Task<HashSet<int>> FreshPricedIds(string game, List<int> ids)
    {
        if (ids.Count == 0) return [];
        var cutoff = DateTime.UtcNow.AddDays(-14).ToString("yyyy-MM-dd");
        return (await priceCharting.History
            .Where(h => h.Game == game && h.Grade == "ungraded"
                        && ids.Contains(h.ProductId)
                        && string.Compare(h.Date, cutoff) >= 0)
            .Select(h => h.ProductId).Distinct().ToListAsync()).ToHashSet();
    }

    // Volume bar for the showcase (2026-11-09, user: "make sure any cards that
    // show on the front page have at least some volume behind them
    // recently"): a card qualifies only if TCGplayer recorded at least
    // MinRecentSold Near Mint copies sold in the last RecentSoldDays, per the
    // daytime sales crawl (tcg_sales_history, about a year of weekly buckets
    // per card, each card revisited about every four weeks, so the window
    // spans two visits). A card whose price moves on no sales is a listing
    // price, not a market, and shouldn't headline. Returns null when the game
    // has no sales rows in the window at all (a game the crawl has not
    // reached), so such a game keeps its picks rather than vanishing.
    private const double MinRecentSold = 3;
    private const int RecentSoldDays = 56;
    private async Task<HashSet<int>?> RecentlySoldIds(string game, List<int> ids)
    {
        if (ids.Count == 0) return [];
        var since = DateTime.UtcNow.AddDays(-RecentSoldDays).ToString("yyyy-MM-dd");
        var window = priceCharting.Sales
            .Where(s => s.Game == game && s.Condition == "Near Mint"
                        && string.Compare(s.BucketDate, since) >= 0);
        if (!await window.AnyAsync()) return null;
        return (await window
            .Where(s => ids.Contains(s.ProductId))
            .GroupBy(s => s.ProductId)
            .Where(g => g.Sum(s => s.QuantitySold ?? 0) >= MinRecentSold)
            .Select(g => g.Key)
            .ToListAsync()).ToHashSet();
    }

    // Join card names/sets from the right game DB, in memory (cross-DB). The
    // normal DTO mapping keeps movers identical to catalog cards (CardType
    // etc.); ApplyMarket fills the forecast fields afterwards.
    private async Task<List<CardDto>> ToCardDtos(List<Pick> picked, Func<string, int, string> imageUrl)
    {
        var movers = new List<CardDto>();
        foreach (var game in GameRegistry.Keys)
        {
            var picks = picked.Where(f => f.Game == game).ToList();
            if (picks.Count == 0) continue;
            var ids = picks.Select(f => f.ProductId).ToList();
            var cardById = (await sources.Cards(game).Where(c => ids.Contains(c.Id)).ToListAsync())
                .ToDictionary(c => c.Id);
            foreach (var pick in picks)
            {
                if (!cardById.TryGetValue(pick.ProductId, out var card)) continue;
                var dto = card.ToDto(game, imageUrl(game, card.Id));
                dto.Game = game;
                // A labeled-printing mover shows ITS price and carries its
                // printing so the tile can badge it + link with ?printing=.
                if (pick.Printing != "")
                {
                    dto.SelectedPrinting = pick.Printing;
                    dto.Price = pick.BasePrice;
                }
                else
                {
                    dto.Price ??= pick.BasePrice;
                }
                movers.Add(dto);
            }
        }
        // Preserve the ranked order (the per-game join above regrouped them).
        var rank = picked.Select((f, i) => (Key: (f.Game, f.ProductId, f.Printing ?? ""), i))
            .ToDictionary(x => x.Key, x => x.i);
        return movers.OrderBy(m => rank[(m.Game, m.Id, m.SelectedPrinting ?? "")]).ToList();
    }
}
