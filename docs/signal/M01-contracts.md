# M01: границы и использование контрактов

Исходники требований (содержимое сохранено, CRLF нормализован в LF):
[ТЗ, редакция 2](sources/SkyNet-Signal-TZ.md), [database.md](sources/database.md).
Решение HTTP: [ADR-001](ADR-001-fastapi-contract-first.md).
Сопоставление и ограничения: [реестр расхождений](discrepancies.md).

## Экспорт Python и JSON

Потребители импортируют конкретные классы из `skynet_llm.signal.dto`
или модуль `dto` из `skynet_llm.signal`. `signal/__init__.py` обязателен,
чтобы пакет попадал в wheel при `namespaces=false`.

```python
from skynet_llm.signal.dto import DemoSessionRequest, WorkContext

request = DemoSessionRequest(account_id="manager-1")
assert request.model_dump(by_alias=True) == {"accountId": "manager-1"}
# WorkContext.model_validate(payload)
# context.model_dump(mode="json", by_alias=True)  # сохранить все null
```

- Все DTO раздела 6.2 присутствуют с исходными именами: `WorkContext`,
  `DialogueReview`, `Finding`, `Overview`, `Metric`, `Sales`, `Losses`,
  `Focus`, `ImportJob`, `Scope`, `ExistingClientTopics`, `Quality`, `DailySummary`.
- Авторизация/списки: `DemoAccount`, `DemoAccountList`, `DemoSessionRequest`,
  `Me`, `ErrorResponse`, `ApiError`, конкретные `*List`.
- Каталог: `Location`, `Manager`, `MobileOffice`, `Team`, `TeamMember`,
  `Dispatch`, `Assignment`; у сущности ID называется `id`, а ссылка —
  `dispatchId`/`assignmentId` и т.п. Членство содержит `validFrom/validTo`;
  `validTo` — включительно, `null` — без окончания. Связи с сессиями только явные.
- Сессии: `WorkSession` — минимальная карточка из ТЗ;
  `WorkSessionListItem` — дополнительно manager/assignment/dispatch/team;
  `OpenWorkSessionRequest` принимает только `assignmentId`.
- Отчёты: `TeamOverview` расширяет `Overview` сокращёнными членами/выездами
  и персональными `memberOverviews`. `ManagerProfile` содержит обзор, счётчики
  пунктов/сессий, доступные сессии и состояние сводки. Диалоги профиля получают
  через списки разрешённых сессий, не через скрытый полный источник сводки.
- `Sales.visitToApplication/applicationToConnection` имеют тип
  `ConversionMetric`, специализацию `Metric` с долей 0–1 и обязательными
  nullable-ключами `numerator/denominator` без default. Обычный `Metric` для
  количеств по-прежнему допускает частичное подтверждённое число.
- Сводки: `SummaryJob` — общая транспортная оболочка; ровно один владелец по
  `SummaryType`, типизированное содержимое `DailySummary`/`WeeklySummary`.
  `completed` требует содержимое и `completedAt`; `failed` — `errorMessage`.
  `SummaryAvailability` (`available/unavailable/not_published`) не заменяет
  `SummaryStatus` и не является статусом хранения. При недоступности по правам
  полный текст отсутствует, `summaryReasonCode="summary_sources_forbidden"`.
- `DialogueReview.number` — необязательная строковая подпись; не BIGINT
  и не внешний ID клиента. Если её нет, UI может показать строковый `id`.
  `topic=null` означает отсутствие установленной темы; `label` критерия обязателен.
- `ImportMetadata` описывает текстовые поля multipart; бинарное `file`
  описано схемой OpenAPI `ImportUpload`, не публичным `dict[str, Any]`.
  `ImportSegmentError.segmentKey=null` допустим для ошибки файла до сегментации.
- Enum БД: `Category`, `Outcome`, `StoredAnalysisStatus`, `SummaryStatus`,
  `SummaryType`, `FindingKind`, `EvidenceBasis`, `VerificationState`.
  `AnalysisStatus` расширяет **представление отсутствующего** анализа
  `not_analyzed/queued/processing/failed`, но не значения хранения.

`BigIntId` — строгая непустая десятичная строка положительного ID до 19 цифр;
числа JSON и Python, bool, знак, ведущий ноль, экспонента не принимаются.
Это wire-ограничение, проверка верхней границы signed BIGINT принадлежит адаптеру.
Справочные/серверные ID (`team`, dispatch, assignment, import, account, office,
cursor) — строгие непробельные строки, не искусственные BIGINT.

## Nullable, охват и доказательства

Обязательный nullable ключ и необязательный ключ — разные вещи в JSON Schema.
Например, `Location.district`, `WorkSession.endedAt`, `DialogueReview.checklist`
обязательны и принимают `null`. Для известных нулей передаётся `0`.
У `WorkContext` без истории все шесть полей из ТЗ равны `null`.
Неизвестный процент — `null`, а не `0`; `Quality.reasonCode` может объяснять
нулевую базу или несопоставленную версию (`no_evaluated_criteria/unmapped_rubric`).
Цвет — только UI-проекция доли, не `category`.

`Metric` различает `complete/partial/unavailable`: unavailable всегда с null,
конверсия с нулевым знаменателем — null. Конверсия неполной базы не выдаётся;
подтверждённое частичное количество допустимо. Числитель/знаменатель идут парой;
при полностью недоступном источнике оба могут быть null (не выдуманный ноль).
Суммы колонок потерь и cross-version rubric mapping проверяет расчёт M05.

