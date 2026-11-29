# Строгое описание БД SkyNet: SQLAlchemy / PostgreSQL

Источник схемы — `src/skynet_llm/db.py` и `src/skynet_llm/signal/sql_repository.py`. Одна БД, восемь бизнес-таблиц и служебная `signal_state`. Документ сформирован из ORM, включая комментарии каждого столбца. Перегенерация: `python scripts/export_database_schema.py`.

[Правила записи и вложенные JSON-значения](database-integration.md) · [SQL-схема](../database/schema.sql) · [JSON Schema отчёта](../database/analysis.schema.json)

NULL означает неизвестное/отсутствующее значение, а не ноль. Внешние ключи без каскадного удаления. Время — TIMESTAMP WITH TIME ZONE, ввод только aware datetime, нормализация в UTC. Календарные периоды определяются в Europe/Moscow.

Схема создаёт новые таблицы, не мигрирует старый SQL-прототип. PostgreSQL CHECK на JSONB проверяет контейнер; связи внутри JSON и цитаты проверяет адаптер. Изменять JSON минуя валидатор нельзя.

## locations

| Столбец | Тип PostgreSQL | NULL | По умолчанию | Ключ | Назначение и допустимые значения |
|---|---|---|---|---|---|
| id | BIGINT | нет | генерируется БД | PK | Внутренний ID территории. |
| settlement | TEXT | нет | нет |  | Непустое название населённого пункта; ввод менеджера. |
| district | TEXT | да | нет |  | Район; NULL, если не указан. Это место офиса, не адрес клиента. |

Ограничения:
- CHECK `trim(settlement) <> ''`
- Индекс: `CREATE UNIQUE INDEX location_name_unique ON locations (settlement, coalesce(district, ''))`

## managers

| Столбец | Тип PostgreSQL | NULL | По умолчанию | Ключ | Назначение и допустимые значения |
|---|---|---|---|---|---|
| id | BIGINT | нет | генерируется БД | PK | Внутренний ID менеджера; генерируется БД. |
| external_id | VARCHAR | да | нет |  | ID учётной записи во внешнем сервисе; NULL, если ещё не связан. |
| name | TEXT | нет | нет |  | Непустое отображаемое имя менеджера. |
| is_active | BOOLEAN | нет | true |  | true — работает; false — отключён, история сохраняется. |

Ограничения:
- UNIQUE (`external_id`)
- CHECK `trim(name) <> ''`

## signal_state

| Столбец | Тип PostgreSQL | NULL | По умолчанию | Ключ | Назначение и допустимые значения |
|---|---|---|---|---|---|
| key | VARCHAR | нет | генерируется БД | PK | Runtime namespace/key. |
| payload | JSONB | нет | нет |  | Runtime sessions, import checkpoints and repository metadata. |

Ограничения:

## summaries

| Столбец | Тип PostgreSQL | NULL | По умолчанию | Ключ | Назначение и допустимые значения |
|---|---|---|---|---|---|
| id | BIGINT | нет | генерируется БД | PK | ID ежедневной / еженедельной выжимки. |
| type | VARCHAR | нет | нет |  | manager_daily / location_weekly. |
| manager_id | BIGINT | да | нет | FK managers.id | FK managers.id; обязателен только для manager_daily, иначе NULL. |
| location_id | BIGINT | да | нет | FK locations.id | FK locations.id; обязателен только для location_weekly, иначе NULL. |
| period_start | TIMESTAMP WITH TIME ZONE | нет | нет |  | Включённое начало периода, граница календаря Europe/Moscow. |
| period_end | TIMESTAMP WITH TIME ZONE | нет | нет |  | Исключённый конец периода, больше начала. Фильтрация по occurred_at. |
| status | VARCHAR | нет | нет |  | pending / processing / completed / failed. |
| content | JSONB | да | нет |  | JSON-объект результата LLM-выжимки; обязателен для completed, иначе может быть NULL. |
| model_name | TEXT | нет | нет |  | ID модели выжимки. |
| prompt_version | TEXT | нет | нет |  | Версия промпта выжимки. |
| created_at | TIMESTAMP WITH TIME ZONE | нет | now() |  | Время создания задания, автоматически. |
| completed_at | TIMESTAMP WITH TIME ZONE | да | нет |  | Время завершения; обязательно для completed, иначе NULL. |
| error_message | TEXT | да | нет |  | Описание ошибки без секретов; обязательно для failed. |

