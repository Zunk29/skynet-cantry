import { useEffect, useState } from 'react';
import { Link, NavLink, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { api, type DTO } from '../api/client';
import { usePages, useResource } from '../api/hooks';
import { Card, Coverage, dateLabel, ErrorNotice, instantLabel, LoadState, Metric, moscowDate, Notice, Quality } from '../components/ui';
import { DialogueLink, Evidence, Modal } from '../components/Review';
import { Dialogues } from '../components/Dialogues';
import { DailySummary } from './Manager';

export function reportQuery(params: URLSearchParams, allowDispatch = false) {
  const dispatchId = allowDispatch ? params.get('dispatchId') ?? undefined : undefined;
  return {
    ...(dispatchId ? { dispatchId } : { from: params.get('from') ?? undefined, to: params.get('to') ?? undefined }),
    asOf: params.get('asOf') ?? undefined,
  };
}
export function contextQuery(params: URLSearchParams, allowDispatch = false) {
  const next = new URLSearchParams();
  for (const [key, value] of Object.entries(reportQuery(params, allowDispatch))) if (value) next.set(key, value);
  return next.toString() ? `?${next}` : '';
}
function useCanonicalPeriod(period?: DTO<'Period'>, allowDispatch = false) {
  const [params, setParams] = useSearchParams();
  useEffect(() => {
    const next = new URLSearchParams(params);
    if (allowDispatch && params.get('dispatchId')) {
      next.delete('from'); next.delete('to');
    } else if (period && !params.has('from') && !params.has('to')) {
      next.delete('dispatchId');
      next.set('from', moscowDate(period.start));
      next.set('to', moscowDate(new Date(new Date(period.end).getTime() - 1).toISOString()));
    }
    if (next.toString() !== params.toString()) setParams(next, { replace: true });
  }, [period, params, setParams, allowDispatch]);
}
export function PeriodFilter() {
  const [params, setParams] = useSearchParams();
  return <form key={`${params.get('from')}:${params.get('to')}`} className="filters" onSubmit={e => {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    const next = new URLSearchParams(params);
    next.delete('dispatchId'); next.delete('dialogue'); next.delete('reasonCode'); next.delete('kind');
    next.set('from', String(form.get('from'))); next.set('to', String(form.get('to')));
    setParams(next);
  }}>
    <PeriodDateInputs from={params.get('from') ?? ''} to={params.get('to') ?? ''} />
    <button type="submit">Показать период</button>
  </form>;
}
function PeriodDateInputs({ from, to }: { from: string; to: string }) {
  // The parent form's URL key remounts this draft on Back/Forward or filter change.
  const [draftFrom, setDraftFrom] = useState(from);
  return <>
    <label>С даты<input required name="from" type="date" value={draftFrom} onChange={e => setDraftFrom(e.target.value)} /></label>
    <label>По дату<input required name="to" type="date" defaultValue={to} min={draftFrom || undefined} /></label>
  </>;
}
export function SupervisorNavigation() {
  const [params] = useSearchParams();
  const suffix = contextQuery(params);
  return <nav className="section-nav" aria-label="Разделы руководителя">
    <NavLink to={`/supervisor/locations${suffix}`}>Населённые пункты</NavLink>
    <NavLink to={`/supervisor/teams${suffix}`}>Команды</NavLink>
    <NavLink to={`/supervisor/employees${suffix}`}>Сотрудники</NavLink>
    <NavLink to="/supervisor/sessions">Разбор материалов</NavLink>
  </nav>;
}
type CatalogKind = 'locations' | 'teams' | 'employees';
export function Catalog({ kind, selected }: { kind: CatalogKind; selected?: string }) {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const page = usePages<DTO<'Location'> | DTO<'Team'> | DTO<'Manager'>, { coverage?: DTO<'Coverage'>; reasonCode?: string | null }>(`catalog:${kind}`, (cursor, signal) => {
    const path = kind === 'employees' ? '/managers' : kind === 'teams' ? '/teams' : '/locations';
    return api.get(path, { query: { cursor, limit: 50 }, signal });
  });
  const caption = kind === 'locations' ? 'Населённый пункт' : kind === 'teams' ? 'Команда' : 'Сотрудник';
  return <div className="catalog">
    {page.loading && <Notice>Загрузка справочника…</Notice>}
    {page.error && <ErrorNotice error={page.error} retry={page.retry} />}
    <label>{caption}<select value={selected ?? ''} onChange={e => {
      if (e.target.value) navigate(`/supervisor/${kind}/${encodeURIComponent(e.target.value)}${contextQuery(params)}`);
    }}>
      <option value="" disabled>Выберите {caption.toLowerCase()}</option>
      {selected && !page.items.some(item => item.id === selected) && <option value={selected}>ID {selected} · не в загруженном списке</option>}
      {page.items.map(item => <option key={item.id} value={item.id}>{item.name} · {item.id}{'district' in item && item.district ? ` · ${item.district}` : ''}{'isActive' in item && !item.isActive ? ' · Неактивен' : ''}</option>)}
    </select></label>
    {page.data?.coverage && <Coverage coverage={page.data.coverage} reason={page.data.reasonCode} />}
    {!page.loading && !page.error && !page.items.length && <Notice>{page.data?.coverage === 'unavailable' ? 'Справочник недоступен' : 'Нет доступных объектов'}</Notice>}
    {page.more && <button onClick={page.more}>Ещё в справочнике</button>}
  </div>;
}
export function CatalogPage({ kind }: { kind: CatalogKind }) {
  return <><h1>{kind === 'locations' ? 'Населённые пункты' : kind === 'teams' ? 'Команды' : 'Сотрудники'}</h1><Catalog kind={kind} /><Notice>Выберите доступный объект. Данные другого объекта не подставляются автоматически.</Notice></>;
}
function DispatchFilter({ id, ready }: { id: string; ready: (value: boolean) => void }) {
  const [params, setParams] = useSearchParams();
  const dispatches = usePages<DTO<'Dispatch'>, { coverage?: DTO<'Coverage'>; reasonCode?: string | null }>(`dispatches:${id}`,
    (cursor, signal) => api.get('/locations/{id}/dispatches', { path: { id }, query: { cursor, limit: 100 }, signal }));
  const hasFilter = !!(params.get('dispatchId') || params.get('from') || params.get('to'));
  const items = dispatches.items;
  useEffect(() => {
    if (hasFilter) { ready(true); return; }
    ready(false);
    if (!dispatches.data || dispatches.loading || dispatches.error) return;
    // Fetch all schedule pages before explicitly selecting the latest allowed dispatch.
    if (dispatches.more) { dispatches.more(); return; }
    const latest = [...items].sort((a, b) => b.workDate.localeCompare(a.workDate) || b.id.localeCompare(a.id)).at(0);
    if (latest) {
      const next = new URLSearchParams(params);
      next.set('dispatchId', latest.id);
      setParams(next, { replace: true });
    } else ready(true);
  }, [hasFilter, dispatches.data, dispatches.loading, dispatches.error, items, id, params, setParams, ready]);
  const selected = params.get('dispatchId') ?? '';
  return <div className="filters">
    <label>Выезд<select value={selected} onChange={e => {
      if (!e.target.value) return;
      const next = new URLSearchParams(params);
      next.delete('from'); next.delete('to'); next.delete('dialogue'); next.delete('kind'); next.delete('reasonCode');
      next.set('dispatchId', e.target.value); setParams(next);
    }}><option value="" disabled>{params.has('from') ? 'Выбран период' : 'Нет выбранного выезда'}</option>
      {selected && !items.some(d => d.id === selected) && <option value={selected}>Выезд {selected} · не в загруженном списке</option>}
      {items.map(d => <option value={d.id} key={d.id}>{dateLabel(d.workDate)} · команда {d.teamId} · {d.mobileOfficeId}</option>)}</select></label>
    {dispatches.loading && <Notice>Загрузка расписания…</Notice>}
    {dispatches.error && <ErrorNotice error={dispatches.error} retry={dispatches.retry} />}
    {dispatches.data && <Coverage coverage={dispatches.data.coverage ?? 'complete'} reason={dispatches.data.reasonCode} />}
    {!dispatches.loading && dispatches.data && !items.length && <Notice>Выездов нет. Обзор использует доступные сессии; можно выбрать период.</Notice>}
  </div>;
}
export function LocationPage() {
  const { id = '' } = useParams();
  const [params] = useSearchParams();
  return <LocationContent key={id} id={id} params={params} />;
}
function LocationContent({ id, params }: { id: string; params: URLSearchParams }) {
  const [ready, setReady] = useState(false);
  const query = reportQuery(params, true);
  const overview = useResource(ready ? `location:${id}:${JSON.stringify(query)}` : null, signal => api.get('/locations/{id}/overview', { path: { id }, query, signal }));
  useCanonicalPeriod(overview.data?.period, true);
  return <><div className="heading"><p className="eyebrow">Оперативный отчёт</p><h1>Обзор населённого пункта</h1></div>
    <Catalog kind="locations" selected={id} /><DispatchFilter id={id} ready={setReady} /><PeriodFilter />
    {!ready && !params.has('dispatchId') && <Notice>Обзор ожидает выбора доступного выезда или периода.</Notice>}
    <LoadState resource={overview}>{data => <><div className="toolbar">
      {data.scope.dispatchId && <Link to={`/supervisor/sessions?dispatchId=${encodeURIComponent(data.scope.dispatchId)}`}>Разобрать материалы выезда</Link>}
    </div><Overview value={data} evidenceScope={{ kind: 'locations', id }} />
      {data.scope.dispatchId && <DispatchTeam id={id} dispatchId={data.scope.dispatchId} />}
    </>}</LoadState>
  </>;
}
function DispatchTeam({ id, dispatchId }: { id: string; dispatchId: string }) {
  const schedule = useResource(`dispatch-team:${id}`, async signal => {
    let cursor: string | undefined;
    const items: DTO<'Dispatch'>[] = [];
    do {
      const page = await api.get('/locations/{id}/dispatches', { path: { id }, query: { cursor, limit: 100 }, signal });
      items.push(...page.items); cursor = page.nextCursor ?? undefined;
    } while (cursor);
    return items;
  });
  const dispatch = schedule.data?.find(d => d.id === dispatchId);
  return dispatch ? <p className="toolbar"><Link to={`/supervisor/teams/${encodeURIComponent(dispatch.teamId)}?from=${dispatch.workDate}&to=${dispatch.workDate}`}>Команда {dispatch.teamId} этого выезда →</Link></p> : null;
}
export function TeamPage() {
  const { id = '' } = useParams();
  const [params] = useSearchParams();
  const query = reportQuery(params);
  const overview = useResource(`team:${id}:${JSON.stringify(query)}`, signal => api.get('/teams/{id}/overview', { path: { id }, query, signal }));
  useCanonicalPeriod(overview.data?.period);
  return <><h1>Обзор команды</h1><Catalog kind="teams" selected={id} /><PeriodFilter />
    <LoadState resource={overview}>{data => <>
      <Card title={data.team?.name ?? 'Команда недоступна'}><Coverage coverage={data.catalogCoverage} reason={data.catalogReasonCode} />
        <ul className="list">{data.members.map(manager => <li key={manager.id}><Link to={`/supervisor/employees/${manager.id}${contextQuery(params)}`}>{manager.name}{!manager.isActive && ' · Неактивен'}</Link></li>)}</ul>
        {!data.members.length && <Notice>Состав команды недоступен или пуст</Notice>}
      </Card>
      <Overview value={data} evidenceScope={{ kind: 'teams', id }} />
      <Card title="История выездов"><ul className="list">{data.dispatches.map(d => <li key={d.id}><Link to={`/supervisor/locations/${d.locationId}?dispatchId=${encodeURIComponent(d.id)}`}>{dateLabel(d.workDate)} · пункт {d.locationId} · {d.mobileOfficeId}</Link></li>)}</ul>{!data.dispatches.length && <Notice>Нет доступных выездов</Notice>}</Card>
      <Card title="Личные показатели">{data.memberOverviews.map(member => <details key={member.scope.id}><summary>{data.members.find(m => m.id === member.scope.id)?.name ?? `Сотрудник ${member.scope.id}`}</summary><Overview value={member} compact /></details>)}
        {!data.memberOverviews.length && <Notice>Нет личных отчётов</Notice>}</Card>
    </>}</LoadState>
  </>;
}
export function EmployeePage() {
  const { id = '' } = useParams();
  const [params, setParams] = useSearchParams();
  const query = reportQuery(params);
  const profile = useResource(`employee:${id}:${JSON.stringify(query)}`, signal => api.get('/managers/{id}/profile', { path: { id }, query, signal }));
  useCanonicalPeriod(profile.data?.overview.period);
  return <><h1>Профиль сотрудника</h1><Catalog kind="employees" selected={id} /><PeriodFilter />
    <LoadState resource={profile}>{data => {
      const selectedId = params.get('sessionId');
      const session = selectedId ? data.workSessions.find(s => s.id === selectedId) : undefined;
      return <>
        <Card title={data.manager.name}><p>{data.locationCount} населённых пунктов · {data.sessionCount} сессий{!data.manager.isActive && ' · Неактивен'}</p></Card>
        <Overview value={data.overview} compact />
        {data.summaryAvailability === 'unavailable' ? <Card title="Дневной итог"><Notice>Сводка недоступна: не все источники разрешены. Доступна обратная связь по разрешённым диалогам.</Notice><small>{data.summaryReasonCode}</small></Card>
          : data.latestDailySummary ? <><Coverage coverage={data.summaryCoverage} reason={data.summaryReasonCode} /><DailySummary summary={data.latestDailySummary} title="Последний опубликованный итог" /></>
            : <Card title="Первая смена"><Notice>Итоги появятся после закрытия рабочего дня</Notice></Card>}
        <Card title="Рабочие сессии"><label>Сессия для разбора<select value={selectedId ?? ''} onChange={e => {
          const next = new URLSearchParams(params); next.set('sessionId', e.target.value); next.delete('dialogue'); setParams(next);
        }}><option value="" disabled>Выберите сессию</option>
          {selectedId && !session && <option value={selectedId}>Сессия {selectedId} недоступна</option>}
          {data.workSessions.map(s => <option value={s.id} key={s.id}>{dateLabel(s.startedAt)} · {s.locationName} · {s.id}</option>)}</select></label>
          {!data.workSessions.length && <Notice>Нет доступных сессий</Notice>}
          {session && <Link to={`/supervisor/sessions/${session.id}/import`}>Разобрать материалы этой сессии →</Link>}
          {selectedId && !session && <Notice>Выбранная сессия недоступна; другая не подставлена</Notice>}
        </Card>
        {session && <Dialogues sessionId={session.id} />}
      </>;
    }}</LoadState>
  </>;
}
type EvidenceScope = { kind: 'locations' | 'teams'; id: string };
export function Overview({ value, evidenceScope, compact = false }: { value: DTO<'Overview'>; evidenceScope?: EvidenceScope; compact?: boolean }) {
  const [params, setParams] = useSearchParams();
  const [tab, setTab] = useState<'losses' | 'topics'>('losses');
  const [focusOpen, setFocusOpen] = useState(false);
  const evidence = (kind: DTO<'LossKind'>, reasonCode?: string) => {
    const next = new URLSearchParams(params); next.set('kind', kind);
    if (reasonCode) next.set('reasonCode', reasonCode); else next.delete('reasonCode');
    next.set('asOf', value.asOf); setParams(next);
  };
  const cell = (metric: DTO<'Metric'>, kind: DTO<'LossKind'>, reasonCode?: string) => <div>
    {metric.value !== null && metric.value > 0 && evidenceScope
      ? <button className="link-button" onClick={() => evidence(kind, reasonCode)}>{metric.value}<span className="sr-only"> · {kind === 'disconnected' ? 'Отключились' : 'Без заявки'} · {reasonCode ?? 'Все причины'}</span></button>
      : <span>{metric.value ?? 'Нет данных'}</span>}
    <Coverage coverage={metric.coverage} reason={metric.reasonCode} />
  </div>;
  return <div className="stack">
    <p className="report-meta">Область: {value.scope.kind === 'location' ? 'населённый пункт' : value.scope.kind === 'team' ? 'команда' : 'сотрудник'} {value.scope.id}{value.scope.dispatchId && ` · выезд ${value.scope.dispatchId}`}<br />
      Период: {instantLabel(value.period.start)} — {instantLabel(value.period.end)} (конец не включён), Москва<br />
      Срез: {instantLabel(value.asOf)} · <span className="badge">{value.source === 'production' ? 'Рабочие данные' : 'Учебные данные · demo'}</span></p>
    {value.sales.submittedDialogues && <Card title="Результаты консультаций"><div className="metrics">
      <Metric metric={value.sales.submittedDialogues} title="Оформлены заявки" />
      {value.sales.declinedDialogues && <Metric metric={value.sales.declinedDialogues} title="Отказы от заявки" />}
      {value.sales.terminationDialogues && <Metric metric={value.sales.terminationDialogues} title="Обращения на расторжение" />}
    </div>{value.sales.submissionConversion && <Metric metric={value.sales.submissionConversion} title="Оформление среди заявок и отказов" conversion />}<small>По результатам диалогов. Успех — оформленная заявка.</small></Card>}
    {value.source === 'production' && value.sales.applications.coverage === 'unavailable' ? <Card title="Подключения и оплаты"><p className="muted">На этом этапе оцениваем результат консультации и качество работы менеджера. Подключения и оплаты появятся после интеграции с CRM.</p></Card> : <Card title="Воронка новых клиентов"><div className="metrics">
      <Metric metric={value.sales.newVisits} title="Визиты новых клиентов" /><Metric metric={value.sales.applications} title="Подтверждённые заявки" /><Metric metric={value.sales.connected} title="Подключения" />
    </div><div className="metrics two"><Metric metric={value.sales.visitToApplication} title="Визит → заявка" conversion /><Metric metric={value.sales.applicationToConnection} title="Заявка → подключение" conversion /></div>
      <p className="muted">Охват: неизвестный тип — {value.sales.coverage.unknownClientType}, неизвестный исход — {value.sales.coverage.unknownOutcome}, заявки без привязки — {value.sales.coverage.unattributedApplications}, без внешнего ID — {value.sales.coverage.applicationsWithoutExternalId}.</p>
    </Card>}
    <div className={compact ? 'stack' : 'grid'}>
      <Card title="Обращения и потери">
        <div className="tabs" role="group" aria-label="Вид отчёта"><button aria-pressed={tab === 'losses'} onClick={() => setTab('losses')}>Причины потерь</button><button aria-pressed={tab === 'topics'} onClick={() => setTab('topics')}>Темы обращений</button></div>
        {tab === 'losses' ? <>
          <div className="loss-row headings"><span>Причина</span><b>Без заявки</b><b>Отключились</b></div>
          <div className="loss-row total"><b>По колонке</b>{cell(value.losses.withoutApplication, 'without_application')}{cell(value.losses.disconnected, 'disconnected')}</div>
          {value.losses.rows.map(row => <div className="loss-row" key={row.reasonCode}><span>{row.label}</span>{cell(row.withoutApplication, 'without_application', row.reasonCode)}{cell(row.disconnected, 'disconnected', row.reasonCode)}</div>)}
          {!value.losses.rows.length && <Notice>Причин для отображения нет</Notice>}
          <small>Визиты без заявки и подтверждённые отключения — разные единицы учёта.</small>
        </> : <><Metric metric={value.existingClientTopics.total} title="Визиты действующих клиентов" />{value.existingClientTopics.rows.map(row => <div className="topic-row" key={row.topicCode}><span>{row.label}</span><span>{row.count.value ?? 'Нет данных'}</span><Coverage coverage={row.count.coverage} reason={row.count.reasonCode} /></div>)}{!value.existingClientTopics.rows.length && <Notice>Нет тем обращений</Notice>}</>}
      </Card>
      <Quality value={value.quality} />
    </div>
    <Card title="Фокус для команды" className="accent">{value.focus ? <><h3>{value.focus.title}</h3><p>{value.focus.action}</p><p className="muted">{value.focus.affectedDialogues} из {value.focus.baseDialogues} диалогов</p>
      {value.focus.evidence.some(e => e.verificationState === 'unverified') && <small className="badge">Вывод анализа · не подтверждён внешним источником</small>}
      <button onClick={() => setFocusOpen(true)}>Подробнее</button>
    </> : <Notice>Данных для рекомендации пока недостаточно</Notice>}</Card>
    {focusOpen && value.focus && <Modal title="Источники фокуса" close={() => setFocusOpen(false)}><h3>{value.focus.title}</h3><p>{value.focus.action}</p><p>{value.focus.affectedDialogues} из {value.focus.baseDialogues} диалогов</p>
      {value.focus.evidence.map((e, i) => <article className="finding" key={i}><p>{e.description}</p>{e.verificationState === 'unverified' && <small className="badge">Вывод анализа</small>}{e.quote && <Evidence value={e.quote} />}<DialogueLink id={e.dialogueId} /></article>)}
      {!value.focus.evidence.length && <Notice>Доказательства не предоставлены</Notice>}
    </Modal>}
    {evidenceScope && params.get('kind') && <LossEvidence scope={evidenceScope} />}
  </div>;
}
function LossEvidence({ scope }: { scope: EvidenceScope }) {
  const [params, setParams] = useSearchParams();
  const rawKind = params.get('kind');
  const validKind = rawKind === 'disconnected' || rawKind === 'without_application';
  const kind = rawKind === 'disconnected' ? 'disconnected' : 'without_application';
  const query = { ...reportQuery(params, scope.kind === 'locations'), kind, reasonCode: params.get('reasonCode') ?? undefined } as const;
  const page = usePages<DTO<'LossEvidence'>, { coverage: DTO<'Coverage'>; reasonCode: string | null }>(validKind ? `evidence:${scope.kind}:${scope.id}:${JSON.stringify(query)}` : null,
    (cursor, signal) => api.get(scope.kind === 'locations' ? '/locations/{id}/losses/evidence' : '/teams/{id}/losses/evidence', { path: { id: scope.id }, query: { ...query, cursor, limit: 20 }, signal }));
  const close = () => { const next = new URLSearchParams(params); next.delete('kind'); next.delete('reasonCode'); setParams(next); };
  return <Modal title={!validKind ? 'Неизвестный вид потерь' : kind === 'disconnected' ? 'Основания отключений' : 'Визиты без заявки'} close={close}>
    {!validKind && <Notice>Недопустимый фильтр. Закройте окно и выберите ячейку отчёта.</Notice>}
    {page.loading && <Notice>Загрузка оснований…</Notice>}
    {page.error && <ErrorNotice error={page.error} retry={page.retry} />}
    {page.data && <Coverage coverage={page.data.coverage} reason={page.data.reasonCode} />}
    {page.items.map((e, i) => <article className="finding" key={i}><p>{e.reasonCode} · {instantLabel(e.eventAt)} · источник {e.reasonSource}</p>{e.reasonSource === 'analysis' && <small className="badge">Вывод анализа</small>}{e.quote && <Evidence value={e.quote} />}<DialogueLink id={e.dialogueId} /></article>)}
    {validKind && !page.loading && !page.error && !page.items.length && <Notice>Оснований в этой выборке нет</Notice>}
    {page.more && <button onClick={page.more}>Ещё основания</button>}
  </Modal>;
}
