# SkyNet в Docker

Сборка актуального анализатора v5/SQLAlchemy и аудиопакета из коммита
`5caa7e3`. Использует внешний LLM из `.env`; локальный WhisperX отвечает только
за аудио. Самостоятельная локальная LLM в образ не входит.

## Состав

- `viewer`: интерфейс анализа TXT — http://127.0.0.1:8766.
- `db`: PostgreSQL 16, без публикации порта; данные в именованном volume.
- `db-init`: создаёт отсутствующие ORM-таблицы; не удаляет и не мигрирует существующие.
- `stt`: WhisperX 3.8.6, PyTorch 2.8/CUDA 12.8, `medium`, batch 1;
  API — http://127.0.0.1:9000. Первый запуск скачивает модели.
- `worker`: читает файловую очередь из `.local/audio`, вызывает STT и LLM.
  Использует лёгкий образ приложения и делит сеть со STT: клиент разрешает
  HTTP только на loopback. PyTorch/CUDA в образе worker не нужны.

Viewer использует 8766, отдельно от прежнего локального сервера на 8765.
Контейнеры приложения работают от пользователя 10001, процессы получают сигналы
через `init`. Секреты, `.venv`, аудиозаписи и кеши исключены из контекста сборки
белым списком `.dockerignore`. Ключи передаются только при запуске через `.env`.

Многоэтапный Dockerfile отделяет лёгкое приложение от тяжёлых STT-зависимостей.
Изменение Python-кода не переустанавливает CUDA/PyTorch. Pip использует кеш BuildKit,
который не попадает в образ. CUDA-библиотеки поставляются вместе с PyTorch wheels;
дополнительный большой CUDA-base image не нужен. Модели сохраняются в volume
`skynet_model-cache`, вне образа, и доступны после пересоздания контейнера.
Транзитивные зависимости не полностью закреплены lock-файлом: после успешной
сборки для повторного развёртывания следует сохранять полученный образ по digest.

## Подготовка Windows

На текущем ПК после перезагрузки развёртывание работает: Windows 11 build 22631,
RTX 4060 Laptop 8 GB, Docker Desktop 4.100.1, CLI 29.9.3, Compose 5.7.1,
Microsoft.WSL 3.0.5. Компоненты VirtualMachinePlatform и
Microsoft-Windows-Subsystem-Linux включены. CUDA внутри контейнера проверена.

На новом ПК один раз откройте PowerShell **от имени администратора**:

```powershell
powershell -ExecutionPolicy Bypass -File 'D:\Хакатоны\SkyNet\skynet-cantry\scripts\enable_docker_windows.ps1'
```

Перезагрузите Windows. Затем из обычного PowerShell:

```powershell
winget install --id Microsoft.WSL --exact --source winget --silent --accept-package-agreements --accept-source-agreements
winget install --id Docker.DockerDesktop --exact --source winget --silent --accept-package-agreements --accept-source-agreements --override 'install --user --quiet --accept-license --backend=wsl-2'
```

Откройте Docker Desktop, дождитесь готовности Linux Engine. Для GPU на Windows
нужен именно WSL 2 backend. При необходимости выполните `wsl --update`.

