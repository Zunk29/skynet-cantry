import { expect, test } from '@playwright/test';
import { writeFile } from 'node:fs/promises';
import { checked, fixture } from '../tests/fixtures';
import { mockHttp } from './http';

for (const scope of [
  { name: 'location', path: '/supervisor/locations/23', endpoint: '/locations/23/overview' },
  { name: 'team', path: '/supervisor/teams/team-1', endpoint: '/teams/team-1/overview' },
  { name: 'employee', path: '/supervisor/employees/1', endpoint: '/managers/1/profile' },
  { name: 'sessions', path: '/supervisor/sessions', endpoint: '/work-sessions' },
]) {
  test(`R1 ${scope.name}: earlier period uses edited start, not old URL (mock HTTP)`, async ({
    page,
  }, info) => {
    const http = await mockHttp(page);
    await page.goto(`${scope.path}?from=2026-11-29&to=2026-11-29`);
    const start = page.getByLabel('С даты');
    const end = page.getByLabel('По дату');
    await expect(start).toHaveValue('2026-11-29');
    await expect
      .poll(() => http.calls.some(c => c.path.startsWith(`${scope.endpoint}?`)))
      .toBe(true);
    const previousCalls = http.calls.filter(c => c.path.startsWith(`${scope.endpoint}?`)).length;

    await start.fill('2026-11-27');
    await end.fill('2026-11-28');
    const validity = await end.evaluate((element: HTMLInputElement) => ({
      min: element.min,
      rangeUnderflow: element.validity.rangeUnderflow,
      valid: element.checkValidity(),
    }));
    await page.getByRole('button', { name: 'Показать период', exact: true }).click();
    const validityPath = info.outputPath('earlier-period-validity.json');
    await writeFile(validityPath, JSON.stringify({ validity, url: page.url() }, null, 2));
    await info.attach('earlier-period-validity', {
      path: validityPath,
      contentType: 'application/json',
    });
    expect(validity).toEqual({ min: '2026-11-27', rangeUnderflow: false, valid: true });
    await expect(page).toHaveURL(`${scope.path}?from=2026-11-27&to=2026-11-28`);
    await expect
      .poll(
        () =>
          http.calls.filter(c => {
            const url = new URL(c.path, 'http://mock');
            return (
              url.pathname === scope.endpoint &&
              url.searchParams.get('from') === '2026-11-27' &&
              url.searchParams.get('to') === '2026-11-28'
            );
          }).length,
      )
      .toBeGreaterThan(0);
    expect(http.calls.filter(c => c.path.startsWith(`${scope.endpoint}?`)).length).toBeGreaterThan(
      previousCalls,
    );

    // Bounds reset with URL history/refresh, but still reject a reversed draft.
    await page.goBack();
    await expect(start).toHaveValue('2026-11-29');
    await expect(end).toHaveValue('2026-11-29');
    await expect(end).toHaveAttribute('min', '2026-11-29');
    await page.goForward();
    await expect(start).toHaveValue('2026-11-27');
    await page.reload();
    await expect(end).toHaveValue('2026-11-28');
    await expect(end).toHaveAttribute('min', '2026-11-27');
    await start.fill('2026-11-29');
    expect(await end.evaluate((element: HTMLInputElement) => element.validity.rangeUnderflow)).toBe(
      true,
    );
    const selectedUrl = page.url();
    const selectedCalls = http.calls.filter(c => c.path.startsWith(`${scope.endpoint}?`)).length;
    await page.getByRole('button', { name: 'Показать период', exact: true }).click();
    expect(page.url()).toBe(selectedUrl);
    expect(http.calls.filter(c => c.path.startsWith(`${scope.endpoint}?`)).length).toBe(
      selectedCalls,
    );
    expect(http.failures).toEqual([]);
  });
}

for (const role of ['manager', 'supervisor'] as const) {
  test(`R2 ${role}: unbroken review topic fits dialog and heading (mock HTTP)`, async ({
    page,
  }, info) => {
    const http = await mockHttp(page, role);
    const topic = 'Сельскохозяйственноеинтернетсообщество';
    const review = checked('DialogueReview', {
      ...fixture('DialogueReview', 'review'),
      number: '188',
      topic,
    });
    await page.route('**/api/v2/dialogues/188/review', route =>
      route.fulfill({
        contentType: 'application/json',
        body: JSON.stringify(review),
      }),
    );
    const path =
      role === 'manager'
        ? '/manager?dialogue=188'
        : '/supervisor/locations/23?dispatchId=dispatch-1&dialogue=188';
    await page.goto(path);
    const dialog = page.getByRole('dialog', { name: 'Разбор диалога', exact: true });
    const heading = dialog.getByRole('heading', { name: `№ 188 · ${topic}`, exact: true });
    await expect(heading).toBeVisible();
    const dimensions = await heading.evaluate(element => {
      const modal = element.closest('dialog')!;
      const rect = element.getBoundingClientRect();
      const modalRect = modal.getBoundingClientRect();
      return {
        viewport: innerWidth,
        pageWidth: document.documentElement.scrollWidth,
        dialogClient: modal.clientWidth,
        dialogScroll: modal.scrollWidth,
        headingClient: element.clientWidth,
        headingScroll: element.scrollWidth,
        headingHeight: rect.height,
        lineHeight: parseFloat(getComputedStyle(element).lineHeight),
        headingRight: rect.right,
        dialogRight: modalRect.right,
        dialogLeft: modalRect.left,
      };
    });
    const dimensionsPath = info.outputPath('long-topic-dimensions.json');
    await writeFile(dimensionsPath, JSON.stringify(dimensions, null, 2));
    await info.attach('long-topic-dimensions', {
      path: dimensionsPath,
      contentType: 'application/json',
    });
    await page.screenshot({ path: info.outputPath(`long-topic-${role}.png`) });
    expect(dimensions.dialogScroll).toBeLessThanOrEqual(dimensions.dialogClient);
    expect(dimensions.headingScroll).toBeLessThanOrEqual(dimensions.headingClient);
    expect(dimensions.headingRight).toBeLessThanOrEqual(dimensions.dialogRight);
    expect(dimensions.dialogRight).toBeLessThanOrEqual(dimensions.viewport);
    expect(dimensions.dialogLeft).toBeGreaterThanOrEqual(0);
    expect(dimensions.pageWidth).toBeLessThanOrEqual(dimensions.viewport);
    if (dimensions.viewport === 360)
      expect(dimensions.headingHeight).toBeGreaterThan(dimensions.lineHeight);

    await page.keyboard.press('Escape');
    await expect(dialog).not.toBeVisible();
    expect(new URL(page.url()).searchParams.has('dialogue')).toBe(false);
    if (role === 'manager') {
      const opener = page.getByRole('link', { name: 'Открыть последний диалог' });
      await opener.focus();
      await page.keyboard.press('Enter');
      await expect(heading).toBeVisible();
      await page.keyboard.press('Escape');
      await expect(opener).toBeFocused();
    } else {
      const cell = page.getByRole('button', { name: /Без заявки · price/ });
      await cell.click();
      const evidence = page.getByRole('dialog', { name: 'Визиты без заявки', exact: true });
      const opener = evidence.getByRole('link', { name: 'Диалог 188', exact: true });
      await opener.focus();
      await page.keyboard.press('Enter');
      await expect(heading).toBeVisible();
      await page.keyboard.press('Escape');
      await expect(opener).toBeFocused();
      await page.keyboard.press('Escape');
      await expect(evidence).not.toBeVisible();
    }
    expect(http.failures).toEqual([]);
  });
}
