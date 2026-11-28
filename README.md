
# SkyNet Кантри

LLM-модуль разбирает расшифровку одной консультации в мобильном офисе SkyNet. Он определяет исход визита по разговору, разбирает консультацию без заявки по версионируемому чек-листу и связывает выводы с репликами.

## Локальный запуск

Нужны Python 3.11+ и для живого анализа авторизованный Codex CLI в PATH. По умолчанию модель — GPT‑6 Luna.

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e .
codex login status
New-Item -ItemType Directory -Force .local | Out-Null
.\.venv\Scripts\skynet-analyze.exe examples/dialogs/skynet-txt-example.txt --source-coverage excerpt --output .local/result.json
.\.venv\Scripts\skynet-citations.exe --port 8765
```

Просмотрщик доступен на [127.0.0.1:8765](http://127.0.0.1:8765/). Восемь сохранённых учебных разборов открываются и без подключения к модели. Кнопка «Разобрать диалог» вызывает тот же анализатор, что и CLI. Для автоматического использования импортируйте `from skynet_llm import analyze_txt`. Команда `skynet-analyze --schema --output schema.json` выгружает JSON Schema.

В TXT используется UTF‑8, один визит на файл и одна реплика на строку. Поддерживаются строки `Клиент: ...`, `Менеджер: ...` и нормализованные строки `R001 | МЕНЕДЖЕР | @1500-3250 | ...` с необязательными таймкодами в миллисекундах. `--source-coverage` принимает `complete`, `excerpt`, `unknown` (по умолчанию). Код возврата 2 означает ошибку входа или конфигурации. Обработанный визит, который требует внимания, возвращается в JSON со статусом `needs_review`.

## Проверки и материалы

```powershell
.\.venv\Scripts\python -m unittest discover -s tests -v
python -m ruff check src tests
python -m ruff format --check src tests
```

Ruff устанавливается отдельно, если его ещё нет в окружении. Тесты используют подставной транспорт и учебные данные.

- [Карта решения и контрактов](docs/architecture/llm-integration.md)
- [Чек-лист консультации](docs/consultation-checklist.md) и [машиночитаемые версии](src/skynet_llm/resources/checklists/registry.json)
- [Решения, исследования и ограничения оценок](docs/research/README.md)
- [Правила работы с репозиторием](AGENTS.md)
