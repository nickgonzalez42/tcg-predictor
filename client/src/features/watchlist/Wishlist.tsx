import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useAppDispatch, useAppSelector } from "../../app/store/store";
import {
    useFetchTrackedCardsQuery,
    useRemoveFromWatchlistMutation,
} from "./watchlistApi";
import OwnItModal from "./OwnItModal";
import BuyTcgLink from "../../app/shared/components/BuyTcgLink";
import { wishlistParamsSlice } from "./trackedParamsSlice";
import { tierLabel } from "./grades";
import { trackedSortGroups, TREND_FCST } from "../catalog/sortOptions";
import AppPagination from "../../app/shared/components/AppPagination";
import CardThumbCell from "../../app/shared/components/CardThumbCell";
import TrackedFilters from "./TrackedFilters";
import ChangePill from "../../app/shared/components/ChangePill";
import Sparkline from "../../app/shared/components/Sparkline";
import { currencyFormat, gameKey, shortDate } from "../../lib/util";
import CardLoader from "../../app/shared/components/CardLoader";
import UpdatingList from "../../app/shared/components/UpdatingList";
import type { Card } from "../../app/models/card";
import { usePageMeta } from "../../lib/usePageMeta";


// One watched card, laid out like a catalog screener row: row click opens the
// card; the action cells are interactive and don't bubble.
function WishRow({ card, ownGrade, fcstLabel }: { card: Card; ownGrade: string; fcstLabel: string }) {
    const navigate = useNavigate();
    const [remove, { isLoading: removing }] = useRemoveFromWatchlistMutation();
    // "Own it" opens a modal for the copy's details; on success the modal adds
    // it to the portfolio and removes this row from the watchlist.
    const [showOwn, setShowOwn] = useState(false);

    const game = gameKey(card.game);
    const detailPath = `/catalog/${game}/${card.id}`;
    const sincePct = card.watchedAtPrice && card.price != null
        ? (card.price / card.watchedAtPrice - 1) * 100
        : null;
    // Forecast % over the horizon the trend buttons snapped to (as on catalog).
    const fcstPct = card.fcstTo != null && card.price
        ? (card.fcstTo / card.price - 1) * 100 : undefined;

    return (
        <tr className="screener__row" onClick={() => navigate(detailPath)}>
            <CardThumbCell card={card} />
            <td>
                {/* Real link so the card is reachable by keyboard; row onClick
                    stays as a mouse convenience. */}
                <Link className="screener__name" to={detailPath}
                    onClick={e => e.stopPropagation()}>
                    {card.name}
                </Link>
                {/* Below 1024px the Set / Rarity column goes and its line
                    sits here, as in the positions table (Wishlist.css). */}
                <div className="mono screener__set-inline">{[card.setName, card.rarity].filter(Boolean).join(' · ')}</div>
            </td>
            <td className="screener__set-col"><span className="mono">{[card.setName, card.rarity].filter(Boolean).join(' · ')}</span></td>
            <td className="screener__mid">
                <span className="mono">{card.watchedSince ? shortDate(card.watchedSince) : 'n/a'}</span>
            </td>
            <td className="screener__num">{card.watchedAtPrice != null ? currencyFormat(card.watchedAtPrice) : 'n/a'}</td>
            <td className="screener__num screener__price">
                {card.price != null ? currencyFormat(card.price) : 'n/a'}
                {card.priceAsOf && <div className="mono price-asof">{shortDate(card.priceAsOf)}</div>}
            </td>
            <td className="screener__mid">
                {sincePct != null ? <ChangePill value={sincePct} title="Change since added" /> : <span className="mono">n/a</span>}
            </td>
            <td className="screener__mid"><ChangePill value={fcstPct} title={`Our ${fcstLabel} forecast`} /></td>
            <td className="screener__mid"><Sparkline points={card.sparkline} /></td>
            <td className="screener__actions" onClick={e => e.stopPropagation()}>
                <BuyTcgLink productId={card.id} />
                <button className="btn btn--outline"
                    onClick={() => setShowOwn(true)} title="Add to your portfolio">
                    ＋ Own it
                </button>
                <button className="star-btn" disabled={removing} title="Remove from watchlist"
                    onClick={() => remove({ game, productId: card.id, kind: 'wishlist' })}>
                    ★
                </button>
                {showOwn && (
                    <OwnItModal card={card} game={game} defaultGrade={ownGrade}
                        onClose={() => setShowOwn(false)} />
                )}
            </td>
        </tr>
    );
}

