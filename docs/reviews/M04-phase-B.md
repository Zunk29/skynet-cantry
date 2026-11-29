# M04 Phase B — независимый review

**CHANGES_REQUIRED**

- Проверенный author HEAD: `3430a4d1226a8e4066db216243fdd3924086c6b6`.
- Ветка review: `review/m04-import-jobs`, отдельный worktree `review-m04-b`.
- Проверены `src/skynet_llm/signal/imports.py`,
  `tests/test_signal_imports.py`, документация Phase B и интеграционные
  инварианты с foundation `d28c6de` и Phase A `264fe93`.
- Рецензент не автор реализации. Код не исправлялся; единственное изменение
  в repository — этот отчёт. Push не выполнялся.
- Основание: `AGENTS.md`, ТЗ редакции 2, особенно §3.2, §5.1–5.2,
  `docs/signal/M04-import-analysis.md`.

## R1 — HIGH / блокирует интеграцию: принятый визит на момент закрытия недоступен

При поддерживаемых фиксированных демочасах допустима последовательность:

1. `create(..., source_occurred_at=clock.now())` принимает сегмент.
2. `WorkSessionService.close(...)` без продвижения часов успешно закрывает сессию.
3. `process(job.id)` выбрасывает `AppError(409)`; job становится `failed`,
   `analysis_write_conflict`, `retryable=False`, `dialogues=[]`.
4. Исходный текст и реплики не записаны в repository, attrs и анализ отсутствуют.
   Идентичный replay возвращает тот же необрабатываемый job, а новый upload
   закрытая сессия больше не принимает. Внутренний parsed segment остаётся в
   job store, но публичный результат не даёт открыть исходный диалог.

Причина:

- `imports.py:326–335` допускает `occurred_at == accepted_at`.
- Приём резервирует только ID, не DialogueRecord (`imports.py:375–398`).
- `work.py:153–159` устанавливает `ended_at = clock.now()`.
- При отложенной записи `storage.py:381–383` корректно требует
  `occurred_at < ended_at`.
- Обе попытки `_persist` — с отчётом и fallback без отчёта —
  отвергаются (`imports.py:620–627`); исключение fallback выходит из `process`.
  Статус сегмента фиксируется как неретрайный отказ.

Это обнаруженный на стыке с foundation дефект нового сценария импорта, а не
основание переоценивать foundation целиком. Нарушены сохранение принятого
источника и заявленное завершение принятых до закрытия заданий
(ТЗ §5.1.4, §5.2; документация Phase B, строки 479–482, 510–513).
Авторский тест закрытия использует визиты строго раньше времени закрытия и
этот случай не обнаруживает.

### Минимальное воспроизведение на author SHA

Из корня worktree:

```sh
PYTHONPATH=src:tests /Users/zunk/Documents/projects/skynet/.venv/bin/python - <<'PY'
from test_signal_imports import SignalImportTests, UNKNOWN, DEMO_NOW

c = SignalImportTests()
c.setUp()
s = c.service()
try:
    job = s.create(c.account, "101", "now.txt", UNKNOWN.encode(), "now", DEMO_NOW)
    c.work.close(c.account, "101")
    try:
        s.process(job.id)
    except Exception as error:
        print(type(error).__name__, str(error))
    print(s.get(c.account, job.id).model_dump(mode="json"))
    print("attributes:", len(s.attributes()))
finally:
    c.doCleanups()
PY
```

Наблюдение: `AppError Конфликт состояния`, затем
`status=failed`, `(detected, completed, failed)=(1,0,1)`,
`dialogues=[]`, ошибка `analysis_write_conflict`, `retryable=False`,
`attributes: 0`.

Нужно согласовать границу приёма/закрытия с полуоткрытым интервалом foundation,
не оставляя уже принятый материал недоступным. Не следует просто ослаблять
проверку интервала при записи. Нужен регрессионный тест с одинаковым instant
приёма и закрытия, а также проверка отсутствия необработанного исключения
fallback writer. Проверить отдельно queued и уже выполняющийся анализ.
После исправления требуется повторный review нового author SHA.

## Команды и результаты

Все команды выполнялись в review-worktree с общим `.venv`, локальным `src`,
без реального LLM/транскрибатора:

```sh
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m unittest discover -s tests -v
/Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff check src tests scripts/make_signal_demo.py
/Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff format --check src tests scripts/make_signal_demo.py
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m mypy --follow-imports=silent src/skynet_llm/signal/imports.py tests/test_signal_imports.py
```

- Unittest: **150 PASS**, 17.203 s.
- Ruff check: **PASS**; format: **38 файлов без изменений**.
- Mypy: **PASS**, 2 файла.
- Есть предупреждение зависимости Starlette/httpx; тесты не падают.
- `git rev-parse HEAD` перед оформлением отчёта подтвердил полный author SHA.

