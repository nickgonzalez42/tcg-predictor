using System.Text.Json;
using API.Services;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Mvc.Testing;
using Microsoft.Data.Sqlite;
using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;

namespace API.Tests.Fixtures;

// The API, started in memory against the test world (TestData) in its own
// temp folder. Nothing here opens a real database, a port or the network.
//
// The settings go in as HOST configuration, which reaches the API as
// command-line arguments: Program.cs reads some of its settings (ClipDir, the
// Google credentials) before the host is built, and anything added later
// would arrive after those reads.
public class ApiFactory : WebApplicationFactory<Program>
{
    public string Dir { get; } =
        Path.Combine(Path.GetTempPath(), "cardstock-api-tests", Guid.NewGuid().ToString("N"));

    // Whether predictions.db carries the nightly home-page picks. Without
    // them the movers are ranked on request, as on a database that predates
    // the picks (see NoPicksFactory).
    protected virtual bool WithShowcase => true;

    public const string Origin = "https://cardstock.test";

    public ApiFactory()
    {
        TestData.Write(Dir, WithShowcase);
    }

    private static readonly (string Name, string File)[] Connections =
    [
        ("DefaultConnection", "store.db"),
        ("OnePieceConnection", "onepiece_cards.db"), ("PokemonConnection", "pokemon_cards.db"),
        ("YugiohConnection", "yugioh_cards.db"), ("MagicConnection", "magic_cards.db"),
        ("LorcanaConnection", "lorcana_cards.db"), ("DigimonConnection", "digimon_cards.db"),
        ("GundamConnection", "gundam_cards.db"), ("StarwarsConnection", "starwars_cards.db"),
        ("FleshAndBloodConnection", "fleshandblood_cards.db"), ("SorceryConnection", "sorcery_cards.db"),
        ("RiftboundConnection", "riftbound_cards.db"), ("CyberpunkConnection", "cyberpunk_cards.db"),
        ("PredictionsConnection", "predictions.db"), ("PriceChartingConnection", "pricecharting.db"),
    ];

    protected override IHost CreateHost(IHostBuilder builder)
    {
        var settings = new Dictionary<string, string?>
        {
            // Not Development: no demo accounts, no user secrets, no local settings file.
            ["environment"] = "Testing",
            // A folder with no model in it: the photo search stays off (the
            // real artifacts are 450 MB in memory when a checkout has them).
            ["ClipDir"] = Path.Combine(Dir, "no-clip"),
            ["SetPagesManifest"] = Path.Combine(Dir, "manifest.txt"),
            ["ClientUrl"] = Origin,
            ["CardImages:BaseUrl"] = "https://img.cardstock.test",
            ["Authentication:Google:ClientId"] = "",
            ["Authentication:Google:ClientSecret"] = "",
            ["Anthropic:ApiKey"] = "",
            ["Logging:LogLevel:Default"] = "Warning",
            ["Logging:LogLevel:Microsoft.EntityFrameworkCore"] = "Warning",
        };
        foreach (var (name, file) in Connections)
            settings[$"ConnectionStrings:{name}"] = $"Data Source={Path.Combine(Dir, file)}";
        builder.ConfigureHostConfiguration(config => config.AddInMemoryCollection(settings));
        return base.CreateHost(builder);
    }

    protected override void ConfigureWebHost(IWebHostBuilder builder)
    {
        builder.ConfigureServices(services =>
        {
            // The cache warm-up calls the API over a real socket; there is none here.
            var warmup = services.FirstOrDefault(d => d.ImplementationType == typeof(StartupWarmup));
            if (warmup != null) services.Remove(warmup);
        });
    }

    // A client that keeps its cookies and follows no redirects.
    public HttpClient Client() =>
        CreateClient(new WebApplicationFactoryClientOptions { AllowAutoRedirect = false });

    private static readonly JsonSerializerOptions Web = new(JsonSerializerDefaults.Web);

    public async Task<JsonElement> GetJson(string url)
    {
        using var response = await Client().GetAsync(url);
        var body = await response.Content.ReadAsStringAsync();
        Assert.True(response.IsSuccessStatusCode, $"GET {url} answered {(int)response.StatusCode}: {body}");
        return JsonSerializer.Deserialize<JsonElement>(body, Web);
    }

    // One value from the temp store.db (what the API wrote there).
    public long StoreCount(string sql)
    {
        using var c = new SqliteConnection($"Data Source={Path.Combine(Dir, "store.db")};Pooling=False");
        c.Open();
        using var cmd = c.CreateCommand();
        cmd.CommandText = sql;
        return (long)(cmd.ExecuteScalar() ?? 0L);
    }

    protected override void Dispose(bool disposing)
    {
        base.Dispose(disposing);
        if (!disposing) return;
        SqliteConnection.ClearAllPools();
        try { Directory.Delete(Dir, recursive: true); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }
}

// The same world without the nightly picks.
public class NoPicksFactory : ApiFactory
{
    protected override bool WithShowcase => false;
}

[CollectionDefinition(Name)]
public class ApiCollection : ICollectionFixture<ApiFactory>
{
    public const string Name = "the API on the test world";
}

[CollectionDefinition(Name)]
public class NoPicksCollection : ICollectionFixture<NoPicksFactory>
{
    public const string Name = "the API without the nightly picks";
}

public static class Json
{
    public static List<int> Ids(this JsonElement cards) =>
        cards.EnumerateArray().Select(c => c.GetProperty("id").GetInt32()).ToList();

    public static JsonElement Card(this JsonElement cards, int id) =>
        cards.EnumerateArray().First(c => c.GetProperty("id").GetInt32() == id);

    public static double? Number(this JsonElement card, string name) =>
        card.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.Number ? v.GetDouble() : null;

    public static string? Text(this JsonElement card, string name) =>
        card.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : null;
}
