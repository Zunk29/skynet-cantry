# M05 — расчёт отчётов и сервисы итогов

Актуальная интеграция сервисов описана в разделе **«Завершение phase B»**
ниже. Следующий раздел сохраняет историю phase A и её ограничения на тот момент.

База: `fae21fea56ab9ec71a7952ef5f689b9435784440`, ветка
`feature/m05-reporting`, worktree `.local/worktrees/m05`.
Контракт: принятые DTO M01, `contracts/openapi.yaml`; правила:
`sources/SkyNet-Signal-TZ.md` §§ 2.2, 3.3, 5.1.7–10, 6.

**Это не завершение M05.** Здесь нет snapshot-адаптера к M02/M03,
авторизующего сервиса, HTTP, закрытия дня, публикации дневных/недельных
сводок, заданий и атомарной фиксации `summary_sources`. Они относятся
к следующей фазе. Общие DTO, domain/storage, legacy и frontend не менялись.

## Входные records (`skynet_llm.signal.metrics`)

Все records — `@dataclass(frozen=True)`, коллекции — tuple/frozenset.
`DialogueFacts` принимает `Finding`/`Reply` DTO и немедленно копирует их
в immutable `FindingSnapshot`/`ReplySnapshot` с `Quote`. `QualityObservation`
так же отделяет display checklist DTO в `ChecklistSnapshot`. Изменение
исходного DTO не меняет снимок; DTO результата также не разделяют изменяемые
объекты с входом.

- `DialogueFacts(id, occurred_at, client_type, outcome, ...)`:
  `external_application_id`, `reason_code`, `topic_code`, `findings`, `replies`,
  `analysis_completed`, `source_coverage`, `reason_source`.
  Внешний ID — подтверждение **от проверенного domain-источника** по §2.2,
  не ID из речи, не результат LLM/upload-извлечения и не вывод из outcome.
  Отдельное событие добавляет время регистрации, а не создаёт подтверждение.
  `analysis_completed=False` по умолчанию; находки для тем/фокуса/цитат
  используются только при `True`. Цитаты обязаны совпадать с полной репликой
  текущего визита по ID, роли и тексту. Основание отсутствием действия требует
  `source_coverage=complete`.
- `ApplicationEvent(external_id, registered_at, origin_dialogue_id=None)`.
- `ActivationEvent(application_id, activated_at, event_id)`.
- `DisconnectionEvent(subscriber_id, origin_dialogue_id, event_at, event_id,
  reason_code=None)`.
- `SourceState(coverage=complete, reason_code=None)` отдельно для визитов,
  заявок, активаций, отключений. Адаптер обязан явно передавать состояние
  каждого источника; пустой tuple **не доказывает** его полноту.
- `QualityObservation(dialogue_id, rubric_version, items,
  snapshot_rules_confirmed, checklist_completed_count, analysis_completed=True)`.
  Последний флаг означает именно принятый `completed`, не `needs_review`.
  Подтверждение правил относится к сохранённому `guideline_snapshot`.
- `CriterionMapping(rubric_version, criterion_id, canonical_id)` — только
  подтверждённое соответствие, не сопоставление по названию.
- `CodeCatalog(version, entries, unknown_label)` и
  `CodeEntry(code, label, priority, finding_titles)` — версионируемые причины
  и темы. Точное соответствие заголовка `client_problem` каталогу, без
  нечёткого поиска/LLM. Явный основной код приоритетнее; иначе минимальный
  `(priority, code)`. Неизвестный код — всегда `unknown`. Учебные значения
  по умолчанию: `REASONS` / `TOPICS` версии `signal-*-1`.
- `ReportInputs` объединяет перечисленное; не импортирует будущие domain-модели.

## Публичные функции

`skynet_llm.signal.reporting`:

```python
moscow_period(first: date, last: date | None = None) -> dto.Period
build_overview(scope: dto.Scope, period: dto.Period,
               as_of: datetime, inputs: ReportInputs) -> dto.Overview
build_loss_evidence(period: dto.Period, as_of: datetime, inputs: ReportInputs,
                    *, reason_code: str | None = None,
                    kind: dto.LossKind | None = None) -> dto.LossEvidenceList
```

