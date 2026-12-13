import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Chart from '../components/Chart.jsx';
import Metric from '../components/Metric.jsx';
import NewsPanel from '../components/NewsPanel.jsx';
import PnlPanel from '../components/PnlPanel.jsx';
import TradeHistory from '../components/TradeHistory.jsx';
import { fmtTime, getCsrf, inr, usd } from '../lib/formatters.js';
import { parseTradeToken } from '../lib/tradeToken.js';

function Dashboard() {
  const [data, setData] = useState(null), [loadError, setLoadError] = useState('');
  const [liveMarket, setLiveMarket] = useState(null), [livePriceError, setLivePriceError] = useState('');
  const [socketState, setSocketState] = useState('connecting');
  const socketRef = useRef(null);
  const [form, setForm] = useState({ direction: 'LONG', entry: '', amount: '', stop: '', target: '', expiryMinutes: '60', confirm: false });
  const [tradeToken, setTradeToken] = useState(''), [tokenStatus, setTokenStatus] = useState('');
  const [formMessage, setFormMessage] = useState(''), [submitting, setSubmitting] = useState(false);
  const [usdInrRate, setUsdInrRate] = useState(null), [usdInrDate, setUsdInrDate] = useState(null);
  const refresh = useCallback(() => {
    const socket = socketRef.current;
    if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: 'refresh' }));
  }, []);
  const refreshFxRate = useCallback(async () => {
    try { const response = await fetch('https://open-rates.currencyfreaks.com/rates?base=USD', { cache: 'no-store' }); if (!response.ok) throw new Error(`HTTP ${response.status}`); const body = await response.json(), rate = Number(body.rates?.INR); if (!Number.isFinite(rate) || rate <= 0) throw new Error('INR rate missing'); setUsdInrRate(rate); setUsdInrDate(body.date || 'date unavailable'); }
    catch { setUsdInrRate(null); setUsdInrDate(null); }
  }, []);
  useEffect(() => {
    refreshFxRate();
    const fxTimer = window.setInterval(refreshFxRate, 6 * 60 * 60 * 1000);
    let stopped = false, retryTimer, retryDelay = 1000;
    function connect() {
      if (stopped) return;
      setSocketState('connecting');
      const scheme = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const socket = new WebSocket(`${scheme}//${window.location.host}/api/ws`);
      socketRef.current = socket;
      socket.onopen = () => { retryDelay = 1000; setSocketState('connected'); setLoadError(''); };
      socket.onmessage = (event) => {
        try {
          const message = JSON.parse(event.data);
          if (message.type === 'auth_error') { window.location.assign('/login'); return; }
          if (message.type === 'dashboard') { setData(message.data); setLoadError(''); }
          else if (message.type === 'market_price') { setLiveMarket(message.data); setLivePriceError(''); }
          else if (message.type === 'news') setData((previous) => previous ? { ...previous, news: message.data } : previous);
          else if (message.type === 'collector_error') setLivePriceError(message.data?.message || 'Collector temporarily unavailable');
        } catch { setLoadError('Received an invalid dashboard update.'); }
      };
      socket.onerror = () => setSocketState('reconnecting');
      socket.onclose = (event) => {
        if (stopped) return;
        if (event.code === 4401) { window.location.assign('/login'); return; }
        setSocketState('reconnecting');
        if (event.code === 4429) { retryDelay = Math.max(retryDelay, 30000); setLoadError('Dashboard connection limit reached; retrying shortly…'); }
        else setLoadError('Dashboard connection lost; reconnecting…');
        retryTimer = window.setTimeout(connect, retryDelay);
        retryDelay = Math.min(retryDelay * 2, 30000);
      };
    }
    connect();
    return () => {
      stopped = true;
      window.clearInterval(fxTimer);
      window.clearTimeout(retryTimer);
      socketRef.current?.close();
      socketRef.current = null;
    };
  }, [refreshFxRate]);

  const market = { ...(data?.market_data || {}), ...(liveMarket || {}) }, summary = data?.summary || {}, configured = Boolean(data?.demo_api_configured), stream = data?.order_stream || {};
  const entry = Number(form.entry), amount = Number(form.amount), stop = Number(form.stop), target = Number(form.target), estimatedQty = entry > 0 && amount > 0 ? amount / entry : 0;
  let stopDistance = null;
  if (entry > 0 && stop > 0) {
    if (form.direction === 'LONG' && stop < entry) stopDistance = (entry - stop) / entry * 100;
    if (form.direction === 'SHORT' && stop > entry) stopDistance = (stop - entry) / entry * 100;
  }
  const stopValid = stopDistance != null && stopDistance <= 0.5 + 1e-12;
  const validGeometry = form.direction === 'LONG' ? stop < entry && target > entry : target < entry && stop > entry;
  const riskMessage = stopDistance == null ? `For ${form.direction}, set the stop ${form.direction === 'LONG' ? 'below' : 'above'} entry; maximum distance is 0.5%.` : `Stop distance: ${stopDistance.toFixed(6)}% (maximum 0.500000%)`;
  const estimate = useMemo(() => { if (!(estimatedQty > 0 && stop > 0 && target > 0 && validGeometry)) return null; return { loss: estimatedQty * Math.abs(entry - stop), profit: estimatedQty * Math.abs(target - entry) }; }, [estimatedQty, stop, target, entry, validGeometry]);
  async function logout() { try { await fetch('/api/logout', { method: 'POST', headers: { 'X-CSRF-Token': getCsrf() } }); } finally { window.location.assign('/login'); } }
  function updateField(name, value) { if (['entry', 'stop', 'target'].includes(name)) value = value.replace(/,/g, ''); setForm((previous) => ({ ...previous, [name]: value })); }
  function selectDirection(direction) {
    if (direction === form.direction) return;
    setForm((previous) => ({ ...previous, direction, stop: '', target: '', confirm: false }));
    setTradeToken(''); setTokenStatus('');
    setFormMessage('');
  }
  function updateTradeToken(value) {
    setTradeToken(value);
    if (!value.trim()) { setTokenStatus(''); return; }
    if (value.trim().split('|').length < 5) { setTokenStatus(''); return; }
    try {
      const parsed = parseTradeToken(value);
      setForm((previous) => ({ ...previous, ...parsed, confirm: false }));
      setTokenStatus(`Applied ${parsed.direction} levels. Enter your amount and review the order.`);
      setFormMessage('');
    } catch (error) { setTokenStatus(error.message); }
  }
  async function submitTrade(event) {
    event.preventDefault(); setSubmitting(true); setFormMessage('Submitting to Binance Demo…');
    try {
      const response = await fetch('/api/trades', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': getCsrf() }, body: JSON.stringify({ direction: form.direction, entry_price: form.entry, investment_usdt: form.amount, stop_loss_price: form.stop, take_profit_price: form.target, entry_expiry_minutes: Number(form.expiryMinutes) }) });
      if (response.status === 401) { window.location.assign('/login'); return; }
      const body = await response.json(); if (!response.ok) throw new Error(body.detail || 'Order rejected');
      setFormMessage(`Futures Demo ${form.direction.toLowerCase()} entry status: ${body.trade.entry_status}`); setForm({ direction: 'LONG', entry: '', amount: '', stop: '', target: '', expiryMinutes: '60', confirm: false }); setTradeToken(''); setTokenStatus(''); await refresh();
    } catch (err) { setFormMessage(err.message); } finally { setSubmitting(false); refresh(); }
  }
  const inrOutcome = (value) => usdInrRate == null ? `$${usd(value)} / INR rate loading` : `$${usd(value)} / ${inr(value * usdInrRate)}`;
  const openPnl = summary.unrealized_pnl_usdt;

  return <><header className="topbar"><div className="brand"><div className="coin">₿</div><div><h1>BTC Demo Desk</h1><div className="muted">Market monitor · manual trade review</div></div></div><div className="toolbar"><span className="mode-pill">BINANCE FUTURES DEMO · 1×</span><a className="button" href="/api/export">Export 72h data</a><a className="button primary" href="/api/export/trade-review">Export GPT review</a><button className="button" onClick={logout}>Sign out</button></div></header>
    <main className="page-shell"><div className={`notice ${data?.collection_error || loadError ? 'warning' : ''}`}>{loadError || (data?.collection_error ? `Last collector error: ${data.collection_error}` : 'Collector is running. New orders go only to Binance USDⓈ-M Futures Demo with isolated margin and 1× leverage.')}</div><div className={`notice ${stream.state === 'connected' ? '' : 'warning'}`}>Binance order stream: {stream.state || 'starting'}{stream.state === 'connected' ? ` · REST backup checks every ${data?.trade_poll_seconds ?? 2}s` : ` · REST backup remains active${stream.retry_in_seconds ? ` · reconnecting in ${stream.retry_in_seconds}s` : ''}`}{stream.last_event_at ? ` · last order event ${fmtTime(stream.last_event_at)}` : ''}</div>
      <div className={`notice ${socketState === 'connected' ? '' : 'warning'}`}>Dashboard live connection: {socketState} · BTC price updates are streamed by the backend</div><section className="metric-grid"><Metric label="BTC / USDT Futures · Last price" value={market.price == null ? '—' : `$${usd(market.price)}`} detail={`${livePriceError ? 'Live refresh delayed · ' : ''}${market.mark_price != null ? `Mark $${usd(market.mark_price)} · ` : ''}${market.observed_at ? `updated ${fmtTime(market.observed_at)}` : 'Waiting for first collection'}`}/><Metric label="24h change" value={market.price_change_24h_pct == null ? '—' : `${Number(market.price_change_24h_pct).toFixed(2)}%`} detail={`${market.low_24h != null ? `24h range $${usd(market.low_24h)} – $${usd(market.high_24h)}` : '24h range —'}${market.funding_rate != null ? ` · funding ${(Number(market.funding_rate) * 100).toFixed(4)}%` : ''}`} tone={Number(market.price_change_24h_pct) < 0 ? 'negative' : 'positive'}/><Metric label="Open BTC positions" value={summary.open_position_count ?? summary.active_count ?? '—'} detail={openPnl == null ? 'Unrealized P&L unavailable' : `Gross unrealized at mark: ${openPnl > 0 ? '+' : openPnl < 0 ? '−' : ''}$${usd(Math.abs(openPnl))} USDT · fees excluded`} tone={openPnl > 0 ? 'positive' : openPnl < 0 ? 'negative' : ''}/><Metric label="Closed demo trades" value={summary.closed_count ?? '—'} detail={`${summary.wins ?? 0} winning trades`}/></section>
      <PnlPanel periods={data?.pnl_periods} rate={usdInrRate} rateDate={usdInrDate}/>
      <section className="primary-grid"><Chart rows={data?.history?.hourly_market_observations || []}/><section className="card panel trade-panel"><div className="section-heading"><h2>Prepare a demo trade</h2><span className="status">ISOLATED · 1×</span></div>
        <div className={`hint ${configured ? '' : 'hint-warning'}`}>{configured ? 'Futures Demo API keys configured. Trading is fixed to BTCUSDT, isolated margin and 1× leverage.' : 'Add BINANCE_FUTURES_DEMO_API_KEY and BINANCE_FUTURES_DEMO_API_SECRET to .env to enable order submission.'}</div>
        <form onSubmit={submitTrade} className="trade-form"><div className="direction-tabs" role="group" aria-label="Trade direction">
          <button type="button" aria-pressed={form.direction === 'LONG'} className={`direction-tab ${form.direction === 'LONG' ? 'selected long' : ''}`} onClick={() => selectDirection('LONG')}><strong>LONG</strong><span>Profit if price rises</span></button>
          <button type="button" aria-pressed={form.direction === 'SHORT'} className={`direction-tab ${form.direction === 'SHORT' ? 'selected short' : ''}`} onClick={() => selectDirection('SHORT')}><strong>SHORT</strong><span>Profit if price falls</span></button>
        </div><div className="trade-fields"><label className="field trade-token-field"><span>Paste ChatGPT trade token</span><input type="text" autoComplete="off" spellCheck="false" value={tradeToken} onChange={(e) => updateTradeToken(e.target.value)} placeholder="BTC1|LONG|65000.00|64750.00|66000.00" aria-describedby="trade-token-help"/><small id="trade-token-help">Pasting a valid token fills direction, entry, stop and target. You still enter the USD amount and confirm manually.</small>{tokenStatus && <small className={tokenStatus.startsWith('Applied ') ? 'token-status' : 'token-status error'} role="status">{tokenStatus}</small>}</label><label className="field"><span>Entry price (USDT)</span><input inputMode="decimal" value={form.entry} onChange={(e) => updateField('entry', e.target.value)} required placeholder="e.g. 65000"/></label><label className="field"><span>Position notional (USDT) · 1×</span><input inputMode="decimal" type="number" min="0.01" step="0.01" value={form.amount} onChange={(e) => updateField('amount', e.target.value)} required placeholder="e.g. 100"/><small>Approximate margin required at 1×: {amount > 0 ? `$${usd(amount)} plus fees` : '—'} · BTC qty: {estimatedQty > 0 ? `${estimatedQty.toFixed(8)} (rounds down)` : '—'}</small></label>
          <label className="field"><span>Stop-loss trigger (USDT)</span><input inputMode="decimal" value={form.stop} onChange={(e) => updateField('stop', e.target.value)} required placeholder={form.direction === 'LONG' ? 'At most 0.5% below entry' : 'At most 0.5% above entry'}/></label><label className="field"><span>Take-profit trigger (USDT)</span><input inputMode="decimal" value={form.target} onChange={(e) => updateField('target', e.target.value)} required placeholder={form.direction === 'LONG' ? 'Above entry' : 'Below entry'}/></label>
          <label className="field"><span>Unfilled entry expires after</span><select value={form.expiryMinutes} onChange={(e) => updateField('expiryMinutes', e.target.value)}><option value="15">15 minutes</option><option value="60">1 hour</option><option value="240">4 hours</option><option value="1440">24 hours</option></select><small>Only the pending entry expires; stop and target stay active until the position closes.</small></label>
          <div className={`hint risk-hint ${stopDistance == null ? '' : stopValid ? 'valid' : 'invalid'}`}>{riskMessage}</div><div className="hint estimate-hint">{estimate ? <>Estimated max loss at stop: {inrOutcome(estimate.loss)} · estimated max profit at target: {inrOutcome(estimate.profit)}. Gross estimate; futures fees, funding and slippage are excluded, and realized stop fills can exceed the estimate.</> : 'Enter a valid notional, stop and target for the selected direction to see estimated outcomes.'}</div>
          <div className="muted fx-status">{usdInrRate == null ? 'USD/INR rate unavailable; INR estimates will appear when a rate can be fetched.' : `Latest published USD/INR reference rate: 1 USD = ₹${usdInrRate.toFixed(4)} · rate date ${usdInrDate} · CurrencyFreaks rates update daily`}</div>
          <label className="confirm-row"><input type="checkbox" checked={form.confirm} onChange={(e) => updateField('confirm', e.target.checked)} required/><span>I reviewed these values and confirm this is a Binance Futures Demo order at 1× isolated margin (virtual funds). Futures can still be liquidated and may incur funding fees.</span></label><div className="submit-row"><button className="button primary full" type="submit" disabled={!configured || !stopValid || !validGeometry || !form.confirm || submitting}>{submitting ? 'Submitting…' : `Place demo ${form.direction.toLowerCase()} limit order`}</button><span className="form-message" role="status">{formMessage}</span></div>
        </div></form><p className="muted trade-help">The entered USDT amount is position notional, and at 1× the initial margin is approximately the same amount plus fees. BTC quantity is calculated from notional and entry then rounded down to Binance's contract step. After entry fill, the app submits separate mark-price stop-market and take-profit-market close-position orders. One BTCUSDT position/order set at a time is allowed.</p>
      </section></section>
      <TradeHistory trades={data?.trades || []} markPrice={market.mark_price} refresh={refresh}/><NewsPanel items={data?.news || []}/><footer className="footer">Futures Demo only · No live Binance order endpoint is configured · ChatGPT export is manual</footer>
    </main></>;
}

export default Dashboard;
