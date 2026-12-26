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
| Режим запуска OpenCode | [LaunchPage.qml](src/model_studio/desktop/qml/LaunchPage.qml) использует общий `openProjectInOpenCode` для двух кнопок. [Studio.setOpenCodeMode и setOpenCodeAllowSubagents](src/model_studio/desktop/controllers.py) атомарно сохраняют `opencode_mode` и `opencode_allow_subagents` через `Store.set_opencode_preference`. `startFor` фиксирует обе настройки при нажатии до подтверждения, `openOpenCode` передаёт их интеграции при запуске. Состояние `openCode` относится к управляемому веб-серверу. Запуск отдельного терминала только выдаёт уведомление. |
| OpenCode и browser host | [opencode.py](src/model_studio/integrations/opencode.py) → [SessionController.prepare_external_client](src/model_studio/session.py), [OllamaBackend](src/model_studio/backends/ollama.py). Отдельный browser host находится в [интеграции](src/model_studio/integrations/browser_host.py), [политике](src/model_studio/integrations/opencode_browser_policy.py) и [browser-host/src](browser-host/src/). Инструкции подключения — в [OPENCODE.md](docs/OPENCODE.md). |

Qt-версия использует корневые `engine.py`, `llama_cpp.py`, `inventory.py`, `runtime_profiles.py` и `model_aliases.py`. `app.py`, `models_tab.py`, `launch.pyw` и `managed_server.py` обслуживают прежний Tkinter-интерфейс для сверки миграции. Запуск серверов из Qt принадлежит `backends/process.py`.

## Как читать результаты подбора

Кнопки «Остановить» рядом со статусом на экранах запуска и чата и в общей строке состояния используют одно действие
в `Main.qml`. При подтверждении сверяется идентификатор активной сессии, поскольку выбор модели
в списке и работающая модель могут различаться. Это проверяет `test_studio_launch_profile_ui.py`.

- **Измерение и выбор.** [adaptive_workload.py](src/model_studio/benchmarks/adaptive_workload.py)
  задаёт синтетические задания, проверку ответа и поля замера. Короткий сценарий OpenCode проверяет, как модель
  формирует структурированный вызов `read_file` и использует результат из тестовой оснастки.
  [agent.py](src/model_studio/benchmarks/agent.py)
  отдельно воспроизводит фиксированную историю и длину вывода с управляемым кешированием, чтобы сравнивать
  скорость при одинаковом объёме. [prepare_result](src/model_studio/benchmarks/research.py) проверяет идентичность,
  среду и фактическую конфигурацию. При неожиданном победителе сначала смотрите `blocking_reasons`, подтверждение
  задания и времена каждого хода, затем `_winner_eligible`, `_choose` и `persist_decision` в
  [adaptive.py](src/model_studio/benchmarks/adaptive.py). Ручной эксперимент использует один декартов план
  для preview и исполнителя, подпись защищает от запуска устаревшего черновика. Старые `scope=full/mtp` остаются
  в `research.py`.
- **Практическое равенство и окно.** `_opencode_time_tied` считает времена полной задачи сопоставимыми при разнице
  не больше `max(2 с, 7,5% меньшего времени)`. `_choose` предпочитает более широкое окно среди отзывчивых кандидатов,
  а `persist_decision` использует отдельное доказательство инструментальной истории. При его отсутствии короткий
  замер даёт предварительный профиль. Сверяйте отдельно запрошенный максимум, подтверждённое сервером окно и
  фактически принятый полезный объём. `_history_window_plan` может использовать совместимые ряды для выбора
  стартовой точки и медленной границы. Для каждого окна берётся медиана всех совместимых замеров
  последней представленной серии. Для строки без идентификатора серии используется только её собственное время.
  Тест `test_window_anchor_uses_all_matching_trials_from_the_latest_series` проверяет выброс и изоляцию серий.
  Запуск с большим окном подтверждает готовность runtime с таким окном,
  а короткий сценарий проверяет только переданный объём входа.
- **Ошибка при подборе окна.** В [adaptive.py](src/model_studio/benchmarks/adaptive.py) ветка
  ошибок `_memory_pressure` использует `_allocation_failure`. Журнал запуска может содержать обычную
  статистику памяти даже при ошибке контекста. В [test_studio_adaptive.py](tests/test_studio_adaptive.py)
  проверены следующие запуски после несовпадения окна, сообщения сервера со статистикой памяти и OOM.
