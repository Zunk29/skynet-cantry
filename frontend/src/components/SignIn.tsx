import { useState, type FormEvent } from 'react';
import { ErrorNotice } from './ui';

export function SignIn({
  busy,
  error,
  submit,
}: {
  busy: boolean;
  error?: Error;
  submit: (id: string, password: string) => Promise<void>;
}) {
  const [id, setId] = useState('');
  const [password, setPassword] = useState('');
  const [visible, setVisible] = useState(false);
  const selected = id.trim();
  const login = async (event: FormEvent) => {
    event.preventDefault();
    if (selected && password && !busy) {
      await submit(selected, password);
      setPassword('');
    }
  };
  return (
    <section className="auth-shell" aria-label="Авторизация">
      <div className="auth-story">
        <h1>Аналитика консультаций</h1>
        <p>Разбор диалогов, качество консультаций и итоги рабочих смен.</p>
        <div className="auth-signal" aria-hidden="true">
          {Array.from({ length: 15 }, (_, i) => (
            <span key={i} />
          ))}
        </div>
      </div>
      <div className="auth-panel">
        <h2>Вход в Signal</h2>
        <form onSubmit={login} className="auth-form">
          <label htmlFor="signal-account">
            Логин
            <input
              id="signal-account"
              autoComplete="username"
              value={id}
              onChange={e => setId(e.target.value)}
              maxLength={128}
              disabled={busy}
              required
            />
          </label>
          <div className="auth-field">
            <label htmlFor="signal-password">Пароль</label>
            <div className="auth-password">
              <input
                id="signal-password"
                type={visible ? 'text' : 'password'}
                autoComplete="current-password"
                value={password}
                onChange={e => setPassword(e.target.value)}
                placeholder="Введите пароль"
                required
                disabled={busy}
              />
              <button
                type="button"
                aria-label={visible ? 'Скрыть пароль' : 'Показать пароль'}
                aria-pressed={visible}
                onClick={() => setVisible(v => !v)}
              >
                {visible ? 'Скрыть' : 'Показать'}
              </button>
            </div>
          </div>
          {error && <ErrorNotice error={error} />}
          <button
            className="primary-action"
            disabled={busy || !password || !selected}
            type="submit"
          >
            {busy ? 'Входим…' : 'Войти в рабочее пространство'}
          </button>
        </form>
        <p className="auth-help">Нужен доступ? Обратитесь к руководителю.</p>
      </div>
    </section>
  );
}