`first/last` включительны как API-даты. Период — московские полуночи,
преобразованные в UTC. Все timestamps входных records, границы периода
и `as_of` обязаны иметь нулевое смещение; naive и не-UTC отклоняются.
Визиты ограничиваются `start <= occurred_at < end` и `occurred_at <= as_of`.
Позднее коммерческое событие сохраняет исходный cohort визитов, даже если
оно вне календарного периода. События после `as_of` не участвуют, но
считаются при следующем вызове с поздней отсечкой.

`build_loss_evidence` повторно использует тот же расчёт и фильтры.
Возвращает полный детерминированный список, `next_cursor=None`; пагинация
и проверка доступа — задача сервиса. Внутренняя единица `LossCase`
immutable, содержит `kind`, код, происхождение причины и полную `Quote`.
`reason_source=billing` подтверждает источник кода отключения; цитата из
находки не становится подтверждением биллингового события. При `unknown`
исходная цитата пригодной `client_problem` сохраняется без выдуманного кода.

Низкоуровневые функции `metrics`:

- `select_dialogues(inputs, period, as_of)` — уникальный cohort; одинаковые
  копии визита схлопываются, противоречивые ID дают `ValueError`.
- `attribute_applications(dialogues, events, as_of, *, context_dialogues=None)`
  — immutable `ApplicationSelection`: уникальные подтверждённые **к отсечке**
  заявки, число неатрибутированных записей, `missing_registration_ids` и
  `temporally_unresolved_visits`. Последние два frozenset сохраняют verified
  identities без регистрации и связанные визиты, не изобретая timestamp.
- `calculate_commercial(dialogues, inputs, as_of)` — `CommercialResult`:
  DTO `sales`, DTO `losses`, tuple `cases`, frozenset `lost_dialogue_ids`.
- `calculate_topics(dialogues, inputs) -> dto.ExistingClientTopics`.
- `calculate_quality(observations, mapping=()) -> dto.Quality`.
- `calculate_focus(dialogues, lost_dialogue_ids) -> dto.Focus | None`.

Низкоуровневые коммерческие/тематические/фокусные функции принимают уже
уникальные и отфильтрованные визиты из `select_dialogues`; внешним
потребителям рекомендуется `build_*`. Нет внешних `dict[str, Any]`.
JSON сериализуется стандартным DTO `model_dump(mode="json", by_alias=True)`.

## Существенные правила

- Verified ID подтверждает существование заявки, даже без отдельного
  регистрационного события. Все публичные отчёты этой фазы имеют обязательный
  `as_of`, поэтому для **полного временного** подсчёта нужны также
  `registered_at <= as_of`, известный новый origin и регистрация не раньше
  визита. Явный origin авторитетнее копий ID; без него требуется единственный
  кандидат. Неоднозначность исключается из конверсии и снижает охват.
  Копия ID вне периода не должна создавать ложную однозначность.
  Явно посторонние события с origin вне cohort не влияют на числа.
- **Политика R1: неизвестное время не равно отсутствию заявки.**
  Если у verified ID нет ни одного регистрационного события, время
  не подменяется временем визита/отчёта/активации. Заявки возвращаются как
  датированная нижняя граница с `coverage=partial` и
  `reason_code=missing_application_registered_at`; обе конверсии — null.
  Связанные новые визиты исключаются из числа потерь и loss evidence, охват
  «Без заявки» также partial. Это не полный ноль заявок и не доказанная
  потеря. Unique ID с уникальным новым origin не становится неатрибутированным
  только из-за отсутствия времени; дубли ID с неоднозначным origin дают один
  `unattributed` и исключают все соответствующие неразрешённые визиты из потерь.
  При наличии известного **будущего** события timeless fallback запрещён:
  заявка считается только при достижении `registered_at`, до него действует
  известное отсутствие подтверждения к отсечке. Наличие событий проверяется
  по конкретному ID, включая события после `as_of`.
