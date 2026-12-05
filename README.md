# Завозу Быть!

Автономное приложение для диспетчера северного завоза. Показывает прогнозы по Яне, проверяет транспортные ограничения и сравнивает исходный план с корректировкой. ПАО «ЛОРП» — потенциальный заказчик теневого пилота.

## Локальный запуск

Нужны Python 3.12 и Node.js 24. Команды запускаются из корня проекта.

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
```

При первом запуске создай файл токенов. Если проект уже использует этот файл и каталог базы, переходи к запуску сервера.

```bash
python -m zavoz.service init-tenants --organization lorp --organization demo_river_b \
  --tenant-tokens .local/stage7/roles.json
```

Запусти бэкенд.

```bash
python -m zavoz.service serve-tenants --port 8765 \
  --tenant-tokens .local/stage7/roles.json --state-dir .local/stage7/db
```

Во втором терминале запусти фронтенд.

```bash
npm --prefix frontend ci
npm --prefix frontend run dev
```

Открой [интерфейс](http://127.0.0.1:5173) и войди токеном нужной роли из локального `.local/stage7/roles.json`. Для уже настроенного экземпляра используй его прежние пути токенов и базы. По умолчанию фронтенд обращается к бэкенду на порту 8765, другой порт задаётся через `ZAVOZ_BACKEND_PORT`.

## Демонстрация

- **Прогнозы.** В публичном архиве Яны выбери Усть-Куйгу, 22.09.2026 и горизонт 1–3 суток. Для уровня воды доступны Ridge и градиентный бустинг. Для глубины по промерам РЕЧ‑22 выбери 25.09.2026 и Ridge.
- **Сценарии.** Открой «Яна 2026 · сравнение реки и автоперевозки». Для сравнения времени реакции используй «Поздняя реакция» и «Ранняя реакция».
- **Экономика.** Открой пилот ЛОРП на 90 дней и годовой расчёт. Расписание, ставки и результаты исполнения в примере заданы сценарно.

## Проверки

```bash
python -m pytest -q
npm --prefix frontend run lint
npm --prefix frontend test
npm --prefix frontend run build
```

Для браузерной проверки после сборки и с активным окружением Python запусти `npm --prefix frontend run e2e`. Playwright использует временные токены и SQLite. Системный Chromium можно указать через `ZAVOZ_CHROMIUM`.

## Документация

- [Отчёт проекта](PROJECT_REPORT.md) — покрытие данных, математика, ретроспектива, экономика и критерии защиты.
- [Требования кейса](docs/research/CASE_REQUIREMENTS.md), [контракты данных](docs/design/DATA_CONTRACTS.md) и [матрица требований](docs/REQUIREMENTS_TRACEABILITY.md).
- [Сценарий показа](docs/STAGE7_DEMO.md), [теневой пилот](docs/STAGE7_PILOT_2027.md) и [проверка двух профилей](docs/STAGE5_2_SUMMARY.md).