Graph-first: создан собственный индекс `skynet-review-m04-b`, mode `fast`;
использованы `search_graph`, `trace_path` от `ImportService._persist`,
`get_code_snippet` для aggregate writer, затем чтение исходников.
`check_index_coverage` для imports/test/analysis/storage/catalog/work:
6/6 `no_recorded_issue`, `metadata_match`; это best-effort, не доказательство
полноты анализа.

## Собственные сценарии

Отдельный reviewer script, вне Git:

`/private/var/folders/bg/2by1mjnx5pz42b4f3r9nc4lm0000gn/T/opencode/m04_b_review_repros.py`

SHA-256: `cd7f17da89eb112c0c0a5e01c6c799c8ee2a629786afcfccae1931cadc8edef3`.
Скрипт использует авторские fixture builders, но собственные сценарии/assertions,
а не вызовы авторских test methods.

```sh
PYTHONPATH=src:tests /Users/zunk/Documents/projects/skynet/.venv/bin/python /private/var/folders/bg/2by1mjnx5pz42b4f3r9nc4lm0000gn/T/opencode/m04_b_review_repros.py
```

Результат: **10 PASS + 1 воспроизведённый дефект R1**, 3.967 s.
R1 отмечен в скрипте `expectedFailure`, поэтому итоговая строка unittest
`OK (expected failures=1)` **не означает PASS review**.

| Сценарий | Независимое наблюдение |
|---|---|
| 8 concurrent create с Barrier, один ключ; конкурентный process; другая доставка источника | Один job для одного ключа, ровно два новых визита; один вызов анализа на каждый; другой ключ переиспользует IDs/анализы |
| Changed bytes, filename, session, sourceOccurredAt | 409 без второго job |
| Тот же source_message в другой сессии или с изменённым clientType | 409, исходные диалоги не перемещены |
| Роль, scope, чужой ключ/get/retry, inactive manager | 403 для роли/нового импорта неактивному; 404 для чужой области без раскрытия ключа |
| Replay после close/finalise; новый upload | Старый job возвращён; новый отклонён 409 |
| Accepted before close, визиты строго раньше close instant | Завершение после close/finalise успешно |
| Accepted at close instant | **R1**, отложенная запись исходника невозможна |
| Начало сессии, до начала, Moscow midnight, будущее +1 μs, отсутствующее время | Начало включено; остальные непригодные сегменты изолированы |
| Частичная ошибка и retry | Успешный сегмент не повторён; технически неготовый вызван второй раз; parse/time errors не повторяются |
| Адаптер вернул `None` вместо валидного отчёта | Анализа нет, исходник сохранён, `invalid_analysis`, неретрайный отказ |
| Неизвестный текст, valid needs_review | Транспорт `completed`, analysis `needs_review`; обычный retry ничего не делает |
| Явное уточнение needs_review → submitted | Тот же analysis ID, `completed`; DialogueRecord и `undetermined` неизменны, повтор completed не вызывает адаптер |
| Полные quotes, transcript, snapshot, metadata, met count | Точные ID/роль/полный текст текущего визита; совпадение JSON-снимка и версий; external IDs отсутствуют |
| Snapshot deepcopy | Мутация parsed reply в копии store и вложенного report в repository snapshot не затрагивает сохранённые данные |
| Cutoff и конечное ожидание | Равный instant включён, поздний job исключён; 20 ms timeout конечен; NaN/inf/отрицательное ожидание отклонены |
| Публикация во время refinement | Поздний отчёт не заменяет опубликованный; analyses/findings/summary_sources/content неизменны |
| Provider timeout и поздний return | Анализ не появляется после завершения Future; исходник доступен |

### Бизнес-исход и отчёт при уточнении

Независимо подтверждено: исходный `null/undetermined` не переписывается при
уточнении до `submitted`; полный новый отчёт повторно проходит
`TxtAnalysis.from_payload`, сохраняет тот же transcript/visit/session.
Противоречия структуры отчёта не обнаружено. Маршрут анализа и сохранённый
бизнес-исход — разные данные; `submitted` не становится подтверждением CRM.
Это соответствует уточнению задания и явно описанному ограничению Phase B.

## Ограничения и непроверенное

- Полная повторная приёмка Phase A и foundation не выполнялась; проверены
  используемые интеграционные инварианты и общий regression suite.
- Не проверены HTTP 202/multipart/background lifecycle, cookies и HTTP mapping
  прав именно import routes. Вызовы Python policy/service не заменяют HTTP review.
- Не проверены runtime M05 orchestration, формулы и фактическая сборка дневных/
  недельных сводок. Проверена только защита repository publication/source refs
  и внутренние cutoff/wait API импорта.
- Не запускалось полное приложение M08, frontend/browser, реальный внешний
  transcriber/LLM, SQL/БД, restart recovery и сквозная приёмка.
- Проверка конечного ожидания Python Future не доказывает остановку зависшего
  внешнего I/O/thread; нужны собственные provider timeouts.

**Итог:** интеграция Phase B на указанном author SHA заблокирована R1.
Готовность всего приложения или M04 вместе с HTTP не заявляется.
