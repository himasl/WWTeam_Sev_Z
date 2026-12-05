# Завозу Быть!

Автономное математическое ядро раннего предупреждения и дальнейшего перепланирования северного завоза. Потенциальный заказчик этапа 2 — ПАО «ЛОРП». Первый пилот предлагается в теневом режиме на одном коридоре Яны с дизельным топливом для 2–5 объектов ЖКХ.

## Запуск

Проверенная среда — Python 3.12.16 на macOS. Из корня проекта:

```bash
uv venv .venv --python 3.12
uv pip sync --python .venv/bin/python requirements-stage2.txt
.venv/bin/python -m pytest -q
.venv/bin/python -m zavoz --fixture control --output control-report.json
.venv/bin/python -m zavoz --fixture onward --snapshot --output onward-snapshot.json
.venv/bin/python -m zavoz --input onward-snapshot.json --output onward-report.json
```

При заранее заполненном кеше пакетов установка выполняется с `--offline`. После установки ядро работает без сетевых запросов. Для интеграции доступен импорт `zavoz.planning.report`. Модель использует одну категорию, целые тонны, рубли и событийные отсечки суток. Для каждого запуска можно задать `--time-limit` на одну оптимизацию и `--skip-window` для исключения повторных расчётов крайнего срока. Оптимизация и отчёт проверяют разрешённые пути, остатки, транспортные мощности и обязательства. Все готовые примеры имеют статус SYNTHETIC.

## Продолжение работы

- [Контекст проекта](PROJECT_CONTEXT.md) и [требования кейса](docs/research/CASE_REQUIREMENTS.md).
- [Продукт](docs/design/PRODUCT_SPEC.md), [модель](docs/design/MATH_MODEL.md), [контракт JSON](docs/design/DATA_CONTRACTS.md).
- [Предложение ЛОРП](docs/business/LORP_PROPOSAL.md), [пилот](docs/business/PILOT.md), [экономика](docs/business/ECONOMIC_EFFECT.md).
- [Верификация](docs/validation/MATH_VERIFICATION.md), [план](docs/IMPLEMENTATION_PLAN.md), [аудит окружения](docs/TOOL_AUDIT.md).

Приложенные исходные материалы и опубликованные документы этапа 1 сохраняются. Локальное версионирование инициализировано, управление коммитами остаётся у владельца проекта.

## Результаты этапа 2

```bash
.venv/bin/python research/control_case.py
MPLCONFIGDIR=/tmp/zavoz-mpl .venv/bin/python -m research.experiments_stage2
```

[Итог этапа 2](docs/ENGINEERING_SUMMARY.md) · [Эксперименты и графики](docs/validation/EXPERIMENTS_STAGE2.md).

## Этап 3. Яна и официальный пересмотр

```bash
.venv/bin/python -m zavoz.pilot --case early --output /tmp/yana-early.json
.venv/bin/python -m zavoz.pilot --case late --snapshot --output /tmp/yana-late-snapshot.json
.venv/bin/python -m research.yana_experiment
.venv/bin/python -m research.yana_retro2026
.venv/bin/python -m pytest -q
```

Карта и входы находятся в [data/yana](data/yana/ATTRIBUTION.md), готовые параметры слотов и остатков — синтетические. В ретроспективе независимый датированный архив публикует реальные уровни и прогнозы. Рабочий запуск не требует сети. Модель выдаёт проект изменений для ручного согласования.

[Итог](docs/STAGE3_SUMMARY.md) · [Матрица официальных критериев](docs/REQUIREMENTS_TRACEABILITY.md) · [Прогноз и ретроспектива 2026](docs/validation/YANA_FORECAST_REPLAY.md).

## Этап 4. Автономный API

