function Metric({ label, value, detail, tone = '' }) {
  return <article className="metric card"><div className="eyebrow">{label}</div><div className={`metric-value ${tone}`}>{value}</div><div className="muted metric-detail">{detail}</div></article>;
}

export default Metric;
