# M02/M03 — серверная основа в памяти

Исходный commit: `af6db58` (M01 независимо проверен). Авторские изменения только
в domain/ports/storage/catalog/work/clock/fixtures/errors и четырёх тестовых
файлах. HTTP, DTO, frontend, анализатор и формулы отчётов не меняются.
Нужна независимая проверка авторского SHA; этот документ не заменяет PASS.

## Публичный API для M04 / M05 / M08

Все ID восьми таблиц — строгие положительные строки signed BIGINT. Числовой
Python/JSON ID не приводится к строке. Имена полей домена соответствуют SQL,
DTO сериализуются существующим M01 camelCase. `None` остаётся неизвестным.

### domain.py

- `Record` — frozen Pydantic base; вложенные модели могут быть mutable, поэтому
  repository всегда копирует входы, выходы и снимки.
- Восемь записей: `LocationRecord`, `ManagerRecord`, `WorkSessionRecord`,
  `DialogueRecord`, `DialogueAnalysisRecord`, `AnalysisFindingRecord`,
  `SummaryRecord`, `SummarySourceRecord`.
- `GuidelineCriterion(id, title, rubric)`, `GuidelineSnapshot(version, criteria)`,
  `ClientFeedback(question_ids, answer_ids, answer_quote)`.
- `DialogueAnalysisRecord.report` — полный `TxtAnalysis`; при записи повторно
  выполняется `TxtAnalysis.from_payload`, сверяются transcript, число `met`,
  полный `checklist_config`, `model_id` и `prompt_version`.
- `AnalysisFindingRecord` сохраняет все `evidence_ids` и полные `evidence_quotes`
  (`dto.Evidence`). Реплика и роль должны дословно совпадать с текущим диалогом.
  `manager_error` требует существующий критерий, `client_problem` — null;
  отсутствие действия допустимо только для полной записи.
- `SummaryRecord.content: DailySummary | WeeklySummary | None`, `key` — tuple
  `(type, owner_id, period_start, period_end)`. Тип владельца, московские границы,
  статусы и согласованность метаданных содержимого проверяются доменом.

### ports.py / storage.py

`Repository` — Protocol. `MemoryRepository(lock=None)` — адаптер:

```python
snapshot() -> RepositorySnapshot
atomic() -> ContextManager[None]  # reentrant shared RLock; rollback on exception
lock -> RLock
next_id(table: TableName) -> str
insert(record: Record) -> Record
update_session(record: WorkSessionRecord) -> WorkSessionRecord
find_dialogue_by_source(source_message_id: str) -> DialogueRecord | None
save_analysis(record: DialogueAnalysisRecord,
              findings: Sequence[AnalysisFindingRecord]) -> DialogueAnalysisRecord
reserve_summary(record: SummaryRecord) -> SummaryRecord
update_summary(record: SummaryRecord) -> SummaryRecord
publish_summary(summary_id: str, content: DailySummary | WeeklySummary,
                analysis_ids: Sequence[str]) -> SummaryRecord
finalise_day(manager_id: str, value: date) -> None
delete(table: TableName, record_id: str) -> None
```

`TableName` содержит ровно восемь SQL-имён. `RepositorySnapshot` содержит
read-only mapping `locations`, `managers`, `work_sessions`, `dialogues`,
`dialogue_analyses`, `analysis_findings`, `summaries`, `summary_sources`.
Ключ последних — `(summary_id, analysis_id)`. Значения отделены deepcopy;
изменение вложенного DTO снимка не изменяет хранилище. Расписание и коммерческие
события **не** добавляются в восемь таблиц.

Дополнительный `snapshot.finalised_days: frozenset[(manager_id, date)]` — guard
новых сессий и приёма **новых** импортов. M04 должен проверять guard под тем же
`repository.atomic()` при резервировании задания, после поиска уже принятого
идемпотентного ключа. Уже принятые до отсечки задания могут дописать результаты;
сам `insert(DialogueRecord)` не блокируется финализацией дня. Отсечка очереди
и ожидание заданий принадлежат M04/M05, не этой основе.

`insert` предназначен для базовых четырёх таблиц. Analysis+findings пишутся
только через `save_analysis`. Один анализ на dialogue; completed повторно
возвращает существующий результат. Уточнение needs_review сохраняет тот же
analysis ID, заменяет findings целиком и откатывается целиком при ошибке.
После ссылки из опубликованной summary замена запрещена.

`reserve_summary` возвращает существующий ключ, включая failed/completed.
Для повтора failed вызывается `update_summary` с тем же ID в pending.
Допустимы pending→processing/failed, processing→failed, failed→pending.
Completed создаётся только `publish_summary`: содержимое и точный набор
source IDs записываются атомарно. Повтор completed возвращает первый результат,
не меняет состав источников. NO ACTION: связанные записи не удаляются каскадом.

M05 вызывает `WorkSessionService.finalise_day` с проверкой всех сессий дня;
низкоуровневый `repository.finalise_day` доверенный и сам не авторизует аккаунт.

### catalog.py

- `Account(id, name, role, manager_id, allowed_location_ids, allowed_session_ids)`.
  Только сервер выбирает этот объект; **не** принимать его из тела HTTP.
  `allowed_location_ids=None` — все точки; session grants дополняют область.
