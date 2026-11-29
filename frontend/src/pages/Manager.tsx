import { useEffect } from 'react';
import { api, type DTO } from '../api/client';
import { Workplace } from './Workplace';
import { useResource } from '../api/hooks';
import {
  Card,
  dateLabel,
  dialogueNumber,
  instantLabel,
  LoadState,
  Notice,
  Quality,
} from '../components/ui';
import { DialogueLink, Finding } from '../components/Review';
import { Dialogues } from '../components/Dialogues';
import { ReportCount } from '../components/ReportCharts';

const feedbackTopics: Record<string, string> = {
  'Уточнён адрес подключения': 'Уточнение адреса',
  'Подтверждён канал ответа': 'Согласование канала ответа',
};

export function DailySummary({ summary, title }: { summary: DTO<'DailySummary'>; title: string }) {
  return (
    <Card title={title} className="daily-summary">
      <p className="eyebrow">Сводка за день · {dateLabel(summary.workDate)}</p>
      <p>
        {summary.summaryText ??
          `Принято разборов: ${summary.reviewedDialogs} · Диалогов с замечаниями: ${summary.dialoguesWithFindings}`}
      </p>
      {summary.coverage === 'partial' && (
        <Notice>Частичный охват · Без пригодного разбора: {summary.unreviewedDialogs}</Notice>
      )}
      {summary.coverage === 'unavailable' && <Notice>Охват сводки недоступен</Notice>}
      {summary.strengthsText && (
        <div className="summary-narrative strengths">
          <h3>Сильные стороны</h3>
          <p>{summary.strengthsText}</p>
        </div>
      )}
      {summary.weaknessesText && (
        <div className="summary-narrative weaknesses">
          <h3>Над чем поработать</h3>
          <p>{summary.weaknessesText}</p>
        </div>
      )}
      {!summary.strengthsText && !summary.weaknessesText && (
        <p className="muted">Текстовый отчёт для этой сохранённой сводки ещё не подготовлен.</p>
      )}
      {summary.coverage === 'complete' && !summary.missedCriteria.length && (
        <Notice>Ошибок по методичке не зафиксировано</Notice>
      )}
    </Card>
  );
}
export function WorkSummary({ work }: { work: DTO<'WorkContext'> }) {
  const summary = work.lastPublishedDailySummary;
  return (
    <>
      {(work.currentDailySummaryStatus === 'pending' ||
        work.currentDailySummaryStatus === 'processing') && (
        <Card title="На следующую смену">
          <Notice>Готовим итоги смены</Notice>
        </Card>
      )}
      {work.currentDailySummaryStatus === 'failed' && (
        <Card title="На следующую смену">
          <Notice>Не удалось подготовить итог</Notice>
        </Card>
      )}
      {work.lastPublishedDailySummaryAvailability === 'unavailable' ? (
        <Card title="Итоги смены">
          <Notice>Сводка недоступна по области доступа</Notice>
        </Card>
      ) : summary ? (
        <DailySummary
          summary={summary}
          title={summary.workDate === work.workDate ? 'На следующую смену' : 'С прошлой смены'}
        />
      ) : !work.currentDailySummaryStatus ? (
        <Card title="Первая смена">
          <Notice>Итоги появятся после закрытия рабочего дня</Notice>
        </Card>
      ) : (
        work.currentDailySummaryStatus === 'completed' && (
          <Card title="Итоги смены">
            <Notice>Опубликованный итог пока недоступен. Обновите контекст смены.</Notice>
          </Card>
        )
      )}
    </>
  );
}
export function LatestError({ latest }: { latest: DTO<'DialogueListItem'> | null }) {
  const id = latest?.analysisStatus === 'completed' ? latest.id : null;
  const review = useResource(id ? `latest:${id}` : null, signal =>
    api.get('/dialogues/{id}/review', { path: { id: id! }, signal }),
  );
  if (!id) return null;
  if (review.loading || review.error)
    return (
      <Card title="Последний разбор">
        <LoadState resource={review}>{() => null}</LoadState>
      </Card>
    );
  const findings =
    review.data?.analysisStatus === 'completed'
      ? review.data.findings.filter(f => f.kind === 'manager_error')
      : [];
  if (!findings.length) return null;
  return (
    <Card title="Недочёты" className="accent latest-feedback">
      <p className="latest-dialogue-meta">
        Диалог {dialogueNumber(latest!.number, id)} ·{' '}
        <time dateTime={latest!.occurredAt}>{instantLabel(latest!.occurredAt)} МСК</time>
      </p>
      <p className="latest-dialogue-scope">Замечания только к этому разговору</p>
      {findings.map((finding, i) => (
        <details key={i}>
          <summary>{feedbackTopics[finding.title] ?? finding.title}</summary>
          <Finding value={finding} />
        </details>
      ))}
      <DialogueLink id={id}>Открыть последний диалог</DialogueLink>
    </Card>
  );
}
export function Manager({ me }: { me: DTO<'Me'> }) {
  const work = useResource('my-work', signal => api.get('/me/work', { signal }), true);
  useEffect(() => {
    if (me.source !== 'production') return;
    const timer = window.setInterval(() => {
      if (!document.hidden) work.retry();
    }, 10000);
    return () => window.clearInterval(timer);
  }, [me.source]);
  const session = work.data?.workSession;
  return (
    <>
      <section className="heading manager-heading">
        <div>
          <p className="eyebrow">Кабинет менеджера</p>
          <h1>Моя смена</h1>
          {work.data && (
            <p className="manager-location">
              {session?.locationName ?? 'Рабочая сессия ещё не открыта'}
              {work.data.workDate && <> · {dateLabel(work.data.workDate)}</>}
            </p>
          )}
        </div>
        <div className="manager-actions">
          {session && (
            <span className={`session-status ${session.endedAt ? '' : 'is-open'}`}>
              {session.endedAt ? 'Сессия закрыта' : 'Сессия открыта'}
            </span>
          )}
          <button onClick={work.retry} disabled={work.loading}>
            Обновить смену
          </button>
        </div>
      </section>
      <LoadState resource={work}>
        {data => (
          <div className="signal-report">
            <div className="report-kpis is-shift" role="group" aria-label="Ключевые показатели">
              <ReportCount
                title="Диалоги с оценкой"
                value={data.quality?.reviewedDialogs ?? null}
              />
              <ReportCount title="Оценено действий" value={data.quality?.evaluated ?? null} />
              <ReportCount title="Выполнено действий" value={data.quality?.met ?? null} />
            </div>
            <div className="report-grid shift-grid">
              <Quality value={data.quality} chart />
              <div className="shift-feedback">
                {me.source === 'production' && <Workplace me={me} changed={work.retry} />}
                <LatestError latest={data.latestDialogue} />
                <div className="stack" role="region" aria-label="Итоги рабочего дня">
                  <WorkSummary work={data} />
                </div>
              </div>
              <div className="shift-dialogues">
                {data.workSession ? (
                  <Dialogues
                    key={`${data.latestDialogue?.id}:${data.latestDialogue?.analysisStatus}`}
                    sessionId={data.workSession.id}
                    own
                  />
                ) : (
                  <Card title="Диалоги для разбора">
                    <Notice>Диалоги появятся после начала работы</Notice>
                  </Card>
                )}
              </div>
            </div>
          </div>
        )}
      </LoadState>
    </>
  );
}
