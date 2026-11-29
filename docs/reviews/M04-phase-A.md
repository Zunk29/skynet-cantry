# M04 Phase A: независимая проверка адаптеров импорта и анализа

**Вердикт: CHANGES_REQUIRED.** Только Phase A, не весь M04.
Найдены два воспроизводимых дефекта обработки некорректного входа.

## Проверенный объект

- Дата: 2026-11-29; рецензент: независимый review-агент, не автор реализации.
- Author SHA: `981a82c1b25dafc4c1478d64bfdc0c5da1f0a98b`.
- Base: `af6db584b60ad443001397c668eb3d14e332aaeb`.
- Ветка: `review/m04-adapters`.
- Worktree: `/Users/zunk/Documents/projects/skynet/.local/worktrees/review-m04-a`.
- Прочитаны `AGENTS.md`, ТЗ §5.1, `docs/signal/M04-import-analysis.md`,
  полный diff семи добавленных файлов: `analysis.py`, `import_sources.py`,
  `demo_audio.py`, `scripts/make_signal_demo.py`, два новых тестовых файла,
  документ Phase A.
- Начальное дерево чистое; author HEAD повторно проверен после тестов.
  Код не менялся, shared editable не переустанавливался.
  Изменение рецензента — только этот отчёт; push не выполнялся.

## Замечания

### R1 — P2: JSON identity с lone surrogate срывает весь multi-импорт

Места: `src/skynet_llm/signal/import_sources.py:113–119`, `:235`,
`:381–388`, `:455`.

JSON с ASCII-escape `\ud800` декодируется `json.loads` в Python-строку.
`sourceId` и `segmentKey` проверяются на тип/пробелы, но не на пригодность
для UTF-8. `source_message_id` использует `ensure_ascii=False` и затем
`identity.encode("utf-8")`. Возникает необработанный `UnicodeEncodeError`.
Внешний цикл перехватывает только `ImportSourceError`.

Воспроизведение на проверенном HEAD:

```python
import json
from skynet_llm.signal.import_sources import parse_upload

visit = {
    "occurredAt": "2026-11-29T09:30:00Z",
    "transcript": "R001 | ПОСЕТИТЕЛЬ | Вопрос.\n",
}
document = {
    "sourceId": "source",
    "visits": [
        {**visit, "segmentKey": "good"},
        {**visit, "segmentKey": "bad\ud800"},
    ],
}
parse_upload("input.json", json.dumps(document).encode("utf-8"))
```

Фактически: `UnicodeEncodeError: surrogates not allowed`;
`ParsedInput` с хорошим сегментом и отдельной ошибкой плохого не возвращается.
Такой же escape в `sourceId` вместо обычного значения тоже даёт необработанное
исключение вместо безопасной диагностики контейнера.

Ожидается: непригодный `sourceId` отклоняется безопасным `ImportSourceError`;
непригодный `segmentKey` становится отдельной segment error, остальные визиты
возвращаются. Нужны регрессии обоих случаев и сохранности good-сегмента.
Не требуется принимать lone surrogate или менять формулу стабильных ключей.

### R2 — P2: malformed report нарушает документированный контракт ошибок

Место: `src/skynet_llm/signal/analysis.py:212–224`.

Документ Phase A, строки 87–91, обещает `ValueError` для структурно
непригодного отчёта. Но обёртка без проверки контейнера вызывает
`TxtAnalysis.from_payload`; внутренний core предполагает наличие `result`
и его объектную форму.

Для любого валидного `segment` выполнено:

```python
validate_analysis_projection({}, segment, visit_id="1", shift_id="2")
# KeyError: 'result'

validate_analysis_projection(
    {"result": None}, segment, visit_id="1", shift_id="2"
)
# AttributeError: 'NoneType' object has no attribute 'get'

validate_analysis_projection(
    {"result": [], "source_coverage": "unknown"},
    segment, visit_id="1", shift_id="2",
)
# AttributeError: 'list' object has no attribute 'get'
```

Это не принятие повреждённого отчёта, но нарушение публичной границы:
будущий потребитель, обрабатывающий документированный `ValueError`, не сможет
перевести такой отказ в ожидаемую ошибку анализа/импорта.

Ожидается: проверять обязательные контейнеры/поля или нормализовать ошибки
структуры в документированный отказ, сохранив полную контекстную проверку
`TxtAnalysis.from_payload`. Добавить регрессии missing/null/non-object result.
Не следует придумывать оценку либо безусловный needs_review из невалидного
отчёта: отсутствие валидного отчёта должно оставаться отказом.

## MCP, graph-first

Создан/обновлён собственный индекс `skynet-review-m04-a` через
`index_repository(repo_path=<review-worktree>, mode="full", persistence=false)`.
1362 nodes / 3289 edges; skipped/not_indexed/parse_partial/unusable files — 0.
До чтения реализаций выполнены `search_graph` и `get_code_snippet` модулей
analysis/import_sources/demo_audio; результаты общего поиска дочитаны
пагинацией. Дополнительно просмотрены graph snippets core
`parse_consultation` и `TxtAnalysis.from_payload`.

