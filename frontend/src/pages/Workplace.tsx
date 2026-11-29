import { useEffect, useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { api, type DTO } from '../api/client';
import { useAction } from '../api/action';
import { useResource } from '../api/hooks';
import { Card, ErrorNotice, instantLabel, LoadState, Notice } from '../components/ui';

export function Workplace({ me, changed }: { me: DTO<'Me'>; changed?: () => void }) {
  const context = useResource('workplace', signal => api.get('/runtime/context', { signal }), true);
  useEffect(() => {
    const timer = window.setInterval(context.retry, 2000);
    return () => window.clearInterval(timer);
  }, []);
  const action = useAction<DTO<'RuntimeSessionResult'>>('workplace-change');
  const [managerId, setManagerId] = useState(me.managerId ?? '');
  const [name, setName] = useState(me.role === 'manager' ? me.name : '');
  const [settlement, setSettlement] = useState('');
  const [district, setDistrict] = useState('');
  const [office, setOffice] = useState('office-1');
  const [notice, setNotice] = useState('');
  const refresh = () => { context.retry(); changed?.(); };
  const start = async (event: FormEvent) => {
    event.preventDefault();
    if (!managerId || !name.trim() || !settlement.trim() || !office.trim()) {
      setNotice('Выберите сотрудника и заполните имя, населённый пункт и мобильный офис.');
      return;
    }
    const result = await action.run(signal => api.post('/runtime/session', { signal, body: {
      managerId, managerName: name.trim(), settlement: settlement.trim(), district: district.trim() || null, mobileOfficeId: office.trim(),
    } }));
    if (result) { setNotice(result.existing ? 'Рабочая смена уже открыта' : 'Смена открыта. Можно начинать разговоры.'); refresh(); }
  };
  const close = async (id: string) => {
    const result = await action.run(signal => api.post('/runtime/sessions/{session_id}/close', { path: { session_id: id }, signal }));
    if (result) { setNotice('Смена закрыта'); refresh(); }
  };
  return <Card title="Рабочее место"><p className="muted">Укажите сотрудника и точку перед началом записи. Разговоры сохранятся в этой смене.</p>
    <LoadState resource={context}>{data => <>
      <Notice>Микрофон: {{ offline: 'служба недоступна', idle: 'выключен', starting: 'запускается…', waiting: 'включён — ожидает приветствия', recording: 'идёт запись разговора', closing: 'ожидает завершающей паузы', error: 'ошибка устройства — проверьте микрофон' }[data.microphone?.state ?? 'offline']}</Notice>
      {data.microphone?.lastVisitId && <Notice>Последний разговор: {{ recording: 'идёт запись', queued: 'сохранён, ожидает обработки', processing: 'распознавание и анализ', retry: 'ожидает повторной обработки', done: 'отчёт готов — откройте диалог ниже', reviewed: 'отчёт готов', needs_review: 'нужна проверка: роли голосов или качество записи не подтверждены', failed: 'ошибка обработки — проверьте запись и настройки' }[data.microphone.processingState ?? ''] ?? data.microphone.processingState}</Notice>}
      <ul className="list">{data.sessions.filter(s => !s.endedAt).map(s => <li key={s.id}>
        <b>{data.managers.find(m => m.id === s.managerId)?.name} · {data.locations.find(l => l.id === s.locationId)?.name}</b>
        <small>Открыта {instantLabel(s.startedAt)}</small><div className="toolbar">
          {me.role === 'supervisor' && <Link to={`/supervisor/sessions/${s.id}/import`}>Материалы и отчёты</Link>}
          <button onClick={() => close(s.id)} disabled={action.loading}>Завершить смену</button>
        </div></li>)}</ul>
      <details open={!data.sessions.some(s => !s.endedAt)}><summary>Открыть смену</summary><form className="workplace-form" onSubmit={start}>
        {me.role === 'supervisor' && <label>Сотрудник<select required value={managerId} onChange={e => { setManagerId(e.target.value); setName(data.managers.find(m => m.id === e.target.value)?.name ?? ''); }}><option value="">Выберите сотрудника</option>{data.managers.filter(m => m.isActive).map(m => <option key={m.id} value={m.id}>{m.name}</option>)}</select></label>}
        <label>Имя менеджера<input value={name} onChange={e => setName(e.target.value)} required maxLength={160} /></label>
        <label>Населённый пункт<input value={settlement} onChange={e => setSettlement(e.target.value)} required maxLength={200} placeholder="Санкт-Петербург" /></label>
        <label>Район<input value={district} onChange={e => setDistrict(e.target.value)} maxLength={200} /></label>
        <label>Мобильный офис<input value={office} onChange={e => setOffice(e.target.value)} required maxLength={100} /></label>
        <button className="auth-submit" disabled={action.loading} type="submit">{action.loading ? 'Открываем смену…' : 'Начать смену →'}</button>
      </form></details>
    </>}</LoadState>
    {notice && <Notice>{notice}</Notice>}{action.error && <ErrorNotice error={action.error} retry={refresh} />}
  </Card>;
}
