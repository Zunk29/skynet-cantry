import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import { api, ApiFailure, clearRequests } from '../src/api/client';
import { usePages, useResource } from '../src/api/hooks';
import { useAction } from '../src/api/action';
import { App } from '../src/App';
import { LocationPage } from '../src/pages/Supervisor';
import { Route, Routes } from 'react-router-dom';
import { checked, dialogue, fixture, managerMe, supervisorMe, work } from './fixtures';

const response = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } });
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(r => {
    resolve = r;
  });
  return { promise, resolve };
}
it('HTTP client uses same-origin cookie and reports typed failures, never fixtures', async () => {
  const fetch = vi
    .spyOn(globalThis, 'fetch')
    .mockResolvedValue(response(fixture('ErrorResponse', 'error'), 500));
  await expect(api.get('/me')).rejects.toBeInstanceOf(ApiFailure);
  expect(fetch).toHaveBeenCalledWith(
    '/api/v2/me',
    expect.objectContaining({ credentials: 'same-origin' }),
  );
  expect(fetch).toHaveBeenCalledTimes(1);
});
it('network failure remains a failure, with no fallback', async () => {
  vi.spyOn(globalThis, 'fetch').mockRejectedValue(new TypeError('offline'));
  await expect(api.get('/me/work')).rejects.toThrow('offline');
});
it('clearRequests rejects stale responses even when a transport ignores abort', async () => {
  const pending = deferred<Response>();
  vi.spyOn(globalThis, 'fetch').mockReturnValue(pending.promise);
  const request = api.get('/me');
  clearRequests();
  pending.resolve(response(managerMe));
  await expect(request).rejects.toMatchObject({ name: 'AbortError' });
});
it('selector ignores out-of-order results and hides previous data immediately', async () => {
  const a = deferred<string>(),
    b = deferred<string>();
  const loader = vi.fn((key: string) => (key === 'a' ? a.promise : b.promise));
  const view = renderHook(({ id }) => useResource(id, () => loader(id)), {
    initialProps: { id: 'a' },
  });
  view.rerender({ id: 'b' });
  await act(async () => b.resolve('B'));
  expect(view.result.current.data).toBe('B');
  await act(async () => a.resolve('A'));
  expect(view.result.current.data).toBe('B');
  view.rerender({ id: 'c' });
  expect(view.result.current.data).toBeUndefined();
});
it('pagination appends a cursor page and resets on context change', async () => {
  const loader = vi.fn(async (cursor: string | undefined) =>
    cursor ? { items: ['b'], nextCursor: null } : { items: ['a'], nextCursor: 'next' },
  );
  const view = renderHook(({ id }) => usePages(id, loader), { initialProps: { id: 'one' } });
  await waitFor(() => expect(view.result.current.items).toEqual(['a']));
  act(() => view.result.current.more!());
  await waitFor(() => expect(view.result.current.items).toEqual(['a', 'b']));
  expect(loader).toHaveBeenLastCalledWith('next', expect.any(AbortSignal));
  view.rerender({ id: 'two' });
  expect(view.result.current.items).toEqual([]);
  await waitFor(() => expect(view.result.current.items).toEqual(['a']));
  view.rerender({ id: 'one' });
  await waitFor(() => expect(view.result.current.items).toEqual(['a']));
  expect(loader).toHaveBeenLastCalledWith(undefined, expect.any(AbortSignal));
});
it('mutation results cannot navigate or populate a replacement selector context', async () => {
  const pending = deferred<string>();
  const view = renderHook(({ id }) => useAction<string>(id), {
    initialProps: { id: 'first-session' },
  });
  let running!: Promise<string | undefined>;
  act(() => {
    running = view.result.current.run(() => pending.promise);
  });
  view.rerender({ id: 'replacement-session' });
  await act(async () => {
    pending.resolve('old-job');
    await running;
  });
  expect(await running).toBeUndefined();
  expect(view.result.current.data).toBeUndefined();
  expect(view.result.current.loading).toBe(false);
});
it('location failure has retry and never shows another object', async () => {
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async url => {
    if (String(url).includes('/dispatches'))
      return response(
        checked('DispatchList', {
          items: [],
          nextCursor: null,
          coverage: 'unavailable',
          reasonCode: 'schedule_unavailable',
        }),
      );
    if (String(url).includes('/locations?')) return response(fixture('LocationList', 'locations'));
    if (String(url).includes('/overview'))
      return response(
        checked('ErrorResponse', {
          error: { code: 'not_found', message: 'Нет доступа', requestId: 'x' },
        }),
        404,
      );
    throw new Error(`Unhandled ${url}`);
  });
  render(
    <MemoryRouter initialEntries={['/supervisor/locations/999?from=2026-11-29&to=2026-11-29']}>
      <Routes>
        <Route path="/supervisor/locations/:id" element={<LocationPage />} />
      </Routes>
    </MemoryRouter>,
  );
  expect(await screen.findByText(/Объект отсутствует или недоступен/)).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Повторить' }));
  await waitFor(() =>
    expect(fetch.mock.calls.filter(([url]) => String(url).includes('/overview')).length).toBe(2),
  );
  expect(
    fetch.mock.calls
      .filter(([url]) => String(url).includes('/overview'))
      .every(([url]) => String(url).includes('/999/')),
  ).toBe(true);
});
it('account switch discards work cache, derives role from Me, does not retain manager feedback', async () => {
  let role = 'manager';
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, options) => {
    const path = String(url);
    if (path === '/api/v2/me') return response(managerMe);
    if (path.includes('/demo/accounts'))
      return response(
        checked('DemoAccountList', {
          items: [
            {
              id: managerMe.accountId,
              name: managerMe.name,
              role: 'manager',
              managerId: managerMe.managerId,
            },
            { id: 'supervisor', name: 'Руководитель', role: 'supervisor', managerId: null },
          ],
          nextCursor: null,
        }),
      );
    if (path === '/api/v2/demo/session') {
      role =
        JSON.parse(String(options?.body)).accountId === 'supervisor' ? 'supervisor' : 'manager';
      return response(role === 'supervisor' ? supervisorMe : managerMe);
    }
    if (path === '/api/v2/me/work') return response(work);
    if (path.includes('/dialogues/188/review'))
      return response(fixture('DialogueReview', 'review'));
    if (path.includes('/dialogues?'))
      return response(checked('DialogueList', { items: [dialogue], nextCursor: null }));
    if (path.includes('/locations?')) return response(fixture('LocationList', 'locations'));
    throw new Error(`Unexpected ${path}`);
  });
  render(
    <MemoryRouter initialEntries={['/manager']}>
      <App />
    </MemoryRouter>,
  );
  expect(await screen.findByText('Недочёты')).toBeVisible();
  fireEvent.change(screen.getByLabelText('Демо-аккаунт'), { target: { value: 'supervisor' } });
  expect(screen.queryByText('Недочёты')).not.toBeInTheDocument();
  expect(await screen.findByRole('heading', { level: 1, name: 'Населённые пункты' })).toBeVisible();
  fireEvent.change(screen.getByLabelText('Демо-аккаунт'), {
    target: { value: managerMe.accountId },
  });
  expect(await screen.findByText('Недочёты')).toBeVisible();
  expect(fetch.mock.calls.filter(([url]) => url === '/api/v2/me/work')).toHaveLength(2);
  expect(role).toBe('manager');
});
