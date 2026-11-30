import { PROMO, promoLive } from "../../../lib/promo";
import { trackPromoClick } from "../../../lib/pageview";

// The site's one TCGplayer banner (see lib/promo.ts). Renders nothing once
// a banner with an end date has passed it.
export default function TcgPromo() {
    if (!promoLive()) return null;
    return (
        <aside className="tcg-promo container" aria-label="Advertisement">
            <span className="tcg-promo__tag mono">Advertisement</span>
            <a href={PROMO.href} target="_blank" rel="sponsored noopener"
                title="TCGplayer (affiliate link; CardStock may earn a commission)"
                onClick={() => trackPromoClick(PROMO.id)}
                onAuxClick={e => { if (e.button === 1) trackPromoClick(PROMO.id); }}>
                <picture>
                    <source media="(max-width: 600px)" srcSet={PROMO.narrow.src}
                        width={PROMO.narrow.width} height={PROMO.narrow.height} />
                    <img src={PROMO.wide.src} width={PROMO.wide.width} height={PROMO.wide.height}
                        loading="lazy" decoding="async" alt={PROMO.alt} />
                </picture>
            </a>
        </aside>
    );
}
