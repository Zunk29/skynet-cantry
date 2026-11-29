# Database: SQLAlchemy / PostgreSQL

Source of truth: `src/skynet_llm/db.py`. One database, eight tables. `NULL` means unknown/not available, never zero. All foreign keys use NO ACTION; no cascading deletion.

This schema creates a new empty database. It does not migrate the earlier standalone SQL prototype.

## locations

| Column | PostgreSQL type | NULL | Default | Key | Meaning / allowed values |
|---|---|---|---|---|---|
| id | BIGINT | no | generated | PK | Внутренний ID территории. |
| settlement | TEXT | no | - |  | Непустое название населённого пункта; ввод менеджера. |
| district | TEXT | yes | - |  | Район; NULL, если не указан. Это место офиса, не адрес клиента. |

Constraints:
- `trim(settlement) <> ''`

## managers

| Column | PostgreSQL type | NULL | Default | Key | Meaning / allowed values |
|---|---|---|---|---|---|
| id | BIGINT | no | generated | PK | Внутренний ID менеджера; генерируется БД. |
| external_id | VARCHAR | yes | - |  | ID учётной записи во внешнем сервисе; NULL, если ещё не связан. |
| name | TEXT | no | - |  | Непустое отображаемое имя менеджера. |
| is_active | BOOLEAN | no | true |  | true — работает; false — отключён, история сохраняется. |

Constraints:
- `trim(name) <> ''`
- UNIQUE (external_id)

## summaries

| Column | PostgreSQL type | NULL | Default | Key | Meaning / allowed values |
|---|---|---|---|---|---|
| id | BIGINT | no | generated | PK | ID ежедневной / еженедельной выжимки. |
| type | VARCHAR | no | - |  | manager_daily / location_weekly. |
| manager_id | BIGINT | yes | - |  FK managers.id | FK managers.id; обязателен только для manager_daily, иначе NULL. |
| location_id | BIGINT | yes | - |  FK locations.id | FK locations.id; обязателен только для location_weekly, иначе NULL. |
| period_start | TIMESTAMP WITH TIME ZONE | no | - |  | Включённое начало периода, граница календаря Europe/Moscow. |
| period_end | TIMESTAMP WITH TIME ZONE | no | - |  | Исключённый конец периода, больше начала. Фильтрация по occurred_at. |
| status | VARCHAR | no | - |  | pending / processing / completed / failed. |
| content | JSONB | yes | - |  | JSON-объект результата LLM-выжимки; обязателен для completed, иначе может быть NULL. |
| model_name | TEXT | no | - |  | ID модели выжимки. |
| prompt_version | TEXT | no | - |  | Версия промпта выжимки. |
| created_at | TIMESTAMP WITH TIME ZONE | no | now() |  | Время создания задания, автоматически. |
| completed_at | TIMESTAMP WITH TIME ZONE | yes | - |  | Время завершения; обязательно для completed, иначе NULL. |
| error_message | TEXT | yes | - |  | Описание ошибки без секретов; обязательно для failed. |

Constraints:
- `status IN ('pending','processing','completed','failed')`
- `type IN ('manager_daily','location_weekly')`
- `status <> 'failed' OR error_message IS NOT NULL`
- UNIQUE (type, location_id, period_start, period_end)
- `period_end > period_start`
- UNIQUE (type, manager_id, period_start, period_end)
- `(type='manager_daily' AND manager_id IS NOT NULL AND location_id IS NULL) OR (type='location_weekly' AND location_id IS NOT NULL AND manager_id IS NULL)`
- `status <> 'completed' OR (content IS NOT NULL AND completed_at IS NOT NULL)`

## work_sessions

| Column | PostgreSQL type | NULL | Default | Key | Meaning / allowed values |
|---|---|---|---|---|---|
| id | BIGINT | no | generated | PK | ID работы менеджера в конкретном месте. |
| manager_id | BIGINT | no | - |  FK managers.id | FK managers.id; менеджер этой сессии. |
| location_id | BIGINT | no | - |  FK locations.id | FK locations.id; территория сессии. |
| mobile_office_id | TEXT | no | - |  | Непустой код мобильного офиса из настроек сервиса. |
| started_at | TIMESTAMP WITH TIME ZONE | no | - |  | Начало сессии; datetime с часовым поясом. |
| ended_at | TIMESTAMP WITH TIME ZONE | yes | - |  | Конец сессии >= начала; NULL, пока открыта. |

Constraints:
- `ended_at IS NULL OR ended_at >= started_at`
- `trim(mobile_office_id) <> ''`

## dialogues

