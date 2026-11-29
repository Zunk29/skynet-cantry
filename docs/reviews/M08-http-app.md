# M08 HTTP app: повторная независимая проверка фильтров

**Текущий вердикт: CHANGES_REQUIRED** на
`b7ad4654fff3d8edef98dc1e2aee437bda5b5b6b`.
Исходные репродукции игнорируемых фильтров устранены, но появились/выявлены
два несовпадения с request contract. Полный M08 не принимался.

## Объект и история

- Дата: 2026-11-29; рецензент: независимый review-агент.
- Author SHA: `b7ad4654fff3d8edef98dc1e2aee437bda5b5b6b`.
- Base исправления / предыдущий author SHA:
  `c78f285b16a03c826930288761b8c3c237b48894`.
- Ветка: `review/m08-contract-filters`.
- Worktree: `/Users/zunk/Documents/projects/skynet/.local/worktrees/review-m08-filters`.
- Прочитан `AGENTS.md`, полный correction diff app/queries/tests/docs,
  ТЗ и соответствующие операции/параметры static OpenAPI.
- Исторический **CHANGES_REQUIRED** на `c78f285`: контрактные фильтры
  трёх списков молча игнорировались. Предыдущий полный отчёт:
  `review-m08-app/docs/reviews/M08-http-app.md`,
  commit `3169a01eaeeaf437b14f1e428f66612ba2f4c8fc`.
- В этом review перепроверяются исправление R1 и прежние role/cookie/evidence
  границы; foundation и полный продукт повторно не принимаются.
- Начальное дерево чистое; после тестов HEAD оставался author SHA.
  Код и shared editable не менялись. Единственное изменение рецензента —
  этот отчёт; push не выполнялся.

## Текущие замечания

### F1 — P2: overview-only exclusivity ошибочно перенесена на списки

Место: `src/skynet_llm/signal/queries.py:19–24`, `:27–34`,
`CollectionQueries.sessions/assignments`.

`_ListFilters` наследуется от `dto.DateRangeQuery`, включая запрет
`dispatchId` вместе с явным диапазоном дат. Это делает допустимые list-запросы
несовместимыми со статическим контрактом.

Основание:

- `contracts/openapi.yaml:169–174`, `:194–198` перечисляет dispatchId/from/to
  для GET work-sessions/assignments, не объявляя их взаимоисключение.
- `DispatchId`, строка 356: **“Mutually exclusive with explicit dates
  for overview/evidence.”** Это не общий запрет для любых каталогов.
- ТЗ §6.1, строка 151, задаёт исключение для location overview; строка 156
  переносит те же фильтры на loss evidence. Общий запрет для списков
  в ТЗ не установлен.
- Замечание в авторском документе о более широком запрете не меняет
  принятый статический контракт. Reviewer не согласовывает такое ужесточение.

Репро после входа supervisor:

```text
GET /api/v2/work-sessions?dispatchId=dispatch-1-2026-11-29&from=2026-11-29&to=2026-11-29
GET /api/v2/assignments?dispatchId=dispatch-1-2026-11-29&from=2026-11-29&to=2026-11-29
```

Оба запроса дают **400 invalid_filter**. Отдельно dispatchId на каждом списке
возвращает 2 элемента; отдельно корректная дата возвращает соответственно
4 сессии / 16 назначений. Их непустое пересечение должно быть 200 с двумя
элементами, а не ошибка фильтра. Все три переданных значения дополнительно
проверены по request schemas статического OpenAPI и валидны.

Ожидается: отдельная list-валидация пары/порядка дат без overview-specific
exclusivity; dispatch/date/manager/assignment фильтры списков пересекаются.
Запрет overview/evidence должен остаться там, где он определён контрактом.
Авторские тесты сейчас требуют ошибочный 400 для допустимого сочетания:
их зелёный результат не подтверждает совместимость.

### F2 — P2: неканонические даты принимаются как корректный фильтр

Место: `src/skynet_llm/signal/app.py:213–214`, `:289–290`, `:320–321`.

HTTP-поля объявлены как обычный `date`; permissive parsing Pydantic
преобразует некоторые не-date строки до проверки query layer.

На каждом из трёх реализованных списков:

```text
GET <list>?from=0&to=0
GET <list>?from=2026-11-29T00:00:00&to=2026-11-29T00:00:00
```

Фактически: **200**. Для `0` возвращаются пустые результаты; для datetime
на исходных fixtures — 4 work-sessions / 16 assignments / 2 dispatches.

ТЗ §6, строка 141, требует `YYYY-MM-DD`; static From/To, строки 353–354,
объявляют `type: string, format: date`, не unix timestamp и не date-time.
Оба тестовых значения отдельно отвергнуты JSON Schema FormatChecker
для `format: date`. Ожидаемый HTTP — safe 400 invalid_filter.
Это не косметика ответа: ошибочное значение запроса молча получает
иной смысл/выборку вместо предусмотренной ошибки.

Нужна проверка исходного HTTP-представления даты до coercion, с сохранением
typed date внутри query layer. Добавить регрессии numeric/date-time строк
для всех трёх операций.

