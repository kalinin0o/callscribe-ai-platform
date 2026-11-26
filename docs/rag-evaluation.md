# RAG Evals v1

Независимый offline-модуль: `backend/app/modules/knowledge/evaluation/`.
Production Retrieval v2, chunking, reranker, RAG и frontend не изменены.

```text
evaluation/
  __init__.py
  __main__.py   # CLI, доступ к существующим сервисам
  auto.py       # trusted local discovery и SHA-256 pins
  models.py     # Pydantic dataset и document mapping
  oilon.json    # пять контрольных вопросов
  scoring.py   # нормализация и детерминированные метрики
  runner.py    # последовательный запуск, безопасный отчёт
```

## Запуск одной командой через Docker Compose

После обновления кода **один раз** применить новый backend image и bind mount:

```powershell
Set-Location C:\path\to\callscribe_2.0
docker compose up -d --build --no-deps backend
```

Обычный запуск из корня проекта, без ID, браузера и mapping-файлов:

```powershell
docker compose exec backend python -m app.modules.knowledge.evaluation --auto --knowledge-name "горелки"
```

Генерация включается только явно:

```powershell
docker compose exec backend python -m app.modules.knowledge.evaluation --auto --knowledge-name "горелки" --mode rag
```

Первый запуск после применения изменений не требует дополнительных перезапусков.
`retrieval-only` всё ещё выполняет локальные embeddings, но не генерацию LLM.
Разработчик запускает CLI внутри доверенного контейнера с существующим доступом к
MongoDB. Это не новый публичный endpoint и не аутентификация от имени HTTP-клиента.

База ищется по **точному** имени среди active. Её workspace и owner определяются
из MongoDB; существование пользователя проверяется без чтения хеша пароля.
Затем используются прежние owner-scoping и `require_base`. Если имя неоднозначно,
CLI остановится со списком и предложит `--workspace-name "Название"`,
`--owner-email "developer@example.invalid"` либо интерактивный `--choose`.
Два одноимённых workspace можно дополнительно разделить по owner-email.

PDF определяется **по содержимому**, а не похожему имени файла: в первых двух
страницах должны быть оба точных обозначения KP-250 T / KP-280 T и признак
инструкции; в первых восьми — Oilon. Используется существующая нормализация
технических обозначений, которая не объединяет RP/KP или T/M. Проверка не ищет
эталонные мощности и не оптимизирует подбор документа по score/успеху eval.
Чтение ограничено восемью страницами, 200 000 символов на страницу и размером
`MAX_UPLOAD_BYTES`. Сканированные/необычно оформленные инструкции могут потребовать
ручного выбора. Это проверка идентичности инструкции, а не доказательство правильной
редакции или эталонных ответов.

Если кандидатов несколько или автоматическое распознавание не удалось:

```powershell
docker compose exec backend python -m app.modules.knowledge.evaluation --auto --knowledge-name "горелки" --choose
```

CLI покажет имена и SHA-256, предложит номер. Нужен интерактивный terminal; не
добавляйте `-T` при `--choose`. Неинтерактивная альтернатива — один раз указать
`--document-name "точное имя.pdf"`, при совпадении имён добавить
`--document-sha256 HEX_SHA256_64`. Такой выбор — явное подтверждение разработчика;
содержимое документа не выдаётся за автоматически проверенную разметку.
Дубликаты с одинаковыми именами и SHA-256 требуют удалить лишний дубликат через UI
или загрузить нужный файл с другим именем; случайный выбор запрещён.

Успешно разрешённый выбор (имя + SHA-256) сохраняется в
`evaluation_reports/.document-bindings/`, отдельно для базы и версии датасета.
Последующие простые команды используют этот pin и повторно проверяют оригинал.
При смене файла/исчезновении индекса CLI остановится, не подменяя PDF другим.
`--choose` или точные `--document-*` позволяют явно обновить локальную привязку.
Режим `--auto --document-map PATH` также поддерживается; в нём старый mapping
имеет приоритет над автоопределением. Для другого датасета используйте явный mapping.

