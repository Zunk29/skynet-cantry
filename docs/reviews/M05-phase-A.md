# M05 phase A — независимое повторное ревью

## Актуальный вердикт: PASS

Проверенный авторский HEAD:
`9aab988514498f14cea3a8c638759e5553dd6b55`.

- Дата: 2026-11-29. Рецензент — независимый агент, не автор изменений.
- Worktree: `/Users/zunk/Documents/projects/skynet/.local/worktrees/review-m05-a-final`.
  Ветка: `review/m05-calculations-final`; до отчёта дерево чистое,
  незавершённого чужого отчёта нет. HEAD повторно проверен после тестов.
- База phase A: `fae21fea56ab9ec71a7952ef5f689b9435784440`.
- Разрешённое изменение рецензента — только этот отчёт.
  Код, тесты, DTO и контракты не исправлялись.
- Область PASS: чистые вычисления `src/skynet_llm/signal/metrics.py`,
  сборка DTO `src/skynet_llm/signal/reporting.py`,
  `tests/test_signal_metrics.py`, `docs/signal/M05-reporting.md`.
  **Это не приёмка всего M05 или phase B.**

Прочитаны AGENTS корня и worktree, предыдущий независимый отчёт,
ТЗ редакции 2 §§2.2/3.3/5.1.8/6, текущая документация и все четыре
файла phase A; отдельно рассмотрен diff исправления относительно `69934a0`.
Локальный источник ТЗ:
`/Users/zunk/Documents/projects/skynet/docs/signal/sources/SkyNet-Signal-TZ.md`.
Документируемый короткий путь `sources/SkyNet-Signal-TZ.md` в worktree
отсутствует; использован указанный доступный источник.

MCP graph-first: создан собственный full-индекс `skynet-review-m05-final`
для данного worktree без persistence, затем выполнены `search_graph`
для расчётных функций и `build_overview`, `get_code_snippet` для
`attribute_applications`, `check_index_coverage` четырёх файлов.
Все четыре пути: `metadata_match`, `no_recorded_issue`; это best-effort
сигнал, дополненный чтением исходников, не самостоятельное доказательство.

## Исторический вердикт: CHANGES_REQUIRED

Первое ревью на SHA `69934a04a0006cd267c5d76b6cb501c6d37ee30d`
завершилось **CHANGES_REQUIRED**, блокер R1/P1.
Полный исторический отчёт прочитан из
`/Users/zunk/Documents/projects/skynet/.local/worktrees/review-m05-a/docs/reviews/M05-phase-A.md`;
его commit — `9acf150e6caa07ec2b222d8a0eb1a391d9c77aa0`.
Исторический результат не переименовывается в PASS задним числом.

R1: новый визит `application_declined` с verified
`external_application_id="confirmed-app-1"` без регистрационного события
получал `applications=0 complete`, конверсию `0 complete`,
`without_application=1 complete` и loss evidence по этому визиту.
Verified ID уже подтверждает identity по ТЗ §2.2. Неизвестное время
регистрации не позволяет считать подтверждение к отсечке, но не доказывает
отсутствие заявки или потерю. Требовалось не придумывать timestamp,
а честно обозначить временную неполноту и убрать недоказанную потерю.
Тогда 82 теста, Ruff и strict mypy проходили, но не снимали блокер.

## R1 на новом SHA: закрыт

