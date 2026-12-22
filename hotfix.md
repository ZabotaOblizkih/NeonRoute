# История изменений и релизов NeonRoute

## Патчлог: понятные Fluent-подсказки в настройках текстовой модели (2026-12-22)

> **Ключевое обновление:** диалог «Настройка текстовой модели…» получил единые понятные подсказки для всех девяти параметров сэмплинга и кнопок, оформленные тем же Fluent-механизмом, что и подсказки статус-бара.

### Что изменилось

#### Общий Fluent-механизм подсказок (`ui/common/tooltip_utils.py`, `ui/components/bottom_status_bar.py`)

- Существующие `StatusToolTip` и `StatusToolTipFilter` вынесены из `bottom_status_bar.py` в `ui/common/tooltip_utils.py` без изменения поведения: перенос длинного текста, ограничение ширины 360 px, простой текст без HTML, без тени.
- Статус-бар и диалог настройки текстовой модели используют один и тот же класс подсказки; новые виды подсказок и отдельные стили не добавлялись.

#### Подсказки в диалоге настроек текстовой модели (`ui/dialogs/model_sampling_dialog.py`)

- Для всех девяти настроек — температуры, Min-P, Top-P, штрафа за повторы, DRY, вероятности и порога XTC, максимума токенов и контекстного окна — добавлены или переписаны простыми словами подсказки. Один и тот же текст показывается на подписи, поле ввода и ползунке.
- К каждому элементу с подсказкой подключён общий Fluent-фильтр с задержкой 250 мс и позиционированием сверху.
- Динамические подсказки для режима «Инженер» и облачной модели упрощены и продолжают работать поверх заранее установленного фильтра без дублирования. В режиме «Инженер» подсказка на активной подписи объясняет, почему DRY или XTC заблокированы.
- Добавлены краткие подсказки для кнопок «Автонастройка», «Авто», «Сбросить по умолчанию», «Отмена» и «Сохранить».

### Тесты

- Добавлены проверки в `tests/ui/test_model_sampling_dialog.py`: наличие непустой общей подсказки и ровно одного Fluent-фильтра у всех настроек и кнопок, использование `StatusToolTip` с переносом текста и без тени, обновление подсказок для режима «Инженер».
- `tests/ui/test_model_sampling_dialog.py` и `tests/ui/test_bottom_status_bar.py` → **64 passed**.
- Связанные тесты геометрии спинбоксов, адаптивного контекста и облачного режима → **3 passed**.
- `ruff check` по изменённым файлам → без замечаний.

---

## Патчлог: удаление устаревшего Skills Hub «Знания инженера» (2026-12-22)

> **Ключевое обновление:** из интерфейса и кодовой базы удалён редактор «Знания инженера» и его FastEmbed-роутер. Активный инженерный путь DSH использует собственные навыки; legacy-конвейер больше не зависит от пользовательских архетипов и их правил.

### Что изменилось

- Удалены пункт верхнего меню и карточка настроек, открывавшие `EngineerSkillsDialog`; удалены сам диалог, его контроллер открытия, `services/engineer_skill_router.py` и пять PNG-иконок из `data/skill_icons/`.
- Удалены связанные с роутером UI-состояния и меню: подменю «Скиллы разработки» в контекстном меню аватара, сохранение/чтение `active_engineer_skill`, автоматический бейдж архетипа в карточке задачи Инженера.
- Из legacy-конвейера (`EngineerPlanner`, `SubagentEngineer`, `EngineerContext`, `EngineerPrompts`, `ContextWindowBuilder`) удалены выбор и инъекция пользовательских правил Архитектора/Работяги и метаданные `skill_id`; TDD-ветка по-прежнему определяется форматом артефакта `module`.
- Из периметра целостности и документации удалены ссылки на `data/skill_icons/`, меню и редактор; актуализированы описание legacy-слоя, навигация и контрактные тесты.

### Тесты

- `pytest -q -n 0 tests/smoke/test_engineer_e2e_smoke.py tests/integration/test_engineer_tdd_pipeline.py tests/unit/test_engineer_audit_routing.py tests/ui/test_engineer_task_card.py tests/ui/test_dsh_engineer_controller.py tests/unit/test_engineer_mixed_cycle.py tests/unit/test_engineer_tool_specs.py tests/unit/test_thinking_tokens_and_anti_loop.py tests/smoke/test_core_lifecycle_e2e_smoke.py tests/ui/test_settings_dialog.py tests/ui/test_dsh_history_persistence.py tests/ui/test_dsh_user_question_dialog.py tests/unit/test_dsh_tool_event_normalizer.py tests/unit/test_dsh_compaction_profile.py tests/integration/test_dsh_agent_runtime.py tests/integration/test_dsh_model_gateway.py tests/ui/test_dsh_todo_panel.py tests/unit/test_integrity_and_updates.py tests/ui/test_controllers_contracts.py` → **196 passed**, 1 warning.
- Полный прогон `pytest -q` → **1898 passed, 6 skipped, 16 warnings in 83.94s**.

---

## Патчлог: фоновый пайплайн накопления веб-опыта (`web_cache`) (2026-12-21)

> **Ключевое обновление:** добавлен фоновый конвейер дистилляции долгоживущих результатов `web_search` / `fetch_webpage` в локальную базу знаний `knowledge_base/web_cache/<topic_slug>.md` с устойчивой очередью `data/web_research_queue/`, 3-ступенчатым фильтром одноразовых запросов, переиспользованием существующих `topic_slug`, оптимизатором сжатия и безопасным восстановлением/завершением.

### Что изменилось

#### Новый модуль `services/web_research_cache.py`

- **Очередь и атомарное хранилище:** сырые результаты `web_search` / `fetch_webpage` сохраняются в `data/web_research_queue/pending_<ts>_<short_id>.json`, а дистиллированные заметки — в `knowledge_base/web_cache/<topic_slug>.md` с YAML frontmatter (`source: web_research`, `topic`, `updated_at`, `urls`). Все записи выполняются атомарно через `.tmp` → `os.replace()`; исходный `pending_*.json` удаляется только после успешного сохранения или `SKIP`.
- **3-ступенчатый фильтр:**
  1. Проверка инструментов: пропуск ходов без валидных `web_search` / `fetch_webpage`, `get_weather`-only и завершённых с ошибкой или отменой.
  2. Категорийные эвристики (`temporal`, `finance_prices`, `logistics_travel`, `weather_nature`, `navigation`) с нормализацией `ё -> е`, порогом длины `< 200` символов, allowlist-исключениями для долгоживущего контекста (`механика`, `гайд`, `как работает`, `обзор`, `сравнение`, `в игре`, `крафт`, `лор`, `сюжет`, `билд`, `характеристики`, `оптимизация`, `настройка`, `архитектура`) и жёстким отсевом `погода` / `прогноз` / `пробки` / `курс`.
  3. Один вызов LLM (`enable_thinking=False`, `id_slot=None`, `abort_event=task.is_aborted`): явный `SKIP` для цен на билеты/авиабилеты/отели/товары/услуги, расписаний, маршрутов, часов работы, новостей дня, погоды и курсов/котировок, либо JSON `{topic_slug, title, summary}` с санитизацией `topic_slug` в безопасный lowercase `[a-z0-9_]` без path traversal.
- **Переиспользование тем и оптимизатор:** `_list_existing_topic_slugs()` (до 80 `*.md` в `web_cache/`, новые первыми, без скрытых/временных файлов) передаёт список существующих `topic_slug` в user-промпт дистиллятора, чтобы уточняющие вопросы дополняли существующую заметку вместо создания узких дублей. Если тело заметки превышает `3000` символов, запускается сжатие до `~2000` символов с удалением `<think>`-тегов и проверкой реального уменьшения размера.
- **Фоновый запуск и отказоустойчивость:** обработка выполняется через глобальный `TaskQueueWorker` с `PRIORITY_LOW`. Реализованы `cleanup_and_resume_on_startup()` (удаление осиротевших `*.tmp` и повторная постановка оставшихся `pending_*.json`) и `wait_for_active_tasks(timeout=3.5)`.
- **Логирование:** однострочный структурированный формат `[WebResearchCache]` с полями `decision`, `reason` (`ephemeral_keyword:<category>`), `status`, `topic_slug`, `existing_topics`, `action`, `chars_before`/`chars_after`, `duration_ms` без дампа сырого HTML.

#### Рекурсивная индексация, frontmatter и приоритет (`services/markdown_chunker.py`, `services/knowledge_watcher.py`, `services/knowledge_manager.py`, `services/assistant_prompt_builder.py`)

- В `services/markdown_chunker.py` добавлена функция `strip_frontmatter(text) -> tuple[dict, str]`, вызываемая перед нарезкой на чанки и в `KnowledgeManager.extract_triggers()`, чтобы YAML-метаданные не попадали в BM25/dense-индекс и триггеры.
- `KnowledgeWatcher` переведён на рекурсивный обход подкаталогов (`_scan_files`) с POSIX `relative_path` и динамическим добавлением нескрытых подкаталогов (`web_cache/`) в `QFileSystemWatcher` (игнор `*.tmp`, скрытых файлов и debounce `2000 мс` сохранены).
- `KnowledgeManager.scan_and_sync()` выполняет рекурсивный обход с фильтром скрытых файлов/папок, хранит POSIX `relative_path` (формируя `chunk_id` вида `web_cache/<slug>.md#c0`), пробрасывает `source` и `frontmatter_updated_at` в `registry.json`. В `delete_file()` и `get_document_knowledge_snippet()` сохраняется подпапка с проверкой `is_relative_to`.
- В `KnowledgeManager.find_relevant_documents()` добавлен множитель приоритета `0.85` для документов `web_cache/` (после clamping к `1.0`), чтобы ручные документы из корня ранжировались выше.
- В `AssistantPromptBuilder.build_knowledge_context()` для файлов из `web_cache/` в тег `<Document ...>` добавляются атрибуты `source="web_cache"` и `updated="YYYY-MM-DD"`.

#### Точки интеграции в жизненном цикле (`ui/controllers/assistant_flow_controller.py`, `ui/main_window.py`, `ui/workers/shutdown_worker.py`)

- `AssistantFlowControllerMixin`: постановка задачи в `web_research_cache` после чтения `pending_tool_trace` и до его очистки (`_pending_assistant_tool_trace = None`).
- `MainWindow._release_startup_barrier()`: вызов `cleanup_and_resume_on_startup()`.
- `ShutdownWorker.run()`: вызов `wait_for_active_tasks(timeout=3.5)` перед `task_queue.stop()` (в пределах watchdog `8.0` с).

### Тесты

