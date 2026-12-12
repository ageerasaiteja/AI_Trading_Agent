import Status from './Status.jsx';
import { errorMessage, fmtTime, getCsrf, usd } from '../lib/formatters.js';

function TradeHistory({ trades, refresh }) {
  async function cancelEntry(id) {
    if (!window.confirm('Cancel this pending Binance Demo entry order?')) return;
    try { const response = await fetch(`/api/trades/${encodeURIComponent(id)}/cancel-entry`, { method: 'POST', headers: { 'X-CSRF-Token': getCsrf() } }); if (response.status === 401) { window.location.assign('/login'); return; } if (!response.ok) throw new Error(await errorMessage(response)); await refresh(); }
    catch (err) { window.alert(err.message); }
  }
  return <section className="card panel history-panel"><div className="section-heading"><h2>Demo orders &amp; outcomes</h2><button className="button" onClick={refresh}>Refresh</button></div><div className="table-scroll"><table className="history-table"><thead><tr><th>Created</th><th>Direction</th><th>Avg. fill / limit</th><th>Notional USDT</th><th>Stop</th><th>Take profit</th><th>Qty BTC</th><th>Entry status</th><th>Exit protection</th><th>Exit / P&amp;L</th><th>Action</th></tr></thead>
    <tbody>{trades.length ? trades.map((trade) => <tr key={trade.trade_id}>
      <td data-label="Created">{fmtTime(trade.created_at)}</td><td data-label="Direction"><Status value={trade.side === 'SHORT' ? 'SHORT' : 'LONG'}/><span className="cell-note">{trade.market_type === 'FUTURES' ? 'Futures · 1×' : 'Historical Spot'}</span></td><td data-label="Average fill / limit">${usd(trade.average_entry || trade.entry_price)}{trade.average_entry && <span className="cell-note">Limit ${usd(trade.entry_price)}</span>}{trade.entry_status === 'NEW' && trade.entry_expires_at && <span className="cell-note">Expires {fmtTime(trade.entry_expires_at)}</span>}</td>
      <td data-label="Position notional">${usd(trade.investment_usdt || Number(trade.quantity) * Number(trade.entry_price))}</td><td data-label="Stop loss">${usd(trade.stop_loss_price)} <span className="cell-note">({Number(trade.stop_loss_pct || 0).toFixed(3)}%){trade.market_type === 'FUTURES' ? ' · mark price' : ''}</span></td>
      <td data-label="Take profit">${usd(trade.take_profit_price)}</td><td data-label="Quantity">{Number(trade.quantity).toFixed(6)} BTC</td><td data-label="Entry status"><Status value={trade.entry_status}/></td>
      <td data-label="Exit protection"><Status value={trade.protection_status}/>{trade.last_error && <span className="cell-error" title={trade.last_error}>{trade.last_error}</span>}</td>
      <td data-label="Exit / realized P&L">{trade.exit_price ? <>{`$${usd(trade.exit_price)} / `}<span className={Number(trade.realized_pnl) >= 0 ? 'positive' : 'negative'}>${usd(trade.realized_pnl)}</span></> : '—'}</td>
      <td data-label="Action">{['NEW', 'PARTIALLY_FILLED', 'SUBMITTING', 'UNKNOWN'].includes(trade.entry_status) && <button className="button danger small-button" onClick={() => cancelEntry(trade.trade_id)}>Cancel entry</button>}</td>
    </tr>) : <tr><td className="empty-cell" colSpan="11">No demo orders yet.</td></tr>}</tbody></table></div></section>;
}

export default TradeHistory;
