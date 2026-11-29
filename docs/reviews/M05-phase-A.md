# M05 phase A — независимое ревью

**CHANGES_REQUIRED** на авторский SHA
`69934a04a0006cd267c5d76b6cb501c6d37ee30d`.

- База: `fae21fea56ab9ec71a7952ef5f689b9435784440`.
- Дата: 2026-11-29. Рецензент — независимый агент, не автор.
- Worktree: `/Users/zunk/Documents/projects/skynet/.local/worktrees/review-m05-a`,
  ветка `review/m05-calculations`; исходный HEAD равен авторскому SHA,
  дерево до отчёта чистое.
- Область: только phase A — чистые вычисления `metrics.py`, сборка DTO
  `reporting.py`, новые тесты и `docs/signal/M05-reporting.md`. Это не приёмка
  всего M05.
- Прочитаны AGENTS корня и worktree, ТЗ §§2.2/3.3/5.1, документация и весь
  diff четырёх новых файлов. В сохранённом ТЗ последний пункт §5.1 имеет
  номер 8, а не 10; проверено именно правило расчётов и выбора фокуса.
- MCP graph-first: создан отдельный индекс `skynet-review-m05-a`
  (`index_repository`, full, без persistence), затем `search_graph`,
  `trace_path(build_overview, outbound, depth=2)` и
  `check_index_coverage` четырёх файлов. Coverage: metadata_match,
  no_recorded_issue; исходники дополнительно прочитаны целиком.
- Код не исправлялся. Единственный добавленный файл — этот отчёт.

## Блокер R1 / P1 — подтверждённый ID заявки превращается в полный ноль и потерю

Места:

- `src/skynet_llm/signal/metrics.py:359–365,368–394` — ID из визита
  используется только как кандидат; без отдельного события регистрации
  заявка вообще не рассматривается, `unattributed` остаётся 0.
- `metrics.py:450–467,479–498,562–587` — охват остаётся `complete`,
  выдаются нулевая конверсия и потеря с evidence.
- `docs/signal/M05-reporting.md:100–105` и
  `tests/test_signal_metrics.py:246–253` закрепляют дополнительное условие,
  но это не устраняет противоречие источнику требований.

По ТЗ §2.2 подтверждение заявки — это
`dialogues.external_application_id` **от проверенного входного источника**;
события дополнительно содержат `registeredAt` для временной фильтрации.
§3.3 считает подтверждённые внешние IDs с однозначной связью, а поздняя
подтверждённая заявка убирает визит из «Без заявки».
Сам `DialogueFacts` документирует внешний ID именно как проверенный,
не извлечённый из текста.

Однако один новый визит с таким ID, исходом `application_declined` и
отсутствующим `ApplicationEvent` получает:

```text
applications:        value=0, coverage=complete
visitToApplication:  value=0, coverage=complete, numerator=0, denominator=1
withoutApplication:  value=1, coverage=complete
loss evidence:       dialogueId="1"
```

Это не просто отказ считать `application_created` без подтверждения:
подтверждающий внешний ID уже присутствует. Если без `registeredAt` нельзя
установить принадлежность подтверждения отсечке `asOf`, данных недостаточно;
из этого нельзя делать полный ноль и доказанную потерю. Даже если сочетание
complete-источника и отсутствующего события считается несогласованным входом,
его следует отклонить или явно отметить неполноту, а не принять как полный
отчёт с противоположным бизнес-фактом.

### Маленькая независимая репродукция

Запущена из review-worktree, без импорта тестов автора:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python - <<'PY'
from datetime import date, datetime, timezone
from skynet_llm.signal import dto
from skynet_llm.signal.metrics import DialogueFacts, ReportInputs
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
for name, metric in [
    ("applications", result.sales.applications),
    ("conversion", result.sales.visit_to_application),
    ("without_application", result.losses.without_application),
]:
    print(name, metric.model_dump(mode="json", by_alias=True))
