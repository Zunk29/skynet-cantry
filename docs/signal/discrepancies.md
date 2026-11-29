# Реестр расхождений Signal M01

База сверки: `db555146dcbdeb0aafd41aa89262e8c1bd2995e0`, ТЗ редакции 2,
вложение `database.md`; дата 2026-11-29. Приложенные документы сохраняются
как исходники, изменения решений записываются здесь, не внутри снимков.

| ID | Точное место / расхождение | Влияние и решение |
|---|---|---|
| D01 | `database.md:3`, ТЗ §1/§10 ссылаются на `src/skynet_llm/db.py`; в базе файла нет. | Вложение — целевая схема восьми таблиц, а не доказательство наличия моделей. Этап 1 без SQL, миграций и новых таблиц; адаптер PostgreSQL заблокирован до сверки с фактическим кодом. Никаких каскадных удалений. |
| D02 | ТЗ §6/§7 упоминает старые Node и `/api/v1`; доступен собранный `SkyNet-Signal.html`, не исходники сервера. | Новые правила только в Python v2. Не создаём мнимый v1 и не заявляем его совместимость проверенной. Старый viewer/CLI сохраняются отдельно без изменений. |
| D03 | `contracts.py:527` использует `reviewed/awaiting_crm_verification/needs_review`, БД анализа — `completed/needs_review`. | Первые два после полной структурной проверки проецируются в stored completed; CRM всё ещё отдельно! needs_review сохраняется. При отсутствии валидного отчёта нет строки анализа; UI получает import-состояние/not_analyzed. Не изменяем LLM и его статусы. |
| D04 | `presentation.py:37–48`, projection missed: coaching_flags unverified, display может стать unverifiable. | Консервативную проекцию **не исправляем**. Находки строятся только из пригодного проверенного отчёта; техническая неопределённость/фрагмент не превращаются в замечание. При отсутствии безопасного mapping — null quality с reasonCode. Возможное снижение recall честно остаётся ограничением. |
| D05 | В восьми таблицах отсутствуют команды, членство, выезды, назначения и события CRM/биллинга (§2.2). | Это отдельные детерминированные источники памяти. Связи только ID и явные workSessionIds; нельзя угадать команду по дате/офису. unavailable даёт null, не ноль. Полностью потерянный справочник команды показывается catalogCoverage=unavailable. |
| D06 | `category/outcome` не определяют clientType и факт подтверждения заявки (§3.3). | clientType=unknown без явного источника. application_created/contract_termination не прибавляют подтверждённые заявки/отключения сами по себе. Счётчики неизвестного типа/исхода/атрибуции входят в Sales.coverage. |
| D07 | §6.1 не содержит discovery аккаунтов/назначений/сессий и retry, необходимых UI. | Согласованные дополнения: GET demo/accounts, work-sessions, assignments, managers, mobile-offices; POST imports/{id}/retry; weekly finalize. Политика области применяется ко всем спискам. Нет backend реализации в M01. |
| D08 | §6.2 не задаёт тему/номер, label критерия и недоступность сводки по правам. | Добавлены nullable number/topic, обязательный label, nullable Quality.reasonCode и SummaryAvailability отдельно от статуса хранения. Недоступная сводка целиком null, даже если часть исходных диалогов разрешена. |
| D09 | Demo auth/имя cookie отсутствуют в деталях ТЗ. | POST {accountId}; GET demo/accounts -> {items,nextCursor}; cookie signal_session. Только учебные supervisor/manager-1…manager-24; сервер выставляет роль и область. Ответ Me без токена. |
| D10 | FastAPI по умолчанию генерирует 422 с HTTPValidationError. | Контракт v2 требует ErrorResponse. M08 должен установить обработчик: 400 для фильтра, 422 для содержимого, остальные ошибки по YAML. Static/runtime OpenAPI сравнить до приёмки. |
| D11 | JSON Schema не выражает все доменные/межполевые инварианты автоматически. | DTO проверяет сочетание категории/исхода, timezone, точные цитаты, nullable-конверсии и состояние сводки. Авторизация, источник факта, полнота snapshot, signed BIGINT range адаптера, атомарность и календарные ключи — проверки сервисов и будущего адаптера, не обещания схемы. |

## Сопоставление восьми таблиц с публичными DTO

| Таблица | Проекция / сохранение |
|---|---|
| locations | Location: settlement → name; district null сохранён |
| managers | Manager; Me.managerId от серверного аккаунта, external_id не публикуется |
| work_sessions | WorkSession/WorkSessionListItem; manager/location наследование на сервере |
| dialogues | DialogueListItem/DialogueReview; нормализованные Reply и строки ID; transcript сохраняется внутренним хранилищем |
| dialogue_analyses | analysisStatus/checklist; полный TxtAnalysis/report, ClientFeedback, model/prompt metadata и guideline snapshot сохраняются внутри, не заменяются экранной проекцией |
| analysis_findings | Finding/Evidence; kind и evidenceBasis/verificationState без расширения enum |
| summaries | SummaryJob + DailySummary/WeeklySummary; coverage отдельно от SummaryStatus; ошибку выдаём безопасно |
| summary_sources | Не отдельный публичный endpoint; источник проверки области и атомарного снимка. WeeklySummary.analysisIds только из разрешённого снимка |

Сырые модели хранения не являются HTTP DTO. Это позволяет сохранить полные
снимки и метаданные без публичного `dict[Any]` и без утечек лишних полей.
