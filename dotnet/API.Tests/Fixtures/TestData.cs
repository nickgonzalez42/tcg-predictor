using Microsoft.Data.Sqlite;

namespace API.Tests.Fixtures;

// The small world every test reads. Each run writes it into fresh SQLite files
// under the temp folder, in the shapes the pipeline gives the real ones: one
// card database per game, pricecharting.db (prices, history, sales) and
// predictions.db (forecasts, trends, the home page's picks, articles).
// store.db is left empty: the API migrates it on start, as it does in
// production.
//
// Dates are written relative to today, because the API measures freshness
// ("a price in the last two weeks", "sold in the last 56 days") from the clock.
public static class TestData
{
    // Read once, so the rows a run writes and the dates its tests expect agree
    // even if the run crosses midnight UTC.
    private static readonly DateTime Today = DateTime.UtcNow.Date;

    public static string Day(int offset) => Today.AddDays(offset).ToString("yyyy-MM-dd");

    // ---- Pokemon: the catalog list and the card page -----------------------
    public const int Alakazam = 101;     // two printings, graded prices, every forecast length
    public const int Blastoise = 102;    // its shown price ($120) has moved off the forecast's anchor ($100)
    public const int Charizard = 103;    // the dearest; called down
    public const int Eevee = 104;        // only an early (launch1m) call
    public const int Flareon = 105;      // no forecast at all
    public const int ArtPending = 106;   // priced, but its picture has not landed
    public const int Unpriced = 107;     // has art and a launch estimate, no market price
    public const string FirstEdition = "1st Edition Holofoil";

    // ---- Magic: one game's own movers, and the catalog's opening set -------
    public const int RisingStar = 2001;    // +20%
    public const int FallingStar = 2002;   // -20%
    public const int BarelyUp = 2003;      // +0.4%: under the 1% minimum
    public const int BarelyDown = 2004;    // -0.5%: under the 1% minimum
    public const int FlatLine = 2005;      // no change
    public const int StalePrice = 2006;    // +50%, but no price in the last two weeks
    public const int PrizeCard = 2007;     // +80%, a tournament prize card by its name
    public const int NoSalesLately = 2008; // +40%, one copy sold in the window
    public const int OutOfBand = 2009;     // +150%: beyond what the front page will show
    public const int ShakyCall = 2010;     // +50%, marked low confidence by the model
    public const string NewestSet = "Newest Big Set";

    // ---- Riftbound: a pick made on the Foil printing -----------------------
    public const int ChaosRune = 706011;   // Normal is nine cents and called flat; Foil is $10.02, called down
    public const double RuneFoilPrice = 10.02, RuneFoilForecast = 8.53;

    // ---- Cyberpunk: a game with early estimates only -----------------------
    public const int EarlyUp = 9001, EarlyDown = 9002;

    public static void Write(string dir, bool withShowcase)
    {
        Directory.CreateDirectory(dir);
        Cards(dir);
        PriceCharting(dir);
        Predictions(dir, withShowcase);
        File.WriteAllLines(Path.Combine(dir, "manifest.txt"),
            ["/sets/pokemon/base-set", "/sets/magic/newest-big-set"]);
    }

    public static string DbPath(string dir, string name) => Path.Combine(dir, name);

    private sealed class Db(string path) : IDisposable
    {
        private readonly SqliteConnection _c = Open(path);

        private static SqliteConnection Open(string path)
        {
            var c = new SqliteConnection($"Data Source={path};Pooling=False");
            c.Open();
            return c;
        }

        // Values bind to $0, $1, ... in order.
        public void Run(string sql, params object?[] args)
        {
            using var cmd = _c.CreateCommand();
            cmd.CommandText = sql;
            for (var i = 0; i < args.Length; i++)
                cmd.Parameters.AddWithValue($"${i}", args[i] ?? DBNull.Value);
            cmd.ExecuteNonQuery();
        }

        public void Dispose() => _c.Dispose();
    }

    // ------------------------------------------------------------------ cards

