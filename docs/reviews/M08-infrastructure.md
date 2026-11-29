# M08 infrastructure: независимая проверка подготовительной части

**Вердикт: CHANGES_REQUIRED.** Это не приёмка всего M08 и не подтверждение
зелёного полного CI.

## Объект проверки

- Дата: 2026-11-29.
- Рецензент: независимый review-агент.
- Ветка: `review/signal-infrastructure`.
- Проверенный HEAD: `6d35a94b2ba1cefd80b9b674ca2a4d13fb40b153`.
- Base: `db555146dcbdeb0aafd41aa89262e8c1bd2995e0`.
- Worktree: `/Users/zunk/Documents/projects/skynet/.local/worktrees/review-infrastructure`.
- Scope: optional dependencies и Ruff defaults в `pyproject.toml`,
  `src/skynet_llm/signal/spa.py`, `tests/test_signal_spa.py`,
  `.github/workflows/signal.yml`. `AGENTS.md` прочитан, его diff просмотрен.
- До проверки рабочее дерево чистое. Код не менялся; единственное изменение
  рецензента — этот отчёт. Push не выполнялся.

## Замечания, требующие исправления

### 1. P2 — SPA-модуль не попадает в устанавливаемый wheel

Место: `pyproject.toml:30–32`, `src/skynet_llm/signal/spa.py`.

Обнаружение пакетов использует `namespaces = false`, а каталог
`src/skynet_llm/signal` не содержит `__init__.py`. Поэтому setuptools на этом
HEAD обнаруживает только `skynet_llm` и не включает новый модуль в wheel.
Проверка с `PYTHONPATH=src` и editable-установка могут скрыть проблему.

Подтверждено сборкой копии исходников во временном каталоге:

- `python -m pip wheel --no-deps --no-build-isolation --wheel-dir <wheels> <source>`
  успешно создаёт `skynet_cantry_llm-0.1.0-py3-none-any.whl`;
- список файлов wheel с `/signal/` пуст;
- после распаковки wheel и запуска из внешнего каталога с
  `PYTHONPATH=<распакованный-wheel>` команда
  `python -c 'import skynet_llm.signal.spa'` завершается с кодом 1:
  `ModuleNotFoundError: No module named 'skynet_llm.signal'`.

Ожидаемое исправление: обеспечить включение пакета `signal` в дистрибутив
и добавить smoke-проверку импорта из wheel без исходного дерева в import path.
Это дефект доступного SPA-модуля, а не pending будущих contracts/frontend.

### 2. P2 — `404.html` обходит защиту missing API и ломает deep-link fallback

Место: `src/skynet_llm/signal/spa.py:15–28`, `:37`.

`SPAFiles` исключает `/api` и `/api/...` только при перехвате исключения 404.
Но `StaticFiles(html=True)` при наличии `404.html` возвращает готовый
`FileResponse(status_code=404)`, не выбрасывая исключение. Тогда:

- `GET /api` и `GET /api/v2/missing` возвращают `text/html` с содержимым
  `404.html`, хотя отсутствующий API не должен превращаться в HTML;
- `GET /manager/dialogues/23` возвращает этот же HTML с 404 вместо
  `index.html` с 200.

Минимальное воспроизведение, выполненное через TestClient:

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from fastapi import FastAPI
from fastapi.testclient import TestClient
from skynet_llm.signal.spa import mount_frontend

with TemporaryDirectory() as td:
    root = Path(td)
    (root / "index.html").write_text("<h1>Signal</h1>")
    (root / "404.html").write_text("<h1>Custom frontend 404</h1>")
    app = FastAPI()
    mount_frontend(app, root)
    with TestClient(app) as client:
        for path in ["/api", "/api/v2/missing", "/manager/dialogues/23"]:
            response = client.get(path)
            print(path, response.status_code,
                  response.headers["content-type"], response.text)
