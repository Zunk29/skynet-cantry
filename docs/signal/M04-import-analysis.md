# M04 · Phase A: источники и проверенный анализ

Авторская часть от `af6db584b60ad443001397c668eb3d14e332aaeb`,
ветка `feature/m04-import-analysis`, отдельный worktree `m04`.
Основание: ТЗ редакции 2, §2.1–2.2, §3.3, §5.1.

**Это не законченный M04:** нет записи в repository, import job service, HTTP,
авторизации, проверки интервала рабочей сессии, межсессионного конфликта,
атомарности и повторной доставки заданий. Эти части присоединяются в Phase B
после принятия публичных интерфейсов M02/M03. Независимая проверка M04 целиком
предусмотрена после интеграции; авторские тесты не заменяют reviewer PASS.

## Область изменений

- `src/skynet_llm/signal/analysis.py`
- `src/skynet_llm/signal/import_sources.py`
- `src/skynet_llm/signal/demo_audio.py`
- `tests/test_signal_analysis.py`
- `tests/test_signal_import_sources.py`
- `scripts/make_signal_demo.py`
- этот документ

DTO M01 только используются. Core, активные промпты, frontend, зависимости,
схема OpenAPI и приложение не изменяются. Исследование выполнено graph-first
через MCP `codebase-memory`, сначала по `skynet`, затем по обновлённому индексу
worktree `skynet-m04`; исходники прочитаны для проверки текущего контракта.

## Публичный Python API для Phase B

### `signal.import_sources`

```python
parse_upload(
    filename: str,
    data: bytes,
    source_occurred_at: datetime | str | None = None,
    transcriber: TranscriptionAdapter | None = None,
    *,
    max_bytes: int = 8 * 1024 * 1024,
    max_segments: int = 100,
) -> ParsedInput
```

`ParsedInput` — frozen dataclass:
`fingerprint` (SHA-256 исходных байт), `media_format`, `source_id`,
`detected_segments`, `segments: list[ParsedSegment]`,
`errors: list[ImportSegmentError]`, `transcription: TranscriptionResult | None`.
Ошибки отдельных сегментов не удаляют хорошие сегменты. Фатально непригодный
контейнер вызывает `ImportSourceError(status, code, message)` с безопасным
сообщением без текста входа или исключения провайдера. HTTP mapping — Phase B.

`ParsedSegment` — frozen dataclass:
`source_id`, `segment_key`, `source_message_id`, `occurred_at` (UTC),
`transcript` (исходный текст для TXT/JSON transcript; core TXT для JSON replies),
`normalized_transcript: core.Transcript`, `client_type`, `category`, `outcome`,
`source_coverage`. Свойство `replies` возвращает core-реплики с исходными ID.
Списки/Pydantic-объекты внутри frozen dataclass не являются глубоко immutable:
хранилищу следует сохранять собственный снимок, а не менять их после принятия.

```python
class TranscriptionAdapter(Protocol):
    def transcribe(
        self, data: bytes, *, media_format: Literal["wav", "mp3"]
    ) -> TranscriptionResult: ...
```

`TranscriptionResult`: `transcript: core.Transcript`, `source_coverage`
(по умолчанию `unknown`), `model_id`, `synthetic` (по умолчанию `False`).
`canonical_transcript`, `transcript_to_txt`, `source_message_id`,
`aware_utc`, `validate_classification` доступны для совместного использования.

### `signal.analysis`

```python
class AnalysisAdapter(Protocol):
    def analyze(
        self, segment: ParsedSegment, *,
        visit_id: str, shift_id: str, checklist_version: str | None = None,
    ) -> ValidatedAnalysisProjection: ...
```

- `TeachingAnalysisAdapter()` — только восемь полных bundled `load_examples()`.
- `LocalAnalysisAdapter(transport: ModelTransport, *, config_path=DEFAULT_CONFIG)`
  — явно инжектированный transport; `None` запрещён. Временный TXT передаётся
  существующему `analyze_txt` вместе с версией, coverage, visit/shift ID.
  Временный каталог удаляется после вызова. Скрытого выбора CLI/LLM нет.