    private const string BaseColumns =
        "product_id INTEGER PRIMARY KEY, name TEXT, set_name TEXT, rarity TEXT, card_number TEXT, " +
        "card_type TEXT, description TEXT, near_mint_price REAL, printings TEXT, base_printing TEXT, " +
        "image_url TEXT, image_path TEXT";

    private static void Card(Db db, int id, string name, string set, string rarity, double? price,
        bool art = true, string printings = "[\"Normal\"]", string basePrinting = "Normal",
        string? released = null, bool dated = true)
    {
        var sql = "INSERT INTO cards (product_id, name, set_name, rarity, card_number, card_type, " +
                  "near_mint_price, printings, base_printing, image_path" + (dated ? ", release_date" : "") +
                  ") VALUES ($0, $1, $2, $3, $4, 'Card', $5, $6, $7, $8" + (dated ? ", $9" : "") + ")";
        var args = new List<object?> { id, name, set, rarity, $"{id % 1000:000}", price, printings, basePrinting,
                                       art ? $"images/{id}.jpg" : null };
        if (dated) args.Add(released);
        db.Run(sql, args.ToArray());
    }

    private static void Cards(string dir)
    {
        // The two original games carry typed stat columns; One Piece's table
        // has no release_date at all. Every other game shares one schema.
        using (var op = new Db(DbPath(dir, "onepiece_cards.db")))
        {
            op.Run($"CREATE TABLE cards ({BaseColumns}, color TEXT, subtypes TEXT, life TEXT, power TEXT, " +
                   "cost TEXT, counter TEXT, attribute TEXT)");
            // Two full sets and no dates: the later one is the one with the higher ids.
            for (var i = 1; i <= 20; i++) Card(op, 3000 + i, $"Earlier Pirate {i:00}", "OP-A", "Common", 1.0, dated: false);
            for (var i = 1; i <= 20; i++) Card(op, 3100 + i, $"Later Pirate {i:00}", "OP-B", "Common", 1.0, dated: false);
        }

        using (var pk = new Db(DbPath(dir, "pokemon_cards.db")))
        {
            pk.Run($"CREATE TABLE cards ({BaseColumns}, release_date TEXT, hp TEXT, stage TEXT, energy_type TEXT, " +
                   "attack1 TEXT, attack2 TEXT, attack3 TEXT, attack4 TEXT, weakness TEXT, resistance TEXT, " +
                   "retreat_cost TEXT, flavor_text TEXT)");
            const string old = "1999-01-09T00:00:00";
            Card(pk, Alakazam, "Alakazam", "Base Set", "Holo Rare", 40.0, released: old,
                printings: $"[\"Unlimited Holofoil\",\"{FirstEdition}\"]", basePrinting: "Unlimited Holofoil");
            pk.Run("UPDATE cards SET hp = '80', stage = 'Stage 2', energy_type = 'Psychic' WHERE product_id = $0", Alakazam);
            Card(pk, Blastoise, "Blastoise", "Base Set", "Holo Rare", 120.0, released: old);
            Card(pk, Charizard, "Charizard", "Base Set", "Holo Rare", 400.0, released: old);
            Card(pk, Eevee, "Eevee", "Jungle", "Common", 2.5, released: old);
            Card(pk, Flareon, "Flareon", "Jungle", "Rare", 15.0, released: old);
            Card(pk, ArtPending, "Gengar", "Jungle", "Holo Rare", 90.0, art: false, released: old);
            Card(pk, Unpriced, "Pikachu", "Next Set", "Promo", null, released: Day(30));
        }

        foreach (var game in new[] { "yugioh", "magic", "lorcana", "digimon", "gundam", "starwars",
                                     "fleshandblood", "sorcery", "riftbound", "cyberpunk" })
        {
            using var db = new Db(DbPath(dir, $"{game}_cards.db"));
            db.Run($"CREATE TABLE cards ({BaseColumns}, release_date TEXT, custom_attributes TEXT)");
            if (game == "magic") Magic(db);
            if (game == "riftbound")
                Card(db, ChaosRune, "Chaos Rune", "Origins", "Rare", 0.09, released: Day(-90),
                    printings: "[\"Normal\",\"Foil\"]");
            if (game == "cyberpunk")
            {
                Card(db, EarlyUp, "Early Bird", "First Run", "Rare", 12.0, released: Day(-20));
                Card(db, EarlyDown, "Second Early", "First Run", "Rare", 20.0, released: Day(-20));
            }
        }
    }

