# Dialogue Analytics P0: deadline и настоящий Docker Mock E2E

## Исправление worker

`claim()` задаёт абсолютный deadline. Раньше `execute()` запускал новый локальный
таймер на полный budget, а heartbeat/progress уже проверяли исходный deadline.
При его истечении первым мог завершиться heartbeat с `LeaseLost`: задача оставалась
running до следующего `expire_abandoned`, reservation не освобождался сразу.

Теперь:

- `execute` использует меньший из остатка claim deadline и локального timeout;
  уже истёкшая задача не запускает обработчик.
- `finish_expired` атомарно завершает только running-попытку с тем же claim_token,
  живым lease и истёкшим deadline. Запись допускает только failed, без результата.
- Heartbeat/progress rejection и гонка после завершения handler используют этот
  CAS. Реальная потеря lease/token не позволяет старому worker изменить задачу.
- `finish` проверяет lease и deadline успешного завершения через MongoDB `$$NOW`,
  а не устаревшее клиентское время. `finished_at` записывает MongoDB `$currentDate`.
- Cleanup reservations остаётся прежним: terminal status + persistent flag,
  вызывается consumer и повторяется после перезапуска. Просроченный lease очищает
  координатор `expire_abandoned`; старый worker не получает обхода fencing.

Никаких повторов LLM/автоматического requeue не добавлено. После timeout handler
отменяется. Knowledge consumers и их логика не изменены.

## Применение

Из корня проекта, когда worker не обрабатывает пользовательские анализы/индексацию:

```powershell
docker compose up -d --build --no-deps --wait worker
```

Обновляется только worker. Backend/frontend менять для этого исправления не нужно.
Не используйте down -v. Общий worker обслуживает и Knowledge: не прерывайте его
активные задачи ради smoke-теста.

## Профильные проверки

```powershell
Push-Location backend
$env:CALLSCRIBE_RUN_INTEGRATION='1'
.\.venv\Scripts\python.exe -m pytest tests/test_analyses_integration.py::test_database_timeout_and_cleanup_recovery -q
.\.venv\Scripts\python.exe -m pytest tests/test_worker.py tests/test_analyses_integration.py tests/test_mock_llm.py -q
Pop-Location
```

Integration tests создают только собственные синтетические Mongo namespaces и
не используют реальные LLM. Проверяются deadline-before-start, rejected success,
heartbeat race, изменённый claim_token, истёкший lease и восстановление reservations.
Проверка отстающих часов worker доказывает, что success ограничивает время MongoDB.

## Браузерный Docker Mock E2E

Это отдельный Playwright smoke против **уже запущенного Docker Compose**. Он не
запускает dev frontend, TestClient или worker внутри тестового процесса.

```powershell
Push-Location frontend
pnpm install --frozen-lockfile
pnpm test:e2e:mock
Pop-Location
```

На Windows по умолчанию используется установленный Microsoft Edge в headless
режиме с изолированным временным профилем. Для Chromium/Linux/CI:

```powershell
Push-Location frontend
pnpm exec playwright install chromium
$env:E2E_BROWSER_CHANNEL='chromium'
pnpm test:e2e:mock
Pop-Location
```

Опционально `E2E_BASE_URL` (только localhost/127.0.0.1; default
http://127.0.0.1:5174) и `E2E_PYTHON` (путь к backend .venv python). По умолчанию
backend .venv ищется автоматически для Windows/Linux. Нужны Docker CLI, доступ
к MongoDB по существующему host Settings/.env и актуальный worker image.
Browser downloads — только явная установка Playwright браузера, не LLM-моделей.

Проверки smoke:

1. Docker backend/frontend/MongoDB/worker здоровы; аналитическая очередь свободна.
2. Хеши deployed worker/repository/processor/registry совпадают с checkout,
   имя БД worker соответствует host settings. Устаревший worker отклоняется.
3. Регистрация и вход через браузер, создание workspace через интерфейс.
4. Загрузка генерируемого XLSX с 3 диалогами: yes/no/unknown.
5. Заполнение вопроса и запуск с явными `provider=mock`, `model=mock-v1`.
6. Реальный POST через Nginx → backend → MongoDB queue → отдельный Docker worker.
7. UI polling, отчёт, три строки, категории, проценты и круговая диаграмма.
8. Отдельное чтение MongoDB: задача succeeded, handler=mock-llm, worker_id,
   timestamps, три связанные analysis_results и summary 1/1/1, 33.33% каждого.
9. Reload страницы, повторное открытие сохранённого отчёта; новых analyses нет.

Browser route guard только запрещает non-Mock POST; он **не** подменяет ответы
и пропускает реальные запросы через `route.continue`. Python helper никогда не
импортирует/вызывает AnalysisWorker: он генерирует XLSX, проверяет MongoDB и убирает
синтетические данные. Нет реальных платных запросов, автоматических retry или
скрытого переключения provider. Тест не доказывает смысловое качество LLM.

## Очистка и ограничения

Уникальный account `mock-e2e-<uuid>@example.com`, workspace
`Synthetic Mock E2E <тот же uuid>`, файл `synthetic-mock-e2e.xlsx`.
Перед очисткой проверяются owner и маркеры каждого ресурса. Оригинал/диалоги и
workspace удаляются обычными scoped HTTP API; analysis_results/analyses и аккаунт
удаляются helper только для этого синтетического владельца. Пользовательские
данные, базы/коллекции и Docker volumes не удаляются.

При падении теста только его synthetic Mock jobs переводятся в failed с отзывом
claim_token; затем освобождаются только его reservations. Shared worker не
останавливается. Неожиданные ресурсы приводят к отказу очистки, а не широкому delete.
Пароли случайные, живут только в памяти теста. Trace/video/screenshots выключены;
локальные test-results/playwright-report исключены из Git. При полном отказе
Docker/БД очистка может быть недоступна: синтетические artifacts тогда надо
проверить вручную, не удаляя чужие данные.

Старый `http_analyses_smoke.py` сохранён как legacy local-test smoke. Новый
`pnpm test:e2e:mock` проверяет актуальную классификацию с вопросом и отчётом.

P1-механизмы и дополнительные проверки smoke описаны в [Dialogue Analytics stabilization](dialogue-analytics-stabilization.md).
