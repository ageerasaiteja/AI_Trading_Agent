import Dashboard from './pages/Dashboard.jsx';
import LoginPage from './pages/LoginPage.jsx';

export default function App() {
  return window.location.pathname === '/login' ? <LoginPage /> : <Dashboard />;
}
