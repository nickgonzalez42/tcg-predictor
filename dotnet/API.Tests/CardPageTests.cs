using System.Net;
using API.Tests.Fixtures;
using static API.Tests.Fixtures.TestData;

namespace API.Tests;

// GET api/cards/{game}/{id} and the panels the card page loads beside it.
[Collection(ApiCollection.Name)]
public class CardPageTests(ApiFactory api)
{
    [Fact]
    public async Task A_card_page_carries_the_card_its_price_and_its_market_context()
    {
        var card = await api.GetJson($"/api/cards/pokemon/{Alakazam}");
        Assert.Equal("Alakazam", card.Text("name"));
        Assert.Equal("Pokémon", card.Text("game"));
        Assert.Equal("Base Set", card.Text("setName"));
        Assert.Equal(40.0, card.Number("price")!.Value, 6);
        Assert.Equal("https://img.cardstock.test/pokemon/101.jpg", card.Text("pictureUrl"));
        Assert.Equal("80", card.GetProperty("attributes").GetProperty("HP").GetString());

        // Seven stored prices, the newest three days old.
        Assert.Equal(7, card.GetProperty("historyMonths").GetInt32());
        Assert.Equal(Day(-3), card.Text("priceAsOf"));
        // Today's $40 first stood four days ago.
        Assert.Equal(Day(-4), card.Text("priceMovedAt"));

        // The one-month call heads the page; the longer ones ride along.
        Assert.Equal("1m", card.Text("fcstHorizon"));
        Assert.Equal(41.0, card.Number("fcstTo")!.Value, 6);
        Assert.Equal(25.0, card.Number("fcst6Pct")!.Value, 6);
        Assert.Equal(60.0, card.Number("fcst12To")!.Value, 6);
    }

    [Fact]
    public async Task A_card_names_its_sets_price_guide_when_that_page_exists()
    {
        Assert.Equal("/sets/pokemon/base-set", (await api.GetJson($"/api/cards/pokemon/{Alakazam}")).Text("setPage"));
        Assert.Null((await api.GetJson($"/api/cards/pokemon/{Eevee}")).Text("setPage"));   // Jungle has no page
    }

    // The user's rule of 2026-12-01: a price's date is the day it was last read.
    [Fact]
    public async Task Graded_prices_are_dated_by_the_day_their_page_was_last_read()
    {
        var read = (await api.GetJson($"/api/cards/pokemon/{Alakazam}")).GetProperty("gradedPrices");
        Assert.Equal(200.0, read.Number("psa10")!.Value, 6);
        Assert.Equal(80.0, read.Number("grade9")!.Value, 6);
        Assert.Equal(12, read.GetProperty("salesVolume").GetInt32());
        Assert.Equal("2026-12-05", read.Text("updatedAt"));

        // No read on record: the date the price last changed stands.
        var unread = (await api.GetJson($"/api/cards/pokemon/{Charizard}")).GetProperty("gradedPrices");
        Assert.Equal("2026-11-01", unread.Text("updatedAt"));
    }

    [Fact]
    public async Task Another_printing_shows_its_own_prices_and_none_of_the_base_printings_forecasts()
    {
        var card = await api.GetJson($"/api/cards/pokemon/{Alakazam}?printing=1st%20Edition%20Holofoil");
        Assert.Equal(900.0, card.Number("price")!.Value, 6);
        Assert.Equal(20000.0, card.GetProperty("gradedPrices").Number("psa10")!.Value, 6);
        Assert.Null(card.Number("fcstTo"));
        Assert.Null(card.Number("fcst12To"));
    }

    [Theory]
    [InlineData("/api/cards/pokemon/999999")]   // no such card
    [InlineData("/api/cards/pokemon/106")]      // its picture has not landed: stored, not served
    [InlineData("/api/cards/pokemon/abc")]      // not a card id
    [InlineData("/api/cards/magic/101")]        // another game's id
    public async Task A_card_that_cannot_be_shown_answers_not_found(string url)
    {
        using var response = await api.Client().GetAsync(url);
        Assert.Equal(HttpStatusCode.NotFound, response.StatusCode);
    }

