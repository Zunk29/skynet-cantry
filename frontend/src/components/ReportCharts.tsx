import type { DTO } from '../api/client';
import { Card, Coverage, Metric, Notice } from './ui';

const countLabel = new Intl.NumberFormat('ru');
type OutcomeMetric = { label: string; metric: DTO<'Metric'> };

export function ReportCount({ title, value }: { title: string; value: number | null }) {
  return (
    <div className="metric">
      <span>{title}</span>
      <strong className={value === null ? 'report-value-empty' : undefined}>
        {value === null ? 'Нет данных' : countLabel.format(value)}
      </strong>
    </div>
  );
}

export function SalesMetrics({ sales, quality }: { sales: DTO<'Sales'>; quality: DTO<'Quality'> }) {
  return (
    <div className="report-kpis" role="group" aria-label="Ключевые показатели">
      <Metric metric={sales.newVisits} title="Визиты новых клиентов" />
      <Metric metric={sales.applications} title="Подтверждённые заявки" />
      <Metric metric={sales.connected} title="Подключения" />
      <ReportCount title="Диалоги с оценкой" value={quality.reviewedDialogs} />
    </div>
  );
}

export function ConsultationMetrics({
  outcomes,
  quality,
}: {
  outcomes: OutcomeMetric[];
  quality: DTO<'Quality'>;
}) {
  return (
    <div className="report-kpis" role="group" aria-label="Ключевые показатели">
      {outcomes.map(({ label, metric }) => (
        <Metric key={label} title={label} metric={metric} />
      ))}
      <ReportCount title="Диалоги с оценкой" value={quality.reviewedDialogs} />
    </div>
  );
}

export function ConsultationChart({
  outcomes,
  conversion,
}: {
  outcomes: OutcomeMetric[];
  conversion?: DTO<'ConversionMetric'> | null;
}) {
  const max = Math.max(0, ...outcomes.map(({ metric }) => metric.value ?? 0));
  return (
    <Card title="Результаты консультаций" className="report-outcomes">
      <ul className="report-topics" role="list">
        {outcomes.map(({ label, metric }) => (
          <li key={label}>
            <div className="report-topic-count">
              <span>{label}</span>
              <b>{metric.value ?? 'Нет данных'}</b>
            </div>
            <CountBar value={metric.value} max={max} />
            <Coverage coverage={metric.coverage} reason={metric.reasonCode} />
          </li>
        ))}
      </ul>
      {conversion && (
        <Metric metric={conversion} title="Оформление среди заявок и отказов" conversion />
      )}
      <small>Исходы по разговорам. Подтверждение заявки учитывается в коммерческой воронке.</small>
    </Card>
  );
}

export function SalesChart({ sales }: { sales: DTO<'Sales'> }) {
  const stages = [
    { label: 'Визиты', value: sales.newVisits.value },
    { label: 'Заявки', value: sales.applications.value },
    { label: 'Подключено', value: sales.connected.value },
  ];
  const max = Math.max(0, ...stages.map(stage => stage.value ?? 0));
  const step = Math.max(1, Math.ceil(max / 4));
  const ceiling = step * 4;

  return (
    <Card title="Воронка новых клиентов" className="report-sales">
      {stages.every(stage => stage.value === null) ? (
        <Notice>Нет данных для построения воронки</Notice>
      ) : (
        <figure className="sales-chart" aria-label="Число визитов, заявок и подключений">
          <div className="sales-axis" aria-hidden="true">
            {[4, 3, 2, 1, 0].map(tick => (
              <span key={tick}>{countLabel.format(tick * step)}</span>
            ))}
          </div>
          <ul className="sales-columns" role="list">
            {stages.map(({ label, value }) => (
              <li key={label}>
                <div className="sales-track">
                  <div
                    className={`sales-level ${value === null ? 'is-unknown' : value === 0 ? 'is-zero' : ''}`}
                    style={value === null ? undefined : { height: `${(value / ceiling) * 100}%` }}
                  >
                    <span className="sales-count">
                      {value === null ? (
                        <>
                          <span aria-hidden="true">—</span>
                          <span className="sr-only">Нет данных</span>
                        </>
                      ) : (
                        countLabel.format(value)
                      )}
                    </span>
                    {value !== null && <span className="sales-fill" aria-hidden="true" />}
                  </div>
                </div>
                <span className="sales-label">{label}</span>
              </li>
            ))}
          </ul>
        </figure>
      )}
      <div className="report-conversions">
        <Metric metric={sales.visitToApplication} title="Визит → заявка" conversion />
        <Metric metric={sales.applicationToConnection} title="Заявка → подключение" conversion />
      </div>
      <details className="report-source-details">
        <summary>Охват данных воронки</summary>
        <dl>
          <div>
            <dt>Тип клиента неизвестен</dt>
            <dd>{sales.coverage.unknownClientType}</dd>
          </div>
          <div>
            <dt>Исход визита неизвестен</dt>
            <dd>{sales.coverage.unknownOutcome}</dd>
          </div>
          <div>
            <dt>Заявки без привязки к визиту</dt>
            <dd>{sales.coverage.unattributedApplications}</dd>
          </div>
          <div>
            <dt>Заявки без внешнего ID</dt>
            <dd>{sales.coverage.applicationsWithoutExternalId}</dd>
          </div>
        </dl>
      </details>
    </Card>
  );
}

export function CountBar({ value, max }: { value: number | null; max: number }) {
  if (value === null) return null;
  return (
    <div className="report-count-bar" aria-hidden="true">
      <span style={{ width: `${max > 0 ? (value / max) * 100 : 0}%` }} />
    </div>
  );
}

export function TopicsChart({ topics }: { topics: DTO<'ExistingClientTopics'> }) {
  const max = Math.max(0, ...topics.rows.map(row => row.count.value ?? 0));
  return (
    <>
      <Metric metric={topics.total} title="Визиты действующих клиентов" />
      {topics.rows.length ? (
        <ul className="report-topics" role="list">
          {topics.rows.map(row => (
            <li key={row.topicCode}>
              <div className="report-topic-count">
                <span>{row.label}</span>
                <b>{row.count.value ?? 'Нет данных'}</b>
              </div>
              <CountBar value={row.count.value} max={max} />
              <Coverage coverage={row.count.coverage} reason={row.count.reasonCode} />
            </li>
          ))}
        </ul>
      ) : (
        <Notice>Нет тем обращений</Notice>
      )}
    </>
  );
}
