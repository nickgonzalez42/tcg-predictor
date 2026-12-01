import { Link, useNavigate } from "react-router-dom";
import type { Card } from "../../app/models/card";
import { currencyFormat, gameKey, shortDate } from "../../lib/util";
import { TREND_FCST } from "./sortOptions";
import ChangePill from "../../app/shared/components/ChangePill";
import Sparkline from "../../app/shared/components/Sparkline";
import TrackButton from "../watchlist/TrackButton";
import QuickAdd from "../watchlist/QuickAdd";
import { tierLabel } from "../watchlist/grades";
import CardThumbCell from "../../app/shared/components/CardThumbCell";
import PredictedPrice from "../../app/shared/components/PredictedPrice";
import { isUpcoming, releaseLabel } from "../../lib/release";

type Props = {
    cards: Card[]
    ownGrade?: string   // selected price tier ('' = ungraded); quick "Own" adds at this tier
    quick?: boolean     // quick-add mode: one-click +1 strip
    trend?: string      // selected 1w|1m|6m|1y window (drives both change columns)
}

// Screener-style rows view of the catalog. Row click opens the card; the
// action buttons live in their own cell and don't bubble.
export default function CardTable({ cards, ownGrade, trend, quick }: Props) {
    const navigate = useNavigate();
    const period = (trend ?? '1m').toLowerCase();
    // Header follows the rows: under a forecast sort the API returns that
    // horizon's forecast (fcstHorizon), which need not be the trend window's.
    const HZ_LABEL: Record<string, string> = { '1m': '1M', '6m': '6M', '12m': '1Y', 'launch1m': 'EARLY' };
    const rowHz = cards.find(c => c.fcstHorizon)?.fcstHorizon;
    const fcstLabel = (rowHz && HZ_LABEL[rowHz]) ?? TREND_FCST[period] ?? '1Y';

    return (
        <div className="screener-wrap full-span">
            <table className="screener">
                <thead>
                    <tr>
                        <th aria-label="Card image" />
                        <th>Card</th>
                        <th>Set / Rarity</th>
                        <th className="screener__num">
                            {tierLabel(ownGrade)} price
                        </th>
                        <th className="screener__mid"
                            title="Our forecast for the window the 1M / 6M / 1Y chips select">
                            {fcstLabel === 'EARLY' ? 'Early call' : `Next ${fcstLabel}`}
                        </th>
                        <th className="screener__mid" title="How the price really moved over the selected window">
                            Past {period.toUpperCase()}
                        </th>
                        <th aria-label="Actions" />
                    </tr>
                </thead>
                <tbody>
                    {cards.map(card => {
                        // Forecast % over the horizon the trend buttons snapped to
                        // (fcstTo follows the selected 1M/6M/1Y window).
                        const fcstPct = card.fcstTo != null && card.price
                            ? (card.fcstTo / card.price - 1) * 100 : undefined;
                        // Carry a selected printing into the card page (2026-10-20).
                        const detailPath = `/catalog/${gameKey(card.game)}/${card.id}`
                            + (card.selectedPrinting
                                ? `?printing=${encodeURIComponent(card.selectedPrinting)}` : '');
                        return (
                            <tr key={card.id} className="screener__row" onClick={() => navigate(detailPath)}>
                                <CardThumbCell card={card} />
                                <td>
                                    {/* Real link so the card is reachable by keyboard;
                                        row onClick stays as a mouse convenience. */}
                                    <Link className="screener__name" to={detailPath}
                                        onClick={e => e.stopPropagation()}>
                                        {card.name}
                                    </Link>
                                </td>
                                <td><span className="mono">{[card.setName, card.rarity, card.selectedPrinting].filter(Boolean).join(' · ')}</span></td>
                                {/* Pre-release rows (2026-10-10): the predicted launch price
                                    stands in for the market price; nothing to forecast or
                                    chart until the card trades. */}
                                <td className="screener__num screener__price">
                                    {card.isPrerelease ? (
                                        <PredictedPrice compact price={card.predictedPrice}
                                            low={card.predictedLow} high={card.predictedHigh} />
                                    ) : card.price != null ? currencyFormat(card.price) : 'n/a'}
                                    {!card.isPrerelease && card.priceAsOf && (
                                        <div className="mono price-asof">{shortDate(card.priceAsOf)}</div>
                                    )}
                                </td>
                                <td className="screener__mid">
                                    {card.isPrerelease
                                        ? <span className="mono screener__muted" title="No forecast until the card has a market price">
                                            {isUpcoming(card.releaseDate) ? 'pre-release' : 'awaiting sales'}
                                          </span>
                                        : <>
                                            <ChangePill value={fcstPct} title={fcstLabel === 'EARLY' ? 'Our early estimate' : `Our ${fcstLabel} forecast`} />
                                            {card.fcstHorizon === 'launch1m' && (
                                                <span className="early-badge"
                                                    title="Early estimate: this card is too new for our usual forecast, so this is a first guess from its set, rarity, art and the recent drift of cards like it. Good for comparing new cards, rough as a price.">
                                                    EARLY
                                                </span>
                                            )}
                                          </>}
                                </td>
                                <td className="screener__mid">
                                    {card.isPrerelease
                                        ? <span className="mono screener__muted">{releaseLabel(card.releaseDate, true) || 'n/a'}</span>
                                        : <Sparkline points={card.sparkline} />}
                                </td>
                                <td className="screener__actions" onClick={e => e.stopPropagation()}>
                                    {quick
                                        ? <QuickAdd game={gameKey(card.game)} productId={card.id} grade={ownGrade} />
                                        : <TrackButton game={gameKey(card.game)} productId={card.id} ownGrade={ownGrade} compact />}
                                </td>
                            </tr>
                        );
                    })}
                </tbody>
            </table>
        </div>
    );
}
