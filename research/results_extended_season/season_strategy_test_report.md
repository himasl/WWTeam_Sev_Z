# Отчёт тестирования сезонного сценария

## Выполненные проверки

| Проверка | Результат |
|---|---|
| Unit extraction/backtest/API | 18 тестов прошли |
| Frontend TypeScript + Vite build | прошёл |
| Point-in-time cutoff | нет будущего бюллетеня в прогнозах |
| Независимая проверка рейса | применён факт глубины по D+1/D+2/D+3 |
| Inventory/budget check | для всех 2034 расчётов баланс и бюджет проверены в скрипте |
| Existing Stage 9.3 robust suite | 8 тестов прошли |

Команда Python-тестов:

```bash
.venv/bin/python -m pytest \
  tests/test_extended_rech22.py \
  tests/test_stage9_extended_depth.py \
  tests/test_service_extended_depth.py \
  tests/test_stage93_robust.py
```

Результат: **18 passed**.

Frontend:

```bash
npm --prefix frontend run build
```

Результат: успешный typecheck и production build; сохранились стандартные предупреждения Vite для `use client` в зависимостях.

## Сезонный replay

Команда:

```bash
.venv/bin/python -m research.extended_depth_backtest
.venv/bin/python -m research.extended_season_strategy_comparison
```

Результат скрипта: 113 независимых cut-окон, 2034 расчёта стратегия/профиль и 7372 положительных назначения перед независимой проверкой.

Скрипт проверяет:

- одинаковый профиль и исходные данные для всех стратегий;
- отсутствие публикаций позднее cut в прогнозных вводах;
- физический UKC и uncertainty margin как два независимых значения;
- предельную загрузку планируемых и фактических рейсов;
- бюджет до независимой проверки и после принятия рейсов;
- баланс спроса/запаса/дефицита;
- фактическую глубину только в independent execution;
- наличие реального факта для каждого D+1/D+2/D+3.

Не подтверждается:

- безопасность всего транзита;
- недоступность рейсов вне календариума отправления;
- реальные часы простоя;
- реальная загрузка флота или экономия ЛОРП;
- независимое качество forecast вне навигационного сезона 2026.