- **Контролируемая пара KV.** `_kv_is_downgrade`, `_kv_time_gain` и `_kv_downgrade_reason` в
  [adaptive.py](src/model_studio/benchmarks/adaptive.py) сравнивают `f16`, `q8_0`, `q4_0` при равном фактическом окне
  и прочих настройках. Более компактный формат обосновывают измеренным преимуществом размещения либо выигрышем
  полной задачи строго больше `max(2 с, 15% времени точного формата)`. Этот выигрыш должен сохраниться в паре
  повторов. Ветке без пары повторов дополнительно нужен измеренный выигрыш вдвое. `winner_kv_reason` хранит
  основание выбора. Если меняете порог, проверяйте границу, совпадение настроек и противоположный результат повтора.
  [moe_cache.py](src/model_studio/benchmarks/moe_cache.py) меняет один явно настроенный аргумент. Журнал запуска
  подтверждает размер выделенного кэша, аппаратная телеметрия показывает память всего GPU, буферы весов учитываются
  отдельно.
- **Контролируемая пара MTP.** `challenge_mtp_at_final_window`, `_same_mtp_pair` и `_decode_advantage` в
  [adaptive.py](src/model_studio/benchmarks/adaptive.py) проверяют эффект на итоговом окне при неизменных KV, профиле
  и размещении. Короткие ответы разной длины могут менять наблюдаемую скорость декодирования. Для выбора по
  скорости генерации нужны исходная и повторная пары, не менее 48 токенов ответа на сценарий, не менее 80% длины
  в каждом соответствующем ходе и выигрыш свыше 7,5% в обеих парах. В
  [prepare_result](src/model_studio/benchmarks/research.py) положительный `draft_n` отдельного хода подтверждает
  использование MTP даже при отсутствующем общем счётчике. `_mtp_control_pair` и `_mtp_time_assessment` в
  [decision.py](src/model_studio/benchmarks/decision.py) используют сопоставимые строки и различают равное время
  и неподтверждённое ускорение.
- **Объяснение рекомендации.** Кнопка «Почему так?» открывает `decision_job_id` из `saved_goal_profiles`.
  При повторном использовании `research_id` строки ведёт в исходную серию, где сравнения могли быть другими.
  `describe_adaptive_result` → `decision_view` строит `decision_items` для экрана и отчёта только по шагам
  выбранного задания. Сверяйте обе конфигурации, среду, артефакт и сценарий. Архивный повтор берите по
  `confirmation_result_ids`, для старых заданий допустимы только явные собственные шаги повтора.
  Тайм-аут не даёт времени завершения. См. `test_decision_view_separates_timeout_from_measured_cost_and_rejects_other_jobs`
  и `test_decision_mtp_speed_requires_two_linked_repeats_with_matching_lengths` в [test_studio_adaptive.py](tests/test_studio_adaptive.py).
- **Дедлайны и видимый ответ.** В [adaptive_workload.py](src/model_studio/benchmarks/adaptive_workload.py)
  `FIRST_USEFUL_SECONDS` и `TURN_SECONDS` ограничивают первый полезный результат и полный ход OpenCode
  30 и 75 секундами соответственно. `STARTUP_SECONDS` в [adaptive.py](src/model_studio/benchmarks/adaptive.py)
  задаёт отдельный предел ожидания запуска,
  бюджет задания и ручная отмена действуют через lease. Перед повтором `confirm_pair` оценивает полное время
  каждого недостающего замера по исходному запуску финалиста. Тест `test_confirmation_budget_includes_startup_of_the_missing_finalist`
  ловит запуск повтора, когда в бюджет помещается только сам сценарий. [InterruptibleReader](engine.py) проверяет отмену во время
  ожидания HTTP. `measure_tool_context` строит инструментальную историю через `/apply-template` и `/tokenize`,
  проверяет счётчики `/completion` и извлечение из видимого ответа. У закрывающего маркера рассуждений может
  быть пустой текстовый фрагмент, поэтому разбор учитывает и шаблон с открытым маркером, и ID контрольного токена.
  `answer_parser_version`, `reasoning_ended` и `final_answer_seen` помогают отличить проблему протокола от ошибки
  извлечения.
- **Новый подбор и продолжение.** В [experiments.py](src/model_studio/desktop/experiments.py) передавайте
  `skip_existing` из обоих режимов. Без флажка автоподбор не выбирает стартовое окно по старым сериям.
  При продолжении сохраняйте право на проверенные шаги этого же задания. В `verify_tool_finalist` успешный
  промежуточный объём истории ещё не завершает прерванную серию. Учитывайте прогноз ожидания следующего
  объёма и проверяйте отмену после последнего замера. См. `test_resume_after_first_history_probe_measures_only_missing_sizes`
  и `test_resume_with_reuse_observes_latency_of_saved_probe` в [test_studio_adaptive.py](tests/test_studio_adaptive.py).