```

Для всех трёх запросов получено:
`404 text/html; charset=utf-8 <h1>Custom frontend 404</h1>`.

Ожидаемое исправление: резервировать API-префикс до статической выдачи
и обеспечить SPA fallback независимо от специального `404.html`.
Нужны регрессионные тесты для этого состава сборки.

## Выполненные проверки

Все команды ниже выполнялись в указанном worktree.

```sh
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m unittest discover -s tests -v
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff check src tests
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m ruff format --check src tests
PYTHONPATH=src /Users/zunk/Documents/projects/skynet/.venv/bin/python -m mypy --follow-imports=silent src/skynet_llm/signal/spa.py
git diff --check db555146dcbdeb0aafd41aa89262e8c1bd2995e0..6d35a94b2ba1cefd80b9b674ca2a4d13fb40b153
```

Результаты:

- unittest: **24/24 PASS**, включая 6 новых SPA-тестов.
- Ruff check: **PASS**.
- Ruff format: **PASS**, 15 файлов уже отформатированы.
- mypy: **PASS**, только `spa.py`, один исходный файл.
- diff whitespace: **PASS**.
- Python 3.11; зависимости в использованном venv: FastAPI 0.165.0,
  Starlette 1.10.0, httpx 0.29.0, Ruff 0.17.6, mypy 1.20.2,
  uvicorn 0.55.0, python-multipart 0.0.34, PyYAML 6.0.4,
  openapi-spec-validator 0.9.0.
- Есть неблокирующее предупреждение Starlette о deprecated использовании
  httpx в TestClient.

Дополнительные проверки временными скриптами вне рабочего дерева:

- TOML разобран через `tomllib`; YAML workflow — через `yaml.BaseLoader`.
  `signal`/`dev` зависимости объявлены корректно; явный
  `select = ["E4", "E7", "E9", "F"]` сохраняет стандартные правила Ruff,
  `extend-select = ["I"]` сохраняет проверку импортов.
- Workflow содержит backend/frontend jobs, PR/push triggers и минимальное
  `permissions: contents: read`; опасных действий публикации не обнаружено.
- При обычной сборке без `404.html` отсутствующие `/api`, `/api/`,
  `/api/v2/missing`, `/api//v2/missing`, `/api%2fv2%2fmissing`:
  **404 application/json**, не HTML. Зарегистрированный API не перекрывается.
- Traversal: `/../secret.txt`, `/%2e%2e/secret.txt`,
  `/%2e%2e%2fsecret.txt`, `/assets/%2e%2e/%2e%2e/secret.txt`.
  Реальный файл-секрет размещён снаружи корня сборки: **утечки нет**, 404.
- Symlink на внешний файл с расширением и symlink на внешний каталог:
  **утечки нет**, 404. Symlink на внешний файл без расширения:
  **утечки нет**, возвращён SPA index с 200, а не содержимое цели.
- HEAD deep-link: 200 с пустым телом; HEAD missing API: 404 JSON с пустым
  телом; POST/OPTIONS deep-link: 405 JSON, не SPA HTML.
- Wheel собирался из временной копии `pyproject.toml` и `src`,
  без изменения исходников; результат описан в замечании 1.
- Наличие `404.html` воспроизвело замечание 2.

Нынешний `test_outside_file_is_not_served` проверяет один encoded traversal,
но не symlink. Другие варианты выше проверены отдельно, не добавлением кода.

## Pending и непроверенное

- `contracts/openapi.yaml`, `frontend/package.json`,
  `frontend/package-lock.json` отсутствуют на проверенном HEAD намеренно:
  соответствующие модули в работе. Это **pending**, не самостоятельный дефект
  подготовительного scope.
- Полный GitHub Actions workflow не запускался. OpenAPI validation,
  `npm ci`, frontend typecheck/test/build, Node 22, Ubuntu runner,
  caches и свежая установка всех extras в чистом окружении не проверены.
  Локальные зелёные команды не означают зелёный полный CI.
- mypy всего будущего Signal backend не запускался: проверен только `spa.py`
  по заданному scope.
- Реальная React-сборка, браузерные E2E, итоговая интеграция API/контракта,
  RBAC, формулы отчётов, идемпотентность и весь M08 не принимались.
- После исправлений нужна независимая перепроверка нового HEAD.
  Полный M08 должен отдельно подтвердить другой агент на итоговом HEAD.
