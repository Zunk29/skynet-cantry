# Сервер SkyNet на Linux

Сборка включает анализатор v5/SQLAlchemy, аудиопакет и локальный STT на
GigaAM v3 и pyannote Community-1. Модель для анализа текста настраивается через
`.env`.

## Состав

- `api`: рабочий кабинет Signal — http://127.0.0.1:8787.
- `viewer`: интерфейс анализа TXT — http://127.0.0.1:8766.
- `db`: отдельный контейнер PostgreSQL 16, без публикации порта; данные в
  именованном томе `postgres-data`.
- `db-init`: создаёт отсутствующие ORM-таблицы; не удаляет и не мигрирует существующие.
- `stt`: GigaAM v3 (`v3_e2e_rnnt`), pyannote Community-1, CPU по умолчанию;
  API — http://127.0.0.1:9000. Первый запуск скачивает модели.
- `worker`: читает файловую очередь из `.local/audio`, вызывает STT и LLM.
  Использует лёгкий образ приложения и делит сеть со STT: клиент разрешает
  HTTP только на loopback. PyTorch/CUDA в образе worker не нужны.

Viewer использует 8766, отдельно от прежнего локального сервера на 8765.
Контейнеры приложения работают от пользователя 10001, процессы получают сигналы
через `init`. Секреты, `.venv`, аудиозаписи и кеши исключены из контекста сборки
белым списком `.dockerignore`. Ключи передаются только при запуске через `.env`.

Многоэтапный Dockerfile отделяет лёгкое приложение от тяжёлых STT-зависимостей.
CPU-сборка предназначена для Linux x86-64 и ARM64. Конфигурация `compose.nvidia.yaml`
собирает отдельный образ с PyTorch/CUDA 12.8 и пробрасывает GPU в `stt`.
Модели сохраняются в volume
`skynet_model-cache`, вне образа, и доступны после пересоздания контейнера.
Транзитивные зависимости не полностью закреплены lock-файлом: после успешной
сборки для повторного развёртывания следует сохранять полученный образ по digest.

## Секреты и запуск на Linux