- Добавлен [tests/unit/test_web_research_cache.py](file:///c:/NeonRoute/tests/unit/test_web_research_cache.py) (строго на `tmp_path`, без обращения к рабочим `knowledge_base/` и `data/`):
  - `pytest tests/unit/test_web_research_cache.py -q` → `7 passed in 2.41s`.
  - Регрессия по `*knowledge*`, `*chunker*`, `*prompt_builder*`, `*shutdown*` → `2 passed, 8 warnings in 6.33s`.

---

## Патчлог: устранение зависания UI при загрузке модели `llama-server` (2026-12-21)

> **Ключевое обновление:** главный поток PyQt6 больше не блокируется на `ProcessManager._process_lock` во время загрузки модели, а `ServerState.READY` публикуется только после завершения post-ready инициализации.

### Что изменилось

#### Сужен захват `_process_lock` (`services/process_manager.py`)

- Запуск сериализуется отдельным `_startup_lock`; `_process_lock` удерживается только для коротких операций с разделяемым состоянием: регистрации процесса и `_process_generation`, обновления `_server_state`, флагов ошибок и ссылки `_llama_process`.
- `_wait_for_server_ready()`, запрос `/props` и восстановление KV-слота выполняются без удержания `_process_lock`. После каждого I/O-этапа проверяется актуальность `process_generation` и конкретного процесса; при устаревшем поколении состояние не переводится в `READY`.
- Перед `Popen` под коротким lock проверяется, что запуск не был отменён остановкой или вытеснением.

#### Очистка KV-кэша вынесена из GUI-потока (`services/process_manager.py`, `ui/controllers/session_controller.py`, `ui/controllers/dialog_controller.py`)

- Добавлен `ProcessManager.clear_kv_slot_cache_async()` с фоновым daemon-потоком.
- При `_create_new_session(..., is_initial=True)` очистка KV-кэша пропускается.
- Обычное создание сессии и оба GUI-пути сохранения параметров контекста используют асинхронную очистку вместо синхронного захвата `_process_lock` и файлового ввода-вывода.

#### `READY` публикуется после реальной готовности (`services/process_manager.py`)

- После успешного `/v1/models` сервер остаётся в промежуточном состоянии.
- `ServerState.READY` и `lms_status_changed(True, ...)` испускаются только после завершения `/props`, попытки восстановления KV-слота и повторной проверки актуальности процесса и поколения.

### Тесты

- Новые и изменённые тесты под `pytest-xdist auto`: `12 passed`.
- Затронутые unit/UI-тесты: `116 passed`.
- Startup-smoke, MTP, layer budgeter и fault tolerance: `43 passed`.
- `tests/ui/test_main_window_baseline.py` и `tests/unit/test_lm_studio.py`: `90 passed`.
- Все проверки проводились с моками и `tmp_path`, без реального запуска `llama-server`.

---

## Патчлог: флаги llama-server, отказ от `<think>`-prefill, сэмплинг DRY/XTC и защита кода в regex (2026-12-21)

> **Ключевое обновление:** запуск `llama-server.exe` получил автодетект и передачу `--jinja` и `--reasoning-format deepseek`, удалён принудительный assistant prefill `<think>\n\n</think>\n\n` из `LMStudioClient`, смягчён дефолтный сэмплинг DRY/XTC в режиме «Ассистент» с устранением хардкода DRY-параметров и исправлена потеря `0.0` у `repetition_penalty`, а фильтрация `<think>`/`</think>` в истории и ответах защищена от вырезания Markdown-блоков кода.

### Что изменилось

#### Флаги запуска `llama-server` (`services/server_config.py`, `services/process_manager.py`)

- Проверена поддержка флагов локальным `llama-server.exe` (`llama.cpp-win-x86_64-nvidia-cuda12-avx2-2.87.0`): бинарник поддерживает `--jinja` и `--reasoning-format` (`none`, `deepseek`, `deepseek-legacy`).
- Добавлен кэшируемый метод `ServerConfigResolver.resolve_chat_reasoning_args(server_exe, cuda_dir)` по аналогии с `resolve_mtp_args` и `resolve_swa_checkpoint_args`: зондирует `--help`, добавляет `--jinja` и `--reasoning-format deepseek` только при их поддержке бинарником (при недоступности `--help`-пробы возвращает `["--jinja"]`).
- `ProcessManager.start_llama_server_sync()` добавляет полученные флаги в CLI запуска `llama-server`.

#### Отказ от принудительного `<think>`-prefill (`services/lm_studio.py`)

- Из `LMStudioClient.chat_completion()` удалена автоматическая вставка фейкового сообщения `{"role": "assistant", "content": "<think>\n\n</think>\n\n"}` при `enable_thinking is False` и отсутствии `response_format`.
- Управление режимом размышлений полностью передано серверу через `--jinja`, `--reasoning-format deepseek` и `chat_template_kwargs: {"enable_thinking": ..., "thinking": ...}`.
- Обновлены соответствующие ожидания в `tests/unit/test_lm_studio.py`.

#### Сэмплинг DRY / XTC и `repetition_penalty` (`config.py`, `ui/controllers/assistant_flow_controller.py`, `services/lm_studio.py`)

- В `MODE_PROFILES["assistant"]["sampling"]` изменены значения по умолчанию: `dry_multiplier: 0.80 -> 0.20`, `xtc_probability: 0.20 -> 0.00`. Профиль `roleplay` оставлен без изменений.
- В `AssistantFlowControllerMixin` убран хардкод `dry_base=1.75`, `dry_allowed_length=2`, `dry_penalty_last_n=0`: значения читаются из `eff_sampling`, а дефолты подставляются только при отсутствии ключа или `None`.
- В `LMStudioClient.chat_completion()` исправлен разбор `rep_val`: оператор `or` заменён на явную проверку `is None`, чтобы `repetition_penalty=0.0` не считалось ложным.

#### Защита Markdown-кода от regex удаления мыслей (`services/context_window_builder.py`, `services/regex_filter.py`)

- В `ContextWindowBuilder.prepare_history_for_llm()` (для `str` и `list`-контента) перед удалением `<think|analyze|thought|reasoning>` добавлено маскирование блоков кода через `TextRegexFilter.mask_markdown_code()` → `TextRegexFilter.strip_thought_blocks(..., mask_code=False)` → `TextRegexFilter.restore_markdown_code()`, чтобы примеры кода в истории не вырезались.
- Из `TextRegexFilter.mask_markdown_code()` убрано ограничение, отказывавшееся маскировать сниппеты с одиночным `</think>` без открывающего тега — теперь инлайн-код `` `</think>` `` и fenced-блоки с незакрытым `<think>` не вызывают срабатывание `_RE_IMPLICIT_THOUGHT_CLOSE` и не съедают ответ.

### Тесты

- `pytest -q tests/unit/test_lm_studio.py tests/unit/test_markdown_sanitization.py tests/unit/test_thought_stream_parser.py tests/unit/test_per_chat_model_and_thinking.py tests/unit/test_llm_catalog_service.py tests/unit/test_thinking_tokens_and_anti_loop.py tests/ui/test_model_sampling_dialog.py`: `142 passed, 8 warnings`.
- Прямая проверка на локальном `llama-server.exe`: `ServerConfigResolver.resolve_chat_reasoning_args()` возвращает `['--jinja', '--reasoning-format', 'deepseek']`.
- Прямая проверка `TextRegexFilter.strip_thought_blocks()` подтвердила сохранение инлайн-кода `` `</think>` `` и fenced-блоков с незакрытым `<think>`.

---

## Патчлог: «Дела» DSH, потоковый вывод и защита от утечки compaction (2026-12-21)

> **Ключевое обновление:** режим «Инженер» получил штатную per-session панель «Дела» по каноническим `todo/write`-снимкам и детерминированный Fluent-прогресс её выполнения, живой вывод текста и мыслей из loopback-шлюза DSH с attempt-scoped допуском дельт и сверкой с canonical `assistant/message`, а также защиту от попадания служебных compaction-вызовов в ответ, мысли и сохраняемую историю.

### Что изменилось

#### «Дела»: канонический `todo/write` и отдельный прогресс

- **Панель «Дела» (`ui/widgets/dsh_todo_panel.py`, `ui/components/chat_input_panel.py`):** добавлен отдельный верхний слот композера — компактная Fluent-пилюля «Дела» со счётчиками статусов и раскрываемая карточка со скроллом до 260 px. Пункты отображаются по каноническим статусам DSH: `in_progress` — спиннером во время активного хода, `pending` — нейтральной точкой, `completed` — приглушённой Fluent-галочкой.
- **Источник истины и per-session хранение (`ui/controllers/dsh_engineer_controller.py`):** список обновляется только из `session.event` типа `todo/write` и только полной заменой `data.todos`; пустой массив очищает и скрывает панель. Добавлено ограничение до 100 пунктов и строгая проверка `content`/`status`; несколько `in_progress` допустимы. Снимок хранится по `owner_session_id` в словаре и в поле сессии `dsh_todo_snapshot` (`schema_version: 1`, `owner_session_id`, `todos`, `updated_at`).
- **Жизненный цикл и изоляция сессий:** `turn/start` очищает показанный снимок сессии; `turn/end` любого вида сохраняет последний принятый список, но останавливает визуальные спиннеры без переписывания статусов; переключение сессии и загрузка истории показывают снимок именно выбранной сессии. События старого worker-а не создают и не изменяют карточки, шаги или «Дела» новой сессии. `tool/call` с `todo_write` по-прежнему остаётся в шагах выполнения, но снимок «Дел» не меняет.
- **Детерминированный Fluent-прогресс:** бесконечная `IndeterminateProgressBar` удалена из `EngineerTaskCardWidget` и больше не запускается на `turn/start`, `step/start`, `assistant/message`, `tool/call`, `tool/result`, `turn/end`, отмене или teardown. Вместо неё внутри `DshTodoPanel` используется `qfluentwidgets.ProgressBar(useAni=False)`, который появляется только при непустом списке, показывает `completed / total`, скрывается и сбрасывается при `[]`/`None`, сохраняет достигнутое значение после `turn/end` и при смене сессии. Цвета — приглушённый Fluent-синий: `#5C82A8` для светлой темы и `#789DC2` для тёмной; трек — сине-серый `#DCE5EE` / полупрозрачный тёмный сине-серый.

#### Настоящий потоковый вывод текста и мыслей

- **Поток из шлюза (`services/dsh_model_gateway.py`, `services/dsh_agent_runtime.py`):** `DshModelGateway` получил потокобезопасный `delta_callback(chunk_type, text)` и извлекает `text-delta`/`reasoning-delta` из OpenAI-совместимых SSE-чанков по мере их фактического поступления. `DshAgentRuntime` пробрасывает callback из loopback-шлюза; в `MainWindow` добавлен отдельный Qt-сигнал `_sig_dsh_live_delta` с `QueuedConnection`, не смешивающий живые дельты с durable `session.event`.
- **Попытка шага как область действия (`ui/controllers/dsh_engineer_controller.py`):** приём дельт открывается на `step/start` и разрешён только внутри текущей агентной попытки. `assistant/message` закрывает её после сверки; `assistant/attempt` откатывает preview неудачной попытки и оставляет шаг открытым для retry; `step/end`, `compaction/start`, `turn/end`, отмена, teardown и смена сессии закрывают и очищают попытку. Compaction и дочерние LLM-вызовы во время инструментов больше не попадают в видимый ответ или мысли родительского агента.
- **Canonical reconciliation вместо глобальных флагов:** live-текст и live-рассуждения накапливаются в отдельных attempt-буферах вместе с baseline до начала попытки. При приходе `assistant/message` они сравниваются с canonical-блоками DSH: совпадение исключает дубли, а любое расхождение откатывает preview к baseline и заново рендерит canonical-сообщение. `assistant/message` также исправлен так, чтобы массив `stream` DSH не трактовался как boolean-флаг. Незакоммиченный preview отбрасывается на `turn/end`/ошибке/отмене и не попадает в сохраняемую историю.
- **Плавная подача и мысли (`ui/controllers/dsh_engineer_controller.py`, `ui/components/thought_spoiler_widget.py`):** таймер текста переведён на 30 мс с выдачей следующего слова/короткого фрагмента (до 18 символов) вместо блоков по 24 символа; на нормальном `turn/end` остаток финализируется, после чего таймер явно останавливается. `ThoughtSpoilerWidget.append_thought_chunk()` заменяет повторный `setPlainText()` всего текста на инкрементальную вставку через `QTextCursor.insertText()` и прокручивает внутренний скролл вниз только если пользователь уже был внизу. Добавлен безопасный `restore_thought_text()` для отката live-превью; в `EngineerTaskCardWidget` добавлен соответствующий метод отката текста мыслей.
- **Автоскролл чата (`ui/controllers/chat_flow_controller.py`):** при `_is_at_bottom == True` мелкие потоковые приросты до 48 px больше не вызывают `_sync_scroll_to()` на каждом тике — «липкое дно» подтягивается не чаще ~12 раз/с, не сбрасывая уже идущую плавную прокрутку. При `_is_at_bottom == False` позиция пользователя по-прежнему строго сохраняется.

#### Совместимость и ограничения

- Файлы `bin/dsh/node_modules` не патчились; используется штатный JSON-RPC DSH и существующий loopback-шлюз. `DSH_MESSAGE_SCHEMA_VERSION = 2` не изменялся, todo-снимок хранится отдельным полем сессии со своей версией схемы.
- Исправление предотвращает новые утечки compaction-выводов и дублирование canonical-сообщений. Уже сохранённые в старых сессиях загрязнённые сообщения автоматически не переписываются.

### Тесты

- Целевые UI-тесты `test_dsh_todo_panel.py`, `test_dsh_engineer_controller.py`, `test_engineer_task_card.py`, `test_dsh_history_persistence.py`: `65 passed, 1 warning`. Покрыты замена/очистка снимка, per-session переключение, прогресс `completed / total`, скрытие и сброс прогресса, отсутствие бесконечной полоски, attempt-scoped gate, compaction между шагами и во время открытой попытки, откат retry, canonical reconciliation и откат мыслей.
- Дополнительные UI-проверки `test_chat_model_selector.py`, `test_main_window_baseline.py`: `19 passed, 1 warning`.
- DSH/gateway/runtime и нормализация: `test_dsh_model_gateway.py`, `test_dsh_agent_runtime.py`, `test_dsh_tool_event_normalizer.py`, `test_tool_presentation.py` — `88 passed, 1 warning`.
- `git diff --check`: успешно, замечаний по пробелам нет.

---

## Патчлог: runtime-контекст, телеметрия и статус-бар (2026-12-21)

> **Ключевое обновление:** ручные context-override получили единый потолок по железу и нативному GGUF, runtime-контекст процесса теперь доказывается с поколением и источником, телеметрия LLM хранит pending/known/raw-метрики и расхождение модели сервера, а статус-бар честно показывает отсутствующие данные, облачный prompt cache и реальный свободный контекст.

### Что изменилось

#### Runtime-контекст и потолки ручного override

- **`ModelContextCeiling` и `resolve_manual_context_ceiling()` (`services/context_resolver.py`):** ручной лимит модели ограничивается `HARDWARE_MAX_CONTEXT_LENGTH` и известным `context_length` из GGUF; добавлены флаги `native_ctx_known` и `clamped_by_native`.
- **`LayerBudgeter.get_manual_context_ceiling()` (`services/layer_budgeter.py`):** единый расчёт потолка для резолвера контекста и оценки VRAM; в лог добавлены `native_ctx_known` и `clamped_by_native`.
- **`RuntimeContextEvidence` (`services/process_manager.py`):** у runtime-контекста появились `context_tokens`, `source` (`process_args` / `cli_load` / `server_props`), `generation` и `slots_total`. `/props` и `/slots` обновляют свидетельство только для текущего поколения процесса; устаревшие и более слабые источники игнорируются. Наружу доступны `runtime_context` и `_process_generation`.
- **Тесты:** добавлены `tests/unit/test_context_override_ceiling.py` и `tests/unit/test_process_runtime_context.py`.

#### Телеметрия LLM-вызовов и provenance кэша

- **Идентичность модели (`services/lm_studio.py`):** `server_model_id` извлекается из SSE/JSON отдельно от `requested_model_id`; фиксируется `model_mismatch` с предупреждением в лог. Для локального и DSH-путей сохраняются raw `cache_n`/`prompt_n`, передаются `process_generation` и `runtime_context_source`.
- **`CacheState` / `build_cache_state()` (`services/telemetry.py`):** добавлены `known`, `pending`, raw `cache_n`/`prompt_n`, `requested_model_id`, `server_model_id`, `model_mismatch`, `process_generation` и `runtime_context_source`. Локальный fallback использует `usage.cached_tokens` только при отсутствии `timings.cache_n` и сохраняет `source="server_usage"`; hit rate никогда не строится из `estimate`. Поддержано явное `pending`-состояние.
- **`ContextSnapshot` / `TurnMetrics` / `SessionMetrics`:** добавлены pending/request/model mismatch/runtime provenance, `llm_calls` и `aggregation_scope`. `turns` теперь считает ходы по `turn_id`, а `llm_calls` — фактические вызовы; агрегат кэша помечается `total_cached_tokens_known` / `total_cached_tokens_source`. DSH-вызовы явно помечаются scope `dsh_prompt`; схема `SessionMetrics` обновлена с чтением старых версий.
- **`TelemetryStore.begin_request()` (`services/telemetry_store.py`):** добавлено live `pending`-событие, сохраняющее `configured_limit`, `limit_source`, `model_id`, `backend_kind`, `process_generation`, `request_id` и runtime-source. Pending не персистится; при смене поколения процесса старые cache/context runtime-факты сбрасываются и не восстанавливаются привязкой сессии.
- **Тесты:** добавлен `tests/unit/test_telemetry_pr2.py`; проверки прогнаны вместе с `tests/unit/test_telemetry_contracts.py` и `tests/unit/test_lm_studio.py`.

#### Статус-бар и отображение контекста

- **Pending/known/reason (`ui/components/bottom_status_bar.py`):** незавершённый запрос показывает `…`, неподтверждённые данные — `—`, валидный `0%` остаётся `0%`; причина выводится в tooltip/detail-лог. Сессионный `Cached` скрывается за `—`, если агрегат не подтверждён.
- **Локальный и облачный кэш разделены:** облачный бэкенд использует `Prompt cache` и отдельные подписи/tooltip, локальный — `Кэш` и `KV-кэш`.
- **Фактический runtime-лимит:** при `runtime_limit_tokens > limit_tokens` процент, кольцо, `Свободно`, badge и `ContextUsageBar` считаются от эффективного лимита `max(configured_limit, runtime_limit)`, что устраняет ложный ноль свободного и расхождение с кольцом.
- **Fallback и mismatch:** `_metric_payloads()` и `_log_metric_details()` берут `model_id`/`backend_kind` из `ContextSnapshot`, если `CacheState` отсутствует; `model_mismatch` отражается в subtitle/tooltip/логе. Для оценок `System/History` под серверный `used_tokens` добавлена явная пометка о нормализации.
- **Тесты:** расширен `tests/ui/test_bottom_status_bar.py`; добавлены проверки pending/known, cloud/local-подписей, runtime-лимита, fallback/mismatch и нормализации.

### Тесты

- Runtime-контекст и ручные override: целевой прогон — `275 passed, 1 warning`.
- Телеметрия и LM-клиент: `test_telemetry_pr2.py`, `test_telemetry_contracts.py`, `test_lm_studio.py` — `127 passed, 1 warning`.
- Статус-бар и телеметрия: `test_bottom_status_bar.py`, `test_telemetry_contracts.py`, `test_telemetry_pr2.py` — `99 passed, 1 warning`; дополнительные потребители статус-бара — `39 passed, 1 warning`.

---

## v1.0.1.4-beta (2026-12-21)

> **Ключевое обновление:** нативный tool loop в режиме «Ассистент» (7 инструментов: погода `get_weather`, поиск по файлам `search_in_files`, управление напоминаниями `manage_reminders`, чтение веб-страниц `fetch_webpage` с SSRF-защитой, `web_search`, `inspect_pc`, `set_reminder`) с русскоязычными Fluent-плашками источников, штатное сжатие контекста DSH (`compaction-basic`) в режиме «Инженер», сохранение `ContextSnapshot` и KV-слота между перезапусками приложения с учётом SWA context checkpoint'ов для Gemma 4, а также телеметрия статус-бара для DSH, составная полоска заполнения контекста и полный перевод интерфейса «Инженера» на Fluent UI без эмодзи.

### Что изменилось

#### Режим «Ассистент»: нативный tool loop, 4 новых инструмента и Fluent-плашки

- **Опциональный нативный tool loop (`assistant_tools_enabled`):** добавлена поддержка нативных вызовов инструментов с сохранением атомарных tool-групп `assistant(tool_calls) + tool`, учётом размера tool-схем в контекстном бюджете и фоновым исполнением с `abort_event`. Исправлен залипший флаг `LMStudioClient._is_aborted`, из-за которого новый запрос мог прерываться до отправки в `llama-server`.
- **7 инструментов Ассистента (добавлены 4 новых):**
  - `get_weather` — погода и прогноз на 1–3 дня через Open-Meteo (без API-ключа, с per-turn кэшем).
  - `search_in_files` — read-only поиск подстроки внутри фиксированных областей `workspace`, `docs`, `downloads`, `desktop` с пропуском бинарных и чувствительных файлов.
  - `manage_reminders` — просмотр, завершение и удаление напоминаний (`list` / `complete` / `delete`).
  - `fetch_webpage` — загрузка и очистка HTML→текст с жёсткой SSRF-защитой на каждом шаге редиректа.
  - Также доступны `web_search` (DuckDuckGo с явным офлайн-статусом и дедупликацией), read-only `inspect_pc` и `set_reminder`.
- **Русскоязычные Fluent-плашки источников:** в бабле Ассистента появились плашки с Fluent-иконками (`GLOBE`, `FOLDER`, `CLOUD`, `CALENDAR`) и мягким затуханием краёв (`Edge Feathering`) — кликабельные домены веб-поиска, `ПК: <область>`, `Поиск: <область>`, `Погода: <город>`, `Напоминания` и статусы сети. Исправлен перехват команд удаления напоминаний/файлов и голых местоимений в Smart Forget.

#### Режим «Инженер» (DSH): сжатие контекста, телеметрия и Fluent UI

- **Штатное сжатие контекста DSH (`compaction-basic`):** в профиль `cordis.patch.yml` автоматически записывается политика сжатия под выбранное контекстное окно (`thresholdRatio`, `headroomTokens`, `maxTokens`, `retainTokens`); ручное окно остаётся приоритетным, а при нехватке бюджета автосжатие отключается.
- **Телеметрия статус-бара для DSH и полоска заполнения контекста:** DSH-пайплайн подключён к `TelemetryStore` с агрегацией всех вызовов хода в один `TurnMetrics` (реальные `tokens_per_second`, кэш и `ContextSnapshot`). В попапе «Контекст» добавлена составная полоска `ContextUsageBar` («Системный промт» / «История / ход» / «Резерв ответа» / «Свободно»), а подпись `System` переименована в «Системный промт».
- **Единый Fluent UI без эмодзи:** карточка задачи Инженера, консоль вывода, спойлеры мыслей, инспектор песочницы и компактные статусы переведены на единый реестр `services/tool_presentation.py` (35 активных и 8 условных инструментов с русскими заголовками), Fluent-иконки, theme-aware цвета и `Elided*`-подписи; исправлено наложение иконки на текст в `AdaptiveActionButton`.

#### KV-слоты, стабильность системного промпта и SWA checkpoint'ы (Gemma 4)

- **Сохранение `ContextSnapshot` и KV-слота между перезапусками:** очистка KV-слота больше не сбрасывает сохранённый контекст в UI, а `ProcessManager` сохраняет дамп при штатном закрытии и восстанавливает его при совпадении сессии, пути модели, `mtime` и параметров запуска.
- **Учёт SWA context checkpoint'ов при проверке размера дампа:** устранён ложный отказ восстановления KV-слота для SWA-моделей (например, Gemma-4 12B) — допустимый предел размера дампа теперь включает оценку цепочки checkpoint'ов (`1.5 × KV + SWA_max`).
- **Стабильность `messages[0]` и точный хэш префикса:** модификаторы `is_excel` / `is_word` вынесены из статического `messages[0]` в `<TurnContext>`, остаточные `system`-сообщения санитайзер вливает в последний `user`, а `Prompt prefix hash` считается по полному тексту `messages[0]`.

---

### Технический список изменений (Changelog)

- **Нативный tool loop Ассистента и новые инструменты (`services/tool_specs.py`, `assistant_flow.py`, `weather_service.py`, `pc_inspector.py`, `webpage_fetcher.py`, `web_search.py`, `tool_audit.py`, `tool_engine.py`, `memory_db.py`, `sandbox_manager.py`, `assistant_prompt_builder.py`, `context_window_builder.py`, `token_budget_manager.py`, `lm_studio.py`, `ui/controllers/assistant_flow_controller.py`, `chat_flow_controller.py`, `ui/components/chat_message_widget.py`):**
  - Добавлены плоские схемы и диспетчеризация `_ASSISTANT_TOOL_DISPATCH` для `set_reminder`, `inspect_pc`, `web_search`, `get_weather`, `search_in_files`, `manage_reminders`, `fetch_webpage`.
  - В `run_assistant_tool_loop()` исправлена проверка `client._is_aborted` на первом шаге (`steps == 0`), добавлены `_estimate_tool_loop_tokens()`, безопасная фильтрация кодов ошибок в `ToolAudit` (`log_tool_event`, `redact_tool_text`) и учёт tool-схем в `TokenBudgetManager.estimate_tools_tokens()` / `ContextWindowBuilder.fit_messages_for_tool_budget()`.
  - Реализованы `KnowledgeSourceChip` / `KnowledgeHUDWidget` с полями `kind`, `label`, `url`, `title` (без эмодзи) и сохранением `knowledge_sources` в `session.json`.
  - В `SandboxManager` исправлен `get_assistant_scope_root("workspace")` (возвращает общий `WORKSPACE_DIR`); в `MemoryDB.handle_memory_command()` добавлены `_NON_MEMORY_DELETE_TARGET_RE` и `_ANAPHORA_ONLY_DELETE_RE`; добавлены `delete_reminder()` и `include_done`.
- **Сжатие контекста DSH (`services/dsh_agent_runtime.py`):**
  - Добавлены `_build_dsh_compaction_policy()` и `_render_dsh_compaction_patch()` для записи `compaction-basic` в `cordis.patch.yml` с приоритетом явного `context_limit` в `_resolve_generation_profile()` и логированием итоговой политики.
- **KV-слоты, SWA checkpoint'ы и стабильность префикса (`services/layer_budgeter.py`, `server_config.py`, `process_manager.py`, `telemetry_store.py`, `ui/main_window.py`, `ui/workers/shutdown_worker.py`, `services/assistant_prompt_builder.py`, `context_window_builder.py`):**
  - Добавлены `LayerBudgeter.estimate_swa_checkpoint_max_mb()` и `ServerConfigResolver.compute_swa_checkpoint_min_step(active_ctx)`; порог проверки KV-дампа в `ProcessManager` обновлён до `1.5 × estimate_kv_cache_mb(...) + estimate_swa_checkpoint_max_mb(...)`.
  - Реализовано сохранение валидного KV-слота и `ContextSnapshot` через перезапуск приложения (`ShutdownWorker` передаёт `session_id` в `shutdown_all(..., preserve_kv_slot=True)`, атомарная запись `slot_metadata.json`).
  - `is_excel` / `is_word` перенесены в `<TurnContext>`, `sanitize_messages_for_strict_template()` больше не изменяет `messages[0]`, `Prompt prefix hash` считается по полному `messages[0]`.
- **Телеметрия DSH, полоска контекста и Fluent UI «Инженера» (`services/telemetry.py`, `lm_studio.py`, `dsh_model_gateway.py`, `dsh_agent_runtime.py`, `tool_presentation.py`, `dsh_tool_event_normalizer.py`, `thought_styles.py`, `ui/common/tool_icons.py`, `elided_label.py`, `ui/components/bottom_status_bar.py`, `workspace_inspector.py`, `thought_spoiler_widget.py`, `bubbles/workspace_cards.py`, `ui/widgets/engineer_task_card.py`, `ui/builders/chat_bubble_builder.py`):**
  - В `stream_agent_completion()` вынесен `_apply_sse_usage_and_timings()`, `DshModelGateway` отслеживает потоки через `wait_for_idle()`, а `DshAgentRuntime` агрегирует вызовы хода в один `TurnMetrics` с `neonroute_session_id`.
  - Добавлены `ContextSnapshot.free_tokens`, `context_usage_segments()` и виджет `ContextUsageBar` в `MetricFlyoutView`, подпись `System` переименована в «Системный промт».
  - Создан `services/tool_presentation.py` (`ToolPresentation`, `ToolStepView`, `schema_version = 2` и миграция v1), переведены карточка Инженера, консоль, спойлеры мыслей, `WorkspaceInspectorWidget` и `BottomStatusBar` на Fluent-иконки и theme-aware палитру; в `AdaptiveActionButton` добавлен icon-aware padding и пересчёт `sizeHint()`.

## v1.0.1.3-beta (2026-12-19)

> **Ключевое обновление:** переход режима «Инженер» на автономный CLI `@deepseek-ai/dsh` (`0.3.0-rc.3`) с полной интеграцией в установщик (`install.bat` и `Setup.exe`) и отображением созданных файлов результата (`deliverables/presented`), унификация реестра и прав инструментов (`TOOL_SPECS`), полноценный Read-Only аудит кода в границах `workspace`, единая диагностика стартовых флагов SD Forge (`--skip-torch-cuda-test`) с выводом в баг-репорты, прозрачный плавающий индикатор статуса в чате и приведение диалогов к единому стилю Fluent UI.

### Что изменилось

#### Режим «Инженер»: автономный `@deepseek-ai/dsh`, `deliverables/presented` и Read-Only аудит

- **Переход на автономный `@deepseek-ai/dsh` (`0.3.0-rc.3`):** рантайм DSH теперь запускается как независимый CLI (`node.exe + lib/bin.js`) из `bin/dsh` без привязки к десктопному приложению, с автоматическим подхватом системного `node` и профилем `sdk`. Шаг установки DSH встроен в `install.bat` (`[7/7]`) и `Setup.exe` (этап `4/4`, включён по умолчанию с возможностью снять галочку).
- **Отображение файлов результата (`deliverables/presented`):** в карточках задач Инженера появился блок готовых файлов с Fluent-иконками (`FOLDER` / `DOCUMENT`) и быстрым переходом в инспектор, привязываемый к конкретному шагу или отдельной строкой «Файлы результата» над итоговым `summary`, с сохранением и восстановлением в истории чата.
- **Свободный выбор инструментов и полноценный Read-Only аудит в границах `workspace`:** права всех 13 инструментов сведены в единый реестр `TOOL_SPECS`, в мобильном шлюзе режим Ассистента ограничен инструментом напоминаний (`set_reminder`), а в режиме анализа/аудита (`is_analysis=True`, `plan.intent="review"|"analysis"`) модель работает строго в read-only контуре — пошагово читает файлы (до 200 строк на шаг с маркерами пагинации `<EOF>`), исследует проект и отвечает текстом без попыток перезаписи кода и выхода за пределы `workspace`.

#### Диагностика SD Forge и баг-репорты

- **Единая сводка причины `--skip-torch-cuda-test` и вывод в баг-репорт:** при каждом запуске Forge в лог пишется полная причина выставления или снятия флага (статус в кэше, драйвер GPU, полнота окружения, отпечаток), а при сбое и однократном перезапуске — причина сброса в `invalid` и хвост `logs/forge.log`. В формируемый баг-репорт добавлен блок активных стартовых флагов Forge с обязательным маскированием путей и секретов.

#### Fluent UI: плавающий статус в чате и полировка диалогов

- **Прозрачный плавающий индикатор в чате (`FloatingChatStatusWidget`):** вместо отдельного бабла и счётчика процентов реализован плавающий оверлей поверх viewport чата для состояний «Загрузка модели...» и «Элария думает / печатает...», который автоматически скрывается сразу с началом стриминга токенов.
- **Единый стиль диалогов и вёрстка настроек:** окно «Руководство пользователя» получило плавный Fluent-скроллбар, окно «Правила мира и лор» с поддиалогами приведено к общей Fluent-стилистике и адаптивной палитре, а в облачных разделах «Настроек» включён перенос длинных заголовков (`setWordWrap(True)`).

*(А также множество мелких незначительных правок и улучшений стабильности.)*

---

### Технический список изменений (Changelog)

- **Автономный `@deepseek-ai/dsh` (`0.3.0-rc.3`) и установщик (`services/dsh_agent_runtime.py`, `scripts/download_dsh.py`, `scripts/setup_environment.py`, `install.bat`, `installer/NeonRoute.iss`):**
  - В `DshAgentRuntime` задан `DSH_EXPECTED_VERSION = "0.3.0-rc.3"`, реализованы каскад `_resolve_dsh_paths`, `_default_dsh_install_dir()` (`bin/dsh`), автопоиск системного `node`, разделение флагов Electron/Node через `_is_electron_runtime` и запись UTF-8 профилей `cordis.patch.yml`.
  - Создан `scripts/download_dsh.py` (`--if-missing`, `--target-dir`, `--version`, `--skip-dsh`); в `setup_environment.py` добавлен шаг `dsh`, в `install.bat` — этап `[7/7]` (убраны лишние круглые скобки в `echo`), в `installer/NeonRoute.iss` — нефатальный шаг `4/4` (`download_dsh`), переменные `DshStatus`/`DshNote`/`StepAbortedByUser` и строка DSH в сводке `wpFinished`.
- **Отображение `deliverables/presented` (`ui/controllers/dsh_engineer_controller.py`, `chat_flow_controller.py`, `ui/widgets/engineer_task_card.py`, `ui/builders/chat_bubble_builder.py`):**
  - Реализована обработка события `deliverables/presented` (лимиты до 8 файлов и 120 символов), привязка к шагу по `callId` или fallback «Файлы результата» над `summary`, валидация опциональных полей `deliverable_paths` / `deliverable_label` в `_sync_turn`.
  - Добавлены виджет `DeliverableFilesWidget` с иконками Fluent и методом `add_deliverable_block(...)`, а также безопасное восстановление артефактов из истории в `chat_bubble_builder.py`.
- **Единый реестр `TOOL_SPECS`, смешанный цикл и Read-Only аудит (`services/tool_specs.py`, `tool_engine.py`, `engineer_prompts.py`, `engineer_parser.py`, `engineer_planner.py`, `engineer_context.py`, `engineer_review.py`, `subagent_engineer.py`, `sandbox_manager.py`, `ui/controllers/engineer_controller.py`, `mobile_server/services/chat_service.py`, `services/context_window_builder.py`):**
  - Выделен реестр `TOOL_SPECS` (`render_tools_prompt()`, `is_tool_allowed()`, `normalize_tool_mode()`) с проверкой прав в `ToolEngine.execute_tool_call()` до обращения к ФС; в `mobile_server` подключена изоляция `SandboxManager.session_scope(session_id)`, режим Ассистента ограничен `set_reminder`, а для Инженера подключён `EngineerSkillRouter`.
  - В `engineer_parser.py`, `engineer_planner.py`, `engineer_context.py` и `subagent_engineer.py` устранено дублирование `patch_file`, отключён Markdown-fallback при анализе и после read-only шагов, принудительно выставляется `effective_is_analysis = True` при `plan.intent in ("review", "analysis")`, запрещён `CodeFirstTDDPipeline` для аудита и добавлена поддержка смешанных циклов и постраничного `read_file` (до 200 строк на шаг с маркерами `start_line`/`<EOF>`).
  - В `SandboxManager` чтение и поиск ограничены строго границами `workspace` с per-task allowlist (`session_scope(..., extra_read_files=...)`, `resolve_repo_target`, защита от `..` traversal и `.env`/`.git`/`.ssh`) и исправлением `WinError 3`; из `engineer_controller.py` удалены эвристики угадывания интента и добавлен чистый текстовый финал без префикса ошибки.
- **Диагностика SD Forge и баг-репорты (`services/art_director/vram_policy.py`, `services/process_manager.py`, `services/bug_report_service.py`):**
  - Добавлены хелперы `build_forge_cuda_test_summary()`, `format_forge_cuda_test_summary()`, `format_forge_startup_flags_summary()`, `collect_forge_startup_diagnostics()`, интегрированные в `_run_forge_start()` / `_retry_forge_without_skip_cuda_test()` и в секцию `## Флаги запуска Forge` баг-репорта (с очисткой через `sanitize_text()`).
- **Плавающий статус чата и Fluent UI-диалоги (`ui/components/typing_loader.py`, `ui/main_window.py`, `ui/controllers/*.py`, `ui/dialogs/help_dialog.py`, `campaign_info_dialog.py`, `campaign_subdialogs.py`, `settings_dialog.py`):**
  - Реализован `FloatingChatStatusWidget` поверх viewport чата; добавлены `SmoothScrollDelegate` в `HelpDialog`, перевод `CampaignInfoDialog` и `campaign_subdialogs.py` на `IsolatedFramelessDialog` / `SegmentedWidget` / адаптивную палитру и `setWordWrap(True)` в облачных заголовках `SettingsDialog`.

## v1.0.1.2-beta (2026-12-14)

> **Ключевое обновление:** переключение LLM-модели и режима рассуждений («думать» Авто / Вкл. / Выкл.) «на лету» строго в рамках конкретного чата через компактную кнопку-пилл в поле ввода и адаптивный полупрозрачный поповер, изоляция стриминга и фоновой загрузки при переключении диалогов во время генерации, поддержка видеокарт NVIDIA Blackwell (`sm_120`, RTX 50xx) с автоподбором сборки Forge и обновлением PyTorch до `cu128`, безопасное автовыставление `--skip-torch-cuda-test` по отпечатку драйвера и окружения, исправление перевода и анализа карточек в галерее персонажей, а также полировка Fluent-иконок и вёрстки настроек.

### Что изменилось

#### Per-chat выбор модели и рассуждений «на лету» (без утечки в глобальные настройки)

- **Компактный пилл в строке ввода и адаптивный поповер:** внутри поля ввода слева от кнопки отправки размещена полупрозрачная кнопка с коротким именем модели (`ElideRight`), индикатором активных рассуждений (`Вкл.` / `Выкл.`) и шевроном. По нажатию над ней открывается компактный поповер **«Только для этого чата»**, палитра которого при каждом открытии автоматически подстраивается под текущие обои окна; поповер закрывается по клику вне меню и клавише `Esc` с возвратом фокуса в поле ввода.
- **Строгая изоляция по `chat_id`:** выбор модели и режима рассуждений сохраняется только в текущей сессии и не затрагивает другие диалоги и глобальные настройки режимов (`config.json`). Пункт **«Рассуждения»** отображается только для моделей с поддержкой reasoning; при переключении на обычную модель ручной флаг рассуждений сбрасывается и `enable_thinking=True` не отправляется.
- **Поддержка во всех режимах и сохранение выбора инженера:** локальные overrides чата применяются в режимах Ассистента (включая корректировку `xtc_probability` и `max_tokens` под итоговый флаг рассуждений), Ролевого чата, общего потока/пост-инструментального синтеза и эпического/инженерного воркера, а переключение тумблера «Инженер / Диалог» больше не затирает модель, явно выбранную для чата.
- **Блокировка смены модели и изоляция чанков при переключении чатов:** пока активна генерация (`is_busy`), пилл переключения модели и смена режима рассуждений блокируются с подсказкой, поповер автоматически закрывается, а фоновая предзагрузка локальной модели (`ModelSwitchWorker`) при переходе между диалогами не запускается. В коллбэках стриминга проверяется соответствие `session_id` задачи открытому чату, чтобы токены старого ответа не отрисовывались в другом диалоге.

#### SD WebUI Forge: поддержка Blackwell (`sm_120`, RTX 50xx) и безопасный `--skip-torch-cuda-test`

- **Автоподбор сборки Forge под Blackwell (`sm_120`, RTX 50xx) и обновление PyTorch до `cu128`:** при обнаружении GPU архитектуры Blackwell программа ищет в релизах сборку с поддержкой `cu128+` / `sm_120`, а при её отсутствии или повторной установке поверх существующей сборки автоматически проверяет `torch.cuda.get_arch_list()` и обновляет `torch`, `torchvision` и `torchaudio` через индекс `cu128`. Глобальные кэши `TORCH_HOME` и `PIP_CACHE_DIR` изолированы внутри папки Forge (`<forge_root>/system/cache/...`).
- **Безопасное автовыставление `--skip-torch-cuda-test` по отпечатку окружения:** флаг `--skip-torch-cuda-test` убран из безусловных аргументов запуска и `forge_launcher.bat` — теперь он включается только после успешной проверки связки `версия драйвера GPU + PyTorch + сборка Forge`. При обновлении драйвера/PyTorch или ошибке CUDA во время запуска/генерации флаг автоматически сбрасывается и выполняется безопасный перезапуск с полной проверкой CUDA.

#### Галерея персонажей и полировка Fluent-интерфейса

- **Исправление перевода карточки и фонового анализа в галерее персонажей:** кнопки перевода карточки, фоновая экстракция Scenery DNA, распознавание отряда и кнопка «Сгенерировать арт» в галерее персонажей переведены на `logical_parent()`, что полностью устранило сообщения «Модуль инференса недоступен» и «Родительское окно недоступно» (PR #14).
- **Единые Fluent-иконки в меню, «Правила мира и лор» и вёрстка «Настроек»:** в пунктах меню лишние эмодзи заменены на стандартные векторные иконки Fluent, окно «Правила мира и лор» приведено к общей стилистике интерфейса, а в окне «Настройки» исправлена высота многострочных карточек (`SettingCard`) и ширина бокового меню без обрезки текста.

---

### Технический список изменений (Changelog)

- **Per-chat селектор модели и рассуждений (`ui/components/chat_model_selector.py`, `ui/components/input_box.py`, `ui/components/chat_input_panel.py`, `ui/main_window.py`, `services/session_manager.py`, `utils/config_manager.py`, `ui/controllers/*.py`, `services/roleplay_flow_controller.py`):**
  - Реализованы `ChatModelOption`, `ChatModelViewState`, `ChatModelPillButton` (`205px`, `ElideRight`, индикатор рассуждений, `set_busy()`) и `ChatModelPopover` (`Popup`, 3 экрана, пересчёт `extract_adaptive_palette()` при открытии), встроенные в `ChatInputBox` и `ChatInputPanel`.
  - В `SessionManager` (JSON и SQLite `header_json`) добавлены поля `is_custom_model: bool = False` и `thinking_enabled: Optional[bool] = None`; в `utils/config_manager.py` добавлены `resolve_session_model()` и `resolve_session_thinking_override()`.
  - Резолверы подключены в `assistant_flow_controller.py` (с пересчётом `xtc_prob` и `effective_max_tokens` после `resolve_effective_thinking()`), `roleplay_flow_controller.py`, `chat_flow_controller.py` и `_dispatch_ephemeral_doc_worker()`; в `EngineerControllerMixin._on_engine_mode_toggled()` защищено поле `current_session["model_id"]` при `is_custom_model == True`.
  - В `SessionControllerMixin`, `ChatFlowControllerMixin` и `TaskLifecycleMixin` добавлены синхронизация пилла при смене диалога, защита от запуска `ensure_model_loaded()` во время активной генерации и фильтрация чанков стриминга по `_is_task_for_current_session()`.
- **Поддержка Blackwell (`sm_120`) и отпечаток `--skip-torch-cuda-test` (`services/forge_downloader.py`, `core/forge_locator.py`, `services/art_director/vram_policy.py`, `services/process_manager.py`, `services/forge_client.py`, `ui/dialogs/forge_settings_dialog.py`, `forge_onboarding_dialog.py`):**
  - В `forge_downloader.py` расширен `ForgeInstallSpec` (`archive_filename`, `cuda_tag`, `requires_torch_cu128_upgrade`), добавлены выбор `cu128+`-ассетов в `resolve_forge_hardware_spec()` и проверка/автообновление PyTorch под `sm_120` (`_ensure_blackwell_torch_for_root()`) в `install_forge_pipeline()`; в `core/forge_locator.py` добавлены изоляция `TORCH_HOME`/`PIP_CACHE_DIR` и проверка `sm_120` в `check_forge_environment_ready()`.
  - В `vram_policy.py` реализованы `_detect_gpu_driver_version()`, `compute_forge_cuda_env_fingerprint()`, `get_forge_cuda_test_status()` / `set_forge_cuda_test_status()` (под `_CAPABILITIES_LOCK` в `data/forge_capabilities.json`) и `resolve_forge_cuda_test_decision()`; `--skip-torch-cuda-test` убран из `FALLBACK_ARGS` в `forge_downloader.py`.
  - В `process_manager.py` добавлены однократный перезапуск `_retry_forge_without_skip_cuda_test()` и `_tail_forge_log()` при падении старта Forge с включённым флагом, а в `forge_client.py` — `_invalidate_cuda_test_if_cuda_error()` при runtime-ошибках CUDA.
- **Галерея персонажей и полировка Fluent UI (`ui/dialogs/gallery/translation_mixin.py`, `ui/dialogs/gallery/dna_party_mixin.py`, `ui/dialogs/settings_dialog.py`):**
  - В миксинах `CharactersGalleryDialog` обращение к `self.parent()` при переводе карточки, анализе Scenery DNA, распознавании отряда и генерации арта переведено на `logical_parent()` (PR #14).
  - В пунктах меню заменены эмодзи на стандартные Fluent-иконки, окно «Правила мира и лор» приведено к общей стилистике, а в `SettingsDialog` устранена обрезка многострочных карточек `SettingCard` и обновлены `_AutoHeightStackedWidget` и ширина навигации.

## v1.0.1.1-beta (2026-12-13)

> **Примечание:** облачные LLM-провайдеры, облачная генерация изображений и гибридный облачный режим в Android-приложении работают в **альфа-режиме** и продолжают активно дорабатываться.
>
> **Ключевое обновление:** сквозная поддержка облачных OpenAI-compatible LLM-провайдеров и облачной генерации изображений по API (включая **Cloudflare Workers AI** с бесплатным лимитом, живой каталог `hf-inference`, Google Gemini, OpenRouter, Groq, DeepSeek и др.) без выгрузки локальных моделей из VRAM, единый источник правды выбора моделей по режимам («на лету»), защищённое хранение ключей через Windows DPAPI, а также гибридный облачный режим, шифрованное хранилище (`EncryptedSharedPreferences`), оффлайн-кэш и двусторонняя синхронизация с ПК в **NeonRoute Mobile (Android APK)**.

### Что изменилось

#### Облачные LLM-провайдеры по API и переключение моделей «на лету» (Desktop)

- **Прямой транспорт без локального `llama-server`:** при включении глобального облачного режима или выборе облачной модели для конкретного режима запросы направляются напрямую в OpenRouter, OpenAI, Google Gemini (AI Studio), Groq, DeepSeek, Hugging Face или любой OpenAI-compatible URL без запуска локальных весов и без выгрузки SD Forge из VRAM. Фоновая консолидация памяти в простое продолжает работать и в облачном режиме.
- **Раздельное DPAPI-шифрование ключей и синхронизация каталога:** API-ключ каждого провайдера шифруется средствами Windows DPAPI и хранится независимо от других сервисов, а список доступных облачных моделей в окне **«Выбор моделей по режимам»** (`☁️ [Cloud]`) автоматически синхронизируется с реально заданными и рабочими ключами.
- **Единый источник правды (SSOT) во всех режимах:** меню «Выбор моделей по режимам» теперь мгновенно определяет активную модель при каждом сообщении в режимах Ассистента, Инженера и Ролевого чата; при выключении облачного тумблера открытая сессия сразу переводится на локальную модель.

#### Облачная генерация изображений и Cloudflare Workers AI

- **Новый раздел «Облачные модели генерации изображения» (`Cloud Art`):** добавлена отдельная вкладка в настройках, пункт в меню шестерёнки и индикатор `Cloud Art` в статусной строке. Поддержаны **Cloudflare Workers AI** (до 10 000 Neurons/день бесплатно без карты), **Hugging Face** (`hf-inference`), **Google Gemini / Nano Banana**, **OpenRouter**, **Pollinations.ai**, **Together AI**, **OpenAI** и Custom URL — при включённой облачной генерации картинок локальная LLM остаётся в VRAM без выгрузки.
- **Умный конвейер Cloudflare Workers AI и удобный вход:** для новых пользователей по умолчанию выбрана экономная модель `@cf/black-forest-labs/flux-1-schnell` (с сохранением ручного выбора любой другой модели), поддержаны штатные габариты из `ArtDirector` (`@cf/leonardo/*` по JSON и `flux-2-*` по `multipart/form-data`), упрощён вход по 32-символьному `Account ID` или ссылке из браузера с автоочисткой префикса `Bearer `, а в «Инфо генерации» скрыты фиктивные параметры локального SD Forge.
- **Каталог бесплатных моделей и честные сообщения об ошибках:** реализована динамическая загрузка актуальных моделей `hf-inference` и Cloudflare (исключающая устаревшие модели `HTTP 410`), карточки моделей получили бейджи (`FREE`, `БИЛЛИНГ / КВОТА`, `ЛИЦЕНЗИЯ HF`), при `HTTP 429` выводится точная причина квоты от провайдера, а папка `exports/` исключена из релизной сборки.

#### Гибридный облачный режим и оффлайн-синхронизация в NeonRoute Mobile (Android APK)

- **Шифрованное хранилище секретов и 3 режима маршрутизации (`EncryptedSharedPreferences`):** токен доступа к ПК, ключи облачных провайдеров и `Cloudflare Account ID` перенесены в `EncryptedSharedPreferences` (`AES256_SIV` / `AES256_GCM`); добавлены режимы маршрутизации **Гибридный авто** (`AUTO_HYBRID`), **Только ПК** (`SERVER_ONLY`) и **Напрямую в облако** (`DIRECT_CLOUD`) с автономным входом со стартового экрана даже без подключения к ПК.
- **Прямой облачный контур, оффлайн-кэш и двусторонняя синхронизация с ПК:** в Android-приложение добавлены прямая работа с облачными LLM и Cloudflare Workers AI, компактный выбор соотношения сторон генерации арта в строке ввода, локальное кэширование сессий, оффлайн-сообщений и картинок, а также автоматическая двусторонняя синхронизация с ПК при восстановлении соединения.

---

### Технический список изменений (Changelog)

- **Единый DPAPI-слой и конфигурация облачных провайдеров (`utils/config_manager.py`, `ui/dialogs/civitai_catalog_dialog.py`):**
  - Вынесены общие функции `dpapi_encrypt()` и `dpapi_decrypt()` (Windows `crypt32.dll`, префикс `dpapi:`) и переведены на них вызовы в `civitai_catalog_dialog.py`.
  - В `DEFAULT_SETTINGS` добавлены блоки `"cloud_api"` и `"cloud_image_api"` (`api_keys_by_preset`, `models_by_preset`, `saved_models`), метаданные `CLOUD_IMAGE_PROVIDER_METADATA`, `CLOUDFLARE_VERIFIED_IMAGE_MODELS` (с `flux-1-schnell` по умолчанию), `extract_cloudflare_account_id()`, `get_mode_model_from_config()`, `fetch_cloud_models_from_endpoint()`, `get_available_cloud_model_refs()`, `sync_cloud_models_from_keys()` и защита `_model_override_targets()` от префикса `cloud::...`.
- **Транспорт LLM, облачный конвейер изображений и арбитраж VRAM (`services/lm_studio.py`, `services/forge_client.py`, `services/art_director/director.py`, `services/vram_arbiter.py`, `services/memory_consolidator.py`, `services/layer_budgeter.py`):**
  - В `LMStudioClient` реализована маршрутизация облачных LLM-запросов с очисткой `llama.cpp`-полей и резолвом цели через `get_mode_model_from_config`; в `MemoryConsolidator` разрешена фоновая консолидация в облачном режиме.
  - В `ForgeClient._run_cloud_image_pipeline()` реализованы протоколы `cloudflare_workers_ai` (JSON для `@cf/leonardo/*`, `multipart/form-data` для `flux-2-*`, минимальный `{"prompt"}` для `flux-1-schnell`), `hf_inference`, `gemini_native`, `openrouter_chat` и `openai_images`, выравнивание размеров `_snap_cloud_dimension()`, очистка `<lora:...>` и фильтрация `last_generation_info` под фактически отправленные поля (с поддержкой в `GenerationInfoAccordionWidget`).
  - В `VRAMArbiter` отключена выгрузка локальной LLM при активной облачной генерации изображений и выгрузка SD Forge при облачной LLM-генерации.
- **UI настроек, статусы, санитизация и сборка релиза (`ui/dialogs/settings_dialog.py`, `engineer_settings_dialog.py`, `ui/components/status_bar_widget.py`, `services/bug_report_service.py`, `scripts/build_release.py`, `services/integrity_service.py`):**
  - В `SettingsDialog` добавлены вкладки `ROUTE_CLOUD` (`"cloud"`) и `ROUTE_CLOUD_IMAGE` (`"cloud_image"`), фоновые воркеры загрузки моделей (`fetch_huggingface_live_image_models()`, `fetch_cloudflare_live_image_models()`, `FreeCloudImageModelsWorker`, `_CloudImageModelsFetchWorker`), поле `Cloudflare Account ID`, спойлер Base URL, очистка `Bearer ` и автосброс `current_session["model_id"]` при выключении облачного режима.
  - В `MainStatusBar` добавлены `refresh_llm_cloud_status()` и `refresh_forge_cloud_status()`; в `bug_report_service.py` расширено маскирование ключей и строк `dpapi:...`; каталог `exports/` исключён из релизного архива (`build_release.py`, `integrity_service.py`).
- **NeonRoute Mobile — гибридный облачный режим и синхронизация (`mobile_app/`):**
  - В `ConnectionStore.kt` и `build.gradle.kts` подключена `androidx.security:security-crypto` (`EncryptedSharedPreferences`) для хранения токенов и ключей; добавлены `RoutingMode` (`AUTO_HYBRID`, `SERVER_ONLY`, `DIRECT_CLOUD`) и `CloudSettingsConfig`.
  - Реализованы `CloudConfigHelpers.kt`, `CloudDirectClient.kt` (автоопределение провайдера по префиксу ключа, прямые вызовы облачных LLM и Cloudflare Workers AI), `LocalSessionCache.kt` (локальные сессии, `pendingSync`, `filesDir/offline_images/`) и двусторонняя синхронизация с `/api/system/cloud-sync` и `/api/sessions/{id}/sync` в `AppViewModel.kt` / `NeonRouteApi.kt`.
  - Обновлены `QrConnectScreen.kt` (синхронизация ключей и автономный вход через Cloud API), `GallerySystemScreen.kt` (карточка облачных моделей и синхронизации) и `ChatInputBar.kt` (селектор соотношения сторон генерации арта).

## v1.0.1.0-beta (2026-12-11)

> **Ключевое обновление:** выход нативного Android-клиента **NeonRoute Mobile** (`Kotlin + Jetpack Compose`, `com.neonroute.mobile`) с QR-сопряжением, потоковым чатом и событиями сессии, поддержкой режимов РП и Ассистента, голосовым вводом/выводом, GFM Markdown, действиями с изображениями и тремя режимами сетевого подключения (`Авто`, `Локальный`, `VPN`), а также комплексная модернизация мобильного шлюза `mobile_server` с защитой токеном доступа, устойчивым к обрывам SSE-стримингом и единым SSOT-парсером РП-тегов.

### Что изменилось

#### Нативный Android-клиент NeonRoute Mobile (`mobile_app/`)

- **Быстрое QR-сопряжение и три режима подключения:** добавлено сканирование QR-кода (`http(s)://<host>:<port>?token=...`) с проверкой статуса сервера и автоматическим возвратом на сканер при истечении или неверном токене (`401`). Поддержаны три режима подключения — **Авто** (`AUTO`, с проверкой `/api/system/health` и автопереключением между локальной сетью и VPN при обрывах), **Локальный** (`MANUAL_LOCAL`) и **VPN** (`MANUAL_VPN`).
- **Обновлённая навигация, главный экран и капсула ввода:** стартовым экраном стала «Главная» с 2-колоночной сеткой плиток сессий и едиными аватарками с сервера; нижняя панель разделена на 5 слотов («Главная», «Галерея», центральная кнопка создания чата `+`, «Персонажи», «Система»), при открытии чата нижняя панель скрывается и появляется прозрачная шапка с кнопкой «Назад», а строка ввода оформлена в единую капсулу с микрофоном, скрепкой и кнопкой отправки/стопа.
- **Устойчивый потоковый чат, РП-элементы и GFM Markdown:** реализованы потоковый ответ нейросети, отмена генерации («Стоп»), фоновое дочитывание пропущенных событий сессии (`Last-Event-ID`), отрисовка структурированных РП-блоков (`choices`, `stats`, `meters`, `inline_blocks`), кнопка «Арт сцены» в РП-баблах и фон сцены в шапке чата, а также рендер GFM-таблиц и блоков кода с горизонтальной прокруткой.
- **Выбор модели генерации арта, голос и действия с картинками:** в режиме Ассистента добавлена боковая шторка выбора модели генерации (`Арт-директор (Авто)` или конкретный чекпоинт Forge) и прогресс-бар шагов рендера; подключены голосовой ввод (`WAV 16 кГц`) и озвучка ответов через `ExoPlayer`; в полноэкранный просмотрщик и галерею добавлены «Скачать» (в `Pictures/NeonRoute`) и «Поделиться».

#### Безопасность и модернизация Mobile Gateway (`mobile_server/`) и десктопа

- **Защита шлюза токеном доступа и QR с токеном:** введена сквозная авторизация запросов `/api/*` и `/media/*` по токену (`Authorization: Bearer`, `X-Mobile-Token`, `?token=`) с автогенерацией и хранением в `ConfigManager` и контролируемым доступом для `localhost`. Диалог мобильного сервера на ПК переведён на `IsolatedFramelessDialog` с генерацией QR-кода, содержащего токен доступа.
- **Устойчивость SSE к обрывам сети и неблокирующая генерация арта:** разрыв мобильного соединения во время генерации больше не обрывает фоновую работу нейросети на ПК — ответ доводится до конца, сохраняется в историю и дочитывается клиентом при переподключении по `request_id`. Добавлены явная отмена генерации (`POST /api/chat/abort`), асинхронный статус генерации арта (`GET /api/art/status/{task_id}`) и привязка иллюстрации к конкретному сообщению.
- **Управление моделями LLM через API и единый SSOT-парсер РП-тегов:** добавлены эндпоинты просмотра и переключения текстовых моделей LLM, переименование сессий и обновление параметров сэмплирования, защита конкурентных записей сессии (`session_guard`), управляемый запуск/остановка фоновых воркеров без побочных эффектов при импорте, а также вынос парсера РП-тегов в общий сервисный модуль `services/rpg_parser.py`.

---

### Технический список изменений (Changelog)

- **Нативный Android-клиент (`mobile_app/`):**
  - Создан проект `com.neonroute.mobile` (Kotlin, Jetpack Compose Material 3, OkHttp + SSE, `kotlinx-serialization-json`, Coil 3, CameraX + ML Kit Barcode Scanning, Media3 ExoPlayer, `multiplatform-markdown-renderer-m3`), тёмная палитра `NeonPalette` и адаптивные иконки лаунчера из `NeonrouteAPK.png`.
  - В `NeonRouteApi.kt`, `AppViewModel.kt`, `ConnectionStore.kt` реализованы QR-сопряжение (`QrConnectScreen.kt`), 3 режима сети (`AUTO`, `MANUAL_LOCAL`, `MANUAL_VPN`) с проверкой `/api/system/health` и автопереключением без дублирующей отправки сообщений, парсинг `"detail"` при ошибках HTTP и автоматический сброс сессии при `401`.
  - В `ChatScreen.kt`, `MessageBubble.kt`, `ChatInputBar.kt`, `MainActivity.kt` реализованы SSE-стриминг с сохранением потока после `done` для событий `art_started`/`art_error`, поллинг прогресса арта (~700 мс), кнопка «Арт сцены» и фон сцены в РП, рендер `clean_content`/`choices`/`stats`/`meters`/`inline_blocks`, таблицы GFM и fenced-блоки кода, выбор модели Forge через `ModalNavigationDrawer`, голос (`VoiceAudioManager.kt`), скачивание/шаринг изображений (`ImageActions.kt` + `FileProvider`) и корректная обработка экранной клавиатуры (`imePadding`, скрытие `NavigationBar`).
  - Разделены экраны `HomeScreen.kt` (плитки сессий с `SessionAvatar.kt`), `GalleryScreen.kt`, `CharactersScreen` и `GallerySystemScreen.kt` с 5-слотовой нижней навигацией и прозрачной верхней шапкой открытого чата.
- **Авторизация и QR мобильного шлюза (`mobile_server/config.py`, `mobile_server/dependencies.py`, `mobile_server/api.py`, `ui/dialogs/mobile_server_dialog.py`):**
  - Добавлены `AUTH_TOKEN` (`NEONROUTE_MOBILE_TOKEN`, сохранение `mobile_auth_token` в `ConfigManager`), зависимость `verify_mobile_access` (`Bearer`, `X-Mobile-Token`, `?token=`) с `ALLOW_LOCALHOST_BYPASS` и перевод `MobileServerDialog` на `IsolatedFramelessDialog` с `build_qr_payload` и копированием токена.
- **Устойчивость SSE, неблокирующий арт и защита сессий (`mobile_server/routes/chat.py`, `art.py`, `sessions.py`, `system.py`, `mobile_server/services/chat_service.py`, `art_service.py`, `mobile_server/schemas.py`):**
  - Реализованы `POST /api/chat/abort`, фоновое выполнение `_run_inference_task()` независимо от обрыва клиентского SSE-соединения (`asyncio.CancelledError`), дочитывание по `request_id` (`_replay_or_wait_request_sse`) и расширение `RegenerateRequest` (`request_id`, `client_source`, `voice_mode`).
  - В `POST /api/art/generate` добавлены `async_mode` (`GET /api/art/status/{task_id}`) и привязка результата к сообщению (`message_id` -> `attach_art_to_session_message` + `art_completed`), в `generate_scene_background` — событие `scene_background_updated`, а в модифицирующие операции сессии — блокировка `VoiceSessionCoordinator.session_guard(session_id)`.
  - Добавлены `PATCH /api/sessions/{session_id}`, `GET /api/system/llm-models`, `POST /api/system/llm-model`, поле `scene_background_url` в `SessionDetailResponse`, перенос `CharacterSummary` в `schemas.py` и исправление определения роли в `_normalize_messages` по `is_user`.
- **Жизненный цикл рантайма и SSOT-парсер РП-тегов (`mobile_server/dependencies.py`, `mobile_server/api.py`, `run_mobile_server.py`, `services/rpg_parser.py`, `ui/components/rpg_elements.py`):**
  - Убран запуск `TaskQueueWorker().start()` при импорте; DI-геттеры переведены на динамическое разрешение под `RLock`, а запуск/остановка вынесены в `initialize_mobile_runtime()` / `shutdown_mobile_runtime()`.
  - `RPGContentParser` и `RPGBundle` вынесены в общий модуль `services/rpg_parser.py` с методом `parse_for_mobile()` для REST-ответов и SSE-события `rpg_parsed`.

---

## v1.0.0.0-beta (2026-12-10)

> **Ключевое обновление:** первый крупный веховый релиз `1.0.0.0-beta` — полноценный Windows-инсталлятор `Setup.exe` (Inno Setup 6) с живым прогрессом и скоростью, адаптивная многопоточная загрузка моделей (`AIMD`) для каталогов HuggingFace GGUF и Civitai с паузой, докачкой и переработанными вкладками, устранение ложных сбоев проверки `SHA-256` на XetHub CDN, единый изолированный диалог подтверждения `ConfirmDialog` без зависаний поверх модальных окон и автоматическое восстановление векторной памяти `LanceDB` из SQLite.

### Что изменилось

#### Полноценный установщик `Setup.exe` (Inno Setup 6) и единый оркестратор установки

- **Лёгкий Windows-инсталлятор `NeonRoute_v1.0.0.0-beta_Setup.exe` (~23.8 МБ):** добавлена сборка полноценного установщика поверх автономного окружения `runtime/python/`. При обновлении поверх существующей установки пользовательские настройки, базы знаний, персонажи (`Серафина`) и модели бережно сохраняются.
- **Живой прогресс со скоростью и ETA, откат при сбоях и итоговая сводка:** во время установки зависимостей (`requirements.txt`), `llama-server.exe` и голосового стека (`CPU PyTorch`, `Silero TTS v5`, `Whisper`, `FFmpeg`) отображаются текущая скорость загрузки и оставшееся время (`ETA`). Кнопка «Отмена» корректно завершает дерево процессов и откатывает первичную установку, при сбоях доступен выбор `Повтор / Пропустить / Прервать` с выводом последних строк лога, а в конце выводится итоговая сводка статусов компонентов.

#### Адаптивная многопоточная загрузка моделей (GGUF + Civitai) и обновлённый каталог

- **Адаптивная многопоточная загрузка (`AIMD`) и устранение ложных ошибок `SHA-256`:** для каталогов HuggingFace GGUF и Civitai внедрён регулятор параллельных потоков (старт с 2 потоков, разгон до 6 при росте скорости и автоматическое снижение при ошибках/таймаутах). Исправлена проверка `SHA-256` при работе через XetHub CDN (`X-Linked-ETag` до редиректа), а обрыв сети больше не удаляет недокачанный `.part`-файл — загрузка безопасно возобновляется через `HTTP Range` и sidecar-метаданные `.part.meta.json`.
- **Кнопки «Пауза» / «Остановить» и 3 вкладки в каталоге GGUF:** в каталоге GGUF добавлены управление паузой и остановкой загрузки (с модальным подтверждением и очисткой `.part`), эталонные `SHA-256` для всех 8 базовых моделей и разделение интерфейса на вкладки **«Модели»**, **«Скачанные»** и **«Скачивание»**.

#### Модальная безопасность, автовосстановление LanceDB и точность подбора пресетов

- **Устранение зависаний поверх модальных окон (`ConfirmDialog`):** вложенные диалоги подтверждения в «Моделях генерации» и «Базе знаний» переведены на единое верхнеуровневое окно `ConfirmDialog(IsolatedFramelessDialog)`, что полностью исключило блокировку фокуса и ввода.
- **Защита матчинга каталога моделей от общих тегов:** из сопоставления пресетов исключены общие жанровые слова (`"anime"`, `"realistic"`, `"fantasy"`, `"illustrious"` и др.), а в поиск передаётся архитектура выбранной строки — модели вроде `NovaAnimeILV190` больше не подхватывают чужие профили от SD 1.5.
- **Автовосстановление повреждённой векторной памяти `LanceDB`:** при повреждении индексов `facts` или `rp_memories` (например, отсутствии `.manifest` после сбоя) таблицы автоматически пересоздаются и в фоне реиндексируются из SQLite без потери накопленной памяти, а очистка `rp_memories` в окне очистки кэша переведена на штатный вызов `drop_table()`.

---

### Технический список изменений (Changelog)

- **Установщик Inno Setup, единый CLI-оркестратор и тихий запуск (`installer/NeonRoute.iss`, `scripts/setup_environment.py`, `install.bat`, `scripts/download_llama_server.py`, `scripts/download_voice_models.py`, `scripts/build_release.py`, `services/integrity_service.py`, `ui/widgets/splash_screen.py`, `services/process_manager.py`):**
  - Реализован сценарий `installer/NeonRoute.iss` с сохранением пользовательских данных (`[InstallDelete]` + `onlyifdoesntexist uninsneveruninstall`), скрытыми этапами `ssPostInstall`, трекингом скорости/`ETA`, диалогом `Повтор / Пропустить / Прервать`, отменой с откатом (`taskkill /F /T /PID`) и итоговой сводкой на `wpFinished`.
  - Создан единый оркестратор `scripts/setup_environment.py` (`--step all|deps|llama|voice`, `wheels/`, `--progress-file`, `--done-file`, `--pid-file`, `logs/install_state.json`), на который переведён `install.bat`; в `download_llama_server.py` и `download_voice_models.py` добавлены расчёт скорости/`ETA` и корректный код возврата при сетевых ошибках с `--if-missing`.
  - В `build_release.py` добавлены сборка через `ISCC.exe`, проверка `pip --version` в `runtime/python` и загрузка `Setup.exe` в `publish_github_release()`; `requirements-voice.txt` включён в `RELEASE_ROOT_FILES`; в `splash_screen.py` добавлена защита от `sys.stdout`/`sys.stderr is None` под `pythonw.exe`, а в `process_manager.py` аргументы `COMMANDLINE_ARGS` для Forge собираются через `subprocess.list2cmdline()`.
- **Многопоточная загрузка (`AIMD`), докачка и каталог GGUF (`services/llama_downloader.py`, `ui/dialogs/civitai_catalog_dialog.py`, `ui/dialogs/gguf_catalog_dialog.py`):**
  - В `services/llama_downloader.py` реализованы `_AdaptiveConcurrencyController` (`AIMD`), перехват `X-Linked-ETag` до `302`-редиректа через `_RedirectHeaderCaptureHandler`, строгая проверка `206 Content-Range` / `If-Range`, сохранение `.part` при обрыве потока (`downloaded < total`) с экспоненциальным ретраем и sidecar-метаданные `.part.meta.json`.
  - В `CivitaiDownloadWorker` внедрены Range-проба (`bytes=0-0`), многопоточная загрузка чанками по 8 МБ под управлением `_AdaptiveConcurrencyController`, пере-резолв подписанных URL Cloudflare R2 при `403`, `.part.meta.json` и фолбэк в 1 поток.
  - В `GGUFCatalogDialog` прописаны эталонные `sha256` для всех 8 моделей `CURATED_GGUF_MODELS`, добавлены кнопки **«Пауза»** и **«Остановить»** с модальным подтверждением `_ConfirmStopDownloadDialog` и разделение интерфейса на вкладки **«Модели»**, **«Скачанные»** и **«Скачивание»**.
- **Модальная безопасность и защита матчинга каталога (`ui/common/isolated_frameless_dialog.py`, `ui/models_manager_dialog.py`, `ui/models_manager/mixins.py`, `ui/models_manager/workers.py`, `ui/dialogs/knowledge_manager_dialog.py`, `services/model_catalog_service.py`, `services/civitai_service.py`):**
  - Реализован `ConfirmDialog(IsolatedFramelessDialog)` и переведены все вложенные подтверждения в `ModelsManagerDialog` и `KnowledgeManagerDialog`.
  - В `match_catalog_entry()` добавлен стоп-лист `_GENERIC_ALIAS_STOPWORDS` и минимальная длина токена 6 символов, а архитектура выбранной строки проброшена в `CivitaiParamsWorker` -> `fetch_civitai_parameters()` -> `resolve_model_presets()`.
- **Автовосстановление векторной памяти LanceDB (`services/memory_db.py`, `ui/dialogs/clean_cache_dialog.py`):**
  - В `services/memory_db.py` добавлены `_open_or_recover_lance_table()` и фоновая батчевая реиндексация `reconcile_lancedb_from_sqlite()` из SQLite (`user_memory` / `rp_memory`) с поэтапным диагностическим логированием.
  - В `CleanCacheDialog` исправлен разбор `db.list_tables()` и переведено удаление `rp_memories` на штатный `db.drop_table("rp_memories")` под `_LANCE_LOCK`.

## v0.9.9.9-beta (2026-12-09)

> **Ключевое обновление:** генерация и бесшовный полноэкранный фон сцены в РП-чате (изолированный на уровне конкретного диалога с LLM-подготовкой окружения без людей), сохранение озвучки сообщений в историю сессии при переключении чатов, быстрый поиск и установка недостающих LoRA прямо из галереи персонажей через каталог Civitai, защита от перезаписи `pip` в `install.bat`, расширенная диагностика ошибок в баг-репортах и исправление запуска фоновой синхронизации знаний.

### Что изменилось

#### Генерация и бесшовный полноэкранный фон сцены в РП-чате

- **Бесшовный полноэкранный фон конкретного чата:** сгенерированный фон сцены теперь покрывает всё окно целиком (включая боковую панель, шапку, поле ввода и статус-бар) в обычном и полноэкранном режимах (`F11`), привязывается строго к текущему диалогу без изменения глобальных обоев и автоматически возвращается к стандартным при смене или сбросе чата.
- **Качественный рендеринг окружения и чистота ленты сообщений:** генерация фона сцены переведена на стандартные бакеты `SDXL` (`1216×832`) и `SD 1.5` (`768×512`) с полноценным `Hires.fix`, отключённым `ADetailer` и без подмешивания внешности персонажей (`visual_dna`), а перед рендером нейросеть формирует английские теги окружения без упоминания людей. Готовый фон больше не засоряет ленту переписки отдельным баблом, а уведомление о готовности выводится в статус-бар.
- **Исправление сбоя `QTimer.singleShot` и защита при переключении чатов:** устранён некорректный вызов таймера под `PyQt6`, а при переходе в другой чат во время генерации новый фон аккуратно сохраняется в исходную сессию на диске без подмены экрана текущего диалога.

#### Озвучка сообщений, поиск LoRA для персонажей и стабильность интерфейса

- **Сохранение озвучки сообщений в историю сессии:** сгенерированные аудиофайлы (`audio_path`) теперь сохраняются в историю сообщений — как в активном диалоге, так и в фоновой сессии на диске, если пользователь переключил чат во время синтеза речи. При удалении сообщения из чата аудиоплеер безопасно очищается без ошибок.
- **Быстрый поиск недостающих LoRA из галереи персонажей:** кнопка поиска LoRA в карточке персонажа теперь открывает «Каталог Civitai» сразу с нужным поисковым запросом и фильтром `LORA` без двойного сетевого поиска, подхватывает адаптивную палитру галереи и автоматически привязывает скачанную LoRA к открытой карточке. Устаревший дублирующий диалог `civitai_lora_dialog.py` удалён.
- **Отложенная очистка памяти при смене режимов и читаемость диалога очистки кэша:** синхронный вызов `gc.collect()` при переключении режимов заменён на безопасное отложенное планирование после завершения циклов удаления виджетов Qt, а в окне «Очистка кэша и временных файлов» исправлен контраст текста во всплывающих уведомлениях.

#### Установщик (`install.bat`), синхронизация знаний и диагностика баг-репортов

- **Защита `pip` от лишнего самообновления в `install.bat`:** установщик сначала проверяет работоспособность установленного `pip` (`--version`) и пропускает сетевое обновление `--upgrade pip`, если он уже исправен (а при повреждении восстанавливает через `ensurepip` с прозрачным выводом ошибок).
- **Исправление запуска синхронизации базы знаний и расширенные баг-репорты:** устранён сбой `UnboundLocalError: QTimer` при повторных запусках программы на процессорах с `<= 8` логическими ядрами, а в баг-репорты добавлены сводка всех `WARNING`/`ERROR`/`CRITICAL` за сессию (независимо от длины хвоста лога) и секция `## Last Error`.

---

### Технический список изменений (Changelog)

- **Генерация и полноэкранный фон сцены в РП-чате (`ui/controllers/roleplay_controller.py`, `ui/controllers/chat_flow_controller.py`, `ui/controllers/window_state_controller.py`, `services/art_director/director.py`, `ui/components/chat_background.py`, `ui/components/chat_stream_widget.py`):**
  - Удалён некорректный вызов `QTimer.singleShot(0, self, self._apply_chat_background)` и вывод системного бабла с фоном в ленту сообщений (заменён на уведомление в `statusBar()`), добавлена фиксация `task.metadata["session_id"]` с сохранением фона в целевую сессию при переключении чата.
  - В `build_scene_background_plan` убраны хардкод `768×512` и запрет `Hires.fix` при `is_scene_background=True` (переведено на `scenery`-бакеты `1216×832` для SDXL и `768×512` для SD 1.5 с отключённым `ADetailer` и без `visual_dna`), добавлен `_build_scene_background_prompt_with_llm()` (`enable_thinking=False`, `id_slot=None`).
  - В `WindowStateMixin._update_background_cache()` добавлена поддержка `self._session_bg_pixmap` для бесшовного полноэкранного отображения фона поверх всего окна; в `ChatScrollArea` добавлены `paintEvent` и `resizeEvent`.
- **Сохранение озвучки в сессию и безопасная очистка (`ui/controllers/task_lifecycle_controller.py`, `ui/controllers/chat_flow_controller.py`, `ui/builders/chat_bubble_builder.py`):**
  - В `_enqueue_tts_task` зафиксирован контекст `tts_ctx` (`session_id`, `message_id`, `message_text`), добавлен `_persist_message_audio_path()` для записи `audio_path` в активную или фоновую сессию на диске, а в `_on_voice_tts_ready()` и `_remove_message_widget()` добавлены проверки `_is_deleted` / `sip.isdeleted()` и очистка `audio_widget.cleanup()`.
- **Интеграция поиска LoRA в `CivitaiCatalogDialog` (`ui/dialogs/civitai_catalog_dialog.py`, `ui/dialogs/characters_gallery/dna_party_mixin.py`, `ui/dialogs/__init__.py`):**
  - В `CivitaiCatalogDialog.__init__` добавлены параметры `initial_query` и `initial_type` с блокировкой сигналов `combo_type` до первого запуска поиска, а `_resolve_pixmap()` обновлён с учётом `logical_parent()` и `_session_bg_pixmap`.
  - В `dna_party_mixin.py` реализованы открытие `CivitaiCatalogDialog` с `initial_type="LORA"` и обработчик `_on_civitai_catalog_lora_installed()` с защитой от не-LoRA моделей, закрытия окна и смены карточки персонажа; удалён устаревший `ui/dialogs/civitai_lora_dialog.py`.
- **Отложенный GC при смене режимов и контраст `CleanCacheDialog` (`ui/controllers/mode_coordinator.py`, `ui/dialogs/clean_cache_dialog.py`):**
  - В `ModeCoordinator._teardown_current_mode()` прямой `gc.collect()` заменён на коалесцируемый вызов `_schedule_deferred_gc()` через `QTimer.singleShot(250, ...)` с проверками `_is_closing`, `_shutdown_started` и `sip.isdeleted(self.mw)`.
  - В `CleanCacheDialog` глобальное правило `QLabel` ограничено контейнером `QWidget#CleanCacheBody QLabel`, а для дочерних `QMessageBox` задана явная тёмная стилизация из адаптивной палитры.
- **Установщик, синхронизация знаний и баг-репорты (`install.bat`, `ui/main_window.py`, `services/bug_report_service.py`):**
  - В `install.bat` добавлена предварительная проверка `"%PYTHON_BIN%" -m pip --version` с пропуском самообновления исправного `pip` и восстановлением через `ensurepip`, а также исправлены кавычки в `echo`.
  - В `ui/main_window.py` удалён локальный импорт `QTimer`, вызывавший `UnboundLocalError` при запуске `KnowledgeSyncWorker` после первого старта, и добавлено логирование `exc_info=True`.
  - В `services/bug_report_service.py` добавлены секция `### Session Warnings & Errors` (до 30 последних `WARNING`/`ERROR`/`CRITICAL` за сессию) и блок `## Last Error` из `get_last_recorded_error()`.

## v0.9.9.8-beta (2026-12-08)

> **Ключевое обновление:** полноценный голосовой контур на CPU (`Silero TTS v5` + `GigaAM` / резервный `faster-whisper`) без расхода 8 ГБ VRAM, выделенный потокобезопасный воркер с мгновенным прерыванием (`barge-in`) и защитой от эха, единая маршрутизация голоса `pc` / `mobile` с идемпотентностью и `ToolEngine` в мобильном шлюзе, опциональный HTTPS для работы микрофона в любых мобильных браузерах, автономная установка/докачка голосовых моделей, очистка кэша озвучки и кроссплатформенный запуск GUI на Linux.

### Что изменилось

#### Голосовой контур на CPU (`Silero TTS v5` + `GigaAM` / `Faster-Whisper`)

- **Изоляция от 8 ГБ VRAM и GPU-очереди:** синтез речи (`Silero TTS v5`) и распознавание (`GigaAM` на CPU/ONNX + `faster-whisper` `int8` fallback) вынесены из `TaskQueueWorker` / `VRAMArbiter` в выделенный pure-Python `VoiceWorker` (`max_workers=1`) с автоподбором потоков CPU (`get_voice_cpu_threads()`), локальным `abort_event` на задачу, `generation_epoch` и фиксацией сбоев в баг-репорты (`record_last_error()`).
- **Кэширование, сегментация и адаптация «под уши»:** длинные ответы разбиваются по предложениям с проверкой отмены между сегментами, готовые WAV-файлы кэшируются по `SHA-256` в `data/cache/tts/` (вне периметра целостности), а на ПК аудиоплеер прикрепляется непосредственно к целевому сообщению (`attach_audio()`). При автоозвучке текст автоматически очищается от кода, markdown, URL и служебных тегов (`prepare_speech_text()`).
- **Мгновенное прерывание (`barge-in`), защита от эха и адаптивный захват микрофона:** `AudioPlaybackCoordinator` на ПК останавливает предыдущий плеер и блокирует микрофон на время воспроизведения (`AudioInputService`), а при нажатии микрофона или «Стоп» без активной GPU-задачи прерывает только озвучку без вызова `lm_client.abort()`. Захват микрофона автоматически пробует `default_samplerate` / `48000` / `44100` Hz при отклонении `16000` Hz драйвером Windows MME.

#### Мобильный шлюз (`mobile_server`), маршрутизация `pc` / `mobile` и опциональный HTTPS

- **Единый координатор и восстановление после обрывов:** `VoiceSessionCoordinator` ведёт `per-session` источник (`pc` / `mobile`), `RLock`-блокировку от гонок `last-writer-wins`, переключение устройства на лету и TTL-реестр `request_id` (идемпотентность без повторного запуска LLM/TTS). В `/api/sessions/{session_id}/events` добавлен кольцевой буфер с `Last-Event-ID` / `last_event_id`, а в `/media/audio/{cache_key}` — раздача кэша с `ETag` и `HTTP Range` (`206`).
- **Удалённые инструменты, голос и опциональный HTTPS:** в `mobile_server` подключены `ToolEngine`, `/api/voice/transcribe`, `/api/voice/abort`, `/api/voice/status`, Push-to-Talk (`#btnMic`) и автоозвучка (`tts_ready`), а также опциональный HTTPS (`ssl_certfile` / `ssl_keyfile` через `NEONROUTE_MOBILE_SSL_CERT` / `NEONROUTE_MOBILE_SSL_KEY` или `config.json`) с `https://` QR-ссылками для работы `getUserMedia` в Firefox и других мобильных браузерах.

#### Установка (`install.bat`), докачка ассетов, обновления и очистка кэша

- **Установка и загрузка по требованию:** в `install.bat` устранена ловушка `SKIP_PIP=1` для `IS_EMBEDDED`, добавлена установка CPU-only PyTorch и `requirements-voice.txt` (`--skip-voice` / `NEONROUTE_SKIP_VOICE`), создан `scripts/download_voice_models.py` (загрузка `Silero TTS v5` и `faster-whisper-base` в `models/voice/` с прогресс-баром, `--if-missing`, `--offline`), а также локальный поиск `ffmpeg.exe` и докачка через `Range` (`*.part`).
- **Безопасность обновлений и очистка кэша:** все тяжёлые голосовые импорты сделаны ленивыми, `EnvironmentDoctor` умеет проверять и доустанавливать голосовые пакеты после обновления, `UpdatesDialog` предупреждает об отдельно запущенном `run_mobile_server.py` (защита от `WinError 32`), а в `CleanCacheDialog` добавлена категория очистки `Кэш озвучки (data\cache\tts)`.

#### Кроссплатформенный запуск GUI на Linux

- **Совместимость зависимостей и импортов с Linux / X11:** установка зависимостей из `requirements.txt` и запуск основного GUI-окна больше не падают на не-Windows системах из-за `pywin32`, `WindowsFramelessWindow` и `subprocess.STARTUPINFO` (благодарность `@amerika09`).

---

### Технический список изменений (Changelog)

- **Ядро CPU-голоса (`config.py`, `utils/concurrency.py`, `services/voice_worker.py`, `services/voice_text_adapter.py`, `services/tts_service.py`, `services/stt_service.py`, `ui/workers/shutdown_worker.py`):**
  - Добавлены `VOICE_MODELS_DIR`, `TTS_CACHE_DIR`, `get_voice_cpu_threads()`, `VoiceWorker` / `shutdown_voice_worker()`, `prepare_speech_text()` / `split_speech_segments()`, локальный `Silero TTS v5` на CPU, чистое ядро `ASREngine` (`GigaAM` + `faster-whisper`) и Qt-адаптер `AudioInputService` с фолбэком частоты дискретизации.
- **UI ПК, координация, `barge-in` и кэш (`ui/components/audio_player.py`, `ui/components/chat_bubble.py`, `ui/controllers/task_lifecycle_controller.py`, `ui/controllers/chat_flow_controller.py`, `ui/main_window.py`, `ui/dialogs/clean_cache_dialog.py`):**
  - Реализованы `AudioPlaybackCoordinator`, `_VoiceResultBridge` для прикрепления плеера к баблу (`attach_audio()`), `barge-in` без `lm_client.abort()`, и категория очистки `tts_cache` в `CleanCacheDialog`.
- **Мобильный шлюз и опциональный HTTPS (`services/voice_session_coordinator.py`, `mobile_server/config.py`, `mobile_server/api.py`, `run_mobile_server.py`, `mobile_server/schemas.py`, `mobile_server/routes/voice.py`, `mobile_server/routes/media.py`, `mobile_server/routes/chat.py`, `mobile_server/routes/sessions.py`, `mobile_server/routes/system.py`, `mobile_server/services/chat_service.py`, `mobile_server/static/`):**
  - Добавлены `VoiceSessionCoordinator`, роуты `/api/voice/*` и `/media/audio/{cache_key}` (`ETag` + `Range`), прямой пропуск `WAV`/`PCM` без `ffmpeg`, `ToolEngine` в мобильном чате, SSE ring-buffer, опциональный TLS в Uvicorn и кнопка `#btnMic` в PWA.
- **Установщик, загрузчики и обновления (`install.bat`, `requirements-voice.txt`, `scripts/download_voice_models.py`, `services/ffmpeg_downloader.py`, `services/environment_doctor.py`, `ui/dialogs/updates_dialog.py`, `scripts/build_release.py`):**
  - Добавлены `download_file_with_resume()`, `resolve_ffmpeg_executable()`, `VOICE_DEPENDENCY_CATALOG` и проверка внешнего `mobile_server` при обновлении.
- **Кроссплатформенный запуск GUI на Linux (`requirements.txt`, `ui/main_window.py`, `services/process_manager.py`):**
  - В `requirements.txt` добавлен маркер `sys_platform == "win32"` для `pywin32>=306`, в `ui/main_window.py` импорт `WindowsFramelessWindow` перенесён под `if sys.platform == "win32":`, а в `services/process_manager.py` аннотация возвращаемого типа `_get_win32_hidden_process_flags()` заменена с `Optional[subprocess.STARTUPINFO]` на `Optional[Any]` (благодарность `@amerika09`).

## v0.9.9.7-beta (2026-12-07)

> **Ключевое обновление:** расширение максимальной длины ответа нейросети до `12288` токенов с полной синхронизацией меню настроек сэмплирования, проверка контрольной суммы `SHA-256` при скачивании и докачке GGUF-моделей с HuggingFace, исправление запуска на новых версиях `PyQt6 6.12+`, потокобезопасность консоли логов, точный разбор европейского формата дат `DD.MM.YYYY` в напоминаниях и полировка промптинга для SDXL.

### Что изменилось

#### Длина ответа LLM, загрузка GGUF-моделей и совместимость с PyQt6 6.12+

- **Увеличение потолка длины ответа до `12288` токенов и синхронизация с меню настроек:** максимальный лимит генерации расширен с `4096` до `12288` токенов. Ползунок в окне параметров сэмплирования и валидатор настроек больше не сбрасывают значения выше `4096`, а режим Ассистента теперь честно учитывает выбранный пользователем предел `max_tokens` (в рамках доступного свободного места в контексте).
- **Проверка контрольной суммы `SHA-256` при скачивании GGUF-моделей:** при загрузке весов из каталога HuggingFace (включая докачку прерванных файлов по HTTP `206` и встроенный список рекомендуемых моделей) выполняется потоковая проверка `SHA-256` всего `.part`-файла перед его сохранением. Повреждённый файл автоматически удаляется с выводом понятной ошибки.
- **Исправление запуска на новых версиях `PyQt6 6.12+` / `PyQt6_sip 13.13+`:** устранена рекурсия (`stack overflow`) при инициализации синглтона `LMStudioClient` за счёт перехода на безопасный метакласс `_SingletonQObjectMeta` (PR #9, благодарность `@Elektron2016`).

#### Напоминания, консоль логов и генерация SDXL

- **Точный разбор формата времени напоминаний (`DD.MM.YYYY`):** строгий разбор числовых дат (включая `ДД.ММ.ГГГГ ЧЧ:ММ:СС`) теперь выполняется до эвристического парсера с принудительным порядком `DMY`, что исключило ошибочную трактовку дат вроде `07.12.2026 01:00:00` как американского формата `MM.DD.YYYY` (`2026-07-12`) с ложным отказом «Указанное время уже прошло».
- **Потокобезопасность консоли логов:** доступ к кольцевому буферу логов текущей сессии защищён мьютексом при записи, подсчёте, очистке и отрисовке списка — исключено падение `RuntimeError: deque mutated during iteration` при открытии окна логов во время активной фоновой работы.
- **Полировка промптинга под SDXL:** уточнены правила формирования тегов и описаний сцен для моделей семейства SDXL.

---

### Технический список изменений (Changelog)

- **Потолок длины ответа `12288` и синхронизация с UI (`config.py`, `services/llm_catalog_service.py`, `services/token_budget_manager.py`, `ui/dialogs/model_sampling_dialog.py`, `ui/controllers/assistant_flow_controller.py`):**
  - Значение `MASTER_MAX_RESPONSE_TOKENS` и верхняя граница `SAMPLING_PARAM_BOUNDS["max_tokens"]` увеличены с `4096` до `12288`, снято ограничение `4096` в `_on_max_tokens_slider_changed()`, ступени `TokenBudgetManager.calculate_context_budget()` обновлены до `12288 / 10240 / 9216`, а режим Ассистента привязан к пользовательскому `max_tokens` из настроек сэмплирования.
- **Верификация `SHA-256` при скачивании GGUF (`services/llama_downloader.py`, `ui/dialogs/gguf_catalog_dialog.py`):**
  - В `services/llama_downloader.py` добавлены `ChecksumMismatchError`, `_normalize_sha256`, `_extract_hf_sha256_from_headers` (поддержка `X-Linked-ETag` и `ETag`), потоковый `_compute_file_sha256` с поддержкой `cancel_event`, а также параметры `expected_sha256` и `verify_etag_sha256` в `download_file` с проверкой `.part`-файла с нулевого байта перед переименованием и удалением битого `.part` при несовпадении.
  - В `ui/dialogs/gguf_catalog_dialog.py` добавлено извлечение `s.lfs.sha256` в `_HFSearchWorker.run()`, обновление хэша при смене квантования в `_ModelCatalogCard._on_quant_changed()` и передача `expected_sha256` / `verify_etag_sha256=True` в `_GGUFDownloadWorker`.
- **Совместимость с `PyQt6 6.12+` (`services/lm_studio.py`):**
  - Инициализация синглтона `LMStudioClient` переведена с переопределения `__new__` на метакласс `_SingletonQObjectMeta`, что устраняет `stack overflow` на `PyQt6 6.12+` / `PyQt6_sip 13.13+` (PR #9, благодарность `@Elektron2016`).
- **Потокобезопасность консоли логов, парсер дат напоминаний и SDXL (`ui/log_console.py`, `services/tool_engine.py`):**
  - В `ui/log_console.py` доступ к `_CURRENT_SESSION_LOGS` защищён `_LOGS_LOCK = threading.Lock()`, а `LogConsoleDialog._refresh_log_view()` работает по снимку `list(_CURRENT_SESSION_LOGS)`.
  - В `ToolEngine.set_reminder()` добавлен приоритетный строгий разбор `datetime.strptime` (включая `%d.%m.%Y %H:%M:%S`) до вызова `dateparser` с настройкой `DATE_ORDER: 'DMY'`.
  - Внесена точечная корректировка промптинга для SDXL.

## v0.9.9.6-beta (2026-12-06)

> **Ключевое обновление:** ускорение запуска приложения и отзывчивости интерфейса — адаптивное управление потоками CPU/I/O и фоновым прогревом (`MemoryEngine` / `ModelRouter`) с учётом старта LLM/Forge и свободной VRAM, вынос тяжёлых операций (загрузка галереи персонажей, аватары, переключение сессий, импорт и синхронизация базы знаний) в фоновые потоки без фризов UI, быстрый опрос освобождения VRAM после выгрузки SD Forge, а также единый Fluent-стиль каталога Chub.ai и исправление нижней панели кнопок галереи персонажей.

### Что изменилось

#### Оптимизация запуска, отзывчивость UI и работа с памятью / VRAM

- **Адаптивный фоновый прогрев без конкуренции с запуском LLM/Forge:** фоновая инициализация векторной памяти (`warmup_memory_engine`) и отложенный расчёт эмбеддингов маршрутизатора (`ModelRouter.update_embeddings_async`) автоматически откладываются на `6.0–7.0 с`, если `llama-server` или SD WebUI Forge находятся в фазе старта/переключения либо запланирован холодный старт модели, и мягко замедляются (`5.0–6.0 с`) при низкой свободной VRAM (`< 1200 МБ`). Оценка свободной видеопамяти выполняется строго по готовой телеметрии без блокировки UI-потока.
- **Идемпотентный прогрев памяти при раннем запросе и адаптивные лимиты CPU:** если пользователь отправил сообщение до срабатывания таймера фонового прогрева, повторная индексация не запускается; число потоков `FastEmbed`, пулов I/O и `AnyIO` в мобильном сервере теперь автоматически адаптируется под количество ядер процессора ПК.
- **Вынос тяжёлой загрузки данных и аватаров в фон (нулевые фризы интерфейса):** переключение между диалогами в списке сессий, загрузка карточек в галерее персонажей, подготовка круговых аватаров в чате, а также импорт и ручная синхронизация базы знаний вынесены в фоновые потоки с защитой от гонок при быстром переключении или закрытии окон.
- **Быстрый опрос освобождения VRAM после выгрузки SD Forge:** при возврате `llama-server` после недавней выгрузки SD WebUI Forge (`< 8.0 с`) система выполняет короткий неблокирующий опрос занятой видеопамяти (шаг `0.12 с`, потолок `1.1 с`) с мгновенным выходом при падении занятости `<= 400 МБ` или стабилизации.

#### Интерфейс каталога Chub.ai и галереи персонажей

- **Каталог Chub.ai в едином стиле NeonRoute:** окно каталога персонажей переведено на безрамочный `IsolatedFramelessDialog` с `FluentTitleBar` и адаптивной палитрой; исправлена читаемость выпадающих списков и чекбоксов (`🇷🇺 На русском`, `18+ (NSFW)`), оформлены правая панель предпросмотра, прогресс-бар и сплиттер.
- **Аккуратная нижняя панель кнопок в галерее персонажей:** убраны дублирующие эмодзи из текста кнопок с векторными иконками (`Создать`, `Каталог Chub.ai`, `Импорт карты`, `Удалить`, `Сохранить`, `Выбрать компаньона`, `Отмена`), добавлены подробные всплывающие подсказки, а ширина кнопок зафиксирована так, чтобы текст не обрезался даже при минимальной ширине окна (`980 px`).

---

### Технический список изменений (Changelog)

- **Адаптивная конкурентность, VRAM-aware задержка прогрева и опрос после Forge (`utils/concurrency.py`, `ui/main_window.py`, `services/model_router.py`, `services/memory_db.py`, `services/process_manager.py`, `mobile_server/api.py`):**
  - В `utils/concurrency.py` реализованы `get_io_workers()`, `get_embed_threads()`, `get_anyio_thread_limit()`, `get_ready_free_vram_mb()`, `is_backend_starting_or_scheduled()` и `get_background_warmup_delay()`.
  - В `MainWindow._start_background_services()` и `ModelRouter.update_embeddings_async()` подключён адаптивный расчёт задержки прогрева, а также разведены по времени прогрев `FastEmbed` (`3.5 с`) и запуск `KnowledgeSyncWorker` (`2.5 с`) при `<= 8` ядрах и холодном старте LLM.
  - В `services/memory_db.py` добавлены `_is_memory_engine_warmed()` (идемпотентность `warmup_memory_engine()`) и передача `threads=get_embed_threads()` в `TextEmbedding(...)`; в `mobile_server/api.py` добавлен `lifespan`, ограничивающий пул `AnyIO` значением `get_anyio_thread_limit()`.
  - В `ProcessManager` добавлены `_shutdown_event`, `_is_shutdown_requested()` и `_wait_post_forge_vram_settle(max_wait_s=1.1, step_s=0.12)` в `start_llama_server_sync()` до захвата `_process_lock`.
- **Вынос I/O и подготовки данных в фоновые потоки (`ui/components/character_card_widget.py`, `ui/dialogs/characters_gallery_dialog.py`, `ui/dialogs/knowledge_manager_dialog.py`, `services/knowledge_watcher.py`, `ui/controllers/session_controller.py`, `ui/components/bubbles/avatar_renderer.py`, `ui/components/chat_list_item.py`, `ui/workers/model_discovery_worker.py`):**
  - Выделены потокобезопасные `render_seamless_avatar_image` и `get_cached_circular_avatar_image` (`QImage`-only), переведена загрузка карточек персонажей (`_load_characters`) в `ThreadPoolExecutor` с защитой `_load_generation`, а декодирование кастомных аватаров в списке чатов вынесено в пул `AvatarPrep` с защитой `_avatar_gen`.
  - Импорт (`_KnowledgeImportWorker`) и ручная синхронизация (`KnowledgeSyncWorker`) в `KnowledgeManagerDialog` переведены в `QThread` с блокировкой кнопок и остановкой при закрытии; из `KnowledgeWatcher._on_fs_event` убрано синхронное сканирование `_scan_files()`, а в `stop()` добавлено ожидание `_sync_worker`.
  - В `SessionController._switch_to_session` очистка KV-слота и загрузка сессии переведены в фоновый `SessionSwitchWorker` со счётчиком `_session_switch_generation`; в `ModelDiscoveryWorker` добавлены `stop()` / `cancel()` и проверки `_is_cancelled()`.
- **Единый Fluent-стиль каталога Chub.ai и галерея персонажей (`ui/dialogs/chub_catalog_dialog.py`, `ui/dialogs/characters_gallery_dialog.py`):**
  - `ChubCatalogDialog` переведён на `IsolatedFramelessDialog` с `FluentTitleBar` (`46 px`, скругление `14 px`) и адаптивной палитрой, исправлены стили `QComboBox QAbstractItemView`, `QCheckBox`, `RightPreviewPanel`, `QProgressBar` и `QSplitter::handle`, добавлен `_cleanup_workers()` при закрытии.
  - В `CharactersGalleryDialog` очищены дублирующие эмодзи на кнопках нижней панели (`btn_bar.setSpacing(8)`), выставлена минимальная ширина `sizeHint().width() + 14` и добавлены `toolTip`.

## v0.9.9.5-beta (2026-12-04)

> **Ключевое обновление:** защита флагов запуска SD WebUI Forge (`--ad-no-huggingface`, дедупликация CLI-аргументов и безопасный headless-режим `--nowebui` с Circuit Breaker), мгновенный показ сгенерированных картинок в чате до выгрузки чекпоинта из VRAM, надёжное сохранение KV-слотов и поддержка `--checkpoint-min-step` для SWA-моделей (Gemma 3/4), устранение задержки `2.5–2.8 с` на первом запросе в `VRAMArbiter`, чистая очистка устаревших бинарников при обновлении `llama.cpp` и штатный холодный старт LLM без выбранной модели.

### Что изменилось

#### SD WebUI Forge: защита аргументов, headless `--nowebui` и мгновенный показ PNG

- **Мгновенный показ готового PNG в чате:** сгенерированная картинка теперь сразу появляется в бабле сообщения после записи на диск — не дожидаясь ~5-секундной выгрузки чекпоинта Forge в RAM (`unload_checkpoint()` / `free_vram()`). При переключении сессии во время рендера ранний показ безопасно пропускается, а метаданные и параметры генерации сохраняются без повторного рендера.
- **Безопасный headless-режим `--nowebui` и ускоренный старт Forge:** при установке или первом запуске проверяется поддержка `--nowebui` с кэшированием по отпечатку сборки в `data/forge_capabilities.json`. После старта проверяется регистрация скриптов (`/sdapi/v1/scripts`), а при любом сбое срабатывает однократный Circuit Breaker с перезапуском в обычном режиме с WebUI. Шаг опроса готовности порта `7860` ускорен в 4 раза (с `1.0 с` до `0.25 с`).
- **Защита флагов запуска и исключение дублей в `forge_launcher.bat`:** перед добавлением `--ad-no-huggingface` система проверяет фактическое наличие расширения `ADetailer` в папках расширений Forge (с раскрытием NTFS Junctions/симлинков) и пропускает флаг, если расширение не установлено — это исключает вылет `launch.py` с ошибкой `unrecognized arguments`. Все стартовые аргументы проходят упорядоченную дедупликацию, а `forge_launcher.bat` больше не дублирует флаги через `COMMANDLINE_ARGS` и `%*`.
- **Чистые логи и минимум лишних сетевых опросов:** проверки готовности и здоровья Forge переведены с тяжёлого `/sdapi/v1/sd-models` на лёгкий `/sdapi/v1/options` (с 10-секундным кэшем моделей), зачистка остаточных процессов Forge привязана строго к настроенному пути установки без хардкода `neyroGPD`, а повторяющиеся access-логи прогресса (`GET /sdapi/v1/progress ... 200 OK`) убраны из основного лога.

#### Движок LLM (`llama-server`), KV-слоты и арбитраж VRAM

- **Быстрый первый отклик LLM без ложного ожидания `VRAMArbiter`:** при холодном старте (`GPUOwner.NONE -> GPUOwner.LLM`) с неактивным SD Forge арбитр больше не тратит `2.5–2.8 с` на холостое ожидание падения занятости VRAM, если `llama-server` уже загружен в память (барьер стабилизации сохраняется только после реальной диффузии или активного Forge).
- **Надёжное сохранение KV-слотов и поддержка SWA (`Gemma 3/4`):** перед сохранением KV-слота (`POST /slots/0?action=save`) система вне блокировки дожидается перехода слота 0 в `idle` и делает до 3 попыток при транзиентных сбоях. Для моделей со Sliding Window Attention (`sliding_window > 0`) автоматически передаётся адаптивный `--checkpoint-min-step`.
- **Чистое обновление `llama-server` и штатный старт без выбранной модели:** при скачивании новой сборки `llama.cpp` устаревшие файлы (`ggml-*.dll`, `llama-*.exe`, `mtmd.dll` и др.) автоматически удаляются перед распаковкой без затрагивания профиля `bin/prismml/` и CUDA runtime DLL. Если модель ещё не выбрана (`""`), движок остаётся в штатном состоянии `STOPPED` без перехода в `ERROR` и циклических попыток рестарта.

---

### Технический список изменений (Changelog)

- **Локация `ADetailer`, дедупликация флагов и `--nowebui` (`core/forge_locator.py`, `services/art_director/vram_policy.py`, `services/forge_downloader.py`, `ui/dialogs/forge_settings_dialog.py`, `services/process_manager.py`):**
  - В `core/forge_locator.py` добавлены `resolve_forge_webui_candidates()` и `has_forge_adetailer_extension()`.
  - В `services/art_director/vram_policy.py` добавлены `check_forge_adetailer_support()`, финальная упорядоченная дедупликация стартовых аргументов и система автодетекта/кэширования `--nowebui` (`compute_forge_build_fingerprint()`, `check_forge_nowebui_support()`, `get_forge_nowebui_status()`, `set_forge_nowebui_status()` с кэшем `data/forge_capabilities.json`).
  - В `services/forge_downloader.py` (`create_forge_launcher_bat()`) очищен `COMMANDLINE_ARGS=` при передаче аргументов через `%*`, а в `install_forge_pipeline()` подключена проверка поддержки `--nowebui`; в `ForgeSettingsDialog` значение `current_ad_no_hf` привязано к `DEFAULT_CONFIG["forge_ad_no_huggingface"]` и обновлена подсказка.
  - В `ProcessManager._run_forge_start()` шаг поллинга порта уменьшен до `0.25 с`, добавлены `_verify_nowebui_scripts()`, `_trigger_nowebui_circuit_breaker()` и фильтрация шума `_is_forge_progress_200_log()`; в `_run_forge_stop()` и `shutdown_all()` зачистка процессов переведена на `_is_managed_forge_process()`.
- **Ранний показ PNG и оптимизация опросов Forge (`services/forge_client.py`, `services/assistant_flow.py`, `services/roleplay_flow_controller.py`, `ui/main_window.py`, `ui/controllers/hardware_engine.py`, `ui/controllers/assistant_flow_controller.py`, `ui/controllers/chat_flow_controller.py`, `ui/models_manager/workers.py`, `ui/workers/model_discovery_worker.py`):**
  - В `ForgeClient` добавлены сигнал `image_saved = pyqtSignal(str)`, коллбэк `on_image_saved`, 10-сек TTL-кэш `_get_models_cached()`, параметр `force_refresh` в `get_models()` и лёгкий healthcheck `/sdapi/v1/options` с fallback при `404`.
  - В `MainWindow` подключён `forge_client.image_saved` (`QueuedConnection`) к `HardwareEngineMixin._on_forge_image_saved()` с проверкой живости виджета (`sip.isdeleted`) и совпадения `session_id`; в `_handle_assistant_art_completed()` и `_on_task_finished()` обеспечена идемпотентность по `widget._early_mounted_path`.
- **KV-слоты, SWA-чекпоинты, арбитраж VRAM и обновление `llama.cpp` (`services/process_manager.py`, `services/server_config.py`, `services/vram_arbiter.py`, `services/llama_downloader.py`, `ui/controllers/hardware_engine.py`):**
  - В `ProcessManager` добавлены `_extract_slot_entry()`, `_wait_slot_idle()` (вне `_process_lock`) и retry-логика в `_save_kv_slot_for_eviction()`, а также pre-check пустой модели с переходом в `ServerState.STOPPED` в `start_llama_server_sync()` и `_run_lms_start()` (с поддержкой `allow_empty_fallback` в `ServerConfigResolver.resolve_model_path()` и пропуском авторестарта в `_check_and_restart_lms_periodic()`).
  - В `ServerConfigResolver` добавлен `resolve_swa_checkpoint_args()` с кэшем `_CHECKPOINT_MIN_STEP_SUPPORT_CACHE` и расчётом `--checkpoint-min-step` (`max(512, min(2048, active_ctx // 16))`).
  - В `VRAMArbiter` передача `was_diffusion=(old_owner == GPUOwner.DIFFUSION)` исключила холостое ожидание `_wait_for_vram_stabilization()` при переходе `NONE -> LLM` с неактивным Forge; в `LlamaDownloader` добавлена очистка устаревших файлов `_cleanup_stale_llama_binaries()` перед распаковкой архивов.

## v0.9.9.4-beta (2026-12-03)

> **Ключевое обновление:** перевод напоминаний в режиме Ассистента на автономный вызов нейросети (`<<TOOL:set_reminder>>`) со сквозной диагностикой и безопасным Windows Toast, устранение потери фоновой консолидации портрета в простое, универсальная схема из 4 секций досье с честным удалением фактов в «Знания о вас», модернизация окна просмотра сгенерированных картинок и блока «Инфо генерации», отказоустойчивая проверка обновлений с обходом системного прокси и устранение сбоя `access violation (0xC0000005)` при закрытии программы.

### Что изменилось

#### Автономные напоминания, память и консолидация портрета

- **Автономный вызов напоминаний (`<<TOOL:set_reminder>>`) в режиме Ассистента:** убран жёсткий входной перехватчик по слову «напомни» — теперь нейросеть сама формирует структурированный вызов инструмента прямо из статического ядра системного промпта. Добавлены автокоррекция перехода через полночь (`<24 ч` → `+1 день`), защита от дублей в окне `±60` с, безопасная передача текста в Windows Toast через переменную окружения `NR_TOAST_TEXT` (без поломок на кавычках и символе `$`) и сквозное `[Reminder]`-логирование.
- **Надёжная фоновая консолидация портрета в простое:** устранена самоблокировка задачи `memory_consolidation` внутри очереди (`task_queue_busy`), добавлен автоматический запуск таймера простоя при старте приложения с незавершённой консолидацией (`__meta_dirty__`) и перепланирование при временной занятости GPU; лимит генерации увеличен до `500` токенов.
- **Чистые слоты памяти и единые 4 секции досье:** введён явный дефолт `slot_key = "none"` и семантическая проверка совместимости при вытеснении (`cosine dist <= 0.65`), чтобы несвязанные события не перетирали друг друга. Досье приведено к 4 универсальным полкам (`Профиль и среда:`, `Дела и планы:`, `Интересы и предпочтения:`, `Дополнительно:`) с отображением всех активных фактов и их честным сквозным удалением из SQLite и векторного индекса при редактировании поля «Знания о вас».

#### Просмотр изображений, генерация и полировка интерфейса

- **Обновлённое окно просмотра картинок и блок «Инфо генерации»:** блоки `Prompt` и `Negative Prompt` переведены на современные карточки `CodeBlockWidget` со скруглёнными краями и кнопкой копирования в углу; при наличии параметров генерации окно предпросмотра открывается шире (`900 px`) без сжатия самой картинки, а нижние кнопки действий всегда остаются закреплёнными на экране.
- **Без зависшего плейсхолдера «СИНТЕЗ КАДРА // GENERATING» при выключенном SD Forge:** если SD Forge не запущен, при появлении арт-тега в чате больше не создаётся пустое окно ожидания рендера — отображается только кнопка «🎨 Сгенерировать иллюстрацию».
- **Полировка диалогов настроек, знаний и моделей генерации:** на вкладке «Ассистент» убраны устаревшие поля выбора модели и автогенерации арта и добавлены адаптивные скроллбары; в «Знаниях Эларии» счётчик проиндексированных документов и триггеров перенесён внутрь вкладки «База знаний»; в «Моделях генерации» расширена кнопка «Проверить выбор» без обрезки текста, а длинные строки в полях чекпоинта и триггеров показываются с начала строки.

#### Отказоустойчивые обновления и чистое завершение работы

- **Проверка обновлений без сетевых таймаутов и зависаний прокси:** увеличены таймауты (`8 с` на соединение, `20 с` на чтение), добавлены автоматические повторы при сбоях, обход проблемного системного прокси (`trust_env=False`), прямой fallback загрузки `release_manifest.json` в обход `api.github.com` и безопасное закрытие окна обновлений во время активной загрузки.
- **Устранение `access violation (0xC0000005)` при выходе из программы:** сторожевой поток завершения `ShutdownWorker` переведён на управляемую остановку с ожиданием завершения и синхронным закрытием диалога прогресса до разрушения `QApplication`.

---

### Технический список изменений (Changelog)

- **Автономные напоминания и Windows Toast (`services/assistant_prompt_builder.py`, `services/tool_engine.py`, `services/memory_db.py`, `ui/controllers/chat_flow_controller.py`, `ui/controllers/assistant_flow_controller.py`, `ui/controllers/reminder_controller.py`):**
  - В `SYSTEM_PERSONA_TEMPLATE` добавлена секция `### ИНСТРУМЕНТ НАПОМИНАНИЙ`; из `_on_send_clicked()` удалён входной regex-перехватчик, а в `_flush_stream_buffer()` добавлено удержание хвоста `<<TOOL|<<$` до завершения стриминга.
  - В `_handle_assistant_llm_response()` реализовано однопроходное выполнение `set_reminder` через `ToolEngine.execute_tool_call()`, очистка тегов `ToolEngine.strip_tool_tags()` и вывод статусной строки `⏰` / `⚠️`.
  - В `ToolEngine.set_reminder()` добавлены автокоррекция перехода через полночь (`<24h`), отказ при далёком прошлом и логирование `[Reminder]`; в `MemoryDB.add_reminder()` — идемпотентность в окне `±60` с; в `ReminderController._dispatch_toast()` — передача текста через `$env:NR_TOAST_TEXT` и фоновая проверка результата `_monitor_powershell_toast`.
- **Консолидатор досье, слоты памяти и «Знания о вас» (`services/vram_arbiter.py`, `services/memory_consolidator.py`, `services/memory_extractor.py`, `services/memory_db.py`, `services/user_profile_manager.py`, `ui/main_window.py`):**
  - В `VRAMArbiter` добавлен `schedule_idle_consolidation_if_dirty()` (вызывается в `MainWindow._release_startup_barrier()`) и перепланирование при отказе в `_on_idle_timer()`.
  - В `MemoryConsolidator.can_run_consolidation()` добавлен параметр `current_task=None` (исключает самоблокировку `task_queue_busy`), `max_tokens` увеличен до `500`, а схема досье переведена на 4 канонические секции (`profile_context`, `goals_plans`, `interests_preferences`, `manual_summary`) с миграцией legacy-ключей.
  - В `MemoryExtractor` добавлен дефолт `slot_key = "none"`, а в `MemoryDB` реализованы семантическая проверка вытеснения (`cosine dist <= 0.65`), полный вывод активных фактов в `get_editable_knowledge_summary()` и сквозное удаление (`user_memory` + `LanceDB` + `_invalidate_bm25_index()` + `clear_all()`) в `save_manual_knowledge_summary()`.
- **Окно просмотра изображений, «Инфо генерации» и оффлайн-Forge (`ui/components/code_block_widget.py`, `ui/components/bubbles/workspace_cards.py`, `ui/components/bubbles/image_preview_dialog.py`, `ui/controllers/chat_flow_controller.py`, `assistant_flow_controller.py`):**
  - В `CodeBlockWidget` добавлены `highlight: bool = True`, `max_browser_height`, `ScrollBarAsNeeded` и метки `Prompt` / `Negative Prompt`; в `GenerationInfoAccordionWidget` блоки промптов переведены на `CodeBlockWidget`.
  - В `ImagePreviewDialog` задана ширина `900 px` при наличии `generation_params`, область контента обёрнута в `content_scroll` (`QScrollArea`), а панель кнопок закреплена снизу.
  - В `_flush_stream_buffer()` и `_handle_assistant_llm_response()` добавлена проверка `pill_forge.is_online` перед вызовом `show_art_loading_placeholder()`.
- **Отказоустойчивая проверка обновлений (`services/integrity_service.py`, `ui/workers/integrity_worker.py`, `ui/dialogs/updates_dialog.py`):**
  - В `fetch_remote_release_manifest()` установлен таймаут `DEFAULT_UPDATE_CHECK_TIMEOUT = (8.0, 20.0)`, добавлены `_build_update_session()` с `Retry`, `_http_get_with_retry()` с обходом прокси (`trust_env=False`), прямой fallback `_fetch_manifest_direct_fallback()` и поддержка `cancel_check` / `_detach_worker_if_running()` в `UpdatesDialog`.
- **Полировка UI и чистое завершение работы (`ui/dialogs/user_settings_dialog.py`, `knowledge_manager_dialog.py`, `ui/models_manager_dialog.py`, `mixins.py`, `ui/workers/shutdown_worker.py`, `ui/main_window.py`, `main.py`):**
  - В `UserSettingsDialog` удалены легаси-поля `combo_asst_model` и `art_mode_segmented`, добавлена стилизация скроллбаров; в `KnowledgeManagerDialog` перенесён `caption_label` на вкладку `docs_page`; в `ModelsManagerDialog` расширена `btn_test_match` (`setMinimumWidth(175)`) и добавлен `_reset_cursor_start()`.
  - В `ShutdownWorker`, `MainWindow._on_shutdown_finished()` и `main.py` реализованы управляемая остановка сторожевого потока (`threading.Event`), синхронное закрытие `_shutdown_dialog` и явная очистка объектов до разрушения `QApplication`.

## v0.9.9.3-beta (2026-12-02)

> **Ключевое обновление:** сквозная модернизация долговременной памяти Ассистента и ролевой памяти РП-чата с гибридным поиском `BM25 + Dense + RRF`, версионированием фактов по слотам, фоновой консолидацией портрета в простое и ручным редактированием знаний в настройках («О себе» / «Знания о вас»), единая изоляция всех модальных диалогов (`IsolatedFramelessDialog`) без DWM-сдвига главного окна и корректные пропорции плейсхолдера генерации изображений в JSON-режиме.

### Что изменилось

#### Долговременная память, персонализация и ролевая память (`roleplay`)

- **Умная долговременная память и разрешение конфликтов (`user_memory`, `user_dossier`):** устаревшие факты больше не копятся как противоречащие дубли — при обновлении сведений в закрытых слотах (`ALLOWED_MEMORY_SLOTS`: GPU, ОС, стек, проект, стиль и др.) старые записи автоматически помечаются `superseded` и исключаются из активного индекса.
- **Гибридный поиск с учётом свежести:** поиск фактов как в режиме Ассистента, так и в РП-чате теперь сочетает семантические векторы (L2-нормализованный `cosine`) и точный лексический индекс `BM25Index` (с учётом редких технических токенов, имён NPC и артефактов) через RRF.
- **Фоновый консолидатор портрета в простое (`MemoryConsolidator`):** во время бездействия пользователя (`90` с, строго при `GPUOwner.LLM` и пустой очереди, без выгрузки Forge) система аккуратно синтезирует накопленные факты в компактный портрет `<UserDossier>` (общий бюджет персонализации в `<TurnContext>` не превышает 400 токенов). При возврате пользователя фоновый запрос мгновенно прерывается через локальный `abort_event` без порчи состояния LLM-клиента.
- **Адаптация под стиль и ручное редактирование в настройках:** добавлен CPU-трекер стиля общения пользователя (`assistant`), а в окне «Настройки профиля и Эларии» поле «Контекст о вас» переименовано в **«О себе»**, под ним появился блок **«Знания о вас»** для просмотра и ручной правки накопленного портрета.
- **Укрепление ролевой памяти и паритет Mobile Gateway:** починен вызов `RPCastExtractor` в мобильном сервере, добавлена инъекция `<ActiveCast>` в `messages[-1]`, сохранена 100% неизменность системного промпта (`messages[0]`) при `RECALL_TRIGGERS`, внедрено приоритетное вытеснение в `rp_memory` (сохраняющее сюжетные вехи и отношения) и сброс состояния персонажа игрока при смене персоны в сессии.

#### Интерфейс, модальные окна и генерация изображений

- **Единая изоляция всех модальных диалогов (`IsolatedFramelessDialog`):** все дочерние окна из меню «Параметры и настройки» и боковой панели переведены на единый базовый класс с изоляцией Win32 owner HWND (`parent=None` + `ApplicationModal`), что полностью исключило визуальный сдвиг главного окна при сворачивании и разворачивании.
- **Корректные пропорции окна «СИНТЕЗ КАДРА // GENERATING» в JSON-режиме:** при потоковом ответе модели в формате Structured JSON плейсхолдер ожидания кадра больше не открывается «вслепую» в горизонтальном размере на первом символе `{`, а дожидается поля `aspect_ratio` (`portrait`, `square`, `wide`, `ultrawide` и др.) и плавно перестраивает размеры без скачков макета и залипания ширины бабла.

---

### Технический список изменений (Changelog)

- **Прерываемый LLM-клиент и сервисная телеметрия (`services/lm_studio.py`, `services/task_queue.py`):**
  - В `LMStudioClient.chat_completion()` добавлены параметры `purpose`, `abort_event`, `abort_reason`, локальный daemon-watcher на `resp.close()`, короткий таймаут `(3.0, 45.0)` для фоновых вызовов, структурированные логи `[LMS-SERVICE] START / DONE / ABORTED` и преобразование сетевых ошибок при отмене по `abort_event` в `InterruptedError` без сброса `_is_model_unloaded` и `is_oom_failure`.
  - В `TaskQueueWorker` добавлены `abort_current_if_type()` и защита `exclude_types` по умолчанию в `abort_tasks_by_type()`, обновление `notify_user_activity()` для пользовательских задач и планирование `schedule_idle_consolidation()` при опустошении очереди.
- **Хранилище, гибридный поиск и фоновая консолидация памяти (`services/memory_db.py`, `services/memory_extractor.py`, `services/memory_consolidator.py`, `services/user_profile_manager.py`, `services/vram_arbiter.py`, `ui/workers/shutdown_worker.py`):**
  - В `MemoryDB._init_db()` добавлена идемпотентная миграция `user_memory` (`category`, `slot_key`, `status`, `superseded_by`, `updated_at`, `confidence`), `rp_memory` (`category`) и таблица `user_dossier`.
  - Реализованы `BM25Index + LanceDB cosine RRF` в `search_relevant_facts()` (с бонусом свежести `+0.08`) и `search_rp_memories()`, приоритетное вытеснение в `add_rp_memory()`, а также `get_editable_knowledge_summary()` / `save_manual_knowledge_summary()`.
  - В `MemoryExtractor._run_extraction()` подключены `stream=True`, `enable_thinking=False`, `id_slot=None`, `purpose="memory_fact_extraction"`, объектная JSON-схема и CPU-функция `update_user_style_metrics()`.
  - Создан `MemoryConsolidator` с TOCTOU-защитой и Non-Destructive Merge; в `VRAMArbiter` добавлены `notify_user_activity()`, `schedule_idle_consolidation()` и `cancel_idle_consolidation()` (очистка подключена в `ShutdownWorker`).
- **Контекст, UI настроек и Mobile Gateway (`services/assistant_prompt_builder.py`, `services/context_window_builder.py`, `services/assistant_flow.py`, `ui/dialogs/user_settings_dialog.py`, `ui/controllers/task_lifecycle_controller.py`, `mobile_server/`, `services/rp_cast_extractor.py`, `services/rp_cast_manager.py`):**
  - В `AssistantPromptBuilder.build_turn_context()` добавлен `<UserDossier>`, дедупликация фактов и лимит `<= 400` токенов; в `ContextWindowBuilder` — иммутабельное обновление `messages[-1]`, инъекция `<ActiveCast>` в РП и сохранение `messages[0]` при `RECALL_TRIGGERS`.
  - В `UserSettingsDialog` добавлены «О себе» и «Знания о вас» с кнопкой обновления и защитой от холостой перезаписи `user_dossier`.
  - В `mobile_server/routes/chat.py` добавлен перехват `handle_memory_command()` до запуска LLM, трекинг активности и стиля; в `mobile_server/services/chat_service.py` исправлен вызов `RPCastExtractor.extract_cast_async()`; в `RPCastExtractor` добавлены `_last_turn_signatures` по `session_id` и потоковая отмена, а в `RPCastManager` — сброс `player_state` и `relationship_context` при смене `active_persona_key`.
- **Единая изоляция модальных диалогов (`ui/common/isolated_frameless_dialog.py`, `ui/dialogs/*`, `ui/log_console.py`, `ui/models_manager_dialog.py`):**
  - Реализован `IsolatedFramelessDialog(FramelessDialog)` с `self._parent_ref`, `logical_parent()`, однократным центрированием в `showEvent()` и очисткой `QApplication.restoreOverrideCursor()` в `reject()` / `accept()`.
  - На `IsolatedFramelessDialog` и `self.logical_parent()` переведены 17 модальных окон (`LLMEngineSettingsDialog`, `ModeModelSettingsDialog`, `ForgeSettingsDialog`, `UserSettingsDialog`, `KnowledgeManagerDialog`, `CleanCacheDialog`, `BackgroundSettingsDialog`, `ModelSamplingDialog`, `ChatMediaGalleryDialog`, `DependencyDialog`, `HelpDialog`, `AboutDialog`, `UpdatesDialog`, `CharactersGalleryDialog`, `BugReportDialog`, `LogConsoleDialog`, `ModelsManagerDialog`).
- **Пропорции плейсхолдера синтеза кадра в JSON-режиме (`ui/controllers/chat_flow_controller.py`, `ui/components/assistant_chat_bubble.py`):**
  - В `ChatFlowControllerMixin._flush_stream_buffer()` при `art_filter.is_json_stream == True` из буфера стриминга извлекается `aspect_ratio` перед вызовом `bubble.show_art_loading_placeholder()`.
  - В `AssistantChatMessageWidget.show_art_loading_placeholder()` реализовано динамическое обновление геометрии существующего `CyberpunkArtPlaceholderWidget` (`target_width`, `target_height`, `setFixedWidth()`, `bubble_container.setMinimumWidth()`, `_placeholder_height_anim`) и восстановление `_pre_placeholder_min_width` в `hide_art_loading_placeholder()`.

## v0.9.9.2-beta (2026-12-01)

> **Ключевое обновление:** нативная поддержка MTP-моделей (`draft-mtp`) с умным fallback и идемпотентным запуском `llama-server`, каскадная автонастройка параметров сэмплирования для GGUF по кнопке **«✨ Автонастройка»**, нативные карточки кода с подсветкой синтаксиса и копированием, переход на шрифт `Segoe UI Variable Text`, плавные края у капсул источников (`Edge Feathering`), устранение DWM-сдвига главного окна после `SettingsDialog` и усиление изоляции песочницы.

### Что изменилось

#### Поддержка MTP-моделей, автонастройка сэмплирования и быстрый старт LLM

- **Нативная поддержка MTP-моделей (`Multi-Token Prediction`):** программа автоматически распознаёт встроенные `nextn`-слои в GGUF-моделях, учитывает их вес и KV-кэш в расчёте слоёв GPU и адаптивного контекста, а в окне «Настройки движка LLM (`llama-server`)» появился переключатель MTP и выбор глубины предсказания (`Шаг 2 / 3 / 4`). При несовместимости или нехватке VRAM система сначала перезапускает модель без MTP, сохраняя 100% слоёв на GPU, и выводит процент принятых draft-токенов в `[LMS-TELEMETRY]`.
- **Устранение лишних перезагрузок `llama-server` на первом запросе:** `LMStudioClient` и `ProcessManager` теперь используют единый SSOT-контекст и идемпотентную проверку уже запущенного `READY`-сервера, исключая двойные/тройные рестарты и лишние задержки при холодном старте.
- **Каскадная автонастройка параметров сэмплирования («✨ Автонастройка»):** в диалоге настройки текстовой модели (как для глобальных настроек режима, так и для отдельного чата) появилась кнопка автоподбора параметров под конкретную модель GGUF. Система считывает архитектуру и квантование (с защитным `Quant Guard` для `PTQ1_0`, `IQ1`, `IQ2`, `Q2_K`), ищет оригинальный конфиг на HuggingFace в фоне (с быстрым отказом при отсутствии сети), сохраняет персональные пресеты по моделям и проверяет корректность всех параметров.

#### Нативные карточки кода, типографика и полировка интерфейса

- **Нативные карточки кода с подсветкой и копированием (`CodeBlockWidget`):** ограждённые блоки кода (`Python`, `PowerShell`, `Bash`, `JSON` и др.) в чате теперь рендерятся как отдельные тёмные карточки со скруглёнными краями, названием языка, подсветкой синтаксиса и кнопкой копирования в правом верхнем углу — с плавным обновлением прямо во время стриминга без поломки Markdown-таблиц.
- **Современный шрифт `Segoe UI Variable Text` и плавные края капсул источников:** основной текст в баблах сообщений и поле ввода переведён на нативный шрифт Windows 11 `Segoe UI Variable Text`, плашки памяти и документов (`KnowledgeSourceChip`) получили мягкое затухание краёв (`Edge Feathering`), а ссылки `http(s)://...` больше не конфликтуют с парсером локальных путей и не захватывают соседнюю пунктуацию.
- **Устранение сдвига главного окна после закрытия настроек:** `SettingsDialog` переведён на изолированное модальное окно (`parent=None` + `ApplicationModal`), что полностью исключило визуальный сдвиг главного окна при последующем сворачивании и разворачивании.

#### Безопасность песочницы, миграции базы памяти и стабильность

- **Ужесточена изоляция песочницы (`SandboxGuard`):** убрано безусловное разрешение на системный каталог `Temp` и пропуск по подстроке `pytest-` в пути — доступ к сторонним временным директориям вне `workspace` жёстко блокируется.
- **Автомиграция старых баз `memory.db` и защита от битых сессий:** при открытии старой базы памяти недостающая колонка `status` в таблице `reminders` добавляется автоматически без потери данных, повреждённые файлы сессий с неверной структурой безопасно отбрасываются при загрузке, а фоновая проверка целостности при старте защищена от необработанных исключений.

---

### Технический список изменений (Changelog)

- **Поддержка MTP-моделей, идемпотентный старт и телеметрия (`services/layer_budgeter.py`, `services/server_config.py`, `services/process_manager.py`, `services/lm_studio.py`, `utils/config_manager.py`, `ui/dialogs/llm_engine_settings_dialog.py`):**
  - В `LayerBudgeter._parse_gguf_header()` и `parse_gguf_metadata()` тензоры `*.nextn.*` отделены в `mtp_bytes` с извлечением `nextn_predict_layers`, `mtp_weight_mb` и `has_mtp` (`CURRENT_CACHE_SCHEMA_VERSION = 6`); учтены в `estimate_kv_cache_mb()`, `calculate_layer_offload()` и отпечатке `_get_hardware_fingerprint()`.
  - В `ServerConfigResolver` выделен `_probe_server_help()` и добавлен `resolve_mtp_args()` с кэшем `_MTP_SUPPORT_CACHE` и клампингом `draft_max` (`1..8`); в `DEFAULT_SETTINGS` добавлены `mtp_enabled: True` и `mtp_draft_max: 3`; в `LLMEngineSettingsDialog` добавлена карточка `mtpFrame` (`switch_mtp`, `combo_mtp_draft`).
  - В `ProcessManager.start_llama_server_sync()` добавлены инжекция `--spec-type draft-mtp --spec-draft-n-max <N>`, идемпотентный guard `_is_same_llama_server_running()`, флаг `force_restart=True` в `restart_llama_server_async()`, инвалидация `slot_metadata.json` при смене MTP и распознавание ошибок MTP (`is_mtp_startup_error`).
  - В `LMStudioClient` добавлены `_resolve_target_context()` (SSOT через `LayerBudgeter.get_effective_model_context()`), пропуск преждевременного `check_health()` при `server_state` в `("starting", "restoring")`, приоритетный fallback без MTP (`_mtp_disabled_fallback_model`) и телеметрия `draft_n` / `draft_n_accepted` в `[LMS-TELEMETRY]`.
- **Каскадная автонастройка параметров сэмплирования (`services/llm_catalog_service.py`, `utils/config_manager.py`, `services/session_manager.py`, `ui/workers/llm_sampling_worker.py`, `ui/dialogs/model_sampling_dialog.py`, `ui/controllers/dialog_controller.py`):**
  - Реализован `resolve_llm_sampling_preset()` с BFS-поиском по HuggingFace API (`_HF_TIMEOUT_SEC = 2.5`, `_HF_TOTAL_BUDGET_SEC = 7.0`, TTL-кэш `600s`), fallback-профилями семейств моделей, `Quant Guard` для низкобитных квантов, расчётом `context_length` и санитайзером `_sanitize_sampling_params()` по `SAMPLING_PARAM_BOUNDS`.
  - В `DEFAULT_SETTINGS` добавлен `model_sampling_overrides: {}`, в `ConfigManager` реализованы атомарные методы работы с оверрайдами под `RLock`, а в `SessionManager` — единый SSOT-резолвер `get_effective_sampling_params()` (внедрён во все контроллеры чата, инженерного субагента и мобильный сервер).
  - Добавлен фоновый воркер `LLMSamplingAutoFillWorker(QThread, parent=None)` и кнопка **«✨ Автонастройка»** в `ModelSamplingDialog`.
- **Нативные карточки кода, сегментированный рендер и типографика (`ui/components/code_block_widget.py`, `ui/components/chat_bubble.py`, `ui/components/rp/rp_chat_bubble.py`, `ui/components/input_box.py`, `ui/components/chat_message_widget.py`):**
  - Реализованы `CodeBlockWidget(QFrame)`, `split_markdown_code_segments()`, `format_code_language_label()` и `highlight_code_to_html()` с поддержкой инкрементального стриминга и копирования через `TransparentToolButton(FIF.COPY)`.
  - `ChatMessageWidget` и `RPChatMessageWidget` переведены на сегментированный рендер (`BubbleContentContainer`), шрифт обновлён на `'Segoe UI Variable Text', 'Segoe UI', sans-serif`, улучшены стили инлайн-кода и заголовков, исправлен `_format_http_link()` без захвата пунктуации и конфликта с `path_link_sub`.
  - В `KnowledgeSourceChip` реализован `paintEvent()` с `Edge Feathering` (`CompositionMode_DestinationIn`).
- **Изоляция модального цикла, безопасность песочницы и миграции (`ui/dialogs/settings_dialog.py`, `ui/controllers/dialog_controller.py`, `services/sandbox_guard.py`, `services/memory_db.py`, `services/session_manager.py`, `ui/workers/integrity_worker.py`):**
  - `SettingsDialog` переведён на `super().__init__(parent=None)` + `Qt.WindowModality.ApplicationModal` с однократным центрированием в `showEvent` и очисткой курсоров в `_open_settings_dialog()`.
  - В `SandboxGuard` убран безусловный допуск `tempfile.gettempdir()` и подстроки `"pytest-"` в пользу `_is_pytest_allowed_path()`.
  - В `MemoryDB._init_db()` добавлена идемпотентная миграция колонки `status` в `reminders`, в `SessionManager.load_session()` — валидация `isinstance(data, dict)`, в `LocalIntegrityWorker.run()` — защитный перехват исключений.
- **Верификация (`tests/`):**
  - Добавлены и обновлены наборы тестов (`test_llama_startup_idempotency.py`, `test_mtp_pipeline_smoke.py`, `test_llm_catalog_service.py`, `test_code_block_widget.py`, `test_tool_engine.py`, `test_engineer_tdd_pipeline.py`, `test_memory_db_migrations.py`, `test_workers_contracts.py` и др.); полный прогон `pytest -q`: **1131 passed, 1 xfailed**.

## v0.9.9.1-beta (2026-11-29)

> **Ключевое обновление:** фоновая загрузка и докачка моделей Civitai с авто-реконнектом, вкладка «Последние загрузки» и шифрование API-ключа через Windows DPAPI, атомарный апдейтер `Stage + Restart` с откатом к предыдущей версии в 1 клик, единый Fluent-интерфейс и плавные скроллеры во всех диалогах, а также расширенная диагностика баг-репортов.

### Что изменилось

#### Фоновая загрузка, докачка и аккаунт Civitai

- **Фоновая загрузка и докачка моделей с авто-реконнектом:** закрытие окна «Каталог Civitai» больше не прерывает скачивание — загрузка продолжается в фоне, отображает прогресс, оставшееся время (ETA) и значок паузы прямо в кнопке, умеет ставить скачивание на паузу и возобновлять его с прерванного места (`HTTP Range`), автоматически переподключаться при обрывах связи и аккуратно сохранять недокачанный `.part`-файл при выходе из программы.
- **Проверка места на диске и авторегистрация модели:** перед стартом загрузки проверяется свободное место на диске (с запасом 100 МБ), а после завершения программа показывает уведомление и сразу добавляет модель в открытое окно «Модели генерации».
- **Вкладка «Последние загрузки» и новые фильтры архитектур:** добавлена история загрузок с проверкой реального наличия файлов в папках Forge и фильтрами (`Все загрузки`, `Скачано`, `Скачивается / Недокачано`), а также поддержка архитектур `SDXL Lightning` и `SDXL Hyper`.
- **Подключение аккаунта Civitai с шифрованием ключа (Windows DPAPI):** в каталоге появилась кнопка входа (`🔑 Войти` / `🔑 Подключён`) для скачивания закрытых моделей — API-ключ шифруется средствами Windows DPAPI (`dpapi:...`) и не хранится в открытом виде.

#### Безопасные обновления, откат в 1 клик и диагностика баг-репортов

- **Атомарный апдейтер `Stage + Restart` и защита от полусостояния:** обновления теперь скачиваются и распаковываются в изолированный буфер `data/update_staging/` без перезаписи живых файлов работающей программы, а применяются внешним скриптом после завершения процесса (защита от блокировки файлов Windows `WinError 32` и рассинхрона модулей в памяти). Все `.py`-файлы обновляются единым пакетом с автоматическим откатом при любой ошибке.
- **Патчлог GitHub и кнопка «Возврат к предыдущей версии» в 1 клик:** окно «Обновления и целостность» теперь показывает читаемый патчлог релиза, единую кнопку «Обновить» и сохраняет полный снимок предыдущей версии перед обновлением (код, манифест, конфиг и резервную копию базы памяти `memory.db`), позволяя откатиться назад одной кнопкой.
- **Контроль версий, синхронизация манифеста и расширенные баг-репорты:** устранена рассинхронизация версий между `config.py` и `release_manifest.json` (защита от повторного предложения того же обновления), автоматизировано определение папки чекпоинтов Forge (`*/webui/models/Stable-diffusion`), а в баг-репорты добавлены статус целостности файлов, свободная VRAM, активный владелец GPU и хвост `stderr.log`.

#### Единый Fluent-стиль диалогов и полировка интерфейса

- **Единый Fluent-интерфейс и плавные скроллеры во всех окнах:** окна «Модели генерации», «Знания инженера», «Знания Эларии», «Очистка кэша и временных файлов» и «Каталог Civitai» переведены на безрамочный `FramelessDialog` с `FluentTitleBar` и адаптивной палитрой, а во всех списках и текстовых полях диалогов подключена плавная прокрутка `SmoothScrollDelegate`.
- **Выравнивание шапки главного окна и капсулы источников:** уменьшена высота верхней панели окна (`32px`) и выровнены отступы заголовка «ДИАЛОГИ» и шапки чата без «лесенки»; источники памяти и документов в сообщениях оформлены в аккуратные компактные капсулы, а у миниатюр арта убрана жёсткая рамка в пользу мягкого затухания краёв.
- **Чистый JSON-промптинг сцен в РП-чате:** устранены конфликтующие текстовые инструкции `[IMAGE_PROMPT: ...]` при генерации JSON-схемы иллюстрации сцены и добавлена защитная очистка хвостов промпта.

---

### Технический список изменений (Changelog)

- **Фоновая загрузка, докачка и аккаунт Civitai (`ui/dialogs/civitai_catalog_dialog.py`, `ui/workers/shutdown_worker.py`):**
  - Реализован менеджер `CivitaiDownloadManager` с поддержкой фоновой работы после закрытия диалога, корректной постановкой на паузу в `ShutdownWorker` с закрытием сокета (`_close_active_io`) и сохранением `*.part`.
  - Внедрены пауза/докачка по HTTP `Range` (`206 Partial Content`, `416`), авто-реконнект при сетевых сбоях (`IncompleteRead`, `ChunkedEncodingError`, `ConnectionError`, `Timeout`), расчёт ETA, отображение прогресса в кнопке скачивания и кнопка полной отмены с удалением `*.part`.
  - Добавлены проверка свободного места (`shutil.disk_usage` с резервом 100 МБ), уведомление `toast_success`, авторегистрация в открытом `ModelsManagerDialog`, вкладка «Последние загрузки» (`collect_recent_civitai_downloads`, `data/civitai_downloads.json`) с фильтрацией, фильтры архитектур `SDXL Lightning` / `SDXL Hyper` и авторизация Civitai с шифрованием ключа через Windows DPAPI (`dpapi:<base64>`).
- **Атомарное обновление, откат и контроль целостности (`services/integrity_service.py`, `scripts/apply_staged_update.py`, `ui/dialogs/updates_dialog.py`, `ui/workers/integrity_worker.py`, `scripts/build_release.py`, `config.py`, `services/bug_report_service.py`, `core/forge_locator.py`):**
  - Реализована двухфазная схема обновления `Stage + Restart` через `data/update_staging/` и внешний скрипт `scripts/apply_staged_update.py` с ожиданием завершения PID, атомарным бандлом `.py`-файлов (`expand_atomic_code_selection`) и автооткатом (`atomic_rollback=True`).
  - В `UpdatesDialog` добавлены отображение Markdown-патчлога (`release_meta["body"]`), единая кнопка «Обновить», сворачиваемый список файлов и резервное копирование в `data/update_rollback/` (включая `sqlite3.Connection.backup()` для `data/memory.db`) с кнопкой «Возврат к предыдущей версии».
  - Добавлены `CODE_APP_VERSION` в `config.py`, детект `VERSION_DESYNC` в `verify_local_integrity()`, защита от цикла обновлений в `analyze_three_way_updates()`, полная синхронизация `release_manifest.json` (`resolve_effective_app_version`), проверка `*/webui/models/Stable-diffusion` в `resolve_forge_models_directory()` и расширенный диагностический блок в `bug_report_service.py` (`build_hash` / `aggregate_hash`, `Integrity`, свободная VRAM, владелец `VRAMArbiter`, `runtime_profile`, хвост `logs/stderr.log`).
- **Единый Fluent-стиль окон, скроллеры и визуальная полировка (`ui/dialogs/`, `ui/main_window.py`, `ui/components/`, `services/roleplay_prompt_builder.py`, `services/roleplay_flow_controller.py`):**
  - Переведены на `FramelessDialog` + `FluentTitleBar` и адаптивную палитру `models_manager_dialog.py`, `engineer_skills_dialog.py`, `clean_cache_dialog.py`, `civitai_catalog_dialog.py` и `knowledge_manager_dialog.py`; подключён `SmoothScrollDelegate` в 8 диалогах и исправлена высота строк в `UpdatesDialog`.
  - В `main_window.py`, `sidebar_widget.py` и `chat_header_widget.py` высота `FluentTitleBar` снижена до `32px` с выравниванием верхних отступов (`6px`); в `chat_message_widget.py` переработаны `KnowledgeHUDWidget` (`FlowLayout`) и `KnowledgeSourceChip`; в `avatar_renderer.py` добавлено плавное альфа-затухание краёв миниатюр (`CompositionMode_DestinationIn`).
  - Из `get_cinematic_scene_directive()` и `_generate_ephemeral_rp_art_prompt()` удалены инструкции `[IMAGE_PROMPT: ...]`, конфликтовавшие с `ART_DIRECTOR_RP_SCENE_JSON_SCHEMA`, и добавлена очистка хвоста `[IMAGE_PROMPT: ...]` при разборе `scene_prompt`.

## v0.9.9.0-beta (2026-11-28)

> **Ключевое обновление:** умное адаптивное контекстное окно LLM под ваше железо с ручным ползунком и живым прогнозом VRAM, поддержка сверхлёгких 1-битных моделей Ternary-Bonsai / PrismML (`PTQ1_0`), чистый старт списка моделей генерации без захардкоженных заглушек, адаптивное автоповышение `Hires.fix` и исправление скачивания с Civitai через Cloudflare R2.

### Что изменилось

#### Адаптивное контекстное окно LLM и ручной контроль VRAM

- **Автоматический подбор безопасного контекста под любую видеокарту:** программа теперь сама рассчитывает оптимальный размер контекстного окна для каждой текстовой модели (от 4096 до 28672 токенов с шагом 512) так, чтобы модель целиком помещалась в видеопамять без вылетов и ухода слоёв в ОЗУ. Расчёт учитывает тип KV-кэша (`f16`, `q8_0`, `q8_0_q4_0`, `q4_0`), гибридные архитектуры (`Qwen 3.5`, `Gemma 4 SWA`), пиковый буфер генерации и остаточную память после выгрузки SD Forge.
- **Ручной ползунок контекста и живой прогноз в настройках сэмплирования:** в окне «Настройка текстовой модели (по умолчанию)...» и в настройках активного чата появился ползунок размера контекста, кнопка «Авто» и живой индикатор распределения слоёв (GPU / RAM) и расхода VRAM в реальном времени.
- **Плавное масштабирование истории без перезапуска сервера:** переключение между режимами (Ассистент, РП, Инженер) в рамках выделенного буфера больше не перезапускает `llama-server.exe` — история диалога автоматически подстраивается под доступный лимит окна.

#### Поддержка 1-битных моделей Ternary-Bonsai / PrismML (`PTQ1_0`)

- **Отдельный профиль движка `PrismML` в изолированной папке `bin/prismml/`:** добавлена поддержка квантования `PTQ1_0` (например, `Ternary-Bonsai-2.5-27B-PTQ1_0`) без перезаписи стандартного `llama.cpp`. При попытке запустить такую модель программа сама предложит скачать нужный бинарник в 1 клик (также доступно в настройках движка LLM).
- **Точный расчёт весов и гибридного attention в `LayerBudgeter`:** парсер GGUF теперь читает реальную таблицу тензоров и интервалы полного внимания (`full_attention_interval`), не учитывая линейные SSM/DeltaNet-слои в KV-кэше и позволяя загружать 27B `PTQ1_0`-модель в VRAM целиком.

#### Генерация изображений, Civitai и стабильность интерфейса

- **Чистый старт списка моделей генерации:** при первом запуске без настроенного профиля список моделей больше не заполняется четырьмя несуществующими моделями по умолчанию — он остаётся пустым до реального сканирования ваших чекпоинтов в SD Forge.
- **Адаптивный `Hires.fix` (до `1.50x` для SD 1.5 и `1.35x` для SDXL FP8):** при наличии свободной видеопамяти программа автоматически повышает масштаб апскейла в быстром режиме `FAST_KEEP_VRAM` и корректно считывает `Hires upscale` из метаданных Civitai.
- **Исправлено скачивание моделей из каталога Civitai:** в белый список CDN после редиректов добавлен официальный хранилищный домен `*.r2.cloudflarestorage.com`, а подписанные ссылки R2/S3 маскируются в логах и баг-репортах.
- **Устранены артефакты окна после просмотра картинок и ошибки кодировки:** окно предпросмотра изображений теперь открывается как независимое модальное окно без артефактов при сворачивании/разворачивании главного окна, главное окно центрируется при старте, а все фоновые вызовы `subprocess` переведены на безопасную кодировку `UTF-8`.

---

### Технический список изменений (Changelog)

- **Адаптивное контекстное окно и расчёт бюджета VRAM (`services/layer_budgeter.py`, `utils/config_manager.py`, `services/session_manager.py`, `services/token_budget_manager.py`, `services/context_window_builder.py`):**
  - В `LayerBudgeter` реализован автоподбор `resolve_model_adaptive_context()` (потолки `tier_cap` по числу параметров, бинарный поиск по шагу `512` до `min(28672, native_ctx, tier_cap)` с приоритетом 100% GPU-оффлоада, учёт `FORGE_RESIDENT_CUDA_MB = 550.0` и пикового резерва `_get_eval_margin_mb`), кэширование по отпечатку железа `adaptive_ctx_hw` в `data/models_cache.json` и SSOT-резолвер `get_effective_model_context()`.
  - Добавлен флаг `silent=True` в `detect_gpu_topology()` и `calculate_layer_offload()`, диагностическое логирование `[AdaptiveCtx]` и словарь `model_context_overrides` в `DEFAULT_SETTINGS`.
  - В `session_manager.py`, `token_budget_manager.py`, `context_window_builder.py`, `process_manager.py`, `vram_arbiter.py`, контроллерах и `mobile_server/services/chat_service.py` внедрён сквозной проброс физического `-c` без рестарта `llama-server` при смене режимов и пропорциональное масштабирование `history_tokens` под `active_ctx = min(mode_target_ctx, model_effective_ctx)`.
- **UI настройки контекстного окна (`ui/dialogs/model_sampling_dialog.py`, `ui/controllers/dialog_controller.py`, `ui/controllers/assistant_flow_controller.py`, `roleplay_flow_controller.py`):**
  - В `ModelSamplingDialog` добавлены слайдер и спинбокс контекстного окна (шаг `512`), кнопка «Авто» и строка живого прогноза `lbl_ctx_forecast` (слои GPU/RAM, KV МБ, VRAM).
  - Реализовано сохранение глобальных оверрайдов в `config.json -> model_context_overrides` и сессионных в `current_session["sampling_params"]["context_length"]` с очисткой кэша слота `clear_kv_slot_cache()` и перезапуском `llama-server` при изменении буфера.
- **Поддержка PrismML / `PTQ1_0` и точный парсинг GGUF (`config.py`, `services/server_config.py`, `services/llama_downloader.py`, `services/process_manager.py`, `services/layer_budgeter.py`, `ui/main_window.py`, `ui/dialogs/llm_engine_settings_dialog.py`):**
  - Добавлен каталог `CUSTOM_BIN_PRISM_DIR = LOCAL_BIN_DIR / "prismml"`, профили `SERVER_PROFILES` (`"standard"` и `"prismml"` для `PrismML-Eng/llama.cpp`) в `llama_downloader.py` и резолвер `resolve_server_profile_for_model()` в `server_config.py`.
  - В `LayerBudgeter._parse_gguf_header()` реализовано чтение таблицы `tensor_info` и детектор `detect_required_server_profile()` (`ggml_type >= 100`, в т.ч. `143` для `PTQ1_0`), а в `estimate_kv_cache_mb()` учтён `full_attention_interval` (версия схемы кэша поднята до `5`); откалиброван Pre-flight RAM Guard (`CUDA_HOST_PINNED_RAM_MB` и `SLOT_RESTORE_HEADROOM_MB`).
  - В `process_manager.py` добавлен сигнал `custom_server_required("prismml", model_name)` с автопредложением загрузки и перезапуском модели в `HardwareEngineMixin._on_custom_server_required()`, а в `LLMEngineSettingsDialog` добавлено управление профилем PrismML.
- **Адаптивный `Hires.fix` и каталог пресетов (`data/model_presets_catalog.json`, `services/art_director/vram_policy.py`, `services/model_catalog_service.py`):**
  - В `model_presets_catalog.json` для всех 7 пресетов `sd15` значение `hr_scale` повышено с `1.25` до `1.5`.
  - В `resolve_safe_hires_scale()` реализовано безопасное автоповышение масштаба `Hires.fix` при наличии запаса VRAM в режиме `FAST_KEEP_VRAM` (до `1.50x` для SD 1.5 и до `1.35x` для SDXL FP8); в `parse_civitai_meta()` добавлен разбор `Hires upscale` и автоустановка `enable_hr = True`.
- **Чистый старт моделей генерации, скачивание с Civitai R2, UI-фиксы и UTF-8 subprocess:**
  - В `services/art_director_config.py`, `services/model_router.py`, `ui/models_manager_dialog.py`, `ui/models_manager/mixins.py` и `services/context_window_builder.py` удалена автоподстановка 4 захардкоженных моделей при отсутствии `data/art_director_models.json`.
  - В `ui/dialogs/civitai_catalog_dialog.py` в белый список CDN после редиректа добавлен `*.r2.cloudflarestorage.com`, усилено безопасное логирование SSRF/ошибок без раскрытия токенов, а в `services/bug_report_service.py` добавлено маскирование R2/S3 query-параметров (`X-Amz-Signature`, `X-Amz-Credential`, `X-Amz-Security-Token`, `Signature`, `AWSAccessKeyId`).
  - В `ui/components/bubbles/image_preview_dialog.py` окно предпросмотра переведено на `parent=None` и `Qt.WindowModality.ApplicationModal` (с сохранением `_palette_source` для адаптивной палитры), а в `ui/main_window.py` добавлено центрирование по `availableGeometry()` при инициализации.
  - Во все вызовы `subprocess.run` / `subprocess.Popen` с `text=True` (`process_manager.py`, `lm_studio.py`, `forge_downloader.py`, `environment_doctor.py`, `workers.py`, `forge_patcher.py`, `forge_locator.py`, `create_shortcuts.py`) добавлены `encoding="utf-8", errors="replace"`.

## v0.9.8.9-beta (2026-11-26)

> **Ключевое обновление:** умный каталог пресетов моделей с каскадным поиском (`GitHub -> Local -> Civitai`) и автозагрузкой недостающих эмбеддингов, встроенная система проверки целостности и выборочных обновлений из программы, отправка баг-репортов в 1 клик с маскированием личных данных, мгновенное открытие «Моделей генерации» и живая синхронизация апскейлеров/сэмплеров/планировщиков с SD WebUI Forge.

### Что изменилось

#### Умный каталог моделей, автонастройка и скачивание эмбеддингов

- **Единый каталог пресетов моделей (`GitHub -> Local -> Civitai`):** при автозаполнении настроек чекпоинта программа сначала ищет готовый проверенный пресет в онлайн-каталоге GitHub и локальной базе `data/model_presets_catalog.json`, а затем обращается к Civitai API. В каталоге хранятся рабочие параметры (`sampler`, `scheduler`, `steps`, `cfg_scale`, `clip_skip`, `Hires.fix`, `ADetailer`, `trained_words`), а ручные описания пользователя бережно защищены от перезаписи.
- **Автоматическая проверка и докачка недостающих эмбеддингов (`TextualInversion`):** при применении пресета программа анализирует рекомендованные и негативные эмбеддинги, проверяет локальные папки Forge и при необходимости предлагает скачать недостающие `.pt` / `.safetensors` с Civitai после подтверждения пользователем.
- **Живая синхронизация апскейлеров, сэмплеров и планировщиков с Forge:** выпадающие списки в «Моделях генерации» больше не содержат несуществующих хардкодных моделей вроде `4x_NMKD-Superscale-SP_178000_G`, а подтягивают актуальные списки из запущенного SD Forge или локальных папок `ESRGAN`/`RealESRGAN`/`SwinIR`. Встроенные латентные апскейлеры (`Latent (bicubic antialiased)` и др.) больше не подменяются ошибочно на `R-ESRGAN 4x+`.
- **Мгновенное открытие окна «Модели генерации»:** убрана повторная перерисовка глобальной темы `qfluentwidgets` и многократное чтение обоев с диска при каждом открытии диалога.

#### Система обновлений, проверка целостности и баг-репорты в 1 клик

- **Проверка целостности файлов и выборочное обновление из интерфейса:** добавлен сервис контроля файлов (`SHA-256` + `release_manifest.json`), который в фоне при старте проверяет состояние установки (без задержки запуска и без затрагивания пользовательских конфигов, баз и персонажей), а в новом окне обновлений позволяет сравнить локальные файлы с релизом на GitHub и выборочно обновить нужные модули с сохранением `.bak`-копий.
- **Отправка баг-репортов прямо из программы:** добавлено окно «Сообщить об ошибке...» (в меню «Справка», в настройках и в консоли логов) с предпросмотром отчёта и автоматическим маскированием имён пользователей в путях Windows, токенов и ключей перед отправкой через изолированный облачный прокси в GitHub Issues.

#### Оптимизация видеопамяти (VRAM), мобильный шлюз и документация

- **Калибровка порога `VAETile` и бесшовный возврат LLM в VRAM:** принудительный тайлинг VAE в режиме `FAST_KEEP_VRAM` включается только для разрешений от `1024×1024` (стандартный `896×1152` декодируется быстрее без тайлинга), а возврат языковой модели в видеопамять после генерации арта переведён на единый потокобезопасный планировщик с автоотменой при новых задачах.
- **Прозрачное логирование мобильного сервера и актуализация спецификации:** добавлено структурированное HTTP/роут-логирование мобильного сервера в общий `logs/neonroute.log` и сквозной возврат LLM в VRAM после генерации картинок с телефона; документ `ARCHITECTURE.md` синхронизирован со всеми подсистемами.

---

### Технический список изменений (Changelog)

- **Каталог пресетов моделей и автозаполнение (`data/model_presets_catalog.json`, `services/model_catalog_service.py`, `scripts/build_model_catalog.py`, `services/civitai_service.py`, `ui/dialogs/civitai_catalog_dialog.py`):**
  - Создан версионированный каталог `data/model_presets_catalog.json` и каскадный резолвер `resolve_model_presets` (`GitHub raw -> локальный каталог -> Civitai API -> fallback`) с типобезопасным парсером `parse_civitai_meta`, разделением `sampler` / `scheduler` (`Karras` / `Exponential`), сохранением явного `clip_skip` у аниме-моделей и накопительным генератором `scripts/build_model_catalog.py`.
  - В `services/civitai_service.py` удалён хардкод `webui_forge_cu121_torch231`, добавлена поддержка отмены `cancel_check` при подсчёте `SHA-256` и возврат `status="empty_meta"` при пустых метаданных; в `services/forge_client.py` убрано скрытое переопределение `clip_skip == 1 -> 2`.
  - В `ui/models_manager/mixins.py` и `ui/models_manager_dialog.py` зафиксирован `target_row` на весь цикл автозаполнения, добавлены сохранение `hr_scale` и `trained_words`, защита ручных текстовых полей с подтверждением конфликтов и сквозной `correlation ID` (`[AutoFill:<id>]`).
- **Поиск и скачивание эмбеддингов (`services/embedding_service.py`, `core/forge_locator.py`, `services/asset_validator.py`, `ui/models_manager/workers.py`):**
  - Добавлены единые резолверы директорий `resolve_forge_embeddings_directories` / `resolve_forge_embeddings_directory` (учёт `--embeddings-dir`, `--models-dir`, `--ckpt-dir` и `webui*/webui/embeddings`).
  - Реализован `services/embedding_service.py` для извлечения кандидатов из промптов/каталога, рекурсивной локальной проверки, точного поиска `TextualInversion` на Civitai (с сохранением версий в ключе и обработкой `ambiguous`) и безопасного скачивания `.safetensors`/`.pt` через `.part` с проверкой `SHA-256`; добавлены воркеры `EmbeddingResolveWorker` и `EmbeddingDownloadWorker` с обязательным подтверждением пользователя.
- **Синхронизация апскейлеров/сэмплеров/планировщиков и ускорение «Моделей генерации» (`services/forge_client.py`, `ui/models_manager_dialog.py`, `ui/models_manager/workers.py`, `mixins.py`):**
  - В `ForgeClient` добавлены кэшируемые методы `get_samplers()` и `get_schedulers()`, а в `resolve_safe_hires_settings()` исправлена приоритетная обработка встроенных латентных апскейлеров (`Latent`, `Latent (bicubic antialiased)`).
  - `ForgeScanWorker` обновлён до передачи 5 списков (`raw_models, installed, upscalers, samplers, schedulers`), удалён хардкодный `4x_NMKD-Superscale-SP_178000_G`, добавлено оффлайн-сканирование `ESRGAN`/`RealESRGAN`/`SwinIR`/`DAT`/`ScuNET`/`LDSR` и предупреждение `InfoBar.warning` при отсутствии выбранного в профиле компонента.
  - В `ModelsManagerDialog` оптимизировано открытие: `setTheme(Theme.DARK)` вызывается только при смене темы, убран глобальный `setThemeColor()` из `update_adaptive_palette()`, добавлено кэширование адаптивной палитры по `pixmap.cacheKey()` и дефолтных обоев в `_cached_default_pixmap`.
- **Сервис целостности, выборочные обновления и релизный пайплайн (`services/integrity_service.py`, `ui/workers/integrity_worker.py`, `ui/dialogs/updates_dialog.py`, `scripts/build_release.py`, `build_release.bat`):**
  - Реализованы потоковый расчёт `SHA-256`, детерминированный `aggregate_hash`, тихая стартовая проверка `verify_local_integrity` (через `QTimer.singleShot(1200, ...)` в `ui/main_window.py` с исключением пользовательских данных), загрузка манифеста с GitHub Releases, 3-way анализ (`UPDATE_SAFE`, `CONFLICT_LOCAL`, `NO_BASE_DIFF`) и выборочное обновление из ZIP с защитой от Zip Slip и созданием `.bak`.
  - В `scripts/build_release.py` и `build_release.bat` добавлены генерация `release_manifest.json`, чтение `hotfix.md` строго в read-only режиме (`read_hotfix_section`), сборка каталога моделей перед релизом и флаг `--publish-only` для публикации релиза и ассетов на GitHub.
- **Подсистема баг-репортов и облачный прокси (`services/bug_report_service.py`, `ui/workers/bug_report_worker.py`, `ui/dialogs/bug_report_dialog.py`, `cloudflare_worker/`):**
  - Реализованы очистка персональных данных и токенов `sanitize_text()`, сбор сводки окружения, предпросмотр отчёта в `BugReportDialog(FramelessDialog)` (интеграция в меню «Справка», `SettingsDialog`, `LogConsole` и `global_exception_handler` в `main.py`) и отправка через Cloudflare Worker (`neonroute-bug-reporter`) в GitHub Issues.
- **Оптимизация VRAM, логирование мобильного шлюза, тесты и документация (`services/vram_arbiter.py`, `mobile_server/`, `ARCHITECTURE.md`, `tests/`):**
  - Зафиксирован порог `VAETile >= 1024×1024` для `FAST_KEEP_VRAM`, внедрён потокобезопасный планировщик возврата LLM (`schedule_llm_reload` / `cancel_llm_reload`) и логирование `[MobileHTTP]` / `[MobileChat]` / `[MobileArt]` в `logs/neonroute.log`.
  - Добавлены модульные тесты (`test_model_catalog_service.py`, `test_embedding_service.py`, `test_bug_report_service.py` и др.) и актуализированы разделы `3.2.4`, `5.2`, `5.4`, `5.5`, `7.1` и новый раздел `10` в `ARCHITECTURE.md`.

## v0.9.8.8-beta (2026-11-25)

> **Ключевое обновление:** полноценный рендеринг Markdown в мобильном веб-клиенте, галерея персонажей и лор мира прямо в шапке РП-чата, сквозное сохранение негативного промпта (`--neg`) при доработке изображений, устранение ошибок Forge (`KeyError: 'forge_vae_tiling'`, `TypeError` в Hires.fix) и устранение дублирования оркестрации VRAM между десктопом и мобильным сервером.

### Что изменилось

#### Мобильный веб-интерфейс (PWA) и РП-режим

- **Отображение Markdown в ответах нейросети:** внедрён XSS-безопасный парсер Markdown с поддержкой заголовков, списков, цитат, таблиц, инлайн-кода, блоков кода с кнопкой копирования в один клик и корректной отрисовкой незакрытых блоков кода прямо во время потокового стриминга.
- **Галерея персонажей и «Правила мира и лор» в шапке РП-чата:** в режиме Roleplay кнопки верхней панели теперь открывают детальную карточку персонажей (описание, характер, сценарий, приветствие, теги, автор и выбор компаньона) и справочник правил мира/лора, возвращаясь к галерее артов в режимах Ассистента и Инженера.
- **Чистый интерфейс вне РП-чата:** кнопки действий под сообщениями (`🎨 Арт сцены`, `🔄 Повтор`, `📋 Копировать`) отображаются только в режиме Roleplay и больше не загромождают обычные диалоги.
- **Корректная прокрутка и вёрстка на мобильных браузерах (включая Firefox Mobile):** добавлена гарантированная гибкая распорка снизу области чата и защита карточек от сжатия при появлении экранной клавиатуры; кэш PWA принудительно обновлён (`v6`).

#### Генерация изображений, память промптов и SD WebUI Forge

- **Сквозное сохранение негативного промпта (`--neg`) между кадрами:** при уточнении или продолжении генерации следующего изображения модель теперь автоматически получает из истории диалога не только позитивные теги, но и предыдущий негативный промпт (`--neg`), не теряя пользовательские исключения.
- **Исправление ошибок SD WebUI Forge (`KeyError` и `TypeError` в Hires.fix):** управление тайлингом VAE переведено на штатный скрипт Forge (`Never OOM Integrated`) вместо несуществующих ключей настроек, а при включённом `Hires.fix` устранено падение второго прохода на `hr_additional_modules`.
- **Исправление сбоя при завершении генерации арта в чате:** устранена ошибка `UnboundLocalError` при обработке результата генерации за счёт каскадного извлечения параметров визуального плана.
- **Единая оркестрация LLM / Forge / VRAM и ускорение тестов:** устранено дублирование логики переключения видеопамяти между десктопным приложением и мобильным сервером, добавлена потокобезопасная блокировка переключений `VRAMArbiter` и настроен параллельный запуск тестов через `pytest-xdist`.

---

### Технический список изменений (Changelog)

- **Рендеринг Markdown и интерфейс мобильного клиента (`mobile_server/static/js/markdown.js`, `ui.js`, `app.js`, `index.html`, `components.css`, `layout.css`, `sw.js`):**
  - Добавлен XSS-безопасный рендерер `markdown.js` (заголовки, списки, цитаты, таблицы, инлайн-код, блоки кода с `.md-code-copy-btn`, ссылки, форматирование и обработка незакрытых code-блоков при стриминге), интегрированный в `updateTokenChunk` и `finalizeAssistantMessage`.
  - В `createAssistantMessagePlaceholder` сохранено поле `mode`; рендер панели `.message-action-footer` ограничен условием `placeholder.mode === 'roleplay'`.
  - Логика выбора персонажа вынесена в `selectCompanion(char)`; в режиме `roleplay` кнопка `#btnWorldStatus` открывает `openCharactersGalleryModal()`, а `#btnHeaderGallery` переключается на `openWorldStatusModal()`.
  - В `layout.css` добавлена flex-распорка `.chat-viewport::after` (`calc(110px + max(12px, env(safe-area-inset-bottom, 0px)) + var(--keyboard-offset, 0px))`), в `components.css` задано `flex-shrink: 0` для `.chat-row` и `.cyberpunk-viewfinder`; версия кэша Service Worker повышена до `neonroute-shell-v6` (`?v=6`).
- **Галерея персонажей и единая оркестрация VRAM (`mobile_server/routes/characters.py`, `art.py`, `mobile_server/services/art_service.py`, `mobile_server/dependencies.py`, `services/vram_arbiter.py`, `services/process_manager.py`, `services/assistant_flow.py`):**
  - В `CharacterSummary` добавлены поля `personality` и `scenario`, снята обрезка `description` до 35 слов и `tags` до 5 элементов.
  - В `VRAMArbiter` добавлен реентрантный мьютекс `threading.RLock()` (`self._lock`) для `prepare_for_task`, `release_llm_for_diffusion`, `release_diffusion_for_llm` и `release_all`; параметризован `wait_stabilization` в `_release_forge_vram`.
  - В `process_manager.py` и `mobile_server/dependencies.py` реализовано переиспользование единого инстанса `ProcessManager` (`get_process_manager()` / `get_or_create_process_manager()`) с привязкой к `_lm_studio_client`.
  - В `assistant_flow.py`, `art_service.py` и роутах `/generate`, `/direct-command`, `/scene-background` удалены дублирующие `prepare_session_forge_kwargs` и `enqueue_forge_plan_async` с переходом на единый `enqueue_forge_generation_async` поверх `run_forge_art_generation()`.
- **Интеграция с SD WebUI Forge и контроллер генераций (`services/forge_client.py`, `ui/controllers/assistant_flow_controller.py`):**
  - Удалена передача несуществующих ключей `forge_vae_tiling` / `sd_vae_tile`; управление тайлингом переведено на `alwayson_scripts["Never OOM Integrated"]["args"] = [False, want_vae_tiling]`.
  - При `enable_hr=True` в payload `/sdapi/v1/txt2img` добавлена явная передача `"hr_additional_modules": []` с очисткой при `enable_hr=False` и в ветках ретрая (устранение `TypeError: argument of type 'NoneType' is not iterable`).
  - В `_handle_assistant_art_completed` извлечение `v_int` перенесено в начало метода с многоуровневым каскадом фоллбэков (`widget_to_update`, `task.metadata`, `result`, `plan`) и безопасным чтением `generation_params` / `parameters`.
- **Сквозная передача негативного промпта `--neg` (`services/assistant_flow.py`, `services/session_manager.py`, `ui/controllers/assistant_flow_controller.py`, `ui/builders/chat_bubble_builder.py`):**
  - В `extract_last_image_prompt()` добавлена функция `_extract_msg_negative(m)` (извлечение `user_neg` из `visual_intent` или `generation_params`) с автоматическим добавлением `--neg <tokens>` в `[IMAGE_PROMPT: ...]` при последующих шагах генерации.
  - Обеспечена запись и реконструкция флага `--neg` в `memory_content` (`assistant_flow_controller.py`), `session_manager.py` и `chat_bubble_builder.py`.
- **Параллелизация и изоляция тестового контура (`tests/conftest.py`):**
  - Подключён `pytest-xdist` (`pytest -n auto`), изолирован `_AIRGAP_TEMP_ROOT` по `PYTEST_XDIST_WORKER`, добавлены заглушки `ProcessManager.is_port_open` и `VRAMArbiter._wait_for_vram_stabilization`, а также повторное применение `_apply_airgap_paths` после каждого теста.

## v0.9.8.7-beta (2026-11-24)

> **Ключевое обновление:** 100% сохранение KV-кэша в Roleplay-чате на каждом ходе, устранение сетевого сбоя запуска SD WebUI Forge (`clip==1.0` / `tqdm` на PyPI), защита ядра Forge после обновлений (`git pull`), мягкая деградация при отсутствии ADetailer и динамический аудит установленных чекпоинтов.

### Что изменилось

#### Максимальная скорость и стабильность KV-кэша в Roleplay-чате

- **100% попадание в KV-кэш на каждом ходе в РП:** системный промпт персонажа и стартовое приветствие (`first_mes`) теперь остаются побитово неизменными на протяжении всей сессии. Динамические статьи лорбука, контекст сцены и память больше не меняют начало диалога, а аккуратно добавляются только в конец текущего хода — нейросети не приходится пересчитывать весь контекст заново.
- **Прозрачная диагностика KV-кэша (`[KV-DIAG]`):** добавлено детальное логирование слотов генерации, целостности дампов памяти после переключения с SD Forge и контрольных сумм префикса диалога.

#### Надёжный запуск SD WebUI Forge и гибкая работа с моделями

- **Устранение сетевого сбоя при старте Forge (`clip==1.0` / `tqdm`):** встроенный лаунчер больше не падает по таймауту (`ReadTimeoutError` / `exit code: 1`) при попытке разрешить зависимости через `pypi.org` на медленном или изолированном соединении. Зависимости изолированы локально с приоритетом готовых бинарных пакетов.
- **Защита ядра Forge и автовосстановление после обновлений (`git pull`):** исправлена критическая ошибка `TypeError: forge_loader() got an unexpected keyword argument 'sd_vae'`. Перед применением патчей проверяются контрольные суммы и сигнатуры файлов ядра Forge — несовместимые старые бэкапы больше не применяются вслепую, а безопасно обновляются или откатываются к чистому состоянию.
- **Мягкая деградация без ADetailer (защита от `HTTP 422`):** перед отправкой запроса на генерацию проверяется наличие расширения ADetailer и нужных моделей. Если расширение не установлено или веса отсутствуют, генерация спокойно выполняется без него вместо падения с ошибкой `422 Script 'ADetailer' not found`.
- **Динамическая проверка любых установленных чекпоинтов SD:** убрана жёсткая привязка к четырём конкретным моделям (`Realistic Vision`, `CyberRealistic`, `MeinaHentai`, `DreamShaper 8`). Программа сканирует все непустые `.safetensors` и `.ckpt` в папке моделей (с поддержкой `--ckpt-dir`, `--models-dir` и NTFS Junctions), привязывает к ним профили генерации и не засоряет лог ложными предупреждениями.
- **Актуализация архитектуры и тестов:** спецификация `ARCHITECTURE.md` синхронизирована с кодовой базой; полный прогон тестов расширен до `949 passed` (`0` регрессий).

---

### Технический список изменений (Changelog)

- **Стабилизация KV-кэша и диагностика в Roleplay (`services/roleplay_prompt_builder.py`, `services/context_window_builder.py`, `services/lm_studio.py`, `services/process_manager.py`):**
  - В `RoleplayPromptBuilder.build` добавлен параметр `include_dynamic_lore: bool = False`, исключающий `recalled_lore_block` из `messages[0]` ради побитовой статичности системного промпта.
  - В `ContextWindowBuilder.get_lm_studio_messages` динамические блоки (`<RecalledLore>`, `<SceneContext>`, `<SceneMemory>`) вынесены из `messages[0]` и инжектируются исключительно в эфемерную копию `messages[-1]`, сохраняя неизменными `messages[0]` (Якорь 1), `first_mes` (Якорь 2) и историю в `SessionManager`.
  - Внедрён диагностический контур `[KV-DIAG]`: логирование `id_slot`, `caller` и `messages_count` в `services/lm_studio.py`, контроль `saved_ngl`, `expected_ngl` и `mtime_diff` при восстановлении слота после SD Forge в `services/process_manager.py`, а также логирование MD5-хэша префикса (`messages[0]` и `messages[1]`) в `services/context_window_builder.py`.
- **Локальная изоляция зависимостей Forge (`core/forge_locator.py`, `core/forge_patcher.py`):**
  - Внедрена генерация и применение `constraints.txt` с фиксацией версий (`clip==1.0`, `tqdm>=4.64.0`, `ftfy>=6.1.1`, `regex>=2023.12.25`) и передачей флагов `--no-build-isolation` / `--prefer-binary` для исключения таймаутов на `pypi.org`.
  - В `get_clean_forge_env()` сохранена очистка `VIRTUAL_ENV`, `PYTHONPATH`, `PYTHONHOME`, прокси-переменных и установка `NO_PROXY="localhost,127.0.0.1,0.0.0.0"`.
- **Защита ядра Forge, мягкая деградация ADetailer и синхронизация профилей (`core/forge_patcher.py`, `services/scene_art_director.py`):**
  - Добавлена валидация контрольных сумм и сигнатур файлов ядра Forge (`modules/sd_models.py`, `modules/api/api.py`, `modules/api/models.py`), исключающая `TypeError: forge_loader() got an unexpected keyword argument 'sd_vae'` после обновления Forge.
  - В `services/scene_art_director.py` и генераторе JSON-нагрузки добавлен pre-flight чек доступности ADetailer и весов с пропуском `alwayson_scripts.ADetailer` при их отсутствии (защита от `HTTP 422`).
  - Профили генерации переведены на динамическую привязку к фактически установленным чекпоинтам.
- **Динамический аудит чекпоинтов SD (`services/asset_validator.py`):**
  - Убрана жёсткая привязка pre-flight аудита к списку из 4 моделей `REQUIRED_CHECKPOINTS` (константа сохранена для обратной совместимости импортов).
  - Реализовано динамическое сканирование `models/Stable-diffusion` (с поддержкой `--ckpt-dir`, `--models-dir` и `.resolve()` для симлинков / NTFS Junctions) с проверкой ненулевого размера `.safetensors` и `.ckpt` (`checkpoints_count >= 1`).
  - Добавлены ключи `checkpoints_count` и `checkpoints_files` в отчёт; предупреждение `WARNING` выводится только при `checkpoints_count == 0` или отсутствии весов ADetailer.
- **Документация и тестирование (`ARCHITECTURE.md`, `tests/unit/test_asset_validator.py`):**
  - Актуализирован `ARCHITECTURE.md` (изоляция зависимостей Forge, динамический аудит ассетов, мягкая деградация ADetailer, защита от рассинхронизации версий ядра).
  - Добавлен тест `test_asset_validator_empty_and_zero_byte_checkpoints`; общий прогон `pytest -q`: **949 passed (0 регрессий)**.

## v0.9.8.6-beta (2026-11-23)

> **Ключевое обновление:** исправление полноэкранного превью картинок и залипания курсора, неблокирующее модальное окно мобильного сервера, нормализация геометрии спинбоксов, обратимая фиксация версий библиотек SD Forge через `PIP_CONSTRAINT`, диагностика запуска/handshake (`HTTP 404`), управление флагом `--ad-no-huggingface` и мгновенное автосохранение настроек.

### Что изменилось

#### Интерфейс, превью изображений и мобильный сервер

- **Исправлено открытие превью сгенерированных картинок:** устранена ошибка развёртки окна при клике на изображение в чате, а также падение обработчика нажатия мыши в интерфейсе.
- **Стабильная работа окна просмотра и гигиена курсора:** диалог полноэкранного просмотра теперь корректно привязывается к главному окну программы и гарантированно освобождает ресурсы после закрытия. Устранено залипание курсора («палец вверх») во всём окне после закрытия превью.
- **Стабильный запуск мобильного сервера без блокировки интерфейса:** диалог мобильного сервера переведён на полноценное модальное окно с собственным заголовком, что полностью исключило намертво блокирующий оверлей поверх главного окна. Сам запуск сервера больше не подвешивает интерфейс.
- **Нормальное отображение цифр в спинбоксах:** текстовые поля числовых счётчиков больше не сжимаются до 1 пикселя из-за стилей интерфейса.

#### Стабильность SD WebUI Forge, защита зависимостей и диагностика запуска

- **Обратимая фиксация версий библиотек SD Forge (`PIP_CONSTRAINT`):** при применении патча программа фиксирует эталонные версии ключевых пакетов (`fastapi==0.104.1`, `starlette==0.27.0`, `pydantic==2.8.2`, `pydantic-core==2.20.1`, `gradio==4.40.0`, `gradio-client==1.2.0`, `anyio==3.7.1`, `typing-extensions==4.16.0`) через `neonroute_constraints.txt` и `webui-user.bat`. Это защищает окружение от поломки при ручном запуске или установке сторонних расширений, при этом откат патча полностью возвращает исходное состояние.
- **Умная проверка эталонного SD Forge:** если установлена эталонная сборка с правильными версиями библиотек, программа больше не предлагает навязчиво применить патч при каждом открытии настроек. Добавлен чекбокс, позволяющий запомнить выбор для конкретной папки.
- **Чистое окружение запуска и понятная диагностика ошибок Forge:** при старте Forge гарантированно очищаются системные прокси-переменные, выставляется `NO_PROXY` для локального хоста и подхватывается `PIP_CONSTRAINT`. Если веб-сервер Gradio поднялся, но API `/sdapi/v1/*` не успел зарегистрироваться (`HTTP 404`) или порт недоступен, в лог пишется точная диагностическая причина, а процесс штатно завершается без висящих дескрипторов.
- **Гибкий поиск папок Forge и поддержка NTFS Junctions:** валидатор ассетов избавлен от жёсткой привязки к папке `webui_forge_cu121_torch231`, поддерживает разные структуры папок Forge, аргументы лаунчера (`--ckpt-dir`, `--models-dir`) и симлинки / NTFS Junctions при переносе моделей на другие диски.
- **Переключатель для флага `--ad-no-huggingface`:** в меню настроек SD Forge появился тумблер управления запретом автоскачивания моделей ADetailer с Hugging Face. По умолчанию он выключен — при отсутствии модели лица или рук Forge спокойно докачает её сам; при включении флаг запрещает обращения в сеть, и работа идёт строго по локальным файлам.
- **Мгновенное сохранение тумблеров без кнопки «Сохранить»:** переключение «Квантомании» (FP8) и запрета скачивания с Hugging Face сохраняется сразу в момент клика. Настройки больше не теряются, если закрыть окно крестиком, кнопкой «Отмена» или клавишей `Esc`.
- **Защита от ложных срабатываний и гонки потоков:** открытие окна настроек больше не дёргает диск вхолостую благодаря блокировке сигналов при инициализации, а чтение и запись конфига защищены реентрантным мьютексом от одновременных обращений фоновых процессов и интерфейса.
- **Прозрачное логирование и актуализация документации:** в логах запуска Forge теперь чётко отражается состояние `--ad-no-huggingface` и статус «Квантомании» (`ВКЛ fp8e4` / `ВЫКЛ`); документ `ARCHITECTURE.md` обновлён под все изменения и актуальный тестовый сьют (`926 тестов`, `100% Pass Rate`).

---

### Технический список изменений (Changelog)

- **Превью изображений и гигиена курсоров (`ui/components/chat_bubble.py`):**
  - В `_open_image_preview` добавлена привязка к родительскому окну `parent=self.window()`, опциональный параметр `generation_params` с фолбэком на `self.generation_params`, а вызов `dlg.exec()` обёрнут в `try...finally` со строгим `dlg.deleteLater()` и сбросом override-курсоров через `QApplication.restoreOverrideCursor()` и `parent_win.unsetCursor()`.
  - В `_create_image_thumbnail` прямая лямбда с вызовом `ImagePreviewDialog(...).exec()` заменена на централизованный вызов `_open_image_preview` через `QTimer.singleShot(0, ...)`.
  - В `_setup_ui` лямбда-обработчик `mousePressEvent` заменён на явную функцию `_on_preview_mouse_press` с возвратом `None` при клике ЛКМ (исключает `TypeError: invalid argument to sipBadCatcherResult()` в PyQt6).
- **Диалог и запуск мобильного сервера (`ui/dialogs/mobile_server_dialog.py`, `ui/dialogs/__init__.py`, `mobile_server/api.py`):**
  - `MobileServerDialog` переведён с дочерней маски `MessageBoxBase` (`MaskDialogBase`) на `FramelessDialog` с `FluentTitleBar`, селектором IP через `ComboBox`, динамическим QR-кодом и безопасным жизненным циклом; добавлена регистрация в `ui/dialogs/_LAZY_EXPORTS`.
  - В `start_mobile_server_thread` во время ожидания порта внедрена прокачка очереди событий через `qapp.processEvents()` вместо блокирующего сна `time.sleep(0.05)`.
- **Синхронизация геометрии спинбоксов (`ui/common/spinbox_utils.py`):**
  - Реализованы функция `sync_spinbox_lineedit_geometry`, миксин `SpinBoxGeometrySyncMixin` и фильтр событий `SpinBoxGeometryEventFilter`, гарантирующие `lineEdit().width() >= 24` под QSS `qfluentwidgets`.
- **Обратимая фиксация библиотек и инспекция Forge (`services/forge_patcher.py`, `ui/dialogs/forge_settings_dialog.py`):**
  - Введён словарь `PINNED_FORGE_LIBRARIES` (8 пакетов: `fastapi==0.104.1`, `starlette==0.27.0`, `pydantic==2.8.2`, `pydantic-core==2.20.1`, `gradio==4.40.0`, `gradio-client==1.2.0`, `anyio==3.7.1`, `typing-extensions==4.16.0`).
  - В `apply_patch()` добавлены сохранение оригинального `requirements_versions.txt` в `.neonroute_backup/original/` (`create_backup()`), генерация `neonroute_constraints.txt`, обновление `requirements_versions.txt` и инъекция `set "PIP_CONSTRAINT=%~dp0neonroute_constraints.txt"` в `webui-user.bat` (`pin_libraries()`).
  - В `restore_backup()` реализован полный обратимый откат `requirements_versions.txt`, `webui-user.bat` и удаление `neonroute_constraints.txt`.
  - В `check_status()` добавлена проверка `are_libraries_pinned()` и распознавание эталонных сборок по `.dist-info` в `site-packages`; добавлено единое логирование этапов с префиксом `[ForgePatcher]`.
  - В `ForgeSettingsDialog` добавлен чекбокс игнорирования повторных уведомлений о патче для конкретной папки, внедрён тумблер `switch_ad_no_hf` с мгновенным автосохранением (`switch_fp8` и `switch_ad_no_hf` пишут напрямую через `ConfigManager.update_setting` и `parent_win.app_config`) и изоляцией сигналов через `blockSignals(True/False)` в `_sync_with_current_config`.
- **Изоляция окружения и диагностика запуска Forge (`core/forge_locator.py`, `services/process_manager.py`):**
  - В `get_clean_forge_env()` подтверждена полная очистка прокси-переменных (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `FTP_PROXY`, `AG_LS_PROXY` в обоих регистрах), установка `NO_PROXY`/`no_proxy="localhost,127.0.0.1,0.0.0.0"`, `PYTHONUNBUFFERED="1"`, очистка путей Python NeonRoute из `PATH` и передача `PIP_CONSTRAINT` при наличии `neonroute_constraints.txt`.
  - В `verify_forge_http_handshake()` добавлено диагностическое логирование `[ForgeHandshake]` при `HTTP 404 Not Found` (веб-сервер активен, но API-роутер `/sdapi/v1/*` не зарегистрирован) и недоступности порта; при истечении `startup_timeout` выполняется зондирующий опрос с записью точной причины в `neonroute.log` (`WARNING`), передачей в сигналы `forge_status_changed` / `action_completed`, штатным вызовом `self._run_forge_stop()`, закрытием `_forge_log_file` и сбросом `_forge_process` в `None`.
- **Каскадный валидатор ассетов и разрешение путей (`services/asset_validator.py`):**
  - Удалена жёсткая привязка к `webui_forge_cu121_torch231`; внедрён каскадный поиск корня Forge (`resolve_forge_root()`), рабочей директории `webui` (5 уровней фоллбэка, включая `webui*/webui`), лаунчера (`resolve_forge_launcher()`) и парсинг CLI-аргументов `--ckpt-dir` / `--models-dir` (`parse_forge_launcher_args`).
  - Добавлена нормализация путей через `.resolve()` для корректной работы с симлинками и NTFS Junctions; добавлен метод `find_adetailer_model(model_name)` и ключ `resolved_paths` в `validate_all_assets()` при сохранении обратной совместимости публичного API и ветвлении отчёта по `forge_ad_no_huggingface`.
- **Потокобезопасность конфига, флаги и логирование (`utils/config_manager.py`, `config.py`, `ui/dialogs/dependency_dialog.py`, `services/art_director/vram_policy.py`, `director.py`, `services/forge_client.py`):**
  - Класс `ConfigManager` оснащён реентрантным мьютексом `threading.RLock()` для `load_config`, `save_config` и `update_setting`; добавлены `forge_ad_no_huggingface: False`, `forge_patch_ignored_paths` и `check_dependencies_on_startup`; в `dependency_dialog.py` добавлен динамический `get_config_path()` и сохранение `cb_dont_show`.
  - Из `resolve_forge_startup_flags` удалён статический хардкод `--ad-no-huggingface`, добавлен параметр `ad_no_huggingface` с фолбэком на `ConfigManager` и фиксацией в `startup_meta`.
  - В `process_manager.py`, `forge_client.py` и `art_director/director.py` добавлено логирование состояния `ad_no_huggingface` и статуса `[Квантомания: ВКЛ (fp8e4) / ВЫКЛ]`.
- **Тестирование и документация (`tests/`, `ARCHITECTURE.md`):**
  - Добавлены и расширены модульные и смоук-тесты (`tests/unit/test_asset_validator.py`, `tests/smoke/test_forge_settings_dialog_smoke.py`, `tests/unit/test_forge_vram_policy.py`).
  - Полный прогон `pytest -q`: **926 passed в 99 модулях (100% Pass Rate)**; актуализированы разделы `3.2.4`, `4.4.1`, системный инвариант 10 и метрики тестов в `ARCHITECTURE.md`.
---

### Технический список изменений (Changelog)

- **Превью изображений и гигиена курсоров (`ui/components/chat_bubble.py`):**
  - В `_open_image_preview` добавлена привязка к родительскому окну `parent=self.window()`, опциональный параметр `generation_params` с фолбэком на `self.generation_params`, а вызов `dlg.exec()` обёрнут в `try...finally` со строгим `dlg.deleteLater()` и сбросом override-курсоров через `QApplication.restoreOverrideCursor()` и `parent_win.unsetCursor()`.
  - В `_create_image_thumbnail` прямая лямбда с вызовом `ImagePreviewDialog(...).exec()` заменена на централизованный вызов `_open_image_preview` через `QTimer.singleShot(0, ...)`.
  - В `_setup_ui` лямбда-обработчик `mousePressEvent` заменён на явную функцию `_on_preview_mouse_press` с возвратом `None` при клике ЛКМ (исключает `TypeError: invalid argument to sipBadCatcherResult()` в PyQt6).
- **Диалог и запуск мобильного сервера (`ui/dialogs/mobile_server_dialog.py`, `ui/dialogs/__init__.py`, `mobile_server/api.py`):**
  - `MobileServerDialog` переведён с дочерней маски `MessageBoxBase` (`MaskDialogBase`) на `FramelessDialog` с `FluentTitleBar`, селектором IP через `ComboBox`, динамическим QR-кодом и безопасным жизненным циклом; добавлена регистрация в `ui/dialogs/_LAZY_EXPORTS`.
  - В `start_mobile_server_thread` во время ожидания порта внедрена прокачка очереди событий через `qapp.processEvents()` вместо блокирующего сна `time.sleep(0.05)`.
- **Синхронизация геометрии спинбоксов (`ui/common/spinbox_utils.py`):**
  - Реализованы функция `sync_spinbox_lineedit_geometry`, миксин `SpinBoxGeometrySyncMixin` и фильтр событий `SpinBoxGeometryEventFilter`, гарантирующие `lineEdit().width() >= 24` под QSS `qfluentwidgets`.
- **Обратимая фиксация библиотек и инспекция Forge (`services/forge_patcher.py`, `ui/dialogs/forge_settings_dialog.py`):**
  - Введён словарь `PINNED_FORGE_LIBRARIES` (8 пакетов: `fastapi==0.104.1`, `starlette==0.27.0`, `pydantic==2.8.2`, `pydantic-core==2.20.1`, `gradio==4.40.0`, `gradio-client==1.2.0`, `anyio==3.7.1`, `typing-extensions==4.16.0`).
  - В `apply_patch()` добавлены сохранение оригинального `requirements_versions.txt` в `.neonroute_backup/original/` (`create_backup()`), генерация `neonroute_constraints.txt`, обновление `requirements_versions.txt` и инъекция `set "PIP_CONSTRAINT=%~dp0neonroute_constraints.txt"` в `webui-user.bat` (`pin_libraries()`).
  - В `restore_backup()` реализован полный обратимый откат `requirements_versions.txt`, `webui-user.bat` и удаление `neonroute_constraints.txt`.
  - В `check_status()` добавлена проверка `are_libraries_pinned()` и распознавание эталонных сборок по `.dist-info` в `site-packages`; добавлено единое логирование этапов с префиксом `[ForgePatcher]`.
  - В `ForgeSettingsDialog` добавлен чекбокс игнорирования повторных уведомлений о патче для конкретной папки, внедрён тумблер `switch_ad_no_hf` с мгновенным автосохранением (`switch_fp8` и `switch_ad_no_hf` пишут напрямую через `ConfigManager.update_setting` и `parent_win.app_config`) и изоляцией сигналов через `blockSignals(True/False)` в `_sync_with_current_config`.
- **Изоляция окружения и диагностика запуска Forge (`core/forge_locator.py`, `services/process_manager.py`):**
  - В `get_clean_forge_env()` подтверждена полная очистка прокси-переменных (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `FTP_PROXY`, `AG_LS_PROXY` в обоих регистрах), установка `NO_PROXY`/`no_proxy="localhost,127.0.0.1,0.0.0.0"`, `PYTHONUNBUFFERED="1"`, очистка путей Python NeonRoute из `PATH` и передача `PIP_CONSTRAINT` при наличии `neonroute_constraints.txt`.
  - В `verify_forge_http_handshake()` добавлено диагностическое логирование `[ForgeHandshake]` при `HTTP 404 Not Found` (веб-сервер активен, но API-роутер `/sdapi/v1/*` не зарегистрирован) и недоступности порта; при истечении `startup_timeout` выполняется зондирующий опрос с записью точной причины в `neonroute.log` (`WARNING`), передачей в сигналы `forge_status_changed` / `action_completed`, штатным вызовом `self._run_forge_stop()`, закрытием `_forge_log_file` и сбросом `_forge_process` в `None`.
- **Каскадный валидатор ассетов и разрешение путей (`services/asset_validator.py`):**
  - Удалена жёсткая привязка к `webui_forge_cu121_torch231`; внедрён каскадный поиск корня Forge (`resolve_forge_root()`), рабочей директории `webui` (5 уровней фоллбэка, включая `webui*/webui`), лаунчера (`resolve_forge_launcher()`) и парсинг CLI-аргументов `--ckpt-dir` / `--models-dir` (`parse_forge_launcher_args`).
  - Добавлена нормализация путей через `.resolve()` для корректной работы с симлинками и NTFS Junctions; добавлен метод `find_adetailer_model(model_name)` и ключ `resolved_paths` в `validate_all_assets()` при сохранении обратной совместимости публичного API и ветвлении отчёта по `forge_ad_no_huggingface`.
- **Потокобезопасность конфига, флаги и логирование (`utils/config_manager.py`, `config.py`, `ui/dialogs/dependency_dialog.py`, `services/art_director/vram_policy.py`, `director.py`, `services/forge_client.py`):**
  - Класс `ConfigManager` оснащён реентрантным мьютексом `threading.RLock()` для `load_config`, `save_config` и `update_setting`; добавлены `forge_ad_no_huggingface: False`, `forge_patch_ignored_paths` и `check_dependencies_on_startup`; в `dependency_dialog.py` добавлен динамический `get_config_path()` и сохранение `cb_dont_show`.
  - Из `resolve_forge_startup_flags` удалён статический хардкод `--ad-no-huggingface`, добавлен параметр `ad_no_huggingface` с фолбэком на `ConfigManager` и фиксацией в `startup_meta`.
  - В `process_manager.py`, `forge_client.py` и `art_director/director.py` добавлено логирование состояния `ad_no_huggingface` и статуса `[Квантомания: ВКЛ (fp8e4) / ВЫКЛ]`.
- **Тестирование и документация (`tests/`, `ARCHITECTURE.md`):**
  - Добавлены и расширены модульные и смоук-тесты (`tests/unit/test_asset_validator.py`, `tests/smoke/test_forge_settings_dialog_smoke.py`, `tests/unit/test_forge_vram_policy.py`).
  - Полный прогон `pytest -q`: **926 passed в 99 модулях (100% Pass Rate)**; актуализированы разделы `3.2.4`, `4.4.1`, системный инвариант 10 и метрики тестов в `ARCHITECTURE.md`.

## v0.9.8.5-beta (2026-11-21)

> **Ключевое обновление:** устранение вылета при скачивании SD WebUI Forge с автозащитой от несуществующих дисков, безопасное логирование рантайма `pythonw.exe` (`crash.log`) и полная ликвидация зависаний интерфейса в «Модели генерации».

### Что изменилось

#### Стабильность загрузки SD WebUI Forge и защита от несуществующих дисков

- **Устранение вылета при нажатии «Скачать и установить SD Forge»:** локализован и исправлен критический сбой в окне `ForgeSettingsDialog`. Фоновый поток `ForgeDownloadWorker` переведён на безопасную изоляцию (`parent=None`) с корректной отпиской и переподключением сигналов при повторном открытии окна.
- **Автоматическая защита от несуществующих томов диска (`[WinError 3]`):** перед стартом установки проверяется физическое наличие выбранного тома (например, отсутствующего диска `D:\`). Если том недоступен, загрузчик автоматически переключается на безопасный путь на системном диске `C:\` вместо аварийного падения программы.

#### Гигиена рантайма `pythonw.exe` и прозрачное логирование сбоев

- **Защита от падений при запуске через `run.bat` (`pythonw.exe`):** устранены ошибки `FastEmbed` (`'NoneType' object has no attribute 'write'`) и тихие вылеты в оконном режиме без консоли за счёт перенаправления `sys.stdout` в `logs/stdout.log` и `sys.stderr` в `logs/stderr.log`.
- **Дампы сбоев всех потоков (`logs/crash.log`):** настроены перехватчики `sys.excepthook`, `threading.excepthook` и `faulthandler.enable()` — при любом непредвиденном сбое в файл `logs/crash.log` гарантированно записывается полный стектрейс всех активных потоков.

#### Отзывчивый интерфейс в «Модели генерации» и безопасный жизненный цикл потоков

- **Ликвидация мёртвых зависаний при сохранении моделей:** синхронный пересчёт эмбеддингов `FastEmbed` полностью вынесен из главного GUI-потока в неблокирующий фоновый режим (`update_embeddings_async`). При закрытии окна через «Отмена» или крестик сохраняется строгая синхронизация профилей в памяти.
- **Защита от гонок в `ModelRouter`:** внедрена коалесценция запросов пересчёта векторов, исключающая взаимные блокировки (`deadlock`) при фоновом прогреве роутера; подмена векторов выполняется атомарно.
- **Разгрузка интерфейса при FP8-квантовании и единый жизненный цикл воркеров:** сетевой запрос обновления чекпоинтов Forge перенесён из UI-слота в фоновый поток `FP8ConvertWorker.run()`, все рабочие потоки менеджера моделей приведены к созданию с `parent=None`, очистке по сигналу `finished` и гарантированному сбросу курсора ожидания при закрытии диалога.
- **Сквозная диагностика отправки сообщений (`[SendFlow]`):** добавлена единая телеметрия прохождения запросов пользователя до постановки в очередь задач и защитный барьер перехвата исключений при нажатии кнопки отправки.
- **Актуализация спецификации и верификация:** в `ARCHITECTURE.md` задокументированы правила гигиены `pythonw.exe`, валидации дисков Forge, телеметрии `[SendFlow]` и жизненного цикла воркеров; полный тестовый сьют расширен до `861 passed` в `93` модулях (`100% Pass Rate`).

---

### Технический список изменений (Changelog)

- **Загрузчик Forge и диалог настроек (`services/forge_downloader.py`, `ui/dialogs/forge_settings_dialog.py`):**
  - Реализованы функции `validate_or_fallback_forge_dir()` и `get_default_forge_install_dir()` с проверкой существования `anchor` тома диска и безопасным фоллбэком на `C:\` при отсутствии целевого тома.
  - Переведён `ForgeDownloadWorker` на потокобезопасную инициализацию (`parent=None`), метод `get_active_instance()` и троттлинг сигналов `0.12 с`.
  - В `ForgeSettingsDialog` добавлена безопасная отписка и переподключение сигналов в `closeEvent`, `reject`, `accept`, исключены прямые вызовы виджетов из фонового потока.
- **Гигиена рантайма и логирование (`main.py`):**
  - Реализована функция `setup_environment_and_logging()` с проверкой `sys.stdout` / `sys.stderr` на `None` и перенаправлением в `logs/stdout.log` и `logs/stderr.log`.
  - Включены `faulthandler.enable()`, `sys.excepthook` и `threading.excepthook` с записью дампов в `logs/crash.log`.
- **Арт-директор и роутер моделей (`services/art_director/director.py`, `services/model_router.py`):**
  - В `ArtDirector.reload_models()` синхронный вызов `update_embeddings()` заменён на `self.router.load_profiles()` + `self.router.update_embeddings_async(delay=0.0)`.
  - В `ModelRouter` добавлена защита от гонок через `_embed_calc_lock`, флаги `_update_in_progress` / `_rerun_requested`, кэш дескрипторов `_last_computed_descriptors` и атомарная подмена `cached_embeddings`.
- **Менеджер моделей (`ui/models_manager_dialog.py`, `ui/models_manager/mixins.py`, `ui/models_manager/workers.py`):**
  - Метод `ModelsManagerDialog._save_all()` переведён на `update_embeddings_async(delay=0.0)`.
  - В `FP8ConversionMixin._update_fp8_button_state()` проверка состояния кнопки переведена на $O(1)$ строковые операции без вызова `subprocess.run` в GUI; `self.forge_client.refresh_checkpoints()` перенесён в `FP8ConvertWorker.run()`.
  - Воркеры `ForgeScanWorker`, `CivitaiParamsWorker`, `FP8ConvertWorker`, `RoutingTestWorker` переведены на создание с `parent=None`, очистку ссылок по сигналу `finished` и `deleteLater`; в `register_orphaned_worker()` добавлено подключение `deleteLater`, а в `_stop_all_workers()` — гарантированный сброс `WaitCursor`.
- **Диспетчеризация чата (`ui/controllers/chat_flow_controller.py`, `task_lifecycle_controller.py`, `assistant_flow_controller.py`):**
  - Добавлена сквозная телеметрия `[SendFlow]` в `_on_send_clicked`, `_route_and_enqueue` и постановке задач в `AssistantFlowControllerMixin`, а также защитный барьер `try...except` в `_on_send_clicked`.
- **Тестирование и документация (`tests/`, `ARCHITECTURE.md`):**
  - Добавлены тесты `tests/smoke/test_dialog_sync_smoke.py` (5 смоук-тестов), `tests/unit/test_logging_hygiene.py` (6 юнит-тестов) и тесты валидации томов в `tests/unit/test_forge_downloader.py`.
  - Полный прогон `pytest -q`: **861 passed в 93 модулях (100% Pass Rate)**; обновлены разделы `2.1`, `3.2.1`, `5.2` и `5.4` в `ARCHITECTURE.md`.

## v0.9.8.4-beta (2026-11-21)

> **Ключевое обновление:** встроенный автозагрузчик и установщик SD WebUI Forge (`ADR-50`), 3-слойный раздельный промптинг ADetailer через Structured JSON Output (`ADR-49`) и поддержка старых процессоров без инструкций AVX2.

### Что изменилось

#### Автоустановка SD WebUI Forge и генерации картинок «из коробки» (`ADR-50`)

- **Встроенный загрузчик SD WebUI Forge:** больше не нужно вручную искать, скачивать и распаковывать сборки Forge на GitHub. Прямо в окне настроек генерации картинок (и при первом онбординге) появилась кнопка скачивания с проверкой свободного места на диске (`12 ГБ` / `14.5 ГБ` с базовой моделью), прогресс-баром, скоростью загрузки и поддержкой докачки при обрыве связи.
- **Каскадная распаковка и безопасный лаунчер (`forge_launcher.bat`):** распаковка 7z-архива работает через встроенный в Windows `tar.exe` (без всплывающих окон консоли), установленный `7z.exe` или встроенную библиотеку `py7zr`. После распаковки автоматически создаётся `forge_launcher.bat`, корректно пробрасывающий аргументы запуска и изолирующий окружение.
- **Автоподхват стартовой модели DreamShaper 8 и детекторов ADetailer:** при установке автоматически скачиваются и регистрируются стартовый чекпоинт `dreamshaper_8.safetensors` (с активацией по умолчанию) и детекторы `face_yolov8m.pt` + `hand_yolov9c.pt` — генерация картинок и коррекция лиц/рук работают сразу после установки.
- **Корректное завершение при выходе:** если пользователь закрывает NeonRoute во время скачивания Forge, фоновый загрузчик аккуратно останавливается до выгрузки процессов.

#### Арт-директор и 3-слойный ADetailer (`ADR-49`)

- **Раздельный 3-слойный промптинг ADetailer (`Scene`, `Face`, `Hands`):** устранено взаимное загрязнение кропов лица и кистей рук общим промптом сцены. Слоты детекции и инпейнта Forge теперь получают строго изолированные наборы тегов с физическим разделением визуальной ДНК персонажа.
- **Схемы Structured JSON Output для Арт-директора:** директивы `gallery` и `cinematic` переведены на генерацию строго валидного JSON через `response_format`, возвращающего изолированные поля `scene_prompt`, `face_prompt`, `hands_prompt`, `negative_prompt`, `aspect_ratio` и `reply_ru`.
- **Поддержка пропуска слотов (`[SKIP]`):** пустые строки в `face_prompt` и `hands_prompt` распознаются как явная директива `[SKIP]` и транслируются в `ad_model="None"`, предотвращая артефактный инпейнт пейзажей или персонажей со спины.
- **Потоковое извлечение ответа (`StreamArtTagFilter`):** фраза ассистента `reply_ru` декодируется и печатается в бабле чата в реальном времени во время генерации JSON с поддержкой escape-последовательностей и полной изоляцией служебных ключей до завершения потока.
- **Анатомическая защита кистей и изоляция ДНК:** слот лица изолирует `ELARIA_VISUAL_DNA` и companion DNA, а слот рук исключает описание лица/фона и автоматически дополняет негативный промпт анатомическим стеком (`bad hands`, `mutated hands`, `extra fingers` и др.).
- **Диагностическое логирование и паспорт слотов:** добавлены теги источников `[src=json|override|fallback]` для слотов Face и Hands, статус `SKIPPED` при `[SKIP]` и маркировка `SlotN(SKIPPED)` в `slots_summary` клиента Forge.

#### Совместимость с железом и движок `llama-server`

- **Поддержка процессоров без AVX2 (режим совместимости):** добавлена автоматическая проверка поддержки инструкций AVX2 на Windows. Если процессор их не поддерживает, загрузчик исключает несовместимые сборки (`avx2`, `avx512`) и выбирает безопасные CPU-бинарники с приоритетом `noavx` → `avx` → базовый `cpu`.
- **Универсальная верификация бинарника и понятная диагностика сбоев:** пробный запуск с флагом `--list-devices` теперь выполняется для всех типов сборок, а не только для CUDA. При падении процесса с кодом `0xC000001D` (`STATUS_ILLEGAL_INSTRUCTION`) вместо сухой ошибки возвращается ясное диагностическое сообщение о несовместимости с AVX2.
- **Автоматический откат с Vulkan на совместимую CPU-сборку:** если сборка `vulkan` завершается с ошибкой `0xC000001D`, загрузчик автоматически очищает старые `.dll` в целевой папке, скачивает и распаковывает совместимую CPU-сборку без AVX2 и повторно запускает проверку работоспособности.
- **Адаптивный Flash Attention и индикация в UI:** дефолтное состояние Flash Attention в настройках движка больше не захардкожено и подтягивается из аппаратного профиля оборудования, а в карточке железа для AMD, Intel и CPU-режима при отсутствии AVX2 выводится пометка `CPU без AVX2 (режим совместимости)`.
- **Актуализация спецификации и верификация:** в `ARCHITECTURE.md` задокументированы решения `ADR-49` и `ADR-50`, добавлены разделы `3.2.1` и `6.7`; полный тестовый сьют проекта: `838 passed` в `pytest -q` (100% Pass Rate).

---

### Технический список изменений (Changelog)

- **Встроенный загрузчик и конвейер установки Forge (`services/forge_downloader.py`, `requirements.txt`):**
  - Реализованы dataclass `ForgeInstallSpec` и функция `resolve_forge_hardware_spec()` (детекция NVIDIA GPU, `VRAM >= 3800 МБ`, флаг Blackwell `CC >= 10.0` / RTX 50xx, авторезолв релиза `cu121` через GitHub API с fallback).
  - Реализована каскадная распаковка `extract_7z_archive()` (`tar.exe` → `7z.exe` → `py7zr` с флагом `CREATE_NO_WINDOW`), верификация корня `resolve_extracted_forge_root()` и генератор лаунчера `create_forge_launcher_bat()` с пробросом `%*`.
  - Реализован конвейер `install_forge_pipeline()` (проверка свободного места на диске, 4 этапа установки, best-effort `ForgePatcher.apply_patch()`, скачивание детекторов `face_yolov8m.pt` / `hand_yolov9c.pt` и авто-активация `dreamshaper_8.safetensors` в `data/art_director_models.json` с `is_default: True`).
  - Реализован фоновый воркер `ForgeDownloadWorker(QThread)` и синглтон `get_active_forge_download_worker()` с троттлингом прогресса `0.12 с` и расчётом скорости по дельте байт; добавлена зависимость `py7zr>=0.20.0`.
- **UI настроек Forge, онбординг и корректное завершение (`ui/dialogs/forge_settings_dialog.py`, `ui/dialogs/forge_onboarding_dialog.py`, `ui/controllers/hardware_engine.py`, `ui/workers/shutdown_worker.py`):**
  - В `ForgeSettingsDialog` добавлен блок автоустановки (`lbl_gpu_spec`, `chk_download_dreamshaper`, `btn_download_forge`, `btn_cancel_forge_dl`, `forge_progress_bar`, `lbl_download_status`), поддержка `auto_start_download=True`, безопасная отписка от сигналов воркера в `closeEvent`, `reject`, `accept` и переподключение к активной загрузке при повторном открытии окна.
  - В онбординге замена внешнего перехода на GitHub на запуск встроенного диалога `ForgeSettingsDialog(parent=self, auto_start_download=True)`.
  - В `ShutdownWorker` добавлена отмена активного `ForgeDownloadWorker` перед выгрузкой VRAM и завершением процессов.
- **Детекция AVX2, верификация и фоллбэк `llama-server` (`services/layer_budgeter.py`, `services/llama_downloader.py`, `ui/dialogs/llm_engine_settings_dialog.py`):**
  - В `LayerBudgeter` добавлен статический метод `has_cpu_avx2() -> bool` (`IsProcessorFeaturePresent(40)` на Windows) и ключ `"cpu_avx2"` в `detect_hardware_kv_profile()`.
  - В `select_download_urls(assets, build_type, cpu_avx2=None)` при `cpu_avx2 is False` исключаются сборки `avx2` / `avx512` и применяется приоритет `noavx` → `avx` → `cpu`.
  - В `verify_llama_server_binary(target_dir)` пробный запуск `[str(exe_path), "--list-devices"]` распространён на все типы сборок с диагностикой `0xC000001D` (`STATUS_ILLEGAL_INSTRUCTION`) и автоматическим откатом `vulkan` → `cpu` без AVX2 в `download_and_extract_llama_server(...)`.
  - В `LLMEngineSettingsDialog` дефолтный Flash Attention считывается из `self.hw_profile.get("recommended_fa", False)`, добавлена индикация `• CPU без AVX2 (режим совместимости)`.
- **3-слойный ADetailer и Structured JSON Output (`services/art_director/contracts.py`, `plan.py`, `director.py`, `services/assistant_prompt_builder.py`, `services/assistant_flow.py`):**
  - В `VisualIntent` добавлены поля `face_prompt` и `hands_prompt` с поддержкой `[SKIP]` для пустых строк и строковыми методами совместимости; в `GenerationPlan` разделены `face_slot` и `hand_slot` с трансляцией `[SKIP]` в `ad_model="None"`.
  - В `ArtDirector` реализована независимая сборка `resolved_face_prompt` (с `ELARIA_VISUAL_DNA` / companion DNA и LoRA #1) и `resolved_hands_prompt` (с анатомическим стеком в негативе) и диагностика `[src=json|override|fallback]`.
  - Объявлены схемы `ART_DIRECTOR_ASSISTANT_JSON_SCHEMA` и `ART_DIRECTOR_RP_SCENE_JSON_SCHEMA`, реализован инкрементальный потоковый парсер `reply_ru` в `StreamArtTagFilter` и 4-фазное восстановление JSON в `parse_structured_art_response`.
- **Контроллеры, Forge и мобильный шлюз (`ui/controllers/assistant_flow_controller.py`, `services/rp_cast_extractor.py`, `services/roleplay_flow_controller.py`, `services/forge_client.py`, `mobile_server/services/chat_service.py`):**
  - Обеспечена сквозная передача `response_format` в `lm_client` и `stream_chat_completion`, безопасное извлечение `session_id` в `AssistantFlowController`, поддержка Structured JSON в арт-сценах ролевого режима и маркировка `SlotN(SKIPPED)` в `ForgeClient`.
- **Тестирование и документация (`tests/unit/`, `ARCHITECTURE.md`):**
  - Добавлены юнит-тесты `tests/unit/test_forge_downloader.py` (11 тестов), тесты AVX2-фоллбэка в `tests/unit/test_llama_downloader.py` и тесты 3-слойного ADetailer в `tests/unit/test_adetailer_dialog.py`.
  - Итоговый прогон `pytest -q`: **838 passed (100% Pass Rate)**; в `ARCHITECTURE.md` добавлены блоки `ADR-49`, `ADR-50` и разделы `3.2.1`, `6.7`.

## v0.9.8.3-beta (2026-11-21)

> **Ключевое обновление:** внедрение 3-слойного раздельного промптинга ADetailer через Structured JSON Output (`ADR-49`) и поддержка процессоров без инструкций AVX2.

### Что изменилось

#### Совместимость с железом и движок `llama-server`
* **Поддержка процессоров без AVX2 (режим совместимости):** добавлена автоматическая проверка поддержки инструкций AVX2 на Windows. Если процессор их не поддерживает, загрузчик исключает несовместимые сборки (`avx2`, `avx512`) и выбирает безопасные CPU-бинарники с приоритетом `noavx` → `avx` → базовый `cpu`.
* **Универсальная верификация бинарника и понятная диагностика сбоев:** пробный запуск с флагом `--list-devices` теперь выполняется для всех типов сборок, а не только для CUDA. При падении процесса с кодом `0xC000001D` (`STATUS_ILLEGAL_INSTRUCTION`) вместо сухой ошибки возвращается ясное диагностическое сообщение о несовместимости с AVX2.
* **Автоматический откат с Vulkan на совместимую CPU-сборку:** если сборка `vulkan` завершается с ошибкой `0xC000001D`, загрузчик автоматически очищает старые `.dll` в целевой папке, скачивает и распаковывает совместимую CPU-сборку без AVX2 и повторно запускает проверку работоспособности.
* **Адаптивный Flash Attention и индикация в UI:** дефолтное состояние Flash Attention в настройках движка больше не захардкожено и подтягивается из аппаратного профиля оборудования, а в карточке железа для AMD, Intel и CPU-режима при отсутствии AVX2 выводится пометка `CPU без AVX2 (режим совместимости)`.
* **Покрытие тестами и обратная совместимость:** изменения выполнены точечно с сохранением всех существующих сигнатур; логика подбора, отлова `0xC000001D` и фоллбэка покрыта юнит-тестами (полный прогон: `824 passed` в `pytest -q`, 100% Pass Rate).

#### Арт-директор и 3-слойный ADetailer (`ADR-49`)
* **Раздельный 3-слойный промптинг ADetailer (`Scene`, `Face`, `Hands`):** устранено взаимное загрязнение кропов лица и кистей рук общим промптом сцены. Слоты детекции и инпейнта Forge теперь получают строго изолированные наборы тегов с физическим разделением визуальной ДНК персонажа.
* **Схемы Structured JSON Output для Арт-директора:** директивы `gallery` и `cinematic` переведены на генерацию строго валидного JSON через `response_format`, возвращающего изолированные поля `scene_prompt`, `face_prompt`, `hands_prompt`, `negative_prompt`, `aspect_ratio` и `reply_ru`.
* **Поддержка пропуска слотов (`[SKIP]`):** пустые строки в `face_prompt` и `hands_prompt` распознаются как явная директива `[SKIP]` и транслируются в `ad_model="None"`, предотвращая артефактный инпейнт пейзажей или персонажей со спины.
* **Потоковое извлечение ответа (`StreamArtTagFilter`):** фраза ассистента `reply_ru` декодируется и печатается в бабле чата в реальном времени во время генерации JSON с поддержкой escape-последовательностей и полной изоляцией служебных ключей до завершения потока.
* **Анатомическая защита кистей и изоляция ДНК:** слот лица изолирует `ELARIA_VISUAL_DNA` и companion DNA, а слот рук исключает описание лица/фона и автоматически дополняет негативный промпт анатомическим стеком (`bad hands`, `mutated hands`, `extra fingers` и др.).
* **Диагностическое логирование и паспорт слотов:** добавлены теги источников `[src=json|override|fallback]` для слотов Face и Hands, статус `SKIPPED` при `[SKIP]` и маркировка `SlotN(SKIPPED)` в `slots_summary` клиента Forge.
* **Актуализация спецификации:** в `ARCHITECTURE.md` задокументировано решение `ADR-49`, добавлен раздел 6.7 и обновлены метрики верификации.

---

### Технический список изменений (Changelog)

* **Детекция AVX2 в аппаратных профилях (`services/layer_budgeter.py`):**
  * Добавлен статический метод `has_cpu_avx2() -> bool` (на Windows при `os.name == "nt"` вызывает `IsProcessorFeaturePresent(40)` для `PF_AVX2_INSTRUCTIONS_AVAILABLE` с безопасным перехватом исключений и возвратом `True`, на остальных ОС возвращает `True`).
  * Ключ `"cpu_avx2": cls.has_cpu_avx2()` добавлен в `detect_hardware_kv_profile()` для всех трёх профилей (Turing+/RTX, старые NVIDIA GPU и fallback-профиль AMD/Intel/CPU).
* **Подбор CPU-сборок без AVX2, верификация и фоллбэк (`services/llama_downloader.py`):**
  * В `select_download_urls(assets, build_type, cpu_avx2=None)` добавлен опциональный параметр `cpu_avx2` с резолвингом через `LayerBudgeter.has_cpu_avx2()`; при `cpu_avx2 is False` исключаются архивы с `avx2` и `avx512` в имени и применяется приоритет `noavx` → `avx` (без `avx2`/`avx512`) → нейтральный `cpu`.
  * В `verify_llama_server_binary(target_dir)` вызов `[str(exe_path), "--list-devices"]` распространён на все типы сборок; при `returncode in (3221225501, -1073741795)` (`0xC000001D` / `STATUS_ILLEGAL_INSTRUCTION`) формируется диагностическое сообщение о несовместимости с AVX2.
  * В `download_and_extract_llama_server(...)` реализован откат при падении `vulkan`-сборки с `0xC000001D`: очистка старых `.dll` в папке назначения, скачивание и распаковка `select_download_urls(assets, "cpu", cpu_avx2=False)` и повторная верификация.
* **Настройки и UI (`ui/dialogs/llm_engine_settings_dialog.py`):**
  * В `_load_current_settings()` значение Flash Attention по умолчанию считывается из `self.hw_profile.get("recommended_fa", False)` вместо жёсткого `True`.
  * В `_init_ui()` в карточке `hw_card` при `not self.hw_profile.get("cpu_avx2", True)` к `status_text` добавляется пометка `" • CPU без AVX2 (режим совместимости)"` для AMD, Intel и CPU-режима.
* **Контракт и план генерации (`services/art_director/contracts.py`, `services/art_director/plan.py`):**
  * В `VisualIntent` добавлены опциональные поля `face_prompt` и `hands_prompt` с поддержкой `[SKIP]` для пустых строк и строковыми методами совместимости (`__str__`, `lower`, `startswith`, `__contains__`).
  * В `GenerationPlan` разделены `face_slot` и `hand_slot` в `to_forge_kwargs()`, добавлена трансляция `[SKIP]` в `ad_model="None"`, а также поля `ad_source` и `adetailer_hands_source`.
* **Изоляция слотов в ArtDirector (`services/art_director/director.py`):**
  * Независимая сборка `resolved_face_prompt` (с `ELARIA_VISUAL_DNA` / companion DNA, guidance, LoRA #1) и `resolved_hands_prompt` (override модели > `hands_prompt` > fallback `final_positive`).
  * Автоматическое дополнение `resolved_hands_neg` анатомическими токенами; добавлен метод `_format_adetailer_log_blocks` с тегами источников и статусом `SKIPPED`.
* **Схемы и директивы (`services/assistant_prompt_builder.py`):**
  * Объявлены `ART_DIRECTOR_ASSISTANT_JSON_SCHEMA` и `ART_DIRECTOR_RP_SCENE_JSON_SCHEMA`; экранированы фигурные скобки и обновлены шаблоны `GALLERY_SKILL_DIRECTIVE_*` и `CINEMATIC_SKILL_DIRECTIVE_*`.
* **Потоковый фильтр и парсинг JSON (`services/assistant_flow.py`):**
  * В `StreamArtTagFilter` добавлены `_json_mode`, `_json_reply_emitted`, `_json_reply_closed` и инкрементальный парсер `reply_ru` с декодированием escape-символов.
  * Добавлена функция `parse_structured_art_response` с 4-фазным восстановлением JSON и диагностическим логированием (`[StructuredArt] JSON parsed successfully` / `warning fallback`).
* **Контроллеры, Forge и мобильный шлюз:**
  * `ui/controllers/assistant_flow_controller.py`, `services/rp_cast_extractor.py`, `services/roleplay_flow_controller.py`, `ui/controllers/hardware_engine.py`: передача `response_format` в `lm_client`, безопасное извлечение `session_id=curr_sess_id` через `getattr(self, "current_session", None)`, поддержка Structured JSON в генерации арт-сцен ролевого режима.
  * `services/forge_client.py`: форматирование `SlotN(SKIPPED)` в `slots_summary` при `ad_model == "None"`.
  * `mobile_server/services/chat_service.py`: передача `response_format` в `stream_chat_completion` при активных арт-скиллах.
* **Тестирование и документация (`tests/unit/`, `ARCHITECTURE.md`):**
  * `tests/unit/test_llama_downloader.py`: добавлены `test_select_download_urls_cpu_no_avx2_priority`, `test_verify_llama_server_binary_illegal_instruction` и `test_download_and_extract_vulkan_fallback_to_cpu_on_illegal_instruction`.
  * `tests/unit/test_adetailer_dialog.py`: добавлены тесты 3-слойного разделения, потокового извлечения `reply_ru` (`test_stream_filter_incremental_json_reply`) и диагностического логирования (`test_adetailer_diagnostic_logging`).
  * Итоговый прогон `pytest -q`: **824 passed (100% Pass Rate)**.
  * `ARCHITECTURE.md`: добавлен блок `ADR-49`, создан раздел 6.7 «Архитектура 3-слойного раздельного промптинга ADetailer через Structured JSON Output», обновлена сводка тестового сьюта.

---

## v0.9.8.2B-beta (2026-11-19)

* Устранена ошибка развёртки фона при нажатии на сгенерированную картинку.

## v0.9.8.2A-beta (2026-11-19)

* Скорректировано поведение памяти при использовании моделей.
* Доработана логика переключения SD Forge.

## v0.9.8.2-beta (2026-11-18)

* Доработан РП-чат (ход мыслей).
* Внесена корректировка в формулу подсчёта свободной VRAM.
* Добавлена иконка при запуске приложения.

## v0.9.8.1A (2026-11-17)

* Динамический выбор параметров `mmap` (`--load-mode none` vs `--no-mmap`) для `llama-server`.
* Отказоустойчивая двухфазная загрузка и валидация библиотек CUDA runtime (`cudart64` / `cublas64`).
* Автономный пакет хотфикса `hotfix_v098/` для пользователей релиза `v0.9.8-beta`.
* Интерактивное управление версиями и автоматическое ведение `hotfix.md` при сборке релиза.
* Исправление потокового парсинга блоков кода Инженера и синхронизация `thinking_mode`.