- `SESSION_COOKIE = "signal_session"`.
- `DemoSessionService(repository, accounts)`:
  `accounts()->DemoAccountList`, `create(account_id)->(token, Me)`,
  `resolve(token|None)->Account`, `me(token|None)->Me`, `revoke(token)->None`.
  Это фактические имена login/authenticate, отдельных AccountService/Policy
  aliases нет. Token хранится сервером; возвращается отдельно только адаптеру
  cookie, никогда внутри DTO. HTTP отвечает cookie с атрибутами из M01.
- `Membership(team_id, manager_id, valid_from, valid_to)`, `includes(date)`;
  valid_to включительно. `TeamRecord`, `DispatchRecord`, `AssignmentRecord`.
- `CatalogSnapshot`: version, available, teams, memberships, dispatches,
  assignments, mobile_offices — read-only/detached.
- `DemoCatalog(repository, *, teams, memberships, dispatches, assignments,
  mobile_offices, version="demo-schedule-1", available=True)`:
  `snapshot`, `set_available`, `validate(snapshot, demo_shape=False)`,
  `atomic`, `replace_schedule(assignments, dispatches=())`.
  Последний — доверенный batch writer, не HTTP service. Общий lock с repository.
  Проверяются ссылки, историческое членство, два различных назначения на выезд,
  max один выезд для сессии, дата/пункт/офис/менеджер явной ссылки.
  `demo_shape=True` дополнительно проверяет 6 команд по 4 человека.
- `AccessPolicy(repository, catalog)`: `check_account`,
  `require_supervisor`, `permits_session`, `permits_location`,
  `session(account,id,snapshot=None)`, `dialogue(account,id,snapshot=None)`,
  `allowed_sessions(account,snapshot=None)`,
  `summary(account,id,snapshot=None)`,
  `dispatch_sessions(account,id,snapshot=None)`,
  `team_sessions(account,id,from_date=None,to_date=None,snapshot=None)`.
  Проверка summary охватывает **все** источники; для дневного блока также
  проверяется область всего дня. Team scope использует только явные
  `assignment.work_session_ids`; дата/офис/имя не дают привязку.
- `CatalogService(repository,catalog,policy)`:
  `locations(account)->LocationList`, `managers(account)->ManagerList`,
  `mobile_offices(account)->MobileOfficeList`, `teams(account)->TeamList`,
  `dispatches(account,location_id)->DispatchList`,
  `assignments(account)->AssignmentList`,
  `save_assignments(account,assignments,dispatches=())->tuple[AssignmentRecord,...]`.
  Списки уже авторизованы, не пагинированы (`next_cursor=None`);
  HTTP CursorPager выполняет slicing. Без каталога Team/Dispatch/Assignment
  lists имеют unavailable/schedule_unavailable, точечные сессии доступны.

### work.py / clock.py / errors.py

- `WorkSessionService(repository,catalog,policy,clock)`:
  `open(account,assignment_id)->WorkSession`,
  `close(account,session_id)->WorkSession`,
  `list(account,location_id=None,dispatch_id=None)->WorkSessionList`,
  `finalise_day(account,manager_id,value:date)->None`.
  Операции supervisor-only; manager ID берётся из назначения. Повтор open
  переиспользует открытую сессию; после close допустима новая сессия того же
  дня до finalise. Закрытая запись никогда не открывается повторно.
  `session_dto(record,settlement)->WorkSession`.
- `Clock.now()->aware UTC`, `SystemClock`, `FrozenClock(value=DEMO_NOW)`:
  `now`, `set(value)`, `advance(timedelta)->datetime`.
  `DEMO_NOW=2026-11-29T12:00:00Z`, `MOSCOW`, `aware_utc`,
  `work_date`, `day_bounds(date)`, `week_bounds(date)`.
- `AppError(status, code, message)` с безопасным текстом;
  helpers `not_found()`, `forbidden()`, `conflict()`.
  Чужое и отсутствующее — одинаковый 404; запрещённая роль / inactive — 403.
  Технический ValueError в доверенном репозитории не передавать клиенту:
  HTTP boundary использует свой error envelope, без traceback/transcript.

## Подключение

```python
from skynet_llm.signal.catalog import AccessPolicy, DemoSessionService
from skynet_llm.signal.clock import FrozenClock
from skynet_llm.signal.fixtures import create_demo_data
from skynet_llm.signal.work import WorkSessionService

data = create_demo_data()
repo = data.repository
auth = DemoSessionService(repo, data.accounts)
token, me = auth.create("supervisor")  # token -> signal_session cookie only
account = auth.resolve(token)
policy = AccessPolicy(repo, data.catalog)
work = WorkSessionService(repo, data.catalog, policy, FrozenClock())
session = work.open(account, "dispatch-1-2026-11-29-manager-1")  # "101"

with repo.atomic():
    snap = repo.snapshot()
    dialogue = policy.dialogue(account, "4", snap)
    prior = repo.find_dialogue_by_source(dialogue.source_message_id)
    # M04: repo.save_analysis(validated_record, validated_findings)
    # M05: repo.reserve_summary(record), repo.publish_summary(id, content, ids)
```

