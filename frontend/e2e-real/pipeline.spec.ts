import { test, expect } from '@playwright/test';

test('real API: login, source report, import, review, close and publish', async ({ page }) => {
  const failures: string[] = [];
  page.on('pageerror', error => failures.push(error.message));
  await page.goto('/');
  const account = page.getByRole('combobox', { name: 'Демо-аккаунт' });
  await expect(account).toBeEnabled();
  await expect(account.locator('option:not([disabled])')).toHaveCount(2);
  await account.selectOption('manager-1');
  await expect(page.getByRole('heading', { name: 'С прошлой смены', exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Сильные стороны', exact: true })).toBeVisible();
  await expect(
    page.getByRole('heading', { name: 'Над чем поработать', exact: true }),
  ).toBeVisible();
  const previousWork = await page.request.get('/api/v2/me/work');
  const previousSummary = (await previousWork.json()).lastPublishedDailySummary;
  expect(previousSummary.workDate).toBe('2026-11-28');
  await expect(page.getByText(previousSummary.summaryText, { exact: true })).toBeVisible();
  expect(previousSummary.strengthsText).toBeTruthy();
  expect(previousSummary.weaknessesText).toBeTruthy();
  await account.selectOption('supervisor');
  await expect(page.getByRole('heading', { name: 'Населённые пункты', exact: true })).toBeVisible();
  await page.goto('/supervisor/locations/1?dispatchId=dispatch-1-2026-11-29');
  await expect(page.getByRole('heading', { name: 'Обзор населённого пункта' })).toBeVisible();
  const funnel = page.getByRole('heading', { name: 'Воронка новых клиентов' }).locator('..');
  await expect(funnel.getByText('15%', { exact: true })).toBeVisible();
  await expect(funnel.getByText('66,7%', { exact: true })).toBeVisible();
  const overview = await page.request.get(
    '/api/v2/locations/1/overview?dispatchId=dispatch-1-2026-11-29',
  );
  expect(overview.ok()).toBeTruthy();
  expect((await overview.json()).sales.newVisits.value).toBe(20);

  await page.goto('/supervisor/sessions/101/import');
  const file = page.getByLabel('Файл диалога');
  await expect(file).toBeEnabled();
  await file.setInputFiles({
    name: 'pipeline.txt',
    mimeType: 'text/plain',
    buffer: Buffer.from(
      'Менеджер: Здравствуйте, чем помочь?\nКлиент: Хочу узнать условия подключения.\n',
      'utf-8',
    ),
  });
  await page.getByLabel('Время визита, если его нет в файле').fill('2026-11-29T09:30:00Z');
  const accepted = page.waitForResponse(
    response =>
      response.url().endsWith('/api/v2/imports') && response.request().method() === 'POST',
  );
  await page.getByRole('button', { name: 'Загрузить и разобрать', exact: true }).click();
  const admission = await accepted;
  expect(admission.status()).toBe(202);
  const job = await admission.json();
  await expect(
    page.getByRole('heading', { name: new RegExp(`Задание ${job.id}.*Готово`, 'i') }),
  ).toBeVisible();
  const result = await page.request.get(`/api/v2/imports/${job.id}`);
  expect(result.ok()).toBeTruthy();
  const completed = await result.json();
  expect(completed.completedSegments).toBe(1);
  expect(completed.dialogues[0].analysisStatus).toBe('needs_review');
  await page
    .getByRole('link', {
      name: new RegExp(`Сегмент .*диалог ${completed.dialogues[0].dialogueId}`),
    })
    .click();
  const dialog = page.getByRole('dialog').last();
  await expect(dialog).toBeVisible();
  await expect(dialog.getByText('Хочу узнать условия подключения.', { exact: true })).toBeVisible();
  expect(await dialog.evaluate(element => element.scrollWidth <= element.clientWidth)).toBeTruthy();
  await page.keyboard.press('Escape');
  await expect(dialog).not.toBeVisible();

  await page.getByRole('button', { name: 'Закрыть рабочую сессию', exact: true }).click();
  await expect(file).toBeDisabled();
  const published = page.waitForResponse(
    response =>
      response.url().includes('/daily-summaries/') && response.request().method() === 'POST',
  );
  await page.getByRole('button', { name: 'Завершить день и подготовить итог' }).click();
  const publication = await published;
  expect(publication.status()).toBe(202);
  expect((await publication.json()).status).toBe('completed');
  await expect(page.getByText('На следующую смену', { exact: true })).toBeVisible();

  await page.getByRole('combobox', { name: 'Демо-аккаунт' }).selectOption('manager-1');
  await expect(page).toHaveURL(/\/manager/);
  await expect(page.getByText('На следующую смену', { exact: true })).toBeVisible();
  const own = await page.request.get('/api/v2/me/work');
  expect(own.ok()).toBeTruthy();
  expect((await own.json()).lastPublishedDailySummary.workDate).toBe('2026-11-29');
  expect((await page.request.get('/api/v2/me/work-sessions/102/dialogues')).status()).toBe(404);
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
  ).toBeTruthy();
  expect(failures).toEqual([]);
});