- Число заявок — уникальные external IDs; числитель первой конверсии —
  **уникальные визиты с заявкой**, не количество заявок и не разность этапов.
  Подключение — уникальная заявка с валидной активацией после регистрации.
- «Без заявки» — только новые `application_declined` без подтверждения
  к отсечке и без неразрешённого verified ID с неизвестным временем.
  `other`/`undetermined` учитываются в `unknown_outcome`,
  а `application_created` без внешнего подтверждения и без ID — в
  `applications_without_external_id`. У M01 это четыре фиксированных
  coverage counters; дополнительные поля DTO не вводятся.
- Отключения дедуплицируются по абоненту в области отчёта; первый валидный
  event по времени/стабильному ключу определяет один origin и одну причину.
  Пустые subscriber/event IDs, событие до визита, чужой origin и будущее
  событие не считаются. `contract_termination` сам ничего не подтверждает.
  Тема расторжения приходит из явного кода либо `client_problem`, не из цвета.
- Потери содержат две независимые колонки, без суммы разнородных единиц.
  Одна причина на случай обеспечивает равенство суммы строк итогу каждой
  полной колонки. Отключённый billing не обнуляет отказы в заявке.
- Неизвестный client type снижает охват базы до `partial`, но не становится
  `new` или `existing` по исходу/цвету. `complete` допускает 0; `partial`
  показывает наблюдаемые числа, но не итоговую конверсию; `unavailable`
  даёт null. Охват конверсии — худший из зависимых источников.
  Нулевая база — null с `zero_base`. Для недоступной конверсии обе required
  nullable базы — null; для частичной передаются наблюдаемые базы.
- Методичка: `met / (met + partial + missed)`, остальные статусы исключены.
  Несовпадение сохранённого met count, повтор observation/criterion ID,
  конфликт rubric version/label или недопустимое mapping — `ValueError`,
  не молчаливое исключение. Непринятый анализ не участвует.
  Неизвестные правила дают `unknown_rubric_rule` и null ratio.
  Разные версии без полного явного mapping дают `incompatible_rubrics`
  и null ratio; отдельные данные критериев по версиям сохраняются.
  `reviewed_dialogs` — уникальные completed-визиты с известными правилами
  и ненулевым оценённым знаменателем.
- Фокус: только completed `manager_error`, один случай на критерий/визит.
  Приоритет — частота, затем связанные визиты без заявки, затем код.
  Действие берётся исключительно из `recommendation`. Если у победившего
  критерия нет действия, возвращается `None`, а не выдуманная рекомендация.
  Quote — полная реплика, либо null для подтверждённого текстового основания.
  Все командные выводы имеют `verification_state=unverified`.

## Интеграция phase B

Сервис сначала авторизует scope и **все** исходные сессии, findings,
счётчики, события и запрос evidence. `scope.id` — только метка DTO, не
разрешение. Сам чистый расчёт не знает менеджера и не может проверить права.
Нельзя передавать весь глобальный store и полагаться на `scope`.

Затем адаптер создаёт один согласованный immutable `ReportInputs`:
явно сопоставляет тип, outcome, проверенные внешние IDs и UTC-время,
выделяет принятые completed-анализы и сохранённые версии рубрик,
передаёт проверенные display items/count и полные реплики. Для разрешения
дублей ID можно передавать дополнительный **авторизованный** контекст
визитов; наружу попадёт только запрошенный cohort.
Анонимные события без origin/кандидата должны быть заранее ограничены
областью и cohort запрошенного отчёта — они учитываются как
неатрибутированные, не как заявки. Чистый расчёт не может восстановить
принадлежность такого события по одному анонимному внешнему ID.
Состояния источников и версии справочников должны соответствовать снимку.
Заполнять verified ID из upload/LLM запрещено. Сохранённый domain ID не
нужно удалять только из-за отсутствия события: расчёт обозначит неполноту
временного охвата. В этой фазе нет режима без временного фильтра: `as_of`
обязателен; неопределённость времени отражается honest partial, а не вымышленной
датой либо полным отрицанием подтверждённой identity.