Ограничения:
- UNIQUE (`type, location_id, period_start, period_end`)
- UNIQUE (`type, manager_id, period_start, period_end`)
- CHECK `jsonb_typeof(content) = 'object'`
- CHECK `status <> 'completed' OR (content IS NOT NULL AND completed_at IS NOT NULL)`
- CHECK `status <> 'failed' OR error_message IS NOT NULL`
- CHECK `period_end > period_start`
- CHECK `status IN ('pending','processing','completed','failed')`
- CHECK `(type='manager_daily' AND manager_id IS NOT NULL AND location_id IS NULL) OR (type='location_weekly' AND location_id IS NOT NULL AND manager_id IS NULL)`
- CHECK `type IN ('manager_daily','location_weekly')`

## work_sessions

| Столбец | Тип PostgreSQL | NULL | По умолчанию | Ключ | Назначение и допустимые значения |
|---|---|---|---|---|---|
| id | BIGINT | нет | генерируется БД | PK | ID работы менеджера в конкретном месте. |
| manager_id | BIGINT | нет | нет | FK managers.id | FK managers.id; менеджер этой сессии. |
| location_id | BIGINT | нет | нет | FK locations.id | FK locations.id; территория сессии. |
| mobile_office_id | TEXT | нет | нет |  | Непустой код мобильного офиса из настроек сервиса. |
| started_at | TIMESTAMP WITH TIME ZONE | нет | нет |  | Начало сессии; datetime с часовым поясом. |
| ended_at | TIMESTAMP WITH TIME ZONE | да | нет |  | Конец сессии >= начала; NULL, пока открыта. |

Ограничения:
- CHECK `trim(mobile_office_id) <> ''`
- CHECK `ended_at IS NULL OR ended_at >= started_at`
- Индекс: `CREATE INDEX ix_work_sessions_location_id ON work_sessions (location_id)`
- Индекс: `CREATE INDEX ix_work_sessions_manager_id ON work_sessions (manager_id)`

## dialogues

| Столбец | Тип PostgreSQL | NULL | По умолчанию | Ключ | Назначение и допустимые значения |
|---|---|---|---|---|---|
| id | BIGINT | нет | генерируется БД | PK | ID одного визита / диалога. |
| work_session_id | BIGINT | нет | нет | FK work_sessions.id | FK work_sessions.id; фиксирует менеджера и место визита. |
| source_message_id | TEXT | нет | нет |  | Непустой уникальный ключ исходного диалога, с префиксом источника. Повторная доставка не создаёт копию. |
| occurred_at | TIMESTAMP WITH TIME ZONE | нет | нет |  | Время визита от источника; не время анализа. Обязателен часовой пояс. |
| received_at | TIMESTAMP WITH TIME ZONE | нет | now() |  | Время сохранения в БД; автоматически. |
| category | VARCHAR | да | нет |  | green / gray / red; категория источника, если передана, иначе маршрута. NULL до установления категории. |
| outcome | VARCHAR | нет | нет |  | application_created / application_declined / contract_termination / other / undetermined. Расторжение означает тип обращения, не подтверждение CRM. |
| external_client_id | TEXT | да | нет |  | Внешний ID клиента; NULL, если неизвестен. Не генерируется LLM. |
| external_application_id | TEXT | да | нет |  | Подтверждённый внешний ID заявки от источника; NULL без него. Не равен номеру, извлечённому из речи. |
| transcript | TEXT | нет | нет |  | Непустой исходный текст с разделением на спикеров; сохраняется без пересказа. |
| replies | JSONB | нет | нет |  | JSON-массив нормализованных реплик: id, role, text, start_ms, end_ms. ID сохраняют связь с цитатами. |

Ограничения:
- UNIQUE (`source_message_id`)
- CHECK `outcome = 'undetermined' OR (category IS NOT NULL AND ((category = 'green' AND outcome = 'application_created') OR (category = 'gray' AND outcome = 'other') OR (category = 'red' AND outcome IN ('application_declined','contract_termination'))))`
- CHECK `category IS NULL OR category IN ('green','gray','red')`
- CHECK `trim(source_message_id) <> '' AND trim(transcript) <> ''`
- CHECK `outcome IN ('application_created','application_declined','contract_termination','other','undetermined')`
- CHECK `jsonb_typeof(replies) = 'array'`
- Индекс: `CREATE INDEX dialogues_session_time ON dialogues (work_session_id, occurred_at)`
- Индекс: `CREATE INDEX ix_dialogues_work_session_id ON dialogues (work_session_id)`

## dialogue_analyses