export default function Wishlist() {
    usePageMeta("Watchlist");
    const { setPageNumber, setTrend } = wishlistParamsSlice.actions;
    const params = useAppSelector(state => state.wishlistParams);
    const dispatch = useAppDispatch();

    const { data, currentData, isLoading, isFetching } = useFetchTrackedCardsQuery({ kind: 'wishlist', ...params });
    // New filters, sort or page: the old rows stay up, dimmed, until the new ones land.
    const updating = isFetching && !currentData;
    // The selected price tier IS the condition vocabulary here: '' = Ungraded.
    // Owning a card at '' creates an unspecified-condition copy (priced ungraded).
    const ownGrade = params.grade ?? '';
    const totalCount = data?.pagination?.totalCount;
    // Same window mechanics as catalog row view: the tabs drive the sparkline,
    // the Past column and the forecast column's mapped horizon.
    const period = (params.trend ?? '1m').toLowerCase();
    const fcstLabel = TREND_FCST[period] ?? '1Y';

    return (
        <div className="full-span">
            <div className="table-head">
                <h2 className="table-head__title">
                    Watchlist{totalCount != null && (
                        <span className="est-note"> · {totalCount} card{totalCount === 1 ? '' : 's'} watched</span>
                    )}
                </h2>
                <div className="range-tabs" role="group" aria-label="Trend period"
                    title="Window for the trend line and price movement (price data updates monthly)">
                    {(['1m', '6m', '1y'] as const).map(t => (
                        <button key={t}
                            className={`btn btn--outline range-tab${period === t ? ' btn--active' : ''}`}
                            onClick={() => dispatch(setTrend(t))}
                            aria-pressed={period === t}
                        >
                            {t.toUpperCase()}
                        </button>
                    ))}
                </div>
            </div>

            <TrackedFilters params={params} actions={wishlistParamsSlice.actions}
                sortGroups={trackedSortGroups} />

            {isLoading ? (
                <CardLoader />
            ) : data && data.items.length > 0 ? (
                <UpdatingList updating={updating}>
                    <div className="screener-wrap">
                        <table className="screener screener--watch">
                            <thead>
                                <tr>
                                    <th aria-label="Card image" />
                                    <th>Card</th>
                                    <th className="screener__set-col">Set / Rarity</th>
                                    <th className="screener__mid">Watching since</th>
                                    <th className="screener__num">Watching at</th>
                                    <th className="screener__num">
                                        {tierLabel(ownGrade)} price
                                    </th>
                                    <th className="screener__mid">Since added</th>
                                    <th className="screener__mid"
                                        title="Our forecast for the same stretch of time as the trend chips">
                                        Next {fcstLabel}
                                    </th>
                                    <th className="screener__mid" title="Actual price history over the selected window">
                                        Past {period.toUpperCase()}
                                    </th>
                                    <th aria-label="Actions" />
                                </tr>
                            </thead>
                            <tbody>
                                {data.items.map(card => (
                                    <WishRow card={card} ownGrade={ownGrade} fcstLabel={fcstLabel} key={card.id} />
                                ))}
                            </tbody>
                        </table>
                    </div>
                    <AppPagination
                        metadata={data.pagination}
                        onPageChange={(page: number) => dispatch(setPageNumber(page))}
                    />
                </UpdatingList>
            ) : (
                <p className="est-note">
                    No cards on your watchlist yet. Browse the <Link to="/catalog">catalog</Link> and
                    tap "☆ Watchlist" on any card.
                </p>
            )}
        </div>
    );
}
