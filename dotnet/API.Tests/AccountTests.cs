using System.Net;
using System.Net.Http.Json;
using System.Text.Json;
using API.Tests.Fixtures;

namespace API.Tests;

// Who may read what: a signed-out visitor gets 401 from everything that
// belongs to an account, and a new account can sign in and reach it.
[Collection(ApiCollection.Name)]
public class AccountTests(ApiFactory api)
{
    [Theory]
    [InlineData("/api/portfolio/summary")]
    [InlineData("/api/portfolio/analysis")]
    [InlineData("/api/portfolio/outlook")]
    [InlineData("/api/portfolio/grading")]
    [InlineData("/api/watchlist")]
    [InlineData("/api/watchlist/sold")]
    [InlineData("/api/watchlist/owned/export")]
    [InlineData("/api/cards/tracked?kind=owned")]
    [InlineData("/api/cards/tracked?kind=wishlist")]
    [InlineData("/api/account/settings")]
    public async Task A_signed_out_visitor_cannot_read_account_data(string url)
    {
        using var response = await api.Client().GetAsync(url);
        Assert.Equal(HttpStatusCode.Unauthorized, response.StatusCode);
    }

    [Fact]
    public async Task A_signed_out_visitor_cannot_change_anything()
    {
        var client = api.Client();
        var card = new { game = "pokemon", productId = TestData.Alakazam, kind = "wishlist" };
        using var add = await client.PostAsJsonAsync("/api/watchlist", card);
        Assert.Equal(HttpStatusCode.Unauthorized, add.StatusCode);
        using var clear = await client.DeleteAsync("/api/watchlist/owned");
        Assert.Equal(HttpStatusCode.Unauthorized, clear.StatusCode);
        using var report = await client.PostAsJsonAsync("/api/reports", new { message = "something is wrong" });
        Assert.Equal(HttpStatusCode.Unauthorized, report.StatusCode);
        using var delete = await client.DeleteAsync("/api/account");
        Assert.Equal(HttpStatusCode.Unauthorized, delete.StatusCode);
        Assert.Equal(0, api.StoreCount("SELECT COUNT(*) FROM TrackedCards"));
        Assert.Equal(0, api.StoreCount("SELECT COUNT(*) FROM ProblemReports"));
    }

    [Fact]
    public async Task Asking_who_is_signed_in_while_signed_out_answers_nobody_not_an_error()
    {
        using var response = await api.Client().GetAsync("/api/account/user-info");
        Assert.Equal(HttpStatusCode.NoContent, response.StatusCode);
    }

    // Identity's own /api/register would create users without the Member
    // role; only /api/login of that surface is open.
    [Theory]
    [InlineData("/api/register")]
    [InlineData("/api/refresh")]
    [InlineData("/api/forgotPassword")]
    [InlineData("/api/resetPassword")]
    public async Task The_built_in_identity_routes_other_than_login_are_closed(string url)
    {
        var body = new { email = "sneak@example.com", password = "Pa$$w0rd!", refreshToken = "x", resetCode = "x", newPassword = "Pa$$w0rd!" };
        using var response = await api.Client().PostAsJsonAsync(url, body);
        Assert.Equal(HttpStatusCode.NotFound, response.StatusCode);
        Assert.Equal(0, api.StoreCount("SELECT COUNT(*) FROM AspNetUsers WHERE Email = 'sneak@example.com'"));
    }

    [Fact]
    public async Task A_new_account_can_sign_in_and_read_its_own_empty_lists()
    {
        var client = api.Client();   // keeps the sign-in cookie
        var account = new { email = "collector@example.com", password = "Pa$$w0rd!" };

        using var register = await client.PostAsJsonAsync("/api/account/register", account);
        Assert.Equal(HttpStatusCode.OK, register.StatusCode);
        using var login = await client.PostAsJsonAsync("/api/login?useCookies=true", account);
        Assert.Equal(HttpStatusCode.OK, login.StatusCode);

        var who = JsonSerializer.Deserialize<JsonElement>(await client.GetStringAsync("/api/account/user-info"));
        Assert.Equal("collector@example.com", who.GetProperty("email").GetString());
        Assert.Equal(["Member"], who.GetProperty("roles").EnumerateArray().Select(r => r.GetString()!).ToArray());

        var watchlist = JsonSerializer.Deserialize<JsonElement>(await client.GetStringAsync("/api/watchlist"));
        Assert.Equal(0, watchlist.GetArrayLength());
        using var tracked = await client.GetAsync("/api/cards/tracked?kind=wishlist");
        Assert.Equal(HttpStatusCode.OK, tracked.StatusCode);

        // Another visitor, with no cookie, is still signed out.
        using var stranger = await api.Client().GetAsync("/api/watchlist");
        Assert.Equal(HttpStatusCode.Unauthorized, stranger.StatusCode);
    }

    [Fact]
    public async Task A_wrong_password_does_not_sign_in()
    {
        var client = api.Client();
        using var login = await client.PostAsJsonAsync("/api/login?useCookies=true",
            new { email = "nobody@example.com", password = "not-the-password" });
        Assert.Equal(HttpStatusCode.Unauthorized, login.StatusCode);
        using var watchlist = await client.GetAsync("/api/watchlist");
        Assert.Equal(HttpStatusCode.Unauthorized, watchlist.StatusCode);
    }
}
