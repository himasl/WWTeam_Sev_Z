# Отчёт о кроссплатформенной совместимости

## Поддерживаемые версии

- Python: 3.11–3.12.
- Node.js: 24 LTS.
- Браузеры для Playwright: Chromium.
- Docker: Compose V2 с именованным volume для состояния приложения.

## Найденные причины несовместимости

- Документация жёстко указывала macOS-путь `.venv/bin/python`, который недействителен в Windows.
- Старые Playwright-конфигурации использовали Unix-конструкции `&&`, кавычки shell и переменную `${ZAVOZ_PYTHON:-python}`.
- Демонстрационные скрипты использовали `/tmp`, `/usr/bin/curl`, Unix-только активаторы и `/tmp/zavoz-video-work`.
- Vite-прокси всегда указывал только на `127.0.0.1`, поэтому контейнерный backend недоступен через имя фронтенда.
- Для запуска и остановки Windows не существовало единых `.bat`/`.ps1`-команд.
- В репозитории отсутствовала матрица CI для Windows, macOS и Linux.

## Исправления

- Добавлены `setup.bat`, `start.bat`, `stop.bat` и соответствующие PowerShell-скрипты.
- Добавлены macOS/Linux `setup.sh`, `start.sh`, `stop.sh`.
- Скрипты создают `.venv`, устанавливают зависимости, сохраняют роли и SQLite-базу в `.local/stage7`.
- Запуск проверяет порты и готовность backend/frontend, повторный запуск открывает уже работающий продукт и не удаляет данные.
- Добавлена поддержка `ZAVOZ_BACKEND_HOST` в Vite-прокси.
- Playwright backend runner переведён на Node.js и универсальный поиск Python.
- Демонстрационный временный каталог переведён с `/tmp` на `node:os.tmpdir()`.
- Добавлен `.gitattributes` для CRLF `.bat`/`.ps1` и LF `.sh`.
- Добавлены Dockerfiles и Compose-конфигурация без изменения deployment-конфигурации Codex.
- Добавлен GitHub Actions workflow для Windows, macOS и Linux.

## Изменённые файлы

- `setup.bat`, `setup.ps1`, `start.bat`, `start.ps1`, `stop.bat`, `stop.ps1`
- `setup.sh`, `start.sh`, `stop.sh`
- `frontend/scripts/start-e2e-backend.mjs`, `frontend/playwright.config.ts`, `frontend/vite.config.ts`
- `demo-production/capture.mjs`, `demo-production/record.sh`
- `.gitattributes`, `.github/workflows/cross-platform.yml`
- `Dockerfile.backend`, `Dockerfile.frontend`, `docker-compose.yml`
- `README.md`

## Результаты проверки

### macOS

- Backend pytest: `260 passed`.
- Frontend unit tests: `18 passed`.
- ESLint: passed.
- TypeScript typecheck: passed.
- Production build: passed.
- Playwright layout smoke: `1 passed`.
- Реальный запуск через `./start.sh` и остановка через `./stop.sh`: health-запросы портов успешны до остановки и порты закрыты после остановки.
- Docker не запускался в доступном окружении, поэтому Compose-исполнение не подтверждено локально.

### Linux

- Скрипты проверены синтаксически через `bash -n`.
- Полное выполнение будет подтверждаться GitHub Actions на `ubuntu-latest`.

### Windows

- Статический аудит и launchers подготовлены.
- Реального Windows runner в этой сессии нет; автоматическая проверка добавлена в GitHub Actions на `windows-latest`.
- Chrome/Edge и ручное Edge/Chrome smoke-тестирование остаются требующими подтверждения на реальном Windows runner или машине.

## Ограничения

- Переиспользование существующих `8765`/`5173` возможно только для проекта; сторонние процессы на портах запуска мешают без административных действий.
- Docker Compose требует установленного Docker и доступной сети для загрузки базовых образов.
- Windows PowerShell может потребовать разрешить локальные `.ps1` по стандартной ExecutionPolicy; `.bat` вызывает скрипт с Bypass только для процесса запуска.

## Git SHA

- Реализационная фиксация: `9a09a4172cd627b94f234adc4d437bb9ef087c03`.