`Sales.coverage` содержит `unknownClientType`, `unknownOutcome`,
`unattributedApplications`, `applicationsWithoutExternalId`.
Коды причин источников — строки из версионируемого каталога:
`billing_unavailable`, `crm_unavailable`, `schedule_unavailable`,
`summary_sources_forbidden`, `unmapped_rubric`, `no_evaluated_criteria`.
Их список открыт для адаптеров; это не новые значения outcome или статуса БД.

Доказательство — полная дословная реплика текущего диалога с совпадающей ролью.
Пустые evidence разрешены для `absence_in_transcript` только на полной записи;
это не найденная цитата. `reported` означает сообщение клиента, не верификацию CRM.
`Finding.manager_error` требует `guidelineItem`, `client_problem` — null.
Сохранённый report и полный снимок методички не заменяются DTO экрана.
Консервативная проекция ядра может дать `unverifiable` и не дать находку missed;
DTO не повышает это до замечания (см. реестр).

## HTTP

Все пути, параметры, роли, success-DTO, cookie и ошибки перечислены
в `contracts/openapi.yaml`. Все коллекции: `{items, nextCursor}`, limit 1–100
(по умолчанию 50); cursor непрозрачен, null означает конец.
Пустая разрешённая коллекция — 200, не 404.
Общий ErrorResponse: `{error:{code,message,requestId}}`.
Одинаковое 404 для отсутствия и выхода за область; 403 для запрещённой роли.

Дополнения для UI: `GET /demo/accounts`, `/work-sessions`, `/assignments`,
`/managers`, `/mobile-offices`; `POST /imports/{id}/retry`;
`POST /locations/{id}/weekly-summaries/{weekStart}/finalize`.
Закрытие сессии не публикует день. Ручной finalize и событие расписания вызывают
один сервис; повтор completed возвращает прежний результат, failed — то же
задание в pending. Дневной/недельный finalize возвращает SummaryJob с HTTP 202,
в том числе при повторном готовом результате. Текущий статус/готовый день
читается через WorkContext/ManagerProfile; повтор finalize тоже возвращает его.

Даты `from/to` включительные и идут парой; с dispatchId взаимоисключающие для
обзора/оснований. У списка сессий dispatchId допускает дополнительный фильтр
даты. `asOf` — UTC с обязательным смещением, response содержит фактическую
отсечку. Все события имеют timezone. Дневные/недельные границы считает сервис
по Europe/Moscow, не браузер. В endpoint finalize weekStart — понедельник уже
закончившейся календарной недели. Время нельзя брать из времени анализа.

## Учебные JSON-примеры

`contracts/examples/manifest.json` связывает каждый JSON-файл с конкретным DTO.
Это payload-примеры, **не** замена фикстур восьми таблиц и коммерческих событий.

Основа `overview-20-3-2.json`:

| База | Единицы / правила |
|---|---|
| 20 новых визитов | 20 различных dialogue ID, явный clientType=new |
| 3 заявки | 3 различных external_application_id с однозначным originDialogueId среди этих 20 |
| 2 подключения | активации двух из трёх заявок к указанному asOf |
| 17 без заявки | остальные 17 — явные application_declined без поздней подтверждённой заявки |
| 2 запроса расторжения | 2 визита existing, основная тема termination_request, не подтверждённый отток |
| 1 отключение | 1 уникальный external subscriber ID, событие биллинга связано с исходным existing-визитом |

Конверсии **3/20=0.15** и **2/3=0.6666666666666666** (без округления API).
Потери разделены: 10 price + 7 unknown = 17 визитов без заявки;
0 price + 1 unknown = 1 отключение. Между колонками нет общего итога.
`overview-billing-unavailable.json` отключает источник активаций и отключений:
оба значения и вторая конверсия null; 17 и 15% остаются известны.
Пример quality — 10 пригодных анализов с одним критерием demo-v1 на диалог:
7 выполнений из 10 применимых оценок. Период обзора — московские сутки
2026-11-29, совпадает с workDate выезда dispatch-1 и временем его сессии.
20 коммерческих визитов не означают 20 разобранных разговоров.
`sales-partial.json` отдельно показывает частичные подтверждённые количества
и null-конверсии с явно переданными nullable-ключами базы.

Другие примеры: первая смена без истории; предыдущий частичный completed итог;
неразобранный визит с max signed BIGINT строкой; finding отсутствующего действия
и прямая реплика; partial import; unavailable schedule; несколько сессий одного
назначения; pending/failed сводки; общая ошибка. demo-accounts — первая страница
каталога, не весь состав. Полная backend-фикстура M02 содержит шесть команд
по четыре человека и по два назначения на выезд.

## Проверки автора

Из worktree, без установки editable в общую venv:

```sh
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m unittest discover -s tests -v
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python contracts/build_openapi.py --check
/Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff check --select E4,E7,E9,F,I src tests contracts/build_openapi.py
/Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff format --check src tests contracts/build_openapi.py
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m mypy --follow-imports=silent src/skynet_llm/signal/dto.py
```

Для независимой проверки нужен другой агент и авторский SHA. Реальный HTTP,
изоляция доступа, гонки, работа очереди, формулы над таблицами и UI здесь
не реализованы и должны проверяться в M02–M08, а не считаться проверенными M01.