Запуск из корня проекта на Python 3.12. Проверено на Linux с Python 3.12.14. Архивная версия проверялась на macOS с Python 3.12.16. После установки зависимостей демонстрация использует файлы проекта и локальные процессы.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-stage4.txt
python -m zavoz.service init
python -m zavoz.service serve --port 8765
```

Команда `init` выдаёт отдельные демонстрационные токены четырёх ролей в `.local/roles.json` с правами `0600`. Сервер повторно использует этот файл и базу `.local/zavoz.sqlite`. Сервер слушает на `127.0.0.1`, порт примера — 8765, порт по умолчанию — 8080. Открыты `GET /health` и схема `GET /openapi.json`.

```sh
curl -fsS http://127.0.0.1:8765/health
python -m pytest -q
python -m research.verify_service
```

Последняя команда запускает собственный локальный Uvicorn на свободном порту и проверяет чистую SQLite. Она выполняет пять замеров расчёта, проверяет альтернативу, согласование, чтение KPI, обработку отказов и аудит. Флаг `--openapi ПУТЬ` сохраняет схему работающего экземпляра. [Маршруты и примеры JSON](docs/design/DATA_CONTRACTS.md#rest-api-этапа-4). [Результаты и готовность](docs/STAGE4_SUMMARY.md).

## Этап 5. Прогнозы и ретроспектива

Используется окружение из этапа 4. В архиве проекта есть локальный артефакт прогноза, срезы РЕЧ-22 и автономные результаты воспроизведения.

```bash
python -m research.forecast_stage5
python -m research.forecast_stage5 --as-of 2026-09-21
python -m research.stage5_replay
python -m pytest -q
python -m research.verify_service --stage5 --openapi /tmp/zavoz-stage5-openapi.json
```

Первая команда рассчитывает модели и сохраняет локальный артефакт. Инференс читает коэффициенты и доступные наблюдения. Сквозная проверка поднимает чистую локальную БД и запускает сравнение прогнозных сценариев через HTTP. Для исследования ГМВО отдельно установите `requirements-stage5-research.txt`, получите частный кэш командой `python -m research.stage5_sources --gmvo-dir /tmp/zavoz-gmvo` и добавьте аргументы `--gmvo-dir /tmp/zavoz-gmvo --boosting` к обучению. [Итог этапа 5](docs/STAGE5_SUMMARY.md) · [Прогнозные контракты](docs/design/DATA_CONTRACTS.md#прогнозы-этапа-5).

## Этап 5.1

Поддерживаются прежние снимки и SQLite v3. Прогнозы РЕЧ-22 5.1, контрфактические политики и проверка календаря доступны офлайн.

```bash
python -m research.stage51_hydro
python -m research.stage51_hydro --as-of 2026-09-21
python -m research.stage51_decisions
python -m research.stage51_fleet
python -m pytest -q
python -m research.verify_service --stage5 --stage51 --openapi /tmp/zavoz-stage51-openapi.json
```

Для отдельного исследования ГМВО установите `requirements-stage5-research.txt` и следуйте командам получения кэша. [Отчёт](docs/STAGE5_1_SUMMARY.md) · [Источники](docs/research/YANA_STAGE5_1_SOURCES.md) · [Контракт](docs/design/DATA_CONTRACTS.md#прогнозы-и-сценарии-этапа-51).

## Этап 5.2. Два профиля перевозчиков

ЛОРП остаётся основным потенциальным заказчиком. Профиль `demo_river_b` содержит полностью синтетические суда, слоты, посты и получателей на вымышленном коридоре. Обе организации используют один backend и отдельно хранят данные в SQLite.

Из корня проекта в окружении этапа 4:

```bash
python -m zavoz.service init-tenants --organization lorp --organization demo_river_b
python -m zavoz.service serve-tenants --port 8765
```

Токены записываются с правами `0600` в `.local/organization-roles.json`. С токеном соответствующей роли запросите `GET /api/v1/profiles` и используйте возвращённый `api_base`. Схема `GET /openapi.json` в этом режиме требует токен. Для переноса ранее использованной базы ЛОРП сначала создайте её копию средствами SQLite, затем укажите `--legacy-db ПУТЬ_К_КОПИИ`. Однокомпанейные `init` и `serve` продолжают работать с прежними токенами и маршрутами.

```bash
python -m pytest -q
python -m research.verify_service --stage5 --stage51
python -m research.verify_multicarrier --openapi /tmp/zavoz-stage52-openapi.json
```

[Итог этапа 5.2](docs/STAGE5_2_SUMMARY.md) · [Подключение перевозчика и прогнозного ряда](docs/design/CONNECT_CARRIER.md) · [ADR по изоляции](docs/design/ADR_STAGE5_2_ORGANIZATIONS.md).

## Этап 6. Интерфейс диспетчера

Требуются Python 3.12 и Node.js 24. Создайте отдельное локальное состояние для демонстрации:

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-stage4.txt
python -m zavoz.service init-tenants --organization lorp --organization demo_river_b \
  --tenant-tokens .local/stage6/roles.json
python -m zavoz.service serve-tenants --port 8765 \
  --tenant-tokens .local/stage6/roles.json --state-dir .local/stage6/db
```

Во втором терминале:

```bash
cd frontend
npm ci
npm run dev
```

Откройте `http://127.0.0.1:5173`. Локальный файл `.local/stage6/roles.json` содержит записи `токен → [организация, актор, роль]`. Вводите токен соответствующей роли в форму входа. Одноразовая инициализация сохраняет файл с правами `0600`. Используйте «Сменить токен» для перехода к другой организации. Токены остаются в закрытом файле оператора и памяти вкладки.

