# Product Demo «Завозу Быть!»

- `demo_browser.mp4` — непрерывный проход по сайту с боковым меню, прокруткой и подсветкой элементов интерфейса.
- `demo_browser_light.mp4` — облегчённая версия прохода.
- `browser-control-frames/` — кадры из браузерного прохода.
- `demo_final.mp4` — основной ролик 1920 × 1080 для пятого слайда.
- `demo_final_light.mp4` — более компактная версия в том же разрешении.
- `control-frames/` — кадры из итогового ролика.
- `DEMO_REPORT.md` — источники цифр, результаты проверки и статус презентации.

## Повторная запись прохода по сайту

Из корня репозитория, после установки зависимостей проекта и Chromium. Для экспорта нужны FFmpeg с libx264 и ffprobe.

```bash
export DEMO_ASSETS="$(mktemp -d)"
demo-production/record.sh browser
demo-production/export-browser.sh
```

Playwright управляет вкладкой сайта в тестовом окружении. Chromium записывает содержимое окна с момента входа в оперативный центр. FFmpeg переводит проставленные браузером отметки времени в 30 FPS и кодирует MP4.

## Повторная запись и рендеринг

Из корня репозитория, после установки зависимостей проекта по его README. Нужны браузер Chromium от Playwright, Node.js, Python 3, FFmpeg с libx264 и ffprobe. Если Chromium ещё не установлен, запустите `cd frontend && npx playwright install chromium`. Можно указать установленный Chromium через `ZAVOZ_CHROMIUM`.

```bash
export DEMO_DEPS="$(mktemp -d)"
cp demo-production/package{,-lock}.json "$DEMO_DEPS/"
npm ci --prefix "$DEMO_DEPS"

export DEMO_ASSETS="$(mktemp -d)"
demo-production/record.sh
demo-production/render.sh
```

`record.sh` повторяет расчёт модельного сценария, сравнивает его с результатом, который отдаёт приложение, и запускает отдельные backend и frontend на localhost. Скрипт создаёт временные токены и SQLite, снимает реальные экраны через `capture.mjs`, затем останавливает серверы. Для занятых портов можно задать `DEMO_BACKEND_PORT` и `DEMO_FRONTEND_PORT`. Для Python вне `.venv` задайте `ZAVOZ_PYTHON`.

`render.sh` композитит кадры через Remotion и экспортирует два MP4 через FFmpeg. Временная сборка и пакеты находятся за пределами репозитория. При необходимости задайте полные пути через `FFMPEG` и `FFPROBE`. Экспорт проверяет 900 кадров, длительность, формат, отсутствие аудио и порядок MP4-блоков.

## Вставка в пятый слайд PowerPoint

1. Сохраните копию исходной презентации под именем `Zavozu_Byt_Defense_FINAL_VIDEO.pptx`.
2. На слайде 5 удалите статичный скриншот. На Windows выберите «Вставка → Видео → Это устройство», на macOS — «Вставка → Видео → Фильм из файла». Выберите `demo_final.mp4` и нажмите «Вставить», чтобы сохранить ролик внутри презентации.
3. Увеличьте видео до доступной области слайда, сохраняя соотношение 16:9. На вкладке «Воспроизведение» задайте запуск «Автоматически» и снимите флажок повтора. Сохраните файл и проверьте запуск со слайда 5 в режиме показа.

[Инструкция Microsoft по встраиванию и автоматическому запуску видео](https://support.microsoft.com/en-us/powerpoint/insert-and-play-a-video-file-from-your-computer)