Официальные инструкции:
[Docker Desktop Windows](https://docs.docker.com/desktop/setup/install/windows-install/),
[GPU/WSL 2](https://docs.docker.com/desktop/features/gpu/).

## Секреты и запуск

В существующий `.env` добавьте `HF_TOKEN=...` после принятия условий
[Community-1](https://huggingface.co/pyannote/speaker-diarization-community-1).
Нужен действующий read token с доступом к модели; пользовательский кеш HF
в контейнер не копируется. На текущем ПК токен из `.env` уже обеспечил загрузку
Community-1 и успешное распознавание.
Существующие `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY` сохраните.

Как получить токен:

1. Зарегистрируйтесь на [Hugging Face](https://huggingface.co/join), подтвердите почту.
2. На странице Community-1 войдите в аккаунт, заполните форму и примите условия.
3. В [Settings / Access Tokens](https://huggingface.co/settings/tokens) нажмите
   Create new token, выберите тип Read и создайте токен. Скопируйте значение `hf_...`.
4. Выполните `notepad 'D:\Хакатоны\SkyNet\skynet-cantry\.env'`, добавьте или
   обновите одну строку `HF_TOKEN=hf_...`, сохраните файл. Не меняйте LLM_API_KEY:
   это другой ключ. Сам токен в переписку и Git отправлять не нужно.

`.docker.env` содержит отдельный сгенерированный пароль новой контейнерной БД;
он исключён из Git. Не удаляйте его при использовании уже созданного DB-volume.

```powershell
cd 'D:\Хакатоны\SkyNet\skynet-cantry'
powershell -ExecutionPolicy Bypass -File scripts/start_docker.ps1
```

Первый запуск скачивает несколько GB пакетов и моделей. Дождитесь `STT готов`.
Проверки готовности не принимают скачивание моделей за немедленный отказ.
STT ограничен тремя автоматическими перезапусками при ошибке.

Запустить только интерфейс и PostgreSQL, без HF и скачивания ML-зависимостей:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/start_docker.ps1 -AppOnly
```

Управление (не используйте обычный `docker compose config`, он выводит секреты;
для проверки конфигурации используйте `config --quiet`):

```powershell
docker compose --env-file .docker.env ps
docker compose --env-file .docker.env logs --follow --tail 100 stt worker viewer
docker compose --env-file .docker.env exec stt python -c "import torch; print(torch.cuda.is_available()); print(torch.cuda.get_device_name(0))"
Invoke-RestMethod http://127.0.0.1:8766/api/health
docker compose --env-file .docker.env down
```

`down` сохраняет данные. `down --volumes` удаляет БД и кеш моделей — для
обычного выключения эта команда не нужна. Не меняйте пароль `.docker.env`
без отдельной процедуры смены пароля уже созданного PostgreSQL-пользователя.

## Тест WAV целиком в Docker

Поместите WAV PCM16 mono 16000 Hz в `.local/test.wav`:

```powershell
curl.exe --fail-with-body http://127.0.0.1:9000/transcribe -H 'Content-Type: audio/wav' --data-binary '@.local/test.wav' --output .local/test-stt.json
```

При `SKYNET_STT_TOKEN` добавьте заголовок Authorization с тем же токеном.
Этот запрос проверяет STT без LLM. Для разделения готового файла на визиты:

```powershell
docker compose --env-file .docker.env exec stt python scripts/download_vosk.py
docker compose --env-file .docker.env exec stt skynet-audio replay .local/test.wav
```

Worker подхватит очередь; при сомнениях в ролях/границах будет `needs_review`.
Для регистрации менеджера поместите 25-секундный образец одного голоса в
`.local/manager.wav` и выполните:

```powershell
docker compose --env-file .docker.env exec stt skynet-audio enroll .local/manager.wav --person-id manager-001 --name 'Менеджер' --role manager
```

Минимум 10 секунд распознанной речи обязателен. Регистрация выполняется один раз
для конкретной модели голоса, повторная замена требует `--replace`.

## Живой микрофон Windows

Обычный Linux-контейнер Docker Desktop не получает Windows PortAudio-устройство.
Для текущей архитектуры используйте Windows-клиент захвата, Docker STT и Docker worker:

```powershell
py -3.12 -m venv .venv-audio
.\.venv-audio\Scripts\python.exe -m pip install -e '.[audio]'
.\.venv-audio\Scripts\python.exe scripts/download_vosk.py
.\.venv-audio\Scripts\skynet-audio.exe devices
.\.venv-audio\Scripts\skynet-audio.exe record-sample .local/manager.wav --seconds 25
.\.venv-audio\Scripts\skynet-audio.exe enroll .local/manager.wav --person-id manager-001 --name 'Менеджер' --role manager
.\.venv-audio\Scripts\skynet-audio.exe listen --capture-only
```

На текущем ПК окружение и Vosk уже установлены: начните с регистрации голоса.
В образце говорит только менеджер. Запись и регистрация нужны один раз для
его профиля; затем запускайте только `listen --capture-only`. Для замены ранее
созданного WAV используйте новое имя файла; профиль заменяется явно через `--replace`.

Не запускайте второй worker через обычный `listen` одновременно с контейнерным
worker: блокировки Windows и Linux не гарантируют взаимное исключение через bind
mount. Единственный процесс захвата должен быть на Windows, единственный worker
— в Docker. Дождитесь закрытия записи прощанием и паузой. Результаты появляются в
`.local/audio/visits/<visit_id>/`; это общая папка хоста и контейнера.

При копировании проекта на Linux сначала дайте пользователю UID 10001 право
записи в `.local`. На Docker Desktop Windows доступ к bind mount управляется Desktop.

## БД и границы интеграции

Контейнерная PostgreSQL создаётся и доступна приложению по имени `db`; прежняя
внешняя БД и её данные не меняются. Адрес DATABASE_URL внутри контейнеров задаёт
Compose. Интерфейс и audio-worker пока сохраняют результат как раньше и не
вызывают `store_analysis` автоматически. Запись анализа в БД доступна существующим
CLI `skynet-analyze --store` после создания менеджера, территории и рабочей сессии.
Docker-развёртывание не создаёт фиктивные записи менеджеров и не подменяет их ID.

## Проверка этой реализации

29.11.2026: 81 unit/integration-тест прошёл на Python 3.12, включая явный
container-bind и сохранение loopback по умолчанию. Проверки Ruff E4/E7/E9/F/I
и форматирование изменённых Python-файлов прошли. Compose 5.8.1 скачан из
официального docker/compose release, SHA256 сверён с release metadata.
`config --quiet` прошёл; отдельно проверены пять сервисов, публикация только
localhost, GPU, постоянные volumes и отсутствие внешнего порта PostgreSQL.
Синтаксис обоих PowerShell-скриптов проверен встроенным parser.

После установки WSL, Docker и перезагрузки образы собраны, контейнеры запущены:
`db`, `viewer`, `stt` — healthy, worker работает; `db-init` завершился с кодом 0.
Проверены HTTP health интерфейса и STT, 8 таблиц PostgreSQL, GPU/CUDA и импорты
WhisperX/TorchCodec, HTTP-доступ worker к STT. Логи финальной сборки —
`.local/docker-build-final.log`. Повторная сборка использовала кеш CUDA-зависимостей.

Первый запрос `/transcribe` на синтетической русской записи Windows SAPI:
17.18 секунды аудио обработаны за 21.83 секунды; 5 текстовых сегментов,
один SPEAKER_00, корректный русский текст и временные метки, предупреждений нет.
Результат — `.local/stt-smoke-result.json`, сводка — `.local/stt-smoke-summary.json`.
Это один первый запрос, а не средняя скорость или оценка качества реальных визитов.

Windows-клиент `.venv-audio` установлен, Vosk скачан с проверкой SHA256.
Исправлена ошибка Vosk на абсолютном пути через кириллическую папку проекта:
используется относительный путь. Реальная модель Vosk распознала ту же синтетическую
запись, а системный микрофон подтвердил поддержку mono PCM16 16000 Hz без записи.
Голос менеджера не зарегистрирован. Реальный разговор и вызов внешнего LLM
не тестировались.
