import { useState, type FormEvent } from 'react';
import type { DTO } from '../api/client';
import { ErrorNotice } from './ui';

export function SignIn({ accounts, busy, error, submit }: {
  accounts: DTO<'DemoAccount'>[]; busy: boolean; error?: Error;
  submit: (id: string, password: string) => Promise<void>;
}) {
  const [id, setId] = useState('');
  const [password, setPassword] = useState('');
  const [visible, setVisible] = useState(false);
  const selected = id || accounts[0]?.id || '';
  const login = async (event?: FormEvent) => {
    event?.preventDefault();
    if (selected && password && !busy) { await submit(selected, password); setPassword(''); }
  };
  return <section className="auth-shell" aria-label="Авторизация">
    <div className="auth-story"><span className="badge">SkyNet · рабочее пространство</span>
      <h1>Каждый разговор<br />имеет значение<span>.</span></h1>
      <p>Понимайте клиентов. Развивайте команду.<br />Принимайте решения на основе диалогов.</p>
      <div className="auth-signal" aria-hidden="true">{Array.from({ length: 15 }, (_, i) => <span key={i} />)}</div>
      <div className="auth-features"><span>01 <b>Диалоги</b></span><span>02 <b>Обратная связь</b></span><span>03 <b>Аналитика</b></span></div>
    </div>
    <div className="auth-panel"><span className="auth-mark" aria-hidden="true">↗</span><p className="eyebrow">Добро пожаловать</p>
      <h2>Вход в Signal</h2><p className="muted">Ваши диалоги, отчёты и итоги смены — в одном месте.</p>
      <form onSubmit={login} className="auth-form">
        <label htmlFor="signal-account">Учётная запись<select id="signal-account" autoComplete="username" value={selected} onChange={e => setId(e.target.value)} disabled={busy} required>
          {!accounts.length && <option value="">Нет доступных учётных записей</option>}
          {accounts.map(account => <option key={account.id} value={account.id}>{account.name} · {account.role === 'manager' ? 'менеджер' : 'руководитель'}</option>)}
        </select></label>
        <div className="auth-field"><label htmlFor="signal-password">Пароль</label><div className="auth-password"><input id="signal-password" type={visible ? 'text' : 'password'} autoComplete="current-password" value={password} onChange={e => setPassword(e.target.value)} placeholder="Введите пароль" required disabled={busy} />
          <button type="button" aria-label={visible ? 'Скрыть пароль' : 'Показать пароль'} aria-pressed={visible} onClick={() => setVisible(v => !v)}>{visible ? 'Скрыть' : 'Показать'}</button></div></div>
        {error && <ErrorNotice error={error} retry={() => { void login(); }} />}
        <button className="auth-submit" disabled={busy || !password || !selected} type="submit">{busy ? 'Входим…' : 'Войти в рабочее пространство'}<span aria-hidden="true">→</span></button>
      </form><p className="auth-help">Нужен доступ? Обратитесь к руководителю.</p>
    </div>
  </section>;
}