Отчёты записываются через bind mount `./evaluation_reports:/app/evaluation_reports`
и доступны в Windows: `callscribe_2.0\evaluation_reports\`. API/worker не используют
эту папку для пользовательских документов. Отчёты не перезаписываются, повторяющийся
`--output` отклоняется **до** запуска evaluation. `--reports-dir` меняет каталог
отчётов/локальных pins; в Docker выбирайте путь внутри постоянного mount.
Привязки и отчёты уже исключены из Git. На Linux-хосте bind-каталог должен быть
доступен для записи UID 10001; Dockerfile создаёт каталог с этим владельцем в image.
На Windows обычно используется управление доступом Docker Desktop.

Пример формата вывода (условные числа, **не реальный прогон**):

```text
RAG Evaluation
Knowledge Base: горелки
Mode: retrieval-only
Questions: 5
Reviewed retrieval questions: 3
Hit@5: 0.6667
MRR@5: 0.5000
Errors: 0
Report: evaluation_reports/20261126T000000000000Z.json
kp250-burner-power: PASS [retrieval only; LLM answer not evaluated]
kp280-burner-power: FAIL [retrieval only; LLM answer not evaluated]
kp250-fuel: NOT_REVIEWED [retrieval only; LLM answer not evaluated]
kp250-motor-power: PASS [retrieval only; LLM answer not evaluated]
kp250-missing-mac: NOT_REVIEWED [retrieval only; LLM answer not evaluated]
```

`PASS` в retrieval-only означает только попадание размеченной страницы в top-5,
а не корректность ответа LLM. `NOT_REVIEWED` — недостаточная проверенная разметка;
`ERROR` имеет приоритет над остальными статусами. В rag PASS относится к прежним
детерминированным answer checks и не является фактической верификацией.

## Разметка

Стабильный ключ `oilon-kp-250-280-t-manual` обозначает одну проверенную редакцию
инструкции. Он не является Mongo ID, именем чанка или локальным путём.
Три подтверждённых source-label: физическая страница PDF **7** (печатная 4),
диапазоны KP-250 T / KP-280 T и мощность двигателя. Топливо дано пользователем,
его страница не проверена: `expected_page=null`, `reviewed=false`.
Вопрос о MAC-адресе — предварительный негативный контроль; отсутствие параметра
во всём корпусе необходимо подтвердить вручную перед `reviewed=true`.
Никакие новые страницы или эталоны для других документов не придуманы.

Для прежнего явного режима (без `--auto`) создать локальный `evaluation-document-map.json` в корне проекта:

```json
{
  "oilon-kp-250-280-t-manual": {
    "filename": "ТОЧНОЕ ИМЯ УЖЕ ЗАГРУЖЕННОЙ ИНСТРУКЦИИ.pdf"
  }
}
```

Filename сопоставляется точно, только среди индексированных документов выбранной
workspace/base. При неоднозначности запуск прерывается. Файл оригинала хешируется
SHA-256 потоково, read-only. Скопируйте SHA-256 из первого отчёта в optional поле
`sha256` mapping-файла: следующие запуски проверят ту же редакцию PDF.
Даже без pin фактический hash всегда присутствует в отчёте. Переименование PDF
требует обновить mapping; стабильный ключ и dataset не меняются. Повторно
загруженный документ с новым Mongo ID сопоставляется по тому же имени/hash.

## Прежний явный CLI (совместимость)

CLI предназначен для доверенного локального оператора с доступом к MongoDB;
это не публичный API. В явном режиме укажите существующий owner ID. Перед чтением файлов и
поиском выполняется production-проверка принадлежности workspace/base.
Конфигурация подключения берётся из существующего Settings/.env. Не передавайте
пароли в аргументах и не добавляйте локальный mapping/отчёты в Git.

Из корня проекта (контейнеры не пересобирать):

```powershell
Push-Location backend
.\.venv\Scripts\python.exe -m app.modules.knowledge.evaluation --workspace-id WORKSPACE_ID --knowledge-id KNOWLEDGE_ID --owner-id OWNER_ID --document-map ..\evaluation-document-map.json --output evaluation_reports\retrieval.json

