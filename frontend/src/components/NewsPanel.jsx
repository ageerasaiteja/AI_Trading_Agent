function safeExternalUrl(value) {
  try {
    const url = new URL(value);
    return ['https:', 'http:'].includes(url.protocol) ? url.href : null;
  } catch {
    return null;
  }
}

function NewsPanel({ items }) {
  const news = (items || []).filter((item) => item.title).slice(0, 12);
  return <section className="card panel news-panel"><div className="section-heading"><h2>Latest headlines</h2><span className="muted">{news.length} headlines</span></div><div className="table-scroll"><table className="history-table news-table"><thead><tr><th>Source</th><th>Headline</th><th>Published</th></tr></thead>
    <tbody>{news.length ? news.map((item, i) => { const url = safeExternalUrl(item.url); return <tr key={url || `${item.source}-${i}`}><td data-label="Source">{item.source}</td><td data-label="Headline">{url ? <a href={url} target="_blank" rel="noopener noreferrer">{item.title}</a> : item.title}</td><td data-label="Published">{item.published}</td></tr>; }) : <tr><td colSpan="3" className="empty-cell">No headlines in the latest collection.</td></tr>}</tbody></table></div></section>;
}

export default NewsPanel;
