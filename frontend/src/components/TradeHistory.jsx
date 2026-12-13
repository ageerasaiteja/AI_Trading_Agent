import { useState } from 'react';
import Status from './Status.jsx';
import { errorMessage, fmtTime, getCsrf, usd } from '../lib/formatters.js';

function TradeHistory({ trades, markPrice, refresh }) {
  const [closingTradeId, setClosingTradeId] = useState(null);

  async function cancelEntry(id) {
    if (!window.confirm('Cancel this pending Binance Demo entry order?')) return;
    try {
      const response = await fetch(`/api/trades/${encodeURIComponent(id)}/cancel-entry`, {
        method: 'POST', headers: { 'X-CSRF-Token': getCsrf() },
      });
      if (response.status === 401) { window.location.assign('/login'); return; }
      if (!response.ok) throw new Error(await errorMessage(response));
      await refresh();
    } catch (err) { window.alert(err.message); }
  }

  function unrealizedPnl(trade) {
    const quantity = Number(trade.executed_qty || 0);
    const entry = Number(trade.average_entry || trade.entry_price);
    const mark = Number(markPrice);
    if (trade.market_type !== 'FUTURES' || trade.closed_at || quantity <= 0 || markPrice == null || !Number.isFinite(mark) || !Number.isFinite(entry)) return null;
    return (trade.side === 'SHORT' ? entry - mark : mark - entry) * quantity;
  }

  async function closeTrade(trade, pnl) {
    const estimate = pnl == null ? 'Current unrealized P&L is unavailable.' : `Current gross unrealized P&L is ${pnl > 0 ? '+' : pnl < 0 ? '−' : ''}$${usd(Math.abs(pnl))} USDT.`;
    if (!window.confirm(`Close this ${trade.side} Futures Demo position at market? ${estimate} The final fill and realized P&L may differ.`)) return;
    setClosingTradeId(trade.trade_id);
    try {
      const response = await fetch(`/api/trades/${encodeURIComponent(trade.trade_id)}/close`, {
        method: 'POST', headers: { 'X-CSRF-Token': getCsrf() },
      });
      if (response.status === 401) { window.location.assign('/login'); return; }
      if (!response.ok) throw new Error(await errorMessage(response));
      await refresh();
    } catch (err) { window.alert(err.message); }
    finally { setClosingTradeId(null); }
  }

  return <section className="card panel history-panel">
    <div className="section-heading"><h2>Demo orders &amp; outcomes</h2><button className="button" onClick={refresh}>Refresh</button></div>
    <div className="table-scroll"><table className="history-table">
      <thead><tr><th>Created</th><th>Direction</th><th>Avg. fill / limit</th><th>Notional USDT</th><th>Live P&amp;L USDT</th><th>Stop</th><th>Take profit</th><th>Qty BTC</th><th>Entry status</th><th>Exit protection</th><th>Exit / realized P&amp;L</th><th>Action</th></tr></thead>
      <tbody>{trades.length ? trades.map((trade) => {
        const pnl = unrealizedPnl(trade);
        const filledQty = Number(trade.executed_qty || 0);
        const filledNotional = filledQty > 0
          ? filledQty * Number(trade.average_entry || trade.entry_price)
          : null;
        const requestedNotional = Number(trade.investment_usdt || Number(trade.quantity) * Number(trade.entry_price));
        const partialRemainderCanceled = trade.entry_status === 'CANCELED'
          && filledQty > 0 && filledQty + 1e-10 < Number(trade.quantity);
        const entryStatusLabel = partialRemainderCanceled
          ? 'PARTIAL · REMAINDER CANCELED'
          : trade.entry_status;
        const canClose = trade.market_type === 'FUTURES' && !trade.closed_at && Number(trade.executed_qty) > 0 && trade.protection_status === 'ACTIVE';
        const pendingEntry = trade.market_type === 'FUTURES' && ['NEW', 'PARTIALLY_FILLED', 'SUBMITTING', 'UNKNOWN'].includes(trade.entry_status);
        const pendingClose = ['SUBMITTING', 'UNKNOWN', 'NEW', 'PARTIALLY_FILLED'].includes(trade.exit_status);
        return <tr key={trade.trade_id}>
          <td data-label="Created">{fmtTime(trade.created_at)}</td>
          <td data-label="Direction"><Status value={trade.side === 'SHORT' ? 'SHORT' : 'LONG'}/><span className="cell-note">{trade.market_type === 'FUTURES' ? 'Futures · 1×' : 'Archived legacy record'}</span></td>
          <td data-label="Average fill / limit">${usd(trade.average_entry || trade.entry_price)}{trade.average_entry && <span className="cell-note">Limit ${usd(trade.entry_price)}</span>}{trade.entry_status === 'NEW' && trade.entry_expires_at && <span className="cell-note">Expires {fmtTime(trade.entry_expires_at)}</span>}</td>
          <td data-label="Position notional">${usd(filledNotional ?? requestedNotional)}<span className="cell-note">{filledQty > 0 ? `Filled · requested $${usd(requestedNotional)}` : 'Requested notional'}</span></td>
          <td data-label="Live P&L USDT">{pnl == null ? '—' : <><span className={pnl > 0 ? 'positive' : pnl < 0 ? 'negative' : ''}>{pnl > 0 ? '+' : pnl < 0 ? '−' : ''}${usd(Math.abs(pnl))}</span><span className="cell-note">Mark ${usd(markPrice)}</span></>}</td>
          <td data-label="Stop loss">${usd(trade.stop_loss_price)} <span className="cell-note">({Number(trade.stop_loss_pct || 0).toFixed(3)}%){trade.market_type === 'FUTURES' ? ' · mark price' : ''}</span></td>
          <td data-label="Take profit">${usd(trade.take_profit_price)}</td>
          <td data-label="Quantity">{filledQty > 0 ? `${filledQty.toFixed(6)} filled` : `${Number(trade.quantity).toFixed(6)} requested`} BTC{filledQty > 0 && filledQty < Number(trade.quantity) && <span className="cell-note">of {Number(trade.quantity).toFixed(6)} BTC</span>}</td>
          <td data-label="Entry status"><Status value={entryStatusLabel}/>{trade.entry_status === 'PARTIALLY_FILLED' && <span className="cell-note">Waiting for the remainder before canceling it</span>}</td>
          <td data-label="Exit protection"><Status value={trade.protection_status}/>{trade.last_error && <span className="cell-error" title={trade.last_error}>{trade.last_error}</span>}</td>
          <td data-label="Exit / realized P&L">{trade.exit_price ? <>{`$${usd(trade.exit_price)} / `}<span className={Number(trade.realized_pnl) >= 0 ? 'positive' : 'negative'}>${usd(trade.realized_pnl)}</span></> : '—'}</td>
          <td data-label="Action">{canClose && !pendingClose ? <button className="button danger small-button" disabled={closingTradeId === trade.trade_id} onClick={() => closeTrade(trade, pnl)}>{closingTradeId === trade.trade_id ? 'Closing…' : 'Close trade'}</button> : pendingClose ? <span className="cell-note">Close pending</span> : pendingEntry ? <button className="button danger small-button" onClick={() => cancelEntry(trade.trade_id)}>Cancel entry</button> : '—'}</td>
        </tr>;
      }) : <tr><td className="empty-cell" colSpan="12">No demo orders yet.</td></tr>}</tbody>
    </table></div>
  </section>;
}

export default TradeHistory;
