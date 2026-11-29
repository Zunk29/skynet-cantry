import { readFileSync } from 'node:fs';
import { expect, test } from '@playwright/test';

function password(name: string) {
  const value = process.env[name] || readFileSync('../.env', 'utf8').split(/\r?\n/).find(line => line.startsWith(`${name}=`))?.slice(name.length + 1).trim();
  if (!value) throw new Error(`Set ${name} locally before running production browser checks`);
  return value;
}

test('production sign in, role boundaries and sign out', async ({ page }, info) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Вход в Signal' })).toBeVisible();
  await expect(page.getByRole('combobox', { name: 'Демо-аккаунт' })).toHaveCount(0);
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: `../.local/verification/auth-${info.project.name}.png`, fullPage: true, animations: 'disabled' });
  await page.getByLabel('Учётная запись').selectOption('admin');
  await page.getByLabel('Пароль', { exact: true }).fill('incorrect-password');
  await page.getByRole('button', { name: 'Войти в рабочее пространство' }).click();
  await expect(page.getByText('Неверная учётная запись или пароль')).toBeVisible();
  await page.getByLabel('Учётная запись').selectOption('manager');
  await page.getByLabel('Пароль', { exact: true }).fill(password('SIGNAL_MANAGER_PASSWORD'));
  await page.getByRole('button', { name: 'Войти в рабочее пространство' }).click();
  await expect(page.getByRole('heading', { name: 'Моя смена' })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Рабочее место' })).toBeVisible();
  await page.goto('/supervisor/locations');
  await expect(page.getByRole('heading', { name: 'Раздел недоступен для текущей роли' })).toBeVisible();
  await page.getByRole('button', { name: 'Выйти', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Вход в Signal' })).toBeVisible();
  await page.getByLabel('Учётная запись').selectOption('admin');
  await page.getByLabel('Пароль', { exact: true }).fill(password('SIGNAL_ADMIN_PASSWORD'));
  await page.getByRole('button', { name: 'Войти в рабочее пространство' }).click();
  await page.getByRole('link', { name: 'Рабочее место и смены' }).click();
  await expect(page.getByRole('heading', { name: 'Рабочее место' })).toBeVisible();
  await expect(page.getByText('Микрофон:', { exact: false })).toBeVisible();
  expect(errors).toEqual([]);
});

test('manager starts a shift and polling preserves the page', async ({ page }) => {
  test.setTimeout(45000);
  await page.request.post('/api/v2/demo/session', { data: { accountId: 'manager', password: password('SIGNAL_MANAGER_PASSWORD') } });
  const context = await page.request.get('/api/v2/runtime/context');
  for (const session of (await context.json()).sessions) {
    if (!session.endedAt) await page.request.post(`/api/v2/runtime/sessions/${session.id}/close`);
  }
  await page.request.post('/api/v2/logout');
  await page.goto('/');
  await page.getByLabel('Учётная запись').selectOption('manager');
  await page.getByLabel('Пароль', { exact: true }).fill(password('SIGNAL_MANAGER_PASSWORD'));
  await page.getByRole('button', { name: 'Войти в рабочее пространство' }).click();
  await page.getByLabel('Населённый пункт').fill('Тест интерфейса');
  await page.getByRole('button', { name: 'Начать смену' }).click();
  await expect(page.getByText('Смена открыта. Можно начинать разговоры.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Завершить смену' })).toBeVisible();
  await expect(page.getByText('Микрофон: включён — ожидает приветствия')).toBeVisible({ timeout: 15000 });
  await page.waitForResponse(response => response.url().endsWith('/api/v2/me/work') && response.request().method() === 'GET', { timeout: 15000 });
  await page.evaluate(() => window.scrollTo(0, 150));
  const before = await page.evaluate(() => window.scrollY);
  await page.waitForResponse(response => response.url().endsWith('/api/v2/me/work') && response.request().method() === 'GET', { timeout: 15000 });
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(before);
  await page.getByRole('button', { name: 'Завершить смену' }).click();
  await expect(page.getByText('Смена закрыта', { exact: true })).toBeVisible();
});
