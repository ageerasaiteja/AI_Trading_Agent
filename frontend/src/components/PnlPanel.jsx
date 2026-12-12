import { inr, usd } from '../lib/formatters.js';

function PnlPanel({ periods, rate, rateDate }) {
  const keys = [['today', 'Today', 'Since local midnight'], ['week', 'This week', 'Monday to now'], ['month', 'This month', 'Month to now'], ['total', 'Total', 'All recorded closed trades']];
  return <section className="card pnl-panel"><div className="section-heading pnl-heading"><div><h2>Realized P&amp;L</h2><div className="muted">Closed trade P&amp;L by exit time · {periods?.timezone || 'Asia/Kolkata'}</div></div><div className="muted">INR and USDT · after exit fills</div></div>
    <div className="pnl-grid">{keys.map(([key, title, note]) => { const value = Number(periods?.[key] || 0), sign = value > 0 ? '+' : value < 0 ? '−' : '', tone = value > 0 ? 'positive' : value < 0 ? 'negative' : ''; return <article className="pnl-tile" key={key}><div className="pnl-period">{title}</div><div className={`pnl-inr ${tone}`}>{rate == null ? 'INR unavailable' : `${sign}${inr(Math.abs(value) * rate)}`}</div><div className={`pnl-usdt ${tone}`}>{sign}${usd(Math.abs(value))} USDT</div><div className="pnl-meta">{note}</div></article>; })}</div>
    <div className="muted fx-note">{rate == null ? 'Gross realized P&L before fees · INR conversion unavailable.' : `Gross realized P&L before fees · INR uses the latest USD/INR reference rate (${rateDate || 'date unavailable'}).`}</div>
  </section>;
}

export default PnlPanel;
