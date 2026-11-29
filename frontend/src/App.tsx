import { useEffect, useState } from 'react';
import { Link, Navigate, Route, Routes, useNavigate } from 'react-router-dom';
import { api, ApiFailure, clearRequests, sessionExpired, type DTO } from './api/client';
import { useAction } from './api/action';
import { usePages, useResource } from './api/hooks';
import { Card, ErrorNotice, Notice } from './components/ui';
import { ReviewOverlay } from './components/Review';
import { SignIn } from './components/SignIn';
import { Manager } from './pages/Manager';
import {
  CatalogPage,
  EmployeePage,
  LocationPage,
  SupervisorNavigation,
  TeamPage,
} from './pages/Supervisor';
import { ImportPage, SessionsPage } from './pages/Imports';
import { Workplace } from './pages/Workplace';
import './signal.css';
import './manager.css';
import './auth.css';

export function App() {
  const navigate = useNavigate();
  const [me, setMe] = useState<DTO<'Me'> | null>(null);
  const [epoch, setEpoch] = useState(0);
  const [switching, setSwitching] = useState(false);
  const [account, setAccount] = useState('');
  const mode = useResource('runtime-mode', async signal => {
    try {
      const response = await fetch('/health', { signal });
      return (await response.json()) as { source: string };
    } catch {
      return { source: 'demo' };
    }
  });
  const production = mode.data?.source === 'production' || me?.source === 'production';
  const initial = useResource('me', signal => api.get('/me', { signal }));
  const accounts = usePages<DTO<'DemoAccount'>>(
    !mode.loading && !production ? `demo-accounts:${epoch}` : null,
    (cursor, signal) => api.get('/demo/accounts', { query: { cursor, limit: 50 }, signal }),
  );
  const login = useAction<DTO<'Me'>>('demo-login');
  const signOut = useAction<boolean>('sign-out');
  useEffect(() => {
    if (initial.data) {
      setMe(initial.data);
      setAccount(initial.data.accountId);
    }
  }, [initial.data]);
  useEffect(() => {
    if (!production || !me) return;
    const expire = () => {
      clearRequests();
      setMe(null);
      setAccount('');
      setEpoch(v => v + 1);
      navigate('/', { replace: true });
    };
    window.addEventListener(sessionExpired, expire);
    return () => window.removeEventListener(sessionExpired, expire);
  }, [production, me, navigate]);
  const selectAccount = async (accountId: string, password?: string) => {
    if (!accountId || switching) return;
    // Tear down every role-scoped component and discard requests before replacing the cookie.
    setAccount(accountId);
    setSwitching(true);
    setMe(null);
    setEpoch(v => v + 1);
    clearRequests();
    const result = await login.run(signal =>
      production
        ? api.post('/login', { body: { login: accountId, password: password ?? '' }, signal })
        : api.post('/demo/session', { body: { accountId, password: null }, signal }),
    );
    setSwitching(false);
    if (result) {
      setMe(result);
      setAccount(result.accountId);
      navigate(result.role === 'manager' ? '/manager' : '/supervisor/locations', { replace: true });
    }
  };
  const meError =
    initial.error instanceof ApiFailure && initial.error.status === 401 ? undefined : initial.error;
  const logout = async () => {
    const result = await signOut.run(async signal => {
      await api.post('/logout', { signal });
      return true;
    });
    if (result) {
      clearRequests();
      setMe(null);
      setAccount('');
      setEpoch(v => v + 1);
      navigate('/', { replace: true });
    }
  };
  const checkingSession = initial.loading || (!me && mode.loading) || (switching && !production);
  return (
    <div className="signal-mode">
      <header className="top">
        <div className="top-inner">
          <a href="#content" className="skip-link">
            К содержанию
          </a>
          <Link to="/" className="identity" aria-label="SkyNet Signal — главная">
            <span className="brand">
              Sky<span>Net</span>
            </span>
            <span className="product">
              Signal
              <br />
              Аналитика консультаций
            </span>
          </Link>
          {production ? (
            me && (
              <div className="account workspace-account">
                <span>{me.name}</span>
                <button onClick={logout} disabled={signOut.loading}>
                  Выйти
                </button>
              </div>
            )
          ) : (
            <div className="account">
              <label>
                Демо-аккаунт
                <select
                  aria-label="Демо-аккаунт"
                  disabled={switching || initial.loading || mode.loading}
                  value={account}
                  onChange={e => selectAccount(e.target.value)}
                >
                  <option value="" disabled>
                    Выберите аккаунт
                  </option>
                  {account && !accounts.items.some(a => a.id === account) && (
                    <option value={account}>{account}</option>
                  )}
                  {accounts.items.map(a => (
                    <option value={a.id} key={a.id}>
                      {a.name}
                    </option>
                  ))}
                </select>
              </label>
              {accounts.more && <button onClick={accounts.more}>Ещё аккаунты</button>}
            </div>
          )}
        </div>
      </header>
      <main id="content" tabIndex={-1}>
        {!production && accounts.error && (
          <ErrorNotice error={accounts.error} retry={accounts.retry} />
        )}
        {login.error && !production && (
          <ErrorNotice error={login.error} retry={() => selectAccount(account)} />
        )}
        {signOut.error && me && <ErrorNotice error={signOut.error} retry={logout} />}
        {checkingSession ? (
          <Notice>{switching ? 'Переключаем аккаунт…' : 'Проверяем сессию…'}</Notice>
        ) : me ? (
          <div key={`${epoch}:${me.accountId}`}>
            {me.role === 'supervisor' && <SupervisorNavigation production={production} />}
            <Routes>
              <Route
                path="/"
                element={
                  <Navigate
                    replace
                    to={me.role === 'manager' ? '/manager' : '/supervisor/locations'}
                  />
                }
              />
              <Route
                path="/manager"
                element={me.role === 'manager' ? <Manager me={me} /> : <Denied />}
              />
              {production && (
                <Route
                  path="/workplace"
                  element={
                    <>
                      <div className="heading">
                        <h1>Управление сменами</h1>
                      </div>
                      <Workplace me={me} />
                    </>
                  }
                />
              )}
              {me.role === 'supervisor' ? (
                <>
                  <Route path="/supervisor/locations" element={<CatalogPage kind="locations" />} />
                  <Route path="/supervisor/locations/:id" element={<LocationPage />} />
                  <Route path="/supervisor/teams" element={<CatalogPage kind="teams" />} />
                  <Route path="/supervisor/teams/:id" element={<TeamPage />} />
                  <Route path="/supervisor/employees" element={<CatalogPage kind="employees" />} />
                  <Route
                    path="/supervisor/employees/:id"
                    element={<EmployeePage production={production} />}
                  />
                  <Route path="/supervisor/sessions" element={<SessionsPage />} />
                  <Route path="/supervisor/sessions/:id/import" element={<ImportPage />} />
                </>
              ) : (
                <Route path="/supervisor/*" element={<Denied />} />
              )}
              <Route
                path="*"
                element={
                  <Card title="Страница не найдена">
                    <Link to="/">На главную</Link>
                  </Card>
                }
              />
            </Routes>
            <ReviewOverlay />
          </div>
        ) : meError ? (
          <ErrorNotice error={meError} retry={initial.retry} />
        ) : production ? (
          <SignIn busy={switching || login.loading} error={login.error} submit={selectAccount} />
        ) : (
          <section className="heading sign-in">
            <h1>Войти в учебный кабинет</h1>
            <p>Выберите демо-аккаунт в верхней панели.</p>
            {accounts.loading && <Notice>Загрузка аккаунтов…</Notice>}
            {!accounts.loading && !accounts.error && !accounts.items.length && (
              <Notice>Демо-аккаунты недоступны</Notice>
            )}
          </section>
        )}
        <footer>
          SkyNet Signal · {production ? 'Рабочий контур' : 'Учебный контур'} · Время отчётов —
          Москва
        </footer>
      </main>
    </div>
  );
}
function Denied() {
  return (
    <Card title="Раздел недоступен для текущей роли">
      <Notice>Роль берётся из серверной сессии, не из адреса страницы.</Notice>
      <Link to="/">В свой кабинет</Link>
    </Card>
  );
}
