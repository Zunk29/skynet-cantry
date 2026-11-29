# SkyNet Signal frontend

Первый этап, React + TypeScript + Vite. Работает только через HTTP `/api/v2`.
Встроенного демо-API и автоматической подстановки фикстур нет.

```sh
npm ci
npm run generate:api
npm run dev
```

Открыть `http://127.0.0.1:5173`. Vite проксирует `/api` на
`http://127.0.0.1:8787`. Backend должен выдавать HttpOnly cookie `signal_session`;
клиент использует `credentials: same-origin`. После сборки `dist/` обслуживается
с того же origin, что и API, с SPA fallback на `index.html`.

```sh
npm run typecheck
npm run format:check
npm test
npm run build
npm run e2e
```

`npm run format` форматирует исходники фронтенда, браузерные тесты и
встроенный просмотрщик цитат. Сгенерированный API-клиент обновляется командой
`npm run generate:api`.

`generate:api` обновляет отслеживаемый `src/api/generated.ts` из принятого
`../contracts/openapi.yaml`. DTO не редактируются вручную.

`test` и `e2e` сначала валидируют 20 общих примеров по JSON Schema 2020-12.
Дополнительные тестовые ответы также проходят Ajv. Playwright проверяет
Chromium на 360/768/1280 и перехватывает HTTP **только внутри тестов**.
Это не real-backend E2E. При отсутствии Chromium: `npx playwright install chromium`.
Снимки и трассы — в игнорируемом `test-results/`.

Маршруты: `/manager`, `/supervisor/locations/:id`,
`/supervisor/teams/:id`, `/supervisor/employees/:id`,
`/supervisor/sessions/:id/import`. Разделы без `:id` показывают явный выбор.
Аккаунт и роль определяются сервером. Смена аккаунта отменяет запросы
и уничтожает состояние предыдущего кабинета.

Контрактные ограничения и матрица проверки:
[`docs/signal/M06-M07-frontend.md`](../docs/signal/M06-M07-frontend.md).
