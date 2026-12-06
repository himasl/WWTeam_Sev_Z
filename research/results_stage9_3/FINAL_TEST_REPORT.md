# Протокол проверки текущего HEAD

Все команды выполнены на ветке `final-criteria-audit`, HEAD `513c085`, macOS, из корня репозитория. Активирован закреплённый `.venv`; system Python не использовался для backend.

## Проверки и фактические результаты

| Набор | Команда | Результат | Время |
|---|---|---|---:|
| Backend | `.venv/bin/python -m pytest -q` | **PASS** — 238 passed, 1 warning | pytest 30.06 s; wall 30.49 s |
| Frontend lint | `npm --prefix frontend run lint` | **PASS** — ESLint без ошибок | wall 1.38 s |
| Frontend tests | `npm --prefix frontend test -- --run` | **PASS** — 2 files, 18 tests | Vitest 0.204 s; wall 0.55 s |
| Typecheck | `npm --prefix frontend run typecheck` | **PASS** — `tsc --noEmit` | wall 2.74 s |
| Production build | `npm --prefix frontend run build` | **PASS** — typecheck и Vite production build | wall 4.70 s; Vite 2.44 s |
| Browser E2E | `ZAVOZ_PYTHON=.venv/bin/python npm --prefix frontend run e2e` | **PASS** — 22/22 Chromium tests, 1 worker; UI, роли, Stage9.1/9.2/9.3, альтернативы и история | 60.93 s |
| Live API / OpenAPI | `create_app().openapi()` и `TestClient` с временной SQLite; тот же путь покрыт `test_stage91_prepares_immutable_forecast_driven_snapshot_and_runs_pipeline` | **PASS** — OpenAPI 3.1.0; `POST /stage91/prepare` 201; GET прогноза 200 с `zavoz.stage91.depth-stress.v1`; run `verified`; независимая проверка `physically_feasible=true` | smoke test завершён |

Числа backend, frontend unit, typecheck/build и Playwright — отдельные наборы; они не суммируются. API smoke test использовал временную локальную SQLite и синтетический профиль, реальные базы не открывались.

## Предупреждения и ограничения

- Backend: одно предупреждение Starlette/AnyIO — alias `anyio.abc.BlockingPortal` помечен deprecated. Тесты прошли; сторонний код не менялся.
- Vite build: предупреждения о том, что директива `"use client"` в установленных пакетах React Router/TanStack Query игнорируется при bundle; build успешен.
- Playwright config не записывает видео. 20–30-секундное видео/GIF не создано; фиктивная запись не подменялась.
- Первый запуск E2E с абсолютным `ZAVOZ_PYTHON`, содержащим пробел в пути, не стартовал: webServer shell разделил путь (`/bin/sh: .../Северный: No such file`). Повтор с repo-relative `.venv/bin/python` прошёл 22/22; конфигурация репозитория не менялась.
- README рекомендует Node 24; реально установлен Node 22.19.0/npm 10.9.3. Сборка, тесты и Chromium E2E всё равно прошли на доступной версии.
- Тесты подтверждают prototype/synthetic flows, не реальную навигацию, рейсы, тарифы, наличие судна или effect ЛОРП.

## Повторное воспроизведение

Из корня:

```bash
.venv/bin/python -m pytest -q
npm --prefix frontend run lint
npm --prefix frontend test -- --run
npm --prefix frontend run typecheck
npm --prefix frontend run build
ZAVOZ_PYTHON=.venv/bin/python npm --prefix frontend run e2e
```

API regression отдельно:

```bash
.venv/bin/python -m pytest tests/test_service.py::test_stage91_prepares_immutable_forecast_driven_snapshot_and_runs_pipeline -q
```

В ходе аудита код не менялся, поэтому дополнительные кодовые тесты не добавлялись. Временная база smoke test удалена вместе с временным каталогом автоматически. E2E использовал настроенные временные сервисы Playwright; исходные пользовательские untracked `artifacts/Zavozu_Byt_Defense_v7_Script.docx` и `frontend/screenshots/` не тронуты.
