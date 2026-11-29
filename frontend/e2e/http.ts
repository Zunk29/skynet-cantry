import type { Page, Route } from '@playwright/test';
import type { components } from '../src/api/generated';
import {
  checked,
  dialogue,
  fixture,
  focusedOverview,
  managerMe,
  profile,
  review,
  sessions,
  supervisorMe,
  team,
  teamOverview,
  work,
} from '../tests/fixtures';

export async function mockHttp(page: Page, role: 'manager' | 'supervisor' = 'supervisor') {
  const calls: { path: string; method: string; key?: string; body: string | null }[] = [];
  const failures: string[] = [];
  let currentRole = role;
  let closed = false,
    uploadCount = 0,
    importPolls = 0,
    finalizeCount = 0;
  let failOverview = false,
    billingUnavailable = false;
  await page.route('**/health', route => route.fulfill({ json: { status: 'ok', source: 'demo' } }));
  const partial = checked('ImportJob', {
    ...fixture('ImportJob', 'import-partial'),
    errors: [
      {
        segmentKey: 'visit-b',
        code: 'temporary_failure',
        message: 'Временный сбой анализа.',
        retryable: true,
      },
    ],
  });
  let job = checked('ImportJob', {
    ...partial,
    status: 'queued',
    completedSegments: 0,
    failedSegments: 0,
    dialogues: [],
    errors: [],
  });
  async function send<K extends keyof components['schemas']>(
    route: Route,
    schema: K,
    value: unknown,
    status = 200,
  ) {
    await route.fulfill({
      status,
      contentType: 'application/json',
      body: JSON.stringify(checked(schema, value)),
    });
  }
  const error = (route: Route, status: number, code: string, message: string) =>
    send(route, 'ErrorResponse', { error: { code, message, requestId: 'browser-test' } }, status);
  await page.route('**/api/v2/**', async route => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname.replace('/api/v2', '');
    calls.push({
      path: path + url.search,
      method: req.method(),
      key: req.headers()['idempotency-key'],
      body: req.postData(),
    });
    if (path === '/demo/accounts')
      return send(route, 'DemoAccountList', {
        items: [
          {
            id: managerMe.accountId,
            name: managerMe.name,
            role: 'manager',
            managerId: managerMe.managerId,
          },
          {
            id: supervisorMe.accountId,
            name: supervisorMe.name,
            role: 'supervisor',
            managerId: null,
          },
        ],
        nextCursor: null,
      });
    if (path === '/demo/session') {
      currentRole = req.postDataJSON().accountId === 'supervisor' ? 'supervisor' : 'manager';
      return send(route, 'Me', currentRole === 'manager' ? managerMe : supervisorMe);
    }
    if (path === '/me')
      return send(route, 'Me', currentRole === 'manager' ? managerMe : supervisorMe);
    if (path === '/me/work') return send(route, 'WorkContext', work);
    if (/\/dialogues\/\d+\/review$/.test(path)) {
      const id = path.split('/')[2];
      if (['186', '187'].includes(id))
        return send(route, 'DialogueReview', {
          ...review,
          id,
          number: `УЧ-${id}`,
          workSessionId: '401',
          occurredAt: '2026-11-28T07:30:00Z',
        });
      if (path !== '/dialogues/188/review')
        return error(route, 404, 'not_found', 'Диалог недоступен.');
      return send(route, 'DialogueReview', review);
    }
    if (path.endsWith('/dialogues'))
      return send(route, 'DialogueList', { items: [dialogue], nextCursor: null });
    if (path === '/locations')
      return send(route, 'LocationList', fixture('LocationList', 'locations'));
    if (path.endsWith('/dispatches'))
      return send(route, 'DispatchList', fixture('DispatchList', 'dispatches'));
    if (path === '/locations/23/overview') {
      if (failOverview) return error(route, 500, 'internal_error', 'Временный сбой отчёта.');
      const value = billingUnavailable
        ? fixture('Overview', 'overview-billing-unavailable')
        : focusedOverview;
      return send(route, 'Overview', {
        ...value,
        scope: { ...value.scope, dispatchId: url.searchParams.get('dispatchId') },
        ...(url.searchParams.has('from') && url.searchParams.has('to')
          ? {
              period: {
                start: new Date(`${url.searchParams.get('from')}T00:00:00+03:00`).toISOString(),
                end: new Date(
                  new Date(`${url.searchParams.get('to')}T00:00:00+03:00`).getTime() + 86400000,
                ).toISOString(),
              },
            }
          : {}),
      });
    }
    if (path === '/teams')
      return send(route, 'TeamList', {
        items: [team],
        nextCursor: null,
        coverage: 'complete',
        reasonCode: null,
      });
    if (path === '/teams/team-1/overview') return send(route, 'TeamOverview', teamOverview);
    if (path === '/managers')
      return send(route, 'ManagerList', { items: teamOverview.members, nextCursor: null });
    if (path === '/managers/1/profile') return send(route, 'ManagerProfile', profile);
    if (path.endsWith('/losses/evidence'))
      return send(route, 'LossEvidenceList', fixture('LossEvidenceList', 'loss-evidence'));
    if (path === '/assignments')
      return send(route, 'AssignmentList', fixture('AssignmentList', 'assignments'));
    if (path === '/work-sessions' && req.method() === 'POST')
      return send(route, 'WorkSessionListItem', sessions.items[0]);
    if (path === '/work-sessions')
      return send(route, 'WorkSessionList', {
        ...sessions,
        items: sessions.items.map(s => ({ ...s, endedAt: closed ? '2026-11-29T13:00:00Z' : null })),
      });
    if (path === '/work-sessions/402/close') {
      closed = true;
      return send(route, 'WorkSessionListItem', {
        ...sessions.items[0],
        endedAt: '2026-11-29T13:00:00Z',
      });
    }
    if (path === '/imports') {
      uploadCount++;
      if (uploadCount === 1)
        return error(route, 500, 'internal_error', 'Приём временно недоступен.');
      return send(route, 'ImportJob', job, 202);
    }
    if (path === '/imports/import-1') {
      if (!['completed', 'partial'].includes(job.status))
        job =
          ++importPolls === 1 ? checked('ImportJob', { ...job, status: 'processing' }) : partial;
      return send(route, 'ImportJob', job);
    }
    if (path === '/imports/import-1/retry') {
      job = checked('ImportJob', {
        ...partial,
        status: 'completed',
        completedSegments: 2,
        failedSegments: 0,
        errors: [],
        dialogues: [
          ...partial.dialogues,
          { segmentKey: 'visit-b', dialogueId: '189', analysisStatus: 'completed' },
        ],
      });
      return send(route, 'ImportJob', job, 202);
    }
    if (path === '/managers/1/daily-summaries/2026-11-29/finalize') {
      if (!closed) return error(route, 409, 'conflict', 'Есть открытая сессия рабочего дня.');
      const pending = fixture('SummaryJob', 'summary-pending');
      const status = ['pending', 'processing', 'failed', 'completed'][Math.min(finalizeCount++, 3)];
      return send(
        route,
        'SummaryJob',
        {
          ...pending,
          status,
          managerId: '1',
          errorMessage: status === 'failed' ? 'Временный сбой подготовки.' : null,
          completedAt: status === 'completed' ? '2026-11-29T13:03:00Z' : null,
          dailySummary:
            status === 'completed'
              ? {
                  ...work.lastPublishedDailySummary,
                  managerId: '1',
                  workDate: '2026-11-29',
                  periodStart: pending.periodStart,
                  periodEnd: pending.periodEnd,
                }
              : null,
        },
        202,
      );
    }
    failures.push(`${req.method()} ${path}`);
    return error(route, 404, 'not_found', 'Объект недоступен.');
  });
  page.on('pageerror', error => failures.push(error.message));
  return {
    calls,
    failures,
    setOverviewError(value: boolean) {
      failOverview = value;
    },
    setBillingUnavailable(value: boolean) {
      billingUnavailable = value;
    },
  };
}