- **Повторное использование и чтение архива.** `_reuse` сверяет цель, методику, количество прогонов, модель,
  проектор, среду и точную конфигурацию. `matching_tool_context` связывает короткий замер с отдельным подходящим
  доказательством длинного ввода. `_matching_failed_tool_context` повторно использует только однозначную ошибку
  извлечения при полностью принятом вводе и видимом ответе, разобранном исправленной версией. Прежняя положительная
  проверка сохраняет силу при совпадении условий. Совместимый архив может подсказать следующий запуск без права
  заменить им замер. [current_window_candidate](src/model_studio/benchmarks/recommendations.py) заново оценивает
  подходящие предварительные результаты при чтении, сохраняя исходные строки, `winner_result_id` и даты. История
  рекомендаций загружается отдельно от страниц карточек. Сравнение или проекция никогда сами не запускают модель.

## Проверка длинной сессии

`measure_deep_session` сравнивает время обработки и продолжения на историях 4K и `min(120 K, 15/16 фактического окна)`.
`resolve_deep_depth` требует длинную цель от 8192 токенов. На каждой глубине второй запрос использует точный префикс
и токены предыдущего ответа. Сверяйте `timings.cache_n`, полный вход, усечение и запас под продолжение. Первый проход
тоже может переиспользовать часть префикса, поэтому опирайтесь на фактические счётчики. Время первого токена и
первого видимого текста различается. В том же прогоне `fact_check` проверяет три факта в начале, середине и конце
длинной истории. `visible_answer` и `positions` описывают то, что модель действительно вывела. Отдельная проверка
инструментальной истории для основного подбора остаётся в `adaptive_workload.measure_tool_context`.

У выбранной конфигурации есть отдельное действие «Проверить длинную сессию». `prepare_deep_session` проверяет
модель, проектор и среду. `find_deep_session` повторно использует результат для того же исходного замера, метода
`studio-deep-session-v2`, конфигурации и условий. Записи `studio-deep-session-v1` доступны со своими
показателями скорости и предложением запустить проверку фактов. При новом запуске `run_deep_session` берёт
эксклюзивный lease, сохраняет четыре замера времени и отдельный результат проверки фактов, затем восстанавливает
исходное состояние. Результат хранится отдельной строкой истории. Для сводок запуска и исследования
`deep_session_summary` учитывает максимальную глубину с полным извлечением на той же конфигурации.
Старая проверка скорости и частично найденные факты эту глубину не увеличивают. Исходный победитель и рейтинги сохраняют
свои доказательства.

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
- Данные находятся в `%LOCALAPPDATA%/ModelStudio`, `MODEL_STUDIO_DATA_DIR` переопределяет этот путь. Для тестов выделяйте отдельный каталог. Диагностика истории пользователя использует чтение или копию БД. [Инструкция для MSIX](docs/BUILD.md#launching-from-an-msix-development-host) объясняет виртуализацию AppData и штатный запуск через [tools/start_windows.ps1](tools/start_windows.ps1). Не заменяйте действующую БД устаревшей перенаправленной копией. Повторная сборка сохраняет установленную версию и переиспользует проверенный `build/staged-release`. Держите одну проверенную предыдущую версию в `build/rollback/ModelStudio`. [Порядок замены и отката](docs/BUILD.md#opencode-browser-companion).
- `.venv/`, `dist/`, `build/`, `.test-data/`, `.test-artifacts/`, модели, скачанные runtime, журналы, backup и локальные настройки не входят в коммит. Снимки в `docs/design-v2/qa/` хранятся намеренно. Перед публикацией проверяйте их на личные данные. Лицензия сторонних иконок находится в [icons/LICENSE](src/model_studio/desktop/qml/icons/LICENSE).
- [integrations/codex.py](src/model_studio/integrations/codex.py) атомарно публикует `logs/codex-session.json` из `SessionController._state`. Публичный контракт включает только разрешённые поля активного соединения и состояния. Проверяйте, что файл не содержит конфигурацию, секреты, содержимое чатов или незапущенный черновик. Проверки находятся в [test_studio_codex.py](tests/test_studio_codex.py) и [test_studio_session.py](tests/test_studio_session.py).
