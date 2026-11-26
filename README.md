# CallScribe AI Platform

**AI-платформа для транскрибации аудио, аналитики диалогов и работы с документами через RAG и AI-агентов.**

Проект объединяет Python backend, фоновые задачи и React-интерфейс в модульном монолите. Аудио и Excel приводятся к единому формату диалогов; документы становятся источниками семантического поиска, ответов и инструментов LangGraph.

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-TypeScript-3178C6?logo=react)
![MongoDB](https://img.shields.io/badge/MongoDB-47A248?logo=mongodb&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)

![Обзор платформы](docs/screenshots/dashboard.png)

[Возможности](#основные-возможности) · [Архитектура](#архитектура-системы) · [Запуск](#установка-и-запуск) · [Тестирование](#тестирование) · [Ограничения](#ограничения)

## Основные возможности

| Сценарий | Возможности |
| --- | --- |
| Аудиозапись → отчёт | WAV/MP3/M4A, локальное ASR, текст и таймкоды, явная отправка в LLM-анализ |
| Excel → аналитика | Три формата импорта, один вопрос, классификация каждого диалога и агрегированная статистика |
| Документы → знания | PDF/DOCX/TXT/MD, фоновая индексация, локальные embeddings, поиск по конкретной базе |
| Вопрос → ответ с источниками | Retrieval v2, reranking и локальная генерация через LangChain/Ollama |
| Вопрос → действия агента | LangGraph, allowlisted tools, оценка контекста и ограниченный повторный поиск |
| Общая платформа | Регистрация, серверные сессии, workspaces, owner-scoping, история и сохранённые результаты |

Инженерный фокус: атомарные MongoDB-задачи, lease/heartbeat/fencing, идемпотентность, адаптеры моделей, ограниченные бюджеты выполнения, проверяемые схемы результатов, Evals и опциональная наблюдаемость.

## Интерфейс

Скриншоты сделаны в существующем приложении. Показанные значения — примеры запусков, а не измерения производительности или качества моделей. Новые скриншоты транскрибации предоставлены автором как разрешённые к публикации демонстрационные данные.

<details>
<summary>Вход и управление сессией</summary>

![Вход в приложение](docs/screenshots/login.png)

</details>

Остальные экраны приведены рядом с описанием соответствующих модулей.

## Архитектура системы

```mermaid
flowchart LR
    UI["React / TypeScript / Mantine"] --> Proxy["Nginx /api"]
    Proxy --> API["FastAPI: сессии, CSRF, owner scope"]
    API --> DA["Dialogue Analytics"]
    API --> ASR["Transcription"]
    API --> KB["AI Knowledge"]
    API --> RAG["LangChain RAG"]
    API --> Agent["LangGraph Agent"]
    Agent --> Tools["Direct tools / MCP Client"]
    Tools --> MCP["MCP Server: Streamable HTTP"]
    Tools --> KB
    MCP --> KB
    Agent --> RAG
    RAG --> KB
    DA --> Mongo[("MongoDB: задачи и результаты")]
    ASR --> Mongo
    KB --> Mongo
    Mongo --> Worker["Один worker-процесс: отдельные consumers"]
    Worker --> Whisper["faster-whisper / CPU int8"]
    Worker --> LLM["Mock / Ollama / OpenAI / Gemini"]
    Worker --> Index["LlamaIndex: extraction + chunks"]
    Index --> Embed["Ollama: mxbai-embed-large"]
    KB --> Embed
    Embed --> Qdrant[("Qdrant: 1024 / cosine")]
    KB --> Qdrant
    RAG --> Ollama["Ollama: qwen2.5:7b"]
    Agent --> Ollama
    Whisper --> Storage[("Файлы и кэш моделей")]
    Index --> Storage
    RAG -.-> LF["Langfuse: опциональные безопасные метаданные"]
```

Один FastAPI backend и один frontend. Dialogue Analytics, Transcription и AI Knowledge разделяют авторизацию, workspaces и инфраструктуру. Worker обрабатывает MongoDB-задачи без Redis/Celery/RabbitMQ. Долгое ASR выполняется в отдельном управляемом subprocess, не блокируя asyncio.

[Подробная архитектура и граф агента](docs/architecture.md).

## Технологический стек

| Область | Технологии |
| --- | --- |
| Backend | Python 3.12, FastAPI, Pydantic v2, pydantic-settings, PyMongo Async |
| Frontend | React, TypeScript, Vite, Mantine, Nginx |
| Хранение | MongoDB, Qdrant, файловые volumes и bind mounts |
| Аудио | faster-whisper, CTranslate2, PyAV, FFmpeg; CPU/int8 |
| Аналитика | openpyxl, официальный OpenAI SDK, Google GenAI SDK, Ollama SDK |
| Knowledge / AI | LlamaIndex, LangChain, LangGraph, официальный MCP Python SDK |
| Наблюдаемость | Опциональный Langfuse SDK, безопасные метаданные этапов |
| Проверки | pytest, frontend unit/API tests, Playwright, отдельный RAG Evals CLI |
| Развёртывание | Docker Compose; закреплённые Python-зависимости и pnpm lockfile |

## Транскрибация аудио

![Готовая транскрипция аудиозаписи](docs/screenshots/transcription.png)

```text
WAV / MP3 / M4A → фоновая ASR-задача → текст + сегменты start/end
               → явный запуск анализа → существующий LLM pipeline → отчёт
```

- Потоковая загрузка на диск, проверка размера, сигнатуры, контейнера и длительности через FFprobe.
- faster-whisper: `base` или `small`, CPU/int8, русский по умолчанию; выбор языка и автоопределение.
- Статусы `queued / processing / completed / failed`, timeout, lease, heartbeat и ограниченное восстановление прерванных заданий.
- Просмотр сегментов с таймкодами, копирование полного текста, удаление и явный повтор ASR.
- Модель загружается только из локального кэша: скачивание нужно выполнить отдельно.
- Готовый транскрипт становится одним диалогом с таймкодами в метаданных. Повторные запросы защищены Idempotency-Key; LLM не запускается автоматически.

Распознавание настоящего MP3, таймкоды и передача в LLM-анализ проверены автором вручную. **Диаризация не реализована:** роли и отдельные говорящие не определяются.

![Сохранённый отчёт по транскрипту](docs/screenshots/transcription-analysis.png)

[Настройки, API, восстановление и подготовка ASR-модели](docs/transcription.md).

## Dialogue Analytics и LLM-анализ

![Импорт Excel и настройка анализа](docs/screenshots/dialogue-analytics.png)

Загрузка `.xlsx` → предпросмотр → один вопрос → выбор provider/model → фоновый запуск → сохранённый отчёт. Поддерживаемые форматы:

| Формат | Обязательные колонки |
| --- | --- |
| Текст диалога | `УТ`, `Диалог` |
| Реплики | `УТ клиента`, `Реплика`, `Роль` |
| Infinity | `id_infinity_connection`, `role_name`, `text`, `begin_time` |

Infinity группируется по connection ID; сообщения сортируются по времени с сохранением исходного порядка при равных/отсутствующих метках. Нет общего промежуточного CSV.

Каждый диалог анализируется отдельно. Результат проходит Pydantic-валидацию: `yes / no / unknown` и объяснение. Python агрегирует количество и проценты. UI показывает диаграмму, таблицу, прогресс, историю и исходный диалог, пока исходные данные доступны. Фильтры таблицы относятся к текущей серверной странице.

Надёжность: атомарный захват задач, lease/heartbeat/fencing, deadline, лимиты активных задач и preflight. Idempotency-Key защищает создание; частичные результаты доступны, продолжение выполняется явно с пропуском подтверждённых результатов. Неопределённый внешний вызов требует отдельного подтверждения: exactly-once для внешнего LLM не гарантируется.

[Стабилизация анализа](docs/dialogue-analytics-stabilization.md) · [Docker Mock E2E](docs/dialogue-analytics-smoke.md).

## AI Knowledge и RAG

![Документы базы знаний](docs/screenshots/knowledge-base.png)

Документы PDF/DOCX/TXT/MD хранятся как оригинальные файлы; MongoDB содержит метаданные и состояния. Worker извлекает текст и разбивает его через LlamaIndex, создаёт локальные embeddings `mxbai-embed-large` и записывает в Qdrant векторы размерности 1024 с cosine distance. Повторная индексация заменяет данные, удаление документов удаляет связанные векторы.

**Retrieval v2:** embedding вопроса → расширенный пул кандидатов Qdrant → rule-based reranking → top_k с исходными similarity scores. Reranker учитывает технические обозначения моделей, запрашиваемый параметр и единицы измерения. Фильтры workspace/base обязательны; удалённые и неиндексированные документы исключаются.

**RAG:** существующий retrieval → ограниченный контекст со стабильными ID фрагментов → LangChain/локальная Ollama → структурированный ответ и источники. При отсутствии фрагментов LLM не вызывается. Неизвестные ID источников не выдаются. Название документа, страница и текст фрагмента доступны пользователю.

Документы считаются недоверенным контекстом. Prompt запрещает следовать инструкциям внутри них. Ссылка на существующий источник **не гарантирует правильность технического ответа**. PDF без извлекаемого текста требуют OCR, который пока не реализован.

[Опциональная Langfuse Observability](docs/langfuse-observability.md): этапы embedding/search/reranking/context/generation объединяются trace ID; полные документы, секреты и данные авторизации не передаются. Сбой мониторинга не должен ломать RAG.

## AI-агенты: LangGraph, tool calling, MCP

![Ответ агента и использованные источники](docs/screenshots/ai-agent.png)

LangGraph управляет маршрутизацией, allowlisted инструментами, оценкой контекста, уточнением запроса и генерацией через существующий RAG. Число поисков и время работы ограничены; интерфейс показывает безопасные названия действий и источники.

Официальный MCP SDK предоставляет сервер **Streamable HTTP** внутри FastAPI и клиент агента с `initialize`, `tools/list`, `tools/call`. Инструменты: `search_knowledge`, `list_knowledge_documents`, `get_document_info`. Бизнес-логика поиска переиспользуется.

По умолчанию транспорт `direct`. Для MCP: `MCP_ENABLED=true`, `AGENT_TOOL_TRANSPORT=mcp`. Это закрытый внутренний режим с серверным пользовательским контекстом; полноценная OAuth-авторизация произвольных внешних клиентов не реализована. Ошибка авторизации не вызывает автоматический direct fallback.

[LangGraph](docs/langgraph-agent.md) · [MCP и протокольная проверка](docs/mcp-integration.md).

## LLM-провайдеры

| Провайдер | Назначение и условия |
| --- | --- |
| Mock | Проверка аналитического pipeline без API-ключей; результаты тестовые |
| Ollama | Локальный анализ; обнаружение установленных моделей, исключение embedding-only моделей |
| OpenAI | Официальный SDK, ключ и разрешённая модель; внешние платные запросы |
| Gemini | Google GenAI SDK, ключ и разрешённая модель; возможные внешние платные запросы |

Для новых анализов provider/model выбираются в интерфейсе, сохраняются в задаче и используются worker. Каталог приходит из `GET /llm/models`; наличие ключа не доказывает доступность модели. `LLM_PROVIDER_MOCK` сохранён для legacy-совместимости и не переопределяет выбранный провайдер новой задачи. Автоматические повторы платных запросов отключены.

RAG и агент используют локальную Ollama; ASR — отдельный faster-whisper adapter.

## Установка и запуск

Нужны Docker Desktop с Linux containers и Docker Compose v2. Команды ниже — PowerShell из корня проекта. Для разработки вне Docker: Python 3.12, Node.js 24, pnpm 11.25.0.

```powershell
git clone https://github.com/kalinin0o/callscribe-ai-platform.git
cd callscribe-ai-platform
if (!(Test-Path .env)) { Copy-Item .env.example .env }
New-Item -ItemType Directory -Force knowledge_storage, evaluation_reports | Out-Null
notepad .env
```

Задайте собственный длинный случайный **URL-safe `MONGO_PASSWORD`**. API-ключи можно оставить пустыми для Mock. Не перезаписывайте существующий `.env`. Учётная запись MongoDB создаётся при первом запуске с новым volume: изменение `.env` само по себе не меняет пароль существующей БД.

```powershell
docker compose config --quiet
docker compose up --build -d --wait
docker compose ps
Invoke-RestMethod http://127.0.0.1:8001/health
Invoke-RestMethod http://127.0.0.1:5174/api/health
```

Запускаются frontend, backend, worker, MongoDB и Qdrant. Приложение: [localhost:5174](http://127.0.0.1:5174); OpenAPI: [localhost:8001/docs](http://127.0.0.1:8001/docs). MongoDB — `127.0.0.1:27018`, Qdrant — `127.0.0.1:6333`; порты опубликованы только на loopback.

Первый сценарий без платных API: зарегистрироваться → создать workspace → загрузить Excel → выбрать Mock → задать вопрос → открыть отчёт.

**Локальные модели Ollama** подготавливаются вручную на хосте:

```powershell
ollama list
# Только если нужны и ещё не установлены: команды скачивают модели.
ollama pull qwen2.5:7b
ollama pull mxbai-embed-large
```

Для Docker Desktop на Windows: `OLLAMA_BASE_URL=http://host.docker.internal:11434`. `localhost` внутри контейнера относится к самому контейнеру. Обеспечьте доступ из Docker, не открывая Ollama в публичную сеть. Для другого Docker-хоста требуется соответствующая сетевая настройка.

**ASR-модель** подготавливается отдельно, также вручную (команда скачивает модель):

```powershell
docker compose exec worker python -c "from faster_whisper import WhisperModel; from app.config import Settings; s=Settings(); WhisperModel(s.asr_model, device='cpu', compute_type='int8', download_root=str(s.asr_model_cache))"
```

Кэш `asr_models` и аудио `audio_storage` сохраняются в Docker volumes; GPU не нужен. На Linux обеспечьте UID 10001 права записи в `knowledge_storage/` и `evaluation_reports/`.

После изменения кода/зависимостей или `.env` дождитесь завершения активных задач и примените обновление:

```powershell
docker compose up -d --build --force-recreate --no-deps --wait backend worker frontend
```

Пересоздание frontend обновляет адрес backend у Nginx. Для остановки: `docker compose down` **без `-v`**, чтобы сохранить данные.

## Конфигурация

Полный список: [.env.example](.env.example). Настройки загружаются через Pydantic Settings; реальный `.env` не отслеживается Git.

| Группа | Основные переменные |
| --- | --- |
| MongoDB и порты | `MONGO_USERNAME`, `MONGO_PASSWORD`, `MONGO_DATABASE`, `MONGODB_URI`, `MONGODB_DATABASE`, `FRONTEND_PORT`, `BACKEND_PORT` |
| Сессии и CSRF | `SESSION_COOKIE_SECURE`, `SESSION_COOKIE_SAMESITE`, `SESSION_LIFETIME_SECONDS`, `CSRF_ALLOWED_ORIGINS` |
| ASR | `ASR_MODEL`, `ASR_LANGUAGE`, `ASR_CPU_THREADS`, `ASR_TIMEOUT_SECONDS`, `ASR_MODEL_CACHE`, `MAX_AUDIO_UPLOAD_BYTES`, `MAX_AUDIO_DURATION_SECONDS` |
| Аналитика | `ANALYSIS_TIMEOUT_SECONDS`, `ANALYSIS_MAX_ACTIVE_PER_USER`, `ANALYSIS_MAX_DIALOGUES`, `WORKER_LEASE_SECONDS`, `WORKER_HEARTBEAT_SECONDS` |
| Облачные модели | `OPENAI_API_KEY`, `OPENAI_MODEL`, `GEMINI_API_KEY`, `LLM_TIMEOUT_SECONDS` |
| Ollama | `OLLAMA_BASE_URL`, `OLLAMA_NUM_CTX`, `OLLAMA_TIMEOUT_SECONDS` |
| Индексация и retrieval | `QDRANT_URL`, `QDRANT_COLLECTION`, `EMBEDDING_MODEL`, `KNOWLEDGE_CHUNK_SIZE`, `KNOWLEDGE_CHUNK_OVERLAP`, `KNOWLEDGE_SEARCH_CANDIDATES` |
| RAG / агент / MCP | `RAG_MODEL`, `RAG_MAX_CONTEXT_CHARS`, `AGENT_REQUEST_TIMEOUT_SECONDS`, `MCP_ENABLED`, `AGENT_TOOL_TRANSPORT` |
| Наблюдаемость | `LANGFUSE_ENABLED=false`, `LANGFUSE_BASE_URL`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` |

Временный alias `GEMENI_API_KEY` поддерживается, но предпочтительно `GEMINI_API_KEY`. Для HTTPS включите Secure-cookie и настройте точные CSRF origins. Не публикуйте credentials, cookie, загруженные данные и локальные модели.

## Тестирование

Проверки разделены на unit, opt-in MongoDB integration и browser smoke. ASR/LLM в тестах подменяются, кроме отдельного теста реального декодера синтетического WAV без модели. Модели автоматически не скачиваются; платные API не нужны.

```powershell
py -3.12 -m venv backend/.venv
backend/.venv/Scripts/python.exe -m pip install -r backend/requirements-dev.lock
backend/.venv/Scripts/python.exe -m pytest backend/tests/test_transcription.py -q
# Для MongoDB integration используйте отдельное тестовое окружение/локальную БД:
$env:CALLSCRIBE_RUN_INTEGRATION='1'
backend/.venv/Scripts/python.exe -m pytest backend/tests/test_transcription.py backend/tests/test_analyses_integration.py -q
```

Frontend (из `frontend/`):

```powershell
pnpm install --frozen-lockfile
pnpm typecheck
pnpm build
node --test tests/transcription.test.mjs tests/analysis-results.test.mjs tests/llm-selection.test.mjs
pnpm test:e2e:mock
```

Для браузерных проверок нужен поддерживаемый Playwright браузер; Windows-конфигурация по умолчанию использует Edge. Docker Mock E2E требует запущенные актуальные сервисы и свободную очередь, создаёт синтетические данные.

**RAG Evals** — отдельный CLI поверх рабочего Retrieval v2. По умолчанию только retrieval, без генерации LLM:

```powershell
docker compose exec backend python -m app.modules.knowledge.evaluation --auto --knowledge-name "горелки"
# Только при осознанном запуске локальной генерации:
docker compose exec backend python -m app.modules.knowledge.evaluation --auto --knowledge-name "горелки" --mode rag
```

Нужны собственная база с индексированными документами и однозначное сопоставление с датасетом. Документы не включены в репозиторий. Отчёты сохраняются в `evaluation_reports/`; Hit@5/MRR относятся к размеченным источникам и не доказывают фактическую правильность ответа. [Инструкция Evals](docs/rag-evaluation.md).

Результаты текущего запуска проверок и список файлов для публикации хранятся в отдельном локальном отчёте подготовки; в README нет вымышленных показателей или обещаний production-нагрузки.

## Ограничения

- Это портфельный MVP с локальным Docker-запуском; HA, production-нагрузка и SLA не заявлены.
- Нет диаризации, OCR, streaming, постоянной памяти агента и OAuth для произвольных внешних MCP-клиентов.
- Dialogue Analytics поддерживает один вопрос и классификацию `yes / no / unknown`; свободный вопрос не превращает контракт в универсальную схему отчётов.
- ASR и LLM могут ошибаться. CPU ASR может быть медленным; контекст локальных моделей и память ограничены.
- Наличие source ID не означает проверку каждого утверждения RAG. Evals требуют ручной разметки и расширения датасета.
- Exactly-once внешнего LLM-вызова при потере подтверждения не гарантируется; неопределённые повторы требуют явного решения пользователя.
- Для публикации развёрнутого приложения нужны HTTPS, корректные cookie/origins, сетевые ограничения, резервное копирование и управление секретами.

## Структура проекта

```text
backend/app/
  infrastructure/                 # MongoDB, файлы, LLM/embeddings, observability
  modules/
    auth/                         # сессии и CSRF
    workspaces/                   # owner-scoped ресурсы
    files/                        # Excel и нормализованные диалоги
    analyses/                     # задания, результаты и продолжение
    transcription/                # аудио, ASR и адаптер в аналитику
    knowledge/                    # документы, indexing, search и RAG
      agent/                      # LangGraph и инструменты
      evaluation/                 # dataset, runner и CLI Evals
  worker.py                       # consumers фоновых задач
backend/tests/
frontend/src/                     # React UI и API-клиенты
frontend/tests/
frontend/e2e/
docs/                             # архитектура, инструкции и скриншоты
compose.yaml
```

Автор: [kalinin0o](https://github.com/kalinin0o).
