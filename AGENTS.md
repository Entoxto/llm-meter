# Навигация для агентов

## Начать здесь

Модельная студия — Windows-приложение для локальных моделей на Python, PySide6 / Qt Quick и SQLite.
Команды запускайте из корня репозитория. Пользовательские сценарии и установка описаны в
[README.md](README.md), границы приложения — в [архитектуре](docs/ARCHITECTURE.md), упаковка —
в [инструкции сборки](docs/BUILD.md). У записей о [реализации и проверках](docs/IMPLEMENTATION.md)
есть дата. При расхождении сверяйте текущий код и тесты. [Снимки работающего Qt](docs/design-v2/design-qa.md)
и исходные макеты показывают разные стадии работы.

Когда меняете поведение, порог, состав замера, сохраняемое доказательство или контракт, в том же изменении
сверьте проверки и обновите затронутый маршрут в `AGENTS.md` и профильных документах. Укажите, почему правило
существует, где оно реализовано и какой сбой ловит тест. Рабочие константы и ветки остаются в коде.

## Где искать реализацию

Для лимитов ответа OpenCode сверяйте `connection_config` в
[opencode.py](src/model_studio/integrations/opencode.py) и [описание окна](docs/OPENCODE.md).
Клиенты с динамическим бюджетом получают фактическое окно модели, старые версии требуют запаса
для истории. [test_studio_opencode.py](tests/test_studio_opencode.py) проверяет оба контракта при запуске.

