using API.RequestHelpers;
using API.Services;

namespace API.Tests;

// The small rules other code leans on. No database, no host.
public class RulesTests
{
    // The pipeline's dates are US Central days; a read stamped just after
    // midnight UTC belongs to the evening before.
    [Theory]
    [InlineData("2026-11-27T09:37:51.001478+00:00", "2026-11-27")]
    [InlineData("2026-11-28T00:30:00+00:00", "2026-11-27")]
    [InlineData("2026-07-04T04:59:00+00:00", "2026-07-03")]   // daylight time: five hours behind
    [InlineData("not a timestamp", null)]
    [InlineData(null, null)]
    public void A_crawl_timestamp_reads_as_the_pipelines_calendar_day(string? crawledAt, string? day)
    {
        Assert.Equal(day, CardMarketData.ReadDay(crawledAt));
    }

    // A PriceCharting price sits in a month bucket dated the 1st; the read day
    // dates it only while that month is the one the page was last read in.
    [Theory]
    [InlineData("2026-11-27", "2026-11-01", true)]
    [InlineData("2026-11-27", "2026-11-01T00:00:00", true)]
    [InlineData("2026-11-27", "2026-10-01", false)]   // an older bucket keeps its own date
    [InlineData("2026-11-27", "2026-11-15", false)]   // not a month bucket
    [InlineData("2026-11-01", "2026-11-01", false)]   // read on the bucket's own day
    [InlineData(null, "2026-11-01", false)]
    [InlineData("2026-11-27", null, false)]
    public void A_read_day_dates_only_the_bucket_of_its_own_month(string? read, string? bucket, bool dates)
    {
        Assert.Equal(dates, CardMarketData.ReadDates(read, bucket));
    }

    [Theory]
    [InlineData("1w", "1w", "1m")]     // the weekly model is retired: a week's view shows the one-month call
    [InlineData("1M", "1m", "1m")]
    [InlineData("6m", "6m", "6m")]
    [InlineData("1y", "1y", "12m")]
    [InlineData("forever", "1m", "1m")]
    [InlineData(null, "1m", "1m")]
    public void A_trend_window_names_the_forecast_length_shown_with_it(string? trend, string window, string horizon)
    {
        Assert.Equal(window, CardMarketData.NormalizeTrend(trend));
        Assert.Equal(horizon, CardMarketData.ForecastHorizon(trend));
    }

    [Theory]
    [InlineData("Foil", "Foil")]
    [InlineData(" Cold Foil ", "Cold Foil")]
    [InlineData("Foil,Normal", null)]   // several printings stay a plain filter
    [InlineData("", null)]
    [InlineData(null, null)]
    public void One_selected_printing_is_a_series_to_show_and_several_are_not(string? printings, string? selected)
    {
        Assert.Equal(selected, CardMarketData.SelectedPrinting(printings));
    }

    [Theory]
    [InlineData("OP10: Royal Blood Release Event Cards", "op10-royal-blood-release-event-cards")]
    [InlineData("  Pokémon 151!  ", "pok-mon-151")]
    [InlineData("???", "set")]
    public void A_set_name_makes_the_slug_the_set_pages_are_written_under(string name, string slug)
    {
        Assert.Equal(slug, SetPages.Slug(name));
    }

    [Fact]
    public void A_set_slug_is_never_longer_than_eighty_characters()
    {
        Assert.Equal(80, SetPages.Slug(new string('a', 200)).Length);
    }

    [Theory]
    [InlineData("Pokemon", "pokemon")]
    [InlineData(" MAGIC ", "magic")]
    [InlineData("all", null)]
    [InlineData("", null)]
    [InlineData(null, null)]
    public void Game_names_normalise_to_the_twelve_keys_or_nothing(string? game, string? key)
    {
        Assert.Equal(key, GameRegistry.Normalize(game));
        Assert.Equal(key ?? "onepiece", GameRegistry.KeyOrDefault(game));
        Assert.Equal(12, GameRegistry.Keys.Length);
    }

    [Fact]
    public void Sort_keys_parse_to_a_metric_a_window_and_a_direction()
    {
        Assert.Equal(new ForecastSort("usd", "6m", true), CardSorts.Forecast("chgUsd6Desc"));
        Assert.Equal(new ForecastSort("pct", "12m", false), CardSorts.Forecast("chgPct12"));
        Assert.Equal(new HistorySort("pct", "6m", true), CardSorts.History("histPct6mDesc"));
        Assert.Null(CardSorts.Forecast("histPct6mDesc"));
        Assert.Null(CardSorts.History("name"));
        Assert.True(CardSorts.IsPriceSort("priceDesc"));
    }

    [Theory]
    [InlineData(null, "ungraded", "ungraded")]
    [InlineData("nm", "ungraded", "ungraded")]
    [InlineData("lp", "ungraded", "ungraded")]
    [InlineData("psa10", "psa10", "psa10")]
    [InlineData("grade95", "grade95", "grade95")]
    public void A_condition_maps_to_the_price_series_and_the_forecast_it_reads(string? grade, string tier, string target)
    {
        Assert.Equal(tier, GradeTiers.PriceTier(grade));
        Assert.Equal(target, GradeTiers.ForecastTarget(grade));
    }

    [Fact]
    public void Paging_counts_the_last_partial_page()
    {
        var paging = PaginationMetadata.For(totalCount: 81, pageNumber: 2, pageSize: 50);
        Assert.Equal(2, paging.TotalPages);
        Assert.Equal(50, new PaginationParams { PageSize = 500 }.PageSize);
    }
}
