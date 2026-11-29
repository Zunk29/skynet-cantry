import { expect, test, type Page } from '@playwright/test';
import { mockHttp } from './http';

async function noOverflow(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  for (const modal of await page.getByRole('dialog').all()) {
    expect(await modal.evaluate(element => element.scrollWidth <= element.clientWidth)).toBe(true);
  }
}
test('M06 manager feedback, keyboard dialog, ESC focus and URL restoration (mock HTTP)', async ({
  page,
}, info) => {
  const http = await mockHttp(page, 'manager');
  await page.goto('/manager');
  await expect(page.getByRole('heading', { name: 'Моя смена', exact: true })).toBeVisible();
  const shiftMetrics = page.getByRole('group', { name: 'Ключевые показатели' });
  await expect(shiftMetrics.getByText('Диалоги с оценкой')).toBeVisible();
  await expect(shiftMetrics.getByText('0', { exact: true })).toHaveCount(3);
  await expect(page.getByRole('navigation', { name: 'Разделы менеджера' })).toHaveCount(0);
  await expect(page.getByText('Каждый разговор важен')).toHaveCount(0);
  expect(
    await page.evaluate(async () => {
      await document.fonts.load('16px "SkyNet Roboto Condensed"', 'Моя смена');
      await document.fonts.load('16px "Onest"', 'Моя смена');
      return ['SkyNet Roboto Condensed', 'Onest'].every(family =>
        [...document.fonts].some(font => font.family === family && font.status === 'loaded'),
      );
    }),
  ).toBe(true);
  await page.keyboard.press('Tab');
  await expect(page.getByRole('link', { name: 'К содержанию' })).toBeFocused();
  await expect(page.getByRole('heading', { name: 'Недочёты' })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'С прошлой смены' })).toBeVisible();
  await expect(page.getByText('Без пригодного разбора: 1', { exact: false })).toBeVisible();
  await expect(page.getByRole('button', { name: /Загрузить/ })).toHaveCount(0);
  await expect(page.getByText('Подтверждённые заявки', { exact: true })).toHaveCount(0);
  await noOverflow(page);
  const opener = page.getByRole('link', { name: 'Открыть последний диалог' });
  await opener.focus();
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL(/dialogue=188/);
  const modal = page.getByRole('dialog', { name: 'Разбор диалога' });
  await expect(modal.getByText('Стоимость подключения', { exact: false })).toBeVisible();
  await expect(
    modal.getByText('Спасибо, пока не буду подключать: для меня дорого.', { exact: true }),
  ).toHaveCount(2);
  await page.keyboard.press('Shift+Tab');
  expect(await modal.evaluate(el => el.contains(document.activeElement))).toBe(true);
  await noOverflow(page);
  await page.keyboard.press('Escape');
  await expect(modal).not.toBeVisible();
  await expect(opener).toBeFocused();
  await page.goBack();
  await expect(modal).toBeVisible();
  await page.reload();
  await expect(modal).toBeVisible();
  await page.keyboard.press('Escape');
  await page.screenshot({
    path: info.outputPath('manager.png'),
    fullPage: true,
    animations: 'disabled',
  });
  expect(http.failures).toEqual([]);
});
test('M07 latest dispatch, loss evidence, focus and Back/Forward context (mock HTTP)', async ({
  page,
}, info) => {
  const http = await mockHttp(page);
  await page.goto('/supervisor/locations/23');
  await expect(page).toHaveURL(/dispatchId=dispatch-1/);
  await expect(page.getByText('Подтверждённые заявки', { exact: true })).toBeVisible();
  await expect(page.getByText('15%', { exact: true })).toBeVisible();
  const funnel = page.getByRole('figure', { name: 'Число визитов, заявок и подключений' });
  await expect(funnel.getByRole('listitem')).toHaveText(['20Визиты', '3Заявки', '2Подключено']);
  await page.getByRole('button', { name: 'Темы обращений' }).click();
  await expect(page.getByText('Запрос о расторжении', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Причины потерь' }).click();
  await noOverflow(page);
  await page.getByRole('button', { name: /Без заявки · price/ }).click();
  const evidence = page.getByRole('dialog', { name: 'Визиты без заявки' });
  await expect(evidence.getByRole('link', { name: 'Диалог 188' })).toBeVisible();
  const call = http.calls.find(c => c.path.includes('/losses/evidence'));
  expect(call?.path).toContain('dispatchId=dispatch-1');
  expect(call?.path).toContain('reasonCode=price');
  expect(call?.path).toContain('kind=without_application');
  expect(call?.path).toContain('asOf=');
  await noOverflow(page);
  await page.keyboard.press('Escape');
  await page.getByRole('button', { name: 'Подробнее' }).click();
  await expect(
    page
      .getByRole('dialog', { name: 'Источники фокуса' })
      .getByText('Вывод анализа', { exact: true }),
  ).toBeVisible();
  await page.keyboard.press('Escape');
  await page.getByLabel('С даты').fill('2026-11-28');
  await page.getByLabel('По дату').fill('2026-11-29');
  await page.getByRole('button', { name: 'Показать период' }).click();
  await expect(page).toHaveURL(/from=2026-11-28/);
  expect(new URL(page.url()).searchParams.has('dispatchId')).toBe(false);
  await page.goBack();
  await expect(page).toHaveURL(/dispatchId=dispatch-1/);
  await page.goForward();
  await expect(page.getByLabel('С даты')).toHaveValue('2026-11-28');
  await page.reload();
  await expect(page.getByLabel('С даты')).toHaveValue('2026-11-28');
  await expect(page.getByText('Подтверждённые заявки', { exact: true })).toBeVisible();
  await page.screenshot({
    path: info.outputPath('location.png'),
    fullPage: true,
    animations: 'disabled',
  });
  expect(http.failures).toEqual([]);
});
test('M07 team, scoped employee summary and explicit session selection (mock HTTP)', async ({
  page,
}, info) => {
  const http = await mockHttp(page);
  await page.goto('/supervisor/teams/team-1?from=2026-11-29&to=2026-11-29');
  await expect(page.getByRole('heading', { name: 'Север', exact: true })).toBeVisible();
  await noOverflow(page);
  await page.getByRole('link', { name: 'Учебный менеджер 1', exact: true }).click();
  await expect(
    page.getByText('Сводка недоступна: не все источники разрешены.', { exact: false }),
  ).toBeVisible();
  await expect(page.getByText('Первая смена', { exact: true })).toHaveCount(0);
  await page.getByLabel('Сессия для разбора').selectOption('402');
  await expect(page).toHaveURL(/sessionId=402/);
  await expect(page.getByRole('heading', { name: 'Диалоги для разбора' })).toBeVisible();
  await noOverflow(page);
  await page.screenshot({ path: info.outputPath('employee.png'), fullPage: true });
  expect(http.failures).toEqual([]);
});
test('M07 import idempotent retry, job polling/retry, close and explicit finalize (mock HTTP)', async ({
  page,
}, info) => {
  const http = await mockHttp(page);
  await page.goto('/supervisor/sessions/402/import');
  await expect(page.getByLabel('Файл диалога')).toBeEnabled();
  await page.getByLabel('Файл диалога').setInputFiles({
    name: 'visits.txt',
    mimeType: 'text/plain',
    buffer: Buffer.from('Учебный материал'),
  });
  await page.getByLabel('Время визита, если его нет в файле').fill('2026-11-29T10:30:00+03:00');
  await page.getByRole('button', { name: 'Загрузить и разобрать' }).click();
  await expect(page.getByText('Приём временно недоступен.')).toBeVisible();
  await page.getByRole('button', { name: 'Повторить загрузку' }).click();
  await expect(page.getByRole('heading', { name: /Задание import-1 · В очереди/ })).toBeVisible();
  await expect(
    page.getByRole('heading', { name: /Задание import-1 · Частичный результат/ }),
  ).toBeVisible({ timeout: 10000 });
  const uploads = http.calls.filter(c => c.path === '/imports' && c.method === 'POST');
  expect(uploads.length).toBe(2);
  expect(uploads[0].key).toMatch(/^[\da-f-]{36}$/);
  expect(uploads[0].key).toBe(uploads[1].key);
  expect(uploads[0].body).toContain('name="workSessionId"');
  expect(uploads[0].body).toContain('sourceOccurredAt');
  await expect(page).toHaveURL(/importId=import-1/);
  await page.reload();
  await expect(
    page.getByRole('heading', { name: /Задание import-1 · Частичный результат/ }),
  ).toBeVisible();
  await page.getByRole('button', { name: 'Повторить ошибочные сегменты' }).click();
  await expect(page.getByRole('heading', { name: /Задание import-1 · Готово/ })).toBeVisible();
  await page.getByRole('button', { name: 'Завершить день и подготовить итог' }).click();
  await expect(page.getByText('Есть открытая сессия рабочего дня.')).toBeVisible();
  await page.getByRole('button', { name: 'Закрыть рабочую сессию', exact: true }).click();
  await expect(page.getByLabel('Файл диалога')).toBeDisabled();
  await page.getByRole('button', { name: 'Завершить день и подготовить итог' }).click();
  await expect(page.getByRole('heading', { name: /Итог .*Ожидает обработки/ })).toBeVisible();
  await page.getByRole('button', { name: 'Проверить / повторить завершение дня' }).click();
  await expect(page.getByRole('heading', { name: /Итог .*Обрабатывается/ })).toBeVisible();
  await page.getByRole('button', { name: 'Проверить / повторить завершение дня' }).click();
  await expect(page.getByText('Не удалось подготовить итог:', { exact: false })).toBeVisible();
  await page.getByRole('button', { name: 'Проверить / повторить завершение дня' }).click();
  await expect(page.getByText(/Частичный охват · Без пригодного разбора/)).toBeVisible();
  expect(
    http.calls
      .filter(c => c.path.includes('/daily-summaries/'))
      .every(c => c.method === 'POST' && c.path.includes('2026-11-29')),
  ).toBe(true);
  expect(http.calls.some(c => c.path.includes('/summaryJob'))).toBe(false);
  await noOverflow(page);
  await page.screenshot({ path: info.outputPath('imports.png'), fullPage: true });
  expect(http.failures).toEqual([]);
});
test('M07 HTTP error never substitutes fixtures and business null remains no data (mock HTTP)', async ({
  page,
}) => {
  const http = await mockHttp(page);
  http.setOverviewError(true);
  await page.goto('/supervisor/locations/23?dispatchId=dispatch-1');
  await expect(page.getByText('Временный сбой отчёта.')).toBeVisible();
  await expect(page.getByText('Подтверждённые заявки', { exact: true })).toHaveCount(0);
  http.setOverviewError(false);
  http.setBillingUnavailable(true);
  await page.getByRole('button', { name: 'Повторить', exact: true }).click();
  await expect(page.getByText('Нет данных', { exact: true }).first()).toBeVisible();
  await expect(page.getByRole('figure').getByRole('listitem').last()).toHaveText(
    /Нет данных.*Подключено/,
  );
  await noOverflow(page);
  expect(http.failures).toEqual([]);
});
test('role comes from server, account replacement clears feedback (mock HTTP)', async ({
  page,
}) => {
  const http = await mockHttp(page, 'manager');
  await page.goto('/supervisor/locations/23');
  await expect(
    page.getByRole('heading', { name: 'Раздел недоступен для текущей роли' }),
  ).toBeVisible();
  expect(http.calls.some(c => c.path.includes('/locations'))).toBe(false);
  await page.getByLabel('Демо-аккаунт').selectOption('supervisor');
  await expect(page.getByRole('heading', { level: 1, name: 'Населённые пункты' })).toBeVisible();
  await page.getByLabel('Демо-аккаунт').selectOption('manager-1');
  await expect(page.getByRole('heading', { name: 'Моя смена', exact: true })).toBeVisible();
  await expect(page.getByRole('navigation', { name: 'Разделы руководителя' })).toHaveCount(0);
  expect(http.failures).toEqual([]);
});
test('M07 explicit assignment opens session and changed upload input gets a new key (mock HTTP)', async ({
  page,
}) => {
  const http = await mockHttp(page);
  await page.goto('/supervisor/sessions');
  await page
    .getByRole('combobox', { name: 'Назначение', exact: true })
    .selectOption('assignment-1');
  await page.getByRole('button', { name: 'Открыть рабочую сессию', exact: true }).click();
  await expect(page).toHaveURL(/sessions\/402\/import/);
  const open = http.calls.find(c => c.path === '/work-sessions' && c.method === 'POST');
  expect(JSON.parse(open!.body!)).toEqual({ assignmentId: 'assignment-1' });
  await page.getByLabel('Файл диалога').setInputFiles({
    name: 'one.txt',
    mimeType: 'text/plain',
    buffer: Buffer.from('Учебный визит'),
  });
  await page.getByRole('button', { name: 'Загрузить и разобрать' }).click();
  await expect(page.getByText('Приём временно недоступен.')).toBeVisible();
  await page.getByLabel('Время визита, если его нет в файле').fill('2026-11-29T10:35:00+03:00');
  await page.getByRole('button', { name: 'Загрузить и разобрать' }).click();
  await expect(page.getByRole('heading', { name: /Задание import-1/ })).toBeVisible();
  const uploads = http.calls.filter(c => c.path === '/imports');
  expect(uploads).toHaveLength(2);
  expect(uploads[0].key).not.toBe(uploads[1].key);
  expect(http.failures).toEqual([]);
});