- `validate_analysis_projection(payload, segment, *, visit_id, shift_id,
  expected_snapshot=None, expected_model_id=None, expected_prompt_version=None,
  demo=False)` — общая граница приёма отчёта. Адаптер реального анализа передаёт
  ожидаемые снимок и версии. Структурные ошибки выбрасывают `ValueError`:
  Phase B не должна создавать запись анализа без валидного отчёта.

`ValidatedAnalysisProjection` содержит:

| Поле | Смысл |
|---|---|
| `full_report: TxtAnalysis` | Полный отчёт, проверенный именно `TxtAnalysis.from_payload` |
| `report` | Свойство: JSON-совместимый полный словарь для сохранения |
| `metadata: AnalysisMetadata` | `model_id`, `prompt_version`, `rubric_version`, `source_coverage`, `demo` |
| `guideline_snapshot: ChecklistConfig` | Полный снимок, равный `full_report.result.checklist_config` |
| `checklist_completed_count` | Ровно количество `met` в проверенном display |
| `status: StoredAnalysisStatus` | `reviewed` / `awaiting_crm_verification` → `completed`; `needs_review` → `needs_review` |
| `checklist: dto.Checklist` | Проекция для review с полными дословными репликами |
| `findings: list[dto.Finding]` | Только находки из проверенного display/review |
| `category`, `outcome` | Проверенная матрица M01, либо осторожная нормализация маршрута |
| `client_feedback` | Всегда `None`: core не предоставляет явный объект обратной связи |

## Формат загрузки

### TXT

Один визит, UTF-8 с допустимым BOM. Поддерживаются оба существующих core-входа:
`Менеджер: ...` / `Клиент: ...` и `R001 | МЕНЕДЖЕР | ...`.
Второй формат допускает `@start_ms-end_ms | текст`, а внутри речи — `|`.
Обычный TXT требует явный `source_occurred_at`, иначе остаётся segment error.
Роли и переносы проверяет core. В обычном TXT `source_id` равен SHA-256 байт,
`segment_key = single`. Имена файлов в идентичность не входят.

Multi-TXT не поддерживается: нужны JSON и явные ключи/время. Повторение core ID
или явный маркер `---...` / `# Визит...` даёт `boundary_required`. По смыслу
соседних фраз адаптер не угадывает начало нового визита: TXT по договорённости
представляет один визит.

### JSON

Контейнер нескольких визитов:

```json
{
  "sourceId": "teaching-source-v1",
  "visits": [
    {
      "segmentKey": "first",
      "occurredAt": "2026-11-29T09:30:00Z",
      "transcript": "R001 | МЕНЕДЖЕР | Здравствуйте.\nR002 | ПОСЕТИТЕЛЬ | Вопрос.\n",
      "clientType": "unknown",
      "sourceCoverage": "unknown"
    },
    {
      "segmentKey": "second",
      "occurredAt": "2026-11-29T12:40:00+03:00",
      "replies": [
        {"id": "R701", "role": "visitor", "text": "Вопрос.", "start_ms": 0, "end_ms": 500},
        {"id": "R702", "role": "manager", "text": "Ответ."}
      ],
      "category": "gray",
      "outcome": "other"
    }
  ]
}
```

Single-форма: `{"sourceId":"...", "segmentKey":"...", "occurredAt":"...",
"transcript":"..."}` либо `replies` вместо `transcript`. В single-форме ключ
можно опустить (`single`); в multi он обязателен и уникален. Ровно одно из
`transcript` / `replies`; не оба и не ни одного. `replies` использует фактическую
core-схему: ID `R[0-9]{3,}`, роли `manager|visitor|unknown`, непустой `text`,
пара `start_ms`/`end_ms` либо ни одного; числа не преобразуются из строк.
JSON не генерирует отсутствующие ID. Многострочная реплика отвергается,
чтобы преобразование в core TXT не меняло границы/смысл.