| Задача | Точки входа |
|---|---|
| Окно, ресурсы, QML, фоновые операции | [bootstrap.py](src/model_studio/bootstrap.py) → [Main.qml](src/model_studio/desktop/qml/Main.qml) → нужная страница. [Studio](src/model_studio/desktop/controllers.py) передаёт I/O в [Workers](src/model_studio/desktop/workers.py) и обрабатывает результаты через очередь. |
| Выбор модели, запуск и восстановление | [LaunchPage.qml](src/model_studio/desktop/qml/LaunchPage.qml) → [Studio._profile, _config, startFor](src/model_studio/desktop/controllers.py) → [LaunchConfig](src/model_studio/configuration.py) → [SessionController](src/model_studio/session.py) → [ManagedRuntime](src/model_studio/backends/process.py) или внешний адаптер. |
| Именные профили и возврат из ручной настройки | [LaunchPage.qml](src/model_studio/desktop/qml/LaunchPage.qml) содержит `showManual` для «Назад» и Esc, карточки и диалоги. [Studio](src/model_studio/desktop/controllers.py) предоставляет `userLaunchProfiles`, `saveLaunchProfile`, `selectLaunchProfile` и `deleteLaunchProfile`. [Store](src/model_studio/storage/store.py) хранит конфигурации по модели, а `save_launch_profile` проверяет совпадение имени в транзакции. |
| Каталог, состав GGUF, имя, перенос и удаление | [Catalog](src/model_studio/catalog.py), [inventory.py](inventory.py), [model_aliases.py](model_aliases.py), [runtime_profiles.py](runtime_profiles.py), [ModelsPage.qml](src/model_studio/desktop/qml/ModelsPage.qml). `Catalog.check_weights` сверяет весь комплект частей. |
| Поддержка KV, рассуждений и MTP | [runtime_capabilities](src/model_studio/backends/capabilities.py) читает `--help`. [inventory.gguf_metadata](inventory.py) проверяет метаданные и тензоры MTP. [Studio._profile](src/model_studio/desktop/controllers.py) объединяет доступные возможности. Фактическое использование проверяет замер. |
| Чат, контекст, mmproj, вложения | [ChatService](src/model_studio/chat.py), [SessionController.chat](src/model_studio/session.py), [адаптеры](src/model_studio/backends/), [attachments.py](src/model_studio/attachments.py), [ChatPage.qml](src/model_studio/desktop/qml/ChatPage.qml). |
| Подбор настроек, ручной эксперимент и быстрый тест | [ExperimentPresentation](src/model_studio/desktop/experiments.py) → [run_research](src/model_studio/benchmarks/research.py) → [adaptive.py](src/model_studio/benchmarks/adaptive.py) или [experiment.py](src/model_studio/benchmarks/experiment.py). [ResearchPage.qml](src/model_studio/desktop/qml/ResearchPage.qml) и [AdaptiveResearch.qml](src/model_studio/desktop/qml/AdaptiveResearch.qml) показывают план и результат. Измерители описаны ниже. |
| Проверка длинной сессии | [ResearchPage.qml](src/model_studio/desktop/qml/ResearchPage.qml) и [DeepSessionDialog.qml](src/model_studio/desktop/qml/DeepSessionDialog.qml) → `Studio.checkDeepSession` → [deep_session_run.py](src/model_studio/benchmarks/deep_session_run.py) → [deep_session.py](src/model_studio/benchmarks/deep_session.py). Для отображения сохранённого замера найдите `deep_session_view` и `ExperimentPresentation.load_results`. |
| Рекомендации, отчёты и запуск сохранённой конфигурации | [recommendations.py](src/model_studio/benchmarks/recommendations.py), [reports.py](src/model_studio/benchmarks/reports.py), [Studio._load_recommendation_results, launchResult](src/model_studio/desktop/controllers.py), [ExperimentPresentation.apply_saved_result](src/model_studio/desktop/experiments.py). |
| Подтверждение инструментов и совпадение настроек | [ModelsPage.qml](src/model_studio/desktop/qml/ModelsPage.qml) получает `Studio.selectedToolsVerified` из истории модели с совпадающим дайджестом и положительным `goal_evidence`. В [LaunchPage.qml](src/model_studio/desktop/qml/LaunchPage.qml) совпадение проверенного профиля с текущим черновиком берётся из `exact_current`, который формирует [recommendations.py](src/model_studio/benchmarks/recommendations.py). |
| БД, миграции, архив и backup | [Store](src/model_studio/storage/store.py) содержит `_migrate`, `results`, `save_result`, `research_jobs`, `update_research`. [paths.py](src/model_studio/platform/paths.py) задаёт каталоги. SQLite использует короткие соединения. Переносимый `.studio-backup` включает вложения, на которые ссылаются сообщения. |
| Запуск в Codex | [LaunchPage.qml](src/model_studio/desktop/qml/LaunchPage.qml) → [Studio.startFor("codex")](src/model_studio/desktop/controllers.py) → [open_switcher](src/model_studio/integrations/codex.py). После готовности выбранной конфигурации передайте каталог данных и ID сессии для проверки смены модели между окнами. Применение подтверждает пользователь в переключателе. [Тест кнопки](tests/test_studio_launch_profile_ui.py) проверяет ожидание готовности, [тест запуска](tests/test_studio_codex.py) проверяет аргументы EXE, PS1 и ошибку отсутствующего файла. [Настройка подключения](README.md#подключение-codex-desktop). |
| Режим запуска OpenCode | [LaunchPage.qml](src/model_studio/desktop/qml/LaunchPage.qml) использует общий `openProjectInOpenCode` для двух кнопок. [Studio.setOpenCodeMode и setOpenCodeAllowSubagents](src/model_studio/desktop/controllers.py) атомарно сохраняют `opencode_mode` и `opencode_allow_subagents` через `Store.set_opencode_preference`. `startFor` фиксирует обе настройки при нажатии до подтверждения, `openOpenCode` передаёт их интеграции при запуске. Состояние `openCode` относится к управляемому веб-серверу. Запуск отдельного терминала только выдаёт уведомление. |
| OpenCode и browser host | [opencode.py](src/model_studio/integrations/opencode.py) → [SessionController.prepare_external_client](src/model_studio/session.py), [OllamaBackend](src/model_studio/backends/ollama.py). Отдельный browser host находится в [интеграции](src/model_studio/integrations/browser_host.py), [политике](src/model_studio/integrations/opencode_browser_policy.py) и [browser-host/src](browser-host/src/). Инструкции подключения — в [OPENCODE.md](docs/OPENCODE.md). |

Запуск интерфейса — [Студия.pyw](Студия.pyw) → [bootstrap.py](src/model_studio/bootstrap.py). Запуск серверов — [backends/process.py](src/model_studio/backends/process.py). Импорт прежних настроек и результатов — [Store.import_legacy](src/model_studio/storage/store.py).

Для проверки замеров, выбора окна, KV, MTP и повторного использования результатов
см. [разбор подбора](docs/BENCHMARKS.md) и [длинные сессии](docs/BENCHMARKS.md#проверка-длинной-сессии).

Кнопки «Остановить» рядом со статусом на экранах запуска и чата и в общей строке состояния используют одно действие
в `Main.qml`. При подтверждении сверяется идентификатор активной сессии, поскольку выбор модели
в списке и работающая модель могут различаться. Это проверяет `test_studio_launch_profile_ui.py`.

## Первый показ приложения

Успешные проверки флагов `llama-server --help` сохраняются в `cache/runtime-capabilities` каталога Студии.
При изменении правил разбора обновите `_CACHE_VERSION` в `backends/capabilities.py`. Тесты
`test_studio_capabilities.py` проверяют смену бинарника и повтор после ошибок.

Начальная проверка отправляется в рабочий поток с первого оборота цикла Qt, чтобы разбор GGUF
не задерживал создание окна. `Studio._load(preview=True)` публикует краткий список известных моделей из SQLite до завершения проверки.
`catalogPreview` используется только для отображения в библиотеке. Доступность модели появляется в `models`
после прохода `Catalog.scan`. `catalogStatus` разделяет первую проверку, обновление уже проверенного списка и
ошибку загрузки. Рекомендации проходят отдельную проверку среды и сохранённых замеров.

## Как выбрать проверку

Начинайте с уровня, который владеет решением. Если результат проходит через границу, проверьте передачу на следующем уровне хотя бы одним тестом. При работе с доказательствами особенно важен контрпример, в котором меняется ровно один значимый фактор.

| Граница | Где и что проверять |
|---|---|
| Правила подбора и сопоставимость | [test_studio_adaptive.py](tests/test_studio_adaptive.py) проверяет границы времени, поиск окна, KV/MTP, повтор, архив и прерывание. [test_studio_agent.py](tests/test_studio_agent.py) проверяет фиксированные входы/выходы. [test_studio_research.py](tests/test_studio_research.py) проверяет фактические параметры и отбраковку несовместимых строк. [test_studio_moe_cache.py](tests/test_studio_moe_cache.py) проверяет запас VRAM и подтверждение выделенного кэша. |
| Протокол и отмена | [test_engine.py](tests/test_engine.py) и [test_studio_end_to_end.py](tests/test_studio_end_to_end.py) используют HTTP-заглушки для SSE/NDJSON, обрыва, счётчиков и реакции системных состояний. Loopback-тест OpenCode в [test_studio_adaptive.py](tests/test_studio_adaptive.py) проверяет молчание сервера до заголовков, после рассуждений и после начала tool call. [test_studio_history_output.py](tests/test_studio_history_output.py) проверяет границу видимого ответа на уровне сырых событий, включая пустой текст при наличии контрольного токена. |
| Длинная сессия | [test_studio_deep_session_workload.py](tests/test_studio_deep_session_workload.py) проверяет предел глубины, исходный префикс и продолжение из токенов runtime, доказательство тёплого кэша, обрыв, усечение, отмену и границу видимого текста. [test_studio_deep_session_run.py](tests/test_studio_deep_session_run.py) проверяет совместимость истории, сохранение, восстановление сессии, отмену и действие контроллера для результата вне текущей страницы. [test_studio_experiment_desktop.py](tests/test_studio_experiment_desktop.py) проверяет отображение связанного замера в выбранном исследовании. |
| Владение сессией и runtime | [test_studio_session.py](tests/test_studio_session.py) проверяет взаимное исключение, отмену, восстановление, готовность и аргументы процесса. [test_studio_capabilities.py](tests/test_studio_capabilities.py), [test_studio_mtp_inventory.py](tests/test_studio_mtp_inventory.py) и [test_studio_vision.py](tests/test_studio_vision.py) покрывают отдельные возможности. |
| Хранение и идентичность | [test_studio_storage.py](tests/test_studio_storage.py) проверяет сохранение, чтение после перезапуска, историю, импорт и backup на временной SQLite. [test_studio_catalog.py](tests/test_studio_catalog.py) проверяет замены и перенос всех частей GGUF, привязку истории и проектор. [test_studio_attachments.py](tests/test_studio_attachments.py) проверяет включение файлов и ссылок в архив. |
| Контроллер Qt и действия пользователя | [test_studio_desktop.py](tests/test_studio_desktop.py), [test_studio_experiment_desktop.py](tests/test_studio_experiment_desktop.py) проверяют состояние, QML → Python, устаревшие callbacks и применение сохранённого профиля через обычный запуск. [test_studio_reports.py](tests/test_studio_reports.py) проверяет формулировки и сохранение источников. Для QML добавьте `qmllint` и снимок из `--demo`, если меняли видимые состояния, тексты или размеры. Снимок подтверждает визуальный результат, а последовательность действий — тест контроллера. |
| Ручной профиль и «Назад» | [test_studio_launch_profiles.py](tests/test_studio_launch_profiles.py) проверяет миграцию/чтение БД после перезапуска, коллизии имени, полный снимок доступной модели и среды, независимость черновика от активной сессии. [test_studio_launch_profile_ui.py](tests/test_studio_launch_profile_ui.py) проверяет переходы кнопкой и Esc, сохранение черновика, приоритет модального диалога, подтверждение совпадающего имени и действия с карточкой. |
| OpenCode и браузер | [test_studio_opencode.py](tests/test_studio_opencode.py), [test_studio_opencode_context.py](tests/test_studio_opencode_context.py), [test_studio_browser_host.py](tests/test_studio_browser_host.py), [test_studio_opencode_browser_policy.py](tests/test_studio_opencode_browser_policy.py). Отдельная реальная проверка использует изолированные данные и установленные компоненты. |

Синхронизируйте окружение из корня через uv. При обновлении зависимостей меняйте ограничения в `pyproject.toml` по необходимости, обновите `uv.lock` через `uv lock --upgrade` и проверьте тесты, демонстрацию Qt и [сборку с отдельным выходным каталогом](docs/BUILD.md). Для обновления Python сверяйте `.python-version` и режим журнала SQLite на временной БД.

На диске оставляйте только полную Студию в `dist/ModelStudio`. [Облегчённую версию](docs/BUILD.md#optional-build-without-electron) с `-WithoutBrowserHost` собирайте только по прямому запросу пользователя. Если `build/staged-core` отсутствует, восстанавливать его для обычных проверок не нужно.

```powershell
uv sync --locked --group build
.venv\Scripts\python.exe -m unittest discover -s tests -p 'test_studio_adaptive.py' -q
.venv\Scripts\python.exe -m unittest discover -s tests -q
$qmlFiles = (Get-ChildItem src/model_studio/desktop/qml -Filter *.qml).FullName
& .venv\Scripts\pyside6-qmllint.exe @qmlFiles
.venv\Scripts\python.exe -m model_studio --data-dir .test-data/preview --demo --page 3 --capture .test-artifacts/research.png
```

`--demo` требует `--data-dir` и `--capture`. Страницы от 0 до 4 — запуск, чат, модели, подбор и тесты, настройки. Для среды без дисплея задайте `QT_QPA_PLATFORM=offscreen` только проверочному процессу. Обычный набор тестов работает без модели и GPU. Опциональные проверки OpenCode и браузера включаются через `MODEL_STUDIO_LIVE_OPENCODE=1` и `MODEL_STUDIO_LIVE_BROWSER_INTEGRATION=1` соответственно. Условия описаны в [OPENCODE.md](docs/OPENCODE.md) и [интеграционном тесте](tests/test_studio_browser_integration.py).

## Инварианты приложения и локальные данные

- Сервисы работают без Qt. QML отображает снимки состояния и вызывает слоты контроллера. Сетевые запросы, работа с БД и длительное чтение файлов идут через фоновые задачи.
- `SessionController` владеет занятостью. Чат, тест и подбор выполняются по одному. Подбор сохраняет завершившиеся шаги и восстанавливает прежнюю сессию либо выгружает свою модель. Выбор модели, черновик запуска и черновик исследования независимы от активной сессии. `apply_saved_result` переносит настройки, а отдельное действие запускает сохранённый профиль. Изменяемый размер MoE-кэша хранится как настройка этой модели, привязанная к исходному runtime-профилю.
- `selectLaunchProfile` и `apply_saved_result` используют `Studio._apply_launch_draft`. При проблеме с запуском из именного профиля проверьте `_named_profile_config`, `_named_profile_unavailable` и итоговый `_config`. Они связывают снимок с текущей моделью и доступной средой. Возврат из ручной настройки сохраняет черновик. Esc закрывает активный диалог раньше выхода из формы.
- Приложение завершает только собственные процессы. Windows-служебные процессы работают без консоли. OpenCode Web открывается в браузере. Browser host — отдельный принадлежащий Студии процесс, подключённый к приватному серверу. С OpenCode 2.4 правами browser tools управляет сам сервер. Запрет пользователя имеет приоритет. При обновлении [browser-host](browser-host/README.md) проверьте контрольные суммы Desktop, npm, сборку и [живой тест](docs/OPENCODE.md).
- Данные находятся в `%LOCALAPPDATA%/ModelStudio`, `MODEL_STUDIO_DATA_DIR` переопределяет этот путь. Для тестов выделяйте отдельный каталог. Диагностика истории пользователя использует чтение или копию БД. [Инструкция для MSIX](docs/BUILD.md#launching-from-an-msix-development-host) объясняет виртуализацию AppData и штатный запуск через [tools/start_windows.ps1](tools/start_windows.ps1). Не заменяйте действующую БД устаревшей перенаправленной копией.
- До проверки новой сборки сохраняйте рабочую установку. После успешной замены для отката используйте [пересборку из Git](docs/BUILD.md#opencode-browser-companion), чтобы не хранить второй комплект Qt и Electron. Это правило не касается резервных копий данных.
- При изменениях упаковки Python проверьте [pyproject.toml](pyproject.toml) и [test_studio_package.py](tests/test_studio_package.py). Запуск из корня скрывает ошибки установки корневых модулей.
- `.venv/`, `dist/`, `build/`, `.test-data/`, `.test-artifacts/`, модели, скачанные runtime, журналы, backup и локальные настройки не входят в коммит. Снимки в `docs/design-v2/qa/` хранятся намеренно. Перед публикацией проверяйте их на личные данные. Лицензия сторонних иконок находится в [icons/LICENSE](src/model_studio/desktop/qml/icons/LICENSE).
- [integrations/codex.py](src/model_studio/integrations/codex.py) атомарно публикует `logs/codex-session.json` из `SessionController._state`. Публичный контракт включает только разрешённые поля активного соединения и состояния. Проверяйте, что файл не содержит конфигурацию, секреты, содержимое чатов или незапущенный черновик. Проверки находятся в [test_studio_codex.py](tests/test_studio_codex.py) и [test_studio_session.py](tests/test_studio_session.py).
