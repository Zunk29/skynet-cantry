# M04 Phase A: повторная независимая проверка

**Текущий вердикт: PASS — только адаптеры Phase A.**
R1/R2 закрыты на author SHA `264fe931641e5caf1c89f9fbd6a7ba2e06d6a135`.
Полный M04, хранилище, job service, HTTP и авторизация не принимались.

## Объект и история

- Дата: 2026-11-29; рецензент: независимый review-агент, не автор кода.
- Author SHA: `264fe931641e5caf1c89f9fbd6a7ba2e06d6a135`.
- Base Phase A: `af6db584b60ad443001397c668eb3d14e332aaeb`.
- Ветка: `review/m04-adapters-final`.
- Worktree: `/Users/zunk/Documents/projects/skynet/.local/worktrees/review-m04-a-final`.
- Прочитан актуальный `AGENTS.md`, предыдущий отчёт и полный correction diff
  относительно `981a82c1b25dafc4c1478d64bfdc0c5da1f0a98b`.
  Повторно использованы ТЗ §5.1 и документ `docs/signal/M04-import-analysis.md`,
  включая раздел исправлений R1/R2.
- Scope прежний: `analysis.py`, `import_sources.py`, `demo_audio.py`,
  `scripts/make_signal_demo.py`, два новых тестовых файла и документация Phase A.
- Начальное дерево чистое; после проверок HEAD оставался author SHA.
  Код не менялся, shared editable не переустанавливался.
  Единственное изменение рецензента — этот отчёт; push не выполнялся.

**Исторический вердикт: CHANGES_REQUIRED** для
`981a82c1b25dafc4c1478d64bfdc0c5da1f0a98b`:

- R1/P2: escaped lone surrogate в sourceId/segmentKey давал необработанный
  UnicodeEncodeError; плохой ключ срывал весь multi-импорт.
- R2/P2: malformed report давал KeyError/AttributeError вместо
  документированного ValueError.
- Тогда 76 тестов, Ruff и mypy проходили; дефекты обнаружены дополнительными
  assertions рецензента.
- Полный исторический отчёт:
  `/Users/zunk/Documents/projects/skynet/.local/worktrees/review-m04-a/docs/reviews/M04-phase-A.md`,
  commit `bbb3b14be4b1b1e4585bd1b39eb18ad87eb8d676`.

## Закрытие замечаний

### R1 — CLOSED

Добавлена проверка пригодности identity для UTF-8 до хеширования.
Для допустимого ввода формула source_message_id не меняется.

Независимым assert-based скриптом повторён точный прежний repro и расширения:

- High/low/repeated lone surrogates и комбинация valid pair + lone surrogate
  в segmentKey, все 24 перестановки трёх сегментов good/bad/good:
  возвращаются оба good, одна ошибка boundary_required; её segmentKey — null.
- Ошибка сериализуется с ensure_ascii=False и кодируется в UTF-8.
  Нет позднего падения при выдаче error DTO.
- Непригодный root sourceId в single/container форме:
  безопасный ImportSourceError 422 / invalid_json, без эха исходного ID.
- Публичный source_message_id безопасно отвергает непригодные аргументы.
- Escaped surrogate в transcript/replies становится invalid_replies
  одного сегмента, соседний good сохраняется.
- Кириллица и emoji, включая JSON surrogate pair корректного символа,
  принимаются. Их identity независимо вычислена по прежней формуле
  SHA-256 канонического массива и совпала.

Регрессионные unit-тесты присутствуют и проходят.

### R2 — CLOSED

Публичная граница теперь принимает object и до core требует объектные
report/result и допустимый source_coverage. Полная проверка
TxtAnalysis.from_payload сохранена, blanket catch исключений не добавлен.

Независимо проверено:

- Точные прежние repro `{}`, `{"result": null}`,
  `{"result": [], "source_coverage": "unknown"}` теперь дают ValueError.
- None/list/scalar корневого отчёта тоже дают ValueError.
- 36 удалений полей верхнего уровня/card/transcript/snapshot/routing/review:
  некорректные варианты дают ValueError; optional audit по неизменённому
  core остаётся допустимым.
- После отрицательных проверок исходный валидный report всё ещё проходит.
- Чужие evidence ID, forged display, пустой model metadata, несовпадающий
  coverage продолжают отвергаться контекстной проверкой.
- Непригодные данные не превращаются в выдуманный accepted/needs_review report.

Регрессионные unit-тесты malformed root/result/nested shapes проходят.
Новых блокирующих замечаний в повторно проверенном scope не найдено.

## MCP graph-first

Обновлён отдельный индекс `skynet-review-m04-a-final` для review-worktree
через index_repository(mode=full): 1370 nodes / 3346 edges;
skipped/not_indexed/parse_partial/unusable files — 0.