Неизвестные поля запрещены, в частности ручной источник не принимает внешние
ID заявки/абонента. Подтверждающие коммерческие события — отдельный источник.
`clientType` берётся только из явного атрибута (`new|existing|unknown`), иначе
`unknown`, никогда не выводится из цвета/слов/заявки.

Допустимы только категории и исходы M01:
`green/application_created`, `gray/other`,
`red/application_declined|contract_termination`;
`undetermined` допустим также с пустой категорией.
Числовые enum, `thinking`, `no_coverage` и прочие значения дают segment error.
Если категория и исход не заданы, согласованный анализ нормализуется так:
`submitted` → green/application_created; `not_submitted/declined` →
red/application_declined; прочие определённые `not_submitted` → gray/other;
неопределённый маршрут/needs_review → null/undetermined.
Это **исход разговора**, не подтверждение CRM.

Время должно содержать timezone; преобразуется в UTC. Для единственного визита
допустим fallback `source_occurred_at`; для multi он не применяется вообще.
`occurredAt: null` означает отсутствие собственного времени single-визита;
пустая/неправильная строка не подменяется fallback. Отсутствующие время,
граница и неправильная классификация остаются отдельными segment errors.
Проверка принадлежности `[session.started_at, session.ended_at)` — Phase B.

Идентичность:
`signal-manual-v1:` + SHA-256 канонического JSON массива
`["signal-manual-v1", sourceId, segmentKey]`. Время, имя загрузки, порядок
сегментов и workSessionId в неё не входят. Таким образом, повтор одинакового
визита можно узнать и запретить его перенос в другую сессию в Phase B.
Для JSON требуется устойчивый явно переданный `sourceId`; его нельзя менять
при повторной доставке. Fingerprint исходных байт хранится отдельно.

## Фактический формат и аудио

Проверяется размер до декодирования. Формат определяется содержимым:
JSON по структуре/началу, WAV по RIFF/WAVE и длинам чанков/PCM, MP3 по MPEG
frame header (с возможным ID3). Расширение не делает случайные байты аудио;
WAV может быть распознан и без расширения. Проверка MP3 — **magic/header, не
полный декодер**; декодирование произвольного MP3 принадлежит провайдеру.
Превышение размера/числа сегментов — 413, неподдерживаемая бинарная форма —
415, невалидный UTF-8 TXT/JSON или JSON-контейнер — 422.

`make_demo_wav()` возвращает детерминированный синтетический сигнал (квадратная
волна, не речь). `TeachingTranscriptionAdapter` сравнивает **точный SHA-256**
и только для него выдаёт 100 реплик `long_dialog_100` с metadata
`signal-synthetic-audio-lookup-v1`, `synthetic=True`.
Распознавание речи не изображается. WAV с изменённым даже одним PCM-байтом
или иной WAV/MP3 без инжектированного transcriber возвращает
422 `transcription_provider_unavailable`. Ошибка настроенного провайдера
маскируется безопасным `transcription_failed`.

```sh
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python scripts/make_signal_demo.py
```

По умолчанию генерируются `.local/signal-demo/demo.wav`, `demo.txt`,
`two-visits.json`. Для первых двух отдельно передать
`sourceOccurredAt=2026-11-29T09:30:00Z`.
В JSON есть устойчивый sourceId, ключи first/second и времена
`2026-11-29T09:30:00Z` / `2026-11-29T09:40:00Z`.
Первый текст — `long_dialog_100`, второй — `confirmed`. Имя `confirmed`
означает учебный технический кейс, **не** факт регистрации заявки.

## Учебный анализ и данные M02

