# M08: независимая проверка HTTP boundaries

**Вердикт: PASS — только инфраструктурный scope HTTP helpers.**
Это не приёмка полного M08, HTTP-приложения или доменных прав доступа.

## Объект проверки

- Дата: 2026-11-29; рецензент: независимый review-агент.
- Author HEAD: `9c99c92c29dafa6b79d621ad36ab36db95e47a68`.
- Base: `fae21fea56ab9ec71a7952ef5f689b9435784440`.
- Ветка: `review/http-boundaries`.
- Worktree: `/Users/zunk/Documents/projects/skynet/.local/worktrees/review-http`.
- Разрешённый scope: `src/skynet_llm/signal/http_support.py` и
  `tests/test_signal_http_support.py`; просмотрен полный diff этих файлов.
- `AGENTS.md` прочитан. Начальное рабочее дерево чистое.
- Код не менялся. Изменение рецензента — только этот отчёт.
  Shared editable не переустанавливался; push не выполнялся.

Блокирующих замечаний в данном scope не найдено.

## MCP, graph-first

До чтения реализации выполнен refresh отдельного индекса:

```text
index_repository(
  repo_path="/Users/zunk/Documents/projects/skynet/.local/worktrees/review-http",
  name="skynet-review-http", mode="full")
```

Результат: 1289 nodes / 2733 edges, indexed; parse_partial/unusable,
skipped/not_indexed files — 0. Далее выполнены `search_graph` по
`src/skynet_llm/signal/http_support.py` и `get_code_snippet` всего модуля.
`check_index_coverage` для обоих проверяемых файлов:
`no_recorded_issue`, `metadata_match`, generation matches
(`2026-11-29T02:09:58Z`). MCP доступен рецензенту непосредственно;
использован индекс review-worktree, не потенциально устаревший root index.
Coverage — best-effort, не доказательство абсолютной полноты.
Реализация также прочитана из рабочего дерева.

## Команды и результаты

В указанном worktree, shared Python, без установки пакета:

```sh
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m unittest discover -s tests -v
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff check src tests
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff format --check src tests
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m mypy --follow-imports=silent src/skynet_llm/signal/http_support.py tests/test_signal_http_support.py
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m mypy --follow-imports=silent src/skynet_llm/signal
git diff --check fae21fea56ab9ec71a7952ef5f689b9435784440..9c99c92c29dafa6b79d621ad36ab36db95e47a68
```

- Unit: **56/56 PASS**, включая 11 новых HTTP/cursor тестов.
- Ruff check: **PASS**; format: **PASS**, 20 файлов уже отформатированы.
- mypy новых файлов: **PASS**, 2 файла; всего текущего Signal:
  **PASS**, 4 исходных файла.
- Diff whitespace: **PASS**.
- Python 3.11.16; FastAPI 0.165.0, Starlette 1.10.0, httpx 0.29.0,
  Pydantic 2.14.4, Ruff 0.17.6, mypy 1.20.2.
- Неблокирующее предупреждение Starlette: использование httpx с TestClient
  deprecated.

## Дополнительные независимые проверки

Два assert-based скрипта запускались через
`PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -`
без создания/изменения файлов кода. Первый напрямую вызывал ASGI middleware,
второй использовал FastAPI/TestClient и CursorPager.

### Body limits и отсутствие преждевременных мутаций — PASS

При `max_body_bytes=100`:

- Два ASGI body chunk по 60 и 41 байту без Content-Length
  (`Transfer-Encoding: chunked`): 413, downstream app не вызван.
- Те же 101 байт с ложным Content-Length `0` или `1`: 413, app не вызван.
- Ровно 100 байт, без length или с ложным length `1`: 200;
  downstream получает исходные 60+40 байт в правильном порядке.
- Declared length `101`: 413 до чтения тела.
- Length `-1` и нечисловой length: 400 до чтения тела.
- Пустое тело допускается; disconnect до завершения тела не вызывает app.
- В ответах раннего отказа безопасный error envelope, совпадающие
  requestId/header и `Cache-Control: no-store`.

