using API.Services;
using Xunit.Abstractions;

namespace API.Tests;

// The scanner against the real index and encoder. They are 330 MB and not in
// the repository, so this only does something on a machine that has them:
//
//   CARDSTOCK_CLIP_DIR=dotnet/API/Data/clip CARDSTOCK_SCAN_IMAGE=card.jpg \
//   CARDSTOCK_SCAN_EXPECT=onepiece:620747 dotnet test dotnet/API.Tests --filter Scanner
//
// Without CARDSTOCK_CLIP_DIR (the build check) it passes without looking.
public class ScannerOnRealDataTests(ITestOutputHelper output)
{
    [Fact]
    public void A_card_photo_finds_its_own_card_first_with_the_real_index()
    {
        var dir = Environment.GetEnvironmentVariable("CARDSTOCK_CLIP_DIR");
        var image = Environment.GetEnvironmentVariable("CARDSTOCK_SCAN_IMAGE");
        if (string.IsNullOrEmpty(dir) || string.IsNullOrEmpty(image)) return;

        using var holder = new ImageSearchHolder(dir);
        var scanner = holder.Service;
        Assert.NotNull(scanner);
        Assert.True(scanner.CardCount > 100_000);

        List<ImageSearchService.Hit>? hits;
        using (var stream = File.OpenRead(image))
            hits = scanner.Search(stream, k: 5);
        Assert.NotNull(hits);
        Assert.Equal(5, hits.Count);
        foreach (var h in hits)
            output.WriteLine($"{h.Game}:{h.ProductId} {h.Score:0.000}");
        Assert.Equal(hits.OrderByDescending(h => h.Score).Select(h => h.ProductId), hits.Select(h => h.ProductId));
        Assert.InRange(hits[0].Score, 0.5f, 1.0001f);

        var expect = Environment.GetEnvironmentVariable("CARDSTOCK_SCAN_EXPECT");
        if (!string.IsNullOrEmpty(expect))
            Assert.Equal(expect, $"{hits[0].Game}:{hits[0].ProductId}");
        Assert.Same(scanner, holder.Service);          // loaded once
    }
}