Сопоставляется весь `Transcript`, включая порядок, ID, роль, текст и пару
таймингов. Нормализуются только правила core (краевые пробелы, BOM TXT,
явные null таймингов); слова, знаки и тайминги не удаляются.
Substring/prefix/поиск «похожего» кейса запрещены.

Для совпадения возвращается валидный полный отчёт с актуальными visit/shift ID,
новым transcript hash и отдельными model/prompt metadata:
`signal-teaching-analysis-v1` / `signal-teaching-replay-v1`.
Оригинальные model/prompt/transcript ID остаются в явном teaching audit,
а не выдаются за новую inference. Coverage соответствует текущему сегменту,
display/facts пересчитываются и проходят `from_payload`.
Default coverage учебного текста — coverage **его** bundled fixture;
неизвестного текста — `unknown`. Явный `sourceCoverage` сохраняется.

Неизвестный нормализованный текст или несовпадающая запрошенная рубрика:
полный валидный `needs_review`, routing/review `None`, полный transcript,
действующий/запрошенный снимок, model `signal-demo-unmatched-v1`,
явный `inference_performed: false`, пустые findings/checklist display.
Без явно настроенного реального адаптера произвольному тексту оценка не
придумывается. Невалидный вход или отчёт не превращается в оценку сотрудника.

Для автора M02: `load_examples()` → элемент `id == "long_dialog_100"` →
`payload.result.transcript` содержит полный канонический текст из 100 реплик.
Его можно передать как `replies` single JSON с явным временем/sourceId, затем
`TeachingAnalysisAdapter().analyze(segment, visit_id=..., shift_id=...)`.
Его проверенный маршрут — **considering**, default классификация **gray/other**.
Если учебный источник явно задаёт red/application_declined, это отдельная
валидная source-классификация, а не изменение маршрута core; адаптер сохраняет
её без выдумывания внешних ID и клиентского типа.

## Находки и ограничения доказательств

`TxtAnalysis.from_payload` перепроверяет контекстные ссылки, полный checklist
snapshot, обязательный набор ID и согласованность display/facts/flow.
Дополнительно сверяются текущие visit/shift, **все реплики** и coverage,
ожидаемые версии/снимок. Числитель считается только из проверенного display.

- `manager_error`: только отображаемые `partial`/`missed` с положительными
  evidence, guideline item из snapshot. Quote — вся текущая реплика с точной
  ролью. Verification `unverified` — это вывод анализа.
- `missed`, подавленный проекцией до `unverifiable`, не становится ошибкой.
  В M01 принят консервативный core: даже в complete записи отсутствие evidence
  превращается в `unverifiable`. DTO позволяет absence с пустыми цитатами,
  но этот адаптер **не обходит** suppression и не создаёт такое замечание.
- Общая review recommendation не копируется во все критерии.
  У findings `recommendation=None`: core не даёт надёжной связи рекомендации
  с конкретным критерием.
- `client_problem` отдельно создаётся из проверенных barriers с visitor
  evidence только при наличии признака проблемы в описании или цитате;
  нейтральный вопрос/сравнение не создаёт проблему. Используется консервативный
  набор русскоязычных признаков неисправности/возражения/трудности, не отдельный
  LLM: при прямом признаке в visitor quote — `reported`, при признаке только
  в описании barrier — `unverified`. Это не полная семантическая проверка.
  Дополнительно needs по связи/Wi-Fi/оборудованию используются только когда
  и need, и visitor quote содержат признак проблемы. Нейтральная
  потребность/бюджет/техника сами по себе не проблема. Needs без прямого
  сообщения посетителя консервативно пропускаются, а не помечаются reported.
  `reported` не означает подтверждение внешнего события.
- `needs_review` не выдаёт manager/client findings.
- Из неполного источника не следует замечание за отсутствующее действие;
  проверенная положительная evidence для `partial` сохраняется.

## Авторские проверки

Среда: общий `.venv`, Python 3.11; команды из worktree, обязательно `PYTHONPATH=src`.
Новых зависимостей и live LLM-вызовов нет.

