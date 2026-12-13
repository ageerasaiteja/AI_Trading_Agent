function Status({ value }) {
  const status = String(value || '—');
  const tone = ['FILLED', 'ACTIVE', 'COMPLETE'].includes(status) ? 'good' : ['ERROR', 'UNKNOWN', 'REJECTED'].includes(status) ? 'bad' : ['NEW', 'PARTIALLY_FILLED', 'PARTIAL · REMAINDER CANCELED', 'SUBMITTING', 'NOT_SUBMITTED'].includes(status) ? 'warn' : '';
  return <span className={`status ${tone}`}>{status}</span>;
}

export default Status;
