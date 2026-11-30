// The one TCGplayer banner the site shows (above the footer links on every
// page, and under the closing block of the static report and article pages:
// pipeline/static_nav.py carries the same values, change both together).
//
// 2026-11-30: TCGplayer's evergreen "TCGplayer Banner" creatives, the 728x90
// leaderboard and the 300x50 for phones. They took the place of the Cyber
// Weekend banner (2026-11-20, user: a low-key spot, off after 11/30) when
// that sale ended. The images are our own copies in public/promo, byte for
// byte as TCGplayer's ad server gives them, so no request leaves for an ad
// server until someone clicks; the link is the leaderboard's Impact tracking
// link. The full list of creatives TCGplayer offers this account is kept
// beside the pipeline data: one-piece/ml_data/tcgplayer_ads/.
//
// A creative for a sale sets `until` and the banner removes itself then,
// whether or not anyone remembers to take it out. null: no end date.
type Creative = { src: string; width: number; height: number };   // the size it is shown at

export const PROMO: {
    id: string; href: string; wide: Creative; narrow: Creative; alt: string; until: number | null;
} = {
    id: "tcg",
    href: "https://partner.tcgplayer.com/c/7852100/3086916/21018",
    wide: { src: "/promo/tcgplayer-728x90.jpg", width: 728, height: 90 },     // the file is 1456 x 180
    narrow: { src: "/promo/tcgplayer-300x50.jpg", width: 300, height: 50 },   // 600 x 100, phones
    alt: "Shop trading cards on TCGplayer",
    until: null,
};

export function promoLive(now: number = Date.now()): boolean {
    return !!PROMO.href && (PROMO.until === null || now < PROMO.until);
}