На сервере нужны [Docker Engine](https://docs.docker.com/engine/install/) и
[Compose](https://docs.docker.com/compose/install/linux/). Для доступа с Windows
по описанному ниже пути нужен SSH-сервер.

В существующий `.env` добавьте `HF_TOKEN=...` после принятия условий
[Community-1](https://huggingface.co/pyannote/speaker-diarization-community-1).
Нужен действующий read token с доступом к модели; пользовательский кеш HF
в контейнер не копируется.
Существующие `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY` сохраните.
В существующем `.env` задайте `SKYNET_STT_MODEL=v3_e2e_rnnt`. Модели VAD
и диаризации настраиваются там же. При переходе на GigaAM выполните
`docker compose --env-file .docker.env up -d --build --force-recreate stt worker`,
чтобы Compose применил новое окружение STT и пересоздал worker в его сетевом
пространстве. Для запуска на CUDA добавьте `-f compose.yaml -f compose.nvidia.yaml`
перед `up`. Список переменных —
[конфигурация аудиомодуля](audio.md#4-настройте-доступ-и-устройство).

Как получить токен:

1. Зарегистрируйтесь на [Hugging Face](https://huggingface.co/join), подтвердите почту.
2. На странице Community-1 войдите в аккаунт, заполните форму и примите условия.
3. В [Settings / Access Tokens](https://huggingface.co/settings/tokens) нажмите
   Create new token, выберите тип Read и создайте токен. Скопируйте значение `hf_...`.
4. Добавьте или обновите строку `HF_TOKEN=hf_...` в `.env` на Linux. `LLM_API_KEY`
   — отдельный ключ.

`.docker.env` содержит отдельный сгенерированный пароль новой контейнерной БД;
он исключён из Git. Не удаляйте его при использовании уже созданного DB-volume.

На новом сервере создайте `.env` из `.env.example` и задайте `HF_TOKEN`,
ключ LLM и `SIGNAL_ADMIN_PASSWORD`. Создайте `.docker.env` со строкой
`POSTGRES_PASSWORD=<пароль>` (например, из `openssl rand -hex 32`).
Дайте UID 10001 право записи в папку `.local` на сервере, затем выполните:

```bash
bash scripts/start_server.sh
```

Скрипт сначала запускает `db` и ждёт его готовности. Затем `db-init`
подготавливает таблицы, и запускаются сервисы приложения. PostgreSQL
доступен им по имени `db` внутри Compose.

На сервере с NVIDIA и настроенным
[Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html)
можно передать `--nvidia`. Обычный запуск использует CPU.

Первый запуск скачивает несколько GB пакетов и моделей. Дождитесь `STT готов`.
Проверки готовности не принимают скачивание моделей за немедленный отказ.
STT ограничен тремя автоматическими перезапусками при ошибке.

Запустить только интерфейс и PostgreSQL, без HF и скачивания ML-зависимостей:

```bash
docker compose --env-file .docker.env up -d --build viewer api
```

Управление (не используйте обычный `docker compose config`, он выводит секреты;
для проверки конфигурации используйте `config --quiet`):

```bash
docker compose --env-file .docker.env ps
docker compose --env-file .docker.env logs --follow --tail 100 stt worker viewer
curl --fail http://127.0.0.1:8787/health
docker compose --env-file .docker.env down
```

`down` сохраняет данные. `down --volumes` удаляет БД и кеш моделей — для
обычного выключения эта команда не нужна. Не меняйте пароль `.docker.env`
без отдельной процедуры смены пароля уже созданного PostgreSQL-пользователя.

## Подключение Windows-клиента

В первом PowerShell откройте туннель и оставьте его активным. `user@server`
замените вашим SSH-логином и адресом Linux-сервера:

```powershell
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8787:127.0.0.1:8787 user@server
```

Во втором PowerShell из корня проекта откройте кабинет:

```powershell
powershell -NoProfile -File scripts/start_windows_client.ps1
```

Для записи с микрофона [установите клиент](audio.md#windows-клиент-записи) и
добавьте `-Capture`. Запись остаётся на рабочем компьютере. Руководитель
загружает WAV через «Разбор материалов» открытой смены. В этой схеме кнопки
смены меняют состояние смены на сервере, а запись управляется на Windows.

## Приёмка STT и worker

На Linux-сервере подготовьте `.env` с доступом к Community-1. Поместите диалог и отдельный голосовой
образец в `.local` (формат и контрольные точки описаны в
[проверке аудио](audio.md#прогон-с-реальными-моделями)). Из корня проекта
в Bash:

```bash
# Compose требует переменную при чтении файла; БД в этом прогоне не запускается.
export POSTGRES_PASSWORD=smoke-unused
compose=(docker compose -p skynet-stt-smoke)
device=cpu
# Для прогона на NVIDIA: nvidia-smi, затем раскомментируйте две строки:
# compose+=(-f compose.yaml -f compose.nvidia.yaml)
# device=cuda
"${compose[@]}" build stt worker
"${compose[@]}" up -d --wait --wait-timeout 1800 stt
"${compose[@]}" run --rm --no-deps -T worker \
  python - pipeline .local/dialogue.wav --enrollment .local/enrollment.wav \
  --manager-at 4 19 --visitor-at 12 24 --device "$device" < scripts/smoke_stt.py
"${compose[@]}" down
```

Подставьте контрольные секунды своего WAV. Ожидаемый результат — `/health`
со статусом `ready` и выбранным устройством, две роли в напечатанном тексте и
сообщение `Worker OK`. Для CUDA успешная обработка WAV подтверждает, что
обе модели запустились на CUDA. `down` останавливает тестовый проект,
сохраняя кеш моделей.

## Ручной тест WAV в Docker

Поместите WAV PCM16 mono 16000 Hz в `.local/test.wav`:

```bash
curl --fail-with-body http://127.0.0.1:9000/transcribe -H 'Content-Type: audio/wav' --data-binary '@.local/test.wav' --output .local/test-stt.json
```

При `SKYNET_STT_TOKEN` добавьте заголовок Authorization с тем же токеном.
Этот запрос проверяет STT без LLM. Для разделения готового файла на визиты:

```bash
docker compose --env-file .docker.env exec stt python scripts/download_vosk.py
docker compose --env-file .docker.env exec stt skynet-audio replay .local/test.wav
```

Worker подхватит очередь при открытой смене менеджера из `audio-config.json`;
при сомнениях в ролях или границах может потребоваться ручная проверка.
Для регистрации менеджера поместите 25-секундный образец одного голоса в
`.local/manager.wav` и выполните:

```bash
docker compose --env-file .docker.env exec stt skynet-audio enroll .local/manager.wav --person-id manager-001 --name 'Менеджер' --role manager
```

Минимум 10 секунд распознанной речи обязателен. Регистрация выполняется один раз
для конкретной модели голоса, повторная замена требует `--replace`.

## БД и границы интеграции

Compose задаёт `DATABASE_URL` для серверных контейнеров. Рабочий Signal
сохраняет результаты импорта в PostgreSQL. Локальная очередь аудио-worker
привязывает записи к открытой смене по `manager_external_id`. Для разового
запуска анализатора также доступна команда `skynet-analyze --store`.

## Проверка предыдущей сборки с WhisperX

29.11.2026: 81 unit/integration-тест прошёл на Python 3.12, включая явный
container-bind и сохранение loopback по умолчанию. Проверки Ruff E4/E7/E9/F/I
и форматирование изменённых Python-файлов прошли. Compose 5.8.1 скачан из
официального docker/compose release, SHA256 сверён с release metadata.
`config --quiet` прошёл; отдельно проверены пять сервисов, публикация только
localhost, GPU, постоянные volumes и отсутствие внешнего порта PostgreSQL.
Синтаксис обоих PowerShell-скриптов проверен встроенным parser.

После установки WSL, Docker и перезагрузки образы собраны, контейнеры запущены:
`db`, `viewer`, `stt` — healthy, worker работает; `db-init` завершился с кодом 0.
На прежнем движке проверены HTTP health интерфейса и STT, 8 таблиц PostgreSQL,
GPU/CUDA и импорты WhisperX/TorchCodec, HTTP-доступ worker к STT. Логи финальной сборки —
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
