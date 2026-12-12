const PRICE_PATTERN = /^\d+(?:\.\d+)?$/;

export function parseTradeToken(rawToken) {
  const token = String(rawToken || '')
    .trim()
    .replace(/^dashboard token:\s*/i, '')
    .replace(/^`+|`+$/g, '')
    .trim();
  const parts = token.split('|').map((part) => part.trim());
  if (parts.length !== 5 || parts[0] !== 'BTC1') {
    throw new Error('Use BTC1|LONG or SHORT|entry|stop|target.');
  }

  const direction = parts[1].toUpperCase();
  if (!['LONG', 'SHORT'].includes(direction)) throw new Error('Token direction must be LONG or SHORT.');
  const [entryText, stopText, targetText] = parts.slice(2);
  if (![entryText, stopText, targetText].every((value) => PRICE_PATTERN.test(value))) {
    throw new Error('Token prices must be positive numbers without commas or currency symbols.');
  }
  const entry = Number(entryText), stop = Number(stopText), target = Number(targetText);
  if (![entry, stop, target].every((value) => Number.isFinite(value) && value > 0)) {
    throw new Error('Token prices must be greater than zero.');
  }

  const validGeometry = direction === 'LONG'
    ? stop < entry && entry < target
    : target < entry && entry < stop;
  if (!validGeometry) {
    throw new Error(direction === 'LONG'
      ? 'LONG levels must be stop < entry < target.'
      : 'SHORT levels must be target < entry < stop.');
  }
  const stopDistance = direction === 'LONG'
    ? (entry - stop) / entry * 100
    : (stop - entry) / entry * 100;
  if (stopDistance > 0.5 + 1e-12) throw new Error('Token rejected: stop distance exceeds 0.5%.');

  return { direction, entry: entryText, stop: stopText, target: targetText };
}