Для дневных сводок phase B отдельно реализует правила §3.2, набор исходных
analysis IDs и атомарную публикацию. Здесь это не сделано и не проверено.

## Проверка

Общий интерпретатор: `/Users/zunk/Documents/projects/skynet/.venv/bin/python`,
запуск из worktree с `PYTHONPATH=src`.

```sh
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m unittest discover -s tests -v
/Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff check src tests
/Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff format --check src tests
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m mypy --strict \
  src/skynet_llm/signal/metrics.py src/skynet_llm/signal/reporting.py \
  tests/test_signal_metrics.py
```

Целевые тесты: `-p test_signal_metrics.py`. Проверены 20/3/2, 17 отказов,
два запроса/одно отключение, недоступность/частичность источников, поздние
и будущие события, дубли/явный origin/fallback, неизвестный тип, нулевая
база, смешанные рубрики/mapping, met mismatch, фокус/дедупликация и полные
дословные доказательства. Прогоны не используют внешние модели.

Авторский результат после R1: **88 тестов успешно, из них 43 M05**;
общий Ruff check и format check — успешно, strict mypy трёх новых
Python-файлов — успешно. Единственное предупреждение полного прогона —
существующий Starlette/httpx deprecation warning, тестов с ошибками нет.

### Исправление R1 независимого review

Прочитан отчёт
`review-m05-a/docs/reviews/M05-phase-A.md` (`9acf150e6caa07ec2b222d8a0eb1a391d9c77aa0`).
Независимая inline-репродукция рецензента выполнена до исправления:
`applications=0 complete`, конверсия `0 complete`, потери `1 complete`,
evidence `["1"]` — ошибка подтверждена.

После исправления на тех же входах: `applications=0 partial` как
**датированная нижняя граница**, `missing_application_registered_at`,
конверсии null, потери `0 partial`, evidence `[]`. Verified ID остаётся
в `missing_registration_ids`, timestamp не создаётся. Дополнены регрессии:
точные входы рецензента, смесь датированных/недатированных подтверждений,
ID только в речи, известное будущее событие, несколько неоднозначных
источников одного ID, дедупликация identity и разрешение явным origin.
Исходный набор 20/3/2 и 17 отказов сохранён. Это авторская проверка
исправления, не замена повторной независимой проверки нового SHA.

MCP: сначала `search_graph` проекта `skynet`, затем `index_repository` для
своего worktree с именем `skynet-m05`; DTO coverage проверено.
`docs/` исключён из индекса, поэтому ТЗ прочитан напрямую.
Child/subagent tool в доступном каталоге отсутствует. Авторский прогон
не заменяет независимый review родительским агентом текущего HEAD.

## Завершение phase B — авторская реализация

База `b7612cb`, ветка `feature/finish-report-services`. Изменены только
`report_service.py`, `summaries.py`, два одноимённых тестовых файла и этот документ.
App/bootstrap, общий контракт, формулы, источники и legacy не менялись.
По актуальному указанию владельца новые ревью не запускались.

### Исправления и подтверждённые границы

- `team_overview` заполняет обязательный `Team.members` из истории членства,
  пересекающей период запроса, только для сотрудников разрешённых сессий и
  назначений доступных выездов. Полный состав команды не подставляется.
  Проверены как доступ к пункту, так и отдельный grant одной сессии.
- По умолчанию пункт выбирает последний разрешённый выезд по `(work_date, id)`,
  даже пустой. В текущих фикстурах это `dispatch-5-2026-11-29`, не учебный
  `CURRENT_DISPATCH_ID`. Проверки 20/3/2, 17 потерь и качества явно выбирают
  `CURRENT_DISPATCH_ID`; правило latest не ослаблено.
- `TxtAnalysis` читается через публичные `source_coverage`,
  `checklist_for_display`, `result` и сохранённый `guideline_snapshot`.
  Тесты охватывают исторический v1/v4 и текущий v2/v5, включая их совместное
  использование в дневной сводке.