| Column | PostgreSQL type | NULL | Default | Key | Meaning / allowed values |
|---|---|---|---|---|---|
| id | BIGINT | no | generated | PK | ID одного визита / диалога. |
| work_session_id | BIGINT | no | - |  FK work_sessions.id | FK work_sessions.id; фиксирует менеджера и место визита. |
| source_message_id | TEXT | no | - |  | Непустой уникальный ключ исходного диалога, с префиксом источника. Повторная доставка не создаёт копию. |
| occurred_at | TIMESTAMP WITH TIME ZONE | no | - |  | Время визита от источника; не время анализа. Обязателен часовой пояс. |
| received_at | TIMESTAMP WITH TIME ZONE | no | now() |  | Время сохранения в БД; автоматически. |
| category | VARCHAR | yes | - |  | green / gray / red; категория источника, если передана, иначе маршрута. NULL до установления категории. |
| outcome | VARCHAR | no | - |  | application_created / application_declined / contract_termination / other / undetermined. Расторжение означает тип обращения, не подтверждение CRM. |
| external_client_id | TEXT | yes | - |  | Внешний ID клиента; NULL, если неизвестен. Не генерируется LLM. |
| external_application_id | TEXT | yes | - |  | Подтверждённый внешний ID заявки от источника; NULL без него. Не равен номеру, извлечённому из речи. |
| transcript | TEXT | no | - |  | Непустой исходный текст с разделением на спикеров; сохраняется без пересказа. |
| replies | JSONB | no | - |  | JSON-массив нормализованных реплик: id, role, text, start_ms, end_ms. ID сохраняют связь с цитатами. |

Constraints:
- `outcome IN ('application_created','application_declined','contract_termination','other','undetermined')`
- `trim(source_message_id) <> '' AND trim(transcript) <> ''`
- `outcome = 'undetermined' OR (category = 'green' AND outcome = 'application_created') OR (category = 'gray' AND outcome = 'other') OR (category = 'red' AND outcome IN ('application_declined','contract_termination'))`
- `category IS NULL OR category IN ('green','gray','red')`
- UNIQUE (source_message_id)

## dialogue_analyses

| Column | PostgreSQL type | NULL | Default | Key | Meaning / allowed values |
|---|---|---|---|---|---|
| id | BIGINT | no | generated | PK | ID результата анализа. |
| dialogue_id | BIGINT | no | - |  FK dialogues.id | FK dialogues.id; один принятый результат на диалог. |
| status | VARCHAR | no | - |  | completed — результат согласован; needs_review — неопределённость / сбой анализа. Не бизнес-результат визита. |
| checklist_completed_count | INTEGER | yes | - |  | Число met из ответа LLM, проверенное по возвращённым пунктам. 0 допустим; NULL, если анализа нет. partial не считается выполненным. |
| report | JSONB | no | - |  | Полный проверенный TxtAnalysis JSON: result, checklist_for_display, coaching_flags, audit, source_coverage. Не заменяется только текстом выжимки. |
| client_feedback | JSONB | yes | - |  | JSON ClientFeedback: question_ids, answer_ids, answer_quote; NULL — вопрос не обнаружен. Пустой answer_ids и NULL-цитата — вопрос есть, ответа нет. |
| model_name | TEXT | no | - |  | ID модели из результата. |
| prompt_version | TEXT | no | - |  | Версия промпта из результата. |
| guideline_snapshot | JSONB | no | - |  | Полный checklist_config: version и criteria, а не только название версии. |
| created_at | TIMESTAMP WITH TIME ZONE | no | now() |  | Время сохранения результата; автоматически. Не время визита. |

Constraints:
- `status IN ('completed','needs_review')`
- `checklist_completed_count IS NULL OR checklist_completed_count >= 0`
- `status <> 'completed' OR checklist_completed_count IS NOT NULL`
- UNIQUE (dialogue_id)

## analysis_findings

| Column | PostgreSQL type | NULL | Default | Key | Meaning / allowed values |
|---|---|---|---|---|---|
| id | BIGINT | no | generated | PK | ID отдельной находки; несколько на диалог допустимы. |
| analysis_id | BIGINT | no | - |  FK dialogue_analyses.id | FK dialogue_analyses.id; источник находки. |
| kind | VARCHAR | no | - |  | manager_error / client_problem; не смешивать ошибку сотрудника и проблему клиента. |
| title | TEXT | no | - |  | Название критерия или темы проблемы, непустое. |
| description | TEXT | no | - |  | Описание из анализа, не новая генерация при сохранении. |
| recommendation | TEXT | yes | - |  | Рекомендация из отчёта; NULL при отсутствии. Общая рекомендация не приписывается автоматически каждой ошибке. |
| guideline_item | TEXT | yes | - |  | ID пункта методички для manager_error; NULL для проблемы клиента. |
| evidence_ids | JSONB | no | - |  | JSON-массив всех ID опорных реплик. [] допустим для отсутствующего действия. |
| evidence_quotes | JSONB | no | - |  | JSON-массив {reply_id, role, text}; дословные полные опорные реплики из этого диалога. |
| evidence_basis | VARCHAR | no | - |  | explicit_feedback / explicit_statement / absence_in_transcript; источник доказательств. |
| verification_state | VARCHAR | no | - |  | unverified — замечание модели; reported — проблема прямо озвучена клиентом. Не означает подтверждение внешних фактов. |

Constraints:
- `verification_state IN ('unverified','reported')`
- `trim(title) <> ''`
- `evidence_basis IN ('explicit_feedback','explicit_statement','absence_in_transcript')`
- `kind IN ('manager_error','client_problem')`

## summary_sources

| Column | PostgreSQL type | NULL | Default | Key | Meaning / allowed values |
|---|---|---|---|---|---|
| summary_id | BIGINT | no | - | PK FK summaries.id | FK summaries.id; часть составного PK. |
| analysis_id | BIGINT | no | - | PK FK dialogue_analyses.id | FK dialogue_analyses.id; часть PK. Точный источник выжимки. |

Constraints:
