import { api, type DTO } from '../api/client';
import { useResource } from '../api/hooks';
import { Card, dateLabel, LoadState, Notice, Quality } from '../components/ui';
import { DialogueLink, Finding } from '../components/Review';
import { Dialogues } from '../components/Dialogues';

export function DailySummary({ summary, title }: { summary: DTO<'DailySummary'>; title: string }) {
  return <Card title={title}><p className="eyebrow">{dateLabel(summary.workDate)}</p>
    <p>Принято разборов: {summary.reviewedDialogs} · Диалогов с замечаниями: {summary.dialoguesWithFindings}</p>
    {summary.coverage === 'partial' && <Notice>Частичный охват · Без пригодного разбора: {summary.unreviewedDialogs}</Notice>}
    {summary.coverage === 'unavailable' && <Notice>Охват сводки недоступен</Notice>}
    {summary.coverage === 'complete' && !summary.missedCriteria.length && <Notice>Ошибок по методичке не зафиксировано</Notice>}
    {summary.missedCriteria.map(item => <details key={`${item.rubricVersion}:${item.id}`}><summary>{item.label} <b>· {item.count} диалогов</b></summary>
      <ul className="list">{item.dialogueIds.map(id => <li key={id}><DialogueLink id={id} /></li>)}</ul></details>)}
  </Card>;
}
export function WorkSummary({ work }: { work: DTO<'WorkContext'> }) {
  const summary = work.lastPublishedDailySummary;
  return <>
    {(work.currentDailySummaryStatus === 'pending' || work.currentDailySummaryStatus === 'processing') && <Card title="На следующую смену"><Notice>Готовим итоги смены</Notice></Card>}
    {work.currentDailySummaryStatus === 'failed' && <Card title="На следующую смену"><Notice>Не удалось подготовить итог</Notice></Card>}
    {work.lastPublishedDailySummaryAvailability === 'unavailable'
      ? <Card title="Итоги смены"><Notice>Сводка недоступна по области доступа</Notice></Card>
      : summary ? <DailySummary summary={summary} title={summary.workDate === work.workDate ? 'На следующую смену' : 'С прошлой смены'} />
        : !work.currentDailySummaryStatus ? <Card title="Первая смена"><Notice>Итоги появятся после закрытия рабочего дня</Notice></Card>
          : work.currentDailySummaryStatus === 'completed' && <Card title="Итоги смены"><Notice>Опубликованный итог пока недоступен. Обновите контекст смены.</Notice></Card>}
  </>;
}
export function LatestError({ latest }: { latest: DTO<'DialogueListItem'> | null }) {
  const id = latest?.analysisStatus === 'completed' ? latest.id : null;
  const review = useResource(id ? `latest:${id}` : null, signal => api.get('/dialogues/{id}/review', { path: { id: id! }, signal }));
  if (!id) return null;
  if (review.loading || review.error) return <Card title="Последний разбор"><LoadState resource={review}>{() => null}</LoadState></Card>;
  const findings = review.data?.analysisStatus === 'completed' ? review.data.findings.filter(f => f.kind === 'manager_error') : [];
  if (!findings.length) return null;
  return <Card title="Последняя ошибка" className="accent">{findings.map((finding, i) => <Finding value={finding} key={i} />)}<DialogueLink id={id}>Открыть последний диалог</DialogueLink></Card>;
}
export function Manager({ me }: { me: DTO<'Me'> }) {
  const work = useResource('my-work', signal => api.get('/me/work', { signal }));
  return <><div className="heading"><p className="eyebrow">Личный кабинет</p><h1>Моя смена</h1><p>{me.name}</p></div><div className="toolbar"><button onClick={work.retry} disabled={work.loading}>Обновить смену</button></div>
    <LoadState resource={work}>{data => <>
      <Card title={data.workSession?.locationName ?? 'Рабочая сессия ещё не открыта'}><p>{data.workDate ? dateLabel(data.workDate) : 'Первый рабочий день впереди'} · {data.workSession ? data.workSession.endedAt ? 'Сессия закрыта' : 'Сессия открыта' : 'Нет сессии'}</p>
        {data.workSession && <small>Мобильный офис: {data.workSession.mobileOfficeId}</small>}
      </Card>
      <div className="grid"><div className="stack"><LatestError latest={data.latestDialogue} /><WorkSummary work={data} /></div>
        <div className="stack"><Quality value={data.quality} />{data.workSession ? <Dialogues sessionId={data.workSession.id} own /> : <Card title="Диалоги для разбора"><Notice>Диалоги появятся после начала работы</Notice></Card>}</div></div>
    </>}</LoadState>
  </>;
}