Это ограничение фактических байтов body, не проверка HTTP framing/smuggling
на уровне реального сервера или прокси.

### Origin / CSRF boundary — PASS

Для POST/PUT/PATCH/DELETE проверены foreign origin, `null`, origin-lookalike
с чужим суффиксом и origin с лишним `/`: 403 до чтения body и вызова app.
Точно разрешённый origin и отсутствие Origin допускаются.
GET/HEAD/OPTIONS не блокируются по Origin.

Allowlist берётся из конфигурации, не из Host/Origin запроса.
Отсутствие Origin намеренно допускает non-browser клиентов; это не
самостоятельное доказательство полноценной browser CSRF-защиты.

### Error envelope / logs / request ID — PASS

- HTTP ошибки 400/401/403/404/405/409/413/415/422, query validation,
  body validation, intentional BoundaryError и unexpected exception
  возвращают `{error: {code, message, requestId}}`.
- Query validation — 400; body validation — 422; unexpected — 500.
- В response не попадают HTTP detail, исходный input, тестовые transcript,
  token и private filename.
- Входящий `X-Request-ID` не доверяется, в том числе тестовое значение
  с переводом строки. ID сервера — 32 hex символа, уникальны в проверенной
  серии, совпадают в envelope/header; успешный response также коррелирует
  с `request.state.request_id`.
- Downstream `X-Request-ID` и `Cache-Control` заменяются middleware;
  обычный downstream response получает `nosniff`.
- Перехваченная запись `skynet.signal.http` для unexpected exception содержит
  request ID, stage/code/type, но не exception message, body, filename,
  токен или transcript; `exc_info` и `stack_info` отсутствуют.

### Scoped HMAC cursor — PASS

- Страницы возвращают ожидаемые элементы, next cursor и корректное завершение;
  пустая коллекция возвращает пустой список без next cursor.
- Изменение байтов подписи и payload отвергается.
- Неподходящий signing key и смена account, collection или filters в purpose
  отвергаются.
- Malformed base64, пустой/unicode cursor, oversized cursor, invalid limits
  0/-1/101 дают безопасный BoundaryError 400 / invalid_filter.
- Даже отдельно подписанные тестовым ключом неверные payload
  (не JSON, invalid UTF-8, неверная длина массива, отрицательный/bool/float
  offset, чужой purpose) отвергаются безопасно.

Purpose передаётся вызывающим кодом: helper связывает курсор с этой строкой,
но не извлекает из неё авторизованного пользователя и не заменяет RBAC.

## Ограничения и pending

- Реальное HTTP-приложение ещё не подключено: domain permissions,
  authentication/session lifecycle, cookie creation, middleware ordering
  в итоговом app и выбор канонического purpose сервисами не приняты.
- По уточнению автора Strict в docstring данного HEAD будет заменён на
  контрактный SameSite=Lax отдельным comment-only commit. Создания cookies
  в этом scope нет: это не runtime bug. Будущий diff не проверялся.
- Ответы BoundaryError считаются намеренно безопасными; передача туда
  произвольных сообщений адаптеров нарушит договорённость с вызывающим кодом.
- Лимит размера не является timeout, лимитом числа ASGI сообщений/соединений
  или общей памяти процесса. Slow uploads, серверный framing, proxy limits,
  compressed bodies и production concurrency не проверялись.
- Captured logging проверяет данный logger, не внешние access/error logs
  сервера, прокси или будущих адаптеров.
- Cursor не шифрует purpose; пригодность порядка/снимка коллекции,
  жизненный цикл signing key и построение purpose — ответственность будущих
  потребителей, здесь не принимались.
- Полный CI, frontend, реальный browser CSRF/E2E, чистая установка,
  runtime доменных сценариев и весь M08 — **pending / вне scope**.
- Полный M08 требует отдельной независимой приёмки на итоговом HEAD.
