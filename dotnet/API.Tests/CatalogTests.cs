using System.Text.Json;
using API.Tests.Fixtures;
using static API.Tests.Fixtures.TestData;

namespace API.Tests;

// GET api/cards and api/cards/filters: what the catalog page lists, in what
// order, and what it offers to filter by.
[Collection(ApiCollection.Name)]
public class CatalogTests(ApiFactory api)
{
    private async Task<List<int>> Ids(string query) =>
        (await api.GetJson("/api/cards?" + query)).Ids();

    [Fact]
    public async Task The_catalog_lists_only_cards_with_art_and_a_price_by_name()
    {
        var ids = await Ids("game=pokemon&pageSize=30");
        Assert.Equal([Alakazam, Blastoise, Charizard, Eevee, Flareon], ids);
        Assert.DoesNotContain(ArtPending, ids);
        Assert.DoesNotContain(Unpriced, ids);
    }

    [Fact]
    public async Task A_page_says_how_many_cards_there_are_and_returns_its_own_slice()
    {
        using var response = await api.Client().GetAsync("/api/cards?game=pokemon&pageSize=2&pageNumber=2");
        var cards = JsonSerializer.Deserialize<JsonElement>(await response.Content.ReadAsStringAsync());
        Assert.Equal([Charizard, Eevee], cards.Ids());

        var paging = JsonSerializer.Deserialize<JsonElement>(response.Headers.GetValues("Pagination").Single());
        Assert.Equal(5, paging.GetProperty("totalCount").GetInt32());
        Assert.Equal(3, paging.GetProperty("totalPages").GetInt32());
        Assert.Equal(2, paging.GetProperty("currentPage").GetInt32());
        Assert.Equal(2, paging.GetProperty("pageSize").GetInt32());
    }

    [Fact]
    public async Task A_page_is_never_longer_than_fifty_cards()
    {
        using var response = await api.Client().GetAsync("/api/cards?game=magic&pageSize=500");
        var cards = JsonSerializer.Deserialize<JsonElement>(await response.Content.ReadAsStringAsync());
        Assert.Equal(50, cards.GetArrayLength());
        var paging = JsonSerializer.Deserialize<JsonElement>(response.Headers.GetValues("Pagination").Single());
        Assert.Equal(50, paging.GetProperty("pageSize").GetInt32());
    }

    [Fact]
    public async Task Each_game_lists_its_own_cards()
    {
        Assert.Equal([FallingStar, RisingStar], await Ids("game=magic&searchTerm=star&pageSize=30"));
        Assert.Empty(await Ids("game=pokemon&searchTerm=star&pageSize=30"));
    }

    [Fact]
    public async Task An_unknown_game_falls_back_to_one_piece()
    {
        var ids = await Ids("game=nosuchgame&pageSize=5");
        Assert.Equal(5, ids.Count);
        Assert.All(ids, id => Assert.InRange(id, 3001, 3120));
    }

    [Fact]
    public async Task Price_sorts_rank_on_the_near_mint_price()
    {
        Assert.Equal([Charizard, Blastoise, Alakazam, Flareon, Eevee], await Ids("game=pokemon&orderBy=priceDesc&pageSize=30"));
        Assert.Equal([Eevee, Flareon, Alakazam, Blastoise, Charizard], await Ids("game=pokemon&orderBy=price&pageSize=30"));
    }

    [Fact]
    public async Task Set_rarity_search_and_price_filters_narrow_the_list()
    {
        Assert.Equal([Eevee, Flareon], await Ids("game=pokemon&sets=Jungle&pageSize=30"));
        Assert.Equal([Alakazam, Blastoise, Charizard], await Ids("game=pokemon&rarities=holo%20rare&pageSize=30"));
        Assert.Equal([Charizard], await Ids("game=pokemon&searchTerm=CHAR&pageSize=30"));
        Assert.Equal([Blastoise, Charizard], await Ids("game=pokemon&minPrice=100&pageSize=30"));
        Assert.Equal([Eevee, Flareon], await Ids("game=pokemon&maxPrice=20&pageSize=30"));
    }

    // The catalog's own default sort: the six-month dollar gain.
    [Fact]
    public async Task The_default_sort_ranks_by_the_six_month_dollar_gain_on_the_shown_price()
    {
        var cards = await api.GetJson("/api/cards?game=pokemon&orderBy=chgUsd6Desc&pageSize=30");
        // Blastoise +10% of $120 = $12, Alakazam +25% of $40 = $10, Eevee's
        // early call +$0.50, Charizard -$20; Flareon has no call and closes the list.
        Assert.Equal([Blastoise, Alakazam, Eevee, Charizard, Flareon], cards.Ids());

        var blastoise = cards.Card(Blastoise);
        Assert.Equal("usd", blastoise.Text("expectedUnit"));
        Assert.Equal("6m", blastoise.Text("expectedHorizon"));
        // The model called +10% from $100. The row shows $120, so it reads $120 to $132.
        Assert.Equal(12.0, blastoise.Number("expectedChange")!.Value, 6);
        Assert.Equal(120.0, blastoise.Number("expectedFrom")!.Value, 6);
        Assert.Equal(132.0, blastoise.Number("expectedTo")!.Value, 6);
        // ...and the tile's own forecast is the length the list is ranked on.
        Assert.Equal("6m", blastoise.Text("fcstHorizon"));
        Assert.Equal(132.0, blastoise.Number("fcstTo")!.Value, 6);

        Assert.Null(cards.Card(Flareon).Number("expectedChange"));
    }