    private static void Magic(Db db)
    {
        var movers = new (int Id, string Name, double Price)[]
        {
            (RisingStar, "Rising Star", 20), (FallingStar, "Falling Star", 30), (BarelyUp, "Barely Up", 50),
            (BarelyDown, "Barely Down", 40), (FlatLine, "Flat Line", 15), (StalePrice, "Stale Price", 60),
            (PrizeCard, "Tournament Winner Trophy", 100), (NoSalesLately, "No Sales Lately", 25),
            (OutOfBand, "Too Good", 20), (ShakyCall, "Shaky Call", 80),
        };
        foreach (var (id, name, price) in movers)
            Card(db, id, name, "Mover Set", "Mythic", price, released: Day(-200), printings: "[\"Normal\",\"Foil\"]");
        db.Run("UPDATE cards SET custom_attributes = $0 WHERE product_id = $1",
            "{\"convertedCost\": 3, \"subType\": \"Wizard\", \"number\": \"001\"}", RisingStar);

        // What "the newest set" has to choose between: a full set a month old,
        // a full set from last year, a bigger one that is not out yet, and a
        // three-card promo drop from last week.
        for (var i = 1; i <= 22; i++) Card(db, 2100 + i, $"Newest Card {i:00}", NewestSet, "Common", 0.5, released: Day(-30));
        for (var i = 1; i <= 21; i++) Card(db, 2200 + i, $"Older Card {i:00}", "Older Big Set", "Uncommon", 0.5, released: Day(-400));
        for (var i = 1; i <= 25; i++) Card(db, 2300 + i, $"Future Card {i:00}", "Future Set", "Common", 3.0, released: Day(20));
        for (var i = 1; i <= 3; i++) Card(db, 2400 + i, $"Promo Card {i:00}", "Tiny Promo", "Promo", 8.0, released: Day(-5));
    }

    // ----------------------------------------------------------- pricecharting

