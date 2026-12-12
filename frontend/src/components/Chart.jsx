import { useMemo, useState } from 'react';
import { fmtTime, usd } from '../lib/formatters.js';

function Chart({ rows }) {
  const [hours, setHours] = useState(72);
  const [hover, setHover] = useState(null);
  const data = useMemo(() => (Array.isArray(rows) ? rows : []).map((item) => ({ time: Date.parse(item.observed_at), price: Number(item.price) })).filter((item) => Number.isFinite(item.time) && Number.isFinite(item.price) && item.price > 0).sort((a, b) => a.time - b.time), [rows]);
  const end = data.length ? data[data.length - 1].time : Date.now(), period = hours * 3600000, start = end - period;
  const points = data.filter((point) => point.time >= start), prices = points.map((point) => point.price);
  const min = prices.length ? Math.min(...prices) : 0, max = prices.length ? Math.max(...prices) : 0, span = max - min, pad = span ? span * 0.09 : Math.max(max * 0.001, 1), yMin = min - pad, yMax = max + pad;
  const left = 72, right = 746, top = 20, bottom = 240, width = right - left, height = bottom - top;
  const xAt = (time) => left + Math.max(0, Math.min(1, (time - start) / period)) * width;
  const yAt = (price) => top + (yMax - price) / (yMax - yMin || 1) * height;
  const plotted = points.map((point) => ({ ...point, x: xAt(point.time), y: yAt(point.price) }));
  const groups = [];
  for (const point of plotted) { const group = groups[groups.length - 1]; if (!group || point.time - group[group.length - 1].time > 3 * 3600000) groups.push([point]); else group.push(point); }
  const linePath = groups.map((group) => group.map((point, i) => `${i ? 'L' : 'M'}${point.x.toFixed(2)} ${point.y.toFixed(2)}`).join(' ')).join(' ');
  const fillPath = groups.filter((group) => group.length > 1).map((group) => `${group.map((point, i) => `${i ? 'L' : 'M'}${point.x.toFixed(2)} ${point.y.toFixed(2)}`).join(' ')} L${group[group.length - 1].x.toFixed(2)} ${bottom} L${group[0].x.toFixed(2)} ${bottom} Z`).join(' ');
  const trend = points.length > 1 && points[points.length - 1].price >= points[0].price ? '#43d6a1' : '#fb7185';
  const change = points.length > 1 ? (points[points.length - 1].price / points[0].price - 1) * 100 : null;
  function onPointerMove(event) {
    if (!plotted.length) return;
    const rect = event.currentTarget.getBoundingClientRect(), cursorX = (event.clientX - rect.left) / rect.width * 760;
    setHover(plotted.reduce((best, point) => Math.abs(point.x - cursorX) < Math.abs(best.x - cursorX) ? point : best));
  }
  const xTicks = Array.from({ length: 5 }, (_, i) => { const time = start + period * i / 4; return { x: left + width * i / 4, label: new Date(time).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric' }) }; });
  return <section className="card panel chart-panel">
    <div className="section-heading chart-heading"><div><h2>BTCUSDT Futures price</h2><div className="muted">{points.length} hourly observations · {hours}h view</div></div><div className="chart-tools"><span className="chart-change" style={{ color: change == null ? 'var(--muted)' : trend }}>{change == null ? '—' : `${change >= 0 ? '+' : ''}${change.toFixed(2)}%`}</span>{[24, 72].map((range) => <button key={range} type="button" className={`range-button ${hours === range ? 'selected' : ''}`} aria-pressed={hours === range} onClick={() => { setHours(range); setHover(null); }}>{range}h</button>)}</div></div>
    <div className="chart-wrap"><svg className="price-chart" viewBox="0 0 760 290" role="img" aria-label="BTC price chart" onPointerMove={onPointerMove} onPointerLeave={() => setHover(null)}>
      <defs><linearGradient id="price-area" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor={trend} stopOpacity=".2"/><stop offset="1" stopColor={trend} stopOpacity="0"/></linearGradient></defs>
      {points.length > 0 && <>
        {Array.from({ length: 5 }, (_, i) => { const y = top + height * i / 4, price = yMax - (yMax - yMin) * i / 4; return <g key={`y-${i}`}><line x1={left} y1={y} x2={right} y2={y} className="chart-grid"/><text x={left - 10} y={y + 4} textAnchor="end" className="chart-label">${Number(price).toLocaleString(undefined, { maximumFractionDigits: 0 })}</text></g>; })}
        <line x1={left} y1={bottom} x2={right} y2={bottom} className="chart-axis"/>
        {xTicks.map((tick, i) => <g key={`x-${i}`}><line x1={tick.x} y1={top} x2={tick.x} y2={bottom} className="chart-grid faint"/><text x={tick.x} y={bottom + 24} textAnchor="middle" className="chart-label">{tick.label}</text></g>)}
        <path d={fillPath} fill="url(#price-area)"/><path d={linePath} fill="none" stroke={trend} strokeWidth="2.8" strokeLinecap="round" strokeLinejoin="round" vectorEffect="non-scaling-stroke"/>
        {plotted.map((point) => <circle key={point.time} cx={point.x} cy={point.y} r="2.2" fill={trend}><title>{new Date(point.time).toLocaleString()} · ${usd(point.price)}</title></circle>)}
        {hover && <><line x1={hover.x} x2={hover.x} y1={top} y2={bottom} className="crosshair"/><circle cx={hover.x} cy={hover.y} r="5" fill="#eef3fb" stroke={trend} strokeWidth="3"/></>}
      </>}
      {points.length === 0 && <text x="380" y="145" textAnchor="middle" className="chart-label">Waiting for hourly price observations…</text>}
      {points.length === 1 && <text x="380" y="145" textAnchor="middle" className="chart-label">More hourly data will build the chart.</text>}
    </svg>{hover && <div className="chart-tooltip" style={{ left: `${hover.x / 760 * 100}%`, top: `${hover.y / 290 * 100}%` }}>{new Date(hover.time).toLocaleString()}<br/><strong>${usd(hover.price)} USDT</strong></div>}</div>
    <div className="muted chart-caption">Hourly BTC/USDT observations · tap or move over the chart for exact values.</div>
  </section>;
}

export default Chart;