### Сборка и проверки

```bash
npm run typecheck
npm run lint
npm test
npm run build
npm run preview
```

Предпросмотр локальной сборки слушает `http://127.0.0.1:4173`. Dev и preview проксируют same-origin маршруты к FastAPI на loopback. Установите `ZAVOZ_BACKEND_PORT` для другого порта локального FastAPI. Сборка запускается без интернета после установки Python и Node-зависимостей. Карта использует локальную геометрию по умолчанию. Тайлы OSM включаются отдельно в карте Яны и требуют сети.

Из каталога `frontend/` запустите браузерные проверки после сборки и с активным окружением Python. Playwright создаст отдельные временные SQLite и токены. Для системного Chromium укажите абсолютный путь в `ZAVOZ_CHROMIUM`. При его отсутствии используйте `npx playwright install chromium`.

```bash
npm run build
ZAVOZ_SCREENSHOTS=../artifacts/stage6 npm run e2e
```

Из корня проекта доступны `python -m pytest -q` и `python -m research.verify_multicarrier`. [Руководство демонстрации и матрица](docs/STAGE6_SUMMARY.md).

## Этап 7. Критичность и финальная демонстрация

Запустите локальный FastAPI и frontend по [командам этапа 6](#этап-6-интерфейс-диспетчера). Войдите токеном диспетчера ЛОРП и откройте «Сценарии». В блоке «Бюджет и критичность» выберите 72 000 ₽, подготовьте снимок и запустите расчёт. Для Б используйте его токен и 4 720 ₽. Подготовка отделена от запуска и денежный предел действует в каждой ветви. Для демонстрации используйте Chromium. Карта работает с комплектной геометрией без внешней подложки.

```bash
python -m research.stage7_priority
python -m research.stage7_economics
python -m research.verify_stage7 --openapi research/results_stage7/openapi.json
python -m research.verify_service --stage5 --stage51
python -m pytest -q
```

Команды запускаются из корня проекта. Для клиента используйте `npm run api:types`, `npm run build` и `npm run e2e` из `frontend/`. [Демонстрация](docs/STAGE7_DEMO.md) · [Экономика](docs/STAGE7_ECONOMICS.md) · [Пилот](docs/STAGE7_PILOT_2027.md) · [Факты для защиты](docs/STAGE7_PITCH_FACTS.md).

## Этап 7.1. Конкурсная сборка

Проверенная среда демонстрации — Python 3.12 и Chromium. Из чистой распаковки:

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-stage4.txt
python -m zavoz.service init-tenants --organization lorp --organization demo_river_b \
  --tenant-tokens .local/stage71/roles.json
python -m zavoz.service serve-tenants --port 8765 \
  --tenant-tokens .local/stage71/roles.json --state-dir .local/stage71/db
```

Во втором терминале выполните `cd frontend && npm ci && npm run build && npm run preview`. Откройте `http://127.0.0.1:4173`. Токены каждой роли хранятся в локальном файле, созданном командой инициализации. После установки зависимостей понадобятся только локальный API и комплектная геометрия.

Сценарии показа используют бюджет 72 000 ₽ для ЛОРП и 4 720 ₽ для Б. Согласование выполняет отдельная роль. [Сценарий показа](docs/STAGE7_DEMO.md) · [Сверка ТЗ](docs/STAGE7_1_REQUIREMENTS_AUDIT.md) · [Вопросы жюри](docs/STAGE7_1_JURY_QA.md).

## Этап 9. Архив Яны и теневой пилот

После запуска проекта в профиле ЛОРП откройте «Прогнозы» и выберите пост и горизонт 1–3 суток в публичном архиве Яны. Для примера среза 22.09.2026 выберите Усть-Куйгу и локальный тренд. В «Сценариях» раскройте сравнение реки и автоперевозки, а в «Экономике» откройте расчёт на 90 дней и 12 месяцев.

```bash
python -m research.stage9_acquire --verify
python -m research.stage9_backtest --output research/results_stage9/backtest.json
python -m research.stage9_multimodal > research/results_stage9/multimodal.json
python -m zavoz.economics_stage9
```

Для экспериментальной проверки бустинга и логистической регрессии используйте версии из `requirements-stage5-research.txt`. Публичный replay воды доступен с базовыми моделями без этих зависимостей. Пилот, модельные перевозки и фактические наблюдения имеют разные отметки происхождения.

[Критерии кейса](STAGE9_CASE_CRITERIA_MATRIX.md) · [Формулы и числовой пример](STAGE9_MATHEMATICAL_MODELS.md) · [Материалы защиты](STAGE9_FINAL_PRESENTATION_CONTENT.md)
