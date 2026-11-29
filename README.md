
# SkyNet Кантри

LLM-модуль разбирает расшифровку одной консультации в мобильном офисе SkyNet. Зелёные визиты получают только соответствие методичке; прочие — полный разбор, отдельную обратную связь и проблемы клиента. Расторжение действующего договора выделяется отдельно от отказа в новой заявке. Вход уже разделён на спикеров. ORM и адаптер сохранения — SQLAlchemy / PostgreSQL.

**[Строгое описание БД: каждый столбец, тип, NULL, значения и ограничения](docs/database.md)** · [Модели и сохранение](src/skynet_llm/db.py) · [Подключение и распределение результатов](docs/database-integration.md)

[Развёртывание в Docker: интерфейс, PostgreSQL, GPU STT и worker](docs/docker.md).
Для STT используется Python 3.12 и требуется Hugging Face доступ к Community-1.

## Как работает пайплайн

```text
Микрофон Windows
  → Vosk обнаруживает приветствие
  → WAV: разговор + 5 секунд предыстории
  → прощание и 3 секунды тишины после подтверждения фразы
  → файловая очередь
  → WhisperX: русский текст, временные метки и голоса
  → сравнение голосов с профилем менеджера
  → проверка качества и ролей
  → внешний LLM: методичка, ошибки, цитаты, обратная связь
  → локальные TXT/JSON-файлы результата
```

Обработка STT начинается после закрытия записи. Успех консультации — оформленная
заявка, а не оплата или фактическое подключение. Для оформленной заявки LLM
оценивает только методичку; для отказа и расторжения формирует подробный разбор.
Число выполненных пунктов приходит от LLM и проверяется по её checklist.

Роли не определяются порядком реплик: `SPEAKER_00` не обязательно менеджер.
Менеджер узнаётся по зарегистрированному голосу. При сомнениях в голосах,
границах разговора или качестве расшифровки результат получает `needs_review`,
автоматический вызов LLM может не выполняться.

## Полный запуск на Windows

Нужны Python 3.12 x64, Docker Desktop с WSL 2 и NVIDIA GPU для текущей GPU-сборки.
Подготовка WSL и варианты запуска описаны в [docs/docker.md](docs/docker.md).
Микрофонный клиент работает в Windows: обычный Docker-контейнер не получает
Windows-микрофон напрямую. STT, worker, PostgreSQL и интерфейс работают в Docker.

### 1. Скачать проект и настроить ключи

```powershell
git clone https://github.com/Zunk29/skynet-cantry.git
cd skynet-cantry
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/set_llm_key.ps1
notepad .env
```