До чтения correction diff выполнены search_graph для import_sources/analysis,
get_code_snippet для `_utf8_identifier`, `source_message_id`,
`validate_analysis_projection`.
check_index_coverage всех шести Python-файлов:
no_recorded_issue / metadata_match / generation matches,
generation `2026-11-29T02:27:52Z`.
Это best-effort coverage, не доказательство абсолютной полноты;
diff и исходники также проверены непосредственно.

## Команды и результаты на author SHA

Все команды — в review-worktree, shared Python, без установки editable:

```sh
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m unittest discover -s tests -v
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff check src tests scripts/make_signal_demo.py
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff format --check src tests scripts/make_signal_demo.py
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m mypy --follow-imports=silent src/skynet_llm/signal/analysis.py src/skynet_llm/signal/import_sources.py src/skynet_llm/signal/demo_audio.py scripts/make_signal_demo.py tests/test_signal_analysis.py tests/test_signal_import_sources.py
git diff --check af6db584b60ad443001397c668eb3d14e332aaeb..264fe931641e5caf1c89f9fbd6a7ba2e06d6a135
git diff --exit-code af6db584b60ad443001397c668eb3d14e332aaeb..264fe931641e5caf1c89f9fbd6a7ba2e06d6a135 -- contracts src/skynet_llm/signal/dto.py src/skynet_llm/contracts.py src/skynet_llm/presentation.py src/skynet_llm/resources/prompts
```

- Unit: **82/82 PASS**, 45 baseline + 37 M04.
- Ruff check: **PASS**; format: **PASS**, 24 файла уже отформатированы.
- mypy: **PASS**, шесть Python-файлов Phase A.
- Diff whitespace: **PASS**.
- Контракты/OpenAPI, DTO, core-модели, presentation и промпты:
  **без изменений относительно base**.
- Исходное неблокирующее предупреждение Starlette/httpx TestClient.

Собственные скрипты выполнялись через `PYTHONPATH=src <shared-python> -`,
без изменения кода; все assertions прошли:

- Фактические TXT/JSON/BOM, raw CRLF и полные тексты с `|`, ID/roles/timing;
  ровно max_bytes допустимо, превышение отвергается до разбора.
- Невалидные UTF-8/binary, multi без границы/времени, naive timestamp,
  неверная category/outcome matrix дают безопасные ошибки;
  хорошие сегменты не теряются. Client type не выводится из цвета.
- WAV extent/truncation/extra bytes; точный teaching SHA и один изменённый
  PCM-байт; произвольный WAV/MP3 с/без ID3 без провайдера не получает transcript.
- Восемь canonical teaching replays проходят полный TxtAnalysis,
  snapshot и met count согласованы, quotes совпадают с полными текущими
  репликами по ID/text/role.
- Одно изменение пунктуации исключает replay и даёт валидный needs_review
  без routing/review/grade/findings.
- Missed без evidence подавляется при complete/excerpt/unknown до
  unverifiable, manager_error не создаётся.
- Скрипт демоматериалов дважды запущен во внешнем temp:
  WAV/TXT/JSON детерминированы, mapping реплик совпадает,
  multi JSON имеет два визита с явными временами.

### Экспорт схемы — unchanged

Отдельный скрипт получил base `src` через git archive во внешний temp.
Для base и текущих исходников изолированные subprocess shared Python
(`python -I`) вызвали `skynet_llm.cli.main(["--schema"])`,
с явно выбранным source path. Проверены и JSON-равенство, и байтовое равенство
вывода: **PASS**.

SHA-256 обоих экспортов:
`51a8d5429c2582be18bf135beb5e8a601895b5c454b6993d8b22dc21e7bcdd96`.

## Не проверено / вне scope

- **Полный M04 не принят.** Repository atomic write, import job service,
  idempotency/retries/concurrency, HTTP/auth/domain permissions,
  session interval/closed-session checks, единственный принятый анализ
  в хранилище и интеграция M02/M03 не принимались.
- Не запускались реальная транскрибация, live LLM, frontend/browser E2E,
  полный CI и чистая установка. MP3 magic/header не является полным декодером.
  Синтетический WAV — exact lookup, не речь.
- Матрица версий зависимостей и полная семантическая точность client_problem
  regex не проверены; reported не считается подтверждённым событием CRM.
- Вложенные mutable объекты frozen dataclass не считаются immutable snapshot
  будущего repository; сохранность при конкурентной записи здесь не принималась.
- Полный M04 требует отдельной независимой интеграционной приёмки
  на итоговом HEAD. Настоящий PASS ограничен описанной Phase A.
