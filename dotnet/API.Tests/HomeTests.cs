using API.Tests.Fixtures;
using static API.Tests.Fixtures.TestData;

namespace API.Tests;

// GET api/home/stats (the home page's glance panels) and api/home/scorecard
// (the About page's record of every model).
[Collection(ApiCollection.Name)]
public class HomeTests(ApiFactory api)
{
    [Fact]
    public async Task The_track_record_is_the_one_month_near_mint_scorecard_weighted_by_cards_checked()
    {
        var stats = await api.GetJson("/api/home/stats");
        Assert.Equal("1m", stats.Text("horizon"));
        // 1,000 Pokemon calls at 80% and 3,000 Magic calls at 70%.
        Assert.Equal(4000, stats.GetProperty("graded").GetInt64());
        Assert.Equal(0.725, stats.Number("bandHit")!.Value, 9);
        Assert.Equal(0.175, stats.Number("mae")!.Value, 9);
        Assert.Equal(-0.0025, stats.Number("bias")!.Value, 9);
        Assert.Equal(Day(-1), stats.Text("gradedThrough"));
    }

    [Fact]
    public async Task The_games_are_listed_best_record_first_and_smallest_miss_first()
    {
        var stats = await api.GetJson("/api/home/stats");
        var byGame = stats.GetProperty("byGame").EnumerateArray().ToList();
        Assert.Equal(["pokemon", "magic"], byGame.Select(g => g.Text("game")).ToList());
        Assert.Equal("Pokémon", byGame[0].Text("label"));
        Assert.Equal(1000, byGame[0].GetProperty("graded").GetInt64());
        Assert.Equal(0.80, byGame[0].Number("bandHit")!.Value, 9);

        var miss = stats.GetProperty("miss").EnumerateArray().ToList();
        Assert.Equal(["pokemon", "magic"], miss.Select(g => g.Text("game")).ToList());
        Assert.Equal(0.20, miss[1].Number("mae")!.Value, 9);
    }

    [Fact]
    public async Task The_lean_counts_each_games_one_month_calls_up_flat_and_down_on_the_base_printing_only()
    {
        var lean = (await api.GetJson("/api/home/stats")).GetProperty("lean").EnumerateArray()
            .ToDictionary(g => g.Text("game")!,
                          g => (Up: g.GetProperty("up").GetInt32(), Flat: g.GetProperty("flat").GetInt32(),
                                Down: g.GetProperty("down").GetInt32()));
        Assert.Equal((1, 1, 1), lean["pokemon"]);
        Assert.Equal((7, 1, 2), lean["magic"]);
        // Chaos Rune's Normal is called flat. Its Foil's call (down) is another
        // printing's and is not counted.
        Assert.Equal((0, 1, 0), lean["riftbound"]);
        // Early estimates are not one-month calls.
        Assert.False(lean.ContainsKey("cyberpunk"));
    }

    [Fact]
    public async Task The_stats_may_be_kept_by_the_visitors_browser_for_two_minutes()
    {
        using var response = await api.Client().GetAsync("/api/home/stats");
        Assert.True(response.Headers.CacheControl!.Private);
        Assert.Equal(TimeSpan.FromSeconds(120), response.Headers.CacheControl.MaxAge);
    }

    [Fact]
    public async Task The_scorecard_lists_every_model_the_site_still_scores()
    {
        var card = await api.GetJson("/api/home/scorecard");
        var models = card.GetProperty("models").EnumerateArray()
            .Select(m => $"{m.Text("game")} {m.Text("target")} {m.Text("horizon")}").ToList();
        // By game label, then tier, then length. The retired three-month model is gone.
        Assert.Equal(["magic ungraded 1m", "magic ungraded 6m", "pokemon psa10 1m", "pokemon ungraded 1m"], models);
        Assert.Equal(Day(-1), card.Text("updatedAt"));
    }

    [Fact]
    public async Task The_scorecards_weekly_series_runs_oldest_first_and_a_series_with_no_rows_is_empty()
    {
        var card = await api.GetJson("/api/home/scorecard");
        var weeks = card.GetProperty("weekly").EnumerateArray().Select(w => w.Text("week")).ToList();
        Assert.Equal([Day(-14), Day(-7)], weeks);
        Assert.Empty(card.GetProperty("weeklyEarly").EnumerateArray());
        Assert.Empty(card.GetProperty("monthly").EnumerateArray());
    }
}
