import type { CSSProperties, ReactNode } from 'react';
import { ApiFailure, type DTO } from '../api/client';
import type { Resource } from '../api/hooks';

export const labels: Record<string, string> = {
  new: 'Новый клиент',
  existing: 'Действующий клиент',
  unknown: 'Тип не определён',
  manager: 'Менеджер',
  visitor: 'Посетитель',
  not_analyzed: 'Разбор ещё не получен',
  queued: 'В очереди',
  processing: 'Обрабатывается',
  completed: 'Готово',
  needs_review: 'Требует проверки',
  failed: 'Сбой обработки',
  pending: 'Ожидает обработки',
  partial: 'Частичный результат',
  application_created: 'Заявка по разговору (не подтверждение CRM)',
  application_declined: 'Без заявки',
  contract_termination: 'Запрос о расторжении',
  other: 'Другое обращение',
  undetermined: 'Исход не определён',
  met: 'Выполнено',
  missed: 'Не выполнено',
  not_applicable: 'Не применимо',
  unverifiable: 'Недостаточно данных',
};
export const label = (value: string) => labels[value] ?? value;
export const dialogueNumber = (number: string | null, id: string) =>
  `№ ${(number ?? id).replace(/^(?:№\s*)+/, '')}`;
export const percent = (ratio: number | null) =>
  ratio === null
    ? '—'
    : `${new Intl.NumberFormat('ru', { maximumFractionDigits: 1 }).format(ratio * 100)}%`;
export const qualityTone = (ratio: number | null) =>
  ratio === null ? 'neutral' : ratio >= 0.7 ? 'good' : ratio >= 0.45 ? 'warning' : 'bad';
export function moscowDate(instant: string) {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Europe/Moscow',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).formatToParts(new Date(instant));
  const part = (name: string) => parts.find(p => p.type === name)!.value;
  return `${part('year')}-${part('month')}-${part('day')}`;
}
export const dateLabel = (date: string) =>
  new Intl.DateTimeFormat('ru', {
    timeZone: 'Europe/Moscow',
    day: 'numeric',
    month: 'long',
    year: 'numeric',
  }).format(new Date(date.length === 10 ? `${date}T12:00:00+03:00` : date));
export const instantLabel = (date: string) =>
  new Intl.DateTimeFormat('ru', {
    timeZone: 'Europe/Moscow',
    dateStyle: 'short',
    timeStyle: 'short',
  }).format(new Date(date));

export function Card({
  title,
  children,
  className = '',
}: {
  title: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`card ${className}`}>
      <h2>{title}</h2>
      {children}
    </section>
  );
}
export function Notice({ children }: { children: ReactNode }) {
  return <p className="notice">{children}</p>;
}
export function ErrorNotice({ error, retry }: { error: Error; retry?: () => void }) {
  return (
    <div className="error" role="alert">
      <p>
        {error instanceof ApiFailure && error.status === 404
          ? 'Объект отсутствует или недоступен. Другие данные не подставлены.'
          : error.message}
      </p>
      {error instanceof ApiFailure && (
        <small>
          {error.detail.code} · запрос {error.detail.requestId}
          {error.status === 409 ? ' · Проверьте открытые сессии и состояние рабочего дня.' : ''}
        </small>
      )}
      {retry && <button onClick={retry}>Повторить</button>}
    </div>
  );
}
export function LoadState<T>({
  resource,
  children,
}: {
  resource: Resource<T>;
  children: (data: T) => ReactNode;
}) {
  if (resource.loading)
    return (
      <p role="status" className="notice">
        Загрузка…
      </p>
    );
  if (resource.error) return <ErrorNotice error={resource.error} retry={resource.retry} />;
  return resource.data === undefined ? null : children(resource.data);
}
export function Coverage({
  coverage,
  reason,
}: {
  coverage: DTO<'Coverage'>;
  reason?: string | null;
}) {
  const explanation: Record<string, string> = {
    source_unavailable: 'Интеграция с учётной системой ещё не подключена',
    unknown_client_type: 'Тип клиента указан не во всех обращениях',
    zero_base: 'Появится после первых подходящих обращений',
  };
  return coverage === 'complete' ? null : (
    <small className="coverage">
      {reason && explanation[reason]
        ? explanation[reason]
        : coverage === 'partial'
          ? 'По доступным обращениям'
          : 'Ожидаем поступления данных'}
    </small>
  );
}
export function Metric({
  metric,
  title,
  conversion = false,
}: {
  metric: DTO<'Metric'> | DTO<'ConversionMetric'>;
  title: string;
  conversion?: boolean;
}) {
  return (
    <div className="metric">
      <span>{title}</span>
      <strong className={metric.value === null ? 'report-value-empty' : undefined}>
        {metric.value === null ? (
          <>
            <span aria-hidden="true">—</span>
            <span className="sr-only">Нет данных</span>
          </>
        ) : conversion ? (
          percent(metric.value)
        ) : (
          metric.value
        )}
      </strong>
      {conversion && metric.numerator != null && metric.denominator != null && (
        <small>
          База расчёта: {metric.numerator} из {metric.denominator}
        </small>
      )}
      <Coverage coverage={metric.coverage} reason={metric.reasonCode} />
    </div>
  );
}
export function Quality({
  value,
  chart = false,
}: {
  value: DTO<'Quality'> | null;
  chart?: boolean;
}) {
  if (!value)
    return (
      <Card title="Методичка подключения">
        <Notice>— · Нет пригодной оценки</Notice>
      </Card>
    );
  return (
    <Card title="Методичка подключения" className={chart ? 'report-quality' : undefined}>
      <div className={`quality-total ${qualityTone(value.ratio)}`}>
        {chart ? (
          <>
            <div
              className={`quality-ring ${value.ratio === null ? 'is-unknown' : ''}`}
              style={
                {
                  '--quality-progress': `${Math.min(1, Math.max(0, value.ratio ?? 0))}turn`,
                } as CSSProperties
              }
            >
              <strong aria-hidden={value.ratio === null}>{percent(value.ratio)}</strong>
            </div>
            <div className="quality-basis">
              <b>{value.ratio === null ? 'Нет пригодной оценки' : 'Выполнение методички'}</b>
              <span>
                {value.met} из {value.evaluated} действий
              </span>
              <span>{value.reviewedDialogs} диалогов с оценкой</span>
            </div>
          </>
        ) : (
          <>
            <strong>{percent(value.ratio)}</strong>
            <span>
              {value.met} из {value.evaluated} действий · {value.reviewedDialogs} диалогов с оценкой
            </span>
          </>
        )}
      </div>
      {value.reasonCode &&
        (!chart || !['zero_base', 'no_evaluated_criteria'].includes(value.reasonCode)) && (
          <small>{value.reasonCode}</small>
        )}
      {!value.criteria.length && <Notice>Оценки критериев пока нет</Notice>}
      {value.criteria.map(item => {
        const ratio = item.evaluated ? item.met / item.evaluated : null;
        return (
          <div
            className={`criterion ${qualityTone(ratio)}`}
            key={`${item.rubricVersion}:${item.id}`}
          >
            <div>
              <span>{item.label}</span>
              <b>
                {percent(ratio)} · {item.met}/{item.evaluated}
              </b>
            </div>
            <div className="bar" aria-hidden="true">
              <span style={{ width: `${(ratio ?? 0) * 100}%` }} />
            </div>
          </div>
        );
      })}
    </Card>
  );
}
