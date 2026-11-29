# M08: независимое ревью промежуточного HTTP app

**Вердикт: CHANGES_REQUIRED.** Проверена только промежуточная HTTP-интеграция,
не весь M08 и не готовность продукта. Один воспроизводимый дефект контракта.

## Объект

- Дата: 2026-11-29; рецензент: независимый review-агент.
- Author HEAD: `c78f285b16a03c826930288761b8c3c237b48894`.
- Base — фактический `HEAD^`: `fd764316698c114c0c147254e7485e8b2f9a9792`.
- Ветка: `review/m08-http-app`.
- Worktree: `/Users/zunk/Documents/projects/skynet/.local/worktrees/review-m08-app`.
- Scope: ровно `HEAD^..HEAD`, пять новых файлов:
  `src/skynet_llm/signal/app.py`, `src/skynet_llm/signal/queries.py`,
  `tests/test_signal_app.py`, `tests/test_signal_queries.py`,
  `docs/signal/M08-http-app.md`.
- Прочитаны `AGENTS.md`, документ промежуточного app, все пять новых файлов,
  статический OpenAPI. Foundation M02/M03 рассматривается как ранее независимо
  принятый baseline; новая приёмка foundation целиком не заявляется.
- До проверки и после тестов дерево чистое, HEAD соответствует author SHA.
  Код не менялся, shared editable не переустанавливался.
  Изменение рецензента — только этот отчёт; push не выполнялся.

## R1 — P2: контрактные фильтры реализованных списков молча игнорируются

Место: `src/skynet_llm/signal/app.py:204–217`, `:275–287`, `:294–311`.

Сверка всех 15 реализованных операций со статическим
`contracts/openapi.yaml` обнаружила отсутствующие query-параметры:

| Реализованный GET | Объявлены контрактом, но не обрабатываются app |
|---|---|
| `/locations/{id}/dispatches` | `from`, `to` |
| `/assignments` | `dispatchId`, `managerId`, `from`, `to` |
| `/work-sessions` | `managerId`, `assignmentId`, `from`, `to` |

У work-sessions обрабатываются locationId/dispatchId, но остальные
контрактные фильтры отсутствуют в сигнатуре и не передаются сервисам.
FastAPI игнорирует неизвестные query-параметры, поэтому клиент получает
успешный, но семантически неверный результат.

После `POST /api/v2/demo/session {"accountId":"supervisor"}` воспроизведено:

| Запрос | Фактический результат |
|---|---|
| `GET /api/v2/work-sessions?managerId=1` | 200, 7 сессий, включая managerId 2/3/4/24 |
| `GET /api/v2/work-sessions?assignmentId=does-not-exist` | 200, те же 7 сессий |
| `GET /api/v2/work-sessions?from=2099-01-01&to=2099-01-02` | 200, 7 сессий из учебного набора 2026 |
| `GET /api/v2/assignments?managerId=1` | 200, 22 назначения, включая других менеджеров |
| `GET /api/v2/assignments?dispatchId=does-not-exist` | 200, 22 назначения |
| `GET /api/v2/assignments?from=2099-01-01&to=2099-01-02` | 200, 22 назначения |
| `GET /api/v2/locations/1/dispatches?from=2099-01-01&to=2099-01-02` | 200, 3 выезда |

`?from=secret-invalid` на каждом из этих трёх маршрутов также возвращает 200:
не проверяются формат даты и обязательная пара from/to.

Это не обнаруженный обход серверных прав: возвращаемые записи остаются
в разрешённой области аккаунта. Это нарушение согласованной области запроса
и контракта уже реализованных каталогов/списка сессий, не отсутствие
отложенных reports/imports/work-context.

Ожидается: валидировать и применять перечисленные фильтры согласно контракту
в query/service layer **до** пагинации, с сохранением серверного scope.
Добавить регрессии непересекающихся периодов, manager/assignment/dispatch,
невалидных/неполных дат и пагинации отфильтрованного набора.
Проверка только response schema не обнаруживает игнорирование request filters.

## MCP graph-first

Перед чтением реализации обновлён собственный индекс `skynet-review-m08-app`
для данного worktree: 1651 nodes / 4984 edges, skipped/not_indexed/
parse_partial/unusable files — 0.

Выполнены search_graph и полные get_code_snippet для app/queries;
дополнительно graph search/snippets AccessPolicy и DemoSessionService.
check_index_coverage четырёх Python-файлов и static OpenAPI:
no_recorded_issue / metadata_match / generation matches,
generation `2026-11-29T02:32:17Z`.
Coverage — best-effort, не доказательство абсолютной полноты.
Исходники, родительский SHA и diff проверены непосредственно.

## Команды и результаты

В указанном worktree, shared Python:

```sh
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m unittest discover -s tests -v
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff check src tests
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff format --check src tests
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m mypy --follow-imports=silent src/skynet_llm/signal tests/test_signal_app.py tests/test_signal_queries.py
git diff --check HEAD^..HEAD
git diff --exit-code HEAD^..HEAD -- contracts/openapi.yaml src/skynet_llm/signal/dto.py src/skynet_llm/signal/catalog.py src/skynet_llm/signal/work.py
```