## Фикстуры и отдельные источники

Публичные символы fixtures.py: `DemoData`, `create_demo_data`,
`create_demo_repository`, `create_demo_catalog(repository=None)`,
`create_demo_accounts`, `create_demo_sources(repository)`,
`bundled_red_dialogue`, `RED_EXAMPLE_KEY`, `CURRENT_DISPATCH_ID`,
`CURRENT_SESSION_IDS`, `PREVIOUS_SESSION_IDS`, `FIRST_SESSION_IDS`.

| Объект | IDs / смысл |
|---|---|
| accounts | supervisor; supervisor-limited только location 1; manager-1…manager-24 |
| locations | 1 Озёрки, 2 Сосны, 3 Рощино, 4 Озёрки (другое место) |
| managers | 1…24; 24 inactive; 3/4 пустые первые сессии |
| teams | team-1…team-6; по четыре последовательных manager ID |
| offices | office-1…office-4, не ID команды |
| текущий выезд | dispatch-1-2026-11-29; assignments `<dispatchId>-manager-1/2` |
| текущие сессии | 101/102 менеджеры 1/2, location1, открыты 29 ноября |
| первые сессии | 103/104 менеджеры 3/4, location2, dispatch-1-first |
| история manager1 | 91/92, 28 ноября locations1/2, закрыты; по одному диалогу |
| inactive history | session124, manager24, 27 ноября location3 |
| dialogues1…3 | new + green application_created, demo-application-1…3 |
| dialogues4…20 | new + red application_declined (17) |
| dialogues21/22 | existing + red contract_termination (2), не подтверждённый отток |
| dialogues91/92 | история вне текущих 20 новых визитов |
| commercial | 3 applications с origin_dialogue_id, 2 activations, 1 disconnection |
| disconnection | demo-subscriber-1, origin_dialogue_id21, 29 ноября11:00UTC |

Для команды1 есть выезды по двум пунктам 28/29 ноября. Другие выезды:
`dispatch-<2…6>-2026-11-29`, `dispatch-1-2026-11-28-a/b`,
`dispatch-6-inactive`, `dispatch-6-inactive-today`.
Assignment ID всегда `<dispatchId>-manager-<managerId>`.

Красные диалоги используют все 100 полных реплик bundled
`load_examples()` с `id="long_dialog_100"`; `bundled_red_dialogue()` даёт точный
TXT в формате parse_txt и tuple Reply. Список load_examples — не dict:
M04 выбирает `next(e for e in load_examples() if e["id"]==RED_EXAMPLE_KEY)`.
Зелёные содержат явно учебную строку «Учебная заявка зарегистрирована».
В seed нет принятых анализов/сводок: M04 детерминированно добавляет их сам.

Публичные ports.py: `TableName`, `RepositorySnapshot`, `Repository`, `Clock`,
`DialogueAttributes`, `ApplicationEvent`, `ActivationEvent`,
`DisconnectionEvent`, `Source[T]`, `CommercialSources`.
`Source(records=(),available=True,partial=False).coverage` возвращает
complete/partial/unavailable. `CommercialSources.validate(snapshot)` проверяет
ссылки, временные метки и однозначную атрибуцию; атрибуты new/existing,
reason_code/topic_code не выводятся из цвета и не помещаются в восемь таблиц.

## Проверка и ограничения

Тесты `test_signal_access/storage/work/fixtures.py` проверяют отказные сценарии,
чужие IDs, history scope, inactive, неизменность snapshot, точные evidence,
NO ACTION, rollback, уникальность source/analysis/summary, параллельные
open/close/reserve/publish, finalized day, Moscow boundaries и состав фикстур.
Команды автора (shared venv, без editable install):

```sh
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m unittest discover -s tests -v
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m mypy --follow-imports=silent src/skynet_llm/signal/{domain,ports,storage,catalog,work,clock,fixtures,errors}.py tests/test_signal_{access,storage,work,fixtures}.py
/Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff check --config /Users/zunk/Documents/projects/skynet/pyproject.toml src tests
/Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff format --check --config /Users/zunk/Documents/projects/skynet/pyproject.toml src tests
```

MCP graph-first: worktree индекс `skynet-m02-m03`, search_graph/get_code_snippet
и check_index_coverage для использованных путей. Индекс — навигация, не
доказательство runtime-инвариантов. SQL/DB/миграций и сетевых источников нет.
HTTP cookie flags, лимиты/cursors, очередь, end-to-end и математические формулы
не проверяются этим модулем: это отдельные M04/M05/M08 приёмки.

Результат авторской проверки: **89 unittest PASS**, из них 44 новых M02/M03;
ruff check и format --check для `src tests` PASS; mypy для восьми новых модулей
и четырёх тестовых файлов PASS, без исключений DTO. В baseline тестах FastAPI
выдаёт предупреждение Starlette/httpx deprecation; оно не связано с M02/M03.
MCP coverage для всех 13 авторских путей: metadata_match / no_recorded_issue.
Независимый reviewer и сквозная приёмка ещё не выполнены.