    private static void PriceCharting(string dir)
    {
        using var db = new Db(DbPath(dir, "pricecharting.db"));
        db.Run("CREATE TABLE pricecharting (game TEXT, product_id INTEGER, ungraded REAL, grade7 REAL, grade8 REAL, " +
               "grade9 REAL, grade95 REAL, psa10 REAL, bgs10 REAL, cgc10 REAL, sgc10 REAL, sales_volume INTEGER, " +
               "updated_at TEXT, PRIMARY KEY (game, product_id))");
        db.Run("CREATE TABLE price_history_unified (game TEXT, product_id INTEGER, printing TEXT DEFAULT '', " +
               "grade TEXT, date TEXT, price REAL, source TEXT, PRIMARY KEY (game, product_id, printing, grade, date))");
        db.Run("CREATE TABLE tcg_nm_history (game TEXT, product_id INTEGER, printing TEXT DEFAULT '', date TEXT, " +
               "price REAL, PRIMARY KEY (game, product_id, printing, date))");
        db.Run("CREATE TABLE graded_price_history (game TEXT, product_id INTEGER, printing TEXT DEFAULT '', " +
               "grade TEXT, date TEXT, price REAL, PRIMARY KEY (game, product_id, printing, grade, date))");
        db.Run("CREATE TABLE tcg_sales_history (game TEXT, product_id INTEGER, variant TEXT, condition TEXT, " +
               "bucket_date TEXT, quantity_sold REAL, transaction_count REAL, low_sale REAL, high_sale REAL, " +
               "market_price REAL, PRIMARY KEY (game, product_id, variant, condition, bucket_date))");
        db.Run("CREATE TABLE tcg_sales_scan (game TEXT, product_id INTEGER, fetched_at TEXT, PRIMARY KEY (game, product_id))");
        db.Run("CREATE TABLE graded_crawled (game TEXT, product_id INTEGER, crawled_at TEXT, PRIMARY KEY (game, product_id))");

        void Point(string game, int id, int day, double price, string grade = "ungraded", string printing = "",
                   string source = "tcgplayer") =>
            db.Run("INSERT INTO price_history_unified VALUES ($0, $1, $2, $3, $4, $5, $6)",
                game, id, printing, grade, Day(day), price, source);

        // Alakazam: seven points over eight months, the last three days old.
        foreach (var (day, price) in new[] { (-240, 30.0), (-200, 32.0), (-150, 34.0), (-100, 36.0),
                                             (-65, 38.0), (-35, 39.0), (-3, 40.0) })
            Point("pokemon", Alakazam, day, price);
        Point("pokemon", Alakazam, -40, 180.0, "psa10", source: "pricecharting");
        Point("pokemon", Alakazam, -3, 200.0, "psa10", source: "pricecharting");
        Point("pokemon", Alakazam, -40, 850.0, printing: FirstEdition);
        Point("pokemon", Alakazam, -3, 900.0, printing: FirstEdition);
        Point("pokemon", Alakazam, -3, 20000.0, "psa10", FirstEdition, "pricecharting");
        foreach (var (id, price) in new[] { (Blastoise, 120.0), (Charizard, 400.0), (Eevee, 2.5), (Flareon, 15.0) })
        {
            Point("pokemon", id, -400, price * 0.8);
            Point("pokemon", id, -3, price);
        }
        db.Run("INSERT INTO pricecharting (game, product_id, ungraded, grade9, psa10, sales_volume, updated_at) " +
               "VALUES ('pokemon', $0, 40.0, 80.0, 200.0, 12, '2026-11-01')", Alakazam);
        db.Run("INSERT INTO pricecharting (game, product_id, ungraded, psa10, updated_at) " +
               "VALUES ('pokemon', $0, 400.0, 5000.0, '2026-11-01')", Charizard);
        // Alakazam's PriceCharting page was last read at noon Central on 2026-12-05.
        db.Run("INSERT INTO graded_crawled VALUES ('pokemon', $0, '2026-12-05T18:00:00.000000+00:00')", Alakazam);
        // The dated daily prices: today's $40 first stood four days ago.
        foreach (var (day, price) in new[] { (-5, 39.0), (-4, 40.0), (-3, 40.0) })
            db.Run("INSERT INTO tcg_nm_history VALUES ('pokemon', $0, '', $1, $2)", Alakazam, Day(day), price);
        // Its First Edition printing has a dated price of its own.
        db.Run("INSERT INTO tcg_nm_history VALUES ('pokemon', $0, $1, $2, 900.0)", Alakazam, FirstEdition, Day(-3));

        // Magic's movers: every card has a fresh price but one.
        foreach (var (id, price) in new[] { (RisingStar, 20.0), (FallingStar, 30.0), (BarelyUp, 50.0),
                                            (BarelyDown, 40.0), (FlatLine, 15.0), (PrizeCard, 100.0),
                                            (NoSalesLately, 25.0), (OutOfBand, 20.0), (ShakyCall, 80.0) })
        {
            Point("magic", id, -120, price * 0.9);
            Point("magic", id, -2, price);
        }
        Point("magic", StalePrice, -120, 55.0);
        Point("magic", StalePrice, -40, 60.0);
        // ...and enough Near Mint copies sold lately, but one.
        foreach (var id in new[] { RisingStar, FallingStar, BarelyUp, BarelyDown, FlatLine, StalePrice,
                                   PrizeCard, OutOfBand, ShakyCall })
            db.Run("INSERT INTO tcg_sales_history VALUES ('magic', $0, 'Normal', 'Near Mint', $1, 5, 4, 1, 2, 1.5)",
                id, Day(-10));
        db.Run("INSERT INTO tcg_sales_history VALUES ('magic', $0, 'Normal', 'Near Mint', $1, 1, 1, 1, 2, 1.5)",
            NoSalesLately, Day(-10));
        db.Run("INSERT INTO tcg_sales_history VALUES ('magic', $0, 'Normal', 'Lightly Played', $1, 9, 9, 1, 2, 1.5)",
            NoSalesLately, Day(-10));
        db.Run("INSERT INTO tcg_sales_scan VALUES ('magic', $0, $1)", RisingStar, Day(-1) + "T08:00:00+00:00");

        // Chaos Rune: the Normal's own series, and the Foil's under its label.
        Point("riftbound", ChaosRune, -60, 0.10);
        Point("riftbound", ChaosRune, -2, 0.09);
        Point("riftbound", ChaosRune, -60, 11.80, printing: "Foil");
        Point("riftbound", ChaosRune, -2, RuneFoilPrice, printing: "Foil");

        foreach (var (id, price) in new[] { (EarlyUp, 12.0), (EarlyDown, 20.0) })
        {
            Point("cyberpunk", id, -18, price * 1.1);
            Point("cyberpunk", id, -2, price);
        }
    }

