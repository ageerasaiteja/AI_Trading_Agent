export const usd = (value) => value == null ? '—' : Number(value).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
export const inr = (value) => value == null ? '—' : new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(value);
export const fmtTime = (value) => value ? new Date(value).toLocaleString() : '—';
export const getCsrf = () => {
  const matches = [...document.cookie.matchAll(/(?:^|;\s*)csrf_token=([^;]*)/g)];
  // Browsers can retain same-name cookies for older paths. The server's cookie
  // parser keeps the last value, so send that same value in the CSRF header.
  return decodeURIComponent(matches.at(-1)?.[1] || '');
};
export const errorMessage = async (response) => {
  try { const body = await response.json(); return body.detail || `Request failed (${response.status})`; }
  catch { return `Request failed (${response.status})`; }
};
