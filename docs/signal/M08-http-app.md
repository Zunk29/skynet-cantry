# M08: промежуточная HTTP-интеграция

## Область готовности

Реализованы HTTP-маршруты авторизации, каталогов, рабочих сессий и диалогов.
`app.py` — точка сборки сервисов. `queries.py` фильтрует авторизованные коллекции
и возвращает только разрешённые диалоги, не подменяя отсутствие анализа оценкой.

Открытие и закрытие сессии возвращают полный `WorkSessionListItem`, как требует
принятый контракт M01. Смена аккаунта отзывает предыдущий серверный токен.
Cookie имеет HttpOnly, SameSite=Lax и Secure при HTTPS.
Списки поддерживают подписанные курсоры, привязанные к аккаунту и фильтрам.

**Это ещё не полное приложение этапа 1.** Маршруты отчётов, рабочего контекста
менеджера, импорта и публикации сводок пока не подключены. Исходные фикстуры
не содержат принятых анализов; интерфейс чтения честно возвращает `not_analyzed`.
Не запускать полный `scripts/signal_smoke.py` как подтверждение готовности
до подключения оставшихся сервисов.

## Промежуточный запуск

Из корня этого checkout:

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -e '.[signal,dev]'
PYTHONPATH=src .venv/bin/python -m skynet_llm.signal.app --port 8787
```

Проверка процесса: `GET http://127.0.0.1:8787/health`.
Демонстрационные часы по умолчанию фиксированы; данные живут только в памяти.
После перезапуска состояние возвращается к учебному набору.
Сборку React можно явно передать через `--frontend frontend/dist`.

## Исправление R1: фильтры списков

Исходный SHA задания: `c78f285b16a03c826930288761b8c3c237b48894`.
Изменяются только app/queries, их тесты и этот документ; принятые foundation,
DTO и статический контракт не меняются. Автор исправления — не рецензент R1.

`Services.collections: CollectionQueries` собирается в `create_services`.
HTTP объявляет все query-параметры статического контракта с camelCase aliases:

| Маршрут | Фильтры |
|---|---|
| GET /work-sessions | locationId, managerId, dispatchId, assignmentId, from, to |
| GET /assignments | dispatchId, managerId, from, to |
| GET /locations/{id}/dispatches | from, to |

Query layer сначала получает разрешённую коллекцию через WorkSessionService /
CatalogService, затем пересекает фильтры, и лишь затем HTTP вызывает CursorPager.
HTTP-контроллеры не читают repository. Непересекающийся период, неизвестный или
недоступный ID **в фильтре коллекции** даёт пустой список 200, nextCursor=null.
Прямой path location по-прежнему проверяется policy и даёт 404 вне области.

Manager ID сравнивается как строгая строка. Assignment scope использует только
явные разрешённые work_session_ids; совпадение менеджера/офиса/даты не заменяет
связь. Период сессий определяется по startedAt в Europe/Moscow, период назначений
и выездов — по workDate выезда. From/to включительны: эквивалент полуоткрытого
интервала местных полуночей. Исходные coverage/reasonCode сохраняются.

Пара дат и from<=to проверяются отдельным внутренним `_ListFilters`, без
наследования от overview/evidence `DateRangeQuery`. В коллекциях dispatchId
и явные даты разрешены одновременно и пересекаются. Overview/evidence DTO
по-прежнему запрещает сочетание: принятый DTO не изменён.

`CanonicalDate` в HTTP использует `BeforeValidator`: исходная строка обязана
полностью совпадать с ASCII `[0-9]{4}-[0-9]{2}-[0-9]{2}`, затем календарная дата
проверяется `date.fromisoformat`. Unix epoch (`0`), datetime, whitespace,
неполная форма и невозможные даты отклоняются до Pydantic coercion.
Runtime OpenAPI сохраняет camelCase aliases и `type: string, format: date`.
Ошибки HTTP и query-layer обрабатываются существующими handlers: safe
400 invalid_filter без отражения ввода/traceback.

Повторный author-fix после CHANGES_REQUIRED на `b7ad465` исправляет F1/F2
отчёта review commit `519245dfdb650be7d94e51924d0028796a4ade47`.
Прежние тесты ошибочного 400 для допустимых dispatch+date запросов заменены
положительными проверками пересечения и пустого непересекающегося периода.

## Авторские проверки

- 137 unittest, включая 16 HTTP-тестов и 15 query-тестов.
- Ruff check/format и mypy текущего Signal.
- Проверка ответов реализованных HTTP-маршрутов по статическому OpenAPI M01.
- Разграничение ролей, чужие ID, смена cookie, scoped pagination,
  повторное открытие/закрытие сессии и отсутствие выдуманного анализа.
- Репро R1: managerId=1, неизвестные assignment/dispatch, период 2099,
  неполные/обратные/невалидные даты, пересечение фильтров; фильтрация до paging,
  nextCursor только для совпавшего набора, limited supervisor и Moscow midnight.
- Runtime OpenAPI содержит все query-параметры трёх маршрутов из static OpenAPI.
- F1/F2: dispatch+dates с limit=1, ограниченная область и неизвестный dispatch;
  строгие даты во всех трёх списках (оба поля), epoch/datetime/whitespace,
  unicode digits, неверный leap day; корректный leap day принимается.
- MCP graph-first: отдельный индекс `skynet-m08-filters`, snippets и coverage
  проверяемых путей (best-effort, не замена runtime-тестам).

Независимое ревью этой интеграции, реальный браузер с backend и полный
сквозной сценарий остаются обязательными следующими проверками.