| Столбец | Тип PostgreSQL | NULL | По умолчанию | Ключ | Назначение и допустимые значения |
|---|---|---|---|---|---|
| id | BIGINT | нет | генерируется БД | PK | ID результата анализа. |
| dialogue_id | BIGINT | нет | нет | FK dialogues.id | FK dialogues.id; один принятый результат на диалог. |
| status | VARCHAR | нет | нет |  | completed — результат согласован; needs_review — неопределённость / сбой анализа. Не бизнес-результат визита. |
| checklist_completed_count | INTEGER | да | нет |  | Число met из ответа LLM, проверенное по возвращённым пунктам. 0 допустим; NULL, если анализа нет. partial не считается выполненным. |
| report | JSONB | нет | нет |  | Полный проверенный TxtAnalysis JSON: result, checklist_for_display, coaching_flags, audit, source_coverage. Не заменяется только текстом выжимки. |
| client_feedback | JSONB | да | нет |  | JSON ClientFeedback: question_ids, answer_ids, answer_quote; NULL — вопрос не обнаружен. Пустой answer_ids и NULL-цитата — вопрос есть, ответа нет. |
| model_name | TEXT | нет | нет |  | ID модели из результата. |
| prompt_version | TEXT | нет | нет |  | Версия промпта из результата. |
| guideline_snapshot | JSONB | нет | нет |  | Полный checklist_config: version и criteria, а не только название версии. |
| created_at | TIMESTAMP WITH TIME ZONE | нет | now() |  | Время сохранения результата; автоматически. Не время визита. |

Ограничения:
- UNIQUE (`dialogue_id`)
- CHECK `status IN ('completed','needs_review')`
- CHECK `checklist_completed_count IS NULL OR checklist_completed_count >= 0`
- CHECK `status <> 'completed' OR checklist_completed_count IS NOT NULL`
- CHECK `jsonb_typeof(client_feedback) = 'object'`
- CHECK `jsonb_typeof(guideline_snapshot) = 'object'`
- CHECK `jsonb_typeof(report) = 'object'`

## analysis_findings

| Столбец | Тип PostgreSQL | NULL | По умолчанию | Ключ | Назначение и допустимые значения |
|---|---|---|---|---|---|
| id | BIGINT | нет | генерируется БД | PK | ID отдельной находки; несколько на диалог допустимы. |
| analysis_id | BIGINT | нет | нет | FK dialogue_analyses.id | FK dialogue_analyses.id; источник находки. |
| kind | VARCHAR | нет | нет |  | manager_error / client_problem; не смешивать ошибку сотрудника и проблему клиента. |
| title | TEXT | нет | нет |  | Название критерия или темы проблемы, непустое. |
| description | TEXT | нет | нет |  | Описание из анализа, не новая генерация при сохранении. |
| recommendation | TEXT | да | нет |  | Рекомендация из отчёта; NULL при отсутствии. Общая рекомендация не приписывается автоматически каждой ошибке. |
| guideline_item | TEXT | да | нет |  | ID пункта методички для manager_error; NULL для проблемы клиента. |
| evidence_ids | JSONB | нет | нет |  | JSON-массив всех ID опорных реплик. [] допустим для отсутствующего действия. |
| evidence_quotes | JSONB | нет | нет |  | JSON-массив {reply_id, role, text}; дословные полные опорные реплики из этого диалога. |
| evidence_basis | VARCHAR | нет | нет |  | explicit_feedback / explicit_statement / absence_in_transcript; источник доказательств. |
| verification_state | VARCHAR | нет | нет |  | unverified — замечание модели; reported — проблема прямо озвучена клиентом. Не означает подтверждение внешних фактов. |

Ограничения:
- CHECK `jsonb_typeof(evidence_ids) = 'array'`
- CHECK `jsonb_typeof(evidence_quotes) = 'array'`
- CHECK `evidence_basis IN ('explicit_feedback','explicit_statement','absence_in_transcript')`
- CHECK `kind IN ('manager_error','client_problem')`
- CHECK `trim(title) <> ''`
- CHECK `verification_state IN ('unverified','reported')`
- Индекс: `CREATE INDEX ix_analysis_findings_analysis_id ON analysis_findings (analysis_id)`

## summary_sources

| Столбец | Тип PostgreSQL | NULL | По умолчанию | Ключ | Назначение и допустимые значения |
|---|---|---|---|---|---|
| summary_id | BIGINT | нет | нет | PK, FK summaries.id | FK summaries.id; часть составного PK. |
| analysis_id | BIGINT | нет | нет | PK, FK dialogue_analyses.id | FK dialogue_analyses.id; часть PK. Точный источник выжимки. |

Ограничения:
- Индекс: `CREATE INDEX ix_summary_sources_analysis_id ON summary_sources (analysis_id)`