- Новых воспроизводимых логических ошибок в `summaries.py` не найдено;
  изменения этого файла — только форматирование. Дополнительный тест проверяет,
  что визит после первой отсечки не попадает в текст, счётчики и
  `summary_sources` даже при успешном повторе failed-задания позже этой отсечки.
  Существующие тесты проверяют ожидание вне lock, поздний принятый анализ,
  partial при timeout, неизменность опубликованных источников, ACL всех
  сессий, закрытие дня и недельную календарную границу.

### Публичные API для app/bootstrap

```python
ReportsService(
    repo, catalog, policy, clock, sources, extra_attributes=None,
    *, dialogue_item=None, analysis_state=None,
    confirmed_rubrics=frozenset({"consultation-4"}), criterion_mapping=(),
)
```

`sources` — `CommercialSources` либо callable без аргументов;
`extra_attributes` — callable, возвращающий mapping по dialogue ID.
`dialogue_item(record, snapshot)` и `analysis_state(dialogue_id)` позволяют
использовать текущую проекцию M04 без обращения к внутренностям очереди.

- `location_overview(account, location_id, query) -> dto.Overview`
- `team_overview(account, team_id, query) -> dto.TeamOverview`
- `manager_profile(account, manager_id, query) -> dto.ManagerProfile`
- `loss_evidence(account, scope_kind, scope_id, query, reason_code=None,
  loss_kind=None) -> dto.LossEvidenceList`
- `work_context(account) -> dto.WorkContext`

`query` — `dto.DateRangeQuery`; даты включительны, выезд и даты взаимоисключаются.
Низкоуровневые `inputs_for` / `overview_for` требуют согласованного снимка под
repository lock и повторно проверяют все переданные сессии.

```python
SummaryService(
    repo, policy, work, clock, reports, pending_jobs=None,
    *, wait_timeout=1.0, builder=None,
)
```

- `finalize_daily(account, manager_id, day: date) -> dto.SummaryJob`
- `finalize_weekly(account, location_id, week_start: date) -> dto.SummaryJob`
- `summary_job(record) -> dto.SummaryJob` — проекция записи для GET задания;
  вызывающий контроллер предварительно проверяет `policy.summary`.
- `DayWaiter.wait_for_day(manager_id, value, cutoff, timeout) -> bool` —
  публичный порт M04, совместимый с сервисом импорта.

Для сохранения времени первой отсечки и идемпотентности использовать сервис,
не собирать сводку и связи вручную в HTTP-обработчике.

### Авторские проверки

Общий Python: `/Users/zunk/Documents/projects/skynet/.venv/bin/python`,
из worktree, с `PYTHONPATH=src` для unittest/mypy.

- `python -m unittest discover -s tests -p test_signal_report_service.py -v`:
  **14 успешно**.
- `python -m unittest discover -s tests -p test_signal_summaries.py -v`:
  **13 успешно**.
- `python -m unittest discover -s tests -v`: **336 тестов, 2 failures,
  1 skipped**. Оставшиеся известные failures вне разрешённых файлов:
  `test_signal_analysis.SignalAnalysisTests.test_local_adapter_requires_injection_uses_tempfile_and_core`
  и `test_signal_imports.SignalImportTests.test_explicit_needs_review_refinement_keeps_analysis_id`.
  Оба ожидают completed, но получают needs_review; их исправляет автор legacy/analysis.
- `python -m ruff check src tests`: успешно.
- `python -m ruff format --check src tests`: единственное замечание —
  существующий `tests/test_signal_imports.py`, вне разрешённых файлов.
  Проверка четырёх затронутых Python-файлов успешна.
- `python -m mypy --strict src/skynet_llm/signal/report_service.py
  src/skynet_llm/signal/summaries.py tests/test_signal_report_service.py
  tests/test_signal_summaries.py`: успешно, без подавлений.

Это авторские тесты, не заявление о готовности ещё не подключённых HTTP-маршрутов.
Браузер и реальные внешние источники здесь не проверялись.