```sh
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m unittest discover -s tests -v
/Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff check src tests scripts/make_signal_demo.py
/Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff format --check src tests scripts/make_signal_demo.py
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m mypy --follow-imports=silent src/skynet_llm/signal/analysis.py src/skynet_llm/signal/import_sources.py src/skynet_llm/signal/demo_audio.py scripts/make_signal_demo.py tests/test_signal_analysis.py tests/test_signal_import_sources.py
```

На авторском прогоне: **76 tests PASS** (45 неизменённых baseline + 31 новых),
Ruff и mypy новых шести Python-файлов — PASS. Проверены восемь exact fixtures,
unknown/no hallucination, ID/role/text/timing mismatch, ссылки другого визита,
неполные quotes/невалидная проекция, suppression, счетчик met, версии/snapshot,
матрица/числовые enum, частичные multi-результаты, timezone/single/multi fallback,
фактический формат/размер, синтетический WAV/exact SHA, отсутствие провайдера,
инжекция/ошибка transcriber, временный TXT/core fake transport, воспроизводимость
скрипта. Есть исходное предупреждение Starlette/httpx из baseline.

Не проверялись реальная транскрибация/реальный LLM, HTTP, права, атомарная запись,
параллельный импорт, job retries, закрытые сессии, сводки и CRM. Эти сценарии
не входят в Phase A и должны пройти отдельную интеграционную приёмку.

## Исправления после первого независимого review

Отчёт review: `docs/reviews/M04-phase-A.md` в review-worktree,
commit `bbb3b14be4b1b1e4585bd1b39eb18ad87eb8d676`;
вердикт для исходного author SHA `981a82c` — **CHANGES_REQUIRED**.
Следующие изменения требуют повторной независимой проверки нового HEAD:

- **R1:** `sourceId` и `segmentKey` явно проверяются на кодируемость в UTF-8
  до хеширования. Непригодный root ID → безопасный `ImportSourceError`,
  422 `invalid_json`; плохой ключ → отдельный `boundary_required`.
  В DTO ошибки такой ключ заменяется на `None`, чтобы и сам ответ ошибки
  оставался кодируемым. Хорошие сегменты до/после плохого сохраняются;
  формула стабильных ID для допустимого ввода не меняется.
  Публичный `source_message_id` также проверяет аргументы
  (`invalid_source_id` / `boundary_required`). Корректные кириллица и emoji
  допустимы, lone surrogate не заменяется и не принимается.
  Аналогичный escaped surrogate внутри речи → segment error `invalid_replies`,
  а не поздний сбой при хешировании текста в адаптере.
- **R2:** публичная граница `validate_analysis_projection` принимает parsed
  `object`, явно требует object report / object result и допустимый
  `source_coverage` до вызова core. Отсутствующие/null/list/scalar контейнеры
  и отсутствующий coverage теперь дают документированный `ValueError`.
  Полная контекстная проверка `TxtAnalysis.from_payload` сохранена.
  Нет общего перехвата `Exception`/`BaseException`, `KeyError` или
  `AttributeError`: корректные предусловия исключают эти ошибки формы,
  а Pydantic/семантические отказы остаются `ValueError`.
  Непригодный отчёт не превращается в фиктивный accepted/needs_review.

Добавлены шесть тестов: фактические repro R1/R2 сначала воспроизведены на
старом коде; затем проверены обе очередности good/bad сегментов, high/low
surrogate, безопасная сериализация ошибок, single/container source ID,
Unicode round-trip, escaped surrogate в речи, публичный identity helper,
missing/null/non-object report/result, недостающие и неверные nested поля,
сохранность валидного отчёта после отрицательных проверок.
После исправлений авторский прогон: **82 tests PASS**
(45 baseline + 37 M04), Ruff check/format — PASS, mypy шести файлов — PASS.
Сценарии Phase B и остальные ограничения выше остаются в силе.
