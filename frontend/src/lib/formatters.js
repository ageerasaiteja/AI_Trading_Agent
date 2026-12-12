export const usd = (value) => value == null ? '—' : Number(value).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
export const inr = (value) => value == null ? '—' : new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(value);
export const fmtTime = (value) => value ? new Date(value).toLocaleString() : '—';
export const getCsrf = () => decodeURIComponent(document.cookie.match(/(?:^|;\s*)csrf_token=([^;]*)/)?.[1] || '');
export const errorMessage = async (response) => {
  try { const body = await response.json(); return body.detail || `Request failed (${response.status})`; }
  catch { return `Request failed (${response.status})`; }
};