В `.env` укажите `LLM_BASE_URL`, доступный вашему провайдеру `LLM_MODEL` и
`LLM_API_KEY`. Значение модели в шаблоне нужно проверить для своего API.
Для разделения голосов примите условия
[Community-1](https://huggingface.co/pyannote/speaker-diarization-community-1),
создайте [Hugging Face Read token](https://huggingface.co/settings/tokens)
и добавьте `HF_TOKEN=hf_...` в `.env`. Hugging Face токен и LLM-ключ — разные ключи.
Настройка внешнего LLM означает, что текст может отправляться его провайдеру;
аудио распознаётся локальным STT.

### 2. Поднять контейнеры

Откройте Docker Desktop и дождитесь готовности Engine:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/start_docker.ps1
```

Первый запуск скачивает зависимости и модели; следующие используют кеш.
Скрипт создаёт локальный пароль PostgreSQL в `.docker.env`. Этот файл нужно
сохранить вместе с резервной копией БД; не генерировать новый пароль для прежнего volume.

- Интерфейс TXT: http://127.0.0.1:8766/.
- Готовность STT: http://127.0.0.1:9000/health.
- `db-init` с `Exited (0)` — успешная инициализация таблиц, а не ошибка.
- Только интерфейс и БД: добавьте `-AppOnly` к команде запуска.

### 3. Установить клиент микрофона и зарегистрировать менеджера

```powershell
py -3.12 -m venv .venv-audio
.\.venv-audio\Scripts\python.exe -m pip install -e '.[audio]'
.\.venv-audio\Scripts\python.exe scripts/download_vosk.py
.\.venv-audio\Scripts\skynet-audio.exe devices
.\.venv-audio\Scripts\skynet-audio.exe record-sample .local/manager.wav --seconds 30
.\.venv-audio\Scripts\skynet-audio.exe enroll .local/manager.wav --person-id manager-001 --name 'Менеджер' --role manager
```

Во время 30-секундного образца говорит один менеджер обычным голосом с рабочего
места. Нужно не менее 10 секунд распознанной речи одного голоса. Каждый менеджер
регистрируется со своим ID. Для замены профиля добавьте `--replace`; для нового
образца используйте новое имя WAV, поскольку запись не перезаписывает файл.
В `audio-config.json` поле `device: null` выбирает системный микрофон; при
необходимости укажите ID из `devices`.

### 4. Запустить запись по фразам

```powershell
.\.venv-audio\Scripts\skynet-audio.exe listen --capture-only
```

Оставьте терминал открытым. Начальные фразы: «добрый день», «добрый вечер»,
«доброе утро». После «до свидания» и тишины дождитесь сообщения «Сохранено».
Worker в Docker сам заберёт запись. `--capture-only` обязателен для этой схемы:
второй worker на Windows не нужен. `q` + Enter завершает прослушивание;
`s`/`e` + Enter задают ручные границы, после которых требуется проверка.

### 5. Смотреть обработку и результаты

Все команды Compose выполняются из корня репозитория:

```powershell
docker compose --env-file .docker.env ps --all
docker compose --env-file .docker.env logs --follow --tail 100 stt worker viewer
.\.venv-audio\Scripts\skynet-audio.exe status
```

В `.local/audio/visits/<visit_id>/` сохраняются `audio.wav`, `capture.json`,
`transcript.txt`, `transcript.json`, `job.json` и, после вызова LLM, `analysis.json`.
В `job.json` доступны `processing`, `retry`, `failed`, `needs_review`, `done`;
при `needs_review` смотрите поле `flags`. Голосовые профили находятся в
`.local/audio/speakers.sqlite3`.

Интерфейс сейчас принимает готовый текст: он не включает микрофон, не загружает
аудио и не подхватывает отчёты worker автоматически. Можно открыть `transcript.txt`
и загрузить текст в интерфейс; это запустит отдельный анализ.

## База данных и текущие ограничения

SQLAlchemy определяет 8 таблиц PostgreSQL. `db-init` создаёт отсутствующие таблицы;
это не миграция существующей схемы. CLI поддерживает сохранение через `--store`
после создания менеджера, территории и рабочей сессии —
[инструкция и обязательные поля](docs/database-integration.md).
Просмотрщик и аудио-worker пока не вызывают сохранение в PostgreSQL автоматически.
CRM и планировщик ежедневных/еженедельных выжимок не реализованы.

Автоматическое разделение голосов и порог совпадения профиля требуют проверки
на вашем микрофоне. Наличие двух людей само по себе не гарантирует два выделенных
голоса; в таком случае оценка менеджера блокируется. Порог cosine 0.75 не является
вероятностью. Реальные записи и профили хранятся локально и не входят в Git.

В [dialog_example](dialog_example/) есть учебный диалог с условными ценами.
В [research](research/) — исследования и результаты синтетических проверок,
а [database/legacy](database/legacy/) содержит прежний прототип схемы, который
не следует применять вместо текущей ORM.

## Локальный запуск

Ключ можно задать из терминала: `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/set_llm_key.ps1`. Ввод скрыт; скрипт обновляет только ключ в локальном `.env`, а при отсутствии файла использует `.env.example`. URL и модель проверьте отдельно. Ключ не выводится и `.env` исключён из Git.

Для установки и просмотра учебных карточек нужен Python 3.11+.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -e .
.\.venv\Scripts\skynet-citations.exe --port 8765
```

Просмотрщик доступен на [127.0.0.1:8765](http://127.0.0.1:8765/). Восемь сохранённых учебных разборов открываются без подключения к модели. Для живого разбора заполните `LLM_BASE_URL`, `LLM_MODEL` и `LLM_API_KEY` в локальном `.env`. CLI и кнопка «Разобрать диалог» используют эти настройки при запуске из корня проекта. Команда `skynet-analyze --schema --output schema.json` выгружает JSON Schema. [Настройка модели и проверка на учебных визитах](ARCHITECTURE.md#живой-разбор-с-ключом-команды)

В TXT используется UTF‑8, один визит на файл и одна реплика на строку. Поддерживаются строки `Клиент: ...`, `Менеджер: ...` и нормализованные строки `R001 | МЕНЕДЖЕР | @1500-3250 | ...` с необязательными таймкодами в миллисекундах. `--source-coverage` принимает `complete`, `excerpt`, `unknown` (по умолчанию). Код возврата 2 означает ошибку входа или конфигурации. Обработанный визит, который требует внимания, возвращается в JSON со статусом `needs_review`.

## Проверки и материалы

```powershell
.\.venv\Scripts\python -X utf8 -m unittest discover -s tests -v
python -m ruff check src tests
python -m ruff format --check src tests
```

Ruff устанавливается отдельно, если его ещё нет в окружении. Тесты используют подставной транспорт и учебные данные.

- [Карта решения и контрактов](docs/architecture/llm-integration.md)
- [Передача команде и проверка PostgreSQL](ARCHITECTURE.md)
- [Чек-лист консультации](docs/consultation-checklist.md) и [машиночитаемые версии](src/skynet_llm/resources/checklists/registry.json)
- [Решения, исследования и ограничения оценок](docs/research/README.md)
- [Правила работы с репозиторием](AGENTS.md)
