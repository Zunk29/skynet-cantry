# Развёртывание сервера на Linux

Нужны Docker Engine и Docker Compose. Выполняйте команды из корня проекта.

1. Создайте `.env` из `.env.example`, если файла ещё нет. Задайте
   `SIGNAL_ADMIN_PASSWORD`, `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`. Для
   диаризации примите условия
   [Community‑1](https://huggingface.co/pyannote/speaker-diarization-community-1)
   и добавьте `HF_TOKEN` с правом чтения модели.
2. При первой установке создайте `.docker.env` со строкой
   `POSTGRES_PASSWORD=<пароль>`; например, используйте результат
   `openssl rand -hex 32`. Для существующего тома сохраните его пароль.
3. Создайте `.local` и дайте контейнерному пользователю UID 10001 право записи.
4. Запустите `bash scripts/start_server.sh`. Передайте `--nvidia`, если драйвер
   совместим с CUDA 12.8 и установлен NVIDIA Container Toolkit.

```bash
docker compose --env-file .docker.env ps
curl --fail http://127.0.0.1:8787/health
```

Сервисы: `db` (PostgreSQL, постоянный том `postgres-data`), `db-init`
(создание отсутствующих таблиц), `api` (Signal и очередь API), `stt` (GigaAM
и Community‑1) и `worker` (обработка ранее подготовленной файловой очереди).
Модели кешируются в `model-cache`. При старте `db-init` не изменяет существующую
схему. Не удаляйте том или `.local` при обновлении.

На хост публикуется `127.0.0.1:8787`. БД и STT доступны только внутри Compose.
Для удалённых клиентов настройте HTTPS-прокси на этот адрес. Укажите его
публичный HTTPS origin в `SIGNAL_PUBLIC_ORIGIN` и точный доверенный адрес прокси
в `SIGNAL_FORWARDED_ALLOW_IPS`, чтобы API правильно выставлял Secure cookie и
применял ограничение входа по адресу клиента.

## Голосовой профиль

Поместите в серверный `.local` отдельный PCM WAV с одним голосом и не менее 10
секундами распознанной речи. Зарегистрируйте его с внешним ID менеджера из БД:

```bash
docker compose --env-file .docker.env exec worker skynet-audio enroll \
  .local/enrollment.wav --person-id manager-001 --name 'Менеджер' --role manager
```

Для NVIDIA используйте тот же набор файлов Compose, что и при запуске:
`-f compose.yaml -f compose.nvidia.yaml`. Профили хранятся на сервере в
`.local/audio/speakers.sqlite3`; после смены модели диаризации их
регистрируют заново.
