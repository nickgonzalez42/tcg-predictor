using API.Tests.Fixtures;
using static API.Tests.Fixtures.TestData;

namespace API.Tests;

// GET api/cards/movers in the shapes the home page asks for: the tiles
// (count, horizon, trend), the hero (horizon=mix, perGame) and the ticker
// (count), for every game and for one game's own page.
[Collection(ApiCollection.Name)]
public class MoversTests(ApiFactory api)
{
    private const string Tiles = "/api/cards/movers?count=24&horizon=1m&trend=6m";

    [Fact]
    public async Task The_tiles_serve_the_nightly_picks_each_games_own_pick_first()
    {
        var cards = await api.GetJson(Tiles);
        Assert.Equal([ChaosRune, Charizard, Alakazam, RisingStar], cards.Ids());
        Assert.All(cards.EnumerateArray(), c => Assert.Equal("expected", c.Text("showcase")));
        Assert.All(cards.EnumerateArray(), c => Assert.Equal("1m", c.Text("fcstHorizon")));
        Assert.All(cards.EnumerateArray(), c => Assert.Equal("6m", c.Text("trendPeriod")));
        Assert.Equal(380.0, cards.Card(Charizard).Number("fcstTo")!.Value, 6);
    }

    // 937a4d2. On 2026-12-03 Riftbound's Chaos Rune (Foil), picked for a 15%
    // drop, read "$10.02, +0%": the tile had the nine-cent Normal's flat call.
    [Fact]
    public async Task A_pick_made_on_a_foil_printing_shows_the_foils_own_price_history_and_forecast()
    {
        var rune = (await api.GetJson(Tiles)).Card(ChaosRune);
        Assert.Equal("Foil", rune.Text("selectedPrinting"));
        Assert.Equal(RuneFoilPrice, rune.Number("price")!.Value, 6);
        Assert.Equal(RuneFoilForecast, rune.Number("fcstTo")!.Value, 6);
        Assert.Equal("1m", rune.Text("fcstHorizon"));
        // The line and the past change are the Foil's too.
        Assert.Equal([11.80, RuneFoilPrice], rune.GetProperty("sparkline").EnumerateArray().Select(p => p.GetDouble()).ToList());
        Assert.Equal((RuneFoilPrice / 11.80 - 1) * 100, rune.Number("trendPct")!.Value, 6);
    }

    [Fact]
    public async Task The_ticker_serves_the_same_picks_cut_to_its_count_but_never_below_the_per_game_ones()
    {
        Assert.Equal([ChaosRune, Charizard, Alakazam, RisingStar], (await api.GetJson("/api/cards/movers?game=all&count=10")).Ids());
        Assert.Equal([ChaosRune, Charizard, Alakazam], (await api.GetJson("/api/cards/movers?count=3")).Ids());
        // Two picks are their games' own: asking for one still returns both.
        Assert.Equal([ChaosRune, Charizard], (await api.GetJson("/api/cards/movers?count=1")).Ids());
    }

    [Fact]
    public async Task The_hero_serves_the_featured_picks_each_with_the_forecast_of_its_own_length()
    {
        var cards = await api.GetJson("/api/cards/movers?horizon=mix&perGame=2");
        Assert.Equal([Charizard, Alakazam, EarlyUp, EarlyDown], cards.Ids());
        Assert.All(cards.EnumerateArray(), c => Assert.Equal("featured", c.Text("showcase")));

        var oneMonth = cards.Card(Charizard);
        Assert.Equal("1m", oneMonth.Text("trendPeriod"));
        Assert.Equal("1m", oneMonth.Text("fcstHorizon"));
        Assert.Equal(380.0, oneMonth.Number("fcstTo")!.Value, 6);

        var sixMonths = cards.Card(Alakazam);
        Assert.Equal("6m", sixMonths.Text("trendPeriod"));
        Assert.Equal("6m", sixMonths.Text("fcstHorizon"));
        Assert.Equal(50.0, sixMonths.Number("fcstTo")!.Value, 6);
    }

    // 2026-11-13: Cyberpunk, with nothing but early estimates, had its
    // one-month call riding the hero's six-month scene.
    [Fact]
    public async Task A_six_month_scene_shows_a_six_month_call_or_none_and_a_one_month_scene_takes_the_early_one()
    {
        var cards = await api.GetJson("/api/cards/movers?horizon=mix&perGame=2");
        var sixMonthScene = cards.Card(EarlyUp);
        Assert.Null(sixMonthScene.Number("fcstTo"));
        Assert.Equal("6m", sixMonthScene.Text("fcstHorizon"));

        var oneMonthScene = cards.Card(EarlyDown);
        Assert.Equal("launch1m", oneMonthScene.Text("fcstHorizon"));
        Assert.Equal(18.0, oneMonthScene.Number("fcstTo")!.Value, 6);
    }

    [Fact]
    public async Task Movers_may_be_kept_by_the_visitors_browser_for_two_minutes()
    {
        using var response = await api.Client().GetAsync(Tiles);
        // "private": the visitor's own browser only, never a shared proxy.
        Assert.True(response.Headers.CacheControl!.Private);
        Assert.Equal(TimeSpan.FromSeconds(120), response.Headers.CacheControl.MaxAge);
    }

    // ---- one game's own page (?game=): ranked on request --------------------

