import { useState } from 'react';
import { errorMessage, getCsrf } from '../lib/formatters.js';

function LoginPage() {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  async function submit(event) {
    event.preventDefault(); setError(''); setBusy(true);
    try {
      const csrfResponse = await fetch('/api/csrf', { cache: 'no-store' });
      if (!csrfResponse.ok) throw new Error(await errorMessage(csrfResponse));
      const response = await fetch('/api/login', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': getCsrf() }, body: JSON.stringify({ username, password }) });
      if (response.status === 403) throw new Error('Your login security token is out of sync. Refresh this page and try again.');
      if (!response.ok) throw new Error(await errorMessage(response));
      window.location.assign('/');
    } catch (err) { setError(err.message); setBusy(false); }
  }
  return <main className="login-shell"><form className="login-card" onSubmit={submit}>
    <div className="brand"><div className="coin">₿</div><div><h1>BTC Demo Desk</h1><div className="muted">Sign in to your private dashboard</div></div></div>
    <label className="field"><span>Username</span><input autoFocus autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required /></label>
    <label className="field"><span>Password</span><input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required /></label>
    <button className="button primary full" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button><div className="form-error" role="alert">{error}</div>
  </form></main>;
}

export default LoginPage;
