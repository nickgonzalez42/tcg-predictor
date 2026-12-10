using System.Net;
using API.Tests.Fixtures;
using static API.Tests.Fixtures.TestData;

namespace API.Tests;

// The written pages (articles, weekly market reports) and the sitemaps that
// tell search engines which pages exist.
[Collection(ApiCollection.Name)]
public class ArticlesTests(ApiFactory api)
{
    [Fact]
    public async Task Articles_list_newest_first_without_their_bodies()
    {
        var list = await api.GetJson("/api/articles");
        Assert.Equal(3, list.GetProperty("total").GetInt32());
        var items = list.GetProperty("items").EnumerateArray().ToList();
        Assert.Equal(["new-releases-pokemon-2026-12-05", "game-report-magic-2026-12-03", "card-type-pokemon-sir-2026-11-29"],
            items.Select(a => a.Text("slug")).ToList());
        Assert.All(items, a => Assert.False(a.TryGetProperty("bodyHtml", out _)));
        Assert.Equal("Pokemon's new cards", items[0].Text("title"));
    }

    [Fact]
    public async Task Articles_narrow_by_game_and_kind_and_page_by_limit_and_offset()
    {
        string[] Slugs(System.Text.Json.JsonElement list) =>
            list.GetProperty("items").EnumerateArray().Select(a => a.Text("slug")!).ToArray();

        var pokemon = await api.GetJson("/api/articles?game=pokemon");
        Assert.Equal(2, pokemon.GetProperty("total").GetInt32());
        Assert.Equal(["card-type-pokemon-sir-2026-11-29"], Slugs(await api.GetJson("/api/articles?kind=type")));
        Assert.Equal(["game-report-magic-2026-12-03"], Slugs(await api.GetJson("/api/articles?game=MAGIC")));

        var second = await api.GetJson("/api/articles?limit=1&offset=1");
        Assert.Equal(3, second.GetProperty("total").GetInt32());   // the total is the whole list's
        Assert.Equal(["game-report-magic-2026-12-03"], Slugs(second));
    }

    [Fact]
    public async Task One_article_comes_with_its_body_and_a_missing_one_is_not_found()
    {
        var article = await api.GetJson("/api/articles/game-report-magic-2026-12-03");
        Assert.Equal("<p>the body</p>", article.Text("bodyHtml"));
        Assert.Equal("magic", article.Text("game"));

        using var missing = await api.Client().GetAsync("/api/articles/no-such-article");
        Assert.Equal(HttpStatusCode.NotFound, missing.StatusCode);
    }

    [Fact]
    public async Task Market_reports_list_newest_first_and_open_by_slug()
    {
        var list = await api.GetJson("/api/market-reports");
        Assert.Equal(["weekly-market-report-2026-12-04", "weekly-market-report-2026-11-27"],
            list.EnumerateArray().Select(r => r.Text("slug")).ToList());
        Assert.All(list.EnumerateArray(), r => Assert.False(r.TryGetProperty("bodyHtml", out _)));

        var report = await api.GetJson("/api/market-reports/weekly-market-report-2026-12-04");
        Assert.Equal("<p>the report</p>", report.Text("bodyHtml"));

        using var missing = await api.Client().GetAsync("/api/market-reports/no-such-report");
        Assert.Equal(HttpStatusCode.NotFound, missing.StatusCode);
    }
}

[Collection(ApiCollection.Name)]
public class SitemapTests(ApiFactory api)
{
    private async Task<string> Xml(string path)
    {
        using var response = await api.Client().GetAsync(path);
        Assert.Equal(HttpStatusCode.OK, response.StatusCode);
        Assert.Equal("application/xml", response.Content.Headers.ContentType!.MediaType);
        return await response.Content.ReadAsStringAsync();
    }

    private static string Loc(string path) => $"<loc>{ApiFactory.Origin}{path}</loc>";

    [Fact]
    public async Task The_index_lists_only_the_sitemaps_that_have_something_in_them()
    {
        var index = await Xml("/sitemap.xml");
        foreach (var name in new[] { "static", "reports", "sets", "articles", "pokemon", "magic" })
            Assert.Contains(Loc($"/sitemap-{name}.xml"), index);
        // No card worth submitting: Riftbound's only $5+ call is on a Foil
        // printing, Cyberpunk has early estimates only, One Piece has no calls.
        foreach (var name in new[] { "riftbound", "cyberpunk", "onepiece", "yugioh" })
            Assert.DoesNotContain(Loc($"/sitemap-{name}.xml"), index);
    }

    [Fact]
    public async Task A_games_sitemap_lists_the_catalog_cards_with_a_forecast_on_five_dollars_or_more()
    {
        var pokemon = await Xml("/sitemap-pokemon.xml");
        // Its longest length is one year: Alakazam has a one-year call from $40.
        Assert.Contains($"{Loc($"/catalog/pokemon/{Alakazam}")}<lastmod>{Day(-1)}</lastmod>", pokemon);
        Assert.DoesNotContain(Loc($"/catalog/pokemon/{Eevee}"), pokemon);       // a one-year call from $2.50
        Assert.DoesNotContain(Loc($"/catalog/pokemon/{Charizard}"), pokemon);   // no one-year call

        // Magic has no one-year calls, so it is judged on its six-month ones.
        var magic = await Xml("/sitemap-magic.xml");
        Assert.Contains(Loc($"/catalog/magic/{RisingStar}"), magic);
        Assert.DoesNotContain(Loc($"/catalog/magic/{FallingStar}"), magic);
    }

    [Theory]
    [InlineData("/sitemap-riftbound.xml")]     // a real game with nothing to submit
    [InlineData("/sitemap-nosuchgame.xml")]
    public async Task A_sitemap_with_nothing_in_it_is_not_found(string path)
    {
        using var response = await api.Client().GetAsync(path);
        Assert.Equal(HttpStatusCode.NotFound, response.StatusCode);
    }

    [Fact]
    public async Task Written_pages_and_set_guides_are_listed_with_the_day_they_last_changed()
    {
        var articles = await Xml("/sitemap-articles.xml");
        Assert.Contains($"{Loc("/articles/new-releases-pokemon-2026-12-05")}<lastmod>2026-12-05</lastmod>", articles);
        var reports = await Xml("/sitemap-reports.xml");
        Assert.Contains($"{Loc("/reports/weekly-market-report-2026-12-04")}<lastmod>2026-12-04</lastmod>", reports);
        var sets = await Xml("/sitemap-sets.xml");
        Assert.Contains(Loc("/sets/pokemon/base-set"), sets);
        Assert.Contains(Loc("/sets/magic/newest-big-set"), sets);
        var pages = await Xml("/sitemap-static.xml");
        Assert.Contains(Loc("/about"), pages);
        Assert.Contains(Loc("/guides/faq"), pages);
    }
}
