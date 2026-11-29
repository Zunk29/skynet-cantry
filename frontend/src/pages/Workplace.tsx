import { useEffect, useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { api, type DTO } from '../api/client';
import { useAction } from '../api/action';
import { useResource } from '../api/hooks';
import { Card, ErrorNotice, instantLabel, LoadState, Notice } from '../components/ui';

const microphoneLabels = {
  offline: 'служба недоступна',
  idle: 'выключен',
  starting: 'запускается…',
  waiting: 'включён — ожидает приветствия',
  recording: 'идёт запись разговора',
  closing: 'ожидает завершающей паузы',
  error: 'ошибка устройства',
};

const processingLabels: Record<string, string> = {
  recording: 'идёт запись',
  queued: 'сохранён, ожидает обработки',
  processing: 'распознавание и анализ',
  retry: 'ожидает повторной обработки',
  done: 'отчёт готов',
  reviewed: 'отчёт готов',
  needs_review: 'нужна проверка ролей или качества записи',
  failed: 'ошибка обработки',
};

export function Workplace({ me, changed }: { me: DTO<'Me'>; changed?: () => void }) {
  const context = useResource('workplace', signal => api.get('/runtime/context', { signal }), true);
  useEffect(() => {
    const timer = window.setInterval(context.retry, 2000);
    return () => window.clearInterval(timer);
  }, []);
  const action = useAction<DTO<'RuntimeSessionResult'>>('workplace-change');
  const [managerId, setManagerId] = useState(me.managerId ?? '');
  const [name, setName] = useState(me.role === 'manager' ? me.name : '');
  const [locationId, setLocationId] = useState('');
  const [settlement, setSettlement] = useState('');
  const [district, setDistrict] = useState('');
  const [office, setOffice] = useState('office-1');
  const [notice, setNotice] = useState('');
  const refresh = () => {
    context.retry();
    changed?.();
  };
  const supervisor = me.role === 'supervisor';
  const start = async (event: FormEvent, data: DTO<'RuntimeContext'>) => {
    event.preventDefault();
    const location = data.locations.find(item => item.id === locationId);
    const managerName = supervisor
      ? name.trim()
      : data.managers.find(m => m.id === managerId)?.name;
    const place = supervisor ? settlement.trim() : location?.name;
    if (!managerId || !managerName || !place || !office.trim()) {
      setNotice('Укажите сотрудника, населённый пункт и мобильный офис.');
      return;
    }
    const result = await action.run(signal =>
      api.post('/runtime/session', {
        signal,
        body: {
          managerId,
          managerName,
          settlement: place,
          district: supervisor ? district.trim() || null : (location?.district ?? null),
          mobileOfficeId: office.trim(),
        },
      }),
    );
    if (result) {
      setNotice(
        result.existing ? 'Рабочая смена уже открыта' : 'Смена открыта. Можно начинать разговоры.',
      );
      refresh();
    }
  };
  const close = async (id: string) => {
    const result = await action.run(signal =>
      api.post('/runtime/sessions/{session_id}/close', { path: { session_id: id }, signal }),
    );
    if (result) {
      setNotice('Смена закрыта');
      refresh();
    }
  };
  return (
    <Card title="Рабочее место" className="workplace-card">
      <LoadState resource={context}>
        {data => {
          const microphone = data.microphone?.state ?? 'offline';
          const processing = data.microphone?.processingState;
          const activeSessions = data.sessions.filter(session => !session.endedAt);
          return (
            <>
              {data.microphone ? (
                <div className="workplace-status" role="status" data-state={microphone}>
                  <p>
                    <b>Микрофон:</b> {microphoneLabels[microphone]}
                  </p>
                  {data.microphone.lastVisitId && processing && (
                    <p>Последний разговор: {processingLabels[processing] ?? processing}</p>
                  )}
                </div>
              ) : (
                <Notice>Запись запускается на рабочем компьютере.</Notice>
              )}
              {activeSessions.length > 0 && (
                <ul className="list">
                  {activeSessions.map(s => (
                    <li key={s.id}>
                      <b>
                        {data.managers.find(m => m.id === s.managerId)?.name ?? s.managerId} ·{' '}
                        {data.locations.find(l => l.id === s.locationId)?.name ?? s.locationId}
                      </b>
                      <small>
                        Смена открыта{' '}
                        <time dateTime={s.startedAt}>{instantLabel(s.startedAt)} МСК</time>
                      </small>
                      <div className="workplace-actions">
                        {me.role === 'supervisor' && (
                          <Link to={`/supervisor/sessions/${s.id}/import`}>Материалы и отчёты</Link>
                        )}
                        <button onClick={() => close(s.id)} disabled={action.loading}>
                          Завершить смену
                        </button>
                      </div>
                    </li>
                  ))}
                </ul>
              )}
              <details open={activeSessions.length === 0}>
                <summary>Открыть смену</summary>
                <form className="workplace-form" onSubmit={event => start(event, data)}>
                  {supervisor ? (
                    <>
                      <label>
                        Сотрудник
                        <select
                          required
                          value={managerId}
                          onChange={e => {
                            setManagerId(e.target.value);
                            setName(data.managers.find(m => m.id === e.target.value)?.name ?? '');
                          }}
                        >
                          <option value="">Выберите сотрудника</option>
                          {data.managers
                            .filter(m => m.isActive)
                            .map(m => (
                              <option key={m.id} value={m.id}>
                                {m.name}
                              </option>
                            ))}
                        </select>
                      </label>
                      <label>
                        Имя менеджера
                        <input
                          value={name}
                          onChange={e => setName(e.target.value)}
                          required
                          maxLength={160}
                        />
                      </label>
                      <label>
                        Населённый пункт
                        <input
                          value={settlement}
                          onChange={e => setSettlement(e.target.value)}
                          required
                          maxLength={200}
                          placeholder="Санкт-Петербург"
                        />
                      </label>
                      <label>
                        Район
                        <input
                          value={district}
                          onChange={e => setDistrict(e.target.value)}
                          maxLength={200}
                        />
                      </label>
                    </>
                  ) : (
                    <label>
                      Населённый пункт
                      <select
                        value={locationId}
                        onChange={e => setLocationId(e.target.value)}
                        required
                      >
                        <option value="">Выберите населённый пункт</option>
                        {data.locations.map(location => (
                          <option value={location.id} key={location.id}>
                            {location.name}
                            {location.district ? ` · ${location.district}` : ''}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}
                  <label>
                    Мобильный офис
                    <input
                      value={office}
                      onChange={e => setOffice(e.target.value)}
                      required
                      maxLength={100}
                    />
                  </label>
                  <button className="primary-action" disabled={action.loading} type="submit">
                    {action.loading ? 'Открываем смену…' : 'Начать смену'}
                  </button>
                </form>
              </details>
            </>
          );
        }}
      </LoadState>
      {notice && <Notice>{notice}</Notice>}
      {action.error && <ErrorNotice error={action.error} retry={refresh} />}
    </Card>
  );
}