    // ------------------------------------------------------------- predictions

    private static void Predictions(string dir, bool withShowcase)
    {
        using var db = new Db(DbPath(dir, "predictions.db"));
        const string forecastColumns =
            "game TEXT, product_id INTEGER, printing TEXT DEFAULT '', target TEXT, horizon TEXT, as_of TEXT, " +
            "base_price REAL, forecast_price REAL, low REAL, high REAL, ret REAL, ";
        db.Run($"CREATE TABLE forecasts ({forecastColumns}reason TEXT, confidence TEXT, scored_at TEXT, " +
               "anchor_date TEXT, PRIMARY KEY (game, product_id, printing, target, horizon))");
        db.Run($"CREATE TABLE forecast_archive ({forecastColumns}confidence TEXT, scored_at TEXT, " +
               "realized_price REAL, realized_ret REAL, realized_at TEXT, " +
               "PRIMARY KEY (game, product_id, printing, target, horizon, as_of))");
        db.Run("CREATE TABLE prerelease_estimates (game TEXT, product_id INTEGER, printing TEXT DEFAULT '', " +
               "release_date TEXT, as_of TEXT, predicted REAL, low REAL, high REAL, confidence TEXT, reason TEXT, " +
               "model_version TEXT, n_train INTEGER, val_sets INTEGER, val_miss_pct REAL, val_within50 REAL, " +
               "scored_at TEXT, PRIMARY KEY (game, product_id, printing))");
        db.Run("CREATE TABLE card_trends (game TEXT, grade TEXT, product_id INTEGER, latest_date TEXT, " +
               "latest_price REAL, pct_1w REAL, usd_1w REAL, pct_1m REAL, usd_1m REAL, pct_6m REAL, usd_6m REAL, " +
               "pct_1y REAL, usd_1y REAL, as_of TEXT)");
        db.Run("CREATE TABLE showcase (kind TEXT, game TEXT, product_id INTEGER, printing TEXT DEFAULT '', " +
               "slot TEXT, side TEXT, horizon TEXT, rank INTEGER, pct REAL, price REAL, sold INTEGER, decided_at TEXT)");
        db.Run("CREATE TABLE forecast_accuracy (game TEXT, target TEXT, horizon TEXT, n INTEGER, ret_mae REAL, " +
               "ret_bias REAL, band_hit_rate REAL, graded_through TEXT)");
        const string weekColumns = "week TEXT, n INTEGER, band_hit_rate REAL, ret_mae REAL, flat_mae REAL, " +
                                   "dir_n INTEGER, dir_hit_rate REAL, n10 INTEGER, band_hit_rate10 REAL, " +
                                   "ret_mae10 REAL, flat_mae10 REAL";
        db.Run($"CREATE TABLE forecast_accuracy_weekly ({weekColumns})");
        db.Run($"CREATE TABLE forecast_accuracy_weekly_early ({weekColumns})");
        db.Run("CREATE TABLE forecast_accuracy_monthly (game TEXT, target TEXT, horizon TEXT, month TEXT, n INTEGER, " +
               "ret_mae REAL, ret_bias REAL, band_hit_rate REAL, graded_through TEXT)");
        db.Run("CREATE TABLE reports (slug TEXT PRIMARY KEY, title TEXT, published_at TEXT, summary TEXT, " +
               "body_html TEXT, hero TEXT)");
        db.Run("CREATE TABLE articles (slug TEXT PRIMARY KEY, kind TEXT, game TEXT, set_name TEXT, focus TEXT, " +
               "title TEXT, published_at TEXT, summary TEXT, body_html TEXT, hero TEXT)");

        void Call(string game, int id, string horizon, double from, double to, string confidence = "med",
                  string printing = "", string target = "ungraded") =>
            db.Run("INSERT INTO forecasts VALUES ($0, $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, 'because', $11, $12, $13)",
                game, id, printing, target, horizon, Day(-9), from, to, to * 0.9, to * 1.1,
                Math.Log(to / from), confidence, Day(-1) + "T06:00:00+00:00", Day(-2));

        // Pokemon. Blastoise's calls were made at $100; the catalog shows $120.
        Call("pokemon", Alakazam, "1m", 40, 41);
        Call("pokemon", Alakazam, "6m", 40, 50);
        Call("pokemon", Alakazam, "12m", 40, 60);
        Call("pokemon", Alakazam, "6m", 200, 260, target: "psa10");
        Call("pokemon", Blastoise, "1m", 100, 100);
        Call("pokemon", Blastoise, "6m", 100, 110);
        Call("pokemon", Charizard, "1m", 400, 380);
        Call("pokemon", Charizard, "6m", 400, 380);
        Call("pokemon", Eevee, "launch1m", 2.5, 3.0, "low");
        Call("pokemon", Eevee, "12m", 2.5, 2.6);

        // Magic, one month out.
        Call("magic", RisingStar, "1m", 20, 24);
        Call("magic", RisingStar, "6m", 20, 30);
        Call("magic", FallingStar, "1m", 30, 24);
        Call("magic", BarelyUp, "1m", 50, 50.2);
        Call("magic", BarelyDown, "1m", 40, 39.8);
        Call("magic", FlatLine, "1m", 15, 15);
        Call("magic", StalePrice, "1m", 60, 90);
        Call("magic", PrizeCard, "1m", 100, 180);
        Call("magic", NoSalesLately, "1m", 25, 35);
        Call("magic", OutOfBand, "1m", 20, 50);
        Call("magic", ShakyCall, "1m", 80, 120, "low");

        // Chaos Rune: the Normal called flat, the Foil called down 15%.
        Call("riftbound", ChaosRune, "1m", 0.09, 0.09);
        Call("riftbound", ChaosRune, "1m", RuneFoilPrice, RuneFoilForecast, printing: "Foil");

        Call("cyberpunk", EarlyUp, "launch1m", 12, 15, "low");
        Call("cyberpunk", EarlyDown, "launch1m", 20, 18, "low");

        // The nightly past-change table, for Pokemon's Near Mint prices.
        void Trend(int id, double latest, double? pct1m, double? pct6m) =>
            db.Run("INSERT INTO card_trends (game, grade, product_id, latest_date, latest_price, pct_1m, usd_1m, " +
                   "pct_6m, usd_6m, as_of) VALUES ('pokemon', 'ungraded', $0, $1, $2, $3, $4, $5, $6, $7)",
                id, Day(-3), latest, pct1m, pct1m * latest / 100, pct6m, pct6m * latest / 100, Day(-1));
        Trend(Alakazam, 40, 2.0, 10.0);
        Trend(Blastoise, 120, -1.0, -20.0);
        Trend(Charizard, 400, 5.0, 50.0);
        Trend(Eevee, 2.5, null, null);      // a series with no trustworthy start: no number

        db.Run("INSERT INTO prerelease_estimates (game, product_id, release_date, as_of, predicted, low, high, " +
               "confidence, reason, val_miss_pct) VALUES ('pokemon', $0, $1, $2, 25.0, 10.0, 60.0, 'low', " +
               "'promos of this kind', 62.0)", Unpriced, Day(30), Day(-1));

        // The public scorecard: one month, Near Mint, is what the home page shows.
        void Score(string game, string target, string horizon, long n, double mae, double bias, double hit) =>
            db.Run("INSERT INTO forecast_accuracy VALUES ($0, $1, $2, $3, $4, $5, $6, $7)",
                game, target, horizon, n, mae, bias, hit, Day(-1));
        Score("pokemon", "ungraded", "1m", 1000, 0.10, 0.02, 0.80);
        Score("magic", "ungraded", "1m", 3000, 0.20, -0.01, 0.70);
        Score("pokemon", "psa10", "1m", 500, 0.30, 0.05, 0.60);
        Score("magic", "ungraded", "6m", 200, 0.40, 0.10, 0.50);
        Score("magic", "ungraded", "3m", 50, 0.50, 0.10, 0.40);   // a retired length
        db.Run("INSERT INTO forecast_accuracy_weekly (week, n, band_hit_rate, ret_mae, flat_mae) " +
               "VALUES ($0, 900, 0.78, 0.11, 0.12)", Day(-14));
        db.Run("INSERT INTO forecast_accuracy_weekly (week, n, band_hit_rate, ret_mae, flat_mae) " +
               "VALUES ($0, 950, 0.79, 0.10, 0.12)", Day(-7));

        void Article(string slug, string kind, string game, string day, string title) =>
            db.Run("INSERT INTO articles VALUES ($0, $1, $2, NULL, NULL, $3, $4, 'a summary', '<p>the body</p>', '{}')",
                slug, kind, game, title, day);
        Article("new-releases-pokemon-2026-12-05", "set", "pokemon", "2026-12-05", "Pokemon's new cards");
        Article("card-type-pokemon-sir-2026-11-29", "type", "pokemon", "2026-11-29", "Special Illustration Rares");
        Article("game-report-magic-2026-12-03", "game", "magic", "2026-12-03", "Magic's week");
        db.Run("INSERT INTO reports VALUES ('weekly-market-report-2026-12-04', 'The market, Dec 4', '2026-12-04', " +
               "'a summary', '<p>the report</p>', '{}')");
        db.Run("INSERT INTO reports VALUES ('weekly-market-report-2026-11-27', 'The market, Nov 27', '2026-11-27', " +
               "'a summary', '<p>the report</p>', '{}')");

        if (!withShowcase) return;

        // The nightly picks (pick_showcase.py). "expected" feeds the tiles and
        // the ticker: each game's own pick first, then the global ranking.
        void Pick(string kind, string game, int id, string slot, string side, string horizon, int rank,
                  double pct, double price, string printing = "") =>
            db.Run("INSERT INTO showcase VALUES ($0, $1, $2, $3, $4, $5, $6, $7, $8, $9, 5, $10)",
                kind, game, id, printing, slot, side, horizon, rank, pct, price, Day(0));
        Pick("expected", "riftbound", ChaosRune, "game", "down", "1m", 1, -14.9, RuneFoilPrice, "Foil");
        Pick("expected", "pokemon", Charizard, "game", "down", "1m", 2, -5.0, 400);
        Pick("expected", "pokemon", Alakazam, "global", "up", "1m", 3, 2.5, 40);
        Pick("expected", "magic", RisingStar, "global", "up", "1m", 4, 20.0, 20);
        // "featured" feeds the hero: a past move per window, with the forecast
        // of the matching length beside it.
        Pick("featured", "pokemon", Charizard, "1m", "up", "1m", 1, 5.0, 400);
        Pick("featured", "pokemon", Alakazam, "6m", "up", "6m", 2, 10.0, 40);
        Pick("featured", "cyberpunk", EarlyUp, "6m", "down", "6m", 3, -9.0, 12);
        Pick("featured", "cyberpunk", EarlyDown, "1m", "down", "1m", 4, -9.0, 20);
    }
}
