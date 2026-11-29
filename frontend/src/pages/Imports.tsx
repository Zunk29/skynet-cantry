import { useEffect, useRef, useState } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { api, isAbort, type DTO } from '../api/client';
import { useAction } from '../api/action';
import { usePages, useResource } from '../api/hooks';
import {
  Card,
  Coverage,
  dateLabel,
  ErrorNotice,
  instantLabel,
  label,
  moscowDate,
  Notice,
} from '../components/ui';
import { DialogueLink } from '../components/Review';
import { Dialogues } from '../components/Dialogues';
import { DailySummary } from './Manager';
import { PeriodFilter, reportQuery } from './Supervisor';

export function SessionsPage() {
  return (
    <>
      <div className="heading">
        <h1>Разбор материалов</h1>
        <p>Выберите рабочую сессию или откройте её по назначению.</p>
      </div>
      <div className="report-grid session-workspace">
        <SessionSelector />
        <OpenAssignment />
      </div>
    </>
  );
}
function SessionSelector({ selected }: { selected?: string }) {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const { asOf: _asOf, ...range } = reportQuery(params, true);
  const filters = {
    ...range,
    managerId: params.get('managerId') ?? undefined,
    locationId: params.get('locationId') ?? undefined,
    assignmentId: params.get('assignmentId') ?? undefined,
  };
  const sessions = usePages<DTO<'WorkSessionListItem'>>(
    `sessions:${JSON.stringify(filters)}`,
    (cursor, signal) =>
      api.get('/work-sessions', { query: { ...filters, cursor, limit: 50 }, signal }),
  );
  const sessionUrl = (id: string) => {
    const next = new URLSearchParams(params);
    next.delete('dialogue');
    next.delete('kind');
    next.delete('reasonCode');
    next.delete('importId');
    return `/supervisor/sessions/${id}/import?${next}`;
  };
  return (
    <Card title="Доступные рабочие сессии" className="session-selector">
      <PeriodFilter />
      {sessions.loading && <Notice>Загрузка сессий…</Notice>}
      {sessions.error && <ErrorNotice error={sessions.error} retry={sessions.retry} />}
      <label>
        Рабочая сессия
        <select value={selected ?? ''} onChange={e => navigate(sessionUrl(e.target.value))}>
          <option value="" disabled>
            Выберите сессию
          </option>
          {selected && !sessions.items.some(s => s.id === selected) && (
            <option value={selected}>Сессия {selected} · не в загруженном списке</option>
          )}
          {sessions.items.map(s => (
            <option key={s.id} value={s.id}>
              {s.managerName} · {s.locationName} · {dateLabel(s.startedAt)} · {s.id} ·{' '}
              {s.endedAt ? 'закрыта' : 'открыта'}
            </option>
          ))}
        </select>
      </label>
      <ul className="list">
        {sessions.items.map(s => (
          <li key={s.id}>
            <Link to={sessionUrl(s.id)}>
              {s.managerName} · {s.locationName} · {s.id}
            </Link>
            <small>
              Назначение: {s.assignmentId ?? 'Нет связи'} · Выезд: {s.dispatchId ?? 'Нет связи'} ·
              Команда: {s.teamId ?? 'Нет связи'}
            </small>
          </li>
        ))}
      </ul>
      {!sessions.loading && !sessions.error && !sessions.items.length && (
        <Notice>Нет доступных рабочих сессий</Notice>
      )}
      {sessions.more && <button onClick={sessions.more}>Ещё сессии</button>}
    </Card>
  );
}
function OpenAssignment() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const [assignmentId, setAssignmentId] = useState('');
  const { asOf: _asOf, ...range } = reportQuery(params, true);
  const query = { ...range, managerId: params.get('managerId') ?? undefined };
  const assignments = usePages<
    DTO<'Assignment'>,
    { coverage?: DTO<'Coverage'>; reasonCode?: string | null }
  >(`assignments:${JSON.stringify(query)}`, (cursor, signal) =>
    api.get('/assignments', { query: { ...query, cursor, limit: 50 }, signal }),
  );
  const action = useAction<DTO<'WorkSessionListItem'>>(
    `open:${assignmentId}:${JSON.stringify(query)}`,
  );
  const open = async () => {
    const session = await action.run(signal =>
      api.post('/work-sessions', { body: { assignmentId }, signal }),
    );
    if (session) navigate(`/supervisor/sessions/${session.id}/import`);
  };
  return (
    <Card title="Открыть сессию по назначению">
      <p className="muted">Начало задаёт сервер. Завершённый день не открывается повторно.</p>
      {assignments.loading && <Notice>Загрузка назначений…</Notice>}
      {assignments.error && <ErrorNotice error={assignments.error} retry={assignments.retry} />}
      {assignments.data?.coverage && (
        <Coverage coverage={assignments.data.coverage} reason={assignments.data.reasonCode} />
      )}
      <label>
        Назначение
        <select value={assignmentId} onChange={e => setAssignmentId(e.target.value)}>
          <option value="">Выберите назначение</option>
          {assignments.items.map(a => (
            <option key={a.id} value={a.id}>
              {a.id} · сотрудник {a.managerId} · выезд {a.dispatchId} · сессии{' '}
              {a.workSessionIds.join(', ') || 'ещё не открыты'}
            </option>
          ))}
        </select>
      </label>
      {!assignments.loading && !assignments.error && !assignments.items.length && (
        <Notice>Нет доступных назначений</Notice>
      )}
      {assignments.more && <button onClick={assignments.more}>Ещё назначения</button>}
      <button
        className="primary-action"
        disabled={!assignments.items.some(a => a.id === assignmentId) || action.loading}
        onClick={open}
      >
        {action.loading ? 'Открываем…' : 'Открыть рабочую сессию'}
      </button>
      {action.error && <ErrorNotice error={action.error} retry={open} />}
    </Card>
  );
}
export function ImportPage() {
  const { id = '' } = useParams();
  // There is no GET session endpoint: resolve the exact ID in the permitted paginated list.
  return <ImportContent key={id} id={id} />;
}
function ImportContent({ id }: { id: string }) {
  const [revision, setRevision] = useState(0);
  const [closedSession, setClosedSession] = useState<DTO<'WorkSessionListItem'> | null>(null);
  const sessions = usePages<DTO<'WorkSessionListItem'>>(`resolve-session:${id}`, (cursor, signal) =>
    api.get('/work-sessions', { query: { cursor, limit: 100 }, signal }),
  );
  const session = closedSession ?? sessions.items.find(s => s.id === id);
  useEffect(() => {
    if (!session && !sessions.loading && sessions.more) sessions.more();
  }, [session, sessions.loading, sessions.data]);
  const closeAction = useAction<DTO<'WorkSessionListItem'>>(`close:${id}`);
  const close = async () => {
    const result = await closeAction.run(signal =>
      api.post('/work-sessions/{id}/close', { path: { id }, signal }),
    );
    if (result) setClosedSession(result);
  };
  return (
    <>
      <div className="heading">
        <h1>Разбор материалов</h1>
        <p>Загрузите TXT, JSON, WAV, MP3 или ZIP. Результаты появятся в этой сессии.</p>
      </div>
      {sessions.loading && <Notice>Проверяем доступ к сессии {id}…</Notice>}
      {sessions.error && <ErrorNotice error={sessions.error} retry={sessions.retry} />}
      {!sessions.loading && !sessions.error && !session && !sessions.more && (
        <Card title="Сессия недоступна">
          <Notice>Сессия {id} отсутствует или недоступна. Другая сессия не выбрана.</Notice>
        </Card>
      )}
      {session && (
        <>
          <Card title={`${session.managerName} · ${session.locationName}`}>
            <p>
              {dateLabel(session.startedAt)} ·{' '}
              {session.endedAt ? 'Сессия закрыта' : 'Сессия открыта'} · {session.mobileOfficeId}
            </p>
            <small>
              Назначение: {session.assignmentId ?? 'Нет связи'} · Выезд:{' '}
              {session.dispatchId ?? 'Нет связи'}
            </small>
            {!session.endedAt && (
              <button onClick={close} disabled={closeAction.loading}>
                {closeAction.loading ? 'Закрываем…' : 'Закрыть рабочую сессию'}
              </button>
            )}
            {closeAction.error && <ErrorNotice error={closeAction.error} retry={close} />}
            <p className="muted">Закрытие сессии не публикует дневной итог.</p>
          </Card>
          <div className="report-grid session-workspace">
            <Upload session={session} onCompleted={() => setRevision(v => v + 1)} />
            <Finalize session={session} />
          </div>
          <Dialogues key={revision} sessionId={id} />
        </>
      )}
      <div className="report-grid session-workspace">
        <SessionSelector selected={id} />
        <OpenAssignment />
      </div>
    </>
  );
}
function Upload({
  session,
  onCompleted,
}: {
  session: DTO<'WorkSessionListItem'>;
  onCompleted: () => void;
}) {
  const [params, setParams] = useSearchParams();
  const importId = params.get('importId');
  const [file, setFile] = useState<File | null>(null);
  const [archiveMode, setArchiveMode] = useState('text');
  const [occurredAt, setOccurredAt] = useState('');
  const [inputVersion, setInputVersion] = useState(0);
  const key = useRef<string | null>(null);
  const lastOperation = useRef<'upload' | 'retry'>('upload');
  const [savedJob, setJob] = useState<DTO<'ImportJob'> | null>(null);
  const job = savedJob?.id === importId ? savedJob : null;
  const resumed = useResource(
    importId && !job ? `resume:${session.id}:${importId}` : null,
    signal => api.get('/imports/{id}', { path: { id: importId! }, signal }),
  );
  const [pollError, setPollError] = useState<Error | null>(null);
  const [pollRevision, setPollRevision] = useState(0);
  const action = useAction<DTO<'ImportJob'>>(
    `upload:${session.id}:${inputVersion}:${importId ?? ''}`,
  );
  const changeInput = () => {
    key.current = null;
    setInputVersion(v => v + 1);
    setJob(null);
    setPollError(null);
    const next = new URLSearchParams(params);
    next.delete('importId');
    setParams(next, { replace: true });
  };
  const accept = (value: DTO<'ImportJob'>) => {
    setJob(value);
    setPollError(null);
    if (params.get('importId') !== value.id) {
      const next = new URLSearchParams(params);
      next.set('importId', value.id);
      setParams(next, { replace: true });
    }
    if (value.status === 'completed' || value.status === 'partial') onCompleted();
  };
  useEffect(() => {
    if (resumed.data?.workSessionId === session.id) {
      setJob(resumed.data);
      setPollError(null);
    }
  }, [resumed.data, session.id]);
  const upload = async () => {
    if (!file) return;
    lastOperation.current = 'upload';
    key.current ??= crypto.randomUUID();
    const body = new FormData();
    body.set('workSessionId', session.id);
    body.set('file', file);
    body.set('archiveMode', archiveMode);
    if (occurredAt) body.set('sourceOccurredAt', occurredAt);
    const result = await action.run(signal =>
      api.post('/imports', { body, headers: { 'Idempotency-Key': key.current! }, signal }),
    );
    if (result) accept(result);
  };
  const retryJob = async () => {
    if (!job) return;
    lastOperation.current = 'retry';
    const result = await action.run(signal =>
      api.post('/imports/{id}/retry', { path: { id: job.id }, signal }),
    );
    if (result) accept(result);
  };
  useEffect(() => {
    if (!job || !['queued', 'processing'].includes(job.status) || pollError) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      api.get('/imports/{id}', { path: { id: job.id }, signal: controller.signal }).then(
        result => {
          if (!controller.signal.aborted) accept(result);
        },
        error => {
          if (!controller.signal.aborted && !isAbort(error))
            setPollError(error instanceof Error ? error : new Error('Ошибка получения статуса'));
        },
      );
    }, 1200);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [job, pollRevision, pollError]);
  return (
    <Card title="Загрузить материал">
      {resumed.loading && <Notice>Восстанавливаем статус импорта…</Notice>}
      {resumed.error && <ErrorNotice error={resumed.error} retry={resumed.retry} />}
      {resumed.data && resumed.data.workSessionId !== session.id && (
        <Notice>
          Задание относится к другой сессии и не показано. Выберите материал текущей сессии.
        </Notice>
      )}
      {session.endedAt && (
        <Notice>
          Сессия закрыта: новые загрузки запрещены. Повтор уже принятого неизменённого запроса
          сохраняет исходный ключ.
        </Notice>
      )}
      <label>
        Файл диалога
        <input
          type="file"
          accept=".txt,.json,.wav,.mp3,.zip"
          disabled={!!session.endedAt || action.loading}
          onChange={e => {
            changeInput();
            setFile(e.target.files?.[0] ?? null);
          }}
        />
      </label>
      {file?.name.toLowerCase().endsWith('.zip') && (
        <label>
          Содержимое архива
          <select
            value={archiveMode}
            disabled={action.loading}
            onChange={e => {
              changeInput();
              setArchiveMode(e.target.value);
            }}
          >
            <option value="text">TXT с ролями — проверка LLM</option>
            <option value="audio">WAV/MP3 — распознавание и LLM</option>
          </select>
          <small>
            До 50 диалогов, 64 МБ ZIP / 256 МБ распакованных данных. Манифест с ожидаемыми ответами
            игнорируется. Аудио обрабатывается дольше.
          </small>
        </label>
      )}
      <label>
        Время визита, если его нет в файле
        <input
          type="text"
          placeholder="2026-11-29T10:30:00+03:00"
          value={occurredAt}
          disabled={!!session.endedAt || action.loading}
          onChange={e => {
            changeInput();
            setOccurredAt(e.target.value);
          }}
        />
      </label>
      <small>
        ISO 8601 со смещением. Для нескольких визитов время указывается по каждому сегменту в файле.
        Дату проверяет сервер.
      </small>
      <button
        className="primary-action"
        onClick={upload}
        disabled={!file || action.loading || (!!session.endedAt && !key.current)}
      >
        {action.loading
          ? 'Отправляем…'
          : action.error && lastOperation.current === 'upload'
            ? 'Повторить загрузку'
            : 'Загрузить и разобрать'}
      </button>
      {action.error && (
        <ErrorNotice
          error={action.error}
          retry={lastOperation.current === 'retry' ? retryJob : upload}
        />
      )}
      {job && (
        <div className="job" aria-live="polite">
          <h3>
            Задание {job.id} · {label(job.status)}
          </h3>
          <p>
            Готово {job.completedSegments} из {job.detectedSegments} · Ошибок {job.failedSegments}
          </p>
          {['queued', 'processing'].includes(job.status) && (
            <p className="muted">Статус обновляется автоматически.</p>
          )}
          {pollError && (
            <ErrorNotice
              error={pollError}
              retry={() => {
                setPollError(null);
                setPollRevision(v => v + 1);
              }}
            />
          )}
          <ul className="list">
            {job.dialogues.map(d => (
              <li key={d.segmentKey}>
                <DialogueLink id={d.dialogueId}>
                  Сегмент {d.segmentKey} · диалог {d.dialogueId}
                </DialogueLink>
                <small>{label(d.analysisStatus)}</small>
              </li>
            ))}
          </ul>
          {job.errors.map((error, i) => (
            <div className="error" key={i}>
              <p>
                Сегмент {error.segmentKey ?? 'не определён'} · {error.code}
              </p>
              <p>{error.message}</p>
              <small>
                {error.retryable ? 'Повтор доступен' : 'Требуется исправление входного материала'}
              </small>
            </div>
          ))}
          {job.errors.some(e => e.retryable) && (
            <button disabled={action.loading} onClick={retryJob}>
              Повторить ошибочные сегменты
            </button>
          )}
        </div>
      )}
    </Card>
  );
}
function Finalize({ session }: { session: DTO<'WorkSessionListItem'> }) {
  const workDate = moscowDate(session.startedAt);
  const action = useAction<DTO<'SummaryJob'>>(`finalize:${session.managerId}:${workDate}`);
  const finalize = () =>
    action.run(signal =>
      api.post('/managers/{id}/daily-summaries/{date}/finalize', {
        path: { id: session.managerId, date: workDate },
        signal,
      }),
    );
  return (
    <Card title="Завершить рабочий день">
      <p>
        {session.managerName} · {dateLabel(workDate)} (Москва)
      </p>
      <p className="muted">
        Сначала закройте все сессии сотрудника за этот день. Итог объединит доступные источники дня.
        Повтор команды вернёт существующее задание.
      </p>
      <button onClick={finalize} disabled={action.loading}>
        {action.loading
          ? 'Проверяем день…'
          : action.data
            ? 'Проверить / повторить завершение дня'
            : 'Завершить день и подготовить итог'}
      </button>
      {action.error && <ErrorNotice error={action.error} retry={finalize} />}
      {action.data && (
        <div aria-live="polite">
          <h3>
            Итог {action.data.id} · {label(action.data.status)}
          </h3>
          <p className="muted">
            Период: {instantLabel(action.data.periodStart)} — {instantLabel(action.data.periodEnd)}
          </p>
          {['pending', 'processing'].includes(action.data.status) && (
            <Notice>
              Готовим итоги смены. Нажмите повтор команды, чтобы получить актуальное состояние.
            </Notice>
          )}
          {action.data.status === 'failed' && (
            <Notice>Не удалось подготовить итог: {action.data.errorMessage}</Notice>
          )}
          {action.data.dailySummary && (
            <DailySummary summary={action.data.dailySummary} title="На следующую смену" />
          )}
        </div>
      )}
    </Card>
  );
}
