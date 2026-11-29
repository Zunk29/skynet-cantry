import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { LatestError, WorkSummary } from '../src/pages/Manager';
import {
  dateLabel,
  dialogueNumber,
  instantLabel,
  Metric,
  moscowDate,
  Quality,
  qualityTone,
} from '../src/components/ui';
import { ReviewBody, DialogueLink, ReviewOverlay } from '../src/components/Review';
import { Overview, reportQuery } from '../src/pages/Supervisor';
import { checked, dialogue, fixture, focusedOverview, overview, review, work } from './fixtures';

function respond(value: unknown, status = 200) {
  return new Response(JSON.stringify(value), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}
function router(children: React.ReactNode) {
  return <MemoryRouter>{children}</MemoryRouter>;
}
describe('M06 feedback', () => {
  it('shows the previous-shift narrative with separate strengths and weaknesses', () => {
    const summary = {
      ...work.lastPublishedDailySummary!,
      summaryText: 'За смену учтено диалогов: 3. Пригодных разборов: 2.',
      strengthsText: 'Выяснение потребностей выполнено в двух оценённых разговорах.',
      weaknessesText: 'Стоит подробнее объяснять разовые платежи.',
    };
    render(router(<WorkSummary work={{ ...work, lastPublishedDailySummary: summary }} />));
    expect(screen.getByText('С прошлой смены')).toBeVisible();
    expect(screen.getByText(summary.summaryText)).toBeVisible();
    expect(screen.getByRole('heading', { name: 'Сильные стороны' })).toBeVisible();
    expect(screen.getByText(summary.strengthsText)).toBeVisible();
    expect(screen.getByRole('heading', { name: 'Над чем поработать' })).toBeVisible();
    expect(screen.getByText(summary.weaknessesText)).toBeVisible();
  });
  it('names the shortcoming as a topic rather than a completed action', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      respond({
        ...review,
        findings: [
          {
            ...review.findings.find(item => item.kind === 'manager_error')!,
            title: 'Уточнён адрес подключения',
          },
        ],
      }),
    );
    render(router(<LatestError latest={dialogue} />));
    expect(await screen.findByText('Уточнение адреса', { selector: 'summary' })).toBeVisible();
  });
  it('labels the latest conversation independently of the previous-day summary', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(respond(review));
    render(
      router(
        <>
          <LatestError latest={dialogue} />
          <WorkSummary work={work} />
        </>,
      ),
    );
    await screen.findByText('Недочёты');
    const latestCard = screen.getByRole('heading', { name: 'Недочёты' }).closest('section')!;
    expect(
      within(latestCard).getByText(`${instantLabel(dialogue.occurredAt)} МСК`),
    ).toHaveAttribute('dateTime', dialogue.occurredAt);
    expect(within(latestCard).getByText('Замечания только к этому разговору')).toBeVisible();
    expect(within(latestCard).queryByText('С прошлой смены')).not.toBeInTheDocument();
    expect(
      screen.getByText(`Сводка за день · ${dateLabel(work.lastPublishedDailySummary!.workDate)}`),
    ).toBeVisible();
  });
  it('keeps evidence behind expandable feedback without removing it', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(respond(review));
    render(router(<LatestError latest={dialogue} />));
    await screen.findByText('Недочёты');
    const finding = review.findings.find(item => item.kind === 'manager_error')!;
    const toggle = screen.getByText(finding.title, { selector: 'summary' });
    expect(toggle.closest('details')).not.toHaveAttribute('open');
    fireEvent.click(toggle);
    expect(toggle.closest('details')).toHaveAttribute('open');
    for (const description of within(toggle.closest('details')!).getAllByText(
      finding.description,
    )) {
      expect(description).toBeVisible();
    }
  });
  it.each([['queued'], ['processing'], ['not_analyzed'], ['needs_review'], ['failed']] as const)(
    'does not request latest %s review',
    async status => {
      const fetch = vi.spyOn(globalThis, 'fetch');
      render(router(<LatestError latest={{ ...dialogue, analysisStatus: status }} />));
      expect(fetch).not.toHaveBeenCalled();
      expect(screen.queryByText('Недочёты')).not.toBeInTheDocument();
    },
  );
  it('hides previous error as soon as latest becomes processing', async () => {
    const fetch = vi.spyOn(globalThis, 'fetch').mockResolvedValue(respond(review));
    const view = render(router(<LatestError latest={dialogue} />));
    expect(await screen.findByText('Недочёты')).toBeVisible();
    view.rerender(
      router(<LatestError latest={{ ...dialogue, id: '999', analysisStatus: 'processing' }} />),
    );
    expect(screen.queryByText('Недочёты')).not.toBeInTheDocument();
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it('does not search older visits when completed latest has no manager_error', async () => {
    const fetch = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      respond(
        checked('DialogueReview', {
          ...review,
          findings: review.findings.filter(f => f.kind === 'client_problem'),
        }),
      ),
    );
    render(router(<LatestError latest={dialogue} />));
    await waitFor(() => expect(screen.queryByText('Загрузка…')).not.toBeInTheDocument());
    expect(screen.queryByText('Недочёты')).not.toBeInTheDocument();
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it('reports latest HTTP failure and retries the same ID', async () => {
    const fetch = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(respond(fixture('ErrorResponse', 'error'), 500))
      .mockResolvedValueOnce(respond(review));
    render(router(<LatestError latest={dialogue} />));
    await screen.findByRole('alert');
    fireEvent.click(screen.getByRole('button', { name: 'Повторить' }));
    expect(await screen.findByText('Недочёты')).toBeVisible();
    expect(fetch.mock.calls.every(([url]) => String(url).includes('/dialogues/188/review'))).toBe(
      true,
    );
  });
  it('keeps previous-summary title and partial counts without per-criterion controls', () => {
    render(router(<WorkSummary work={{ ...work, currentDailySummaryStatus: 'processing' }} />));
    expect(screen.getByText('С прошлой смены')).toBeVisible();
    expect(screen.getByText('Готовим итоги смены')).toBeVisible();
    expect(screen.getByText(/Без пригодного разбора: 1/)).toBeVisible();
    expect(screen.queryByText('Объяснили стоимость')).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Диалог 187' })).not.toBeInTheDocument();
  });
  it('names a published current-day summary for next shift', () => {
    render(
      router(
        <WorkSummary work={{ ...work, workDate: work.lastPublishedDailySummary!.workDate }} />,
      ),
    );
    expect(screen.getByText('На следующую смену')).toBeVisible();
    expect(screen.queryByText('С прошлой смены')).not.toBeInTheDocument();
  });
  it('shows first-shift empty state', () => {
    render(router(<WorkSummary work={fixture('WorkContext', 'work-first-day')} />));
    expect(screen.getByText('Итоги появятся после закрытия рабочего дня')).toBeVisible();
  });
  it('distinguishes failed summary from first shift', () => {
    render(
      router(
        <WorkSummary
          work={{ ...work, lastPublishedDailySummary: null, currentDailySummaryStatus: 'failed' }}
        />,
      ),
    );
    expect(screen.getByText('Не удалось подготовить итог')).toBeVisible();
    expect(screen.queryByText('Первая смена')).not.toBeInTheDocument();
  });
  it('only claims no errors for complete coverage', () => {
    const summary = {
      ...work.lastPublishedDailySummary!,
      missedCriteria: [],
      dialoguesWithFindings: 0,
    };
    const view = render(
      router(
        <WorkSummary
          work={{ ...work, lastPublishedDailySummary: { ...summary, coverage: 'partial' } }}
        />,
      ),
    );
    expect(screen.queryByText('Ошибок по методичке не зафиксировано')).not.toBeInTheDocument();
    view.rerender(
      router(
        <WorkSummary
          work={{
            ...work,
            lastPublishedDailySummary: { ...summary, coverage: 'complete', unreviewedDialogs: 0 },
          }}
        />,
      ),
    );
    expect(screen.getByText('Ошибок по методичке не зафиксировано')).toBeVisible();
  });
});
describe('quality and business semantics', () => {
  it.each([
    ['21', '№ 21'],
    ['№ 21', '№ 21'],
    ['№21', '№ 21'],
    ['№ № 21', '№ 21'],
    ['УЧ-21', '№ УЧ-21'],
    [null, '№ 188'],
  ])('formats dialogue number %s with exactly one prefix', (number, expected) => {
    expect(dialogueNumber(number, '188')).toBe(expected);
  });
  it.each([
    [0.44, 'bad'],
    [0.45, 'warning'],
    [0.7, 'good'],
    [null, 'neutral'],
  ] as const)('uses raw ratio %s for %s', (ratio, tone) => expect(qualityTone(ratio)).toBe(tone));
  it('does not round into a higher quality band', () =>
    expect(qualityTone(0.69999)).toBe('warning'));
  it('derives the working day from the session in Moscow, not the local clock', () => {
    expect(moscowDate('2026-11-28T21:30:00Z')).toBe('2026-11-29');
    expect(moscowDate('2026-11-29T20:59:59Z')).toBe('2026-11-29');
  });
  it('renders null quality as dash, actual criterion label and business null as no data', () => {
    render(
      <>
        <Quality value={work.quality} />
        <Metric
          metric={checked('Metric', { value: null, coverage: 'unavailable' })}
          title="Подключения"
        />
      </>,
    );
    expect(screen.getAllByText('—')).toHaveLength(2);
    expect(screen.getByText('Ожидаем поступления данных')).toBeVisible();
  });
  it('displays partial conversions without inventing ratios', () => {
    const sales = fixture('Sales', 'sales-partial');
    render(<Metric metric={sales.visitToApplication} title="Конверсия" conversion />);
    expect(screen.getByText('—')).toBeVisible();
    expect(screen.getByText(/По доступным обращениям/)).toBeVisible();
  });
  it('keeps loss columns separate and displays full focus sources', () => {
    render(
      router(<Overview value={focusedOverview} evidenceScope={{ kind: 'locations', id: '23' }} />),
    );
    expect(screen.getByText('Без заявки')).toBeVisible();
    expect(screen.getByText('Отключились')).toBeVisible();
    expect(screen.queryByText('Всего потерь')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Подробнее' }));
    const modal = screen.getByRole('dialog');
    expect(within(modal).getByText(focusedOverview.focus!.action)).toBeVisible();
    expect(within(modal).getAllByRole('link').length).toBe(focusedOverview.focus!.evidence.length);
  });
  it('shows insufficient evidence rather than making a focus', () => {
    render(router(<Overview value={{ ...overview, focus: null }} />));
    expect(screen.getByText('Данных для рекомендации пока недостаточно')).toBeVisible();
  });
});
describe('review and URL', () => {
  it('renders full ordered replies and real evidence, no timestamps or HTML injection', () => {
    render(
      router(
        <ReviewBody
          review={{
            ...review,
            replies: [
              { ...review.replies[0], text: '<img src=x onerror=alert(1)>' },
              review.replies[1],
            ],
          }}
        />,
      ),
    );
    expect(screen.getByText('<img src=x onerror=alert(1)>')).toBeVisible();
    expect(document.querySelector('img')).toBeNull();
    expect(screen.getAllByText(review.replies[1].text).length).toBe(2);
    expect(screen.getAllByText('Действие в расшифровке не найдено').length).toBeGreaterThan(0);
    expect(screen.queryByText('07:30')).not.toBeInTheDocument();
  });
  it('stores dialogue in URL, closes native dialog on cancel and restores focus', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(respond(review));
    render(
      router(
        <>
          <DialogueLink id="188">Открыть визит</DialogueLink>
          <ReviewOverlay />
        </>,
      ),
    );
    const opener = screen.getByRole('link');
    opener.focus();
    fireEvent.click(opener);
    expect(await screen.findByRole('dialog')).toBeVisible();
    fireEvent(
      screen.getByRole('dialog'),
      new Event('cancel', { bubbles: false, cancelable: true }),
    );
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(opener).toHaveFocus();
  });
  it('keeps direct unknown dialogue on 404, without substitute', async () => {
    const fetch = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      respond(
        checked('ErrorResponse', {
          error: { code: 'not_found', message: 'Недоступен', requestId: 'test' },
        }),
        404,
      ),
    );
    render(
      <MemoryRouter initialEntries={['/manager?dialogue=999']}>
        <ReviewOverlay />
      </MemoryRouter>,
    );
    expect(await screen.findByText(/Объект отсутствует или недоступен/)).toBeVisible();
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][0]).toBe('/api/v2/dialogues/999/review');
  });
  it('excludes dates when a dispatch is selected', () => {
    expect(
      reportQuery(
        new URLSearchParams('dispatchId=d1&from=2026-11-28&to=2026-11-29&dialogue=188'),
        true,
      ),
    ).toEqual({ dispatchId: 'd1', asOf: undefined });
    expect(reportQuery(new URLSearchParams('from=2026-11-28&to=2026-11-29&dialogue=188'))).toEqual({
      from: '2026-11-28',
      to: '2026-11-29',
      asOf: undefined,
    });
  });
});
