# M08 infrastructure: независимая проверка подготовительной части

**Текущий вердикт: PASS — только подготовительная инфраструктура M08.**
Оба прежних замечания независимо перепроверены и закрыты. Это не приёмка
всего M08, не подтверждение runtime продукта и не зелёный полный CI.

## Повторная независимая проверка

- Дата: 2026-11-29.
- Рецензент: независимый review-агент.
- Ветка: `review/signal-infrastructure-final`.
- Проверенный author HEAD: `af6db584b60ad443001397c668eb3d14e332aaeb`.
- Base: `db555146dcbdeb0aafd41aa89262e8c1bd2995e0`.
- Worktree: `/Users/zunk/Documents/projects/skynet/.local/worktrees/review-infrastructure-final`.
- Scope: optional dependencies и Ruff defaults в `pyproject.toml`,
  `src/skynet_llm/signal/spa.py`, `tests/test_signal_spa.py`,
  `.github/workflows/signal.yml`, упаковка текущего Signal-пакета.
  Семантика DTO M01 повторно не принималась.
- `AGENTS.md` прочитан. До проверки рабочее дерево чистое.
- Код не менялся; единственное изменение рецензента — этот отчёт.
  Shared editable-установка не менялась; push не выполнялся.

## История и закрытие замечаний

Первичная проверка HEAD `6d35a94b2ba1cefd80b9b674ca2a4d13fb40b153`
имела вердикт **CHANGES_REQUIRED**: 24 теста/Ruff/mypy SPA проходили,
но wheel не содержал Signal, а `404.html` ломал deep-link fallback и
возвращался на missing API. Исторический полный отчёт сохранён в Git,
в частности в commit `64f5653`.

1. **P2, упаковка — CLOSED.** Каталог Signal теперь содержит `__init__.py`
   из интегрированного M01. Wheel из точного `git archive` текущего HEAD
   содержит `skynet_llm/signal/spa.py`, `skynet_llm/signal/__init__.py`,
   `skynet_llm/signal/dto.py`; содержимое каждого совпадает с архивным
   исходником. Изолированный запуск импортирует все три модуля именно
   из wheel, что подтверждено проверкой их `__file__`, а не только успехом
   импорта при наличии shared editable.
2. **P2, custom404/API — CLOSED.** Исправление `9c32817` резервирует
   `api`/`api/...` до статической выдачи и обрабатывает как исключение 404,
   так и готовый response 404. Повторены проверки с `404.html` и без него:
   missing API — JSON 404; extensionless deep-link — index 200.
   Регрессионный unit-тест custom404 присутствует и проходит.

Новых замечаний, блокирующих данный подготовительный scope, не найдено.

## Выполненные проверки

Все команды ниже выполнялись в указанном worktree.

```sh
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m unittest discover -s tests -v
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff check src tests
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff format --check src tests
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m mypy --follow-imports=silent src/skynet_llm/signal
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m openapi_spec_validator contracts/openapi.yaml
git diff --check db555146dcbdeb0aafd41aa89262e8c1bd2995e0..af6db584b60ad443001397c668eb3d14e332aaeb
```

Результаты:

- unittest: **45/45 PASS**, включая 7 SPA-тестов.
- Ruff check: **PASS**.
- Ruff format: **PASS**, 18 файлов уже отформатированы.
- mypy: **PASS**, весь текущий `src/skynet_llm/signal`, 3 исходных файла.
- Локальная OpenAPI validation: **PASS**, `contracts/openapi.yaml: OK`.
- diff whitespace: **PASS**.
- Python 3.11.16; FastAPI 0.165.0, Starlette 1.10.0, httpx 0.29.0,
  Ruff 0.17.6, mypy 1.20.2, setuptools 79.0.1.
- Есть неблокирующее предупреждение Starlette о deprecated использовании
  httpx в TestClient.

### MCP: graph-first и сверка источника

- MCP доступен непосредственно review-агенту. До чтения SPA-кода выполнены
  `search_graph(project="skynet", file_pattern="src/skynet_llm/signal/spa.py")`,
  затем `get_code_snippet` для `SPAFiles` и `mount_frontend`.
- `index_status`: root `/Users/zunk/Documents/projects/skynet`,
  1322 nodes / 2730 edges, ready, indexed at `2026-11-29T01:49:35Z`.
- `check_index_coverage` для SPA: `no_recorded_issue`, `metadata_match`,
  generation matches. Это best-effort, не доказательство полноты индекса.