## Что исправлено и перепроверено

Исходные R1 repro теперь работают:

- managerId действительно ограничивает sessions/assignments;
  неизвестные assignment/dispatch IDs не возвращают нефильтрованный набор.
- Период 2099 даёт пустой список и nextCursor=null на всех трёх списках.
- Формат вроде secret-invalid, невозможная календарная дата, неполная
  пара from/to и обратный диапазон дают safe 400 invalid_filter.
  Исключение — неканонические строки F2.
- Реальные поддержанные пересечения manager/location/assignment/date,
  dispatch/manager работают; исключение — dispatch/date, F1.
- Сначала формируется авторизованный набор, затем фильтруется, затем paged.
  Полный обход limit=1 совпал с независимым ожидаемым набором по snapshots,
  без дублей/дыр, nextCursor только при наличии следующего совпадения.
- Даты sessions проверены независимо по startedAt в Europe/Moscow;
  добавлены в test-only memory записи на 20:59Z и 21:00Z:
  они попадают в разные московские даты.
- Dates assignments/dispatches сопоставлены с workDate расписания.
- Limited supervisor не получает записи location 2 через collection filters;
  прямой path чужой location остаётся 404 даже с пустым будущим периодом.
- Cursor с другими фильтрами/аккаунтом отвергается; role restrictions,
  cookie rotation/revocation, foreign/null Origin и direct IDs не регрессировали.
- Принятый анализ проверен через HTTP: все 100 реплик и полные quotes
  совпадают по ID/text/role. Чужой manager получает 404;
  реальный владелец получает анализ. Отсутствие анализа остаётся
  not_analyzed/checklist=null/findings=[], не оценкой сотрудника.
- HTTPS Cookie flags отдельно подтверждены TestClient:
  HttpOnly/SameSite=Lax/Path=/ и Secure.

## MCP graph-first

Обновлён отдельный индекс `skynet-review-m08-filters` этого worktree:
1674 nodes / 5153 edges; skipped/not_indexed/parse_partial/unusable files — 0.
До чтения diff выполнены search_graph и get_code_snippet для
CollectionQueries, _ListFilters, DateRangeQuery.
Coverage app/queries, foundation dependencies, tests, documentation/static
OpenAPI: no_recorded_issue / metadata_match / generation matches,
generation `2026-11-29T02:43:58Z`. Это best-effort, не доказательство
полноты; текущий diff и статический контракт прочитаны непосредственно.

## Команды и результаты на author SHA

```sh
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m unittest discover -s tests -v
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff check src tests
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff format --check src tests
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m mypy --follow-imports=silent src/skynet_llm/signal tests/test_signal_app.py tests/test_signal_queries.py
git diff --check c78f285b16a03c826930288761b8c3c237b48894..b7ad4654fff3d8edef98dc1e2aee437bda5b5b6b
git diff --exit-code c78f285..HEAD -- contracts/openapi.yaml src/skynet_llm/signal/dto.py src/skynet_llm/signal/catalog.py src/skynet_llm/signal/work.py
```

- **134/134 unit PASS**, включая 12 новых regression tests.
- Ruff check **PASS**; format **PASS**, 37 файлов уже отформатированы.
- mypy **PASS**, 16 исходных файлов указанного набора.
- Diff whitespace **PASS**; static OpenAPI/DTO/catalog/work baseline unchanged.
- Исходное неблокирующее Starlette/httpx TestClient warning.

Собственные assert-based скрипты запускались через
`PYTHONPATH=src <shared-python> -`, без изменения кода:

1. TestClient repro F1, request-schema validation каждого параметра,
   отдельные и комбинированные выборки.
2. TestClient repro F2, независимый FormatChecker против date schema;
   HTTPS cookie flags.
3. Реальный Uvicorn + httpx на ephemeral loopback socket:
   **85 static-schema response checks PASS** в итоговом прогоне;
   supported filters, paging, права, cookie, evidence и Moscow midnight.
   Сервер штатно остановлен.

В первом exploratory loopback скрипт ошибочно ожидал доступ manager-1
к dialogue 4 другого менеджера; сервер правильно вернул 404. Исправлено
только ожидание harness, код не менялся; итоговый прогон проверяет и 404
для чужого аккаунта, и 200 для владельца.
Положительные проверки не закрывают F1/F2; response schema validator
не доказывает семантическую совместимость request filters.

## Pending / непроверенное

- **Полный M08 и продукт не приняты.** Reports, imports/retry, work context
  и summary publication остаются документированными pending routes.
- Не запускались полный signal_smoke, browser/frontend E2E, реальный TLS/
  reverse proxy, production deployment, полный CI или чистая установка.
- Test-only анализ сохранён через baseline repository API в памяти;
  import → analysis persistence → reports/summary workflow не принимался.
- Полная матрица concurrency/load/dependency versions не проверялась.
- После исправления F1/F2 требуется независимая перепроверка нового HEAD;
  затем отдельная итоговая сквозная приёмка M08.