# Только явно выбранный rag включает генерацию локальной qwen2.5:7b:
.\.venv\Scripts\python.exe -m app.modules.knowledge.evaluation --mode rag --workspace-id WORKSPACE_ID --knowledge-id KNOWLEDGE_ID --owner-id OWNER_ID --document-map ..\evaluation-document-map.json --output evaluation_reports\rag.json
Pop-Location
```

Default `--mode retrieval-only` не создаёт LLM chain, но выполняет реальное
локальное embedding запроса через существующий Ollama EmbeddingProvider и Qdrant.
Нужны доступные из окружения CLI MongoDB, Qdrant и Ollama (Docker DNS-имена из
контейнера не обязательно доступны с Windows). При необходимости задать только
адреса сервисов в PowerShell на время запуска, например `QDRANT_URL` и
`OLLAMA_BASE_URL`; секреты не печатать и пользовательский `.env` не переписывать.

Опционально `--dataset PATH` загружает другой вручную проверенный JSON того же
формата. `--output` не перезаписывает существующий отчёт. Без него создаётся
уникальное UTC-имя в `evaluation_reports`. Exit codes: 0 — запуск завершён без
технических ошибок (даже если quality checks не пройдены), 1 — ошибки отдельных
запросов, 2 — ошибка настройки/доступа/записи отчёта. Ошибки сохраняются без сырых
сообщений SDK. Нет автоматических повторов и параллельной генерации.

## Pipeline и отчёт

Retrieval-only вызывает ровно существующий `KnowledgeService.search(top_k=5)`.
RAG вызывает существующий `RAGService.ask`; прозрачный observer сохраняет выдачу
того поиска, который RAG уже выполнил. Второго поиска/embedding на вопрос нет.
Вызов RAG ограничен существующим общим timeout, retrieval — timeout поиска.
Ollama/Qdrant ошибки и timeout одного вопроса не останавливают остальные.

Отчёт содержит UTC start/finish, hash/version датасета, конфигурацию candidate
pool/top_k/timeouts, LLM/embedding model, параметры контекста/prompt version,
версии SDK, хеши документов/поколений индекса, результаты и метрики. Тексты
исходных чанков и runtime UUID не сохраняются. В `rag` сохраняется сам ответ
(необходим для оценки); он может цитировать часть документа, поэтому отчёты
остаются локальными. Для повторения сравнивать hash датасета/PDF, поколение
индекса, параметры, SDK и Git-коммит: локальная LLM не гарантирует побитовую
детерминированность даже при temperature=0.

[Пример JSON](rag-evaluation-example.json) сгенерирован на fake retrieval,
**не является измерением качества реальных 19 PDF**. Поле `example` это явно
указывает. Реальных Ollama/Qdrant запросов при разработке не было.

## Метрики и ограничения

- Релевантность = точный стабильный документ + физическая страница, не ключевые
  слова. Страница — один gold-источник, содержащий несколько возможных чанков.
- Hit@5 = Recall@5 для одного gold-источника. MRR@5 — обратная позиция первого
  такого источника в top-5, промах/ошибка поиска = 0. Ошибка генерации не портит
  уже успешно измеренный retrieval.
- Суммарное количество релевантных чанков и средняя первая позиция (только среди
  попаданий) выводятся отдельно. Это не recall всех релевантных чанков корпуса.
- Подтверждённые retrieval-метрики включают только reviewed positive с известной
  страницей. Топливо и негативный контроль имеют предварительные answer checks;
  confirmed pass rate их исключает. Негативные вопросы не входят в retrieval recall.
- Ответы проверяются по нормализованным значениям/единицам, ожидаемому документу
  и странице, флагу отказа, эвристике motor/burner. Все цитируемые источники должны
  соответствовать размеченному источнику; дополнительные неразмеченные страницы
  могут дать ложный fail. Проверки языка не выполняют полноценный смысловой анализ.
- Обнаруживаются ошибочные диапазоны/числа, подмена мощности двигателя и горелки,
  неверные источники. Совпадение текста/значений **не доказывает entailment**,
  отсутствие выдуманных утверждений или фактическую правильность.
- Чтобы расширить набор до 30–50 вопросов, вручную проверить ответы, PDF-редакции,
  физические страницы и отрицательные примеры, затем добавить cases, стабильные
  ключи и mapping. Не включать случайные Mongo/chunk IDs или локальные пути.

Целевые тесты:

```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest tests/test_knowledge_evaluation.py tests/test_evaluation_auto.py -q
```