- Unit: **122/122 PASS**, включая 8 новых HTTP и 8 query tests.
- Ruff check: **PASS**; format: **PASS**, 37 файлов уже отформатированы.
- mypy: **PASS**, 16 исходных файлов в указанном наборе.
- Diff whitespace: **PASS**; static contract, DTO, catalog/work baseline
  в проверяемом commit не менялись.
- Python 3.11.16, FastAPI 0.165.0, Starlette 1.10.0, httpx 0.29.0,
  uvicorn 0.55.0, Pydantic 2.14.4, Ruff 0.17.6, mypy 1.20.2.
- Есть неблокирующее baseline-предупреждение Starlette/httpx TestClient.

### Дополнительные независимые проверки

Assert-based скрипты через `PYTHONPATH=src <shared-python> -`:

1. **Static contract comparison.** Перечислены все 15 runtime операций v2,
   сопоставлены method/path/operationId и query-параметры статического OpenAPI.
   OperationId совпадают; missing query parameters описаны в R1.
   HTTP-репродукции R1 выполнены TestClient; runtime OpenAPI использован лишь
   для сравнения описанных параметров, не как замена статическому контракту.

2. **Настоящий loopback, не только TestClient.** Uvicorn запущен в отдельном
   потоке на заранее выделенном `127.0.0.1` ephemeral socket; готовность
   синхронизирована событием после startup. Через httpx выполнены
   **45 response validations** ContractClient по статическому OpenAPI,
   затронуты все 15 реализованных операций. Сервер штатно остановлен.
   Полный signal_smoke намеренно не запускался: он требует pending routes.

3. **Доступ и direct IDs.** Manager не получает supervisor-списки/мутации,
   supervisor не использует personal manager route. Limited supervisor
   видит только location 1; запросы чужой location/session/close дают 404.
   Manager получает 404 и для чужого dialogue, и для отсутствующего ID.
   Подмена Role/ManagerId в headers/query не расширяет доступ.
   Неавторизованный review отклоняется до вызова attributes projection hook.

4. **Paging.** Вторая страница отличается от первой; replay cursor другой
   коллекции, другого аккаунта или изменённых фильтров даёт 400.
   Limit 0 даёт safe invalid_filter. Права проверяются до формирования
   доступной коллекции и её страницы.

5. **Cookie и мутации.** Смена аккаунта отзывает старый token; отдельный
   клиент со старым cookie получает 401. Неверный accountId не отзывает
   текущую валидную сессию. Cookie HttpOnly/SameSite=Lax/Path=/;
   Secure дополнительно проверен TestClient с HTTPS base URL.
   На loopback foreign/null Origin не меняет аккаунт.
   Повторное открытие/закрытие сессии возвращает тот же результат,
   полный WorkSessionListItem валиден по static schema.

6. **Проекция анализа и evidence.** В новый in-memory экземпляр сохранён
   валидный анализ через принятый repository API, используя baseline
   storage test builders. HTTP review валиден по static schema:
   все 100 ordered replies совпадают с record; 10 checklist items;
   checklist/finding evidence целиком совпадает с текущей репликой по
   ID/text/role. Прочие analyses/findings не подмешиваются.

7. **Отсутствие анализа не является оценкой.** Для исходных fixtures:
   not_analyzed, checklist=null, findings=[] при полном transcript.
   Отдельно сохранён настоящий валидный needs_review report:
   статус needs_review, пустой checklist, без findings, все 100 реплик
   сохранены. Это не completed и не ошибка сотрудника.
   Unit-тесты также подтверждают, что analysis_state hook не может
   изобразить принятый completed без сохранённого анализа, а queued/failed
   остаются отдельными состояниями.

Схемы ответов и положительные сценарии выше проходят; они **не закрывают R1**.

## Непроверенное / pending

- Reports/overview/evidence reports, imports/retry, manager work context,
  summary publication/finalization ещё не подключены, как явно описано
  в `docs/signal/M08-http-app.md`. Их отсутствие не считается отдельным
  дефектом этого промежуточного scope.
- Нет приёмки browser + frontend + backend, CORS/dev-proxy, реального TLS,
  внешнего reverse proxy, production deployment или полного GitHub CI.
  HTTPS cookie проверялся TestClient, не TLS-сервером.
- Не запускался полный сквозной import → analysis → reports → summary →
  повторный вход; live LLM/реальный transcriber отсутствуют в этой проверке.
- Мутации для projection checks выполнены только в памяти тестового app;
  принятие импортов/analysis persistence workflow не заявляется.
- Не выполнена полная матрица concurrency/security/load и зависимостей.
- **Полный M08 и продукт не приняты.** После исправления R1 нужна независимая
  перепроверка нового HEAD, затем отдельная итоговая сквозная приёмка.
