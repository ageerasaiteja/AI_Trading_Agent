import { inr } from '../lib/formatters.js';

function signedUsdt(value) {
  const abs = Math.abs(value);
  const digits = abs > 0 && abs < 0.0001 ? 6 : abs > 0 && abs < 0.01 ? 4 : 2;
  const amount = abs.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits });
  return `${value > 0 ? '+' : value < 0 ? '−' : ''}$${amount} USDT`;
}

export default function OrderPnl({ trade, currentPrice, usdInrRate }) {
  let value = null, kind = '';
  if (trade.realized_pnl != null) {
    value = Number(trade.realized_pnl);
    kind = 'Realized';
  } else if (trade.closed_at) {
    return <div className="order-pnl empty-pnl"><span className="order-pnl-label">Closed</span><strong>No exit fill</strong></div>;
  } else if (Number(trade.executed_qty) > 0 && currentPrice != null) {
    const average = Number(trade.average_entry || trade.entry_price);
    value = (Number(currentPrice) - average) * Number(trade.executed_qty);
    kind = 'Unrealized';
  }
  if (value == null || !Number.isFinite(value)) {
    return <div className="order-pnl empty-pnl"><span className="order-pnl-label">P&amp;L</span><strong>{trade.entry_status === 'FILLED' ? 'Updating fill…' : 'Awaiting fill'}</strong></div>;
  }
  const tone = value > 0 ? 'positive' : value < 0 ? 'negative' : 'neutral';
  const sign = value > 0 ? '+' : value < 0 ? '−' : '';
  return <div className={`order-pnl ${tone}`} aria-label={`${kind} ${value > 0 ? 'profit' : value < 0 ? 'loss' : 'break-even'}`}>
    <span className="order-pnl-label">{kind} {value > 0 ? 'profit' : value < 0 ? 'loss' : 'P&amp;L'}</span>
    <strong>{signedUsdt(value)}</strong>
    {usdInrRate != null && <span className="order-pnl-inr">{sign}{inr(Math.abs(value) * usdInrRate)}</span>}
    <small>Gross estimate · fees excluded</small>
    {trade.exit_price != null && <span className="order-pnl-exit">Exit ${Number(trade.exit_price).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</span>}
  </div>;
}
