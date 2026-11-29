import { expect, test, type Page } from '@playwright/test';

test.skip(!process.env.SIGNAL_E2E_BASE_URL, 'Set an isolated Signal instance for this test');

async function signIn(page: Page, login: string, password: string) {
  await page.getByLabel('Логин', { exact: true }).fill(login);
  await page.getByLabel('Пароль', { exact: true }).fill(password);
  await page.getByRole('button', { name: 'Войти в рабочее пространство' }).click();
}

test('supervisor issues and resets an individual password; the old session closes', async ({
  page,
  browser,
  baseURL,
}) => {
  const supervisor = process.env.SIGNAL_ADMIN_LOGIN ?? 'supervisor';
  const password = process.env.SIGNAL_ADMIN_PASSWORD;
  if (!password) throw new Error('Set SIGNAL_ADMIN_PASSWORD for the isolated instance');

  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Вход в Signal' })).toBeVisible();
  await expect(page.getByRole('combobox')).toHaveCount(0);
  expect((await page.request.get('/api/v2/demo/accounts')).status()).toBe(404);
  await signIn(page, supervisor, 'wrong-test-password');
  await expect(page.getByText('Неверная учётная запись или пароль')).toBeVisible();
  await signIn(page, supervisor, password);
  await expect(page.getByRole('button', { name: 'Выйти' })).toBeVisible();
  const context = await page.request.get('/api/v2/runtime/context');
  expect(context.ok()).toBe(true);
  const managers: { id: string; isActive: boolean }[] = (await context.json()).managers;
  const employee = managers.find(candidate => candidate.isActive);
  if (!employee) throw new Error('An active fixture manager is required');
  await page.goto(`/supervisor/employees/${employee.id}`);

  const issue = page.getByRole('button', { name: 'Выдать или сбросить пароль' });
  await issue.click();
  await expect(page.getByTestId('issued-password')).toBeVisible();
  const login = await page.getByTestId('issued-login').innerText();
  const original = await page.getByTestId('issued-password').innerText();
  await page.getByRole('button', { name: 'Скрыть пароль' }).click();
  await expect(page.getByTestId('issued-password')).toHaveCount(0);

  const managerContext = await browser.newContext({ baseURL });
  try {
    const manager = await managerContext.newPage();
    await manager.goto('/');
    await signIn(manager, login, original);
    await expect(manager.getByRole('heading', { name: 'Моя смена' })).toBeVisible();
    await expect(manager.getByText('Запись запускается на рабочем компьютере.')).toBeVisible();
    expect((await manager.request.get('/api/v2/locations')).status()).toBe(403);
    await issue.click();
    await expect(page.getByTestId('issued-password')).toBeVisible();
    const updated = await page.getByTestId('issued-password').innerText();
    expect(updated === original).toBe(false);
    expect((await manager.request.get('/api/v2/me')).status()).toBe(401);
    await expect(manager.getByRole('heading', { name: 'Вход в Signal' })).toBeVisible({
      timeout: 15000,
    });
    await signIn(manager, login, original);
    await expect(manager.getByText('Неверная учётная запись или пароль')).toBeVisible();
    await signIn(manager, login, updated);
    await expect(manager.getByRole('heading', { name: 'Моя смена' })).toBeVisible();
  } finally {
    await managerContext.close();
  }
});