Проверено собственным inline Python, без импорта авторских тестов:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python - <<'PY'
from datetime import date, datetime, timezone
from skynet_llm.signal import dto
from skynet_llm.signal.metrics import (
    DialogueFacts, ReportInputs, attribute_applications,
)
from skynet_llm.signal.reporting import (
    build_loss_evidence, build_overview, moscow_period,
)
period = moscow_period(date(2026, 11, 28))
as_of = datetime(2026, 11, 28, 18, tzinfo=timezone.utc)
visit = DialogueFacts(
    "1", datetime(2026, 11, 28, 10, tzinfo=timezone.utc),
    dto.ClientType.NEW, dto.Outcome.APPLICATION_DECLINED,
    external_application_id="confirmed-app-1",
)
inputs = ReportInputs(dialogues=(visit,))
result = build_overview(dto.Scope(kind="location", id="1"), period, as_of, inputs)
assert result.sales.new_visits.value == 1
assert result.sales.applications.value == 0
assert result.sales.applications.coverage == dto.Coverage.PARTIAL
assert result.sales.applications.reason_code == "missing_application_registered_at"
assert result.sales.visit_to_application.value is None
assert result.sales.application_to_connection.value is None
assert result.losses.without_application.value == 0
assert result.losses.without_application.coverage == dto.Coverage.PARTIAL
assert build_loss_evidence(period, as_of, inputs).items == []
selection = attribute_applications((visit,), (), as_of)
assert selection.applications == ()
assert selection.missing_registration_ids == {"confirmed-app-1"}
assert selection.temporally_unresolved_visits == {"1"}
assert selection.unattributed == 0
PY
```

Результат — PASS. Число 0 здесь означает только **датированную нижнюю
границу с partial**, не полный ноль подтверждённых identities.
База полной временной конверсии неизвестна; частичные наблюдаемые
числитель/знаменатель не превращаются в итоговую долю.
`metrics.py:418–438` сохраняет недатированные IDs и связанные визиты,
`508–516` снижает охват, `528–534` исключает недоказанную потерю.
`ConfirmedApplication` без реальной даты не создаётся. Политика согласована
с текущими документацией и регрессиями.

## Собственные дополнительные сценарии

Отдельный inline Python создавал синтетические records заново, импортируя
только DTO, metrics и reporting; helpers автора не использовались.
Проверены assertions, не только напечатанные значения.

1. **Время и identity — PASS.** Смесь одного датированного ID, одного
   verified ID без даты и обычного отказа: одна датированная заявка,
   partial, наблюдаемые базы `1/3`, null-конверсия; evidence только обычного
   отказа. Один shared ID двух визитов без даты даёт один unattributed,
   оба визита исключены из потерь. Повторы визитов и событий не удваивают
   результаты; конфликтующие визиты отвергаются.
   Датированный явный origin разрешает shared ID: одна заявка, `1/2`,
   один оставшийся отказ. Без origin неоднозначность остаётся partial.
   Второй кандидат вне календарного периода не создаёт ложный unique origin.
2. **Будущие события — PASS.** Известная регистрация после `asOf`
   не использует timeless fallback: до неё ноль complete и отказ;
   при достижении даты одна заявка и отсутствие потери. Поздняя активация
   появляется только при своей отсечке, сохраняя исходный cohort.
   Будущее событие другого ID не устраняет missing time у verified ID.
3. **Формулы и evidence — PASS.** Заново построены 20 новых визитов,
   3 заявки, 2 активации: `3/20`, `2/3`, 17 отказов.
   Два запроса расторжения и повторные уведомления одного абонента дают
   одно подтверждённое отключение; без событий отключений — ноль.
   Суммы строк равны обеим колонкам; количества evidence совпадают
   с итогами и каждой ячейкой при фильтрации по kind/reason.
   Отключённый billing даёт null отключений и сохраняет 17 отказов.
   Partial/unavailable заявок дают null-конверсии. Нулевая база —
   null; unknown client не становится new и снижает охват.
   Московское начало включено, конец исключён, будущий визит исключён.
4. **Методичка — PASS.** Пять статусов дают `1/3`: partial/missed
   только в знаменателе, unverifiable/not_applicable исключены.
   Met mismatch, duplicate observation и criterion отвергаются.
   Непринятый анализ не участвует. Неизвестные правила дают null.
   Разные версии без полного mapping дают `incompatible_rubrics`/null;
   полный явный mapping даёт `1/3`, неполный снова null.
5. **Фокус — PASS.** Частота важнее связанных отказов; при равной частоте
   учитываются отказы, затем стабильный код. Все шесть перестановок трёх
   визитов сохраняют результат. Повтор finding одного критерия в визите
   не увеличивает частоту. Quote полная и дословная, вывод unverified,
   подмена реплики отвергается. Без recommendation/accepted analysis
   фокус не выдумывается. Absence на complete допускает null-цитату;
   excerpt отвергается.

Первый расширенный inline-прогон завершил группы 1–4 успешно, затем
остановился на ошибке **рецензентского скрипта** `EvidenceBasis.QUOTE`
(такого enum нет). Фокус повторно выполнен с контрактным
`EXPLICIT_STATEMENT`, все assertions прошли. Это не дефект кода продукта.

## Команды и результаты повторной проверки

Из review-worktree, shared venv, без установки зависимостей:

```sh
git status --short
git rev-parse HEAD
git branch --show-current
git diff --stat fae21fea56ab9ec71a7952ef5f689b9435784440 HEAD
git diff 69934a04a0006cd267c5d76b6cb501c6d37ee30d HEAD -- src/skynet_llm/signal/metrics.py tests/test_signal_metrics.py
git diff --check fae21fea56ab9ec71a7952ef5f689b9435784440 HEAD
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m unittest discover -s tests -v
/Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff check --no-cache --config /Users/zunk/Documents/projects/skynet/pyproject.toml src tests
/Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff format --check --no-cache --config /Users/zunk/Documents/projects/skynet/pyproject.toml src tests
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m mypy --strict --cache-dir=/private/var/folders/bg/2by1mjnx5pz42b4f3r9nc4lm0000gn/T/opencode/review-m05-final-mypy src/skynet_llm/signal/metrics.py src/skynet_llm/signal/reporting.py tests/test_signal_metrics.py
```

- Diff whitespace — PASS.
- Python 3.11.16; unittest — **88/88 PASS**, из них 43 M05.
- Ruff check — PASS; format — PASS, 21 Python-файл.
- Strict mypy metrics/reporting/tests — PASS, 3 файла.
- Единственное предупреждение общего unittest:
  существующая Starlette/httpx deprecation.
- Собственная репродукция и дополнительные проверки выше — PASS.

## Непроверенное / phase B

PASS не распространяется на авторизацию scope/сессий/источников/счётчиков/
evidence, snapshot-адаптер M02/M03, полноту и временное версионирование
внешних источников, HTTP и пагинацию сервиса, закрытие рабочего дня,
дневные/недельные сводки, ожидание заданий, идемпотентную и атомарную
публикацию `summary_sources`, хранение, конкуренцию, UI и сквозную приёмку.
Чистые immutable records не доказывают согласованность будущего адаптера.
Не запускались реальные модели/CRM/биллинг и установка в чистом окружении.
Не выполнялись push, слияния или изменения контрактов/кода.

**Итог:** исторический R1 закрыт на `9aab988`; блокирующих замечаний
в проверенной области phase A не обнаружено. Phase B требует отдельного
независимого ревью и сквозной приёмки.