`check_index_coverage` для трёх модулей, скрипта и обоих тестовых файлов:
`no_recorded_issue`, `metadata_match`, generation matches,
generation `2026-11-29T02:19:04Z`. Coverage — best-effort, не доказательство
абсолютной полноты. Использован актуальный review-index, не root snapshot.

## Команды и результаты

Команды выполнены в review-worktree:

```sh
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m unittest discover -s tests -v
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff check src tests scripts/make_signal_demo.py
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff format --check src tests scripts/make_signal_demo.py
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m mypy --follow-imports=silent src/skynet_llm/signal/analysis.py src/skynet_llm/signal/import_sources.py src/skynet_llm/signal/demo_audio.py scripts/make_signal_demo.py tests/test_signal_analysis.py tests/test_signal_import_sources.py
git diff --check af6db584b60ad443001397c668eb3d14e332aaeb..981a82c1b25dafc4c1478d64bfdc0c5da1f0a98b
```

- Unit: **76/76 PASS** — 45 baseline + 31 новых.
- Ruff check: **PASS**; format: **PASS**, 24 файла уже отформатированы.
- mypy: **PASS**, шесть новых Python-файлов.
- Diff whitespace: **PASS**.
- Python 3.11.16, Pydantic 2.14.4, Ruff 0.17.6, mypy 1.20.2;
  baseline FastAPI 0.165.0 / Starlette 1.10.0.
- Неблокирующее исходное предупреждение Starlette/httpx TestClient.

Дополнительно выполнены собственные assert-based скрипты через
`PYTHONPATH=src <shared-python> -`, без изменения кода:

- Фактический TXT/JSON, UTF-8/BOM и отказ невалидного encoding/binary;
  ровно max_bytes допускается, max_bytes−1 для тех же байтов даёт 413.
- Raw CRLF transcript сохранён целиком; слова, `|`, нестандартные допустимые
  reply ID, unknown role и миллисекундные timings не теряются.
- Стабильные source keys не зависят от имени, порядка и времени;
  namespace separator ambiguity отсутствует; timezone нормализуется в UTC.
- Multi с отсутствующей границей, временем, naive timestamp, двумя формами
  transcript/replies или неверной классификацией сохраняет good-сегмент
  и отдельную ошибку плохого; duplicate keys не принимаются.
- Полная допустимая category/outcome matrix сохраняется;
  client type остаётся unknown независимо от цвета и исхода.
- WAV truncation/extra bytes отклоняются; один изменённый PCM-байт не получает
  demo transcript. MP3 frame header с/без ID3 без провайдера возвращает
  `transcription_provider_unavailable`; ID3 без frame не принимается.
  Невалидный результат инжектированного transcriber безопасно отклоняется.
- Все восемь полных canonical teaching fixtures воспроизводятся с валидным
  `TxtAnalysis`, метаданными, snapshot и точным met count. Все finding quotes
  равны полной текущей реплике по ID/text/role.
- Даже добавление одного знака пунктуации даёт валидный needs_review, а не
  replay оценки: routing/review отсутствуют, findings/checklist пусты.
- Raw missed без evidence при complete/excerpt/unknown подавляется до
  unverifiable и не создаёт manager_error. Общая рекомендация не размножается.
- Blank model/prompt/rubric metadata, чужие evidence, forged display/timing
  и несовпадающий expected snapshot отклоняются.
- Скрипт демоматериалов запущен дважды во внешнем temp-каталоге:
  WAV/TXT/JSON побайтово воспроизводимы, 100 реплик первых материалов совпадают,
  JSON содержит два визита с явными временами.
- Отдельные reproduction assertions подтвердили R1 и R2; эти случаи
  **не покрыты** зелёными авторскими тестами.

## Ограничения / непроверенное

- MP3 проверяется по magic/header, не полным декодером — это явно заявленная
  граница Phase A, не подтверждение валидности произвольного MP3.
- Синтетический WAV — lookup точного SHA, не распознавание речи.
  Реальная транскрибация и live LLM не запускались; core проверен fake transport.
- Repo atomic write, import job service, idempotency/retries/concurrency,
  authentication/authorization, session interval/closed-session checks,
  один принятый анализ в хранилище — **не реализованы/не принимались здесь**.
- Мутационная изоляция сохраняемых снимков относится к будущему repository;
  вложенные объекты frozen dataclass не считаются глубоко immutable.
- Семантическая точность client_problem regex не исчерпана тестами;
  reported не считается подтверждённым коммерческим событием.
- HTTP/frontend/полный CI, отчётные формулы, итоговая интеграция M02/M03
  и полный M04 не принимались. Новых промптов здесь нет.
- После исправлений необходима перепроверка нового HEAD; полный M04 требует
  отдельной независимой интеграционной приёмки.
