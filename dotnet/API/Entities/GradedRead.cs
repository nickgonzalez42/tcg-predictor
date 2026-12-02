namespace API.Entities;

// The last time the crawl READ a card's PriceCharting page (graded_crawled),
// whether or not any price on it had changed. `pricecharting.updated_at` only
// moves when a price changes, so a card read every month at the same price
// looked a month stale on its own page (2026-12-01).
public class GradedRead
{
    public string Game { get; set; } = "";
    public int ProductId { get; set; }
    public string? CrawledAt { get; set; }
}