print("lost evidence:", [
    item.dialogue_id
    for item in build_loss_evidence(period, as_of, inputs).items
])
PY
```

**Требуемое исправление:** согласовать обработку проверенного ID без
регистрационного события с ТЗ. Сохранить строгий `asOf`: не придумывать время.
Либо учесть доступное подтверждение по согласованному контракту источника,
либо явно отклонить/понизить охват несогласованных данных и не выдавать такой
визит как достоверно потерянный. Обновить документацию и регрессии именно на
подтверждённый ID без события; исход без внешнего ID по-прежнему ничего
не подтверждает. Повторить проверку на новом SHA.

## Выполненные команды

Все Python-команды — shared
`/Users/zunk/Documents/projects/skynet/.venv/bin/python`, `PYTHONPATH=src`.
Зависимости не устанавливались. Python 3.11.16, Pydantic 2.14.4,
Ruff 0.17.6, mypy 1.20.2.

```sh
git rev-parse HEAD
git status --short
git diff --stat fae21fe 69934a04a0006cd267c5d76b6cb501c6d37ee30d
git diff --check fae21fe 69934a04a0006cd267c5d76b6cb501c6d37ee30d

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m unittest discover -s tests -v
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff check --no-cache --config /Users/zunk/Documents/projects/skynet/pyproject.toml src/skynet_llm/signal/metrics.py src/skynet_llm/signal/reporting.py tests/test_signal_metrics.py
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff format --check --no-cache --config /Users/zunk/Documents/projects/skynet/pyproject.toml src/skynet_llm/signal/metrics.py src/skynet_llm/signal/reporting.py tests/test_signal_metrics.py
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m mypy --strict --cache-dir=/private/var/folders/bg/2by1mjnx5pz42b4f3r9nc4lm0000gn/T/opencode/review-m05-a-mypy src/skynet_llm/signal/metrics.py src/skynet_llm/signal/reporting.py tests/test_signal_metrics.py
```

Результаты:

- diff check — PASS.
- unittest — **82/82 PASS**, включая 37 новых M05. Единственное предупреждение:
  существующая Starlette/httpx deprecation.
- Ruff check/format трёх новых Python-файлов — PASS.
- strict mypy трёх новых Python-файлов — PASS.
- Собственная репродукция выше — **подтверждает R1**, несмотря на зелёные тесты.

## Собственные сценарии, не тесты автора

Отдельный inline Python импортировал только публичные DTO, metrics и reporting;
синтетические визиты/события/находки создавались рецензентом заново.
Четыре группы проверок завершились PASS:

1. **Бизнес-формулы.** 20 новых визитов, 3 заявки, 2 активации → `3/20`,
   `2/3`, 17 отказов; два запроса расторжения не увеличивают отток;
   два уведомления одного абонента дают одно отключение. Суммы колонок
   loss rows равны итогам, количества evidence совпадают с итогами и
   каждой строкой/видом потерь. При отсутствии событий отключений — 0.
   При partial/unavailable заявок и биллинга — правильные null-конверсии,
   observed counts либо null; отсутствие биллинга сохраняет 17 отказов.
   Unknown client не становится new, снижает охват; нулевая база даёт null.
2. **Идентичность/время.** Идентичные визиты дедуплицируются, конфликтующие
   вызывают ValueError. Неоднозначная заявка/fallback исключается с
   unattributed; явный origin исправляет атрибуцию. Дополнительный кандидат
   вне периода не создаёт ложную однозначность. Две заявки одного визита
   дают числитель первой конверсии 1, а не 2; повтор активации не увеличивает
   подключения. Поздняя регистрация убирает отказ только при позднем asOf,
   поздняя активация сохраняет cohort. Проверены включённое начало,
   исключённый конец и визит после asOf; ранние/будущие/чужие события.
3. **Методичка.** met/partial/missed дают `1/3`, unverifiable/not_applicable
   исключены. Met mismatch, повтор observation/criterion дают ValueError.
   Непринятый анализ исключается, неизвестные правила дают null.
   Разные версии без mapping и с неполным mapping дают null; полный явный
   mapping позволяет получить ожидаемое `2/4`.
4. **Фокус/доказательства.** Частота приоритетнее связанных отказов;
   при равенстве — число отказов, затем стабильный код. Перестановка визитов
   не меняет выбранный фокус. Повтор находки не увеличивает частоту.
   Действие только из recommendation; без него и при непринятом анализе
   фокуса нет. Цитата полная/дословная, вывод unverified; подмена текста
   отвергается. Absence допустимо на complete с null-цитатой, excerpt
   отвергается.

## Непроверенное и границы

Не принимаются этим отчётом: авторизация scope/сессий/источников/evidence,
построение согласованного снимка из M02/M03, полнота и временная версия
внешних источников, HTTP, пагинация сервиса, closed-day lifecycle,
дневные/недельные сводки, ожидание заданий, атомарная публикация
`summary_sources`, хранение/конкуренция, UI и сквозная интеграция.
Frozen records и чистые расчёты не являются доказательством готового
snapshot-адаптера. Реальные модели/CRM/биллинг и установка в чистом окружении
не запускались.

Зелёный полный unittest не снимает R1 и не означает готовность M05 целиком.
Push, слияния, изменение контрактов/кода и работа над следующей фазой
не выполнялись.