- Индекс относится к root-проекту, не review-worktree. Поэтому отдельно
  прочитан актуальный review-файл и проверено его побайтовое совпадение
  с root-файлом. SHA256 обоих:
  `d31797aa6e519dbef57dc797573ac1668a4beb4e9f484e7c8d29569da384aa49`.
  Snippets совпадают с актуальной реализацией.

### SPA/security regression

Временный assert-based скрипт использовал TestClient и искусственную сборку,
дважды: без `404.html` и с ним. Всё **PASS**:

- GET/HEAD `/api`, `/api/`, `/api/v2/missing`, `/api//v2/missing`,
  `/api%2fv2%2fmissing`, `/api/index.html`: 404 `application/json`;
  GET-тело `{"detail":"Not Found"}`, HEAD-тело пустое.
- В сборке намеренно созданы `api/index.html` и `api/v2/missing`;
  они не обслуживаются вместо отсутствующего API.
- GET/HEAD `/manager/dialogues/23?dialogue=188`: 200 `text/html`,
  GET возвращает index, HEAD — пустое тело.
- Зарегистрированный `/api/v2/health` возвращает исходный JSON.
- Traversal `/../secret.txt`, `/%2e%2e/secret.txt`,
  `/%2e%2e%2fsecret.txt`, `/assets/%2e%2e/%2e%2e/secret.txt`:
  404, внешний файл не раскрывается.
- Symlink на внешний файл с расширением и на внешний каталог: 404,
  содержимое целей не раскрывается. Symlink на внешний файл без расширения:
  index 200, не содержимое цели.
- POST/OPTIONS deep-link: 405 JSON. Статический JS: 200 с JavaScript MIME.
- TOML разобран через `tomllib`; YAML workflow — через `yaml.BaseLoader`.
  `signal`/`dev` зависимости объявлены корректно; явный
  `select = ["E4", "E7", "E9", "F"]` сохраняет стандартные правила Ruff,
  `extend-select = ["I"]` сохраняет проверку импортов.
- Workflow содержит backend/frontend jobs, PR/push triggers и минимальное
  `permissions: contents: read`; опасных действий публикации не обнаружено.

### Актуальный wheel из Git, не из загрязнённой копии worktree

Временный Python-скрипт получил `git archive --format=tar` точного
`af6db584b60ad443001397c668eb3d14e332aaeb`, распаковал во внешний каталог,
затем выполнил shared Python:

```sh
python -m pip wheel --no-deps --no-build-isolation --wheel-dir <wheels> <archive-source>
python -I -c '<wheel-import-check>' <absolute-wheel-path>
```

Второй процесс запускался из временного каталога; проверка:

```python
import sys
sys.path.insert(0, sys.argv[1])
import skynet_llm.signal
import skynet_llm.signal.spa
import skynet_llm.signal.dto
for module in (skynet_llm.signal, skynet_llm.signal.spa, skynet_llm.signal.dto):
    assert module.__file__.startswith(sys.argv[1] + "/"), module.__file__
```

Сборка, ZIP-проверка трёх файлов и импорт — **PASS**.
Wheel: `skynet_cantry_llm-0.1.0-py3-none-any.whl`, 81153 bytes,
SHA256 `9842ec2d33e493adb4378e953e4cd2376e638bac71348c77dba53285d844a425`.
Рабочее дерево и shared editable не использовались как источник импортов.
Standalone metadata дистрибутива `wheel` в venv отсутствует; это не помешало
успешной сборке через setuptools.

## Pending и непроверенное

- `contracts/openapi.yaml` теперь присутствует и локально валиден.
  `frontend/package.json` и `frontend/package-lock.json` всё ещё отсутствуют:
  frontend в работе, это **pending** вне данного scope.
- Полный GitHub Actions workflow не запускался. `npm ci`,
  frontend typecheck/test/build, Node 22, Ubuntu runner,
  caches и свежая установка всех extras в чистом окружении не проверены.
  Локальные зелёные команды не означают зелёный полный CI.
- Wheel smoke-check использует зависимости shared venv, не новую установку
  зависимостей в чистом venv. Матрица всех допустимых версий не проверялась.
- Будущие Signal backend-модули и серверный runtime не проверены.
- Реальная React-сборка, браузерные E2E, итоговая интеграция API/контракта,
  RBAC, формулы отчётов, идемпотентность и весь M08 не принимались.
- **Полный M08 должен отдельно подтвердить другой агент на итоговом HEAD.**
  Настоящий PASS применим только к описанной подготовительной инфраструктуре.