    // 937a4d2. After the 2026-12-01 refits Magic's page showed 16 of its 24
    // "biggest expected moves" under 1%, most of them "+0%".
    [Fact]
    public async Task One_games_page_drops_every_call_under_one_percent()
    {
        var ids = (await api.GetJson(Tiles + "&game=magic")).Ids();
        Assert.DoesNotContain(BarelyUp, ids);
        Assert.DoesNotContain(BarelyDown, ids);
        Assert.DoesNotContain(FlatLine, ids);
        // Its strongest gainer and loser lead, as on every list.
        Assert.Equal([RisingStar, FallingStar], ids.Take(2).ToList());
    }

    [Fact]
    public async Task One_games_page_shows_only_cards_fit_for_the_front_page()
    {
        var cards = await api.GetJson(Tiles + "&game=magic");
        var ids = cards.Ids();
        Assert.DoesNotContain(StalePrice, ids);      // no price in the last two weeks
        Assert.DoesNotContain(PrizeCard, ids);       // a tournament prize card
        Assert.DoesNotContain(NoSalesLately, ids);   // one Near Mint copy sold in eight weeks
        Assert.DoesNotContain(OutOfBand, ids);       // a call beyond +120%
        // A game alone keeps the calls the model marks low confidence.
        Assert.Equal([RisingStar, FallingStar, ShakyCall], ids.Order().ToList());   // in id order
        Assert.All(cards.EnumerateArray(), c => Assert.Null(c.Text("showcase")));   // not a nightly pick
        Assert.Equal(24.0, cards.Card(RisingStar).Number("fcstTo")!.Value, 6);
    }

    // The hero promises every game at every length and shows a flat call as "0%".
    [Fact]
    public async Task The_heros_mix_feed_is_exempt_from_the_one_percent_minimum()
    {
        var ids = (await api.GetJson("/api/cards/movers?horizon=mix&perGame=6&game=magic")).Ids();
        Assert.Contains(BarelyUp, ids);
        Assert.Contains(BarelyDown, ids);
        Assert.DoesNotContain(StalePrice, ids);
    }
}

// The same requests against a predictions.db with no nightly picks: every
// list is ranked on request, across all the games.
[Collection(NoPicksCollection.Name)]
public class MoversWithoutPicksTests(NoPicksFactory api)
{
    private const string Tiles = "/api/cards/movers?count=24&horizon=1m&trend=6m";

    [Fact]
    public async Task Every_game_with_a_call_gets_its_strongest_gainer_and_loser()
    {
        var cards = await api.GetJson(Tiles);
        int[] expected = [Alakazam, Charizard, RisingStar, FallingStar, ChaosRune, EarlyUp, EarlyDown];
        Assert.Equal(expected.Order().ToList(), cards.Ids().Order().ToList());
        Assert.All(cards.EnumerateArray(), c => Assert.Null(c.Text("showcase")));
    }

    [Fact]
    public async Task The_all_games_ranking_drops_calls_under_one_percent_and_low_confidence_ones()
    {
        var ids = (await api.GetJson(Tiles)).Ids();
        Assert.DoesNotContain(BarelyUp, ids);
        Assert.DoesNotContain(BarelyDown, ids);
        Assert.DoesNotContain(FlatLine, ids);
        Assert.DoesNotContain(Blastoise, ids);    // called flat
        Assert.DoesNotContain(ShakyCall, ids);    // low confidence: Magic has better
    }

    [Fact]
    public async Task A_foil_printing_ranked_on_request_also_shows_its_own_forecast()
    {
        var rune = (await api.GetJson(Tiles)).Card(ChaosRune);
        Assert.Equal("Foil", rune.Text("selectedPrinting"));
        Assert.Equal(RuneFoilPrice, rune.Number("price")!.Value, 6);
        Assert.Equal(RuneFoilForecast, rune.Number("fcstTo")!.Value, 6);
    }

    [Fact]
    public async Task A_game_with_only_early_estimates_still_gets_its_cards_labelled_early()
    {
        var early = (await api.GetJson(Tiles)).Card(EarlyUp);
        Assert.Equal("launch1m", early.Text("fcstHorizon"));
        Assert.Equal(15.0, early.Number("fcstTo")!.Value, 6);
    }

    [Fact]
    public async Task The_default_one_year_ranking_falls_back_to_six_months_for_a_game_without_one_year_calls()
    {
        var cards = await api.GetJson("/api/cards/movers?count=12");
        Assert.Equal([Alakazam, RisingStar], cards.Ids());
        Assert.Equal("12m", cards.Card(Alakazam).Text("fcstHorizon"));
        Assert.Equal(60.0, cards.Card(Alakazam).Number("fcstTo")!.Value, 6);
        Assert.Equal("6m", cards.Card(RisingStar).Text("fcstHorizon"));
        Assert.Equal(30.0, cards.Card(RisingStar).Number("fcstTo")!.Value, 6);
    }

    [Fact]
    public async Task What_the_front_page_showed_is_remembered_so_tomorrow_can_step_around_it()
    {
        await api.GetJson(Tiles);
        var remembered = api.StoreCount(
            $"SELECT COUNT(*) FROM ShownMovers WHERE Day = '{Day(0)}' AND ProductId IN " +
            $"({Alakazam}, {Charizard}, {RisingStar}, {FallingStar}, {ChaosRune}, {EarlyUp}, {EarlyDown})");
        Assert.Equal(7, remembered);
    }

    [Fact]
    public async Task One_games_own_page_is_not_remembered()
    {
        await api.GetJson(Tiles + "&game=magic");
        Assert.Equal(0, api.StoreCount($"SELECT COUNT(*) FROM ShownMovers WHERE ProductId = {ShakyCall}"));
    }
}