    [Fact]
    public async Task An_unpriced_card_shows_its_launch_estimate_instead_of_a_blank_page()
    {
        var card = await api.GetJson($"/api/cards/pokemon/{Unpriced}");
        Assert.Null(card.Number("price"));
        Assert.True(card.GetProperty("isPrerelease").GetBoolean());
        Assert.Equal(25.0, card.Number("predictedPrice")!.Value, 6);
        Assert.Equal(10.0, card.Number("predictedLow")!.Value, 6);
        Assert.Equal(60.0, card.Number("predictedHigh")!.Value, 6);
        Assert.Equal(Day(30), card.Text("releaseDate"));
    }

    [Fact]
    public async Task A_newer_games_stat_line_becomes_readable_attributes()
    {
        var attributes = (await api.GetJson($"/api/cards/magic/{RisingStar}")).GetProperty("attributes");
        Assert.Equal("3", attributes.GetProperty("Converted Cost").GetString());
        Assert.Equal("Wizard", attributes.GetProperty("Sub Type").GetString());
        Assert.False(attributes.TryGetProperty("Number", out _));   // already a column of its own
    }

    [Fact]
    public async Task The_chart_gets_the_stored_prices_with_the_daily_ones_between_them()
    {
        var history = await api.GetJson($"/api/cards/pokemon/{Alakazam}/history");
        var ungraded = history.GetProperty("series").GetProperty("ungraded").EnumerateArray().ToList();
        // Seven stored points plus the two daily prices on days the stored series has none.
        Assert.Equal(9, ungraded.Count);
        var dates = ungraded.Select(p => p.GetProperty("date").GetString()!).ToList();
        Assert.Equal(dates.OrderBy(d => d, StringComparer.Ordinal).ToList(), dates);
        Assert.Contains(Day(-5), dates);
        Assert.Equal(2, history.GetProperty("series").GetProperty("psa10").GetArrayLength());

        // A named printing draws its own series.
        var first = await api.GetJson($"/api/cards/pokemon/{Alakazam}/history?printing=1st%20Edition%20Holofoil&grade=ungraded");
        var prices = first.GetProperty("series").GetProperty("ungraded").EnumerateArray()
            .Select(p => p.GetProperty("price").GetDouble()).ToList();
        Assert.Equal([850.0, 900.0], prices);
    }

    [Fact]
    public async Task Each_forecast_row_reads_against_todays_price_and_keeps_the_price_the_model_saw()
    {
        var rows = (await api.GetJson($"/api/cards/pokemon/{Blastoise}/forecast")).GetProperty("forecasts");
        var sixMonths = rows.EnumerateArray().Single(r => r.Text("horizon") == "6m");
        // Called +10% from $100; the card is $120 today.
        Assert.Equal(100.0, sixMonths.Number("anchorPrice")!.Value, 6);
        Assert.Equal(120.0, sixMonths.Number("basePrice")!.Value, 6);
        Assert.Equal(132.0, sixMonths.Number("forecastPrice")!.Value, 6);
        Assert.Equal(2, sixMonths.GetProperty("months").GetInt32());
        Assert.Equal(Day(-2), sixMonths.Text("asOf"));   // the anchor price's real date
    }

    [Fact]
    public async Task The_sales_table_counts_near_mint_copies_and_every_condition_beside_them()
    {
        var sales = await api.GetJson($"/api/cards/magic/{NoSalesLately}/sales");
        Assert.Equal("Normal", sales.Text("variant"));
        var week = sales.GetProperty("weeks").EnumerateArray().Single();
        Assert.Equal(Day(-10), week.Text("weekStart"));
        Assert.Equal(1.0, week.Number("sold")!.Value);
        Assert.Equal(10.0, week.Number("soldAllConditions")!.Value);

        // The day the sales were last fetched, when there is one on record.
        Assert.Equal(Day(-1), (await api.GetJson($"/api/cards/magic/{RisingStar}/sales")).Text("asOf"));
        // A card with no recorded sales answers an empty table, not an error.
        Assert.Empty((await api.GetJson($"/api/cards/pokemon/{Eevee}/sales")).GetProperty("weeks").EnumerateArray());
    }
}