    [Fact]
    public async Task A_card_with_only_an_early_call_joins_the_six_month_sort_with_it()
    {
        var cards = await api.GetJson("/api/cards?game=pokemon&orderBy=chgPct6Desc&pageSize=30");
        Assert.Equal([Alakazam, Eevee, Blastoise, Charizard, Flareon], cards.Ids());
        var eevee = cards.Card(Eevee);
        Assert.Equal(20.0, eevee.Number("expectedChange")!.Value, 6);
        Assert.Equal("launch1m", eevee.Text("fcstHorizon"));
        Assert.Equal(3.0, eevee.Number("fcstTo")!.Value, 6);
    }

    [Fact]
    public async Task A_past_change_sort_reads_the_nightly_trend_table_and_the_tiles_show_its_numbers()
    {
        var cards = await api.GetJson("/api/cards?game=pokemon&orderBy=histPct6mDesc&pageSize=30");
        // Charizard +50%, Alakazam +10%, Blastoise -20%; Eevee's row has no
        // number and Flareon has no row: both close the list, in id order.
        Assert.Equal([Charizard, Alakazam, Blastoise, Eevee, Flareon], cards.Ids());
        Assert.Equal(50.0, cards.Card(Charizard).Number("trendPct")!.Value, 6);
        Assert.Equal("6m", cards.Card(Charizard).Text("trendPeriod"));
        Assert.Null(cards.Card(Eevee).Number("trendPct"));
    }

    [Fact]
    public async Task A_selected_printing_lists_the_cards_priced_at_it_at_that_printings_price()
    {
        var cards = await api.GetJson("/api/cards?game=pokemon&printings=1st%20Edition%20Holofoil&pageSize=30");
        Assert.Equal([Alakazam], cards.Ids());
        Assert.Equal(900.0, cards.Card(Alakazam).Number("price")!.Value, 6);
        Assert.Equal(FirstEdition, cards.Card(Alakazam).Text("selectedPrinting"));
    }

    [Fact]
    public async Task Cards_with_no_market_price_list_under_their_launch_estimate()
    {
        var unpriced = await api.GetJson("/api/cards?game=pokemon&market=without&pageSize=30");
        Assert.Equal([Unpriced], unpriced.Ids());
        Assert.True(unpriced.Card(Unpriced).GetProperty("isPrerelease").GetBoolean());
        Assert.Equal(25.0, unpriced.Card(Unpriced).Number("predictedPrice")!.Value, 6);
        Assert.Null(unpriced.Card(Unpriced).Number("price"));

        // Both at once: the estimate ranks beside the real prices.
        var all = await Ids("game=pokemon&market=all&orderBy=priceDesc&pageSize=30");
        Assert.Equal([Charizard, Blastoise, Alakazam, Unpriced, Flareon, Eevee], all);
    }

    // ---- api/cards/filters --------------------------------------------------

    [Fact]
    public async Task The_filters_offer_the_games_own_sets_rarities_and_printings()
    {
        var f = await api.GetJson("/api/cards/filters?game=magic");
        string[] Strings(string name) => f.GetProperty(name).EnumerateArray().Select(x => x.GetString()!).ToArray();

        Assert.Equal(["Future Set", "Mover Set", "Newest Big Set", "Older Big Set", "Tiny Promo"], Strings("sets"));
        Assert.Equal(["Common", "Mythic", "Promo", "Uncommon"], Strings("rarities"));
        Assert.Equal(["Foil", "Normal"], Strings("printings"));
        Assert.Equal(["1m", "6m"], Strings("forecastHorizons"));
        Assert.False(f.GetProperty("hasEarly").GetBoolean());
        Assert.False(f.GetProperty("hasYear").GetBoolean());   // no one-year calls, four months of prices
        Assert.Equal(0, f.GetProperty("prereleaseCount").GetInt32());
    }

    // The catalog opens on this set (the 2026-11-02 rule).
    [Fact]
    public async Task The_newest_set_is_the_latest_released_full_set_not_a_promo_drop_or_a_presale()
    {
        var f = await api.GetJson("/api/cards/filters?game=magic");
        Assert.Equal(NewestSet, f.Text("latestSet"));
    }

    [Fact]
    public async Task A_game_without_release_dates_takes_the_set_with_the_later_product_ids()
    {
        var f = await api.GetJson("/api/cards/filters?game=onepiece");
        Assert.Equal("OP-B", f.Text("latestSet"));
    }

    [Fact]
    public async Task The_filters_say_which_forecast_lengths_a_game_has()
    {
        var f = await api.GetJson("/api/cards/filters?game=pokemon");
        Assert.Equal(["1m", "6m", "12m"], f.GetProperty("forecastHorizons").EnumerateArray().Select(x => x.GetString()!).ToArray());
        Assert.True(f.GetProperty("hasEarly").GetBoolean());
        Assert.True(f.GetProperty("hasYear").GetBoolean());
        Assert.Equal(1, f.GetProperty("prereleaseCount").GetInt32());
        Assert.Null(f.Text("latestSet"));   // no set of twenty cards or more
        Assert.Equal(["Base Set", "Jungle"], f.GetProperty("sets").EnumerateArray().Select(x => x.GetString()!).ToArray());

        var early = await api.GetJson("/api/cards/filters?game=cyberpunk");
        Assert.Empty(early.GetProperty("forecastHorizons").EnumerateArray());
        Assert.True(early.GetProperty("hasEarly").GetBoolean());
    }

    [Fact]
    public async Task The_unpriced_view_offers_the_upcoming_set()
    {
        var f = await api.GetJson("/api/cards/filters?game=pokemon&market=without");
        Assert.Equal(["Next Set"], f.GetProperty("sets").EnumerateArray().Select(x => x.GetString()!).ToArray());
        Assert.Equal(1, f.GetProperty("prereleaseCount").GetInt32());
    }
}
