# Техническая спецификация архитектуры NeonRoute

> **Версия системы**: NeonRoute v1.0.1.3-beta  
> **Целевая платформа**: Windows 10/11 x64, Python 3.10+, PyQt6, QFramelessWindow, QFluentWidgets, FastAPI (Mobile Gateway), Node.js 24+ и автономный CLI `@deepseek-ai/dsh 0.3.0-rc.3` (DSH)  
> **Аппаратный профиль**: 8 ГБ VRAM (NVIDIA GeForce RTX 4060 / RTX 5050 Laptop GPU / 16 ГБ RAM)  
> **Метрики кодовой базы**: 451 файл Python (включая 169 тестовых модулей в `tests/`), ~193 000 строк кода  
> **Статус верификации**: результаты последнего полного прогона `pytest -q` и регрессий по DSH/инструментам Ассистента фиксируются в `hotfix.md` (разделы за 2026-12-19 и 2026-12-20).

---

## 0. Критические архитектурные инварианты (System Invariants & Guardrails)

Ниже перечислены фундаментальные правила проекта, обязательные для соблюдения при любой модификации и генерации кода:

1. **Mutual Exclusion VRAM (8 ГБ)**: LLM и SD Forge никогда не загружаются в VRAM одновременно. Любое переключение выполняется строго через `VRAMArbiter` с предварительной проверкой доступности Forge (Anti-Thrashing Guard).
2. **Static Prefix Anchoring**: Системный промпт `messages[0]` во всех режимах (Ассистент «Элария» и РП-чат Tavern/Chub) обязан оставаться побитово статичным (без timestamps, RAG, динамической памяти и динамического лорбука) для 100% KV-cache hit. В режиме Ассистента контекст хода (`<PassiveMemory>`, `<KnowledgeBase>`, скиллы, время) инжектируется в `<TurnContext>`, а в режиме Roleplay динамические статьи лорбука (`<RecalledLore>`), контекст сцены (`<SceneContext>`) и воспоминания (`<SceneMemory>`) инжектируются исключительно в эфемерную копию `messages[-1]`, сохраняя `messages[0]` и канонический `first_mes` (`messages[1]`) 100% неизменными.
3. **Запрет хардкода путей Forge и артефактов**: Запрещены жесткие пути к диску `C:\` (включая `C:\neyroGPD`) и статическая привязка к конкретным папкам дистрибутивов (например, `webui_forge_cu121_torch231`). Все пути к Forge, webui, чекпоинтам SD, моделям ADetailer и апскейлерам ESRGAN разрешаются динамически через каскад `core/forge_locator.py` и `config.py` с раскрытием NTFS Junctions. Имя архива Forge и файла докачки `.part` также не хардкодится: берётся из `ForgeInstallSpec.archive_filename`, вычисленного из выбранного ассета/URL.
4. **Изоляция окружения Forge и Offline Startup Guard**: Запуск Forge обязан использовать `get_clean_forge_env()` с очисткой `VIRTUAL_ENV`, `PYTHONPATH`, прокси-переменных (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `FTP_PROXY`, `AG_LS_PROXY` и их lowercase-вариантов), принудительным заданием `NO_PROXY`/`no_proxy="localhost,127.0.0.1,0.0.0.0"`, `PYTHONUNBUFFERED="1"` и удалением путей Python NeonRoute из `PATH`. Дополнительно `TORCH_HOME` и `PIP_CACHE_DIR` изолируются в `<forge_root>/system/cache/torch_cache` и `.../pip_cache` (глобальные кэши системы не наследуются). При укомплектованном локальном окружении Python Forge (проверяемом через `check_forge_environment_ready`) в запуск обязательно инжектируется `--skip-install`, гарантирующий 100% автономный офлайн-старт без зависаний `launch.py` на `pypi.org`; для Blackwell- GPU (CC `>= 10.0` / RTX 50xx) окружение считается укомплектованным только при наличии `sm_120` в `torch.cuda.get_arch_list()`.
5. **Изоляция служебных вызовов LLM**: Вторичные вызовы (экстракция каста, генерация арт-промптов) обязаны передавать `enable_thinking=False` и `id_slot=None` (не вытеснять слот 0 диалога).
6. **Раздельные слоты ADetailer**: Промпты лица (`face_slot`) и рук (`hand_slot`) изолированы в `VisualIntent` и `ArtDirector`. Неиспользуемые слоты получают маркер `[SKIP]` -> `ad_model = "None"`.
7. **Детерминизм геометрии кадра**: Явный флаг `--ar` напрямую задает разрешение холста без эвристики `has_human`. ADetailer отвязан от геометрии (`force_ad: True` во всех бакетах).
8. **Чистые миксины UI и модальная безопасность**: Контроллеры в `ui/controllers/` — чистые Python-классы без наследования от `QObject`/`QWidget`. Фоновые `QThread` создаются с `parent=None` и очищаются при закрытии. **Правило создания новых модальных окон**: все новые модальные диалоги обязаны наследоваться от `IsolatedFramelessDialog` (`ui/common/isolated_frameless_dialog.py`, база `FramelessDialog`) с собственным `FluentTitleBar` (запрет прямого наследования `FramelessDialog` с передачей `parent=MainWindow` и запрет вложенных `MaskDialogBase`/`MessageBoxBase` поверх других модальных окон). `IsolatedFramelessDialog` инициализирует Qt с `parent=None` и `Qt.WindowModality.ApplicationModal` (логический родитель доступен через `self.logical_parent()` / `self._parent_ref`, без привязки Win32 owner HWND `GWLP_HWNDPARENT`), что предотвращает рассинхрон DWM-композиции главного `FramelessMainWindow` с Mica при сворачивании/разворачивании. Открытие модалок из превью баблов выполняется асинхронно через `QTimer.singleShot(0, ...)`, а при закрытии через `reject()`/`accept()`/`finally` гарантированно сбрасываются все `overrideCursor` и вызывается `unsetCursor()`.
9. **CWD-независимость, потокобезопасный конфиг и Zero-Fsync**: Запись JSON выполняется атомарно через `atomic_write_json` (`os.replace`), динамический путь к конфигу разрешается через `get_config_path()`, операции `ConfigManager` (`load_config`, `save_config`, `update_setting`) защищены реентрантным мьютексом `threading.RLock()` от гонок `Read-Modify-Write` между UI и фоновыми потоками, а сессии пишутся в SQLite WAL (`data/memory.db`) с зеркалированием.
10. **Граница DSH-рантайма**: в десктопном режиме «Инженер» агентный цикл, системный промпт, инструменты, права и ограничения принадлежат штатному автономному CLI `@deepseek-ai/dsh` (совместимая версия `0.3.0-rc.*`, эталон `0.3.0-rc.3`). NeonRoute не дублирует agent-loop и не подменяет инструменты DSH: он владеет только моделью, сессией/сэмплированием, рабочей директорией, изолированным профилем, жизненным циклом процесса, loopback-шлюзом модели и UI-мостом событий. Все LLM-вызовы DSH обязаны проходить через `DshModelGateway` (токен-защищённый loopback SSE) и `LMStudioClient.stream_agent_completion`, сохраняя арбитраж VRAM, контекст и облачную маршрутизацию NeonRoute.
11. **Опциональный и ограниченный tool loop Ассистента**: нативный вызов инструментов включается флагом `assistant_tools_enabled` (по умолчанию `True`). При включённом флаге инструменты передаются только как OpenAI-совместимые `tools`-схемы, никогда не добавляются в статический `messages[0]`, а цикл ограничен `max_tool_steps` (по умолчанию 2 шага, затем принудительный финальный ответ без `tools`). Read-only инструменты кэшируются в рамках хода, мутирующие — нет; группы `assistant(tool_calls) + tool` сохраняются атомарно; внешние read-only инструменты обязаны иметь тайм-ауты, лимиты выдачи, SSRF/scope-валидацию и редактируемый аудит без сырых путей, запросов и секретов.

---

## 1. Обзор системы (System Overview & Tech Stack)

Система **NeonRoute** — это мультимодальный десктопный ИИ-клиент и headless-шлюз (Mobile BFF Gateway) для локального инференса нейросетевых моделей в условиях жесткого аппаратного бюджета видеопамяти (8 ГБ VRAM). Система бесшовно объединяет:

1. **Большие языковые модели (LLM)**: многомодальный контекст, три режима работы (Ассистент «Элария», Ролевой чат с поддержкой карточек Tavern/Chub, автономный агент разработки ПО «Инженер»), нативный парсинг стриминга DeepSeek-R1 `reasoning_content` и буфер цепочек мыслей до 16K токенов.
2. **Диффузионный рендеринг (Stable Diffusion WebUI Forge)**: фотореалистичный синтез сцен, портретов персонажей и окружения на базе архитектур SD 1.5, SDXL, Pony, с поддержкой LoRA, ADetailer, нативной квантизации FP8 E4M3FN, сквозного отрицания `--neg`, протокола фиксации рук Hand Anchor, ультраширокого формата 21:9 (`ultrawide`), универсального скилла `cinematic`, обратной формулы Hires.fix под VRAM без хардкодных лимитов и защиты от NaN в VAE (адаптивный выбор точности VAE: --vae-in-bf16 для RTX 30xx+ или --no-half-vae для старых GPU).
3. **Голосовой интерфейс**: синтез речи F5-TTS на CPU и голосовой ввод через Faster-Whisper.
4. **Гибридный RAG и ассоциативная память**: трехконтурный гибридный поиск (Контур 1: BM25 с сохранением term frequency; Контур 2: плотные эмбеддинги FastEmbed ONNX `paraphrase-multilingual-MiniLM-L12-v2` с L2-нормализацией и fallback на `BuiltinDenseVectorizer`; Контур 3: Weighted Normalized RRF) и долговременная память на базе SQLite WAL и оптимизированного LanceDB.
5. **Headless Mobile Gateway (`mobile_server`)**: асинхронный REST/SSE шлюз на базе FastAPI для взаимодействия с мобильными клиентами через локальную сеть или VPN (Tailscale) с единой очередью инференса.
6. **Отложенная сборка контекста (Deferred Context Assembly Runner)**: перенос ресурсоемкого поиска по базе знаний и памяти из UI-потока в рабочий поток очереди задач, снижающий латентность отправки сообщений до $< 0.2$ мс.
7. **Автономный агентный рантайм DSH («Инженер»)**: десктопный режим «Инженер» исполняется во внешнем CLI `@deepseek-ai/dsh` (Node.js, профиль `sdk`), который общается с NeonRoute по официальному JSON-RPC SDK через stdio, а LLM-запросы получает через локальный токен-защищённый OpenAI-совместимый шлюз `DshModelGateway`, прокидывающий `messages`/`tools` без трансформации в `LMStudioClient.stream_agent_completion`.
8. **Нативный tool loop Ассистента**: опциональный ограниченный цикл function calling (`set_reminder`, `inspect_pc`, `web_search`, `get_weather`, `search_in_files`, `manage_reminders`, `fetch_webpage`) с read-only кэшем на ход, контекстным бюджетом tool-схем, аудитом без утечки секретов и русскоязычными Fluent-плашками источников в бабле ответа.

### Аппаратный манифест 8 ГБ VRAM

При аппаратном лимите в 8192 МБ одновременная аллокация квантованной LLM (Qwen 7B / L3-Stheno-8B: ~4.2–5.5 ГБ VRAM) и диффузионного чекпоинта SDXL (~3.2–4.8 ГБ VRAM) неизбежно приводит к падению в Shared System RAM (падение скорости инференса в 10–20 раз) или критическому сбою `CUDA out of memory` (OOM).

В основу NeonRoute заложен **принцип взаимного исключения видеопамяти (Mutual Exclusion Principle)**:
- В каждый момент времени доступ к тяжелым вычислительным тензорам GPU имеет строго одно вычислительное ядро (LLM или Diffusion).
- Переключение контекста управляется централизованным арбитром `services.vram_arbiter.VRAMArbiter`.
- На старте Forge принудительный `--always-offload-from-vram` добавляется только при `VRAM < 6.0` ГБ, а на $\ge 6$ ГБ переключение между `FAST_KEEP_VRAM`, `SMART_SWAP` и `STAGE_OFFLOAD` выполняется динамически перед каждым кадром через `/sdapi/v1/free-vram` с контролем системной RAM (`--pin-shared-memory`, Host RAM Starvation Guard).
- Предотвращение паразитного VRAM Thrashing: выгрузка LLM категорически блокируется, если сервер Forge недоступен или не прошел двухфакторный хэндшейк.

### Технологический стек

| Слой | Технологии и компоненты |
| :--- | :--- |
| **Рантайм и Ядро** | Python 3.10+, Standard Library (`ctypes`, `subprocess`, `urllib.request`, `socket`, `configparser`, `shutil`) |
| **Графический интерфейс** | PyQt6, QFramelessWindow (Cyberpunk Glassmorphism / Acrylic), QFluentWidgets |
| **Мобильный шлюз (BFF)** | FastAPI, Uvicorn, Server-Sent Events (SSE), Pydantic v2, CORS Middleware |
| **Хранение данных** | SQLite 3 (`PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;`), LanceDB (`table.optimize()`), Zero-Fsync JSON-зеркала |
| **Сетевые контракты** | FastAPI / Uvicorn (Mobile BFF Gateway REST + Server-Sent Events), Gradio/Automatic1111 REST API, HTTP Keep-Alive |
| **Агентный рантайм «Инженера»** | Node.js 24+, `@deepseek-ai/dsh 0.3.0-rc.3` (профиль `sdk`, JSON-RPC SDK через stdio), локальный loopback-шлюз FastAPI/SSE с Bearer-токеном |
| **Инструменты Ассистента** | OpenAI-совместимый function calling, `services/tool_specs.py` + `ToolEngine`, DuckDuckGo/SearXNG, Open-Meteo, HTMLParser, SSRF/scope-guard |
| **Управление ОС и процессами** | Win32 API (`kernel32.dll`: Windows Job Objects `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000`, дескрипторы скрытых процессов `CREATE_NO_WINDOW`) |
| **Контроль качества** | Pytest, pytest-mock, pytest-cov, Headless GUI Smoke Harness, AST CodeValidator, SubstanceGuard (948 тестов) |

---

## 2. Компонентная топология (Component Architecture)

### 2.1. Разграничение ответственности (Layer Boundaries)

Архитектура системы четко разделена на независимые слои с направлением зависимостей снаружи внутрь:

```mermaid
flowchart TD
    subgraph UI ["Presentation Layer (ui/)"]
        MW["MainWindow (Frameless, 3-Column Splitter)"]
        UI_CTX["UIContext (SSOT State & Turn Lifecycle)"]
        CTRL["14 Controllers / Mixins (Clean Python Classes)"]
        PRES["Dedicated Presenters (ReminderController, HeaderStateController)"]
        COMP["UI Components & Widgets (30 модулей)"]
        DLG["Modal Dialogs (32 модуля, Lazy Loaded via PEP 562)"]
    end

    subgraph MOB ["Mobile Gateway Layer (mobile_server/)"]
        FASTAPI["FastAPI Application (api.py)"]
        ROUTERS["REST & SSE Routers (chat, art, sessions, characters, system, media)"]
        DEPS["Dependencies Injection (TaskQueue, Arbiter, Sessions)"]
    end

    subgraph APP ["Application Services (services/)"]
        PM["ProcessManager (Thread-Safe, Daemon-Isolated)"]
        VA["VRAMArbiter (GPUOwner)"]
        LB["LayerBudgeter (GGUF & Topology)"]
        TQ["TaskQueueWorker (Single Worker, Priority Queue)"]
        DEF["Deferred RAG Runners (Assistant & RP)"]
        DSH["DshAgentRuntime (JSON-RPC over stdio) + DshModelGateway (loopback SSE)"]
        AT["Assistant Tool Loop (bounded, abortable, per-turn cache)"]
        AD["ArtDirector Engine (Directives, --neg, Hand Anchor)"]
        ENG["Legacy SubagentEngineer & TDD (SandboxGuard, AST)"]
        RAG["KnowledgeManager & HybridSearch (BM25 TF + FastEmbed ONNX)"]
        MEM["MemoryDB (SQLite WAL + LanceDB table.optimize)"]
        MC["ModeCoordinator (FSM Transitions)"]
    end

    subgraph CORE ["Core Domain (core/)"]
        FL["ForgeLocator (5-Level Cascade, NTFS Junctions)"]
        W32["Win32JobManager (Kill-on-Close = 0x2000)"]
        SM["SessionManager Facade"]
    end

    subgraph EXT ["External AI Backends & OS"]
        LLAMA["llama-server.exe / LM Studio (SSE, reasoning_content)"]
        FORGE["SD WebUI Forge (Gradio REST, FP8 E4M3FN, ADetailer)"]
        DSHPROC["@deepseek-ai/dsh CLI (Node.js, SDK profile)"]
        WEB["DuckDuckGo/SearXNG, Open-Meteo, public web pages"]
        OS_KERNEL["Windows Kernel (Job Object, NTFS, NVML)"]
        SQLITE["SQLite WAL (data/memory.db)"]
    end

    MW --> UI_CTX
    MW --> CTRL
    MW --> PRES
    CTRL --> COMP
    CTRL --> DLG
    CTRL --> DEF
    CTRL --> DSH
    CTRL --> AT
    DEF --> TQ
    DSH --> DSHPROC
    AT --> WEB

    FASTAPI --> ROUTERS
    ROUTERS --> DEPS
    DEPS --> APP
    DEPS --> CORE

    APP --> CORE
    APP --> EXT

    CORE --> OS_KERNEL
    PM --> W32
    PM --> FL
    PM --> LLAMA
    PM --> FORGE
    DSH --> LLAMA
```

1. **Core Domain (`core/`)**:
   - `core/forge_locator.py`: 5-уровневый каскад обнаружения директории Forge, парсинг аргументов лаунчера (`--models-dir`, `--ckpt-dir`, `--lora-dir`), каскадное разрешение каталога чекпоинтов `resolve_forge_models_directory` (`*/webui/models/Stable-diffusion`, `webui/models/Stable-diffusion`, `models/Stable-diffusion`), разрешение NTFS-симлинков и Junctions, изоляция окружения `get_clean_forge_env`, каскадный поиск интерпретатора `find_forge_python`, неблокирующий аудит зависимостей `check_forge_environment_ready`, запись в `server_config.ini`.
   - `core/forge_locator.py`: 5-уровневый каскад обнаружения директории Forge, парсинг аргументов лаунчера (`--models-dir`, `--ckpt-dir`, `--lora-dir`), каскадное разрешение каталога чекпоинтов `resolve_forge_models_directory` (`*/webui/models/Stable-diffusion`, `webui/models/Stable-diffusion`, `models/Stable-diffusion`), разрешение NTFS-симлинков и Junctions, изоляция окружения `get_clean_forge_env` (включая изоляцию `TORCH_HOME` и `PIP_CACHE_DIR` внутрь `FORGE_ROOT_DIR/system/cache/`), каскадный поиск интерпретатора `find_forge_python`, неблокирующий аудит зависимостей `check_forge_environment_ready` (для Blackwell дополнительно проверяет поддержку `sm_120` в `torch.cuda.get_arch_list()`), запись в `server_config.ini`.
   - `core/win32_job.py`: `Win32JobManager` (Singleton) на чистом `ctypes` — привязка дочерних процессов к Windows Job Object с флагом `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE (0x2000)`.
   - `core/session_manager.py`: фасад совместимости для SessionManager.
2. **Application Services (`services/`)**:
   - `services/process_manager.py`: оркестратор жизненного цикла внешних процессов (`llama-server.exe`, LM Studio CLI, SD WebUI Forge) с двухфакторной проверкой сокетов (L4 TCP + L7 HTTP Handshake), динамическим расчётом стартовых флагов с автоинжекцией `--skip-install` для полностью укомплектованных окружений и диагностикой недостающих пакетов при сбоях (exit code 1), изоляцией daemon-потоков в тестах и гардами от удаленных QObject.
   - `services/vram_arbiter.py`: арбитраж монопольного владения GPU (`GPUOwner.NONE`, `GPUOwner.LLM`, `GPUOwner.DIFFUSION`).
   - `services/layer_budgeter.py`: топологический аудитор GPU, парсер бинарных заголовков GGUF и калькулятор слоев `-ngl` с Pre-flight RAM Guard.
   - `services/forge_client.py`: асинхронный REST-клиент SD Forge API с Watchdog, автоочисткой VRAM, глубоким копированием payload (`deepcopy`), неблокирующим выходом поллера (0.05 с) и корректной перезагрузкой чекпоинта.
   - `services/lm_studio.py`: клиент LLM инференса с поддержкой SSE-стриминга, Keep-Alive, парсинга DeepSeek-R1 `reasoning_content`, фильтрацией технического плейсхолдера `default` и перехватом HTTP 400 (Jinja/ролевые конфликты).
   - `services/art_director/`: подсистема режиссуры кадра (резолвинг стилей, LoRA, нативный флаг `--neg`, Hand Anchor Protocol, матрица флагов `--ar`, геометрия кадра, политика оффлоада).
   - `services/task_queue.py`: приоритетная однопоточная очередь инференса (`max_workers=1`, уровни `HIGH=0`, `NORMAL=10`, `LOW=20`) с поддержкой Deferred Context Assembly.
   - `services/dsh_agent_runtime.py`, `services/dsh_model_gateway.py`, `services/dsh_tool_event_normalizer.py`, `services/tool_presentation.py`: активный агентный рантайм «Инженера» на `@deepseek-ai/dsh`, loopback-шлюз модели, нормализация tool-событий и единый реестр представления DSH-инструментов в UI.
   - `services/assistant_flow.py`, `services/tool_specs.py`, `services/tool_engine.py`, `services/tool_audit.py`, `services/web_search.py`, `services/weather_service.py`, `services/webpage_fetcher.py`, `services/pc_inspector.py`: ограниченный нативный tool loop Ассистента, SSOT-реестр инструментов, диспетчеризация, read-only поиск/погода/веб и аудит без утечки секретов.
   - `services/subagent_engineer.py`, `services/engineer_tdd.py`, `services/sandbox_manager.py`: legacy-конвейер «Инженера» и изолированная песочница (в десктопе инженерный маршрут делегирован DSH, legacy сохранён для совместимости и тестов).
   - `services/knowledge_manager.py`, `services/hybrid_search.py`, `services/memory_db.py`: гибридный поиск RAG (BM25 TF + FastEmbed ONNX + RRF + непрерывность соседних чанков) и двухконтурная память с `LanceDB.table.optimize()`.
   - `services/mode_coordinator.py`: конечный автомат переключения режимов (Ассистент, Ролевой чат, Инженер).
3. **Headless Mobile Gateway (`mobile_server/`)**:
   - `mobile_server/api.py`: FastAPI приложение с управляемым `lifespan`, CORS-настройками для локальной сети и VPN (Tailscale), единой проверкой токена доступа `verify_mobile_access` и монтированием роутеров.
   - `mobile_server/config.py`: конфигурация шлюза (`HOST`, `PORT`, `AUTH_TOKEN`, `ALLOW_LOCALHOST_BYPASS`, автогенерация/обновление `mobile_auth_token` в `ConfigManager`).
   - `mobile_server/dependencies.py`: ленивое/динамическое разрешение синглтонов `TaskQueueWorker`, `SessionManager`, `VRAMArbiter`, `LMStudioClient`, `ForgeClient`, `ProcessManager` с жизненным циклом `initialize_mobile_runtime()` / `shutdown_mobile_runtime()`.
   - `mobile_server/routes/`: асинхронные эндпоинты генерации (`art.py`), чата, отмены и SSE-стриминга (`chat.py`), управления сессиями и `PATCH`-метаданных (`sessions.py`), персонажей (`characters.py`), телеметрии VRAM и управления LLM-моделью (`system.py`), статических медиа (`media.py`).
4. **Presentation Layer (`ui/`)**:
   - `ui/main_window.py`: главное окно с 3-колоночным сплиттером (`SidebarWidget` | `MainContent` | `WorkspaceInspectorWidget`), интегрированное с `UIContext`.
   - `ui/controllers/`: 14 специализированных миксинов контроллеров без прямого наследования от `QObject`, включая отложенные раннеры контекста, кинематику скролла в `ChatFlowControllerMixin` и мост событий DSH в `DshEngineerControllerMixin`.
   - Выделенные контроллеры/презентеры: `ReminderController` с явным жизненным циклом `cleanup()` и `HeaderStateController` для шапки и прогресса Forge.
   - `ui/components/`: 30 модулей графических виджетов ввода, баблов сообщений, статуса, шапки с кинематографической глубиной, сглаженных аватаров, инспектора песочницы, 16K спойлеров рассуждений `<think>`; `KnowledgeHUDWidget`/`KnowledgeSourceChip` отображают русскоязычные Fluent-плашки источников инструментов Ассистента.
   - `ui/dialogs/`: 32 модуля модальных диалогов с ленивой загрузкой через PEP 562 (включая `DshUserQuestionDialog`, `MobileServerDialog`, `DependencyDialog`, `ModelSamplingDialog`, `ForgeSettingsDialog`).
5. **Configuration & Utilities (`config.py`, `utils/`)**:
   - `config.py`: единый источник правды (SSOT) путей, лимитов памяти, профилей режимов, динамический метод `get_forge_models_dir()`, независимость от рабочего каталога (CWD-independence).
   - `utils/`: `concurrency.py` (адаптивные лимиты потоков и неблокирующий расчёт задержки стартового прогрева), `system_monitor.py` (NVML/psutil), `health_checker.py` (сокетный опрос без блокировок), `file_utils.py` (атомарная запись `atomic_write_json`), `config_manager.py`.
6. **System Entry Point & Logging Hygiene (`main.py`)**:
   - `pythonw.exe` Guard: автоматическое перенаправление `sys.stdout` в `logs/stdout.log` и `sys.stderr` в `logs/stderr.log` при запуске приложения без консоли (`pythonw.exe`), предотвращающее аварийные падения библиотек инференса (`'NoneType' object has no attribute 'write'`).
   - Изоляция сбоев и аварийный дамп: регистрация обработчиков `sys.excepthook`, `threading.excepthook` и активация `faulthandler.enable(file=crash_file)` для гарантированной фиксации трассировок всех потоков в `logs/crash.log` при непредвиденных исключениях и сбоях уровня C-рантайма.
   - Детерминированное завершение работы: управляемая остановка сторожевого потока `ShutdownWorker` (`threading.Event`), ожидание `ShutdownWorker.wait(2000)` в `MainWindow._on_shutdown_finished()` и явное освобождение `app._main_window`/`splash` + `gc.collect()` после `app.exec()` до разрушения C++-экземпляра `QApplication` (защита от `0xC0000005` при выходе).

---

### 2.2. Топология файлов репозитория

```text
NeonRoute/
├── build_release.bat                    # Однокликовый батник сборщика стерильного релизного архива и Setup.exe
├── install.bat                          # Установщик окружения для dev/ZIP-сборки (поиск Python/venv, делегирует в setup_environment.py)
├── installer/                           # Сценарий классического Windows-инсталлятора (Inno Setup 6)
│   └── NeonRoute.iss                    # Сборка лёгкого Setup.exe (~24 МБ) поверх runtime/python/ со скрытой установкой шагов, ETA и откатом
├── README.md                            # Документация пользователя, быстрый старт, режимы LLM/Forge и CLI
├── config.py                            # Единый источник правды (SSOT): пути, лимиты VRAM, get_forge_models_dir()
├── main.py                              # Точка входа: QApplication, setup_environment_and_logging, exception handler
├── bin/dsh/                             # Автономный CLI @deepseek-ai/dsh (node_modules, lib/bin.js); ставится download_dsh.py
├── run_mobile_server.py                 # Точка входа Headless Mobile Gateway Server (FastAPI на порту 8000)
├── server_config.ini                    # Пользовательская конфигурация путей [PATHS] (forge_root_dir, forge_path)
│
├── cloudflare_worker/                   # Изолированный HTTP-прокси (Cloudflare Worker -> GitHub Issues)
│   ├── src/index.js                     # Валидация JSON (title<=200, body<=16000), CORS, прокси в GitHub API через env.GITHUB_TOKEN
│   ├── wrangler.toml                    # Конфигурация воркера и целевого репозитория (GITHUB_OWNER, GITHUB_REPO)
│   └── README.md                        # Инструкция деплоя (wrangler secret put GITHUB_TOKEN, wrangler deploy)
│
├── core/                                # Ядро и системные привязки Windows
│   ├── __init__.py                      # Инициализация пакета core
│   ├── forge_locator.py                 # 5-уровневый каскад поиска Forge, парсер аргументов, изоляция env, find_forge_python, check_forge_environment_ready
│   ├── session_manager.py               # Фасад совместимости SessionManager
│   └── win32_job.py                     # Win32JobManager: привязка к Job Object (KILL_ON_JOB_CLOSE = 0x2000)
│
├── mobile_server/                       # Headless Mobile Gateway Server (FastAPI / BFF)
│   ├── __init__.py                      # Инициализация пакета mobile_server
│   ├── api.py                           # FastAPI приложение, lifespan, CORS, verify_mobile_access, эндпоинты
│   ├── config.py                        # Настройки мобильного шлюза (HOST=0.0.0.0, PORT=8000, AUTH_TOKEN, bypass)
│   ├── dependencies.py                  # Динамические DI-провайдеры и runtime lifecycle (initialize/shutdown)
│   ├── schemas.py                       # Pydantic-схемы валидации запросов, ответов и SSE-событий
│   ├── services/                        # Сервисные адаптеры мобильного шлюза
│   │   ├── art_service.py               # Генерация арта, трекинг async-задач, session_guard при сохранении в сессию
│   │   └── chat_service.py              # Стриминг чата, восстановление in_flight запросов, прикрепление арта и RPG-парсинг
│   └── routes/                          # Асинхронные REST и SSE эндпоинты
│       ├── __init__.py                  # Экспорт роутеров
│       ├── art.py                       # REST API генерации арта (sync/async), статуса задач, фона сцены и выбора SD-модели
│       ├── characters.py                # REST API карточек персонажей и аватаров
│       ├── chat.py                      # REST/SSE эндпоинты чата, стриминг токенов, POST /api/chat/abort, SSOT-флаги арта (--self)
│       ├── media.py                     # Эндпоинты отдачи сгенерированных артов и медиа
│       ├── sessions.py                  # Управление сессиями (листинг, создание, PATCH, удаление, экспорт, SSE /events)
│       └── system.py                    # Телеметрия VRAM, статус процессов, выбор активной LLM-модели, healthcheck
│
├── services/                            # Сервисный слой и бизнес-логика (Business Logic Layer)
│   ├── __init__.py                      # Инициализация пакета services
│   ├── art_director_config.py           # Загрузка/сохранение data/art_director_models.json
│   ├── asset_validator.py               # Динамический каскадный аудит Forge, чекпоинтов SD, LoRA, ADetailer и ESRGAN
│   ├── assistant_flow.py                # Пошаговый пайплайн Ассистента, run_assistant_tool_loop, per-turn кэш и trace инструментов
│   ├── assistant_prompt_builder.py      # Сборщик промпта Эларии, resolve_gallery_target_profile, директивы SD 1.5/SDXL (thigh-up, HAND ANCHOR, --self, --neg)
│   ├── bug_report_service.py            # Изолированный сервис баг-репортов: санитизация путей/секретов, сбор окружения, сборка и отправка отчёта
│   ├── card_translator.py               # Пошаговый переводчик карточек с CJK Quality Gate
│   ├── chub_client.py                   # REST API клиент каталога Chub.ai (поиск, очистка промо-мусора)
│   ├── civitai_service.py               # Запрос параметров модели по SHA-256 / имени с Civitai API и отменяемым хешированием (через каскадный резолвер)
│   ├── code_engine.py                   # ASTSkeletonizer, ExecutionSandbox, AutoImporter (Zero-Token Healing)
│   ├── code_validator.py                # AST-валидатор синтаксиса, Scope Guard, квалифицированный Stub Guard (Class.method), BlockingFreeze, MissingDisplayFlip
│   ├── context_window_builder.py        # Сборщик контекста LLM, «Три якоря», Sliding CoT, проброс selected_forge_checkpoint
│   ├── direct_command_parser.py         # Парсер CLI-параметров прямого рендера (!арт / !art)
│   ├── document_parser.py               # Универсальный CPU-парсер документов (.pdf, .docx, .xlsx, .pptx, etc.) и format_markdown_table
│   ├── dsh_agent_runtime.py             # DshAgentRuntime: автономный CLI @deepseek-ai/dsh, SDK-профиль, JSON-RPC over stdio, агрегация телеметрии хода
│   ├── dsh_model_gateway.py             # Loopback OpenAI-совместимый шлюз DSH -> LMStudioClient.stream_agent_completion (Bearer, SSE)
│   ├── dsh_tool_event_normalizer.py     # Нормализация tool/call и tool/result DSH в NormalizedToolEvent для UI и телеметрии
│   ├── engineer_context.py              # [Legacy/общий] Сбор файлового контекста и нормализация форматов для SubagentEngineer; detect_document_intent используется в маршрутизации Ассистента
│   ├── engineer_diagnostics.py          # [Legacy] Очистка стектрейсов, extract_error_fingerprint и рецепты Tkinter/Pygame для TDD-конвейера
│   ├── engineer_parser.py               # [Legacy] Парсер инструментов и Markdown SubagentEngineer (python:file, **file.py**, lookahead write_file)
│   ├── engineer_planner.py              # [Legacy] Фаза «Архитектор» SubagentEngineer: AST-локализация и interface_spec
│   ├── engineer_prompts.py              # [Legacy/общий] Мета-промпты Архитектора, Инженера и RCA; get_engineer_system_prompt востребован legacy-совместимостью и мобильным контекстом
│   ├── engineer_review.py               # [Legacy] Ветка статического аудита, Git Diff и чекпоинтов SubagentEngineer
│   ├── engineer_stream.py               # [Legacy] Потоковый парсинг токенов LLM (CodeStreamExtractor) для SubagentEngineer
│   ├── engineer_tdd.py                  # [Legacy] Code-First TDD пайплайн SubagentEngineer (не используется DSH-рантаймом)
│   ├── entity_mapper.py                 # Детерминированный конвертер кириллических сущностей в теги SD 1.5
│   ├── environment_doctor.py            # Аудит окружения и фоновая установка пакетов через PipInstallWorker (--default-timeout 60 --retries 3)
│   ├── file_generator.py                # Генератор стилизованных документов Excel (.xlsx) и Word (.docx)
│   ├── forge_client.py                  # REST-клиент SD Forge API (динамический VRAM-план, VAE Tiling/Never OOM, адаптивный wait, дедупликация set_model)
│   ├── forge_downloader.py              # Автоустановка Forge/DreamShaper/ADetailer, генератор forge_launcher.bat (FALLBACK_ARGS с --skip-install)
│   ├── forge_models.py                  # Реестр паспортов моделей SD (MODEL_REGISTRY, Capabilities)
│   ├── forge_patcher.py                 # Аудит пакетов Forge (.dist-info), фиксация constraints, лог [ForgePatcher], игнорирование путей
│   ├── git_sandbox.py                   # GitSandboxManager: локальный Git репозиторий песочницы
│   ├── hybrid_search.py                 # Гибридный поиск: BM25 (TF + stopwords) + FastEmbed ONNX + Weighted Normalized RRF (v3)
│   ├── integrity_service.py             # SSOT периметра целостности, SHA-256/aggregate_hash, Stage+Restart обновления, откат в 1 клик
│   ├── knowledge_manager.py             # Менеджер базы знаний: рекурсивный обход, [RAG-Trace], Context Stitching, приоритет web_cache (0.85), registry.json
│   ├── knowledge_watcher.py             # QFileSystemWatcher сателлит (рекурсивное отслеживание подкаталогов) с дебаунсом 2.0 с
│   ├── layer_budgeter.py                # Топологический аудитор GPU, парсер GGUF и калькулятор слоев NGL (thread-safe кэш)
│   ├── llm_catalog_service.py           # Каскадный резолвер сэмплинга LLM (HF BFS, fallback-профили, Quant Guard, санитайзер)
│   ├── lm_studio.py                     # Клиент LLM (Keep-Alive, SSE, reasoning_content, default filter, HTTP 400 guard)
│   ├── macro_engine.py                  # Парсер макросов {{user}}, {{char}}, {{random: ...}}, {{roll: XdY+Z}}
│   ├── markdown_chunker.py              # Структурный нарезчик Markdown с strip_frontmatter() и защитой целостности кодовых блоков
│   ├── web_research_cache.py            # Фоновый пайплайн дистилляции web_search/fetch_webpage в knowledge_base/web_cache/ с очередью data/web_research_queue/
│   ├── memory_consolidator.py           # Фоновый консолидатор портрета пользователя в простое (MemoryConsolidator)
│   ├── memory_db.py                     # Хранилище памяти: SQLite WAL (версионирование слотов + user_dossier) + LanceDB + BM25 RRF; manage_reminders/delete_reminder и Smart Forget guard
│   ├── memory_extractor.py              # Асинхронный экстрактор фактов (id_slot=None, stream=True) и CPU-трекер стиля речи
│   ├── minor_safety.py                  # Детектор несовершеннолетних персонажей и фильтр безопасности
│   ├── mode_coordinator.py              # Конечный автомат режимов (Teardown -> Switch -> Boot -> Mount)
│   ├── model_catalog_service.py         # Каскадный резолвер параметров (GitHub -> data/model_presets_catalog.json -> Civitai -> Fallback), единый парсер meta, нормализация и [AutoFill:<id>] трассировка
│   ├── model_router.py                  # Гибридный роутер моделей Арт-директора (триггеры + FastEmbed, reset_instance, изоляция таймера)
│   ├── patch_engine.py                  # Хирургический PatchApplier и SelfHealingEngine
│   ├── pc_inspector.py                  # Read-only inspect_pc и search_in_files в фиксированных scope-алиасах (workspace/docs/downloads/desktop)
│   ├── process_manager.py               # Оркестратор процессов: llama-server, Forge (resolve_forge_startup_flags), L4+L7, thread isolation
│   ├── regex_filter.py                  # Очистка тегов <think>, спецтокенов, нормализация тире
│   ├── roleplay_flow_controller.py      # Контроллер диалогового цикла RP: run_roleplay_inference_deferred, SSOT-парсинг флагов арта
│   ├── roleplay_prompt_builder.py       # Сборщик промптов RP: Depth-0 якоря, 11 архетипов, --neg в футере
│   ├── roleplay_state_manager.py        # Парсер блоков <stats>/[STATUS] (локация, инвентарь, квесты)
│   ├── rp_cast_extractor.py             # Асинхронный летописец сцены: NPC, локации, мутации, scene_type
│   ├── rp_cast_manager.py               # Менеджер состояния кампании (history/cast_<id>.json): сопартийцы
│   ├── rp_constants.py                  # Словарь ключевых слов триггеров анализа сцены (SCAN_KEYWORDS)
│   ├── rp_scene_updater.py              # Транзакционное применение изменений сцены к cast_data
│   ├── rpg_parser.py                    # SSOT-парсер РП-тегов (RPGContentParser, RPGBundle) для десктопа и mobile_server
│   ├── sandbox_guard.py                 # Периметр безопасности рантайма: sys.addaudithook, блокировка сети
│   ├── sandbox_manager.py               # Менеджер песочницы: изоляция проектов, Assistant scope-корни, Headless GUI Smoke Harness
│   ├── sandbox_runner.py                # Изолированный раннер пользовательских скриптов
│   ├── search_tokenizer.py              # Токенизатор для BM25 со стеммингом Портера RU/EN
│   ├── server_config.py                 # 3-уровневый каскад ServerConfigResolver (llama-server, CUDA, GGUF)
│   ├── session_manager.py               # Управление сессиями диалогов (SQLite WAL + Zero-fsync JSON mirror)
│   ├── skill_router.py                  # Роутер микро-скиллов Ассистента (7 базовых + custom)
│   ├── stt_service.py                   # Сервис голосового ввода (Faster-Whisper stub)
│   ├── subagent_engineer.py             # [Legacy] Субагент «Инженер» до перехода на DSH: двухфазный цикл, TDD, SubstanceGuard; не вызывается десктопным UI
│   ├── task_queue.py                    # Однопоточная приоритетная очередь задач (TaskQueueWorker)
│   ├── tavern_models.py                 # Модели CharacterCard и LoreEntry: 11 архетипов, пол, POV
│   ├── tavern_parser.py                 # Парсер карточек Tavern V1/V2/CCv3 и Chub (JSON/PNG/WebP)
│   ├── thought_stream_parser.py         # Потоковый FSM тегов <think> с 16K буфером и reasoning_content
│   ├── token_budget_manager.py          # Оценка токенов BPE, светофор карточек и 2-контурный бюджет
│   ├── tool_audit.py                    # Централизованный redacted-аудит вызовов инструментов (хэши параметров/результата, safe error code)
│   ├── tool_engine.py                   # Диспетчер инструментов: песочница (write_file, patch_file, run_pytest) и Assistant-инструменты (inspect_pc, web_search, get_weather, search_in_files, manage_reminders, fetch_webpage, set_reminder)
│   ├── tool_parser.py                   # Парсер тегов <TOOL:...> с поддержкой SEARCH/REPLACE
│   ├── tool_presentation.py             # SSOT представления DSH-инструментов: русские заголовки, icon_key, статусы, ToolStepView, legacy v1->v2
│   ├── tool_specs.py                    # SSOT-реестр TOOL_SPECS, права по режимам, OpenAI-схемы и безопасные JSON-парсеры аргументов Assistant
│   ├── tts_service.py                   # Клиент синтеза речи F5-TTS на CPU с резервным WAV-генератором
│   ├── user_profile_manager.py          # Менеджер профилей пользователя и кэша приветствий карточек
│   ├── vision_utils.py                  # LANCZOS-сжатие изображений в base64 для Vision-моделей
│   ├── weather_service.py               # Read-only погода и прогноз 1-3 дня через Open-Meteo (без API-ключей, safe error codes)
│   ├── secret_vault.py                  # BYOK-хранилище NeonRoute: DPAPI-шифрованный файл секретов вне git (data/secrets/), маскирование
│   ├── web_search.py                    # Read-only веб-поиск: DDG -> Tavily BYOK fallback, режимы auto/ddg_only/tavily_only, кэш, пост-фильтрация
│   ├── webpage_fetcher.py               # Read-only загрузка public http/https HTML/plain -> текст с SSRF- и redirect-guard
│   ├── vram_arbiter.py                  # Централизованный арбитр видеопамяти (GPUOwner, идемпотентные выгрузки)
│   ├── workspace_launcher.py            # Интерактивный запуск скриптов в отдельном окне cmd.exe /k
│   │
│   └── art_director/                    # Подсистема режиссуры изображений «Арт-директор»
│       ├── __init__.py                  # Фасад подсистемы art_director
│       ├── contracts.py                 # Контракты данных: TargetSubject, VisualIntent, SceneAnalysisContract
│       ├── director.py                  # ArtDirector: _resolve_adetailer_pipeline, _resolve_hires_policy_for_plan, [RESOLUTION] log
│       ├── geometry.py                  # Разрешения SD 1.5 и SDXL по 7 архетипам кадра (включая ultrawide 21:9)
│       ├── legacy_helpers.py            # Вспомогательные функции обратной совместимости
│       ├── lora_manager.py              # Чтение заголовков .safetensors на CPU (0 MB VRAM)
│       ├── plan.py                      # Модель GenerationPlan и сериализатор to_forge_kwargs() с прозрачным пробросом ADetailer
│       ├── prompting.py                 # ELARIA_VISUAL_DNA, parse_image_prompt_flags, detect_elaria_self_portrait_intent, негатив
│       └── vram_policy.py               # Калиброванная политика VRAM/RAM (FAST_KEEP_VRAM/SMART_SWAP/STAGE_OFFLOAD, обратная формула Hires.fix, resolve_safe_hires_scale, resolve_hires_second_pass_steps)
│
├── ui/                                  # Слой графического интерфейса (Presentation Layer)
│   ├── __init__.py                      # Инициализация пакета ui
│   ├── main_window.py                   # Главное окно MainWindow (3-колоночный сплиттер, UIContext)
│   ├── models_manager_dialog.py         # Модульный пульт управления моделями Forge, Civitai AutoFill, FP8
│   ├── log_console.py                   # Live-консоль логов (QtLogHandler, кольцевой буфер на 2000 записей)
│   ├── styles.py                        # Глобальная таблица стилей NEON_THEME_QSS
│   │
│   ├── common/                          # Общие утилиты и контекст UI
│   │   ├── __init__.py                  # Инициализация пакета common
│   │   ├── elided_label.py              # Elided* подписи с elision для Fluent-карточек и спойлеров DSH
│   │   ├── icon_utils.py                # Утилиты векторных иконок Fluent
│   │   ├── isolated_frameless_dialog.py # IsolatedFramelessDialog: базовый модальный диалог без Win32 owner-связи (parent=None + ApplicationModal)
│   │   ├── spinbox_utils.py             # Синхронизация геометрии QLineEdit (sync_spinbox_lineedit_geometry)
│   │   ├── toast_helper.py              # Централизованный хелпер показа плашек InfoBar (show_toast, TOP_RIGHT)
│   │   ├── tool_icons.py                # Безопасное преобразование icon_key DSH-инструмента в FluentIcon (fallback DEVELOPER_TOOLS)
│   │   └── ui_context.py                # UIContext: Single Source of Truth состояния интерфейса
│   │
│   ├── builders/                        # Строители интерфейсных элементов
│   │   ├── __init__.py                  # Инициализация пакета builders
│   │   ├── chat_bubble_builder.py       # Построитель баблов чата
│   │   └── menu_builder.py              # MenuBuilder, ClickOnlyMenuBar
│   │
│   ├── controllers/                     # 14 чистых Python-миксинов и контроллеров MainWindow
│   │   ├── __init__.py                  # Инициализация пакета controllers
│   │   ├── assistant_flow_controller.py # run_assistant_inference_deferred, tool trace/HUD-плашки, проброс selected_forge_checkpoint, арт-проход (--self)
│   │   ├── avatar_controller.py         # Синхронизация аватаров, меню скиллов, вызов диалогов
│   │   ├── chat_flow_controller.py      # Диспетчеризация ввода, кинематика скролла, стрим 28 FPS
│   │   ├── dialog_controller.py         # Управление модальными окнами настроек, базы знаний, экспорта
│   │   ├── dsh_engineer_controller.py   # UI-мост DSH: dispatch-поток, событие-контроллер, approval/user-question, шаги, deliverables, история и отмена
│   │   ├── engineer_controller.py       # Режим «Инженер»: активация, выбор модели режима, legacy-алиасы (dispatch перенаправлен в DSH), инспектор
│   │   ├── hardware_engine.py           # Управление процессами LLM/Forge, автотюн KV, guard VRAM thrashing
│   │   ├── header_controller.py         # HeaderStateController: реактивный контроллер шапки чата и Forge
│   │   ├── reminder_controller.py       # ReminderController: пуллинг напоминаний, cleanup() жизненного цикла
│   │   ├── roleplay_controller.py       # Фон сцены, сводка кампании, локализация карточек
│   │   ├── search_controller.py         # Поиск, подсветка и навигация по тексту диалога
│   │   ├── session_controller.py        # Полный жизненный цикл сессий, сэмплинга, приветствий и истории
│   │   ├── task_lifecycle_controller.py # Маршрутизация задач в очередь, перехват команд памяти
│   │   └── window_state_controller.py   # Кэширование фона главного окна и полный экран (F11)
│   │
│   ├── dialogs/                         # 32 модуля модальных диалогов (Lazy Loaded via PEP 562)
│   │   ├── __init__.py                  # Реэкспорт диалогов через PEP 562
│   │   ├── about_dialog.py              # Окно «О программе», лицензии, системная информация
│   │   ├── anchor_viewer_dialog.py      # Инспектор активных системных якорей и промптов
│   │   ├── avatar_crop_dialog.py        # Интерактивный кроппер аватаров персонажей и профиля
│   │   ├── avatar_lightbox_dialog.py    # Полноэкранный просмотрщик аватаров высокого разрешения
│   │   ├── background_dialog.py         # Настройка статических и динамических фонов сцены
│   │   ├── bug_report_dialog.py         # Предпросмотр, редактирование и явная отправка отчёта об ошибке (FramelessDialog)
│   │   ├── campaign_info_dialog.py      # Дашборд кампании (Память, Инвентарь, Сценарий, Каст, Локация)
│   │   ├── campaign_subdialogs.py       # Вспомогательные окна редактора квестов и отношений
│   │   ├── card_visual_setup_dialog.py  # Визуальный конфигуратор ДНК внешности персонажа
│   │   ├── characters_gallery_dialog.py # Двухпанельная галерея персонажей, светофор токенов
│   │   ├── chub_catalog_dialog.py       # Каталог персонажей Chub.ai: поиск, импорт карточек
│   │   ├── civitai_catalog_dialog.py    # Каталог Civitai (FramelessDialog): SDXL Lightning/Hyper, адаптивная многопоточная (AIMD) и HTTP Range докачка/пауза/авто-реконнект, «Последние загрузки», DPAPI API-ключ, SSRF/SHA-256
│   │   ├── civitai_lora_dialog.py       # Браузер и загрузчик LoRA-адаптеров с Civitai API
│   │   ├── clean_cache_dialog.py        # Очиститель кэша Forge, логов, превью и LanceDB
│   │   ├── dependency_dialog.py         # Менеджер внешних пакетов и утилит окружения (cb_dont_show)
│   │   ├── dsh_user_question_dialog.py  # IsolatedFramelessDialog ответа на структурированные user-question запросы DSH
│   │   ├── engineer_settings_dialog.py  # Выбор постоянных GGUF-моделей по режимам (алиас ModeModelSettingsDialog), не настройки legacy-субагента
│   │   ├── forge_onboarding_dialog.py   # Однократный онбординг SD WebUI Forge при первом запуске
│   │   ├── forge_settings_dialog.py     # Настройки SD Forge: пути, лаунчер, FP8, авто-арт, патчер и игнорирование
│   │   ├── gallery/                     # Модули расширенной галереи
│   │   │   ├── __init__.py              # Инициализация пакета
│   │   │   ├── character_card_widget.py # Виджет карточки персонажа в галерее
│   │   │   ├── dna_party_mixin.py       # Миксин настройки партии соратников
│   │   │   └── translation_mixin.py     # Миксин слотного перевода карточки
│   │   ├── gguf_catalog_dialog.py       # Каталог и менеджер локальных моделей GGUF (вкладки Модели/Скачанные/Скачивание, пауза/остановка с подтверждением, AIMD-загрузка с HF)
│   │   ├── help_dialog.py               # Интерактивная справочная система и шорткаты
│   │   ├── knowledge_manager_dialog.py  # Центр «Знания Эларии» (FramelessDialog, FluentTitleBar 46px, адаптивная палитра)
│   │   ├── llm_engine_settings_dialog.py# Выбор LLM бэкенда, KV/FA, и управление Thinking Mode
│   │   ├── local_lora_dialog.py         # Менеджер локальных LoRA моделей с превью весов
│   │   ├── media_gallery_dialog.py      # Галерея сгенерированных изображений сессии
│   │   ├── mobile_server_dialog.py      # QR-код сопряжения (?token=), токен доступа и управление сервером (IsolatedFramelessDialog)
│   │   ├── model_sampling_dialog.py     # Тюнинг и автонастройка сэмплирования (temp, min_p, DRY, XTC, n_ctx, spinbox sync)
│   │   ├── new_chat_dialog.py           # Мастер создания нового диалога с выбором режима
│   │   ├── prompt_viewer_dialog.py      # Инспектор сырых токенов и скомпилированного системного промпта
│   │   ├── settings_dialog.py           # Глобальные параметры интерфейса и тем оформления
│   │   ├── shutdown_dialog.py           # Диалог безопасного завершения фоновых процессов
│   │   ├── updates_dialog.py            # Проверка целостности, 3-way анализ и выборочное обновление с GitHub Releases
│   │   └── user_settings_dialog.py      # Профили пользователя («О себе» + «Знания о вас») и игровые персоны
│   │
│   ├── components/                      # 30 модулей специализированных графических компонентов
│   │   ├── __init__.py                  # Инициализация пакета components
│   │   ├── assistant_chat_bubble.py     # Бабл ассистента с видоискателем арт-генерации (28 FPS)
│   │   ├── audio_player.py              # Встроенный аудиоплеер озвучки F5-TTS
│   │   ├── bubbles/                     # Баблы и вспомогательные рендереры
│   │   │   ├── __init__.py              # Инициализация пакета
│   │   │   ├── avatar_renderer.py       # Сглаживание краев аватаров и миниатюр арта (edge feathering / DestinationIn), кэш QPixmap
│   │   │   ├── image_preview_dialog.py  # Просмотрщик полноразмерных превью изображений
│   │   │   └── workspace_cards.py       # Карточки артефактов и файлов песочницы
│   │   ├── chat_background.py           # Виджет отрисовки киберпанк-фонов и неоновых эффектов
│   │   ├── chat_bubble.py               # Базовый бабл сообщения: сегментированный рендер (Markdown + CodeBlockWidget), таблицы, экспорт
│   │   ├── code_block_widget.py         # Нативная тёмная карточка кода (border-radius: 12px), подсветка синтаксиса, иконка копирования
│   │   ├── chat_header_widget.py        # Шапка диалога (выровнена с 32px FluentTitleBar, статус модели, выбор чекпоинта Forge)
│   │   ├── chat_input_panel.py          # Нижняя парящая капсула ввода с чипами вложений
│   │   ├── chat_list_item.py            # Элемент списка сессий в минималистичном сайдбаре
│   │   ├── chat_message_widget.py       # KnowledgeHUDWidget (прозрачный FlowLayout) и капсулы KnowledgeSourceChip (память/документы/веб/ПК/погода/напоминания)
│   │   ├── chat_stream_widget.py        # Виджет потокового вывода токенов с мягким скроллом
│   │   ├── emoji_picker.py              # Всплывающая панель эмодзи
│   │   ├── file_card.py                 # Карточка прикрепленного документа / файла
│   │   ├── input_box.py                 # Многострочное поле ввода с автовысотой и Drag&Drop
│   │   ├── reminder_toast.py            # Всплывающее уведомление напоминаний в стиле Fluent
│   │   ├── rp/                          # Компоненты ролевого режима
│   │   │   ├── __init__.py              # Инициализация пакета
│   │   │   └── rp_chat_bubble.py        # Специализированный бабл ролевых реплик
│   │   ├── rpg_elements.py              # RPG-виджеты (<stats>, <meters>, <choices>, <check>)
│   │   ├── scroll_button.py             # Кнопка быстрого скролла вниз с индикатором новых реплик
│   │   ├── search_bar.py                # Всплывающая строка поиска по тексту чата
│   │   ├── sidebar_widget.py            # Минималистичная левая панель навигации (без бренд-хедера)
│   │   ├── status_bar_widget.py         # MainStatusBar: телеметрия VRAM/RAM, LED-индикаторы
│   │   ├── status_pill.py               # Компактный светодиодный индикатор статуса
│   │   ├── step_progress_button.py      # Кнопка с круговым индикатором прогресса генерации
│   │   ├── thought_spoiler_widget.py    # Неоновый спойлер для цепочек рассуждений <think> (16K tokens)
│   │   ├── typing_loader.py             # Анимированный индикатор набора текста
│   │   └── workspace_inspector.py       # Правая панель песочницы (дерево файлов, редактор, Git, Smoke F5)
│   │
│   ├── models_manager/                  # Модули диалога управления моделями
│   │   ├── __init__.py                  # Инициализация пакета и реэкспорт сущностей
│   │   ├── adetailer_dialog.py          # Диалог точной настройки технических параметров ADetailer (без полей промптов)
│   │   ├── mixins.py                    # Контроллер-миксины: ModelPipelineFormMixin, ForgeCivitaiSyncMixin, FP8ConversionMixin
│   │   ├── widgets.py                   # Карточки, SamplingSpinBox/DoubleSpinBox (белый текст, Compact), пресеты, ячейки
│   │   └── workers.py                   # Фоновые воркеры QThread, сканирование Forge/Civitai, FP8 квантование, изоляция потоков
│   │
│   ├── widgets/                         # Самостоятельные виджеты приложения
│   │   ├── __init__.py                  # Инициализация пакета widgets
│   │   └── engineer_task_card.py        # Карточка Инженера: шаги инструментов, спойлеры мыслей, diff/консоль, DeliverableFilesWidget
│   │
│   └── workers/                         # Фоновые воркеры интерфейса
│       ├── __init__.py                  # Инициализация пакета workers
│       ├── bug_report_worker.py         # Фоновый QThread отправки отчёта об ошибке на Cloudflare Worker
│       ├── integrity_worker.py          # Фоновая warn-only проверка целостности, проверка обновлений, staging и откат
│       ├── llm_sampling_worker.py       # Фоновый QThread (parent=None) каскадной автонастройки сэмплинга LLM
│       ├── model_discovery_worker.py    # Фоновое сканирование установленных моделей
│       ├── shutdown_worker.py           # Грациозная остановка внешних рантаймов
│       └── tool_execution_worker.py     # Выполнение инструментов песочницы в рабочем потоке
│
├── utils/                               # Системные вспомогательные утилиты
│   ├── __init__.py                      # Инициализация пакета utils
│   ├── concurrency.py                   # Адаптивные лимиты потоков и VRAM-aware расчёт задержки прогрева
│   ├── config_manager.py                # Управление конфигурацией config.json со слиянием дефолтов
│   ├── file_utils.py                    # Атомарная запись JSON (atomic_write_json) с fsync и защитой от WinError 32
│   ├── health_checker.py                # Асинхронный сокет-монитор портов (1234, 7860, 5010) без блокировок
│   └── system_monitor.py                # Мониторинг VRAM/RAM через pynvml / nvidia-smi / psutil
│
├── scripts/                             # Диагностические и сервисные CLI-инструменты
│   ├── apply_staged_update.py           # Внешний апдейтер: ожидание PID NeonRoute, применение staging/rollback и автоперезапуск
│   ├── assistant_prompt_stand.py        # Интерактивный CLI-стенд инспекции системного промпта, скиллов и арт-пайплайна Ассистента
│   ├── build_model_catalog.py           # Детерминированный генератор и merger версионированного каталога data/model_presets_catalog.json (вызывается в build_release.bat)
│   ├── build_release.py                 # Автоматический конвейер релизной сборки (AST-аудит, Quality Gate, release_manifest.json, ZIP, ISCC Setup.exe, GitHub Releases)
│   ├── download_llama_server.py         # CLI-утилита загрузки и распаковки бинарников llama-server с верификацией версии и ETA
│   ├── download_dsh.py                  # Установщик @deepseek-ai/dsh в bin/dsh (--if-missing, --target-dir, --version, --skip-dsh)
│   ├── download_voice_models.py         # CLI-утилита загрузки Silero TTS v5, Whisper ASR и портативного FFmpeg с ETA
│   ├── setup_environment.py             # Единый CLI-оркестратор установки (deps/llama/voice/dsh) для install.bat и Setup.exe (progress/done/pid-файлы, install_state.json)
│   ├── forge_neonroute.patch            # Эталонный git diff патча ядра Forge 2.0 (free-vram, VRAM offload, config=None)
│   └── patch_forge.py                   # CLI-утилита инспекции, авто-бэкапа, применения и отката патчей Forge
│
├── hotfix_v098/                         # Автономный пакет хотфикса для пользователей релиза v0.9.8-beta
│   ├── apply_hotfix.bat                 # Пакетный лаунчер в 1 клик с поиском рантайма Python и chcp 65001
│   └── hotfix_llama_v098.py             # Скрипт бэкапа, патчинга кода, докачки CUDA DLL и проверки устройств
│
└── tests/                               # Пирамида тестирования (169 тестовых модулей)
    ├── conftest.py                      # Airgap-фикстуры (_apply_airgap_paths, fast_test_guards, check_sandbox_state_leak)
    │
    ├── integration/                     # 7 сьютов интеграционных тестов безопасности, шлюза, DSH, TDD и отказоустойчивости
    │   ├── test_dsh_agent_runtime.py    # DSH-рантайм: per-session модель/thinking/sampling, JSON-RPC, tool-цикл, отмена, телеметрия
    │   ├── test_dsh_model_gateway.py    # Loopback-шлюз: Bearer-авторизация, stream-only, проброс tools/SSE, abort и wait_for_idle
    │   ├── test_e2e_fault_tolerance.py  # Сквозная отказоустойчивость с реальными LMStudioClient/ForgeClient и обрывами SSE
    │   ├── test_engineer_tdd_pipeline.py# [Legacy] Интеграция CodeFirstTDDPipeline: Red->Green, лимит зацикливания, защита путей
    │   ├── test_mobile_server_gateway.py# Комплексный аудит эндпоинтов мобильного шлюза (REST, SSE, media, системные снимки)
    │   ├── test_sandbox_security.py     # Периметр SandboxGuard: изоляция Temp, обход pytest-, симлинки, тайм-ауты, хуки
    │   └── test_vram_arbitrage_flow.py  # Сквозное переключение VRAMArbiter между LLM и Diffusion, идемпотентность выгрузок
    │
    ├── smoke/                           # 17 сьютов сквозного смоук-тестирования компонентов и профилей
    │   ├── __init__.py                  # Инициализация пакета smoke
    │   ├── conftest.py                  # Изоляция смоук-сьюта (smoke_isolation_guard, assert_diag)
    │   ├── test_adetailer_prompt_passthrough_smoke.py # Проброс основного позитива/негатива в слоты ADetailer
    │   ├── test_art_vram_e2e_smoke.py   # Сквозной смоук-тест конвейера Арт-директора и VRAM-политики
    │   ├── test_assistant_e2e_smoke.py  # Сквозной смоук-тест 6 фаз режима Ассистента
    │   ├── test_clean_pc_startup_smoke.py # Холодный старт на чистом ПК без Forge (отсутствие модальных блокировок)
    │   ├── test_core_lifecycle_e2e_smoke.py # Жизненный цикл ядра, MainWindow и фоновых сервисов
    │   ├── test_dialog_sync_smoke.py    # Синхронизация при закрытии ModelsManagerDialog через reject()
    │   ├── test_engineer_e2e_smoke.py   # [Legacy] Жизненный цикл SubagentEngineer (Архитектор -> TDD -> Fix)
    │   ├── test_forge_patcher_and_env_smoke.py # Базовые пути, окружение и патчинг SD WebUI Forge
    │   ├── test_forge_settings_dialog_smoke.py # Ленивый импорт, автосейв и патч в ForgeSettingsDialog
    │   ├── test_forge_vram_profiles_smoke.py # Матрица профилей памяти (2–12 ГБ VRAM), 4 ГБ RAM Guard, VAE tiling
    │   ├── test_layer_budgeter_profiles_smoke.py # Смоук-тестирование NGL профилей Layer Budgeter (2–16 ГБ VRAM)
    │   ├── test_mtp_pipeline_smoke.py   # Смоук-тест MTP-моделей (nextn, CLI-зонд, KV-слоты, fallback и телеметрия)
    │   ├── test_readme_user_edge_cases_smoke.py # Краевые сценарии из README.md (включая 1 документированный xfail)
    │   ├── test_release_pipeline_smoke.py # Контракты batch-файлов, изоляция runtime и сборка релиза
    │   ├── test_roleplay_e2e_smoke.py   # Сквозной пайплайн ролевого хода, карточек и арта сцены
    │   └── test_user_personas_journey_smoke.py # Сквозные пользовательские сценарии под разные профили ПК
    │
    ├── ui/                              # 39 сьютов PyQt6 offscreen-тестов диалогов, виджетов, контроллеров и воркеров
    │   ├── test_adetailer_dialog.py     # Настройки ADetailer без полей промптов, флаги шагов/окна
    │   ├── test_background_dialog.py    # Выбор/сброс обоев и адаптивная палитра
    │   ├── test_bubble_thought_geometry.py # Геометрия спойлеров мыслей в баблах чата
    │   ├── test_characters_gallery_dialog.py # Галерея персонажей, фильтры, карточки и DNA-конструктор
    │   ├── test_controllers_contracts.py# Контракты UI-контроллеров (HeaderState, ChatSearch, TaskLifecycle)
    │   ├── test_default_avatars.py      # Разрешение и фоллбэк штатных аватаров
    │   ├── test_default_background.py   # Разрешение штатного фона и рендеринг
    │   ├── test_dependency_dialog.py    # Диалог диагностики окружения и зависимостей
    │   ├── test_dsh_engineer_controller.py # UI-мост DSH: dispatch, события, approval/user-question, deliverables, отмена
    │   ├── test_dsh_history_persistence.py # Сохранение/восстановление v2-шагов, блоков и файлов результата DSH в истории
    │   ├── test_dsh_user_question_dialog.py # Диалог структурированных user-question запросов DSH
    │   ├── test_dialogs_smoke.py        # Сводный смоук простых FramelessDialog (About, Help, ImagePreview)
    │   ├── test_engineer_task_card.py   # Карточка задач инженера и двойные спойлеры мыслей
    │   ├── test_gguf_catalog_dialog.py  # Каталог GGUF, поиск HF и фоновая загрузка
    │   ├── test_hardware_engine.py      # Аппаратный движок и переключение профилей в UI
    │   ├── test_llm_engine_settings_dialog.py # Настройки движка llama-server (MTP, KV-кэш, FlashAttn)
    │   ├── test_log_console.py          # Консоль логов и фильтрация уровней
    │   ├── test_main_window_baseline.py # Характеризационные тесты MainWindow: жизненный цикл, FSM, шина событий
    │   ├── test_markdown_table_rendering.py # Рендеринг Markdown-таблиц в баблах
    │   ├── test_media_gallery_dialog.py # Галерея медиафайлов сессии
    │   ├── test_memory_hud_chip.py      # Капсула источников памяти KnowledgeHUDWidget
    │   ├── test_mobile_server_dialog.py # Жизненный цикл MobileServerDialog, QR, смена IP, остановка сервера
    │   ├── test_mode_model_settings_dialog.py # Выбор моделей по режимам
    │   ├── test_model_sampling_dialog.py# Параметры сэмплирования по режимам
    │   ├── test_models_manager_dialog.py# Сквозные тесты ModelsManagerDialog: CRUD, пресеты, спинбоксы, воркеры
    │   ├── test_prompt_and_anchor_dialogs.py # Диалоги просмотра промптов и системных якорей
    │   ├── test_settings_dialog.py      # Окно настроек (Система, Оформление, Диалоги, Справка)
    │   ├── test_spinbox_geometry.py     # Синхронизация геометрии QLineEdit в спинбоксах
    │   ├── test_splash_screen.py        # SmoothSplashScreen, pump_animation(), fade_out_and_close() и subprocess
    │   ├── test_toast_helper.py         # Маршрутизация show_toast, шорткаты, таймауты, fallback parent
    │   ├── test_user_settings_dialog.py # Настройки пользователя и персоны
    │   ├── test_wallpaper_hidpi.py      # HiDPI-рендеринг обоев
    │   ├── test_window_state_layout.py  # Сохранение/восстановление геометрии и сплиттера окна
    │   └── test_workers_contracts.py    # Контракты QThread-воркеров (Integrity, BugReport, ModelDiscovery, ToolExecution)
    │
    └── unit/                            # 104 сьюта изолированных модульных тестов
        ├── test_about_dialog.py         # Вспомогательная логика окна «О программе»
        ├── test_adaptive_context.py     # Матрица адаптивного контекста 6 конфигураций ПК RTX/AMD x 3 модели
        ├── test_art_director_geometry_resolution.py # Разрешение геометрии и бакетов холста
        ├── test_asset_validator.py      # Динамический каскад корня Forge, чекпоинтов, LoRA, ADetailer и ESRGAN
        ├── test_assistant_flow.py       # Резолвинг температур и диспетчеризация арт-прохода
        ├── test_assistant_tool_loop.py  # Bounded tool loop Ассистента: лимит шагов, abort, кэш, дедупликация, HUD, аудит
        ├── test_bug_report_service.py   # Формирование и отправка баг-репортов
        ├── test_build_release_versioning.py # Версионирование, валидация формата, ведение hotfix.md и откат
        ├── test_chat.py                 # Чат-эндпоинты и базовая логика диалога
        ├── test_chat_cleanup.py         # Очистка и удаление чатов
        ├── test_civitai_catalog_sync.py # Синхронизация каталога Civitai, фильтры и докачка
        ├── test_config_manager_corruption.py # Устойчивость ConfigManager к битым JSON, 0-байтным файлам и атомарность
        ├── test_core_services.py        # Модульные тесты базовых утилит (AST, парсеры, песочница)
        ├── test_deferred_rag_execution.py # Отложенная сборка контекста (Deferred RAG), 0 мс UI-блока
        ├── test_dsh_tool_event_normalizer.py # Нормализация tool/call и tool/result DSH, exit code, diff, длительность
        ├── test_embedding_service.py    # Сервис эмбеддингов и загрузка моделей
        ├── test_fetch_webpage.py        # fetch_webpage: SSRF- и redirect-guard, лимиты, коды ошибок, abort
        ├── test_forge_client.py         # Watchdog, deepcopy payload, 1.5s poller, reload fix, 404 free-vram fallback
        ├── test_forge_custom_paths.py   # Парсинг --models-dir, --ckpt-dir, пробелов, кавычек, симлинков
        ├── test_forge_downloader.py     # Автоустановка Forge, DreamShaper 8 и ADetailer
        ├── test_forge_flags_and_empty_model.py # Гард --ad-no-huggingface, дедупликация флагов, STOPPED при пустой модели
        ├── test_forge_handshake.py      # Двухфакторная проверка: L4 TCP сокет + L7 HTTP handshake
        ├── test_forge_locator.py        # 5 уровней каскада локатора, INI, get_clean_forge_env, find_forge_python
        ├── test_forge_patch_ignored.py  # Игнорирование предложений патча по путям, normcase и DEFAULT_SETTINGS
        ├── test_forge_patcher.py        # Инспекция статусов, бэкап в .neonroute_backup, автопатч, откат
        ├── test_forge_vram_policy.py    # 3-уровневая политика VRAM, RAM-гард, TTL-кэш бюджета, --skip-install
        ├── test_fp8_conversion_safety.py# Безопасность FP8 квантования и парсинга тензоров
        ├── test_gallery_directives_pipeline.py # Директивы галерейного арта SD 1.5 vs SDXL, HAND ANCHOR, --neg
        ├── test_gallery_model_routing_sync.py # Синхронизация шапки Forge (Авто/Ручной) и routing_description
        ├── test_gallery_session_start.py# Старт сессии из галереи персонажей
        ├── test_gpu_detection_fallback.py # Реестровый детектор GPU Windows для AMD/Intel/iGPU и оффлоад NGL=0
        ├── test_hybrid_fastembed_rag.py # FastEmbed ONNX, BM25 TF, стоп-слова, непрерывность чанков
        ├── test_integrity_and_updates.py# Контроль целостности, 3-way анализ и Stage + Restart
        ├── test_kv_slots.py             # Сохранение/восстановление KV-слотов, SWA-чекпоинты и защита от аномалий
        ├── test_layer_budgeter.py       # Калькулятор слоёв GGUF, топология VRAM, MTP и RAM Guard
        ├── test_llama_downloader.py     # Авто-загрузчик llama-server (CUDA/Vulkan/CPU), Range-докачка
        ├── test_llm_catalog_service.py  # Каскадная автонастройка сэмплинга LLM, HF BFS, Quant Guard и санитайзер
        ├── test_lm_studio.py            # SSE reasoning_content, обрывы ChunkedEncodingError/ReadTimeout, HTTP 400
        ├── test_logging_hygiene.py      # Гигиена pythonw.exe, stdout/stderr, crash.log и threading.excepthook
        ├── test_markdown_sanitization.py# Санитизация Markdown и защита от инъекций
        ├── test_lancedb_autorecovery.py # Автовосстановление битых таблиц LanceDB и реиндексация из SQLite
        ├── test_memory_db_migrations.py # Идемпотентная миграция схемы SQLite (PRAGMA table_info + ALTER TABLE)
        ├── test_memory_db_normalization_and_syntax.py # L2-нормализация, косинусная метрика и дедупликация
        ├── test_memory_extractor_reasoning.py # Экстрактор фактов и фильтрация рассуждений
        ├── test_memory_smart_forget_and_passive_prompt.py # Умное удаление фактов и <PassiveMemory>
        ├── test_manage_reminders.py     # manage_reminders: list/complete/delete, include_done, лимиты
        ├── test_message_delete_role_alternation.py # Сохранение альтернации ролей при удалении сообщений
        ├── test_model_catalog_service.py# Каталог моделей: canonical_key, parse_civitai_meta, build_model_catalog
        ├── test_path_normalization.py   # Проверка CWD-независимости и исключения хардкода диска C:
        ├── test_seamless_onboarding_and_models.py # Авто-подбор .gguf моделей и однократный онбординг Forge
        ├── test_self_portrait_routing.py# Протокол --self, parse_image_prompt_flags
        ├── test_server_mmap_args.py     # Динамический выбор флагов mmap (--load-mode vs --no-mmap)
        ├── test_services_coverage_gap.py# Дополнительное покрытие сервисного слоя
        ├── test_session_manager_corruption.py # Устойчивость SessionManager к битым/0-байтным/не-dict файлам сессий
        ├── test_skill_prompt_sync.py    # Синхронизация промптов и скиллов
        ├── test_static_prefix_anchoring.py # Побитовая стабильность системного префикса (KV-cache hit)
        ├── test_sticky_knowledge_anaphora_e2e.py # Сброс липких документов и анафорического контекста
        ├── test_system_monitoring.py    # HealthChecker и SystemMonitor на системных границах (socket/NVML/psutil)
        ├── test_tavern_parser.py        # Парсинг Tavern V1/V2/CCv3, Chub PNG chunk и лорбуков
        ├── test_thinking_tokens_and_anti_loop.py # Токены размышлений, Sliding CoT, анти-луп
        ├── test_thought_stream_parser.py# Потоковый FSM разбор мыслей <think>, reasoning_content, 16K buffer
        ├── test_three_anchors_context_eviction.py # Вытеснение середины контекста при сохранении трёх якорей
        ├── test_token_budget_manager.py # Токенизация BPE, двухконтурная модель и светофор
        ├── test_tool_engine.py          # Парсинг <<TOOL:...>>, preflight-линтинг и диспетчеризация ToolEngine
        ├── test_tool_presentation.py    # SSOT представления DSH-инструментов: русские заголовки, иконки, v1->v2
        ├── test_tool_audit.py           # Централизованный redacted-аудит вызовов инструментов
        ├── test_tool_loop_persistence_audit.py # Персистентность цикла инструментов в истории
        ├── test_weather_service.py      # get_weather: Open-Meteo, единицы, дни, safe error codes
        ├── test_web_search.py           # web_search: провайдеры, timeout/offline, дедупликация и лимиты
        ├── test_inspect_pc.py           # inspect_pc: scope-алиасы, traversal, symlink, truncated
        ├── test_search_in_files.py      # search_in_files: glob, лимиты, sensitive skip, timeout
        ├── test_vram_guard.py           # Защита от VRAM Thrashing при оффлайн Forge
        └── test_win32_job.py            # Windows Job Objects: Singleton, fallback на Linux, Popen handle
```

---

## 3. Подсистема управления внешними AI-рантаймами (Runtime & Process Lifecycle)

### 3.1. Интеграция LLM рантаймов (LM Studio / llama-server)

NeonRoute поддерживает двойной контур инференса больших языковых моделей:

1. **Headless `llama-server.exe` (Основной контур и профиль `prismml` для `PTQ1_0`)**:
   - Обнаружение бинарного файла через `ServerConfigResolver.resolve_server_exe(model_path=..., server_profile=...)` (`services/server_config.py`):
     - Профиль `"standard"` (обычные GGUF): 3-уровневый каскад (`bin/` / корень проекта -> `server_bin_path` в `server_config.ini` -> бэкенды LM Studio).
     - Профиль `"prismml"` (модели `PTQ1_0` / `PQ2_0` / `Ternary-Bonsai`, определяемые через `resolve_server_profile_for_model` по типам тензоров `ggml_type >= 100` или имени файла): изолированный путь `CUSTOM_BIN_PRISM_DIR` (`bin/prismml/llama-server.exe`) или `prism_server_bin_path` в `server_config.ini`.
   - Запуск через `ProcessManager.start_llama_server_sync`: сначала резолвится путь к модели и её профиль сервера, затем выбирается нужный бинарник; при отсутствии кастомного сервера испускается сигнал `custom_server_required(server_profile, model_name)` (перехватывается в `HardwareEngineMixin._on_custom_server_required` с предложением автозагрузки в `bin/prismml/` через `QThread(parent=None)`). В `_extract_llama_startup_error()` также распознаются ошибки несовместимости тензоров (`invalid ggml type`, `unknown tensor type`, `failed to read tensor info`).
   - Скрытые флаги Windows (`CREATE_NO_WINDOW`, `CREATE_NEW_PROCESS_GROUP`), неблокирующий стриминг `stdout` в `logs/llama_server.log`.
   - Автоматическая подвязка CUDA 12 рантайма (`ServerConfigResolver.resolve_cuda_dir`).
   - Интеграция с `LayerBudgeter`: расчет безопасного числа трансформерных слоев (`-ngl`), параметров квантования KV-кэша (`-ctk`, `-ctv`: `q8_0`, `q4_0`, `f16`) и активации Flash Attention (`-fa on/off`).
   - **Динамический резолвер флагов mmap (`ServerConfigResolver.resolve_mmap_disable_args`)**:
     - В связи с удалением устаревшего флага `--no-mmap` в апстриме `llama.cpp` (PR #20834, PR #28334, сборки `b12470+`) и переходом на аргумент `--load-mode <none|mmap|direct_io>` (`-lm`), внедрен зондирующий вызов `[str(server_exe), "--help"]` с `cwd=server_exe.parent`, добавлением путей бинарника и CUDA в `PATH`, `CREATE_NO_WINDOW` и `timeout=5.0s`.
     - При обнаружении токена `--load-mode` возвращается современный синтаксис `["--load-mode", "none"]`; при работе со старыми бинарниками возвращается `["--no-mmap"]`.
     - Результаты кэшируются в `_MMAP_ARGS_CACHE` по нормализованному пути только при успешном выводе; при сбое или таймауте возвращается безопасный дефолт `["--load-mode", "none"]`.
     - В `ProcessManager` внедрен строгий барьер, предотвращающий дублирование аргументов при наличии в командной строке `--no-mmap`, `--load-mode`, `-lm` или префиксов `--load-mode=`, `-lm=`.
   - **Двухархивная модель загрузки, профили серверов и целостность CUDA рантайма (`services/llama_downloader.py`)**:
     - Реестр профилей `SERVER_PROFILES` разделяет основной контур `"standard"` (`ggml-org/llama.cpp` -> `bin/`) и кастомный `"prismml"` (`PrismML-Eng/llama.cpp` -> `bin/prismml/` для `PTQ1_0` / `Ternary-Bonsai`) с единой методикой подбора сборки под конфигурацию ПК (`resolve_required_build`, `select_download_urls`, `AVX2`-откат) и управлением из `LLMEngineSettingsDialog`.
     - Дистрибуция `llama.cpp` разделена на компактный бинарник (`llama-*-bin-win-cuda-12.4-x64.zip`, ~30 МБ с `llama-server.exe` и `ggml-cuda.dll`) и тяжелый runtime-пакет NVIDIA (`cudart-llama-bin-win-cuda-12.4-x64.zip`, ~391 МБ с `cudart64_12.dll`, `cublas64_12.dll`, `cublasLt64_12.dll`).
     - В `download_file` реализован отказоустойчивый транспорт с таймаутом 60 с, перехватом `X-Linked-ETag` до `302`-редиректа (обход XetHub CAS `ETag`), разделением недокачки (`downloaded < total` -> экспоненциальные ретраи с `Range`/`If-Range` и сохранением `.part`) и `ChecksumMismatchError`, атомарными sidecar-метаданными `.part.meta.json` (`url`, `repo_id`, `model_title`, `completed_chunks`) и опциональной адаптивной многопоточностью (`_AdaptiveConcurrencyController`, AIMD 2→6 потоков с ограничением потолка при серии ошибок).
     - В `is_llama_server_installed` и `verify_llama_server_binary` внедрена жесткая верификация: при наличии `ggml-cuda.dll` проверяется обязательное физическое присутствие `cudart64_*.dll` и `cublas64_*.dll`. Это исключает ложноположительный пропуск докачки флагом `--if-missing` и тихое падение сервера в системную RAM (`Available devices: (none)`). На картах NVIDIA выполняется дополнительный проверочный запуск `--list-devices`.
   - **Автономный пакет хотфикса (`hotfix_v098/`)**:
     - Для пользователей дистрибутива `v0.9.8-beta` реализован автономный пакет восстановления в 1 клик (`apply_hotfix.bat` + `hotfix_llama_v098.py`), выполняющий резервное копирование `.bak`, идемпотентный патч `server_config.py` / `process_manager.py`, автоматическую докачку недостающих CUDA DLL и верификацию инициализации GPU.
   - **Асимметричное квантование KV-кэша (`-ctk q8_0 -ctv q4_0`)**:
     - В `services/server_config.py` внедрен SSOT-резолвер `resolve_kv_cache_types(raw_type)` с поддержкой пресета `q8_0_q4_0`, квантующего ключи (Keys) в `q8_0` для сохранения точности матрицы внимания и значения (Values) в `q4_0` для снижения объема кэша на 50%. Эффективный размер KV-пары составляет 6 бит/токен/слой.
     - Интеграция с Flash Attention (`-fa on`) и синхронизация селектора в `LLMEngineSettingsDialog`.
   - **Сохранение и восстановление контекста слотов llama-server (`--slot-save-path`)**:
     - Запуск `llama-server.exe` с аргументом `["--slot-save-path", str(KV_SLOTS_DIR)]` (`data/kv_slots/`).
     - Для SWA-моделей (`sliding_window > 0`) при поддержке бинарником флага `--checkpoint-min-step` передаётся адаптивный шаг из `ServerConfigResolver.compute_swa_checkpoint_min_step(active_ctx)` = `max(512, min(2048, active_ctx // 16))`; наличие флага проверяется зондированием `--help` с кэшированием результата.
     - **Шаблоны чата и формат рассуждений (`--jinja`, `--reasoning-format`)**: `ServerConfigResolver.resolve_chat_reasoning_args(server_exe, cuda_dir)` зондирует `--help` бинарника `llama-server.exe` с кэшированием результата, добавляя `--jinja` и `--reasoning-format deepseek` (если поддерживаются; при недоступности `--help`-пробы передаётся `["--jinja"]`). Это переносит управление режимом размышлений и выделение `reasoning_content` на сторону сервера.
     - При вытеснении LLM под диффузию (`ProcessManager._save_kv_slot_for_eviction`) отправляется `POST /slots/0?action=save` с сохранением дампа слота в уникальный файл `evicted_slot_0_<uuid>.bin` и атомарных метаданных в `slot_metadata.json` (включая эффективное число слоев оффлоада `gpu_layers`).
     - **SWA context checkpoints:** для SWA/hybrid-моделей llama-server сохраняет слот как базовое состояние плюс цепочку context checkpoint'ов; каждый checkpoint — снимок KV-кэша SWA-слоёв на окне `sliding_window` (например, для Gemma-4 12B это 40 SWA-слоёв × 8 KV-голов × 256 K/V × 1024 токена × q8_0 ≈ 170 MiB), поэтому объём дампа растёт с числом checkpoint'ов и может достигать нескольких ГБ.
     - При возврате LLM в VRAM (`ProcessManager._restore_kv_slot_after_start`) выполняется строгая валидация метаданных слота (`model_path`, `n_ctx`, `kv_cache_type_k`, `kv_cache_type_v`, `flash_attention` и топологии оффлоада слоев `gpu_layers`).
     - При несовпадении любого из параметров (включая изменение числа слоев оффлоада, например NGL=99 vs NGL=47) кэш слота безопасно инвалидируется через `clear_kv_slot_cache()`, вызов `action=restore` пропускается во избежание сбоев аллокации (`bad allocation`) и рассинхронизации топологии тензоров в памяти, а инференс выполняется с чистого prefill.
     - Перед восстановлением проверяется аномальный размер дампа: `LayerBudgeter.estimate_swa_checkpoint_max_mb(ctx, cache_type, gguf_meta)` оценивает суммарный объём максимум `ceil(ctx / checkpoint_min_step) + 1` SWA-checkpoint'ов, а допустимый максимум файла равен `1.5 × estimate_kv_cache_mb(...) + estimate_swa_checkpoint_max_mb(...)` (для не-SWA моделей второе слагаемое равно `0`). Дополнительно действует порог `40% доступной RAM`. При превышении restore пропускается, слот стирается через `action=erase`, а дамп и метаданные удаляются; при нормальном размере вызывается `POST /slots/0?action=restore`, восстанавливающий контекст сессии без повторного prefill.
     - Потокобезопасная очистка кэша слотов `clear_kv_slot_cache()` при смене активной модели или завершении приложения.
   - **Синхронизация логического и физического микробатча (`-b` / `-ub`)**:
     - Передача в CLI запуска аргументов `["-b", str(batch_size), "-ub", str(ubatch_size)]`.
     - `ServerConfigResolver` считывает `batch_size` из `server_config.ini` (секция `[SERVER]`) со значением по умолчанию `DEFAULT_LLAMA_BATCH_SIZE = 512` и гарантирует инвариант `batch_size >= ubatch_size` (дефолт `DEFAULT_LLAMA_UBATCH_SIZE = 256`), исключая падения `GGML_ASSERT(batch.slot_batched || batch.size() == 0)` при обработке запросов, превышающих физический микробатч.
   - **Отказоустойчивость SSE-стриминга и Step-Down откат слоев при OOM**:
     - В `services/lm_studio.py` (`chat_completion`) реализован превентивный разбор SSE-чанков на наличие поля `"error"`, возвращаемого сервером при ошибках аллокации (`got exception: bad allocation`), с немедленным возбуждением `RuntimeError`.
     - При обрыве стрима (`0 tokens`) или OOM (`bad allocation`, `out of memory`, `cudamalloc failed`) сбрасывается конечное состояние клиента (`_is_model_unloaded = True`, `_last_loaded_model_id = None`), взводится флаг `ProcessManager.is_oom_failure = True` и сохраняется `last_error`.
     - При аварийном завершении процесса `llama-server` в рантайме (`rc != 0` из состояния `READY` или `STARTING`) `ProcessManager._stream_llama_stdout()` вызывает `_extract_llama_startup_error()` с распознаванием маркеров OOM (включая `"bad allocation"`), выставляет флаг `is_oom_failure = True` и переводит сервер в `ServerState.ERROR`. При последующем запросе `ensure_model_loaded()` это инициирует автоматический откат слоев (`base_layers - 4`) с сохранением работоспособности сервиса.
   - **Идемпотентность старта, SSOT контекста и MTP fallback (`LMStudioClient`, `ProcessManager`)**:
     - В `LMStudioClient._resolve_target_context()` выбор `target_ctx` при отсутствии явного `context_length` в headless-режиме унифицирован через SSOT `LayerBudgeter.get_effective_model_context()`, что исключает расхождение между фоновым стартом (`_run_lms_start` / `[ModeSwitch]`) и первым запросом пользователя.
     - При состоянии `ServerState.STARTING` / `ServerState.RESTORING` в `ensure_model_loaded()` пропускается преждевременный `check_health()`, а в `ProcessManager.start_llama_server_sync()` под `_process_lock` выполняется идемпотентная проверка `_is_same_llama_server_running()` (сверка модели, `running_ctx >= effective_ctx`, `KV`, `FA`, `MTP`, порта и ручного `NGL`; принудительный `restart_llama_server_async()` передает `force_restart=True`).
     - **Штатный холодный старт без выбранной модели (`""`)**: при пустом идентификаторе модели (`assistant_model_name`/`active_model` и `default_model` не заданы) `ProcessManager._run_lms_start()` и `start_llama_server_sync()` переводят сервер в штатное состояние `ServerState.STOPPED` («Модель LLM не выбрана.») без перехода в `ServerState.ERROR`, `ServerConfigResolver.resolve_model_path(..., allow_empty_fallback=False)` не подменяет пустую строку первой найденной моделью, а `HardwareEngineMixin._check_and_restart_lms_periodic()` пропускает циклические попытки автозапуска.
     - При ошибке старта MTP (`is_mtp_startup_error`) `ensure_model_loaded()` приоритетно выставляет `_mtp_disabled_fallback_model` и перезапускает сервер без `--spec-type draft-mtp` без урезания `NGL`; в `chat_completion()` парсятся поля `timings.draft_n` / `timings.draft_n_accepted` с выводом коэффициента принятия в `[LMS-TELEMETRY]`.
2. **LM Studio CLI (`lms`) и REST API (Резервный контур)**:
   - Взаимодействие через CLI-команды `lms server start` / `lms server stop` и постоянное HTTP Keep-Alive соединение на порту 1234.
   - **Стриминг токенов рассуждений (DeepSeek-R1 `reasoning_content`)**: парсер SSE-потока в `services/lm_studio.py` детектирует поле `delta.reasoning_content` наряду с традиционным полем `delta.content`, направляя цепочку рассуждений в `ThoughtStreamParser` с буфером до 16K токенов.
   - **Сквозное управление режимом размышлений (Thinking / Reasoning Mode)**:
     - Поддержка гибридных моделей рассуждения (Qwen 3.5, Gemma 4, DeepSeek-R1, QwQ) через глобальный параметр `"thinking_mode": "auto"` (`"auto" | "on" | "off"`) в `DEFAULT_SETTINGS` (`utils/config_manager.py`).
     - Пользовательский интерфейс в `LLMEngineSettingsDialog`: селектор на базе `SegmentedWidget` с реактивной подсказкой; сохранение `thinking_mode` не инициирует рестарт `llama-server` (рестарт выполняется только при реальном изменении квантования KV-кэша или Flash Attention).
     - Единый SSOT-резолвер `resolve_effective_thinking(mode, model_name, active_skill, explicit_override)` в `services/assistant_flow.py`: в режиме `"auto"` размышления включаются для `mode == "engineer"`, отключаются для диалогов/RP и жестко выключаются для скилла `'gallery'`.
     - Подавление и включение рассуждений в `LMStudioClient`: передача `chat_template_kwargs={"enable_thinking": bool(enable_thinking), "thinking": bool(enable_thinking)}` в тело запроса при `enable_thinking is not None`. Принудительный Assistant Prefill `{"role": "assistant", "content": "<think>\n\n</think>\n\n"}` удалён — управлением режимом размышлений занимается `llama-server` через `--jinja` и `--reasoning-format deepseek`.
     - Защита потока `ThoughtStreamParser` и истории: автоматическая фильтрация висячих одиночных закрывающих тегов `</think>` в начале стрима; в `ContextWindowBuilder.prepare_history_for_llm()` и `TextRegexFilter.strip_thought_blocks()` удаление тегов `<think|analyze|thought|reasoning>` выполняется с маскированием Markdown-блоков кода (`mask_markdown_code` / `restore_markdown_code`), включая инлайн-код `` `</think>` `` и fenced-блоки с незакрытым `<think>`.
     - Санитация контекста в `HistorySanitizer`: очистка пустых блоков `<think>\s*</think>` и одиночных `</think>` перед формированием истории для LLM.
   - **Фильтрация плейсхолдеров**: замена эвристики `startswith('default')` на строгий метод `_is_default_model_placeholder()`, сохраняющий реальные пользовательские модели вида `default_*.gguf` и отсекающий исключительно конфигурационные заглушки.
   - **Защита от сбоев переключения (HTTP 400 Jinja / Role Guard)**: перехват ошибок шаблонизатора Jinja и чередования ролей сообщений при смене модели «на лету» без аварийного падения сессии.
   - **Изоляция daemon-потоков и guard сигналов**: методы `ProcessManager` не запускают фоновые потоки-демоны в тестовой среде (`PYTEST_CURRENT_TEST`), а эмит сигналов `lms_status_changed` защищен проверкой `sip.isdeleted()` для предотвращения обращений к разрушенным объектам `QObject`.

### 3.2. Архитектура интеграции SD WebUI Forge

Подсистема SD WebUI Forge решает задачи автоматического обнаружения, безопасного старта, изоляции зависимостей и динамического разрешения моделей:

```mermaid
flowchart TD
    subgraph Discovery ["1. Каскадный локатор (core/forge_locator.py)"]
        D1["1. configured_path"] --> D2["2. os.environ['FORGE_ROOT_DIR']"]
        D2 --> D3["3. server_config.ini ([PATHS] -> forge_root_dir)"]
        D3 --> D4["4. Относительные каталоги (../neyroGPD, ../sd-webui-forge)"]
        D4 --> D5["5. Сканирование корней дисков (C:/, D:/ ... Z:/)"]
        D5 --> D6["6. Безопасный фоллбек: Path.cwd() / 'forge'"]
    end

    subgraph Args ["2. Динамический резолвер путей моделей"]
        PARSER["parse_forge_launcher_args(launcher_path)"]
        PARSER --> FLAG_CKPT["--ckpt-dir (Приоритет 1)"]
        PARSER --> FLAG_MODELS["--models-dir / Stable-diffusion (Приоритет 2)"]
        PARSER --> FLAG_DEFAULT["forge_root / models / Stable-diffusion (Приоритет 3)"]
        FLAG_CKPT & FLAG_MODELS & FLAG_DEFAULT --> RESOLVE["Path.resolve() (NTFS Junctions & Symlinks)"]
    end

    subgraph Isolation ["3. Изоляция окружения (get_clean_forge_env)"]
        ENV["os.environ"] --> POP_VENV["Удаление VIRTUAL_ENV, PYTHONPATH, PYTHONHOME"]
        POP_VENV --> ISOLATE_CACHE["Изоляция TORCH_HOME и PIP_CACHE_DIR в FORGE_ROOT_DIR/system/cache/*"]
        ISOLATE_CACHE --> CLEAN_PATH["Санитация PATH (удаление .venv/Scripts, .venv/bin и runtime/python)"]
        CLEAN_PATH --> CLEAN_ENV["Изолированный словарь env"]
    end

    subgraph OfflineGuard ["4. Аудит окружения и --skip-install Guard"]
        FIND_PY["find_forge_python(launcher_path, forge_root)"] --> CHECK_ENV["check_forge_environment_ready(find_spec / site-packages + sm_120 для Blackwell)"]
        CHECK_ENV -->|Укомплектовано| INJECT_SKIP["Инжекция --skip-install в flags и FALLBACK_ARGS"]
        CHECK_ENV -->|Отсутствуют пакеты / нет sm_120| LOG_WARN["Предупреждение в лог + диагностика недостающих пакетов (torch(cu128/sm_120))"]
    end

    subgraph Verification ["5. Двухфакторная проверка доступности"]
        L4["Фаза 1: L4 Сокет (is_port_open, timeout=0.3s)"] -->|Открыт| L7["Фаза 2: L7 HTTP Handshake (verify_forge_http_handshake, timeout=0.8s)"]
        L7 -->|HTTP 200 на /sdapi/v1/options| READY["Сервер готов к инференсу"]
        L7 -->|Таймаут или 404/502| PORT_CONFLICT["Конфликт портов! Gradio -> порт 7861"]
    end

    subgraph ClientHardening ["6. Защита клиента (services/forge_client.py)"]
        MUTATION["Защита от мутации: deepcopy(params)"]
        POLL["Неблокирующий выход поллера: join(0.05s)"]
        RELOAD["Корректный сброс _checkpoint_unloaded"]
    end

    subgraph Hardening ["7. Защита процессов (Win32JobManager)"]
        JOB["CreateJobObjectW(KILL_ON_JOB_CLOSE = 0x2000)"]
        PROC["subprocess.Popen(env=clean_env)"] --> ASSIGN["AssignProcessToJobObject(job, proc._handle)"]
        JOB -.->|Авто-уничтожение при аварии родителя| KILLED["Уничтожение cmd.exe / python.exe"]
    end
```

#### Каскадный локатор (`core/forge_locator.py`)
Разрешение рабочей директории Forge осуществляется через строгий 5-уровневый каскад:
1. **`configured_path`**: Явный параметр вызова API.
2. **`os.environ["FORGE_ROOT_DIR"]`**: Переменная окружения. Имеет абсолютный приоритет над INI-файлом, гарантируя изоляцию в CI/CD и тестах.
3. **`server_config.ini` (`[PATHS] -> forge_root_dir` / `forge_path`)**: Пользовательская настройка в конфигурационном файле. Поддерживает UTF-8 пути с кириллицей и пробелами.
4. **Относительные каталоги портативных сборок**: Поиск относительно корня NeonRoute (`../neyroGPD`, `../sd-webui-forge`, `../Forge`, `./forge`).
5. **Автосканирование смонтированных дисков**: Быстрая проверка без рекурсии стандартных папок верхнего уровня на всех доступных дисках Windows (`C:/`, `D:/` ... `Z:/`): `<диск>:/neyroGPD`, `<диск>:/sd-webui-forge`, `<диск>:/Forge`, `<диск>:/AI/Forge`, `<диск>:/webui_forge`.
6. **Безопасный фоллбек**: Локальная папка `forge`.

Критерий валидности каталога (`is_valid_forge_dir`): директория признается рабочей только при наличии хотя бы одного исполняемого файла лаунчера (`forge_launcher.bat`, `webui-user.bat`, `run.bat`, `launch.py`) с обязательной проверкой `p.is_file()`, что предотвращает directory-trap ошибки при наличии подпапок с именами лаунчеров.

#### Динамическое разрешение путей моделей и симлинков (`core/forge_locator.py`)
- Функция `parse_forge_launcher_args(launcher_path: Optional[Path]) -> Dict[str, Path]` извлекает флаги `--models-dir`, `--ckpt-dir`, `--lora-dir`, `--embeddings-dir` из bat/cmd/sh файлов, корректно обрабатывая пути в кавычках, пробелы и синтаксис вида `--models-dir="E:\Models"`.
- Функция `resolve_forge_models_directory(forge_root, launcher_path)` применяет строгий каскад приоритетов (`--ckpt-dir` > `--models-dir / Stable-diffusion` > `forge_root / models / Stable-diffusion`).
- Все пути нормализуются через `Path.resolve()`, что прозрачно раскрывает NTFS Junctions (`mklink /J`) и символические ссылки Windows.

#### Изоляция окружения дочернего процесса (`get_clean_forge_env`)
- Из словаря переменных окружения дочернего процесса Forge безусловно удаляются `VIRTUAL_ENV`, `PYTHONPATH`, `PYTHONHOME`.
- Из переменной `PATH` удаляются директории активного виртуального окружения NeonRoute (`.venv\Scripts`, `.venv\bin` и любые подкаталоги `VIRTUAL_ENV`), исключая подмешивание несовместимых версий зависимостей.
- Изоляция torch/pip кэшей: `TORCH_HOME` и `PIP_CACHE_DIR` перенаправляются в `<forge_root>/system/cache/torch_cache` и `<forge_root>/system/cache/pip_cache`, если в родительском окружении они указывают вне папки Forge (глобальные старые кэши). Если переменная уже указывает внутрь `FORGE_ROOT_DIR` — значение сохраняется; без известного корня Forge обе переменные удаляются и не наследуются.
- Безусловная очистка сетевых прокси-переменных: удаляются `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `FTP_PROXY`, `AG_LS_PROXY` и их варианты в нижнем регистре (`http_proxy`, `https_proxy`, `all_proxy`, `ftp_proxy`, `ag_ls_proxy`), что предотвращает сбои локального HTTP handshake (`/sdapi/v1/options`) из-за перехвата трафика системными или корпоративными прокси.
- Явно задаются локальные исключения: `NO_PROXY="localhost,127.0.0.1,0.0.0.0"`, `no_proxy="localhost,127.0.0.1,0.0.0.0"` и флаг немедленного сброса потоков вывода `PYTHONUNBUFFERED="1"`.
- Сохраняются критические системные каталоги Windows (`System32`, `SystemRoot`, `ComSpec`, `TEMP`) и пути к NVIDIA CUDA Toolkit (`CUDA 12.1\bin` и др. системный `PATH`). Для Blackwell CUDA-ядра поставляются внутри wheel-пакета `torch cu128` (через `--index-url https://download.pytorch.org/whl/cu128`) и не зависят от системного CUDA Toolkit в `PATH` — обновление PyTorch выполняется автоматически при установке (см. 3.2.1).

#### Автономный оффлайн-запуск и защита от зависаний pip (`--skip-install` Guard)
- **Проблема**: В чистом изолированном окружении (`get_clean_forge_env`) сброс сетевых прокси блокирует доступ `pip` к внешним индексам `pypi.org` (что критически необходимо для защиты локальных HTTP-сокетов Gradio/Uvicorn). Если Forge запускается без флага `--skip-install`, фаза `prepare_environment()` в `modules/launch_utils.py` выполняет `run_pip("install clip==1.0")`, пытается разрешить `tqdm` через интернет, зависает по таймауту `ReadTimeoutError` (15 с x 5 попыток) и процесс падает с `exit code: 1`.
- **Динамический локатор Python (`find_forge_python`)**:
  - Каскадно обнаруживает интерпретатор целевого Forge: парсит директиву `set PYTHON=` в bat-файлах с раскрытием bat-переменных (`%~dp0`, `%ROOT%`, `%BASE_DIR%`, `%SYSTEM%`, `%FORGE%`), сканирует каталоги `system/python/python.exe`, `python/python.exe`, `venv/Scripts/python.exe` и подкаталоги 1-го уровня корня Forge.
- **Предстартовый аудит готовности (`check_forge_environment_ready`)**:
  - Выполняет быструю ($< 0.2$ с) проверку наличия обязательных библиотек (`clip`, `tqdm`, `ftfy`, `regex`, `torch`, `torchvision`) через `importlib.util.find_spec` в изолированном подпроцессе под управлением `get_clean_forge_env()` с жестким таймаутом `3.0` с (без импорта тяжелых весов).
  - Предусматривает резервный файловый анализ директорий `site-packages` (для сред тестирования и бестелесных mock-окружений).
  - **Проверка Blackwell (`sm_120`)**: для GPU с `compute_cap >= 10.0` / RTX 50xx (или при явном `require_blackwell_sm120=True`) дополнительно запускается подпроцесс `torch.cuda.get_arch_list()`. Если `"sm_120"` отсутствует в списке архитектур (например, `torch 2.3.1/cu121`), окружение считается неготовым: возвращается `ready=False`, `missing=["torch(cu128/sm_120)"]`, и `resolve_forge_startup_flags()` **не добавляет** `--skip-install`.
- **Автоматическая инжекция `--skip-install`**:
  - Если окружение укомплектовано, `services/art_director/vram_policy.py` (`resolve_forge_startup_flags`) автоматически включает флаг `--skip-install` в параметры запуска и `COMMANDLINE_ARGS` (с дедупликацией относительно пользовательских `extra_args`). `ProcessManager` логирует статус `🛡️ Автономный запуск Forge: --skip-install включен`, и `launch.py` стартует мгновенно в 100% оффлайн-режиме без обращения к `pypi.org`.
  - Если библиотеки реально отсутствуют, `--skip-install` опускается, в лог пишется предупреждение `⚠️ Запуск Forge БЕЗ --skip-install`, а при крахе процесса (код 1) в текст ошибки включаются имена конкретных отсутствующих пакетов.
- **Шаблоны лаунчеров и защита fallback-запуска**:
  - В генераторе лаунчера `services/forge_downloader.py` (`create_forge_launcher_bat`) и в дистрибутивном скрипте `forge_launcher.bat` флаг `--skip-install` добавлен в `FALLBACK_ARGS`, гарантируя офлайн-запуск Forge даже при ручном запуске пользователем через Проводник без аргументов.
- **Сетевая защита pip при штатной установке (`environment_doctor.py`, `install.bat`)**:
  - Там, где `pip install` вызывается санкционированно (при первичной установке NeonRoute или лечении зависимостей через `EnvironmentDoctor`), во все команды добавлены параметры `--default-timeout 60 --retries 3` для устойчивости к медленному интернет-соединению.

#### Двухфакторная верификация доступности (L4 TCP + L7 HTTP Handshake)
- Функция `verify_forge_http_handshake(host="127.0.0.1", port=7860, timeout=0.8) -> bool` на базе стандартной библиотеки `urllib.request` выполняет легковесный GET-запрос к эндпоинту `/sdapi/v1/options` с заголовком `User-Agent: NeonRoute-Handshake/1.0`.
- Возвращает `True` строго при получении HTTP-статуса `200 OK`. При `404` или `502` возвращается `False`, предотвращая ложное распознавание посторонних локальных сервисов.

#### Управление процессами и таймаутами запуска (`services/process_manager.py`)
- В методах `_run_forge_stop` и `shutdown_all` фильтрация процессов `psutil` выполняется строго по полному нормализованному пути рабочей папки (`forge_dir_str in cmd_str`), исключая случайное завершение редакторов кода или терминалов.
- При наступлении таймаута ожидания готовности Forge (`start_forge_process`) дерево процессов грациозно останавливается через `kill_process_tree()`, закрывается файловый дескриптор `_forge_log_file` и сбрасывается ссылка на процесс, не снижая строгости критерия HTTP 200 на `/sdapi/v1/options`.

### 3.2.1. Встроенный загрузчик и конвейер автоустановки Forge, DreamShaper 8 и ADetailer (`services/forge_downloader.py`)

Для исключения ручной настройки визуального движка пользователем внедрена подсистема автономной установки полного стека SD WebUI Forge:

```mermaid
flowchart TD
    subgraph Spec ["1. Аппаратный резолвер (resolve_forge_hardware_spec)"]
        HW["LayerBudgeter.detect_hardware_kv_profile()"] --> VENDOR{"NVIDIA && VRAM >= 3800 MB?"}
        VENDOR -- Нет --> UNSUPPORTED["supported = False (предупреждение в UI)"]
        VENDOR -- Да --> BLACKWELL{"CC >= 10.0 || RTX 50xx?"}
        BLACKWELL -- Да --> BW_FLAG["is_blackwell = True"]
        BW_FLAG --> BW_ASSET{"В GitHub Releases есть .7z с cu128+/torch27+/blackwell?"}
        BW_ASSET -- Да --> BW_PICK["forge_url = ассет cu128+, archive_filename из имени, cuda_tag=cu128"]
        BW_ASSET -- Нет --> BW_FALLBACK["Fallback cu121-архив + requires_torch_cu128_upgrade = True"]
        BLACKWELL -- Нет --> STD_NVIDIA["Стандартный профиль Turing/Ampere/Ada"]
        STD_NVIDIA --> GH_API["GitHub API /releases/latest -> webui_forge*.7z (fallback: latest cu121 URL)"]
    end

    subgraph Pipeline ["2. Установочный конвейер (install_forge_pipeline)"]
        SPACE{"Free Disk >= 12/14.5 GB?"} -- Нет --> ERR_SPACE["Ошибка: Недостаточно места на диске"]
        SPACE -- Да --> STAGE1["Этап 1: download_file (Forge 7z + Range/206 .part)"]
        STAGE1 --> ARCHIVE["Имя архива и .part из spec.archive_filename (не хардкод cu121)"]
        ARCHIVE --> STAGE2["Этап 2: существующий root? -> пропуск распаковки; иначе extract_7z_archive"]
        STAGE2 --> TORCH_CHECK["Blackwell: проверка sm_120 в system/python + автообновление torch через cu128"]
        TORCH_CHECK --> LAUNCHER["create_forge_launcher_bat(resolved_root)"]
        LAUNCHER --> PATCH["ForgePatcher.apply_patch (Best-effort)"]
        PATCH --> STAGE3["Этап 3: Загрузка ADetailer (face_yolov8m.pt + hand_yolov9c.pt)"]
        STAGE3 --> STAGE4["Этап 4: Скачивание DreamShaper 8 (~2.1 ГБ)"]
        STAGE4 --> ACTIVATE["data/art_director_models.json: dreamshaper_8 is_default = True"]
    end

    subgraph Worker ["3. Асинхронное управление (ForgeDownloadWorker)"]
        QTHREAD["QThread (parent=None)"] --> THROTTLE["Троттлинг сигналов 0.12 с + расчет MB/s"]
        THROTTLE --> UI_UPDATE["ForgeSettingsDialog: прогресс-бар, МБ и скорость"]
        SHUTDOWN["ShutdownWorker / dialog.closeEvent"] --> CANCEL["worker.cancel() (сохранение .part для докачки)"]
    end

    Spec --> Pipeline --> Worker
```

1. **Транспорт и докачка (`download_file`)**:
   - Единый с `LlamaDownloader` HTTP-транспорт с таймаутом 60 с, 3 ретраями и поддержкой докачки через `.part` (HTTP Range / 206 Partial Content).
   - При отмене пользователем (`cancel()`) файл `.part` не удаляется, позволяя продолжить скачивание с прерванного байта.
   - **Имя архива из спецификации**: `install_forge_pipeline()` использует `target_dir / spec.archive_filename` (и соответствующее `<archive>.part`), а не жёстко зашитое `webui_forge_cu121_torch231.7z`. Поле `ForgeInstallSpec.archive_filename` вычисляется из имени выбранного ассета (`Path(urlparse(forge_url).path).name`) с fallback на `webui_forge_cu121_torch231.7z`; `ForgeSettingsDialog` строит путь кнопки «Докачать» из того же `spec.archive_filename`.

2. **Выбор сборки под Blackwell (`sm_120`, RTX 50xx) в `resolve_forge_hardware_spec`**:
   - При `is_blackwell=True` (CC `>= 10.0` или имя GPU с `RTX 50` / `Blackwell`) GitHub Releases API опрашивается в первую очередь на ассеты `.7z` с `cu128`/`cu129`/`cu130`/`torch27`/`torch28`/`torch29`/`blackwell` в имени файла. Найденный ассет выбирается как `forge_url`, `archive_filename` берётся из его имени, `cuda_tag` определяется по имени (`cu128` и т.д.), `requires_torch_cu128_upgrade=False`.
   - Если официальный релиз отдаёт только базовый `webui_forge_cu121_torch231.7z` или GitHub API недоступен, возвращается fallback-URL cu121-архива и выставляется `requires_torch_cu128_upgrade=True`: пайплайн автоматически обновит PyTorch во встроенном Python Forge.
   - Для `is_blackwell=False` сохраняется прежний выбор: первый подходящий базовый `webui_forge*.7z` из релиза либо `FORGE_FALLBACK_URL`; `requires_torch_cu128_upgrade=False`.
   - `ForgeInstallSpec` расширен с обратной совместимостью: `archive_filename: str = "webui_forge_cu121_torch231.7z"`, `cuda_tag: str = "cu121"`, `requires_torch_cu128_upgrade: bool = False`.

3. **Проверка и автообновление torch для Blackwell в `install_forge_pipeline`**:
   - Перед переиспользованием уже распакованной сборки (`resolve_extracted_forge_root(target_dir)`) и после распаковки для Blackwell-спецификации выполняется `_ensure_blackwell_torch_for_root()`:
     - встроенный интерпретатор ищется через `find_forge_python(forge_root=resolved_root)` (`<root>/system/python/python.exe`);
     - проверяется `"sm_120" in torch.cuda.get_arch_list()` с фиксацией `torch.__version__` и `torch.version.cuda` (`_probe_forge_torch_sm120`);
     - если `sm_120` отсутствует или torch не импортируется — выполняется `pip install --upgrade torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu128` в этом же Python (`_upgrade_forge_torch_for_blackwell`), затем проверка повторяется;
     - при неудаче обновления установка не сообщает об успехе: возвращается `ok=False` с инструкцией для ручного `pip install ... --index-url .../cu128`;
     - для Blackwell отсутствие встроенного Python в корне считается ошибкой (нельзя молча пропустить непроверенную cu121-сборку).
   - Для `is_blackwell=False` проверка/обновление torch не выполняются.

4. **Каскадная 3-фазная распаковка (`extract_7z_archive`)**:
   - **Фаза 1 (нативная Win32):** Системный `tar.exe` (Windows 10 билд 17063+ / Windows 11 bsdtar с libarchive), выполняемый без всплывающего окна (`CREATE_NO_WINDOW`).
   - **Фаза 2 (системная утилита):** Поиск бинарников `7z.exe` / `7za.exe` в `PATH`, `C:\Program Files\7-Zip\` и `C:\Program Files (x86)\7-Zip\`.
   - **Фаза 3 (чистый Python fallback):** Библиотека `py7zr>=0.20.0`.
   - Если все методы завершились неудачно, архив сохраняется на диске со статусом `MANUAL_EXTRACT_REQUIRED`.

5. **Генерация безопасного лаунчера (`create_forge_launcher_bat`)**:
   - В корне `forge_root` генерируется `forge_launcher.bat`:
     ```bat
     @echo off
     set BASE_DIR=%~dp0
     set PATH=%BASE_DIR%system\python;%BASE_DIR%system\python\Scripts;%BASE_DIR%system\git\bin;%PATH%
     set FALLBACK_ARGS=--api --port 7860 --listen --cuda-malloc --opt-sdp-attention --no-download-sd-model --no-hashing --disable-nan-check --skip-install
     if "%~1"=="" (
         set COMMANDLINE_ARGS=%FALLBACK_ARGS%
     ) else (
         set COMMANDLINE_ARGS=
     )
     cd /d "%BASE_DIR%webui"
     python.exe launch.py %*
     ```
   - Решает критический конфликт официального дистрибутива Forge, где `run.bat` теряет аргументы `%*`, а `webui-user.bat` затирает `COMMANDLINE_ARGS=`. При передаче аргументов через `%*` переменная `COMMANDLINE_ARGS` принудительно очищается, исключая двойной проброс флагов в `launch.py` (`COMMANDLINE_ARGS` + `sys.argv`). При зачистке остаточных процессов Forge `ProcessManager._is_managed_forge_process()` использует нормализованные пути `FORGE_ROOT_DIR` и `FORGE_LAUNCHER_PATH` без жёстких строковых маркеров (`neyrogpd`).

6. **Автоматическая регистрация DreamShaper 8**:
   - При установке стартового чекпоинта `dreamshaper_8.safetensors` конвейер обновляет `data/art_director_models.json`, выставляя профилю `"dreamshaper_8"` признак `"is_default": True` и сбрасывая его у нескачанного `"model_sd15.safetensors"`. Это позволяет пользователю генерировать арты сразу после установки без ручного сканирования через `ModelsManagerDialog`.

7. **Валидация физических дисков и жизненный цикл `ForgeDownloadWorker`**:
   - **Защита от отсутствующего диска (`validate_or_fallback_forge_dir`, `get_default_forge_install_dir`)**: перед созданием папок и скачиванием выполняется валидация существования физического корня диска (`Path(target_dir).anchor`). Если целевой путь указывает на отсутствующий том (например, `D:\neyroGPD` при наличии только диска `C:`), предотвращается краш и ошибка `[WinError 3]` с автоматическим переводом на системный диск (`C:\sd-webui-forge` или `C:\neyroGPD`).
   - **Синглтон и изоляция потока**: `ForgeDownloadWorker` управляется как синглтон активного инстанса (`ForgeDownloadWorker.get_active_instance()`) с `parent=None`. Это гарантирует отсутствие гонок потоков при повторном нажатии кнопок, безопасное переподключение сигналов `progress_signal` и `finished_signal` при закрытии/переоткрытии `ForgeSettingsDialog`, а также исключает прямые обращения к виджетам из не-GUI потока.

### 3.2.2. Аудит, фиксация версий библиотек и патчинг Forge (`services/forge_patcher.py`)

Сервис `ForgePatcher` обеспечивает безопасность и стабильность взаимодействия NeonRoute с ядром SD WebUI Forge:

1. **Инспекция эталонного Forge и динамическая фиксация constraints**:
   - При проверке статуса библиотек (`check_libraries_pinned`) инспектируется наличие файла `neonroute_constraints.txt`.
   - Если файл ограничений пока отсутствует, сервис выполняет глубокую инспекцию метаданных директорий `.dist-info` в `site-packages` встроенного Python Forge (`check_site_packages_pinned`).
   - Если установленные версии пакетов уже соответствуют эталонным:
     - `fastapi == 0.104.1`
     - `starlette == 0.27.0`
     - `pydantic == 2.8.2`
     - `pydantic-core == 2.20.1`
     - `gradio == 4.40.0`
     - `gradio-client == 1.2.0`
     - `anyio == 3.7.1`
     - `typing-extensions == 4.16.0`
   - Сервис распознает окружение как полностью совместимое (эталонное) и автоматически генерирует локальный файл `neonroute_constraints.txt` в каталоге `webui` без принуждения пользователя к повторному накатыванию патча.
2. **Структурированный аудит-лог `[ForgePatcher]`**:
   - Каждая проверка статуса сопровождается подробным логированием с точным указанием версий библиотек, пути к `site-packages` и обнаруженных несовпадений, что исключает «слепую» диагностику.
   - Безопасное чтение атрибутов лаунчера через `getattr(x, 'config', None)` предотвращает сбои при нестандартных объектах конфигурации.
3. **Механизм подавления повторных предложений патча (`forge_patch_ignored_paths`)**:
   - В `DEFAULT_SETTINGS` (`utils/config_manager.py`) внедрен список `"forge_patch_ignored_paths": []`.
   - Пути нормализуются с учетом регистра и абсолютного разрешения для Windows через `os.path.normcase(os.path.abspath(str(path)))`.
   - В диалоге `ForgeSettingsDialog` размещен чекбокс «Больше не предлагать патч для этой папки». При его отметке директория вносится в список игнорирования, и диалог не навязывает применение патча при открытии, если пользователь сознательно использует собственную сборку.
4. **Обратимый откат изменений**:
   - Создание резервных копий в `.neonroute_backup/original/` перед внесением изменений.
   - Метод `revert_patch()` полностью восстанавливает исходные файлы `api.py`, `webui-user.bat`, удаляет `neonroute_constraints.txt` и возвращает окружение к исходному состоянию.

### 3.2.3. Каскадное динамическое разрешение ассетов и моделей (`services/asset_validator.py`)

Сервис `asset_validator.py` выполняет pre-flight валидацию наличия чекпоинтов SD, весов ADetailer и моделей апскейлеров ESRGAN:

1. **Ликвидация статического хардкода**:
   - Полностью устранены жесткая привязка к имени папки `webui_forge_cu121_torch231` и статический импорт `FORGE_ROOT_DIR`.
2. **Каскад динамического разрешения путей**:
   - **Корень Forge (`resolve_forge_root`)**: модуль-уровень `FORGE_ROOT_DIR` -> `config.FORGE_ROOT_DIR` -> `core.forge_locator.find_forge_root()` -> родительский каталог обнаруженного лаунчера.
   - **Лаунчер (`resolve_forge_launcher`)**: каскад кандидатов (`forge_launcher.bat`, `webui-user.bat`, `run.bat`, `launch.py`) с раскрытием NTFS Junctions через `.resolve()`.
   - **Каталог webui (`resolve_forge_webui_dir`)**: `forge_root / "webui"` -> резервный поиск `forge_root.glob("webui*")`.
   - **Чекпоинты SD (`resolve_sd_checkpoints_dir`)**: каскад флагов лаунчера (`--ckpt-dir` > `--models-dir` / `Stable-diffusion`) через `resolve_forge_models_directory`.
   - **Модели ADetailer (`resolve_adetailer_models_dir`)**: `--models-dir / adetailer` -> `forge_root / models / adetailer` -> `webui / models / adetailer`. При отсутствии локальных моделей статус `forge_ad_no_huggingface` определяет диагностический вердикт: при `False` (по умолчанию) система информирует о запланированной автодогрузке весов с Hugging Face при первом рендере, при `True` — предупреждает о мягкой деградации детекции.
   - **Апскейлеры ESRGAN (`resolve_esrgan_models_dir`)**: `--models-dir / ESRGAN` -> `forge_root / models / ESRGAN` -> `webui / models / ESRGAN`.

### 3.2.4. Архитектура настроек Forge и карточки оптимизации (`ForgeSettingsDialog`)

Диалог управления Forge (`ui/dialogs/forge_settings_dialog.py`) разделен на модульные карточки, центральной из которых является карточка оптимизации рантайма `card_opt` («Оптимизация VRAM и генерации»):

1. **Тройной контур управления параметрами**:
   - **«Квантомания» (`switch_fp8`)**: управляет ключом `forge_sdxl_fp8_enabled` (по умолчанию `True`). Переводит веса UNet SDXL в формат `fp8e4` через REST API Forge (`forge_unet_storage_dtype='fp8e4'`), высвобождая до 2.5 ГБ VRAM без потери качества рендера. В логах генерации `ArtDirector` и клиента `ForgeClient` статус отображается как `[Квантомания: ВКЛ (fp8e4) / ВЫКЛ]`.
   - **Запрет автоскачивания ADetailer (`switch_ad_no_hf`)**: управляет ключом `forge_ad_no_huggingface` (SSOT по умолчанию `True` в `DEFAULT_CONFIG` — только локальные веса). При активации (`True`) и подтверждённом наличии расширения `ADetailer` в сборке Forge (`has_forge_adetailer_extension` / `check_forge_adetailer_support`) передаёт флаг `--ad-no-huggingface` в аргументы запуска процесса Forge (изменение вступает в силу после перезапуска Forge); при отсутствии расширения флаг автоматически пропускается.
   - **Режим генерации иллюстраций (`segmented_art`)**: выбор между ручным рендером по кнопке в чате (`"manual"`) и сквозной фоновой генерацией сразу при получении промпта (`"auto"`).
   - **Калибровка порога `VAETile` (`services/art_director/vram_policy.py`)**: в режиме `FAST_KEEP_VRAM` для SDXL с активным `ADetailer` без `Hires.fix` принудительное включение `Never OOM Integrated` (`enable_vae_tiling=True`, `inf_mem=512 МБ`) срабатывает с порога `>= 1024×1024` (`1 048 576 px`). Стандартный портретный холст `896×1152` (`1 032 192 px`) декодируется без тайлинга VAE.
   - **Карточка автозагрузчика и Blackwell**: `_update_installer_ui()` получает `resolve_forge_hardware_spec(fetch_latest_url=False)`. Для Blackwell отображается выбранная сборка и статус автонастройки: при `requires_torch_cu128_upgrade=True` (fallback на `webui_forge_cu121_torch231.7z`) — «будет выполнено автоматическое обновление PyTorch до CUDA 12.8+ (sm_120) во встроенном Python Forge»; при выборе готового ассета `cu128+` — «сборка ... (CUDA 12.8+ / sm_120), совместима с Blackwell». Логика кнопки «Докачать» использует `self._hardware_spec.archive_filename` для поиска `.part`; онбординг (`ForgeOnboardingDialog`) сообщает, что NeonRoute автоматически подберёт/настроит сборку с поддержкой `sm_120`.
2. **Контракт мгновенного бесколлизионного сохранения (Zero-Click AutoSave)**:
   - Переключение тумблеров `switch_fp8` и `switch_ad_no_hf` мгновенно фиксирует изменения на диске через `ConfigManager.update_setting(key, value)` и обновляет in-memory словарь `parent_win.app_config` без необходимости нажатия кнопки «Сохранить». Изменения не теряются при закрытии диалога крестиком, клавишей Esc или кнопкой «Отмена».
   - Защита от паразитного дребезга: метод синхронизации UI `_sync_with_current_config()` изолирует установку начальных состояний тумблеров через `blockSignals(True) ... finally: blockSignals(False)`, предотвращая холостые операции ввода-вывода при каждом открытии окна.
   - Кнопка «Сохранить» сохраняет узкую валидационную ответственность за строковый путь `line_path` к корню Forge и обновление `server_config.ini`.

### 3.3. Защита от процессов-сирот через Windows Job Objects (`core/win32_job.py`)

- **Синглтон `Win32JobManager`**: реализован на чистом `ctypes` стандартной библиотеки Python (без сторонних зависимостей).
- **Флаг ядра `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE (0x2000)`**: настраивается через вызов Win32 API `SetInformationJobObject` с классом информации `JobObjectExtendedLimitInformation (9)`.
- **Автоматическая привязка**: дескрипторы `proc._handle` внешних рантаймов привязываются к объекту задания через `AssignProcessToJobObject`.
- **Аппаратная гарантия**: при закрытии NeonRoute (включая аварийное завершение процесса или сбой питания) ядро Windows мгновенно уничтожает все дочерние процессы `cmd.exe`, `python.exe` (Forge) и `llama-server.exe`.
- **Кроссплатформенная безопасность**: при `sys.platform != "win32"` модуль плавно деградирует (возвращает `False` без выброса необработанных исключений).

---

## 4. Арбитраж ресурсов и бюджетирование памяти (VRAM & Memory Management)

### 4.1. Модель разделения 8 ГБ VRAM

Видеопамять объемом 8192 МБ делится между компонентами системы по математической модели бюджетирования:

| Сегмент памяти | Объем (МБ) | Назначение |
| :--- | :---: | :--- |
| **Total VRAM Budget** | 8192 | Полный физический объем видеопамяти NVIDIA GeForce RTX 4060 / RTX 5050 Laptop GPU |
| **OS Reserve (dGPU)** | 700 | Резерв Windows DWM / Desktop Rendering для первичного дисплея |
| **OS Reserve (iGPU)** | 150 | Резерв в режиме `PURE COMPUTE` (дисплей подключен к интегрированному видеоядру) |
| **Forge VRAM Reserve** | 450 | Неснижаемый контекст PyTorch CUDA для SD WebUI Forge |
| **Safety Margin VRAM** | 170 | Буфер предотвращения срабатывания Windows TDR (таймаут видеодрайвера) |
| **Emergency VRAM Limit** | 150 | Порог экстренной остановки инференса при опасном исчерпании VRAM |
| **Usable VRAM (Active Model)** | ~6742–7292 | Полезный бюджет для квантов LLM либо диффузионного чекпоинта |

### 4.2. Централизованный арбитр `VRAMArbiter`

Синглтон `services.vram_arbiter.VRAMArbiter` управляет эксклюзивным владением графическим процессором через состояние `GPUOwner` (`NONE`, `LLM`, `DIFFUSION`):

```mermaid
sequenceDiagram
    autonumber
    participant UI as Presentation Layer (MainWindow)
    participant HW as HardwareEngineMixin
    participant VA as VRAMArbiter
    participant TQ as TaskQueueWorker
    participant PM as ProcessManager
    participant FC as ForgeClient
    participant LM as llama-server / LM Studio

    Note over UI,LM: Фаза 1: Проверка доступности (Anti-Thrashing Guard)
    UI->>HW: _on_scene_art_requested(prompt, seed, ...)
    HW->>HW: _is_forge_available() (L4 Socket + L7 Handshake)
    alt Forge оффлайн / Handshake failed
        HW-->>UI: Отклонить запрос, сохранить модель LLM в VRAM (0 ms thrashing)
    else Forge готов (HTTP 200)
        Note over UI,LM: Фаза 2: Вытеснение LLM и захват GPU диффузией
        HW->>VA: release_llm_for_diffusion()
        VA->>LM: Выгрузка активной модели LLM из памяти GPU (с проверкой ответа)
        VA->>VA: set_owner(GPUOwner.DIFFUSION)
        HW->>TQ: enqueue(task: TASK_GENERATE_ART, priority=HIGH)
        Note over UI,LM: Фаза 3: Диффузионный рендеринг кадра
        TQ->>FC: POST /sdapi/v1/txt2img (deepcopy payload, SDXL / SD 1.5 + ADetailer)
        FC-->>TQ: base64 изображения кадра
        TQ-->>UI: art_task_completed (отображение в чате)
        Note over UI,LM: Фаза 4: Освобождение GPU и восстановление LLM
        HW->>VA: release_diffusion_for_llm()
        VA->>FC: POST /sdapi/v1/unload-checkpoint (очистка VRAM)
        VA->>VA: set_owner(GPUOwner.LLM)
        HW->>PM: _reload_active_lms_model_async()
        PM->>LM: Фоновая загрузка весов LLM обратно в VRAM
    end
```

### 4.3. Защита от паразитного VRAM Thrashing

На системах с 8 ГБ VRAM холостой цикл «выгрузить LLM -> упасть на оффлайн Forge -> загрузить LLM обратно» приводил к потере 15–30 секунд и сильной деградации отзывчивости GUI.
В `ui/controllers/hardware_engine.py` внедрен строгий Guard доступности:
- В методах `_scene_art_pipeline`, `_on_scene_art_requested`, `_generate_scene_art_async`, `_enqueue_image_task` и `_enqueue_direct_image_task` перед вызовом `release_llm_for_diffusion()` выполняется неблокирующая проверка:
  `ProcessManager.is_forge_running()` и `ForgeClient.get_instance().is_server_ready(timeout=0.3)`.
- Если сервер Forge оффлайн, не сконфигурирован или не прошел двухфакторный хэндшейк, выгрузка LLM из VRAM **категорически блокируется**. Запрос мягко отклоняется с уведомлением пользователя, видеопамять остается стабильной.

### 4.4. Адаптивная политика оффлоада VRAM и защита Host RAM (`vram_policy` + `ForgeClient`)

Вместо жёсткой блокировки в оффлоад на $\le 8$ ГБ система динамически подбирает политику памяти для каждого кадра через `services/art_director/vram_policy.py`, `services/process_manager.py`, `services/art_director/director.py` и `services/forge_client.py`:
1. **Стартовые флаги Forge (`resolve_forge_startup_flags`)**:
   - Принудительный `--always-offload-from-vram` при старте добавляется **только** при `total_vram_gb < 6.0`. На системах с $\ge 6$ ГБ VRAM стартовый оффлоад снят.
   - **Автономный оффлайн-запуск (`--skip-install`)**: автоматический аудит окружения через `check_forge_environment_ready(python_exe, forge_root, launcher_path)`. При наличии обязательных пакетов (`clip`, `tqdm`, `ftfy`, `regex`, `torch`, `torchvision`) флаг `--skip-install` инжектируется в команду запуска и `COMMANDLINE_ARGS` (с дедупликацией относительно `extra_args`), обеспечивая 100% автономный офлайн-старт без зависаний `launch.py` на `pypi.org`. На Blackwell (CC `>= 10.0` / RTX 50xx) дополнительно требуется `sm_120` в `torch.cuda.get_arch_list()`; при его отсутствии аудит возвращает `missing=["torch(cu128/sm_120)"]`, `--skip-install` не добавляется, логируется сопутствующее предупреждение. При отсутствии пакетов флаг не добавляется, логируется предупреждение и формируется детальная диагностика недостающих зависимостей.
   - **Динамическое управление флагом `--ad-no-huggingface` и дедупликация аргументов**: управляется через `ConfigManager` (`"forge_ad_no_huggingface"`, по умолчанию **ВКЛ (`True`)** в `DEFAULT_CONFIG`). Перед добавлением `--ad-no-huggingface` выполняется проверка `check_forge_adetailer_support()` (`has_forge_adetailer_extension()` в `core/forge_locator.py` по `extensions`, `extensions-builtin` и `modules/cmd_args.py` с раскрытием NTFS Junctions). Если расширение ADetailer отсутствует, флаг пропускается во избежание падения `launch.py` с кодом `2`; весь итоговый список флагов `resolve_forge_startup_flags()` проходит финальную упорядоченную дедупликацию.
   - **Динамическое управление `--skip-torch-cuda-test` по отпечатку**: флаг больше не добавляется безусловно и не зашит в `FALLBACK_ARGS` батника. `resolve_forge_startup_flags(skip_torch_cuda_test=...)` включает его **только** при наличии записи `cuda_test` со `status == "verified"` в `data/forge_capabilities.json`, непустом `driver` (NVML `nvmlSystemGetDriverVersion()` → fallback `nvidia-smi`, иначе флаг не ставится), полном `environ_side` (stat `torch/__init__.py` + `torch-*.dist-info` + строка `Version:` из `METADATA`) и совпадении отпечатка `driver + env + build`. Отпечаток считается лёгким (`compute_forge_cuda_env_fingerprint`, без тяжёлых подпроцессов). Успешный `server_ready` (handshake `/sdapi/v1/options`) фиксирует `verified`; падение/таймаут/исключение при включённом флаге сбрасывают запись в `invalid` и выполняют однократный перезапуск без флага (`_no_skip_cuda_test_retry=True`), а runtime-ошибка `CUDA error` / `no kernel image` в `ForgeClient` также сбрасывает запись в `invalid`. Запись `cuda_test` хранится в том же `forge_capabilities.json` и защищена от гонок read-modify-write общим `threading.Lock`.
   - **Диагностическое логирование флагов**: `ProcessManager` и `ForgeClient` логируют полный статус флагов (`ad_no_huggingface={status}`), при этом при выключенном состоянии выводится явное уведомление о доступности онлайн-загрузки с Hugging Face.
   - **Динамическое управление точностью VAE**: через `LayerBudgeter.detect_hardware_kv_profile()` определяется архитектура GPU. Для NVIDIA GPU с `compute_cap >= (8, 0)` (RTX 30xx/40xx/50xx, архитектуры Ampere, Ada, Blackwell) передаётся флаг `"--vae-in-bf16"` (убирая легаси `--no-half-vae` и `--vae-in-fp32`), что обеспечивает нативный инференс VAE в bfloat16 и экономит до 300+ МБ VRAM без риска NaN-артефактов. Для GPU с `compute_cap < (8, 0)` или не-NVIDIA сохраняется безопасная пара `["--no-half-vae", "--vae-in-fp32"]`.
   - `should_enable_pin_shared_memory()` отключает `--pin-shared-memory` при дефиците свободной ОЗУ (порог $7500$ МБ при активной LLM, $6000$ МБ без неё или $< 9000$ МБ при отключённом `forge_sdxl_fp8_enabled` на $\le 16.5$ ГБ RAM; $< 4096$ МБ на $> 16.5$ ГБ RAM), предотвращая Host RAM OOM от page-locked буферов.
2. **Трёхуровневый планировщик кадра (`resolve_forge_offload_policy`) и адаптивный VAE Tiling**:
   - Оценка веса чекпоинта на диске (`resolve_checkpoint_file_size_mb`, `estimate_active_model_weights_mb`) + буферы базового холста, Hires.fix, ADetailer (`Face` / `Face+Hands`) и адаптеров LoRA (`LORA_ADAPTER_WEIGHT_MB = 120`), с кэшированием аппаратного бюджета GPU в `resolve_hardware_vram_budget()` (`TTL = 5.0` с).
   - **`FAST_KEEP_VRAM`** (`always_offload=False`): SD 1.5 (даже с Hires+ADetailer, пик $< 5$ ГБ) и SDXL FP8 на 8 ГБ без Hires. Для SDXL с ADetailer при холсте $\ge 960 \times 960$ или Hires принудительно выставляются `enable_vae_tiling=True` и `inference_memory_mb=512`, исключая вытеснение UNet/CLIP на пике декодирования VAE перед ADetailer.
   - **`SMART_SWAP`** (`always_offload=False`, `inference_memory_mb` `1152–1536`): пограничный бюджет (например, SDXL FP8 с Hires+ADetailer или чистая SDXL FP16 без Hires/AD).
   - **`STAGE_OFFLOAD`** (`always_offload=True`): тяжёлые связки SDXL FP16 с Hires/ADetailer или малые GPU (`VRAM <= 6144` МБ / жёсткий лимит свободной VRAM).
   - **Адаптивный порог VAE Tiling**: для SDXL включается при $\ge 1024$ px или `STAGE_OFFLOAD`; для SD 1.5 принудительный VAE Tiling отключен для стандартных портретов $\le 1.3\text{M}$ px (напр. 704x1088) во избежание сбоев точности, и активируется только при кадрах $> 1.3\text{M}$ px или VRAM $\le 6$ ГБ.
3. **Обратная формула бюджета Hires.fix (`calculate_max_hires_canvas_area` и `resolve_safe_hires_scale`)**:
   - Ликвидирован хардкод эвристических констант `K_ARCH_SD15` / `K_ARCH_SDXL`. Потолок площади вычисляется строго обратно пиковому потреблению:
     $$\text{free\_for\_hr\_mb} = \text{target\_budget\_mb} - (\text{total\_weights\_mb} + \text{base\_canvas\_mb} + \text{upscaler\_mb} + \text{ad\_stage\_mb})$$
     $$\text{max\_area} = \mathrm{int}\left(\frac{\text{free\_for\_hr\_mb}}{\text{cost\_per\_mpix}} \times 1\,000\,000\right)$$
   - Модульные константы стоимости: SD 1.5 (420 МБ fixed, 350 МБ/Mpix base, 520 МБ/Mpix Hires), SDXL (520 МБ fixed, 380 МБ/Mpix base, 700 МБ/Mpix Hires), `VAE_TILING_FACTOR = 0.65`.
   - Адаптивный спуск масштаба `resolve_safe_hires_scale()` (сетка от запрошенного масштаба вниз до 1.15): для SD 1.5 запросы 1.5x и 2.0x не срезаются, для SDXL FP8 на 8 ГБ запрос 1.50x безопасно адаптируется до 1.25x в режиме `SMART_SWAP`.
   - Безопасные дефолты: fallback апскейлера для SDXL — `"Latent"` (0 МБ оверхеда), на GPU $\le 8.5$ ГБ размер инпейнта ADetailer для SDXL ограничен 512 px.
4. **Динамический расчёт шагов второго прохода (`resolve_hires_second_pass_steps`)**:
   - Вместо жесткого хардкода 14/15 шагов число шагов вычисляется от `base_steps` и `denoising_strength` при сохранении приоритета за явным значением из профиля модели (`configured_steps > 0`).
   - Для быстрых моделей ($\le 10$ базовых шагов): $\max(4, \min(10, \text{base\_steps}))$; для стандартных моделей: $\min(22, \max(0.60 \times \text{base\_steps}, \lceil 3.0 / \text{denoise} \rceil))$.
   - **Защита контракта Hires.fix (`hr_additional_modules`)**: при активном `enable_hr=True` в payload `/sdapi/v1/txt2img` передаётся `"hr_additional_modules": []` (пустой список). Это предотвращает падение ядра Forge на втором проходе (`modules/processing.py:1405`, `'Use same choices' not in self.hr_additional_modules`) с ошибкой `TypeError: argument of type 'NoneType' is not iterable`, возникающей из-за дефолта `None` в Pydantic-схеме Forge. При отключённом Hires.fix (`enable_hr=False`) или аварийных ретраях ключ удаляется из payload.
5. **Синхронизация контракта с Forge (`/sdapi/v1/free-vram`)**:
   - В `ForgeClient.text_to_image` отслеживается пара `(always_offload, inference_memory_mb)`: любое изменение хотя бы одного параметра (включая смену резерва при неизменном `always_offload=False`) отправляет обновление в `/sdapi/v1/free-vram`.
   - При первом входе в `STAGE_OFFLOAD`, понижении из `FAST_KEEP_VRAM`/`SMART_SWAP` или дефиците RAM (`host_ram_starved`) передаётся `unload_models=True` для очистки прежних хвостов VRAM.
   - При активном решении планировщика `enable_vae_tiling=True` (обязательно для `STAGE_OFFLOAD`, GPU $\le 6144$ МБ, SDXL `>= 960x960` + ADetailer и Hires $\ge 1024$ px) передаётся аргумент скрипта `"Never OOM Integrated"` (`alwayson_scripts["Never OOM Integrated"]["args"] = [False, True]` при его наличии в `/sdapi/v1/scripts` через `has_script()`). Запрещена подстановка невалидных ключей `forge_vae_tiling` и `sd_vae_tile` в `override_settings` или корень payload (вызывающих `KeyError` в `Options.set()` Forge). При переходе на генерацию без тайлинга передаётся аргумент `[False, False]`, сбрасывающий `VAE_ALWAYS_TILED` в ядре Forge.
6. **Host RAM Starvation Guard и ликвидация состояния гонки при выгрузке**:
   - При `total_ram_mb <= 6144` или `available_ram_mb <= 2500` на профилях SDXL с `total_vram_mb <= 6144` `ArtDirector._log_vram_planner_passport()` и `ForgeClient.text_to_image()` форсируют `forge_unet_storage_dtype="fp8e4"`, отключают `Hires.fix` (`force_disable_hr`) и обрезают второй слот ADetailer (`disable_secondary_adetailer`).
   - На системах с `total_ram <= 16.5` ГБ методы `ensure_system_options()` и `set_model()` в `ForgeClient` гарантируют установку `sd_checkpoint_cache = 0` и `sd_checkpoints_limit = 1`, предотвращая удержание старых моделей в системной ОЗУ.
   - В `ForgeClient._wait_for_vram_clear()` порог готовности масштабируется под размер GPU: `min(3800, max(512, int(total_vram_mb * 0.65)))`.
   - **Race Condition Unload Guard**:
     - На экземпляр `ForgeClient` добавлен мьютекс `self._unload_lock = threading.Lock()`, исключающий параллельные вызовы выгрузки из разных потоков приложения.
     - Таймаут `POST /sdapi/v1/unload-checkpoint` увеличен с 5.0 до 18.0 с, устраняя ложные таймауты при переносе 6.7 ГБ весов SDXL по PCIe в системную память.
     - При возникновении `ReadTimeout` конкурирующий `POST /sdapi/v1/free-vram` не отправляется немедленно — выдерживается пауза 1.0 с для завершения серверной операции, после чего выполняется `free_vram` с таймаутом 10.0 с.
     - В блоке `finally:` метода `text_to_image()` время ожидания закрытия потока прогресса увеличено до 1.5 с (`poller_thread.join(timeout=1.5)`), гарантируя закрытие сокета `/progress` до старта выгрузки.
     - В `HardwareEngineMixin._finalize_forge_generation()` передаётся `force=not getattr(self.forge_client, "_checkpoint_unloaded", False)`, пропуская дублирующий вызов выгрузки при уже очищенной VRAM.

### 4.5. Математическая модель `LayerBudgeter` (`services/layer_budgeter.py`)

Перед запуском `llama-server.exe` модуль `LayerBudgeter` вычисляет безопасное число слоев оффлоада (`-ngl`), исключающее вытеснение тензоров в Shared System RAM драйвером Windows WDDM:
1. **Детекция топологии и динамический опрос VRAM**:
   - Топология дисплея: проверка `nvmlDeviceGetDisplayActive` и процессов `dwm.exe` возвращает `(is_pure_compute, os_reserve_mb)` (150 МБ для `PURE COMPUTE`, 700 МБ для `PRIMARY DISPLAY`).
   - Фактический опрос занятой видеопамяти через NVML (`get_current_used_vram_mb()`): в режиме арбитража (`is_arbiter_managed=True`) эффективный резерв ОС расширяется с учётом фоновых аллокаций:
     $$\text{Effective\_OS\_Reserve} = \max(\text{OS\_Reserve},\, \lceil\text{Used\_VRAM}\rceil)$$
2. **Калиброванная формула полезной видеопамяти под WDDM**:
   $$\text{Usable\_VRAM} = \text{Total\_VRAM} - \text{Effective\_OS\_Reserve} - \text{Forge\_Reserve} - \text{Safety\_Margin} - \text{KV\_Cache} - \text{Compute\_Buffer}$$
   - **Forge Reserve**: вычитается `450 МБ` в автономном режиме (`is_arbiter_managed=False`) и строго `0 МБ` при активном арбитре (`is_arbiter_managed=True`), гарантирующем взаимное исключение.
   - **Safety Margin (WDDM Headroom)**: `SAFETY_MARGIN_VRAM_MB = 170 МБ` (+ `frag_margin` при `is_arbiter_managed=True`). Базовый буфер 170 МБ предотвращает скачки аллокаций драйвера WDDM и вытеснение тензоров в PCIe Shared Memory.
   - **Динамический Fragmentation Margin**: при недавней работе Forge ($t < 8.0$ с) запас `frag_margin = 180 МБ` начисляется только если `used_vram <= 400.0 МБ` (когда след Forge ещё не проявился в NVML); при `used_vram > 400.0 МБ` резидентный контекст процесса Forge (~345 МБ) уже вычтен в `Effective_OS_Reserve`, поэтому `frag_margin = 0 МБ` во избежание двойного штрафа.
   - **Аналитический KV-кэш (`estimate_kv_cache_mb`)**: при наличии размерностей голов в GGUF рассчитывается точный физический размер с 15% CUDA-буфером на выравнивание памяти с поддержкой раздельных типов квантования Key и Value:
     $$\text{Bytes\_Per\_Token\_Per\_Layer} = \text{Head\_Count\_KV} \times (\text{Key\_Length} \times \text{Type\_Bytes\_K} + \text{Value\_Length} \times \text{Type\_Bytes\_V}) \times 1.15$$
     (где `Type_Bytes`: `0.5625` для `q4_0`, `1.0625` для `q8_0`, `2.0` для `f16`). Для асимметричной пары `q8_0_q4_0` эффективный размер составляет 1.625 байт на измерение (экономия 25–30% VRAM по сравнению с симметричным `q8_0` при сохранении точности матрицы внимания). Для гибридных SWA-архитектур (Gemma 3/4) списочные поля усредняются по слоям и учитывается эффективное число токенов локальных слоёв с окном $\min(\text{ctx}, \text{sliding\_window} + 512)$ и глобальных слоёв с полным контекстом. Для гибридных рекуррентных архитектур (Qwen 3.5 / `qwen35`, ключ `full_attention_interval > 1`) в послойном расчёте пропускаются линейные SSM/DeltaNet-слои, учитывая KV-кэш только для слоёв с полноценным attention (`(i + 1) % full_attention_interval == 0`). При отсутствии размерностей голов действует надёжный fallback: ~64 КБ/токен для `q8_0`, ~36 КБ/токен для `q4`, ~128 КБ/токен для `f16`. Для SWA-моделей отдельный метод `estimate_swa_checkpoint_max_mb(...)` рассчитывает максимальный суммарный объём context checkpoint'ов, которые llama-server может дописать в дамп слота (снимок SWA-KV на окно, до `ceil(ctx / checkpoint_min_step) + 1` штук); он используется только в guard восстановления слота и не входит в расчёт VRAM-бюджета модели.
   - **Аналитический Compute & Logits Buffer**: буфер тензоров вычислений графа и выходного тензора логитов, вычисляемый от реального физического микробатча `ubatch` (`DEFAULT_LLAMA_UBATCH_SIZE = 256`, логический батч `DEFAULT_LLAMA_BATCH_SIZE = 512`) и размера словаря модели `vocab_size`:
     $$\text{Logits\_MB} = \left\lceil \frac{\text{ubatch\_size} \times \text{vocab\_size} \times 4}{1024^2} \right\rceil$$
     $$\text{Base\_Graph\_MB} = 100 \text{ (при model\_size} < 5000\text{ МБ) } \mid 140 \text{ (при } \ge 5000\text{ МБ)}$$
     $$\text{Compute\_Buffer} = \text{Base\_Graph\_MB} + \text{Logits\_MB}$$
     Примеры: Llama 2/3 (Vocab 32K) -> $140 + 32 = 172\text{ МБ}$; Qwen 2.5 (Vocab 152K) -> $140 + 149 = 289\text{ МБ}$; Gemma 4 (Vocab 262K) -> $140 + 256 = 396\text{ МБ}$. Флаги `-b <batch_size>` и `-ub <ubatch_size>` явно передаются в CLI запуска `llama-server` с соблюдением инварианта $\text{batch\_size} \ge \text{ubatch\_size}$.
3. **Бинарный парсинг GGUF-заголовков и анатомия весов**:
   - Чтение метаданных `_parse_gguf_header` с сохранением длины массива (`metadata[f"{key}.count"] = int(arr_len)`) непосредственно при чтении дескриптора типа `9` (`ARRAY`), что обеспечивает корректное определение размера словаря (`262 144` токена у Gemma 4) даже при переполнении 64 КБ буфера заголовка токенами `tokenizer.ggml.tokens`.
   - Чтение таблицы `tensor_info` (смещения `offset` и типы `ggml_type` всех тензоров): позволяет вычислять точный размер `base_overhead_mb` (тензоры вне `blk.*`) и `blocks_weight_mb` (тензоры `blk.*`) без эвристики, а также определять нестандартные форматы квантования (`ggml_type >= 100`, например `143` для `PTQ1_0`) через `detect_required_server_profile()`. При неполном заголовке сохраняется безопасный fallback на `0.20 / 0.80`.
   - Автоматическая инвалидация устаревших записей в `models_cache.json` по `CURRENT_CACHE_SCHEMA_VERSION = 5` (при отсутствии `vocab_size` или смене версии схемы).
4. **Физический предохранитель гистерезиса и нормализация NGL**:
   - Нормализация NGL: дельта $\Delta \text{ngl} = |\min(\text{calc\_ngl}, \text{layers}) - \min(\text{prev\_ngl}, \text{layers})|$ устраняет ложный пробой зоны нечувствительности при NGL=99 ($|45 - 99| = 54 > 3$).
   - Переиспользование предыдущего `current_running_ngl` при $\Delta \text{ngl} \le 3$ допускается только при условии физической проходимости (`can_apply_hysteresis`): гистерезис строго блокируется, если доступный бюджет слоёв меньше запрошенного числа или если запрашивается полный оффлоад (`NGL >= total_layers`), на который не хватает видеопамяти (без допуска дефицита).
5. **Барьер синхронизации VRAM (Forge $\rightarrow$ LLM)**:
   - При переключении с диффузии на язык `VRAMArbiter.release_diffusion_for_llm(force=True)` выполняет принудительный сброс контекста Forge через `ForgeClient.free_vram(force=True)` в обход кэша `_checkpoint_unloaded`.
   - Ожидание стабилизации видеопамяти `_wait_for_vram_stabilization()` (опрос NVML с шагом `0.1` с до `2.5` с, окно удержания `0.6` с, критерий: $\text{Used\_VRAM} < 1500\text{ МБ}$ и $\Delta < 15\text{ МБ}$) в `prepare_for_task()` / `_release_forge_vram(..., was_diffusion=...)` выполняется **только** при реальном переходе `GPUOwner.DIFFUSION -> GPUOwner.LLM` или при активном сервере Forge (`is_ready=True`). При переходе `GPUOwner.NONE -> GPUOwner.LLM` с неактивным Forge ожидание пропускается, исключая ложный таймаут 2.5 с при уже загруженной в VRAM LLM.
6. **Pre-flight RAM Guard & Жизненный цикл процессов**:
   - При частичном оффлоаде на CPU проверяется свободная системная ОЗУ с запасом 1024–1500 МБ для ОС; при полном GPU-оффлоаде (`CPU слои == 0`) буфер `CUDA_HOST_PINNED_RAM_MB` (`400 МБ`) закладывается только при `available_ram_mb >= 4096 МБ` (ниже порога `ProcessManager` выставляет `GGML_CUDA_NO_PINNED=1`), а `SLOT_RESTORE_HEADROOM_MB` (`600 МБ`) — только при наличии на диске `data/kv_slots/slot_metadata.json`.
   - Исключение «зомби-NGL» и привязка к модели: при диффузионной выгрузке `ProcessManager` сохраняет `_evicted_for_forge_ngl = min(ngl, total_layers)` и `_evicted_for_forge_model`. При возврате LLM проверяется совпадение модели (сброс в `None` при смене модели пользователем), что исключает ошибочный перенос NGL на другую архитектуру. Реальный NGL передаётся в `LMStudioClient` для прозрачного логирования (`GPU layers: 48/48` или `GPU layers: 99 (all layers)`).
7. **Адаптивный подбор контекстного окна (`resolve_model_adaptive_context`, `get_effective_model_context`)**:
   - В `parse_gguf_metadata` извлекается число параметров `params_billions` (из `general.size_label`, имени файла или размера весов).
   - Для каждой модели задаётся потолок здравого смысла `tier_cap` (`<= 4.5B -> 12288`, `<= 9.5B -> 20480`, `<= 15.0B -> 32768`, `> 15.0B -> 65536`), а итоговый потолок ограничен $\min(28672,\, \text{native\_ctx},\, \text{tier\_cap})$.
   - Бинарный поиск с шагом `512` (от `4096` до потолка) через `calculate_layer_offload(..., silent=True)` подбирает максимальный `recommended_ctx` с приоритетами: (1) `0` слоёв в RAM, (2) допуск `<= 2` слоёв в RAM, (3) максимум при `can_run=True` (fallback `4096`).
   - Расчёт учитывает резидентный CUDA-контекст SD Forge (`FORGE_RESIDENT_CUDA_MB = 550 МБ`) и пиковый резерв графа вычислений `_get_eval_margin_mb` (`+450 МБ` для `>= 20B`, `+100 МБ` для `>= 10B`, `0 МБ` для `< 10B`).
   - Результат и отпечаток железа `adaptive_ctx_hw` (`vram_total_mb`, `ram_total_mb`, `kv_cache_type`, `os_reserve_mb`, `forge_resident_mb`, `eval_margin_v1`) кэшируются в `data/models_cache.json` и пересчитываются только при смене железа или `kv_cache_type`.
   - Единый SSOT-резолвер `get_effective_model_context(model_path)` возвращает ручной оверрайд из `config.json -> model_context_overrides` (с ограничением сверху по `native_ctx`), если он задан, иначе `recommended_ctx`, с диагностическим логированием `[AdaptiveCtx]`.

---

## 5. Презентационный слой и взаимодействие (UI, EventBus & Dialogs)

### 5.1. Архитектура MainWindow и шина событий (EventBus)

Главное окно `ui/main_window.py` спроектировано на базе `qframelesswindow.FramelessMainWindow` с композицией из 14 специализированных миксинов контроллеров, выделенных презентеров и единого контекста интерфейса `UIContext`:

```mermaid
classDiagram
    class FramelessMainWindow
    class UIContext {
        +main_window: MainWindow
        +active_session_id: str
        +current_mode: str
        +active_character: CharacterCard
        +is_generating: bool
        +set_active_session(session_id)
        +update_turn_state(turn_id, state)
    }
    class WindowStateMixin {
        +_update_background_cache()
        +paintEvent()
        +_toggle_fullscreen()
    }
    class DialogControllerMixin {
        +_open_user_settings_dialog()
        +_open_model_sampling_dialog()
        +_open_clean_cache_dialog()
        +_open_knowledge_manager_dialog()
    }
    class TaskLifecycleMixin {
        +_enqueue_translation_task()
        +_route_and_enqueue()
        +_on_task_started()
        +_on_task_finished()
        +_on_task_failed()
    }
    class ChatSearchMixin {
        +_show_search_bar()
        +_on_search_query_changed()
        +_search_next()
        +_search_prev()
        +_navigate_search_match()
    }
    class AvatarControllerMixin {
        +_get_current_avatar_path()
        +_update_expression_avatar()
        +_on_select_assistant_skill()
        +_open_anchor_dialog()
        +_open_prompts_dialog()
    }
    class SessionControllerMixin {
        +_on_new_chat_clicked()
        +_save_current_session()
        +_load_saved_sessions()
        +_create_new_session()
        +_switch_to_session()
        +_render_session_messages()
        +_on_rename_session_requested()
        +_on_delete_session_requested()
    }
    class ChatBubbleBuilderMixin {
        +_render_stored_message()
        +_append_message()
        +_load_previous_messages_chunk()
        +_clear_chat_widgets()
    }
    class ChatFlowControllerMixin {
        +_is_at_bottom: bool
        +_on_send_clicked()
        +_sync_turn()
        +_on_token_streamed()
        +_flush_stream_buffer()
        +_detect_repetition_loop()
        +_update_scroll_kinetics()
        +run_assistant_inference_deferred()
        +run_roleplay_inference_deferred()
    }
    class AssistantFlowControllerMixin {
        +_enqueue_assistant_llm_task()
        +_run_assistant_inference_deferred()
        +run_assistant_inference_deferred()
        +_handle_assistant_llm_response()
        +_enqueue_gallery_art_pass()
        +_handle_assistant_art_completed()
        +process_assistant_attachments()
    }
    class RoleplayControllerMixin {
        +_apply_chat_background()
        +_open_campaign_info_dialog()
        +_translate_character_card_task()
        +_restore_roleplay_character_from_session()
    }
    class RoleplayFlowControllerMixin {
        +_enqueue_roleplay_llm_task()
        +_run_roleplay_inference_deferred()
        +run_roleplay_inference_deferred()
        +_handle_roleplay_llm_response()
        +_generate_ephemeral_rp_art_prompt()
        +_on_scene_visual_intent_ready()
    }
    class HardwareEngineMixin {
        +_on_health_updated()
        +_on_hardware_stats()
        +_perform_hardware_kv_autotune()
        +_on_scene_art_requested()
        +_reload_active_lms_model_async()
    }
    class EngineerControllerMixin {
        +is_engineer_mode_active()
        +_activate_engineering_mode()
        +_deactivate_engineering_mode()
        +_open_mode_model_settings_dialog()
        +_dispatch_ephemeral_doc_worker()
        +_execute_workspace_script()
    }
    class DshEngineerControllerMixin {
        +_dispatch_dsh_engineer_worker()
        +_run_dsh_prompt()
        +_on_dsh_event()
        +_on_dsh_host_request()
        +_on_dsh_run_finished()
        +_cancel_dsh_engineer()
        +_stop_dsh_engineer_runtime()
    }
    class ReminderController {
        +main_window: MainWindow
        +poll_reminders()
        +show_toast()
        +cleanup()
    }
    class HeaderStateController {
        +main_window: MainWindow
        +update_status_indicator()
        +update_forge_progress()
        +sync_mode_visuals()
    }
    class MainWindow {
        +ui_context: UIContext
        +lm_client: LMStudioClient
        +forge_client: ForgeClient
        +task_queue: TaskQueueWorker
        +mode_coordinator: ModeCoordinator
        +workspace_inspector: WorkspaceInspectorWidget
        +header_controller: HeaderStateController
        +reminder_controller: ReminderController
        +toggle_workspace_inspector()
        +closeEvent()
    }

    FramelessMainWindow <|-- MainWindow
    WindowStateMixin <|-- MainWindow
    DialogControllerMixin <|-- MainWindow
    TaskLifecycleMixin <|-- MainWindow
    ChatSearchMixin <|-- MainWindow
    AvatarControllerMixin <|-- MainWindow
    SessionControllerMixin <|-- MainWindow
    ChatBubbleBuilderMixin <|-- MainWindow
    ChatFlowControllerMixin <|-- MainWindow
    AssistantFlowControllerMixin <|-- MainWindow
    RoleplayControllerMixin <|-- MainWindow
    RoleplayFlowControllerMixin <|-- MainWindow
    HardwareEngineMixin <|-- MainWindow
    EngineerControllerMixin <|-- MainWindow
    DshEngineerControllerMixin <|-- MainWindow

    MainWindow *-- UIContext
    MainWindow *-- ReminderController
    MainWindow *-- HeaderStateController
```

- **Предотвращение коллизий sip.wrappertype**: все 14 миксинов контроллеров являются чистыми классами Python без прямого наследования от `QObject` или `QWidget`. Точкой входа в метакласс Qt выступает сам `MainWindow`.
- **Выделенные Presenter-классы и автономные напоминания**:
  - `ReminderController`: полностью инкапсулирует опрос SQLite-базы напоминаний, показ всплывающих карточек `ReminderToast`, безопасный PowerShell Windows Toast (`NR_TOAST_TEXT` с проверкой stderr/кода возврата в daemon-потоке), сквозное `[Reminder]`-логирование и метод жизненного цикла `cleanup()` для предотвращения утечек таймеров при закрытии окна. Создание напоминаний в режиме Ассистента доступно как по нативному вызову `tools` (`set_reminder` при включённом `assistant_tools_enabled`), так и через legacy-тег `<<TOOL:set_reminder ...>>` при выключенном флаге; просмотр/завершение/удаление существующих напоминаний выполняет мутирующий инструмент `manage_reminders` (инструкция в статическом ядре `AssistantPromptBuilder`, удержание незавершённого тега в `_flush_stream_buffer()`, однопроходное выполнение и очистка в `AssistantFlowControllerMixin._handle_assistant_llm_response()`, автокоррекция перехода через полночь `<24ч` в `ToolEngine.set_reminder()` и идемпотентность `±60 с` в `MemoryDB.add_reminder()`).
  - `HeaderStateController`: управляет динамическим состоянием шапки окна, светодиодными индикаторами, прогресс-баром генерации Forge и синхронизацией визуальной темы режимов.
- **Мост событий DSH (`DshEngineerControllerMixin`)**: принимает `session.event`/`session.status` из `DshAgentRuntime` через Qt-сигналы, фильтрует устаревшие сессии/ходы, нормализует `tool/call` и `tool/result` в `ToolStepView` (`schema_version = 2`), ведёт спойлеры мыслей/консоли/diff, привязывает `deliverables/presented` к шагу или блоку «Файлы результата», сохраняет ход в историю и обслуживает server-initiated запросы `approval/request` и `user-question/ask` через изолированные модальные диалоги.
- **Инкапсуляция кинематики скролла**: логика мягкой автопрокрутки, флаг залипания внизу (`_is_at_bottom`) и обработка плавающей кнопки `FloatingScrollDownButton` инкапсулированы в `ChatFlowControllerMixin`, исключив захламление основного класса окна.
- **Шина событий (EventBus)**: слабосвязанное взаимодействие между слоями через типизированные сигналы PyQt6 (`lms_status_changed`, `forge_status_changed`, `action_completed`, `model_installed`, `hardware_stats`).
- **Единый источник правды (UIContext SSOT)**: состояние интерфейса, активная сессия, текущий ход генерации и привязка артефактов изолированы в объекте `ui.common.ui_context.UIContext`.

### 5.2. Асинхронные очереди инференса (`services/task_queue.py`)

Все ресурсоемкие фоновые задачи (инференс LLM, диффузия Forge, синтез речи F5-TTS, компиляция песочницы, RAG-индексация) ставятся в приоритетную очередь `TaskQueueWorker`:
- **Лимит параллелизма**: `max_workers = 1` (строгий последовательный инференс на GPU).
- **Уровни приоритетов**: `PRIORITY_HIGH = 0` (пользовательский ввод и прямой рендер), `PRIORITY_NORMAL = 10` (арт сцены, озвучка), `PRIORITY_LOW = 20` (экстракция фактов, RAG-индексация).
- **Вытесняющая отмена (`abort_tasks_by_type`, `abort_current_if_type`)**: `abort_tasks_by_type(task_type, exclude_types=...)` по умолчанию защищает фоновую экстракцию памяти (`{"memory", "memory_extraction", "memory_sync"}`), а `abort_current_if_type(target_types, reason)` позволяет мгновенно прервать текущую фоновую консолидацию `memory_consolidation` при возвращении пользователя.
- **Трекер активности и планировщик простоя (`VRAMArbiter.notify_user_activity`, `schedule_idle_consolidation`)**: пользовательские задачи в `TaskQueueWorker.enqueue()` (исключая `is_llm_reload`, `memory`, `memory_consolidation`) обновляют `last_user_activity_ts` и прерывают активную консолидацию через локальный `abort_event` задачи (без глобального `lm_client.abort()`). По опустошению очереди планируется отложенный таймер простоя (`daemon=True`).
- **Универсальный воркер**: `TaskQueueWorker.run()` выполняет задачи по общему контракту `task.func(*task.args, **task.kwargs)`, подготавливая VRAM через `VRAMArbiter.prepare_for_task()` и гарантируя отсутствие взаимных блокировок.
- **Единый headless-возврат LLM в VRAM (`VRAMArbiter`)**: отложенный возврат языковой модели после освобождения Forge перенесен из GUI-таймера `HardwareEngineMixin` в `services/vram_arbiter.py` (`schedule_llm_reload()`, `cancel_llm_reload()`, `resolve_active_llm_target()`) на базе `threading.Timer` с поколением таймера (`_reload_generation`) и `RLock`. В `run_forge_art_generation(..., unload_after=True)` (`services/assistant_flow.py`) и `HardwareEngineMixin._reload_active_lms_model_async()` используется единый механизм, а `TaskQueueWorker.enqueue()` / `stop()` автоматически отменяют ожидающий таймер при поступлении новой задачи (`llm`, `image`, `scene_art`, `scene_background`) или остановке очереди. Задача ставится с `PRIORITY_LOW` и `metadata={"silent": True, "is_llm_reload": True}`.

#### Архитектура отложенной сборки контекста (Deferred Context Assembly Runner)

Ранее синхронный поиск в базе знаний (`KnowledgeManager.find_relevant_documents`), извлечение сниппетов и опрос долгосрочной памяти (`MemoryDB.search_relevant_facts`) выполнялись в UI-потоке непосредственно внутри `_on_send_clicked()` перед вызовом `enqueue()`. При размере базы знаний в сотни документов и баз памяти LanceDB это вызывало микрофризы интерфейса (20–150 мс).

В рамках архитектуры **Deferred Context Assembly Runner** реализован двухрежимный контракт задач (`Dual-Mode Task Contract`):
1. **Zero-Block MainThread**: контроллеры `_enqueue_assistant_llm_task()` и `_enqueue_roleplay_llm_task()` не обращаются к диску, базе знаний или LanceDB. Они вычисляют только легковесный бюджет токенов и сэмплирование в памяти ($< 0.2$ мс), после чего создают `InferenceTask` с `messages=None` и функцией-раннером `_run_assistant_inference_deferred` (или `_run_roleplay_inference_deferred`).
2. **Исполнение в потоке воркера (`TaskQueueWorker`)**:
   - При извлечении задачи из очереди воркер запускает раннер.
   - **Deferred RAG Mode (`messages is None`)**: раннер в фоновом потоке выполняет поиск документов в `KnowledgeManager`, извлечение сниппетов, опрос `MemoryDB`, сборку сообщений через `SessionManager.get_lm_studio_messages()` и инъекцию Depth-1 якоря / протокола `<think>`. После сборки контекста управление передается в `lm_client.chat_completion()`.
   - **Legacy / Pre-assembled Mode (`messages is not None`)**: если в задачу уже передан готовый список сообщений (в смоук-тестах или прямых вызовах), раннер напрямую делегирует его в `chat_completion()`, гарантируя 100% обратную совместимость и отсутствие повторного RAG-поиска.
3. **Сохранение метаданных и защита от «липких» документов**: источники знаний `_pending_knowledge_sources` и `active_knowledge_docs` привязываются к объекту задачи и баблу ответа; повторное использование `active_knowledge_docs` при пустом ответе RAG допускается **только** при явной документной анафоре (`KnowledgeManager.has_document_anaphora`), а самостоятельный несвязанный запрос очищает `active_knowledge_docs` и `_pending_knowledge_sources`. В `find_relevant_documents` также передаётся `previous_query` из истории диалога.
4. **Точечный per-request override сэмплирования и размышлений для SDXL (`gallery`)**: при активации скилла генерации изображений формирование арт-промпта (`enqueue_gallery_art_pass`) выполняется с принудительно заниженной температурой (`temperature=0.4`) и отключенным режимом рассуждений (`enable_thinking=False`). Эти параметры передаются точечно в `llm_kwargs` конкретного запроса в памяти, не мутируя глобальный `config.json` и профили режимов (`MODE_PROFILES`).
5. **Прозрачная диагностическая телеметрия отправки сообщений (`[SendFlow]`)**:
   - `ChatFlowControllerMixin._on_send_clicked`: входная точка пользовательской отправки, фиксирующая режим (`current_mode`), занятость UI (`is_busy`), статус сессии, длину текста и количество вложений. Блок подготовки и маршрутизации защищен барьером перехвата исключений `[SendFlow] Необработанное исключение в _on_send_clicked` без изменения логики возвратов.
   - `TaskLifecycleMixin._route_and_enqueue`: логирование параметров маршрутизации (`is_eng`, `has_vision`, `is_excel`, `is_word`) непосредственно перед передачей в контроллеры режимов.
   - `AssistantFlowControllerMixin`: фиксация метаданных задач (`id`, `name`, `task_type`, `model`, `ctx`, `max_tokens`) непосредственно перед вызовом `self.task_queue.enqueue(task)` в основном потоке Ассистента и вторичном сервисном галерейном проходе.
6. **Нативный tool loop Ассистента в Deferred-раннере**: при `assistant_tools_enabled=True` `run_assistant_inference_deferred()` после сборки контекста передаёт управление `run_assistant_tool_loop()` в том же воркере `TaskQueueWorker`. Цикл получает `abort_event = task.is_aborted` и `task_id`, подрезает историю под бюджет tool-схем перед каждым вызовом (`ContextWindowBuilder.fit_messages_for_tool_budget`), исполняет разрешённые инструменты через `ToolEngine` и публикует накопленный `tool_trace` в контроллер для HUD-плашек и персистентности (подробнее — раздел 6.8).

```mermaid
sequenceDiagram
    autonumber
    participant UI as MainThread (UI / Controller)
    participant TQ as TaskQueueWorker (QThread)
    participant DEF as run_assistant_inference_deferred
    participant KM as KnowledgeManager & MemoryDB
    participant SM as SessionManager
    participant LM as LMStudioClient / llama-server

    Note over UI: Нажатие кнопки «Отправить» (< 0.2 мс)
    UI->>UI: _enqueue_assistant_llm_task(messages=None, prompt, session_id)
    UI->>TQ: enqueue(InferenceTask(func=_run_assistant_inference_deferred))
    Note over UI: UI мгновенно разблокирован (Zero Freeze)

    Note over TQ,LM: Фоновое выполнение в потоке очереди
    TQ->>DEF: task.func(**task.kwargs)
    alt messages is None (Deferred Mode)
        DEF->>KM: find_relevant_documents(prompt) & search_relevant_facts()
        KM-->>DEF: matched_docs & memory_facts
        DEF->>SM: get_lm_studio_messages(history, knowledge, reasoning)
        SM-->>DEF: assembled messages list
        DEF->>LM: chat_completion(messages=assembled, stream=True)
    else messages is not None (Legacy / Test Mode)
        DEF->>LM: chat_completion(messages=messages, stream=True)
    end
    LM-->>TQ: full_content / stream chunks
    TQ-->>UI: task_finished.emit(task_id, result)
```

#### Маршрутизация арт-промптов Ассистента, выбор модели и детектор автопортрета (`--self`)

1. **Пересборка системного промпта на каждый ход (Stateless Skill Injection)**:
   - В режиме Ассистента `messages[0]` (включая секцию скилла от `SkillRouter`) пересобирается заново при каждом запросе через `run_assistant_inference_deferred` → `ContextWindowBuilder` → `AssistantPromptBuilder.build()` и **не сохраняется** в `chat_history` или файл сессии.
   - При настройке скилла `"auto"` (по умолчанию) одноразовая активация скилла (`gallery`, `code_architect` и др.) действует только на текущий ход и не переносится на последующие реплики. Фиксация скилла на всю сессию происходит только при явном выборе в контекстном меню аватара (`session.metadata["active_assistant_skill"]`). В `chat_history` после арт-ответа сохраняется только контекстный след `\n\n[IMAGE_PROMPT: ...]`.
2. **Единый SSOT-выбор модели и стиля (`AssistantPromptBuilder.resolve_gallery_target_profile`)**:
   - Состояние селектора шапки `selected_forge_checkpoint` (`ChatHeaderWidget.forge_combo`) фиксируется при постановке задачи в `_enqueue_assistant_llm_task()` и пробрасывается через `run_assistant_inference_deferred()` → `ContextWindowBuilder` → `AssistantPromptBuilder.build()`.
   - При ручном выборе модели в шапке используется строго её профиль из `ModelRouter.get_profile()`; в режиме `✨ Арт-директор (Авто)` — профиль победителя `ModelRouter.match_prompt()` (с фоллбэком на `get_default_profile()`).
   - Архитектура выбранного профиля (`sd15` / `sdxl`) определяет шаблон директивы (`GALLERY_SKILL_DIRECTIVE_SD15_TEMPLATE` или `SDXL_TEMPLATE`), а в `{model_hint}` для LLM всегда передаётся описание стиля `routing_description` (без затирания тегами `llm_guidance`, которые подмешиваются отдельно на этапе `ArtDirector._mix_guidance_tags()`).
3. **Протокол автопортрета Эларии (`--self` и SSOT-парсер флагов)**:
   - В директивах генерации LLM добавляет флаг `--self` (или `--subject elaria`) **только** при явном запросе изобразить саму Эларию; сторонние персонажи с возвратными конструкциями («девушка держит себя в руках») не маркируются как `--self`.
   - Единый парсер `parse_image_prompt_flags()` (`services/art_director/prompting.py`) извлекает `--model`/`--style`, `--neg`, `--ar` и `--self`/`--subject` для десктопа (`_dispatch_art_to_forge`), РП (`RoleplayFlowControllerMixin`), `ArtDirector` и мобильного шлюза (`mobile_server/routes/chat.py`).
   - Функция `detect_elaria_self_portrait_intent()` объединяет приоритетный сигнал `--self`, прямое упоминание `Elaria`/`Элария` в промпте и строгий синтаксический фоллбэк без подстрочных ложных срабатываний на `"себя"`, выставляя `TargetSubject.ELARIA` (инъекция `ELARIA_VISUAL_DNA`) либо `TargetSubject.SCENE_OBJECT`.
4. **CLI-стенд диагностики (`scripts/assistant_prompt_stand.py`)**:
   - Позволяет в интерактивном режиме или по флагам `-q` / `-c` / `-t` прогнать запрос через реальный пайплайн Ассистента (без запуска LM Studio и Forge) и увидеть отработавший скилл, выбранный профиль/стиль, пост-обработку `ArtDirector` и полный системный промпт `messages[0]`.
5. **Матрица геометрических архетипов и детерминированный маппинг `--ar` (`services/art_director/geometry.py`, `director.py`)**:
   - **Таблица разрешений и соотношений сторон**:
     | Архетип | SD 1.5 (`w × h`) | SDXL (`w × h`) | Соотношение | Семантическое назначение |
     | :--- | :---: | :---: | :---: | :--- |
     | `solo` | 512 × 768 | 896 × 1152 | ~2:3 / 3:4 | Вертикальный портрет одиночного персонажа (`--ar portrait`, `--ar vertical`, `--ar tall`, `--ar 2:3`) |
     | `pair` | 768 × 512 | 1152 × 896 | ~3:2 / 4:3 | Горизонтальный кадр для пар, групп, батальных сцен, монстров и техники (`--ar wide`, `--ar landscape`, `--ar horizontal`, `--ar 3:2`) |
     | `closeup` | 512 × 512 | 1024 × 1024 | 1:1 | Крупный план лица, аватар (`--ar square`, `--ar sq`, `--ar 1:1`, `--ar closeup`) |
     | `fullbody` | 448 × 768 | 832 × 1216 | ~9:16 | Узкий вертикальный кадр строго в полный рост (`--ar fullbody`, `--ar 9:16`) |
     | `cinematic` | 768 × 448 | 1344 × 768 | ~16:9 | Кинематографическая панорама горизонта (`--ar cinematic`, `--ar pano`, `--ar 16:9`) |
     | `scenery` | 768 × 512 | 1216 × 832 | ~3:2 | Чистый пейзаж / интерьер без персонажей (`--ar scenery`) |
   - **Прямое подчинение флагу `--ar` (детерминизм)**: выбор геометрии при наличии явного флага `--ar` в `plan_from_visual_intent` и `plan_generation` происходит напрямую без эвристики `has_human`. Промпты с неканоническими описаниями персонажей (`samurai`, `cyborg`, `knight`, `Mr. Freeze`, `monster`) при `--ar wide` гарантированно получают холст `pair` (`1152x896` в SDXL, `768x512` в SD 1.5), не сваливаясь в `scenery`.
   - **Декупплинг ADetailer от геометрии**: флаг `force_ad: True` закреплен за всеми бакетами (включая `scenery` и `cinematic`). Включение ADetailer зависит исключительно от настроек профиля модели в `art_director_models.json` и пользовательских тумблеров UI, а не от выбранного разрешения холста (YOLO-детектор пропускает кадр за 10 мс при отсутствии лиц).
   - **Очистка маркеров полного роста**: из `detect_scene_archetype` удалены бытовые токены (`standing`, `boots`, `dress`, `long shot`, `entire body`), оставлены только явные маркеры (`full body`, `full-body`, `full length`, `head to toe`).
   - **Защита от затирания архетипа**: при отсутствии явного флага `--ar` ветка `else:` сохраняет архетип, ранее обнаруженный `detect_scene_archetype()`, предотвращая безусловный сброс в `"solo"`.
6. **Двухслойная архитектура негативного промпта и сквозная передача исключений (`--neg`)**:
   - **Слой 1 (Базовый негатив модели)**: извлекается из поля `"negative_prompt"` активного профиля в `art_director_models.json` (или `canon.base_negative`). Определяет авторский канон стиля и технические ограничения чекпоинта.
   - **Слой 2 (Пользовательский и модельный негатив)**: явные флаги пользователя (`--neg`, `--negative`, «без X») либо сгенерированные моделью исключения из поля `"negative_prompt"` схемы Structured JSON.
   - **Сквозное сохранение в контекстный след**: при завершении хода в память диалога сохраняется компактный тег `[IMAGE_PROMPT: <positive> --ar <ar> --neg <user_neg>]` (через `v_intent.user_neg` и `generation_params`).
   - **Контекстная непрерывность при редактировании (Follow-up Edits)**: функция `extract_last_image_prompt()` при формировании входного сообщения для следующего шага передаёт языковой модели как позитивные теги кадра, так и флаг `--neg <previous_negative>`. Благодаря этому LLM видит ранее применённые исключения и учитывает их при уточнении сцены без потери контекста и без слепых галлюцинаций.

### 5.3. Жизненный цикл диалогов и UI Re-entrancy Guards

1. **Re-entrancy Guard локатора (`_is_locating_forge`)**: флаг-блокиратор в `core/forge_locator.py` предотвращает лавинное открытие диалоговых окон выбора директории при серии быстрых кликов пользователя.
2. **Правило мягкого отказа**: если пользователь закрывает окно поиска Forge кнопкой «Отмена», статус Forge переходит в `STOPPED`, а система продолжает полноценную работу в текстовых и инженерных режимах без блокировки GUI.
3. **Ленивая загрузка тяжелых диалогов (PEP 562 Lazy Loading)**: модули `ui/dialogs/` импортируются динамически при первом вызове через механизм `__getattr__` в `ui/dialogs/__init__.py`, что снижает потребление RAM при старте и исключает фризы инициализации.
4. **Каталог Civitai (`ui/dialogs/civitai_catalog_dialog.py`)**:
   - **UI и навигация**: `FramelessDialog` с `FluentTitleBar`, `SmoothScrollDelegate` и пропорциями сплиттера `[636, 532]` под 4 колонки карточек. Фильтр архитектур включает `SD 1.5`, `SDXL 1.0`, `SDXL Lightning`, `SDXL Hyper` и `Pony` с приоритетным выбором версии модели по `baseModel`.
   - **Фоновая загрузка, докачка и авто-реконнект (`CivitaiDownloadManager`, `CivitaiDownloadWorker`)**:
     - `CivitaiDownloadManager` (синглтон уровня приложения) позволяет закрывать диалог без прерывания загрузки, восстанавливает правую карточку и прогресс при повторном открытии, разделяет отображение активной фоновой модели и просматриваемой карточки (блокируя случайную отмену чужой загрузки), не закрывает окно самовольно при завершении (`toast_success`), а при закрытом диалоге уведомляет через `ui/common/toast_helper.py` и регистрирует модель в открытом `ModelsManagerDialog`.
     - Адаптивное многопоточное скачивание чанками по `8 МБ` (`_probe_multipart` `Range: bytes=0-0` -> `_run_multipart` с `_AdaptiveConcurrencyController` AIMD 2→6 потоков, ограничением потолка при серии ошибок и таймаутом `(15.0, 60.0)` на чанк, пере-резолвом R2 URL при `403`, независимыми дескрипторами `seek`+`write` и атомарным `.part.meta.json` с `completed_chunks`) и автоматический фолбэк в однопоточное потоковое скачивание (HTTP `Range` `206`/`416`, `EMA` ETA, пауза/отмена с удалением `*.part` и `*.part.meta.json`, `shutil.disk_usage` с запасом 100 МБ, авто-реконнект и авто-пауза в `ShutdownWorker`). Логирование всех этапов защищено через `sanitize_text`.
   - **Вкладка «Последние загрузки»**: `collect_recent_civitai_downloads()` сканирует целевые папки Forge и сопоставляет с историей `data/civitai_downloads.json`, разделяя статусы (`Скачивается`, `Недокачано`, `Скачано`) с фильтрацией и докачкой `*.part` по сохранённому `dest_path`.
   - **Авторизация (Windows DPAPI)**: кнопка `🔑 Войти` / `🔑 Подключён` открывает `https://civitai.com/user/account` в браузере, шифрует введённый API-ключ через `CryptProtectData` (`dpapi:<base64>`) и синхронизирует `civitai_api_key` с `config.json` и `MainWindow.app_config` (защита от перезаписи в `ShutdownWorker`).
   - **Безопасность**: SSRF-валидация исходного хоста (`*.civitai.com`) и редиректов (`*.civitai.com`, `*.r2.cloudflarestorage.com`), отклонение `text/html` ответов, разрешение целевой папки через `resolve_civitai_target_dir()` / `config.get_forge_models_dir()`, строгий белый список расширений (`.safetensors`; `.pt` только для `TextualInversion`/`Embeddings`) и полная верификация SHA-256 по итоговому `*.part` перед атомарным переименованием.

### 5.4. Модульная архитектура менеджера моделей (`ui/models_manager/`)

Диалог управления моделями генерации и семантического роутинга `ui/models_manager_dialog.py` реорганизован из монолитного файла (2569 строк) в модульную компонентную архитектуру с разделением обязанностей на контроллер-миксины (сокращение объема фасада до 959 строк, -63%):

```mermaid
classDiagram
    class QDialog
    class ModelPipelineFormMixin {
        +_on_param_modified()
        +_on_preset_selected()
        +_sync_sliders_and_spins()
        +_update_geometry_and_resolution()
        +_on_open_adetailer_clicked()
        +_bind_model_to_form()
    }
    class ForgeCivitaiSyncMixin {
        +_start_forge_scan()
        +_on_forge_scan_completed()
        +_on_civitai_autofill_clicked()
        +_on_civitai_params_ready()
        +_test_routing_flow()
    }
    class FP8ConversionMixin {
        +_update_fp8_button_state()
        +_on_start_fp8_conversion()
        +_on_fp8_progress()
        +_on_fp8_finished()
        +_on_fp8_failed()
        +_handle_atomic_replacement()
    }
    class ModelsManagerDialog {
        +table_models: TableWidget
        +router: ModelRouter
        +forge_client: ForgeClient
        +spin_steps: SamplingSpinBox
        +spin_cfg: SamplingDoubleSpinBox
        +spin_hires_denoise: SamplingDoubleSpinBox
        +spin_clip_skip: SamplingSpinBox
        +_save_all()
        +_stop_all_workers()
        +reject()
        +accept()
    }

    QDialog <|-- ModelsManagerDialog
    ModelPipelineFormMixin <|-- ModelsManagerDialog
    ForgeCivitaiSyncMixin <|-- ModelsManagerDialog
    FP8ConversionMixin <|-- ModelsManagerDialog
```

1. **Контроллер-миксины (`ui/models_manager/mixins.py`)**:
   - `ModelPipelineFormMixin`: двусторонняя привязка полей формы пайплайна (сэмплеры, планировщики, шаги, CFG, денойз hires, `hr_scale`, clip skip, негативный промпт, `trained_words`), пресеты параметров (`MODEL_PRESETS`), расчет геометрии и разрешения, синхронизация с дашбордом ADetailer. Блокировка сигналов (`blockSignals(True)`) для всех виджетов формы при загрузке модели предотвращает рекурсивные вызовы и преждевременную перезапись параметров.
   - `ForgeCivitaiSyncMixin`: фоновые интеграции сканирования локальных чекпоинтов SD Forge (`ForgeScanWorker`), каскадный резолвер автонастройки (`CivitaiParamsWorker` -> `services/model_catalog_service.py`: GitHub raw -> локальный `data/model_presets_catalog.json` -> Civitai API -> явный fallback `not_found`/`empty_meta`/`catalog_error`), авторегистрация новых моделей и семантическое тестирование роутинга (`RoutingTestWorker`). На весь цикл автонастройки жёстко фиксируется `target_row` и генерируется сквозной `autofill_id` (`[AutoFill:<id>]`). Частичные профили без текстовых/стилевых полей (`None`/`[]`) применяют технические параметры без затирания ручных `routing_description`, `llm_guidance`, `style_triggers` и `negative_prompt`; при конфликте непустых ручных полей запрашивается подтверждение. В `ForgeClient` удалены скрытые переопределения `clip_skip`, а `build_release.bat` автоматически обновляет `data/model_presets_catalog.json` через `scripts/build_model_catalog.py`.
   - `FP8ConversionMixin`: управление конвейером квантования весов в FP8 E4M3FN (`FP8ConvertWorker`), обнаружение локального torch/python окружения, Name Affinity Guard и безопасная атомарная замена файлов. Метод `_update_fp8_button_state()` выполняется за $\mathcal{O}(1)$ строковыми проверками суффиксов, не вызывая `subprocess.run` и `import torch` при открытии окна.
   - `_DynamicModuleProxy`: динамический прокси для `InfoBar`, `InfoBarPosition` и `MessageBox`, прозрачно перенаправляющий вызовы на моки `patch("ui.models_manager_dialog.*")` в существующих тестовых сьютах.

2. **Эргономика и дизайн числовых счетчиков (`SamplingSpinBox` / `SamplingDoubleSpinBox`)**:
   - Перевод на специализированные классы `CompactSpinBox` и `CompactDoubleSpinBox` из библиотеки QFluentWidgets.
   - Подключение универсального модуля `ui/common/spinbox_utils.py` (`SpinBoxGeometryEventFilter` / `sync_spinbox_lineedit_geometry`), гарантирующего защиту внутреннего `QLineEdit` от сжатия до 1 px под воздействием стилей QSS.
   - Вертикальное компактное расположение стрелок управления шагом в единый столбец справа (`padding: 0px 24px 0 6px`).
   - Четкий чистый белый цвет цифр (`color: #FFFFFF; font-size: 13px; font-weight: 500;`) в нормальном состоянии, при наведении и при фокусе, полностью соответствующий темной киберпанк-эстетике приложения.
   - Унифицированная ширина `setFixedWidth(82)` для всех четырех регуляторов, полностью устраняющая обрезание текста любых числовых параметров.
   - Жесткая блокировка нежелательной прокрутки колесиком мыши (`wheelEvent: e.ignore()`).

3. **Потокобезопасность, жизненный цикл фоновых потоков и неблокирующий FastEmbed**:
   - **Неблокирующий пересчет эмбеддингов**: в `_save_all()` и `ArtDirector.reload_models()` синхронный `update_embeddings()` полностью заменен на `self.router.update_embeddings_async(delay=0.0)`. При закрытии окна (`reject()` / крестик) контракт `test_dialog_sync_smoke.py` гарантирован: `self.router.load_profiles()` синхронизирует профили в памяти за $< 1$ мс, а векторизация выполняется в фоновом потоке без фризов GUI.
   - **Дедупликация и слияние запросов в `ModelRouter`**: блокировка `_embed_calc_lock`, флаги `_update_in_progress`, `_rerun_requested` и кэш `_last_computed_descriptors` предотвращают параллельные повторные пересчеты и устраняют взаимную блокировку с `ModelRouterDeferredWarmup` на `_EMBED_INIT_LOCK`. Подмена `cached_descriptors` и `cached_embeddings` выполняется атомарно.
   - **Разгрузка главного потока при FP8**: вызов `self.forge_client.refresh_checkpoints()` перенесен из UI-слота `_on_fp8_finished` в фоновый рабочий цикл `FP8ConvertWorker.run()`.
   - **Жизненный цикл воркеров (Инвариант 8)**: воркеры `ForgeScanWorker`, `RoutingTestWorker`, `CivitaiParamsWorker` и `FP8ConvertWorker` создаются строго с `parent=None`. Очистка ссылок на них выполняется только по Qt-сигналу `finished` с подключением `worker.finished.connect(worker.deleteLater)`.
   - **Надежная остановка `_stop_all_workers()`**: гарантированный сброс висящего `WaitCursor` (`while QApplication.overrideCursor(): QApplication.restoreOverrideCursor()`), выборочное отключение UI-сигналов (сохраняя `finished`), вызов `abort()`/`quit()`, ожидание `wait(200)` и регистрация активных потоков в `register_orphaned_worker()` с отвязкой от родителя и отложенным удалением `deleteLater`.

### 5.5. Архитектура Headless Mobile Gateway (`mobile_server/`)

Пакет `mobile_server/` реализует архитектурный паттерн Backend-for-Frontend (BFF) на базе FastAPI для подключения мобильных клиентов через локальную сеть (Wi-Fi) или зашифрованный туннель Tailscale VPN:

1. **Единая очередь инференса и управляемый жизненный цикл**: мобильный сервер не создает собственных фоновых воркеров на уровне импорта и не замораживает устаревшие ссылки на клиенты. Геттеры в `mobile_server/dependencies.py` (`get_task_queue_worker`, `get_lm_studio_client`, `get_forge_client` и др.) под `threading.RLock()` динамически разрешают актуальные синглтоны `get_task_queue()`, `VRAMArbiter.get_instance()` и `get_or_create_process_manager()`. Запуск и остановка рантайма вынесены в `initialize_mobile_runtime()` / `shutdown_mobile_runtime()` внутри `_lifespan` (с пропуском автозапуска под `PYTEST_CURRENT_TEST`), а `run_mobile_server.py` гарантированно останавливает `task_queue` в `finally`.
2. **Аутентификация по токену и защита маршрутов (`mobile_server/config.py`, `dependencies.py`)**:
   - В `mobile_server/config.py` реализованы `AUTH_TOKEN` (`NEONROUTE_MOBILE_TOKEN`), `ALLOW_LOCALHOST_BYPASS` (`NEONROUTE_MOBILE_LOCALHOST_BYPASS`), `get_mobile_auth_token(auto_create=True)` (env -> `ConfigManager` ключ `mobile_auth_token` -> автогенерация `secrets.token_urlsafe(24)` вне `PYTEST_CURRENT_TEST`) и `regenerate_mobile_auth_token()`.
   - Единая зависимость `verify_mobile_access(request)` подключена ко всем роутерам `/api/*` и `/media/*`: проверяет токен через `hmac.compare_digest` из `Authorization: Bearer <token>`, `X-Mobile-Token` или query-параметра `?token=`, пропуская только `/health`, `/api/system/health`, `OPTIONS` и прямые обращения с `127.0.0.1`/`::1`/`localhost` (при отсутствии `X-Forwarded-For` / `Forwarded`). При ошибке возвращается `401` с заголовком `WWW-Authenticate: Bearer`.
3. **Server-Sent Events (SSE), явная отмена и устойчивость к обрыву сети**:
   - Эндпоинт `/api/chat/stream` транслирует чанки сгенерированного текста и мысли `<think>` через `ThoughtStreamParser` с гардиантом от одиночного стартового тега `</think>`.
   - При сетевом обрыве (`asyncio.CancelledError`) фоновая LLM-задача в `TaskQueueWorker` **не прерывается**: пост-обработка, сохранение истории, `mark_request_completed`/`failed`, события `chat_completed`/`chat_failed`, авто-TTS и запуск арта выполняются внутри `_run_inference_task()`. При переподключении с тем же `request_id` (`in_flight`) работает `_replay_or_wait_request_sse`, а через `/api/sessions/{id}/events` доставляются финальные события.
   - Для явной остановки генерации добавлен `POST /api/chat/abort` (`ChatAbortRequest`), вызывающий `task_queue.abort_current_if_type(("llm",), reason="mobile_chat_abort")` и публикующий `chat_aborted`.
   - В `RegenerateRequest` передаются `request_id`, `client_source` и `voice_mode`.
4. **Неблокирующая генерация арта, защита записей (`session_guard`) и SSOT-парсинг РП-тегов**:
   - В `POST /api/art/generate` (`GenerateArtRequest`) поддержаны `async_mode: bool = False`, `request_id` и `message_id: Optional[str] = None` (переиспользование `visual_intent`/`image_prompt`/`content` целевого сообщения и привязка арта через `attach_art_to_session_message` с передачей `message_id` в `art_completed`), а также трекинг статуса через ограниченный реестр `_art_tasks` и `GET /api/art/status/{task_id}` (`ArtTaskStatusResponse`).
   - Мутации сессий (`set_session_forge_model`, `attach_art_to_session_message`, `save_art_message_to_session`, `generate_scene_background`, `PATCH /api/sessions/{session_id}`, `delete_last_message`) выполняются под `VoiceSessionCoordinator.get_instance().session_guard(session_id)`.
   - `generate_scene_background` публикует SSE-событие `scene_background_updated`, а `SessionDetailResponse` заполняет `scene_background_url` (с fallback на `build_media_image_url(Path(background_image))`). В `_normalize_messages` исправлен fallback определения роли по `is_user`, чтобы сообщения модели без явного `role` не превращались в `"user"`.
   - Логика `RPGContentParser` и `RPGBundle` вынесена из `ui/components/rpg_elements.py` в чистый Python-SSOT `services/rpg_parser.py`; метод `parse_for_mobile()` отдаёт структурированные поля (`clean_content`, `choices`, `stats`, `meters`, `inline_blocks`) при загрузке сессии и в SSE-событии `rpg_parsed`.
5. **Сквозная интеграция `thinking_mode`, паритет памяти и runtime-override для SDXL**:
   - В `/api/chat/stream` и `/api/chat/regenerate` (`mobile_server/routes/chat.py`) фиксируется активность пользователя (`VRAMArbiter.notify_user_activity("mobile_chat")`). Для `AppMode.ASSISTANT` до запуска генерации перехватываются команды `handle_memory_command(req.text)` (локальное сохранение с `trigger_memory=False` без вызова LLM/`MemoryExtractor`), а для обычных реплик обновляются CPU-метрики стиля `update_user_style_metrics()` и используется общий `assemble_assistant_context()` (с `<UserDossier>` и гибридным поиском памяти).
   - Функция `build_chat_context_and_params` обращается к SSOT-резолверу `resolve_effective_thinking(mode, model_id, active_skill, explicit_override)` и словарю `THINKING_MODEL_KEYWORDS`, транслируя `enable_thinking` в `sampling_params`.
   - Временный per-request override для скилла `'gallery'` в мобильном чате: принудительное выставление `temperature=0.4` и `enable_thinking=False` в памяти без мутации дискового `config.json`.
   - Фаза 2 генерации тегов SDXL (`build_gallery_art_plan`) безусловно передаёт `enable_thinking=False` в `lm_client.chat_completion(...)`.
6. **Маршрутизация по доменам**:
   - `/api/system`: статус здоровья, доступность Forge и LLM, текущая загрузка видеопамяти NVML, листинг и переключение активной LLM-модели (`GET /api/system/llm-models`, `POST /api/system/llm-model` поверх `LMStudioClient` + `ConfigManager` с проверкой занятости `TaskQueueWorker`).
   - `/api/sessions`: листинг, создание, переименование/обновление `sampling_params` (`PATCH /api/sessions/{session_id}`), удаление, экспорт и SSE-поток событий `/events`, зеркалирование изменений в SQLite WAL.
   - `/api/chat`: отправка текстовых запросов, регенерация, явная отмена генерации (`POST /api/chat/abort`).
   - `/api/art`: синхронная и асинхронная генерация артов через `ArtDirector` и Forge API с контролем очередей, поллинг статуса (`GET /api/art/status/{task_id}`), генерация фона сцены и выбор SD-модели.
   - `/api/characters`: каталог карточек персонажей (`CharacterSummary` в `schemas.py`), переключение спутников.
   - `/media`: раздача сохраненных артов, аватаров и фонов сцены с динамическим кэшированием HTTP ETag 304 через `_file_response` и `_svg_response`.
7. **Прозрачное логирование в общий лог (`logs/neonroute.log`)**:
   - В `mobile_server/api.py` добавлен `_access_log_middleware`, логирующий входящие HTTP-запросы в формате `[MobileHTTP] <ip> <method> <path> -> <status> (<ms>)` (шумный поллинг `/health`, `/api/system/health`, `/api/system/status`, `/api/art/progress` и `/static/*` при ответах 2xx/3xx пишется на уровне `DEBUG`), а также события старта/остановки шлюза (`start_mobile_server_thread`, `stop_mobile_server_thread`).
   - В роутах `chat.py`, `art.py`, `sessions.py` и `system.py` добавлено структурированное `INFO`-логирование ключевых действий (`[MobileChat]`, `[MobileArt]`, `[MobileSessions]`, `[MobileSystem]`).
   - В автономной точке входа `run_mobile_server.py` подключен `TimedRotatingFileHandler` в `logs/neonroute.log` с единым форматом, совпадающим с `main.py`.
8. **Сквозной возврат LLM после мобильной генерации арта**:
   - Оба мобильных пути рендеринга (`chat_service.py` и `art_service.py`) вызывают `run_forge_art_generation(..., unload_after=True)`, который после `release_diffusion_for_llm()` планирует отложенный возврат активной LLM в VRAM через `VRAMArbiter.schedule_llm_reload()`.

### 5.6. Диалог управления мобильным сервером (`MobileServerDialog`) и модальная безопасность

Для запуска и мониторинга мобильного шлюза реализован выделенный диалог `ui/dialogs/mobile_server_dialog.py`:

1. **Изоляция модальности (`IsolatedFramelessDialog`, инвариант №8)**:
   - В старой реализации использовались `MessageBoxBase` (вызывавший дедлоки `MaskDialogBase`) и затем `FramelessDialog` с родительским окном.
   - Итоговое решение: перевод на `MobileServerDialog(IsolatedFramelessDialog)` (`parent=None`, `Qt.WindowModality.ApplicationModal`, доступ к главному окну через `self.logical_parent()`), собственным заголовком `FluentTitleBar` и регистрацией в карте ленивого экспорта `ui/dialogs/_LAZY_EXPORTS`.
2. **Неблокирующий запуск сервера (`mobile_server/api.py`)**:
   - В функции `start_mobile_server_thread` цикл ожидания биндинга сетевого порта (`deadline = time.monotonic() + timeout`) прокачивает очередь событий интерфейса через `qapp.processEvents()`. Это полностью устраняет кратковременное замерзание UI при запуске сервера Uvicorn.
3. **Функциональные возможности диалога**:
   - Автоматическое определение всех локальных и VPN (Tailscale) IP-адресов машины через `get_mobile_server_urls()`.
   - Формирование QR-пейлоада с токеном доступа через `build_qr_payload(url, token)` (`?token=...`), отображение токена (`token_lbl`) и кнопка копирования токена (`btn_copy_token`).
   - Селектор сетевых интерфейсов `ComboBox`: при смене интерфейса QR-код динамически перерисовывается через `render_qr_pixmap`.
   - Кнопка быстрого копирования URL в буфер обмена с показом Fluent-тоста `toast_success`.
   - Кнопка «Остановить сервер» (`stop_server_requested = True`), обеспечивающая грациозную остановку потока сервера через `stop_mobile_server_thread()`.
   - Кнопка «Готово» для продолжения работы сервера в фоновом режиме.

### 5.7. Универсальная синхронизация геометрии спинбоксов (`ui/common/spinbox_utils.py`)

1. **Диагностика проблемы сжатия полей**:
   - При активных глобальных стилях `qfluentwidgets` (QSS `FluentStyleSheet.SPIN_BOX`, внутренние паддинги) внутренний виджет текстового ввода `QLineEdit` (`qt_spinbox_lineedit`) у числовых регуляторов схлопывался до ширины 1 px. Значения физически присутствовали в модели, но обрезались до тонких полос по левому краю.
2. **Архитектурное решение**:
   - Вынесена переиспользуемая функция `sync_spinbox_lineedit_geometry(spinbox: QAbstractSpinBox)`.
   - Функция инспектирует реальное присутствие кнопок управления шагом: `compactSpinButton` (для `CompactSpinBoxBase`) либо `upButton` и `downButton` (для `InlineSpinBoxBase`), рассчитывает безопасные отступы и гарантирует инвариант:
     $$\text{lineEdit().width()} \ge 24, \quad \text{lineEdit().isVisible()} = \text{True}$$
   - Реализован миксин `SpinBoxGeometrySyncMixin` (автоматическая синхронизация при `resizeEvent`, `showEvent`, `changeEvent`) и универсальный фильтр событий `SpinBoxGeometryEventFilter(QObject)` для подключения к готовым виджетам без глубокого рефакторинга наследования.
   - Унифицированное поведение внедрено во все критические спинбоксы: `ModelSamplingDialog` (параметры сэмплирования и контекстного окна LLM) и `ui/models_manager/widgets.py` (параметры инференса Forge).
   - В `ModelSamplingDialog` (`ui/dialogs/model_sampling_dialog.py`) встроен регулятор контекстного окна (`SamplingSlider` + `SamplingSpinBox` с шагом `512`, кнопка сброса на **«Авто»**, живой прогноз слоёв GPU/RAM и VRAM через `LayerBudgeter.calculate_layer_offload(..., silent=True)`): в глобальном режиме (`_open_global_model_sampling_dialog`) ручной оверрайд сохраняется в `config.json -> model_context_overrides`, в сессионном режиме ПКМ (`_open_model_sampling_dialog`) — в `current_session["sampling_params"]`; при изменении контекста вызываются `clear_kv_slot_cache()` и `restart_llama_server_async()`.
   - В `ModelSamplingDialog` интегрирована каскадная автонастройка под связку `(mode, model_key)` (кнопка `btn_autofill` «✨ Автонастройка» + фоновый воркер `LLMSamplingAutoFillWorker(QThread)` с `parent=None`, Инвариант 8): сервис `services/llm_catalog_service.py` (`resolve_llm_sampling_preset`) объединяет локальные метаданные GGUF (архитектуру и `tensor_types`, потокозащищённый кэш `LayerBudgeter._models_cache_lock`), поиск в HuggingFace API с BFS по `cardData.base_model` (общий бюджет `7.0s`, fast-fail при сетевых таймаутах, TTL-кэш `600s`), архитектурно-теговый fallback (`reasoning`, `rp-merge`, `mistral`, `gemma`, `qwen`, `yandex-alice`, `generic`), Quant Guard для экстремальных квантов (`PTQ1_0`/`IQ1`/`IQ2`/`Q2_K`/`ggml_type >= 100`) и строгую санитизацию `SAMPLING_PARAM_BOUNDS` с уведомлением через `show_toast`. Единый SSOT-резолвинг в рантайме (`SessionManager.get_effective_sampling_params`) соблюдает каскад `MODE_PROFILES -> default_sampling_{mode} -> model_sampling_overrides -> session["sampling_params"] (при is_custom_sampling=True) -> request_overrides` во всех контроллерах Desktop UI и `mobile_server`.

### 5.8. Безопасность превью изображений и гигиена курсоров

1. **Асинхронный запуск модального превью**:
   - В `ui/components/chat_bubble.py` открытие полноразмерного просмотра сгенерированного арта (`_open_image_preview`) отвязано от цикла нажатия мыши и переведено на вызов:
     ```python
     QTimer.singleShot(0, lambda: self._open_image_preview(self.image_path))
     ```
   - Это исключает конфликт между отпусканием кнопки мыши (`mouseReleaseEvent`), обработкой клика и модальным циклом `QDialog.exec()`.
2. **Гарантированный сброс override-курсоров**:
   - При закрытии окна `ImagePreviewDialog` в блоке `finally` бабла чата вызывается принудительный сброс залипших курсоров:
     ```python
     while QApplication.overrideCursor() is not None:
         QApplication.restoreOverrideCursor()
     if parent_win and hasattr(parent_win, "unsetCursor"):
         parent_win.unsetCursor()
     ```
   - Это гарантирует, что курсор `PointingHandCursor` («палец вверх») не зависает во всем главном окне после просмотра изображения.

### 5.9. Диагностика окружения и подавление автозапуска (`DependencyDialog`)

1. **Конфигурация автопроверки**:
   - В `DEFAULT_SETTINGS` (`utils/config_manager.py`) добавлен флаг `"check_dependencies_on_startup": True`.
   - В `utils/config_manager.py` обеспечено динамическое разрешение пути к конфигурационному файлу через `get_config_path()` (вместо жесткой заморозки пути при импорте модуля), что гарантирует изоляцию тестов при переопределении `BASE_DIR`.
2. **Поведение чекбокса «Больше не показывать при запуске» (`cb_dont_show`)**:
   - В `ui/dialogs/dependency_dialog.py` сохранение флага `check_dependencies_on_startup = False` гарантируется при любых сценариях выхода пользователя: нажатии кнопки «Пропустить» (`_on_skip`), кнопке «Готово» (`_on_finished`), закрытии по крестику (`closeEvent`) и отмене (`reject`).
   - Исключены ложные срабатывания и бесконечные рекурсивные циклы событий.

---

## 6. Хранилище данных и RAG (Data Persistence & Context)

### 6.1. Двухконтурный движок сессий (`SQLite WAL + Zero-Fsync JSON Mirror`)

Для устранения накладных расходов диска и блокировок `os.fsync` при частых обновлениях диалогов в `services/session_manager.py` реализована двухконтурная архитектура:

1. **Транзакционное ядро SQLite WAL (`data/memory.db`)**:
   - Режим `PRAGMA journal_mode = WAL; PRAGMA synchronous = NORMAL;`.
   - Таблицы `chat_sessions` и `chat_messages` с индексом `idx_chat_messages_sess`.
   - Скорость записи хода диалога `~0.1 мс`. Поля режимов (`knowledge_sources`, `thought`, `visual_intent`, `character_data`, `generation_params`) сохраняются в JSON-колонках без потерь.
   - Считывание списка сессий в боковой панели выполняется за один SQL-запрос со сверкой `st_mtime`.
2. **Быстрое файловое зеркало (`Zero-Fsync JSON Mirror`)**:
   - Файлы `history/chat_<id>.json` и `outputs/sessions/<id>/session.json` обновляются через атомарный `os.replace` без вызова `os.fsync`, сохраняя совместимость с мобильным шлюзом `mobile_server` и внешним экспортом.
   - При внешнем редактировании файла JSON `load_session()` детектирует изменение `st_mtime` и автоматически обновляет данные в SQLite WAL.
   - При загрузке из JSON-зеркала или SQLite `load_session()` выполняет строгую проверку `isinstance(data, dict)` (с логированием предупреждения и возвратом `None` при повреждённой структуре).
3. **Оптимизация долговременной векторной памяти LanceDB**:
   - Векторные таблицы фактов (`facts`) и ролевых воспоминаний (`rp_memories`) периодически оптимизируются через вызов `table.optimize()`, устраняющий фрагментацию файлов и устаревшие версии строк без деградации скорости семантического поиска.

### 6.2. Персоны и парсинг карточек персонажей (`services/tavern_parser.py`)

- Поддержка стандартов карточек Tavern V1, Tavern V2, Character Card V3 (CCv3) и формата Chub.ai (PNG chunk tEXt/zTXt, JSON, WebP).
- Автоматическая классификация архетипа карточки `detect_card_archetype` (11 архетипов: Fantasy, Cyberpunk, Sci-Fi, LitRPG, Modern/Slice-of-life, etc.), определение пола и POV (первое/третье лицо).
- Извлечение и динамическое подключение встроенных лорбуков (Lorebooks).
- Слотный переводчик `CardTranslator`: пошаговый перевод полей с CJK Quality Gate и защитой плейсхолдеров (`{{char}}`, `{{user}}`).

### 6.3. Контекстное окно, архитектура «Трех якорей» и Static Prefix Anchoring

Для предотвращения деградации ролевой идентичности, контекстной амнезии и потерь KV-кэша в `services/context_window_builder.py` и `services/assistant_prompt_builder.py` реализована модель несменяемых якорей:
1. **System Prompt Anchor (Anchor 1)**: базовые правила личности, ограничения безопасности, доступные микро-скиллы.
2. **Depth-0 Scene Anchor (Anchor 2)**: неизменяемый снимок канонического описания персонажа, стартового окружения и отношений.
3. **User Identity Anchor (Anchor 3)**: профиль пользователя и факты активной персоны.
4. **Динамическое контекстное окно (Sliding CoT Preservation)**:
   - При приближении к лимиту токена контекста старые ходы диалога сжимаются и вытесняются, но цепочки мыслей `<think>` последних $N$ ходов сохраняются для когерентности рассуждений.
5. **Заморозка статического префикса (Static Prefix Anchoring & `<TurnContext>`)**:
   - **Ликвидация инвалидации префикса**: из `SYSTEM_PERSONA_TEMPLATE` удален динамический штамп даты и времени, что делает `system`-сообщение побитово идентичным на каждом ходе диалога и обеспечивает 100% попадание в KV-кэш статического префикса.
   - **Инкапсуляция контекста хода (`<TurnContext>`)**: динамические метаданные текущего хода (штамп времени, структурированный портрет `<UserDossier>`, факты долговременной памяти `<PassiveMemory>` с общим бюджетом `<= 400` токенов и дедупликацией против `<UserDossier>`, фрагменты базы знаний `<KnowledgeBase>`, прикрепленные документы `<AttachedDocument>` и скилл-директивы `[SYSTEM DIRECTIVE]`) упаковываются методом `build_turn_context()` и прикрепляются исключительно к новому словарю последнего пользовательского сообщения (`{**messages[-1], "content": ...}`) без мутации истории в `SessionManager`. Блок `<TurnContext>` никогда не сохраняется в историю сессии.
   - **Ролевая защита (Role Guard)**: в системный промпт внедрена инструкция:
     `- Служебный блок <TurnContext>...</TurnContext> в сообщении пользователя содержит системные метаданные текущего хода (время, память, активный режим). Учитывай их при ответе, но никогда не цитируй эти теги и не воспринимай их как слова самого пользователя.`
   - **Телеметрия KV-кэша и привязка слота**: в `LMStudioClient` передается `"id_slot": 0` и `"stream_options": {"include_usage": True}`, а в цикле чтения SSE извлекаются поля `"usage"` и `"timings"` (`cache_n`, `prompt_n`) из финального чанка, формируя диагностический лог:
     `prompt_tokens=X (KV hit: Y tok, eval: Z tok), completion_tokens=...`
6. **Static Prefix Anchoring в Roleplay (РП-чат)**:
   - **Проблема мутации `messages[0]`**: в исходной логике `RoleplayPromptBuilder.build` блок `recalled_lore_block` (статьи лорбука, динамически найденные по ключевым словам из последнего сообщения пользователя через `RPCastManager.scan_and_tick`) конкатенировался прямо в тело системного промпта `messages[0]`. Поскольку список ключевых слов и найденных статей менялся на каждом ходе, размер и состав `messages[0]` постоянно изменялись. Это сдвигало токенные смещения последующих реплик (`messages[1]` — `first_mes`, реплики диалога), вызывая 100% сброс KV-кэша (`KV hit: 0 tok`), пересчёт `eval` на 7k–10k токенов и рост TTFT до 12.6 с.
   - **Изоляция системного промпта**: в `RoleplayPromptBuilder.build` добавлен параметр `include_dynamic_lore: bool = False`. Системный промпт `messages[0]` строится строго из неизменных констант сессии (ролевая идентичность, архетип, анкета карточки, сценарий, правила отыгрыша, профиль игрока). Его длина, токены и MD5-хэш префикса остаются 100% стабильными на протяжении всего диалога.
   - **Инъекция динамического лора и активного каста в контекст текущего хода**: в `ContextWindowBuilder.get_lm_studio_messages` динамические блоки (`active_cast_block`, `recalled_lore_block`, `meta_context_block`, `scene_memory`) вынесены из `messages[0]` и инжектируются во временную новую копию последнего сообщения пользователя (`{**messages[-1], ...}`) в тегах `<ActiveCast>`, `<RecalledLore>`, `<SceneContext>`, `<SceneMemory>`. При срабатывании `RECALL_TRIGGERS` по `deep_history` системный промпт `messages[0]` не перекомпилируется.
   - **Сохранение чистоты истории**: база данных сессии (`SessionManager`), системный промпт `messages[0]` (Якорь 1) и канонический `first_mes` (`messages[1]`, Якорь 2) остаются побитово неизменными. В результате статический префикс диалога (~1500–3000 токенов) гарантированно попадает в KV-кэш на каждом ходе.
7. **Диагностический контур KV-кэша (`[KV-DIAG]`)**:
   - `services/lm_studio.py` (`chat_completion`): сквозное логирование `id_slot`, имени вызывающей функции (`caller`) и количества сообщений для выявления несанкционированного затирания слота 0 фоновыми службами (`MemoryExtractor`, генерация тегов).
   - `services/process_manager.py` (`_restore_kv_slot_after_start`): логирование параметров восстановления слота (`saved_ngl`, `expected_ngl`, `mtime_diff` и статус валидации) для выявления причин инвалидации дампов при смене NGL после возврата из SD Forge, а также расчёт предела размера дампа с учётом SWA-checkpoint'ов.
   - `services/context_window_builder.py` (`get_lm_studio_messages`): вычисление и логирование MD5-хэша префикса промпта (`messages[0]` и `messages[1]`) для верификации побитовой стабильности начала контекста в рантайме.
8. **Адаптивное ограничение логического окна без перезапуска сервера**:
   - При запуске `llama-server` (`ProcessManager`, `VRAMArbiter`) физический размер `-c` берётся из `LayerBudgeter.get_effective_model_context(model_path)`.
   - При переключении режимов (`Ассистент` 14K / `РП-чат` 24K / `Инженер` 28K) `LMStudioClient` не перезапускает сервер, если выделенный `-c` покрывает лимит режима.
   - В `SessionManager.get_mode_profile`, `TokenBudgetManager` и `ContextWindowBuilder` (для Desktop UI и `mobile_server`) логический предел окна вычисляется как `active_ctx = min(mode_target_ctx, model_effective_ctx)`. При `active_ctx < mode_target_ctx` бюджет `history_tokens` пропорционально масштабируется (`max(2048, int(base * (active_ctx / mode_target_ctx)))`) с гарантированным резервом `>= 2560` токенов под системные якоря и генерацию ответа и логированием `[AdaptiveCtx] Mode '...' clamped by model budget`.

### 6.4. Гибридный поиск RAG (`services/hybrid_search.py`, `services/knowledge_manager.py`)

Поиск по базе знаний Эларии выполняется строго на CPU (0 МБ VRAM, латентность $< 50$ мс) и асинхронно в фоновом потоке воркера (Deferred RAG). Архитектурно пайплайн состоит из двух поисковых веток (BM25 + один Dense-векторизатор) и третьего контура слияния/фильтрации:

```text
[Пользовательский файл]
        │
        ▼
DocumentParser (.pdf, .docx, .doc, .xlsx, .csv, .pptx, .fb2, .txt, .md, .py, .json;
                таблицы DOCX/XLSX/CSV унифицируются через format_markdown_table)
        │
        ▼
MarkdownChunker (500–1400 симв., overlap 150, сохранение кодовых блоков ``` и шапки таблиц)
        │
        ▼
[Запрос пользователя] ──▶ Pre-retrieval Gatekeeper (ранний выход при пустом registry.json;
                          is_conversational_query: small talk <= 3 слов отсекается ДО загрузки
                          FastEmbed на холодном старте и ДО поиска BM25/Dense)
        │
        ├───────────────────────────────────────────┐
        ▼                                           ▼
  Контур 1: BM25Index                         Контур 2: Dense-векторизатор
(Точная частота TF, стемминг                  • Основной: FastEmbed ONNX
 RU/EN, стоп-слова, артикулы,                   (paraphrase-multilingual-MiniLM-L12-v2, 384d, L2)
 hex-коды 0x...)                              • Graceful Fallback (при сбое ONNX): BuiltinDenseVectorizer (256d)
        │                                           │
        └─────────────────────┬─────────────────────┘
                              ▼
                 Контур 3: HybridSearchEngine
                              │
        Weighted Normalized RRF (k=60, w_dense=0.6, w_bm25=0.4)
                              │
        Post-retrieval Gatekeeper (при BM25 == 0: dense >= 0.55 для FastEmbed / >= 0.75 для fallback)
                              │
        KnowledgeManager (триггеры registry.json, Next-Chunk Continuity + Context Stitching,
                          бюджет до 6 чанков / 3600 симв. (синхронизировано с AssistantPromptBuilder),
                          дедупликация overlap и шапок таблиц, Cross-Reference Linker, has_document_anaphora)
                              │
        [RAG-Trace] Диагностическое логирование (ID чанков, скоры, гейткипер)
                              │
                              ▼
            KnowledgeHUDWidget (Неоновые микро-чипы источников в чате)
```

### 6.5. Архитектура междиалоговой долговременной памяти

Междиалоговая долговременная память обеспечивает накопление, семантический поиск и актуализацию персональных фактов о пользователе («Элария помнит детали между перезапусками и разными чатами») без расхода видеопамяти (0 МБ VRAM). Подсистема охватывает дуальное хранилище данных, асинхронную экстракцию на базе локальной LLM, прецизионный векторный поиск, транзакционное управление и визуальный фидбек в интерфейсе.

```mermaid
flowchart TD
    subgraph Capture["1. Ввод и маршрутизация"]
        UserMsg["Реплика пользователя"] --> CmdCheck{"is_memory_command?<br>(«Запомни...», «Забудь...»)"}
        CmdCheck -- "Да" --> TaskLife["TaskLifecycleController<br>(handle_memory_command)"]
        CmdCheck -- "Нет" --> DeferRAG["Deferred Context Assembly<br>(run_assistant_inference_deferred)"]
    end

    subgraph MemoryMgmt["2. Управление памятью (Синхронно / Быстро)"]
        TaskLife --> CleanQ["clean_forget_query<br>(очистка стоп-фраз, ё -> е)"]
        CleanQ --> SmartDel["delete_facts_smart"]
        SmartDel --> SubMatch{"Подстрочный поиск<br>в SQLite"}
        SubMatch -- "Найдено" --> ExecDel["Удаление из SQLite + LanceDB"]
        SubMatch -- "0 совпадений" --> LanceFallback["Семантический фоллбэк<br>LanceDB cosine <= 0.45"]
        LanceFallback --> ExecDel
        ExecDel --> SystemResp["Ответ: «Забыла: ...»<br>(Подавление MemoryExtractor)"]
    end

    subgraph DeferredPipeline["3. Отложенный контекст (В потоке воркера)"]
        DeferRAG --> MemSearch["MemoryDB.search_relevant_facts<br>(FastEmbed ONNX 384d, normalize_l2)"]
        MemSearch --> LanceCosine["LanceDB .metric('cosine')<br>Порог dist <= 0.64 (RP <= 0.58)"]
        LanceCosine --> PromptInj["Инъекция в messages[-1] (&lt;TurnContext&gt;)<br>&lt;PassiveMemory&gt; (Естественный стиль)"]
        LanceCosine --> ChipMeta["_pending_knowledge_sources<br>(is_memory=True, title, text)"]
    end

    subgraph AsyncExtractor["4. Фоновая экстракция фактов (Low Priority)"]
        DeferRAG --> TQ["TaskQueueWorker<br>(enqueue priority=LOW)"]
        TQ --> Extractor["MemoryExtractor.extract_facts_async<br>(LLM Prompt + Reasoning Guard)"]
        Extractor --> FactFilter{"Новый факт?<br>cosine dist < 0.15 ?"}
        FactFilter -- "Дубликат" --> Skip["Пропуск записи"]
        FactFilter -- "Новый" --> AddFact["MemoryDB.add_fact<br>(normalize_l2 -> SQLite + LanceDB)"]
    end

    subgraph ChatUI["5. Интерфейс (UI)"]
        ChipMeta --> PurpleChip["KnowledgeSourceChip<br>(Фиолетовый неоновый бейдж)"]
        PurpleChip --> FactDialog["MemoryFactPreviewDialog<br>(Просмотр воспоминания)"]
    end
```

#### 6.5.1. Топология хранения и транзакционная целостность
Хранилище памяти организовано по дуальной гибридной схеме в каталоге `data/`:
1. **Реляционное ядро (`data/memory.db`, SQLite WAL)**:
   - Таблица `user_memory`: `id`, `fact`, `created_at`, а также поля версионирования и разрешения конфликтов (`category`, `slot_key`, `status` (`'active'` | `'superseded'`), `superseded_by`, `updated_at`, `confidence`) с индексами `idx_user_memory_status_cat` и `idx_user_memory_slot`. Используется закрытый реестр слотов `ALLOWED_MEMORY_SLOTS` (`user_name`, `os`, `cpu`, `gpu`, `vram_ram`, `primary_language`, `gui_framework`, `ide_editor`, `current_project`, `communication_style`) с нормализацией `normalize_memory_slot()` (`"none"`, `""`, неизвестные значения → `None`) и семантической защитой вытеснения (`cosine dist <= 0.65`, несовместимые факты сбрасываются в `slot_key=None` без затирания слота).
   - Таблица `user_dossier`: `key PRIMARY KEY` (`profile_context`, `goals_plans`, `interests_preferences`, `manual_summary`, `style_metrics`, служебный флаг `__meta_dirty__`), `value_json`, `updated_at`, с прозрачным чтением и миграцией legacy-ключей (`stack_hardware`, `projects_goals`, `preferences_taboos`) через `DOSSIER_SECTION_LABELS` и `extract_canonical_dossier_sections()`.
   - Таблица `rp_memory`: эпизодические воспоминания ролевого режима с привязкой к `session_id`.
   - **Управление дескрипторами соединений и миграция схемы**: доступ к SQLite строго инкапсулирован через генератор-контекст `@contextlib.contextmanager def _get_connection(self)`. В блоке `finally` гарантирован вызов `conn.close()`, что исключает утечки дескрипторов файлов и ошибки `[WinError 32]` при очистке временных баз данных в тестах и на платформе Windows. При инициализации `MemoryDB._init_db()` выполняется идемпотентная проверка схемы `user_memory` и `reminders` через `PRAGMA table_info(...)` с автомиграцией недостающих колонок.
2. **Векторный индекс (`data/vector_memory/`, LanceDB) и ленивый `BM25Index`**:
   - Таблицы `facts` (`id`, `text`, `vector`) и `rp_memories` (`id`, `session_id`, `text`, `vector`, `timestamp`) с оптимизацией фрагментов через `table.optimize()` (без побочного вызова `sync_and_reindex_facts()`).
   - Гибридный поиск `MemoryDB.search_relevant_facts(..., use_hybrid=True)` объединяет LanceDB (`metric("cosine")`, `dist <= 0.64`) и ленивый `BM25Index` (из `services/hybrid_search.py`, с `is_conversational_query`) через Weighted Normalized RRF (`k=60`, `w_dense=0.6`, `w_bm25=0.4`) с бонусом свежести `+0.08` для фактов моложе 7 дней и строгой пост-фильтрацией по `COALESCE(status, 'active') = 'active'` в SQLite.

#### 6.5.2. Векторизация, метрика расстояний и калиброванные пороги
1. **Эмбеддер на CPU**: модель `paraphrase-multilingual-MiniLM-L12-v2` (384 измерения) через рантайм `fastembed.TextEmbedding` (ONNX Runtime, строго execution provider CPU). Потребление VRAM равно 0 МБ.
2. **Сквозная $L_2$-нормализация векторов**:
   $$\mathbf{v}_{\text{norm}} = \frac{\mathbf{v}}{\|\mathbf{v}\|_2 + \epsilon}, \quad \epsilon = 10^{-12}$$
   Нормализация применяется единообразно в функции `normalize_l2()`:
   - При добавлении факта (`add_fact`).
   - При семантической дедупликации перед записью.
   - При вычислении поискового вектора запроса пользователя в `search_relevant_facts`.
3. **Косинусная метрика в LanceDB**:
   Поиск выполняется строго с вызовом `.metric("cosine")`. Для нормализованных векторов косинусное расстояние $D_{\text{cosine}} = 1 - \cos(\mathbf{u}, \mathbf{v}) \in [0, 2]$.
4. **Пороговая калибровка**:
   - **Порог дедупликации при записи**: $D_{\text{cosine}} < 0.15$. Если семантически эквивалентный факт уже есть в базе, запись пропускается, предотвращая засорение векторного индекса тавтологиями.
   - **Порог релевантности для Ассистента (Элария)**: $D_{\text{cosine}} \le 0.64$ (соответствует косинусному сходству $\ge 0.36$). Гарантирует извлечение фактов даже при непрямой формулировке вопроса (например, «Ты знаешь что-нибудь про Т-34?» находит факт «пользователь интересуется танком Т-34-85»).
   - **Порог релевантности для ролевого режима (RP)**: $D_{\text{cosine}} \le 0.58$ (более строгая фильтрация для защиты канона сцены).

#### 6.5.3. Независимая ленивая инициализация (Decoupled Deferred Initialization)
Ранее в системе существовала скрытая зависимость инициализации: при обращении `KnowledgeManager` к общему движку эмбеддингов кэшировался синглтон модели `_EMBED_MODEL`, в результате чего вызов `MemoryDB._get_embedding_engine()` считал подсистему готовой и пропускал создание таблиц LanceDB (`_LANCE_TABLE is None`). Это приводило к молчаливому возврату пустого списка фактов `[]` в десктопном диалоге без каких-либо ошибок в логах.

В рамках ADR-25 инициализация полностью разделена:
- Метод `_init_lance_tables()` проверяет и подключает таблицы `_LANCE_TABLE` и `_RP_TABLE` независимо от наличия модели векторизации.
- Метод `_get_embedding_engine()` гарантирует вызов `_init_lance_tables()` при каждом обращении.
- Внедрено прозрачное диагностическое логирование:
  ```text
  [MemoryDB] Поиск: найдено 2 факт(ов), best_dist=0.281
  [AssistantFlow.Deferred] Память: передано 2 факт(ов) в контекст
  ```

#### 6.5.4. Умное удаление фактов и семантический фоллбэк (`delete_facts_smart`)
Удаление фактов через прямое обращение пользователя («Забудь, где я живу», «Удали из памяти про Т-34») детерминировано двухэтапным алгоритмом:
1. **Нормализация и очистка запроса (`clean_forget_query`)**:
   - Удаление речевых префиксов и командных конструкций через регулярные выражения: `^(?:удали|забудь|сотри|стереть)\s+из\s+памяти(?:[,\s]+|$)`, `^(?:забудь|удали|сотри|стереть)\s+`, а также связок `^(?:о\s+том[,\s]+что|про|что\s+я|что|о|об)\s+`.
   - Нормализация букв `ё` $\rightarrow$ `е`.
   - Очистка обрамляющих кавычек и лишних пробелов.
2. **Двухэтапный поиск удаляемых записей**:
   - **Этап 1: Подстрочный поиск в SQLite**: поиск записей по `lower(fact) LIKE %cleaned%`.
   - **Этап 2: Семантический фоллбэк в LanceDB**: если подстрочный поиск дал 0 результатов, выполняется векторный поиск `search_relevant_facts(cleaned_query, max_distance=0.45)`.
3. **Атомарная синхронизация и экранирование**:
   - Удаление записей из SQLite по найденным `id`.
   - Удаление из таблицы LanceDB через `table.delete(f"id IN ({id_list})")` с экранированием одинарных кавычек `escape_sql_literal()`, что полностью предотвращает синтаксические ошибки LanceDB при наличии апострофов в фактах.
   - Формирование точного текстового подтверждения: пользователю возвращается перечень реально удаленных формулировок (`«Забыла: ...»`).

#### 6.5.5. Жизненный цикл экстрактора и защита очередей
1. **Подавление экстракции на управляющих репликах (`is_memory_command`)**:
   - Реплики, начинающиеся со слов «запомни», «забудь», «удали из памяти», «сотри из памяти», «очисти память», «покажи память», перехватываются контроллером `TaskLifecycleController.handle_memory_command()` и исполняются локально без отправки запроса в LLM.
   - Для таких реплик фоновая задача `MemoryExtractor` не запускается.
   - Системные подтверждения Ассистента («Запомнила: ...», «Забыла: ...», «Память полностью очищена») распознаются функцией `is_memory_confirmation()` и фильтруются из истории сообщений, предотвращая засорение базы фактами о самом факте сохранения.
2. **Защита от вытеснения в очереди задач**:
   - При отправке пользователем очередного сообщения метод `MainWindow._on_send_clicked()` прерывает незавершенные генерации, но защищает фоновые задачи памяти:
     ```python
     self.task_queue.abort_tasks_by_type("all", exclude_types={"memory_extraction", "memory_sync"})
     ```
   - Это гарантирует, что асинхронный анализ предыдущего хода успешно завершится и факт будет зафиксирован в долговременной памяти, даже если пользователь быстро набирает следующий вопрос.

#### 6.5.6. Визуализация в интерфейсе (Капсулы `KnowledgeSourceChip` в `KnowledgeHUDWidget`)
При извлечении фактов из памяти или чанков из базы знаний в бабле ответа отображается прозрачный контейнер `KnowledgeHUDWidget` на базе `FlowLayout` (без внешней рамки) с переносимым рядом капсул `KnowledgeSourceChip` (`border-radius: 10px`):
- **Чип памяти (`is_memory=True`)**: единый маркер `🧠 Память #N` без дублирующей иконки, фон `rgba(168, 85, 247, 0.10)`, граница `1px solid rgba(168, 85, 247, 0.25)`, текст `#C084FC`.
- **Чип документа (`is_memory=False`)**: векторная иконка документа/книги (`FIF.DOCUMENT` / `SafeFIF.BOOK_SHELF`) и имя файла с номером фрагмента, фон `rgba(0, 240, 255, 0.08)`, граница `1px solid rgba(0, 240, 255, 0.24)`, текст `#38BDF8`.
- **Интерактивность**: наведение и клик показывают `QToolTip` с цитатой (для памяти — список фактов, для документов — источник, номер фрагмента и релевантность), без попытки открытия несуществующего файла для памяти.

#### 6.5.7. Промпт-инженерия `<PassiveMemory>`
Блок воспоминаний `<PassiveMemory>` упаковывается внутрь `<TurnContext>` и инжектируется в эфемерную копию последнего сообщения пользователя (`messages[-1]["content"]`), не нарушая побитовую статичность `messages[0]` (Static Prefix Anchoring):
```text
<PassiveMemory>
- Пользователь интересуется историей бронетехники и танком Т-34-85
- Пользователя зовут Алексей
</PassiveMemory>
```
Директива в `SYSTEM_PERSONA_TEMPLATE` смягчена:
> «Факты из блока <PassiveMemory> содержат долговременные знания о пользователе. Используй их естественно и ненавязчиво, если контекст диалога делает это уместным, или когда пользователь задаёт прямые вопросы о себе или связанных темах.»

Это исключает искусственное игнорирование фактов моделью при живом общении.

#### 6.5.8. Консолидация портрета в простое, стиль общения и ручное редактирование
1. **Фоновый консолидатор `MemoryConsolidator` (`services/memory_consolidator.py`)**:
   - Запускается через `VRAMArbiter.schedule_idle_consolidation()` после простоя `IDLE_CONSOLIDATION_DELAY_SEC = 90.0` (в `pytest` автопланирование отключено), а также при старте приложения через `VRAMArbiter.schedule_idle_consolidation_if_dirty()` в `MainWindow._release_startup_barrier()`, если в БД уже выставлен `__meta_dirty__ == True`.
   - **Надёжный цикл перепланирования и защита от самоблокировки**: при отказе `can_run_consolidation()` в `_on_idle_timer()` или `run_consolidation_task()` причина логируется на уровне `INFO`, а при активной очереди и `is_dossier_dirty() == True` таймер простоя автоматически перепланируется с сохранением `_idle_generation`. При проверке `tq.current_task` передаётся `current_task=task`, чтобы выполняемая задача `memory_consolidation` не блокировала сама себя причиной `task_queue_busy`, но уступала другим задачам.
   - **Защита от гонок (TOCTOU) и запущенного Forge**: двойная проверка `can_run_consolidation()` (на таймере и первой строкой в `run_consolidation_task`) требует `is_dossier_dirty() == True`, `GPUOwner.LLM`, уже загруженную активную LLM и пустую очередь задач; никогда не выгружает Forge и не будит выгруженную LLM.
   - **Локальное прерывание HTTP-потока и телеметрия `[LMS-SERVICE]`**: вызовы `MemoryExtractor` (`slot_enum = ["none"] + sorted(ALLOWED_MEMORY_SLOTS)`) и `MemoryConsolidator` (`max_tokens=500`) используют `stream=True`, `enable_thinking=False`, `id_slot=None`, короткий таймаут `(3.0, 45.0)`, параметр `purpose` (логирование `[LMS-SERVICE] START / DONE / ABORTED`) и локальный `abort_event` (`task.is_aborted`). Локальный watcher в `LMStudioClient.chat_completion()` закрывает только `resp` данного вызова при отмене, не затрагивая глобальный `_is_aborted`, `_is_model_unloaded` и `is_oom_failure`.
   - **Универсальные секции (SSOT) и Non-Destructive Merge**: консолидация формирует 4 универсальные секции `DOSSIER_SECTION_LABELS` (`profile_context` / «Профиль и среда», `goals_plans` / «Дела и планы», `interests_preferences` / «Интересы и предпочтения», `manual_summary` / «Дополнительно») с явным запретом переносить игры/хобби в «Профиль и среда» (пустые категории возвращают `""`). При слиянии учитываются как канонические, так и legacy-ключи (`stack_hardware`, `projects_goals`, `preferences_taboos`), после чего legacy-ключи удаляются и `clear_dossier_dirty()` вызывается только после успешной записи.
2. **CPU-трекер стиля общения (`update_user_style_metrics`)**:
   - Работает строго в режиме Ассистента (`mode == "assistant"`, игнорируя `engineer` и `roleplay`), вычисляя EMA ($\alpha = 0.15$) для `avg_chars`, `code_ratio`, `question_ratio`, `sample_count` в `user_dossier['style_metrics']` (0 МБ VRAM, без выставления `dossier_dirty`).
   - При `sample_count >= 5` фасад `UserProfileManager.get_effective_dossier_context()` добавляет компактную строку стиля в `<UserDossier>`.
3. **Разделение контуров в `UserSettingsDialog` («О себе» vs «Знания о вас») и честная синхронизация удаления**:
   - Поле **«О себе»** (`asst_bio_input`) хранится в `UserProfileManager` (`data/user_profiles.json`) и попадает в статичный `<UserInfo>` (`messages[0]`).
   - Поле **«Знания о вас»** (`asst_knowledge_input`) загружает полный срез `get_editable_knowledge_summary()` (канонические секции `user_dossier` + все непокрытые активные факты из `user_memory`) с кнопкой обновления `btn_refresh_knowledge`.
   - При ручном редактировании `save_manual_knowledge_summary()` (строго при реальном изменении текста, без холостой перезаписи при смене имени/аватара) синхронно удаляет убранные пользователем факты из SQLite `user_memory`, `LanceDB` (`facts`) и сбрасывает `_bm25_index`, а при полной очистке поля вызывает `clear_all()` и `clear_dossier_dirty()`.

#### 6.5.9. Эпизодическая память ролевого режима (`rp_memory` / `rp_memories`, `RPCastExtractor`, `RPCastManager`)
1. **Векторная память сессии (`MemoryDB.add_rp_memory`, `search_rp_memories`)**:
   - Таблица `rp_memory` в SQLite включает колонку `category TEXT DEFAULT 'general'` (автомиграция через `PRAGMA table_info`).
   - Поиск и запись в LanceDB `rp_memories` используют `_normalize_l2()` и `.metric("cosine")` с гибридным объединением (`BM25Index` + Dense RRF, `k=60`, `w_dense=0.6`, `w_bm25=0.4`) и обязательной пост-фильтрацией по активным строкам `rp_memory` для данного `session_id`.
   - При достижении лимита записей на сессию (`max_per_session=100`) приоритетно вытесняются самые старые записи с категорией не из `("story_milestone", "relationship_shift")`.
2. **Изоляция сессий и смен персон в РП**:
   - В `RPCastExtractor` используется ограниченный словарь подписей последнего хода по сессиям (`_last_turn_signatures: Dict[str, str]`, до 64 `session_id`), а вызов LLM работает в прерываемом потоковом режиме (`stream=True`, `purpose="rp_cast_extraction"`, `abort_event=task.is_aborted`).
   - В `mobile_server/services/chat_service.py` (`_trigger_rp_cast_extractor`) вызов `RPCastExtractor.extract_cast_async()` синхронизирован с десктопом.
   - В `RPCastManager.load_cast()` отслеживается `active_persona_key`: при смене персоны игрока внутри той же сессии автоматически сбрасываются `player_state` и `relationship_context` с сохранением локации, мира и общего каста сцены.
3. **Автовосстановление, безопасная очистка и реиндексация LanceDB (`_open_or_recover_lance_table`, `reconcile_lancedb_from_sqlite`)**:
   - Инициализация таблиц `facts` и `rp_memories` изолирована через `_open_or_recover_lance_table()` (`services/memory_db.py`): при сбое `open_table()` на повреждённом каталоге `.lance` (например, без `.manifest` после прерванного удаления) таблица автоматически сбрасывается (`drop_table` / очистка каталога) и пересоздаётся с `mode="overwrite"` без отключения исправной второй таблицы.
   - При срабатывании восстановления (`was_recovered=True`) запускается фоновый поток `LanceReconcileWorker` (`reconcile_lancedb_from_sqlite()`), который батчами восстанавливает векторный индекс из канонических таблиц SQLite WAL (`user_memory` / `rp_memory`): эмбеддинги `FastEmbed` вычисляются вне `_LANCE_LOCK`, а запись в LanceDB выполняется под `_LANCE_LOCK` с дедупликацией по `id` и поэтапным логированием сбоев (`open_table`, `drop_table`, `rmtree`, `create_table_overwrite`, `sqlite_read`, `embed`, `lancedb_add`).
   - В `CleanCacheDialog` (`ui/dialogs/clean_cache_dialog.py`) сброс `rp_memories` при отсутствии РП-чатов выполняется через `db.drop_table("rp_memories")` под `_LANCE_LOCK` (с разбором `ListTablesResponse.tables` и обнулением `_RP_LANCE_TABLE = None`) вместо прямого `shutil.rmtree()`.

### 6.6. Архитектура генерации арта сцены в РП-чате и дата-дривен диалекты (Data-Driven Prompt Dialect Resolution)

В ролевом режиме (РП-чат) генерация фонового арта текущей сцены по кнопке «Арт сцены» или по inline-тегу `[IMAGE_PROMPT: ...]` (либо кадру от `RPCastExtractor`) представляет собой разветвлённый конвейер взаимодействия UI-контроллера, языковой модели (LLM), Арт-директора и диффузионного движка (Forge).

```mermaid
flowchart TD
    subgraph UI_RP["1. Источники визуального намерения в РП-чате"]
        ModelTag["Ответ модели с тегом<br>[IMAGE_PROMPT: ...]"] --> TagFilter["TextRegexFilter.extract_image_prompt()<br>-> prepare_roleplay_inline_art_intent()"]
        TagFilter --> ReadyIntent["Готовый VisualIntent<br>(или кадр от RPCastExtractor)"]
        UserClick["Клик: «Арт сцены»<br>(без готового VisualIntent)"] --> OnReq["HardwareEngineMixin._on_scene_art_requested()<br>-> постановка _scene_art_pipeline() в очередь"]
        ReadyIntent --> OnReq
    end

    subgraph Ephemeral["2. Эфемерный Арт-директор (только если v_payload is None)"]
        OnReq --> HasIntent{"v_payload уже есть?"}
        HasIntent -- "Нет" --> GenEphemeral["RoleplayFlowControllerMixin<br>._generate_ephemeral_rp_art_prompt()"]
        GenEphemeral --> CleanCtx["Очистка реплики сцены<br>(re.sub: stats, thought, служебные теги)"]
        CleanCtx --> ResolveProfile["AssistantPromptBuilder<br>.resolve_gallery_target_profile()<br>(сброс 'realistic' -> None, конфиг/ModelRouter)"]
        ResolveProfile --> DialectRes["resolve_prompt_dialect(arch, style_desc)<br>• sd15 / 1.5 -> tags<br>• booru markers -> tags<br>• prohibition filtering (avoid, do not use, не использ*)"]
        DialectRes --> Directive["RoleplayPromptBuilder<br>.get_cinematic_scene_directive(..., model_hint)<br>• Инъекция STYLE GUIDANCE"]
        Directive --> ServiceLLM["LMStudioClient.chat_completion()<br>• enable_thinking=False (подавление CoT)<br>• id_slot=None (сохранение KV-слота 0 диалога)<br>• без assistant prefill (серверный --jinja / --reasoning-format)"]
        ServiceLLM --> ExtractPrompt["Разбор JSON в VisualIntent<br>(prompt, face_prompt, hands_prompt, ar, suggested_model)<br>или regex-fallback"]
    end

    subgraph Guard_Render["3. Fail-Fast Guard и диффузионный рендеринг"]
        HasIntent -- "Да" --> VRAMGuard{"v_payload или raw_prompt<br>не пусты? (Fail-Fast Guard)"}
        ExtractPrompt --> VRAMGuard
        VRAMGuard -- "Пусто / Сбой" --> AbortNoVRAM["Прерывание без выгрузки LLM<br>(run_forge_art_generation НЕ вызывается)"]
        VRAMGuard -- "Готово" --> RunForge["run_forge_art_generation()<br>-> ArtDirector (plan / plan_from_visual_intent)"]
        RunForge --> ReleaseLLM["VRAMArbiter.release_llm_for_diffusion()"]
        ReleaseLLM --> ForgeRender["ForgeClient.text_to_image()<br>(Рендеринг сцены в Forge)"]
    end
```

#### 6.6.1. Служебные вызовы LLM, Structured JSON и защита диалогового слота
- **Чистый Structured JSON Output (`ART_DIRECTOR_RP_SCENE_JSON_SCHEMA`)**: `RoleplayPromptBuilder.get_cinematic_scene_directive()` и `_generate_ephemeral_rp_art_prompt()` формируют директивы строго под JSON-схему (`scene_prompt`, `face_prompt`, `hands_prompt`, `negative_prompt`, `aspect_ratio`, `suggested_model`, `is_self_portrait`) без инструкций, примеров и запретов устаревшей обёртки `[IMAGE_PROMPT: ...]`, что исключает конфликт форматов и утечку тега внутрь `scene_prompt` (плюс защитная очистка хвоста `[IMAGE_PROMPT: ...]` при разборе JSON и fallback на `TextRegexFilter.extract_image_prompt()` при сбое парсинга JSON).
- **Подавление режима рассуждений (`enable_thinking=False`)**: для вторичных задач (извлечение каста персонажей `RPCastExtractor`, генерация эфемерного арт-промпта `_generate_ephemeral_rp_art_prompt`, суммаризация) рассуждения модели принудительно отключаются через `resolve_effective_thinking(..., explicit_override=False)`. Это исключает замусоривание служебного JSON-ответа CoT-токенами и экономит время пользователя.
- **Отказ от Assistant Prefill**: принудительная вставка `{"role": "assistant", "content": "<think>\n\n</think>\n\n"}` в `LMStudioClient.chat_completion()` полностью удалена; подавление рассуждений выполняется на уровне сервера через `--jinja`, `--reasoning-format deepseek` и `chat_template_kwargs`, что также исключает конфликты с JSON-грамматикой (`response_format`).
- **Изоляция диалогового KV-слота (`id_slot=None`)**: диалог пользователя привязан к слоту 0 (`id_slot=0`) для быстрого кэширования префикса. Служебные подзапросы передают `id_slot=None`, направляясь в свободные эфемерные слоты инференс-сервера и не вытесняя кэшированный контекст активной беседы.

#### 6.6.2. Fail-Fast Guard арбитража видеопамяти
Контроллер `HardwareEngineMixin._on_scene_art_requested()` ставит в очередь задачу `HardwareEngineMixin._scene_art_pipeline()`. Внутри `_scene_art_pipeline()` перед вызовом `run_forge_art_generation()` (где происходит дорогостоящая выгрузка LLM через `VRAMArbiter.get_instance().release_llm_for_diffusion()`) выполняется проверка `if not v_payload and not (raw_prompt or "").strip():`. Если генерация эфемерного промпта вернула пустую строку или завершилась сбоем, процесс рендеринга прерывается немедленно: LLM остаётся в VRAM, не вызывая бесполезных и долгих циклов выгрузки и повторной загрузки модели.

#### 6.6.3. Единый SSOT-перехватчик арт-тегов и устойчивость к опечаткам
В `services/regex_filter.py` стандартизирована константа `IMAGE_TAG_LABEL_PATTERN`:
- Перехватывает любые формы тегов: `[IMAGE_PROMPT: ...]`, `[IMAGE_PROP: ...]`, `[IMAGE_PROMT: ...]`, `[IMG_PROMPT: ...]`, `[img_prop: ...]`.
- Регулярное выражение скомпилировано с флагом `re.IGNORECASE`.
- Предоставлен централизованный метод `TextRegexFilter.strip_image_tags(text)`, гарантирующий удаление тегов арта из диалогового пузыря (`chat_bubble_builder.py`) и контекста последующих ходов (`context_window_builder.py`).

#### 6.6.4. Data-Driven определение диалекта промпта (`resolve_prompt_dialect`)
Вместо захардкоженных списков моделей в коде архитектурное решение опирается на данные конфигурации модели (`architecture` и `routing_description`):
1. Если нормализованная `architecture` равна `"sd15"` или `"1.5"`, всегда возвращается диалект `"tags"`.
2. Для других архитектур (SDXL, Pony и др.) строка `routing_description` разбивается на фрагменты по `[.;!\n]+`, отфильтровываются фрагменты с запретами (`avoid`, `never use`, `do not use`, `don't use`, `не использ*`). Это предотвращает ложные срабатывания, когда описание модели содержит запрет вида «Avoid Danbooru tags».
3. Оставшийся фрагмент проверяется на наличие маркеров тегов (`danbooru`, `e621`, `booru`, `1girl`, `1boy`). При их обнаружении выбирается диалект `"tags"`, в остальных случаях — `"phrases"`.
4. В `_generate_ephemeral_rp_art_prompt()` устранена ловушка технического плейсхолдера `"realistic"`: при значении `"realistic"` параметр `selected_forge_checkpoint` сбрасывается в `None` и передаётся в `resolve_gallery_target_profile(..., check_config_fallback=True)`, что при отсутствии ручного выбора в конфиге (режим «Авто») обеспечивает честный подбор модели через `ModelRouter.match_prompt()` по контексту текущей сцены (`clean_ctx`).

### 6.7. Архитектура 3-слойного раздельного промптинга ADetailer через Structured JSON Output

В режимах Ассистента и РП-чата («Арт сцены») генерация визуальных образов переведена на 3-слойную архитектуру раздельного инпейнта ADetailer (Scene, Face, Hands) через строгий структурированный вывод JSON (`response_format`). Это устранило взаимное загрязнение кропов лица и рук токенами общего описания кадра и обеспечило физическую изоляцию визуальной ДНК персонажа.

```mermaid
flowchart TD
    subgraph LLM_JSON["1. Генерация Structured JSON Output"]
        Directive["Директива Арт-директора<br>(GALLERY / CINEMATIC / RP)"] --> LLMReq["LMStudioClient.chat_completion()<br>• response_format: ART_DIRECTOR_ASSISTANT_JSON_SCHEMA<br>• enable_thinking=False, temp=0.4"]
        LLMReq --> JSONStream["SSE-стриминг JSON"]
    end

    subgraph StreamingFilter["2. Инкрементальное потоковое извлечение"]
        JSONStream --> StreamFilter["StreamArtTagFilter<br>• Извлечение reply_ru на лету<br>• Декодирование escape-символов<br>• Изоляция служебных JSON-ключей"]
        StreamFilter -->|chunk_to_render| Bubble["Чат-бабл (append_stream_chunk)<br>Мгновенный рендер реплики Эларии"]
        StreamFilter -->|flush| Sanitizer["sanitize_assistant_art_and_markdown()<br>parse_structured_art_response()"]
    end

    subgraph VisualIntentLayer["3. Контракт VisualIntent и диспетчеризация"]
        Sanitizer --> VIntent["VisualIntent<br>• prompt (общая сцена)<br>• face_prompt (7-14 тегов лица)<br>• hands_prompt (6-12 тегов кистей)<br>• aspect_ratio, suggested_model, user_neg"]
    end

    subgraph DirectorResolution["4. Изоляция слотов в ArtDirector"]
        VIntent --> ResolveFace["Слот Лица (resolved_face_prompt)<br>• [SKIP] -> ad_model='None'<br>• ELARIA_VISUAL_DNA / Comp DNA<br>• LoRA strictly at #1<br>• llm_guidance (до 6 тегов)"]
        VIntent --> ResolveHands["Слот Рук (resolved_hands_prompt)<br>• Override модели (adetailer_hands_prompt)<br>• [SKIP] -> ad_model='None'<br>• Изоляция от DNA лица/фона<br>• Анатомический негатив (bad hands...)"]
    end

    subgraph Plan_Forge["5. GenerationPlan и payload Forge"]
        ResolveFace --> GenPlan["GenerationPlan<br>• ad_prompt = resolved_face_prompt<br>• adetailer_hands_prompt = resolved_hands_prompt<br>• ad_source, adetailer_hands_source"]
        ResolveHands --> GenPlan
        GenPlan --> ForgePayload["GenerationPlan.to_forge_kwargs()<br>• face_slot: [ad_model, prompt, neg]<br>• hand_slot: [ad_model, prompt, neg]<br>• [SKIP] -> ad_model='None'"]
        ForgePayload --> ForgeExec["ForgeClient.text_to_image()<br>Лог: slots_summary -> SlotN(SKIPPED)"]
    end
```

#### 6.7.1. Схема Structured JSON Output
Для языковой модели определены две строгие JSON-схемы:
1. `ART_DIRECTOR_ASSISTANT_JSON_SCHEMA` (`strict: True`):
   - `reply_ru` (string) — 1 живая фраза Эларии на русском языке для чата («Секунду, перевожу образ в кадр...»).
   - `scene_prompt` (string) — 12–26 английских тегов всей композиции (освещение, окружение, план, ракурс, стиль).
   - `face_prompt` (string) — 7–14 английских тегов строго для кропа лица (глаза, взгляд, причёска, эмоция, кожа, свет; без одежды, рук и фона; `""` если лица нет).
   - `hands_prompt` (string) — 6–12 английских тегов строго для кистей рук (пальцы, хват, предмет, свет; без лица и фона; `""` если руки скрыты).
   - `negative_prompt` (string) — исключения пользователя («без X») или сгенерированные моделью теги исключений. Транслируются в `v_intent.user_neg`, сохраняются в метаданных кадра и передаются флагом `--neg` в контекст последующих реплик ассистента.
   - `aspect_ratio` (string, enum: `portrait`, `square`, `wide`, `cinematic`, `ultrawide`).
   - `suggested_model` (string) — идентификатор стиля/чекпоинта.
   - `is_self_portrait` (boolean) — флаг селфи/автопортрета Эларии.
2. `ART_DIRECTOR_RP_SCENE_JSON_SCHEMA` — специализированная схема без поля `reply_ru` для фонового инференса арт-сцен в ролевом режиме.

#### 6.7.2. Раздельное разрешение и анатомическая изоляция слотов
В `ArtDirector.plan_from_visual_intent()` реализована независимая сборка промптов:
- **Слот лица (`face_slot`)**:
  - При `face_prompt == ""` выставляется маркер `[SKIP]` (лицо не детектируется и не инпейнтится).
  - При наличии тегов добавляется `ELARIA_VISUAL_DNA` (для селфи) или companion DNA (в RP), подмешивается `llm_guidance` (до 6 тегов), а все LoRA выставляются строго на 1-ю позицию промпта.
  - При отсутствии `face_prompt` — безопасный fallback на общий `final_positive`.
- **Слот рук (`hand_slot`)**:
  - Наивысший приоритет имеет ручной override из профиля модели (`adetailer_hands_prompt`), сохраняющий совместимость с кастомными моделями.
  - При `intent.hands_prompt == ""` выставляется `[SKIP]`.
  - При наличии тегов из JSON: промпт очищается от кириллицы, добавляется `llm_guidance` и LoRA на 1-ю позицию **без** визуальной ДНК лица и без описания фона.
  - Негативный промпт рук (`adetailer_hands_negative_prompt`) автоматически дополняется анатомической защитой кистей (`bad hands, mutated hands, extra fingers, fused fingers, missing fingers, poorly drawn hands, malformed hands, deformed fingers`), исключая деформации при инпейнте.

#### 6.7.3. Потоковое извлечение `reply_ru` в `StreamArtTagFilter`
Чтобы исключить задержку диалога во время генерации JSON, в `StreamArtTagFilter` внедрен потоковый декодер:
- При обнаружении ведущей `{` фильтр переходит в `_json_mode = True`, удерживая исходный JSON-буфер от попадания в чат.
- До закрытия строки `reply_ru` парсер инкрементально считывает и декодирует символы (включая escape-последовательности `\"`, `\n`, `\t`, `\\`, `\uXXXX`), немедленно отправляя дельту `new_piece` в UI-виджет бабла.
- При обнаружении закрывающей кавычки `_json_reply_closed = True` парсер полностью подавляет все служебные ключи (`scene_prompt`, `face_prompt` и т.д.).
- При завершении потока (`flush()`) буфер очищается, а в случае непредвиденного сбоя генерации JSON срабатывает безопасный фоллбэк на `parse_structured_art_response` или дефолтную фразу.

#### 6.7.4. Диагностическое логирование и паспорт слотов
- **Парсер JSON (`services/assistant_flow.py`)**: `logger.info` фиксирует успешный разбор с флагами (`ar`, `face=bool`, `hands=bool`, `self=bool`), а при обнаружении устаревшего тега выводится `logger.warning` о fallback на `[IMAGE_PROMPT]`.
- **Паспорт ArtDirector (`services/art_director/director.py`)**: метод `_format_adetailer_log_blocks()` выводит тег источника `[src=json|override|fallback]` для каждого слота, а при значении `[SKIP]` — явный статус `SKIPPED [src=json] | Model=None`.
- **Пайплайн Forge (`services/forge_client.py`)**: в строке активных слотов `slots_summary` отключенный слот логируется как `SlotN(SKIPPED)`.

### 6.8. Нативный tool loop Ассистента и библиотека инструментов (Assistant Tools)

Инструменты Ассистента подключены как опциональный OpenAI-совместимый function calling. Флаг `assistant_tools_enabled` (`DEFAULT_SETTINGS` в `utils/config_manager.py`, дублируется константой `config.ASSISTANT_TOOLS_ENABLED`) по умолчанию равен `True`: при выключенном флаге сохраняются прежний legacy-путь `<<TOOL:set_reminder>>`, статический системный префикс и поведение без `tools` в LLM-запросе.

#### 6.8.1. SSOT-реестр инструментов и права по режимам

- **`services/tool_specs.py`** — единый декларативный реестр `TOOL_SPECS: Dict[str, ToolSpec]`. `ToolSpec` хранит `name`, `mutating`, `allowed_modes`, `prompt_signature`, `exposed_in_prompt_modes`, `description` и `parameters_schema`. `is_tool_allowed(name, mode)` проверяет право до обращения к файловой системе; `normalize_tool_mode()` приводит режим к строке.
- **Разрешённые инструменты режима `assistant` (7 шт.)**:

| Инструмент | Тип | Сервис/реализация | Назначение |
| :--- | :--- | :--- | :--- |
| `set_reminder` | мутирующий | `ToolEngine.set_reminder()` → `MemoryDB.add_reminder()` | Создать одноразовое напоминание (`text`, `time`: дата-время, `HH:MM` или относительное `+5m/+1h/+1d`) |
| `inspect_pc` | read-only | `services/pc_inspector.py::inspect_pc` | Просмотр файлов/папок в фиксированных scope-алиасах |
| `search_in_files` | read-only | `services/pc_inspector.py::search_in_files` | Регистронезависимый поиск подстроки внутри файлов |
| `web_search` | read-only | `services/web_search.py::search_web` | Веб-поиск DDG/Tavily BYOK с контрактом `status/results/blocked/needs_fetch/fetch_candidates` |
| `get_weather` | read-only | `services/weather_service.py::get_weather` | Текущая погода и прогноз на 1–3 дня |
| `manage_reminders` | мутирующий | `ToolEngine.manage_reminders()` → `MemoryDB` | `list` / `complete` / `delete` существующих напоминаний |
| `fetch_webpage` | read-only | `services/webpage_fetcher.py::fetch_webpage` | Загрузка и очистка читаемого текста public http/https страницы |

- **Схемы для модели**: `build_tool_schema(name)` / `build_tool_schemas(mode="assistant")` строят плоские JSON Schema без `anyOf`/`oneOf` (совместимость с локальными chat-template `llama-server`). Параметры валидируются безопасными парсерами (`parse_set_reminder_arguments`, `parse_inspect_pc_arguments`, `parse_web_search_arguments`, `parse_get_weather_arguments`, `parse_search_in_files_arguments`, `parse_manage_reminders_arguments`, `parse_fetch_webpage_arguments`); битые аргументы возвращают `INVALID_ARGS: ...`, а не исключение.
- **Статический префикс не затрагивается**: у всех новых инструментов `exposed_in_prompt_modes = set()`, их описания не попадают в `messages[0]`; схемы передаются только в поле `tools` конкретного запроса. Это сохраняет побитовую стабильность системного промпта и KV-cache Ассистента.

#### 6.8.2. Ограниченный цикл выполнения (`run_assistant_tool_loop`)

```mermaid
sequenceDiagram
    autonumber
    participant UI as AssistantFlowController (MainThread)
    participant TQ as TaskQueueWorker (Deferred)
    participant LOOP as run_assistant_tool_loop
    participant LM as LMStudioClient / llama-server
    participant TE as ToolEngine + Assistant-сервисы

    UI->>TQ: enqueue(InferenceTask(assistant_tools_enabled=True, abort_event=task.is_aborted))
    TQ->>LOOP: context assembled -> tool loop
    loop до max_tool_steps (по умолчанию 2)
        LOOP->>LOOP: fit_messages_for_tool_budget(working, tool_schemas)
        LOOP->>LM: chat_completion(tools, tool_choice="auto", return_tool_dto=True)
        LM-->>LOOP: ChatCompletionResult(content, tool_calls)
        alt tool_calls пусты
            LOOP-->>TQ: финальный content
        else есть tool_calls
            LOOP->>TE: execute_tool_call(name, params, mode="assistant", abort_event)
            TE-->>LOOP: JSON-результат инструмента
            LOOP->>LOOP: append assistant(tool_calls) + tool messages в working и trace
        end
    end
    LOOP->>LM: принудительный финальный запрос без tools
    LOOP-->>TQ: content + tool_trace (в controller)
```

- **Точка входа**: `run_assistant_inference_deferred()` вызывает `run_assistant_tool_loop()` только при `assistant_tools_enabled=True`; цикл исполняется в рабочем потоке `TaskQueueWorker` без блокировки UI.
- **Лимит шагов**: `ASSISTANT_MAX_TOOL_STEPS = 2`. После исчерпания лимита цикл не обращается к инструментам, а делает принудительный финальный запрос к модели **без `tools`** и с `return_tool_dto=False`.
- **Табличная диспетчеризация**: `_ASSISTANT_TOOL_DISPATCH` (в `services/assistant_flow.py`) хранит для каждого инструмента `parser`, `cache_key` и `is_readonly`; `set_reminder` обрабатывается отдельной ветвью (с проверкой дублей в рамках хода).
- **Per-turn кэш read-only вызовов**: одинаковые `(query, scope)` для `web_search`, `(location, units, days)` для `get_weather`, `(query, scope, path, glob, max_results)` для `search_in_files`, `(url, max_chars)` для `fetch_webpage`, `(scope, path)` для `inspect_pc` возвращаются из памяти без повторного сетевого/дискового вызова. Мутирующие `set_reminder` и `manage_reminders` не кэшируются; дубль `set_reminder` в одном ходе возвращает `already_scheduled: ...`.
- **Отмена и защита от «залипшего» abort**: на первом шаге до первого `chat_completion()` проверяется только `abort_event` новой задачи (устаревший `client._is_aborted` от прошлой отмены игнорируется); на последующих шагах учитываются оба флага. При отмене выбрасывается `InterruptedError("LLM call aborted (assistant-tools)")` без повторного обращения к модели, а в лог пишутся только безопасные диагностические поля (`abort_event_set`, `client_aborted`, `task_id`, `caller`, `tools`, `est_tokens`, `messages_count`).
- **Устойчивость к ошибкам инструментов**: `ToolEngine`/сервисы возвращают JSON со `status` (`ok`, `error`, `offline`, `timeout`, `aborted`, `invalid_args` и т.п.), поэтому сбой поиска, погоды или загрузки страницы не роняет диалог — модель получает результат инструмента и продолжает формирование ответа.

#### 6.8.3. Read-only инструменты и границы безопасности

- **`inspect_pc`**: доступны только фиксированные scope-алиасы `workspace`, `docs`, `downloads`, `desktop` (`ASSISTANT_INSPECT_SCOPES`), произвольный `search_root` не принимается. `SandboxManager.validate_assistant_scope_path(scope, path)` разрешает только относительные пути внутри корня scope, отклоняет `..`, абсолютные пути, `.env`/`.git`/`.ssh`, symlink/junction-escape. Лимиты: до 50 файлов, глубина 3, чтение файла до 128 KiB, фрагмент до 4000 символов, тайм-аут 3 с; `truncated=True` при срабатывании любого лимита.
- **`search_in_files`**: регистронезависимый поиск подстроки в тех же scope-алиасах, опциональный `glob` (`*.py`, `*.md`), лимиты `max_files=200`, `max_depth=4`, `max_results<=20`, `max_output_chars=4000`, тайм-аут 3 с; бинарные/чувствительные файлы и symlink-выходы пропускаются, `abort_event` проверяется в процессе обхода.
- **`manage_reminders`**: `action: "list" | "complete" | "delete"`, `id` для `complete`/`delete`, `limit<=20`, `include_done` для `list`; вызовы мутируют SQLite-базу напоминаний и не кэшируются. Метод `MemoryDB.delete_reminder()` и фильтр `include_done` в `get_all_reminders()` добавлены вместе с инструментом.
- **`web_search`**: глобальный рубильник `web_search.enabled` (по умолчанию `true`) / env `WEB_SEARCH_ENABLED`; при `false` `run_assistant_tool_loop` исключает инструмент из `tools` и блокирует его исполнение, поэтому модель не инициирует сетевой поиск. Режим `web_search.provider_mode` / env `WEB_SEARCH_PROVIDER_MODE`: `auto` (DuckDuckGo HTML, при `provider_blocked`/HTTP_202/ошибке/пустой выдаче — резервный `search_tavily(..., fallback=True)`), `ddg_only`, `tavily_only` (без ключа — `status="disabled"`). Ключ `TAVILY_API_KEY` берётся из env (приоритет) или из DPAPI-зашифрованного локального vault `data/secrets/neonroute_vault.bin` (каталог в `.gitignore`), в UI/логах маскируется как `tvly-***...` и не передаётся в промпты. Глубина `TAVILY_SEARCH_DEPTH`: `basic` (по умолчанию) / `advanced`. Кэш строится по нормализованному запросу и параметрам (TTL `cache_ttl_seconds`), хранит только успешные ответы. Единый контракт: `status` (`ok`/`empty`/`provider_blocked`/`disabled`/`error`), `provider`, `trace_id`, `results` (`title`/`url`/`snippet`/`source`/`fallback`), `blocked`, `needs_fetch`, `fetch_candidates`, `error`; канонизация/дедупликация URL, штраф и исключение служебных страниц (`Категория:`, `Category:`, `Служебная:`, `Special:`, сегменты `tag`/`tags`/`search`) из fetch-кандидатов, адаптивный порог средней длины сниппета 140/240 для списковых запросов, условная резка соцсетей/блогов только при `profile_count > 0` и `non_social_count >= min_keep` (по умолчанию 2) с расширяемым `PROFILE_HINTS` и мягким штрафом для технических запросов. Настройки по умолчанию: `timeout_seconds` (6.0, зажим 1–30), `max_results` (5, зажим 1–10), `provider_mode`, `tavily_search_depth`, `cooldown_seconds`, `cache_ttl_seconds`. UI: Fluent-кнопка-планета в шапке чата левее селектора роли (FIF.GLOBE, состояния Вкл/Выкл/кулдаун) с меню переключателя, режима, статуса, источника ключа `env`/`vault`/`не задан`, кнопок сохранения/теста (`OK`/`401`)/очистки; те же настройки встроены в секцию «Сеть и веб-поиск» системной страницы окна настроек (шестерёнка).
- **`get_weather`**: Open-Meteo geocoding + forecast без API-ключей, `units` (`metric`/`imperial`), `days` 1–3, тайм-аут 5 с, `abort_event` на каждом этапе; ошибки — безопасные коды `INVALID_LOCATION`, `NOT_FOUND`, `TIMEOUT`, `OFFLINE`, `HTTP_ERROR`, `BAD_RESPONSE`, `ABORTED`.
- **`fetch_webpage`**: только `http`/`https`, запрет credentials в URL, `localhost`/`.local`/`.internal`, а также private/loopback/link-local/reserved/multicast/unspecified IP (включая IPv4-mapped IPv6) — проверка DNS/IP выполняется до запроса и повторно на каждом ручном редиректе (`allow_redirects=False`, до 5 редиректов). Лимиты: тело до 512 KiB, извлечённый текст 500–6000 символов (по умолчанию 3000), тайм-аут 6 с; допускаются `text/html`, `application/xhtml+xml`, `text/plain`; ошибки — `INVALID_URL`, `BLOCKED_HOST`, `TOO_MANY_REDIRECTS`, `UNSUPPORTED_CONTENT`, `TIMEOUT`, `OFFLINE`, `HTTP_ERROR`, `ABORTED`. HTML очищается через `HTMLParser` (удаляются `script/style/noscript/svg/template/head`), заголовок и текст обрезаются по лимитам.
- **Примечание по `llama-server`**: `ProcessManager` автоматически зондирует `--help` через `ServerConfigResolver.resolve_chat_reasoning_args()` и добавляет `--jinja` (и `--reasoning-format deepseek`, если поддерживается бинарником); для реального вызова `tools` шаблон чата самой модели также должен поддерживать роли `tool` и `tool_calls`.

#### 6.8.4. Контекстный бюджет, сохранение tool-групп и HUD-плашки

- **Бюджет токенов**: `TokenBudgetManager.estimate_tools_tokens()` учитывает JSON-схемы инструментов; `LMStudioClient.chat_completion()` добавляет `tools_tokens` в `est_tokens` до проверки `PromptBudgetExceededError`, а `ContextWindowBuilder.fit_messages_for_tool_budget()` подрезает старые группы перед каждым вызовом, сохраняя последнюю tool-группу. В телеметрию добавляется `tools_rag_tokens`.
- **Атомарность истории**: `ContextWindowBuilder` и `AssistantPromptBuilder` при нормализации strict-шаблонов и тримминге не разрывают пары `assistant(tool_calls)` + `tool`; ведущая tool-группа не удаляется, а `messages[0]` остаётся неизменным.
- **Персистентность**: `tool_trace` (сообщения `assistant(tool_calls)` и `tool`) сохраняется в `chat_history` / `session["chat_history"]` до синхронизации хода и не добавляется в UI-сообщения напрямую; после завершения ответа `_append_assistant_tool_trace()` фиксирует его в сессии.
- **HUD-плашки источников**: `_build_tool_trace_sources()` в `services/assistant_flow.py` превращает tool-trace в компактные русскоязычные записи, которые `KnowledgeHUDWidget`/`KnowledgeSourceChip` (`ui/components/chat_message_widget.py`) показывает под ответом:
  - `web` — до 3 уникальных доменов (`web_search`/`fetch_webpage`) с кликабельной ссылкой только для валидных `http/https` URL, остальные сворачиваются в «Ещё +N»; статусы «Интернет недоступен», «Поиск ограничен» (HTTP 202/429) и «Ошибка поиска»;
  - `pc` — «ПК: <область>» (`workspace` → «Рабочая папка», `docs` → «Документы», `downloads` → «Загрузки», `desktop` → «Рабочий стол») и «Поиск: <область>» с числом совпадений/проверенных файлов;
  - `weather` — «Погода: <город>» с температурой/условием из ответа Open-Meteo;
  - `reminder` — «Напоминания», «Напоминание выполнено», «Напоминание удалено», а также статусы `scheduled`/`already_scheduled` для `set_reminder`;
  - типы `memory`/`knowledge` остаются за RAG-памятью и базой знаний. Новые плашки не содержат эмодзи и используют Fluent-иконки `GLOBE`, `FOLDER`, `CLOUD`, `CALENDAR`; список источников сохраняется в `session.json` через `_sync_turn(..., knowledge_sources=...)`.

#### 6.8.5. Аудит, маскирование и Smart Forget

- **`services/tool_audit.py`**: `log_tool_event(tool_name, params, status, result, duration_ms, truncated, error, preview)` пишет только метаданные — имя инструмента, статус, ключи и SHA-256-отпечаток параметров (16 hex), длительность, длину и хэш результата, `truncated`, безопасный код ошибки и redacted-превью. Сырые пути, запросы, параметры и секреты не логируются; `redact_tool_text()` маскирует Windows/UNC-пути, query-параметры URL и известные токены через `sanitize_text()`.
- **Безопасные коды ошибок**: `_tool_result_meta()` извлекает из JSON-ответа инструмента `status`, `truncated` и `error`; в аудит передаётся только код, соответствующий `^[A-Za-z0-9_.:-]{1,64}$`, иначе `ERROR_DETAIL_REDACTED`.
- **Smart Forget guard**: в `MemoryDB.handle_memory_command()` добавлены регулярные защиты, чтобы команды удаления напоминаний/файлов/папок и голые местоимения (*«Удали эти напоминания»*, *«Удали его»*, *«Удали файл …»*) без явного указания *«из памяти»*/*«факт»* не перехватывались логикой удаления фактов и доходили до модели.
- **Тесты и контракты**: `tests/unit/test_assistant_tool_loop.py` (bounded loop, лимит шагов, дубли, битые аргументы, abort, кэш, HUD, аудит), `test_tool_history_groups.py` (атомарность tool-групп), `test_inspect_pc.py`, `test_web_search.py` (DDG/Tavily fallback, кэш, пост-фильтрация, vault, маскирование, env/vault), `test_web_search_tool_gate.py` (гейт отключения инструмента и сети), `test_weather_service.py`, `test_search_in_files.py`, `test_manage_reminders.py`, `test_fetch_webpage.py`, `test_tool_audit.py`, `test_lm_studio.py`, `tests/ui/test_web_search_ui.py` (кнопка/меню/панель ключа) и `tests/ui/test_memory_hud_chip.py`.

#### 6.8.6. Фоновый пайплайн накопления веб-опыта (`services/web_research_cache.py`)

После завершения хода Ассистента с валидными результатами `web_search` / `fetch_webpage` `AssistantFlowControllerMixin` ставит сырые результаты инструментов в устойчивую фоновую очередь до очистки `_pending_assistant_tool_trace`:

- **Хранилище и атомарность**: очередь необработанных задач хранится вне `knowledge_base/` в `data/web_research_queue/pending_<ts>_<short_id>.json`, а дистиллированные заметки — в `knowledge_base/web_cache/<topic_slug>.md` с YAML frontmatter (`source: web_research`, `topic`, `updated_at`, `urls`). Все записи выполняются атомарно через временный `.tmp` и `os.replace()`. Исходный `pending_*.json` удаляется строго после `ok` или `SKIP`.
- **3-ступенчатый фильтр**:
  1. *Инструменты (CPU)*: отсеиваются ходы без валидных `web_search` / `fetch_webpage`, `get_weather`-only и завершившиеся ошибкой/отменой.
  2. *Эвристики (CPU)*: отсеиваются ответы короче `200` символов и категорийные одноразовые маркеры (`temporal`, `finance_prices`, `logistics_travel`, `weather_nature`, `navigation` с нормализацией `ё -> е`). Для защиты долгоживущих тем действует allowlist (`механика`, `гайд`, `как работает`, `обзор`, `сравнение`, `в игре`, `крафт`, `лор`, `сюжет`, `билд`, `характеристики`, `оптимизация`, `настройка`, `архитектура`), но жёсткие маркеры (`погода`, `прогноз`, `пробки`, `курс`) отсеиваются всегда.
  3. *LLM-фильтр и дистилляция (`TaskQueueWorker`, `PRIORITY_LOW`, `enable_thinking=False`, `id_slot=None`, `abort_event=task.is_aborted`)*: возвращает либо `SKIP` (включая цены на билеты/отели/товары/услуги, расписания, маршруты, часы работы, новости дня, погоду и курсы/котировки), либо JSON `{topic_slug, title, summary}` с санитизацией `topic_slug` в `[a-z0-9_]` без path traversal.
- **Переиспользование тем и сжатие**: `_list_existing_topic_slugs(cache_dir, limit=80)` передаёт существующие слаги (от новых к старым, без скрытых/временных файлов) в user-промпт, чтобы уточнения дополняли существующую заметку. Если тело файла превышает `3000` символов, оптимизатор сжимает его той же LLM до `~2000` символов (с удалением `<think>`-тегов и проверкой реального уменьшения размера).
- **Интеграция с RAG и жизненным циклом**:
  - `strip_frontmatter()` в `services/markdown_chunker.py` отделяет YAML-шапку перед нарезкой на чанки и в `KnowledgeManager.extract_triggers()`; `KnowledgeManager` и `KnowledgeWatcher` обходят подкаталоги рекурсивно с POSIX `relative_path` (формируя `chunk_id` вида `web_cache/<slug>.md#c0`), пробрасывают `source` и `frontmatter_updated_at` в `registry.json` и применяют множитель приоритета `0.85` для `web_cache/` после clamping скора к `1.0`.
  - `AssistantPromptBuilder.build_knowledge_context()` добавляет к тегу `<Document ...>` для файлов из `web_cache/` атрибуты `source="web_cache"` и `updated="YYYY-MM-DD"`.
  - `MainWindow._release_startup_barrier()` вызывает `cleanup_and_resume_on_startup()` (чистка осиротевших `*.tmp` и дообработка `pending_*.json`); `ShutdownWorker.run()` вызывает `wait_for_active_tasks(timeout=3.5)` перед `task_queue.stop()` в рамках watchdog `8.0` с.
- **Тесты**: `tests/unit/test_web_research_cache.py` (строго на `tmp_path`, 7 кейсов).

---

## 7. Контроль качества и тестовая инфраструктура (Testing & Quality Gates)

### 7.1. Структура тестового сьюта (`pytest -q`)

Пирамида тестирования NeonRoute разделена на четыре изолированных контура (включая `tests/unit/test_adaptive_context.py` с матрицей 6 конфигураций ПК RTX/AMD × 3 модели):

| Контур | Модулей | Область покрытия |
| :--- | :---: | :--- |
| **`tests/smoke/`** | 17 | Быстрые сквозные смоук-тесты: контракт синхронизации закрытия диалога моделей (`test_dialog_sync_smoke.py`), единый сьют РП-чата (`test_roleplay_e2e_smoke.py`), гигиена batch-файлов, проброс ADetailer, матрица профилей VRAM/RAM Forge, Layer Budgeter, MTP-пайплайн, холодный старт на чистом ПК без Forge (`test_clean_pc_startup_smoke.py`), краевые кейсы `README.md` (1 документированный `xfail`) |
| **`tests/ui/`** | 39 | Offscreen PyQt6-тестирование диалогов, виджетов, контроллеров и фоновых `QThread`-воркеров (`test_workers_contracts.py`), контракты `MainWindow`, `ModelsManagerDialog`, `SettingsDialog`, `SplashScreen`, геометрия спинбоксов и баблов, HiDPI-обои, DSH-мост (`test_dsh_engineer_controller.py`, `test_dsh_history_persistence.py`, `test_dsh_user_question_dialog.py`) |
| **`tests/unit/`** | 104 | Изолированное модульное тестирование: адаптивный контекст и матрица 6 ПК RTX/AMD × 3 модели (`test_adaptive_context.py`), `ToolEngine` (`test_tool_engine.py`), tool loop и инструменты Ассистента (`test_assistant_tool_loop.py`, `test_web_search.py`, `test_fetch_webpage.py`, `test_weather_service.py`, `test_inspect_pc.py`, `test_search_in_files.py`, `test_manage_reminders.py`, `test_tool_audit.py`), нормализатор DSH (`test_dsh_tool_event_normalizer.py`), устойчивость `ConfigManager` и `SessionManager` к битым JSON, миграции `MemoryDB`, `HealthChecker` и `SystemMonitor` на системных границах, `LMStudioClient` (SSE-обрывы `ChunkedEncodingError`/`ReadTimeout`), `ForgeClient`, `LayerBudgeter`, `ForgeLocator`, FastEmbed ONNX, Deferred RAG |
| **`tests/integration/`** | 7 | Сквозные интеграционные тесты: периметр `SandboxGuard` (`test_sandbox_security.py`), legacy TDD-пайплайн `CodeFirstTDDPipeline` (`test_engineer_tdd_pipeline.py`), DSH-рантайм (`test_dsh_agent_runtime.py`) и loopback-шлюз (`test_dsh_model_gateway.py`), отказоустойчивость с реальными клиентами (`test_e2e_fault_tolerance.py`), Mobile Gateway (`test_mobile_server_gateway.py`) и арбитраж видеопамяти (`test_vram_arbitrage_flow.py`) |

### 7.2. Правила верификации для ИИ-агента

- **Команда полного прогона**: `pytest -q`.
- **Автоматическая изоляция окружения**: флаг `PYTEST_CURRENT_TEST` и airgap-фикстуры в `conftest.py` изолируют сеть, файловую систему и системный реестр Windows.
- **Блокировка побочных эффектов**: фоновые daemon-потоки `ProcessManager`, модальные диалоги онбординга Forge и фоновые таймеры автоматически подавляются в тестовом режиме.
- **Безопасная эмуляция процессов**: вместо запуска реальных внешних дочерних процессов (Forge, llama-server) используются легковесные in-process заставки и моки.

---

## 8. Режим «Инженер» (Autonomous Engineer Runtime)

С версии **v1.0.1.3-beta** десктопный режим «Инженер» исполняется автономным CLI **`@deepseek-ai/dsh 0.3.0-rc.3`** (пакет `@deepseek-ai/dsh`, профиль `sdk`, совместимый префикс версий `0.3.0-rc.*`). NeonRoute **не** реализует собственный agent-loop, системный промпт, инструменты или права DSH: ядро агента, цикл, инструменты и ограничения остаются штатными DSH. NeonRoute управляет только:

- моделью, сессией, thinking и сэмплированием (per-session, как в остальных режимах);
- рабочей директорией сессии (`workspace` песочницы) и инициализацией Git-репозитория;
- изолированным DSH-профилем (`DSH_HOME`, `DSH_PROFILE`, `cordis.patch.yml`);
- жизненным циклом процесса DSH (`start` / `stop` / `session/prompt` / `session/wait` / `session/resume`);
- loopback-шлюзом модели `DshModelGateway` и трансляцией событий DSH в UI/историю/телеметрию NeonRoute.

```mermaid
flowchart LR
    subgraph NEON["NeonRoute (Python / PyQt6)"]
        UI["ChatFlow / TaskLifecycle / EngineerController\n-> _dispatch_dsh_engineer_worker()"]
        CTRL["DshEngineerControllerMixin\nUI-мост событий, шаги, история, approval/question"]
        RT["DshAgentRuntime\nJSON-RPC over stdio, профиль, lifecycle, телеметрия"]
        GW["DshModelGateway\n127.0.0.1, свободный порт, Bearer, SSE"]
        LM["LMStudioClient\nstream_agent_completion()"]
        NORM["DshToolEventNormalizer\n+ ToolPresentation (schema_version=2)"]
    end

    subgraph DSH["Автономный @deepseek-ai/dsh (Node.js)"]
        CLI["dsh CLI\nprofiles/sdk + cordis.patch.yml"]
        AGENT["Штатный agent-loop, tools, системный промпт и лимиты DSH"]
    end

    UI --> CTRL
    CTRL --> RT
    RT <-->|"JSON-RPC: initialize, session/prompt,\nsession/wait, session.resume, shutdown"| CLI
    RT -->|"session.event / session.status\n(notifications)"| CTRL
    CLI --> AGENT
    AGENT -->|"POST /v1/chat/completions\nstream=true + tools"| GW
    GW -->|"messages/tools/tool_choice без трансформации"| LM
    LM -->|"SSE delta/content/tool_calls/usage"| GW
    GW -->|"исходные SSE-чанки"| AGENT
    CTRL --> NORM
    RT -->|"TurnMetrics / ContextSnapshot"| TELEM["TelemetryStore"]
```

### 8.1. Границы ответственности и запуск CLI (`services/dsh_agent_runtime.py`)

- **Разрешение путей (`_resolve_dsh_paths`)**: установка ищется в `DSH_INSTALL_DIR` → `config.LOCAL_BIN_DIR/dsh` (`bin/dsh`); CLI определяется по каскаду `lib/bin.js` → `node_modules/@deepseek-ai/dsh/lib/bin.js` → desktop-путь `resources/app.asar/dsh/...`; исполняемый Node берётся из `DSH_NODE_EXECUTABLE` или `PATH`. Поддерживается Electron-рантайм (`ELECTRON_RUN_AS_NODE=1`, `--expose-internals`) и обычный `node.exe`.
- **Версия**: перед стартом `_dsh_version()` вызывает CLI `--version` (тайм-аут 30 с), кэширует результат и отвергает несовместимые версии (кроме префикса `0.3.0-rc.*`); ожидаемая — `DSH_EXPECTED_VERSION = "0.3.0-rc.3"`.
- **Изолированный профиль**: `data/dsh_home/profiles/sdk/` содержит `package.json` с бандлами `@deepseek-ai/dsh-base` и `@deepseek-ai/dsh-sdk-app` и `cordis.patch.yml` с провайдером `neonroute` (`api: openai-completions`, `baseURL` loopback-шлюза, `apiKeyEnv: NEONROUTE_DSH_TOKEN`, `defaultMaxTokens`, `models[0].contextWindow`). Профиль переписывается при старте с актуальными `context_window`/`max_tokens` из резолвера контекста/сэмплинга NeonRoute. В тот же файл записывается строка штатного `compaction-basic` с `modelPolicies` для `neonroute/neonroute-engineer`: `thresholdRatio`, `headroomTokens`, `maxTokens` и `retainTokens` вычисляются из итогового `contextWindow` и резерва ответа, при этом само окно не пересчитывается и ручной выбор остаётся безусловным. Если на историю и системный промпт остаётся меньше 1024 токенов, блок получает `auto: false` и предупреждение в лог без изменения окна.
- **Модель и сессия**: `configure_session(session, fallback_model)` фиксирует per-session модель (`resolve_session_model`), thinking (`resolve_session_thinking_override`), сэмплирование (`get_effective_sampling_params`) и лимит контекста (`resolve_context_limit`) и пробрасывает их в `DshModelGateway.configure_generation()`; при наличии рантайма профиль и параметры генерации обновляются через этот же путь.
- **Запуск (`start()`)**: проверяет workspace и версию, поднимает loopback-шлюз, пишет профиль, запускает `[node|electron, cli, --profile sdk, --patch cordis.patch.yml]` с `cwd=workspace`, `DSH_HOME`, `DSH_PROFILE`, `NEONROUTE_DSH_TOKEN`, скрытым окном (`CREATE_NO_WINDOW`) и UTF-8 stdio; затем выполняет JSON-RPC `initialize` с `cwd`, `provider`, `model`, `maxTokens`, `approvalRequests=true`, `capabilities.userQuestions=true` и проверяет handshake `serverInfo.name == "deepseek-harness-sdk-runtime"`. При ошибке процесс и шлюз останавливаются.
- **Остановка (`stop()`)**: при инициализированном рантайме отправляет `shutdown` с коротким тайм-аутом, затем `terminate()` → `wait` → `kill`; закрывает потоки, будит ожидающие JSON-RPC-запросы ошибкой, останавливает шлюз. `cancel()` = немедленный `stop()`.

### 8.2. Loopback-шлюз модели (`services/dsh_model_gateway.py`)

- **Назначение**: принять OpenAI-совместимый запрос от DSH и передать его в низкоуровневый streaming-путь `LMStudioClient.stream_agent_completion()`, не содержа никакой логики агента и не трансформируя `tool_calls`.
- **Сеть и авторизация**: Uvicorn на `127.0.0.1` с автоматически выбранным свободным портом (или явным `port`), случайный Bearer-токен (`secrets.token_urlsafe(32)`, `hmac.compare_digest`), только `POST /v1/chat/completions`; документация FastAPI (`docs/redoc/openapi`) отключена.
- **Валидация контракта**: принимается только JSON-объект, `stream=true`, массив `messages`, опциональный массив `tools`; `tool_choice` прокидывается. Поля, которыми владеет оркестрация NeonRoute (`model`, `stream`, `stream_options`, температура/топы/штрафы, `max_tokens`, `id_slot`, `chat_template_kwargs`, `reasoning_effort`, `thinking`, `stop`, `seed` и др.), из тела DSH **не пробрасываются** в LLM: модель, сэмплирование, слот `0` и thinking задаёт NeonRoute. При этом `messages`, `tools` и `tool_choice` берутся из запроса DSH и передаются в LLM без изменений.
- **Проброс в LLM**: `messages`, `tools`, `tool_choice` и «чужие» extra-поля уходят как есть в `stream_agent_completion(..., purpose="dsh-agent", on_call_metrics=...)`; перед upstream-вызовом выполняется `prepare_task` (по умолчанию `VRAMArbiter.prepare_for_task("llm", ...)`), поэтому DSH соблюдает общий арбитраж VRAM и облачную маршрутизацию.
- **Поток и отмена**: upstream-продюсер работает в отдельном daemon-потоке, складывая чанки в `asyncio.Queue`; SSE-ответ отдаёт исходные чанки (включая `delta.tool_calls`), при ошибке — JSON-ошибку и `data: [DONE]`, при отмене клиента — `abort_event.set()`. `DshModelGateway` отслеживает активные upstream-потоки через condition и предоставляет `wait_for_idle(timeout)` для корректного завершения телеметрии.

### 8.3. JSON-RPC SDK, события и server-initiated запросы

- **Транспорт**: DSH-процесс общается построчным JSON-RPC 2.0 через stdin/stdout; `DshAgentRuntime.request(method, params, timeout)` ведёт реестр ожидающих `id`, ответы/ошибки доставляются из stdout-ридера, stderr читается в кольцевой буфер (200 строк) для диагностики. Не-JSON строки stdout логируются и пропускаются.
- **Методы**: `initialize`, `session/prompt` (contentBlocks `[{"type":"text","text":...}]`), `session/wait` (тайм-аут по умолчанию 3600 с из контроллера), `session/resume` (восстановление сохранённой DSH-сессии с опциональным `permissionMode`), `shutdown`.
- **Уведомления**: `session.event` (типы `turn/start`, `assistant/message`, `assistant/live-chunk`, `tool/call`, `tool/result`, `step/end`, `turn/end`, `deliverables/presented` и др.) складываются в потокобезопасный `_event_log` и передаются в `event_callback`; `session.status` (`running`/`idle`) — в `status_callback`. `prompt()` возвращает срез событий, накопленных за конкретный ход.
- **Server-initiated запросы**: `approval/request` и `user-question/ask` приходят от DSH как запросы с `id`; рантайм запускает обработчик в отдельном daemon-потоке, валидирует результат (`allowed-once`/`rejected`/`cancelled` для approval; dict для вопроса; при отсутствии/исключении — безопасный fallback `cancelled`) и отвечает JSON-RPC-result. Остальные методы получают JSON-RPC ошибку `-32601`.
- **Отмена/устаревание**: DSH-сессия получает собственный UUID (`_dsh_active_session_id`), события чужой сессии/завершённого/устаревшего `turn` отбрасываются в контроллере; после отмены события игнорируются (`_dsh_ignore_events`), pending host-запросы получают `cancelled`, а `_on_dsh_run_finished()` отсекает устаревший finish по `dsh_session_id`/`turn`.

### 8.4. UI-мост, нормализация инструментов и история (`ui/controllers/dsh_engineer_controller.py`)

- **Диспетчеризация**: `_dispatch_dsh_engineer_worker()` вызывается из `ChatFlowControllerMixin`/`TaskLifecycleMixin`/`EngineerControllerMixin`; проверяет занятость (`_dsh_busy`/живой worker), получает workspace через `SandboxManager.get_workspace_dir(create=True)`, инициализирует Git-песочницу, сбрасывает состояние прошлого хода и запускает daemon-поток `DSHEngineerPrompt` с `_run_dsh_prompt()`. Рантайм создаётся/останавливается в этом рабочем потоке; при смене инженерной сессии предыдущий `DshAgentRuntime` останавливается, а новый получает актуальный снимок сессии и профиль. `resume_session()` предусмотрен для восстановления сохранённой DSH-сессии после перезапуска процесса.
- **Событийный рендер**: `_on_dsh_event()` маршрутизирует события в `_dsh_handle_live_chunk()` (только `reasoning-delta`/`text-delta`, без утечки `tool-call-delta`/usage в текст), `assistant/message` (reasoning/text/tool-call blocks + delta, продвижение промежуточного текста в спойлер мыслей перед tool-call), `tool/call` и `tool/result` (шаги, diff/консоль), `deliverables/presented` (файлы результата), `turn/end` (финал/ошибка/отмена, fallback-сводка, сохранение хода).
- **Единый нормализатор**: `DshToolEventNormalizer` (`services/dsh_tool_event_normalizer.py`) не зависит от Qt и превращает `tool/call`/`tool/result` в `NormalizedToolEvent` (статус, exit code/signal, пути, diff, output, `seq`/`turn`/`step`/`duration_ms`, `is_test_run`). Контроллер строит `ToolStepView` через `services/tool_presentation.py` — SSOT русских заголовков/статусов, `icon_key`, разбора аргументов и политики «В инспектор»; схема шага в сообщении — `schema_version = 2`, история v1 мигрирует через `resolve_legacy_step_view()`. Для `apply_patch`/`present` извлекаются списки файлов, для `pwsh` — команда/описание, MCP-инструменты получают нейтральный «Внешний инструмент», неизвестные — fallback и однократное предупреждение в лог.
- **Карточка и артефакты**: `ui/widgets/engineer_task_card.py` отображает шаги с Fluent-иконками, спойлеры мыслей, diff/консоль; `deliverables/presented` ограничен 8 файлами и меткой 120 символов, привязывается к шагу по `callId` или выводится блоком «Файлы результата» над `summary`; `DeliverableFilesWidget` даёт быстрый переход в инспектор. `chat_bubble_builder.py` восстанавливает v2-шаги/блоки и файлы результата из истории.
- **Человеческие запросы DSH**: approval показывается через изолированный `ConfirmDialog` с переведённым названием инструмента (`resolve_tool_view`), user-question — через `DshUserQuestionDialog(IsolatedFramelessDialog)`; ответ уходит в ожидающий host-запрос. При отмене/остановке ожидание прерывается, шаги переводятся в `cancelled`, ход сохраняется как ошибочный/отменённый.
- **Завершение**: `ShutdownWorker` синхронно вызывает `_stop_dsh_engineer_runtime(synchronous=True)`; `_cancel_dsh_engineer()` инициирует асинхронную остановку рантайма и финализацию текущего хода без блокировки UI.

### 8.5. Телеметрия DSH в `TelemetryStore`

- `LMStudioClient.stream_agent_completion()` измеряет TTFT, decode/total и разбирает SSE `usage`/`timings` тем же helper-ом `_apply_sse_usage_and_timings()`, что и `chat_completion()`; по завершении upstream-вызова вызывает `on_call_metrics` с метриками одного LLM-вызова.
- `DshModelGateway` прокидывает этот колбэк в `DshAgentRuntime`; рантайм потокобезопасно копит вызовы одного `prompt`, а в `finally` агрегирует их в один `TurnMetrics`: `purpose="engineer"`, `is_service=False`, суммарные `prompt_tokens`/`completion_tokens`, реальный `tokens_per_second` (по сумме `decode_ms`), `cache`/`ContextSnapshot` от финального вызова, а также `steps`/`tool_calls`/`tool_duration_ms` из реальных DSH-событий через `DshToolEventNormalizer`.
- `session_id` берётся из NeonRoute (`neonroute_session_id`), а не из DSH UUID; при отсутствии `usage`/`timings` поля остаются `None`, `usage_source="none"`, UI показывает «—». При ошибке после хотя бы одного вызова метрики всё равно эмитятся в `finally`.

### 8.6. Установка, версия и интеграция с установщиками

- `scripts/download_dsh.py` устанавливает `@deepseek-ai/dsh@0.3.0-rc.3` через `npm install --prefix <target>` в `config.LOCAL_BIN_DIR/dsh` (`bin/dsh`), создавая при необходимости `package.json`; поддерживает `--if-missing`, `--target-dir`, `--version`, `--skip-dsh`/`NEONROUTE_SKIP_DSH=1`, проверяет точку входа `lib/bin.js`/`node_modules/@deepseek-ai/dsh/lib/bin.js` и `--version`. Требуется Node.js 24+ и npm в `PATH` (или `DSH_NODE_EXECUTABLE`).
- `scripts/setup_environment.py --step dsh` вызывает `download_dsh.py --if-missing` и сохраняет статус шага в `logs/install_state.json`. Шаг встроен в `install.bat` (`[7/7]`, нефатальный: при ошибке установка продолжается с предупреждением) и в `installer/NeonRoute.iss` как опциональная задача `download_dsh` (`Step 4/4`, по умолчанию включена; сбой не фатален, статус отражается в сводке `wpFinished`). Флаг `--skip-dsh`/`NEONROUTE_SKIP_DSH=1` пропускает шаг.

### 8.7. Legacy-конвейер и совместимость

`SubagentEngineer`, `CodeFirstTDDPipeline`, `EngineerPlanner`, `EngineerResponseParser`, `CodeValidator` и остальные `engineer_*`-сервисы остаются в кодовой базе и покрыты тестами (`test_engineer_*`, `test_engineer_tdd_pipeline.py`); `SessionManager.run_ephemeral_engineer_worker()` по-прежнему делегирует в `SubagentEngineer.run_worker()`, а `SandboxManager`/`GitSandboxManager` используются как общий слой песочницы. Редактор «Знания инженера», `EngineerSkillRouter`, пользовательские скиллы и выбор скилла в UI удалены. Однако десктопный UI больше не запускает legacy-инженера: `_dispatch_ephemeral_doc_worker()` перенаправляет в DSH, а `ChatFlowControllerMixin`/`TaskLifecycleMixin` при активном инженерном режиме вызывают только `_dispatch_dsh_engineer_worker()`. При отсутствии DSH-диспетчера/рантайма пользователю показывается явная ошибка, а не тихий откат на устаревший конвейер.

---

## 9. Контроль целостности, релизный манифест и атомарные обновления (Stage + Restart)

Подсистема контроля целостности и доставки обновлений спроектирована вокруг единого источника правды (SSOT) в `services/integrity_service.py`, связывающего сборочный конвейер и клиентский рантайм:

1. **Единый периметр целостности и защита от самохэширования**:
   - Периметр включает штатные корневые файлы сборки (за исключением пользовательского `server_config.ini`), директории кода/ассетов (`core/`, `services/`, `ui/`, `mobile_server/`, `utils/`, `scripts/`, `audio/`, `assets/`), эталонные файлы `data/` (`model_presets_catalog.json`, `lora_registry.json`) и штатные аватары.
   - Пользовательские настройки, БД, кэши, буферы апдейтера и рантайм (`config.json`, `server_config.ini`, `data/memory.db*`, `data/user_personas.json`, `data/cache/`, `data/update_staging/`, `data/update_rollback/`, `history/`, `logs/`, `models/`, `bin/`, `runtime/`, `*.pyc`, `*.log`, `*.bak`, `hotfix_*`, а также сам `release_manifest.json`) строго исключены из периметра и расчёта `aggregate_hash`.
   - Пофайловый SHA-256 считается в бинарном режиме (`rb`) чанками по 128 КБ (hex в нижнем регистре), а `aggregate_hash` — от канонической UTF-8 строки `f"{rel_path}:{sha256}:{size}\n"` по отсортированным POSIX-путям.

2. **Релизный конвейер (`build_release.bat` / `scripts/build_release.py`) и инсталлятор `Setup.exe` (`installer/NeonRoute.iss`)**:
   - На этапе версионирования обновляется `config.APP_VERSION` без автоматической перезаписи `hotfix.md`. Описание релиза (`body`) при публикации читается из `hotfix.md` строго в режиме чтения (`read_hotfix_section`).
   - В `assemble_release()` перед генерацией манифеста и упаковкой ZIP проверяется строгое совпадение `config.py APP_VERSION`, версии релиза и `release_manifest.json["app_version"]`, затем формируется `release_manifest.json` (`schema_version = 1`, `app_version`, `tag`, `target_branch = "ui-fluent-redesign"`, `aggregate_hash`, `files`), который упаковывается в `dist/NeonRoute_v{version}.zip` и дублируется в `dist/release_manifest.json`. В `RELEASE_ROOT_FILES` включён `requirements-voice.txt`, а в `runtime/python/` распаковывается лёгкий базовый CPython 3.10.16 с проверкой `pip --version`.
   - При наличии Inno Setup 6 (`ISCC.exe`) вызывается `build_inno_setup_installer()`, компилирующий `installer/NeonRoute.iss` в `dist/NeonRoute_v{version}_Setup.exe` (~24 МБ).
   - **Единый источник правды установки (`scripts/setup_environment.py`)**: и `install.bat`, и `installer/NeonRoute.iss` (`ssPostInstall`) выполняют шаги `--step deps|llama|voice|dsh` через `scripts/setup_environment.py` (скрыто через `SW_HIDE`/`CREATE_NO_WINDOW` с записью лога в `logs/install.log` и статуса в `logs/install_state.json`; шаг `dsh` устанавливает автономный CLI `@deepseek-ai/dsh` в `bin/dsh` и не является фатальным для остальных этапов). `NeonRoute.iss` отображает живую скорость (`МБ/с`/`КБ/с`) и `ETA` через `NEONROUTE_INSTALL_PROGRESS_FILE`, обрабатывает сбои сети (`Повтор / Пропустить / Прервать`), поддерживает отмену на лету (`taskkill /F /T /PID` с полным откатом при первичной установке и сохранением данных при обновлении поверх) и выводит сводку на `wpFinished`.
   - После успешного прохождения всех этапов сборки и тестов `build_release.bat` запрашивает `[Y/N]` на публикацию в GitHub Releases (`ZabotaOblizkih/NeonRoute`) через `--publish-only` с авторизацией через `git credential fill`, удалением одноимённых ассетов и загрузкой ZIP, `release_manifest.json` и `Setup.exe` (при наличии).

3. **Фоновая проверка при старте и контроль версий (Warn-Only)**:
   - `LocalIntegrityWorker` (`QThread`, `parent=None`) запускается через `QTimer.singleShot(5000, ...)` уже после `startup_ready` (не конкурируя за диск и логгер с активным стартом `llama-server`) и не входит в `StartupBarrier`, не задерживая скрытие splash-экрана. Тело `LocalIntegrityWorker.run()` обёрнуто в защитный контур `try ... except Exception` с `logger.exception(...)` и безопасной эмиссией `check_completed.emit(None)` при сбоях.
   - В `config.py` сохраняется исходная константа `CODE_APP_VERSION` (до наложения версии из манифеста). `verify_local_integrity()` проверяет как хэши файлов, так и совпадение `CODE_APP_VERSION` с `release_manifest.json["app_version"]` (`version_mismatch`), логируя статус с указанием версий и `aggregate_hash` без прерывания запуска приложения.

4. **Обновление в 1 клик, Stage + Restart и откат к предыдущей версии (`UpdatesDialog`)**:
   - Точки входа расположены в «Параметры и настройки» -> «Справка» -> «Обновления» (`MenuBuilder.create_settings_menu` и `SettingsDialog._build_help_page` -> `DialogControllerMixin._open_updates_dialog`).
   - Быстрая проверка в `analyze_three_way_updates()` сверяет `aggregate_hash` (при полном совпадении `local_aggregate_hash == remote_aggregate_hash` обновление не требуется даже при отличии тега, что исключает цикл обновлений); при отличиях выполняется 3-way классификация по `(B, L, R)`.
   - Основной экран `UpdatesDialog` отображает Markdown-патчлог релиза с GitHub (`release_meta["body"]`), сводку по объёму обновления и сворачиваемый список деталей *только для чтения*, а также кнопки **«Обновить»** и **«Возврат к предыдущей версии»**.
   - **Stage + Apply on Restart**: `download_and_stage_update()` скачивает ZIP во временную папку, проверяет комплектность (с расширением на единый атомарный `.py`-бандл через `expand_atomic_code_selection()`) и распаковывает файлы в `data/update_staging/` без изменения живых модулей в памяти. Далее запускается внешний скрипт `scripts/apply_staged_update.py` с передачей `--wait-pid`, который дожидается выхода `NeonRoute` (Win32 `WaitForSingleObject`), применяет `apply_staged_update()` (с созданием `.bak` для конфликтов, атомарным откатом `atomic_rollback` при ошибках и записью лога в `logs/updater.log`) и перезапускает приложение.
   - **Откат в 1 клик**: перед применением staged-обновления `_persist_rollback_snapshot()` сохраняет в `data/update_rollback/` прежние файлы, предыдущий `release_manifest.json`, копию `config.json` и консистентный SQLite-бэкап `data/memory.db` (`sqlite3.Connection.backup()`). Кнопка **«Возврат к предыдущей версии»** запускает `scripts/apply_staged_update.py --mode rollback`, который после выхода из процесса восстанавливает код, манифест, `config.json` и `data/memory.db`, а также сбрасывает `data/models_cache.json` для пересборки под прежнюю схему.

---

## 10. Изолированная подсистема отправки отчётов об ошибках (Bug Reporter & Cloudflare Proxy)

Подсистема баг-репортов спроектирована как полностью изолированный контур без хранения секретных токенов в клиентском коде и без фоновой автоотправки данных:

1. **Облачный прокси (`cloudflare_worker/`)**:
   - `cloudflare_worker/src/index.js` и `cloudflare_worker/wrangler.toml`: минимальный Cloudflare Worker, обрабатывающий `POST` с `Content-Type: application/json` (и `OPTIONS` preflight, возвращая `405` для прочих методов).
   - Валидирует структуру JSON, непустоту и типы `title`/`body` (и опциональных `app_version`, `category`) с жёсткими лимитами (`title` ≤ 200 символов, `body` ≤ 16000 символов; `400`/`413` при нарушении).
   - Использует секрет окружения `env.GITHUB_TOKEN` (устанавливается через `wrangler secret put GITHUB_TOKEN`) и переменные `GITHUB_OWNER`, `GITHUB_REPO` для создания Issue через `POST https://api.github.com/repos/${owner}/${repo}/issues`, возвращая `201` (`issue_number`, `issue_url`) либо безопасную JSON-ошибку без раскрытия секретов.

2. **Сервис диагностики, маскирования и сборки (`services/bug_report_service.py`)**:
   - Не зависит от Qt-виджетов (прямо тестируется в `pytest`).
   - `sanitize_text()`: маскирует пути пользователя Windows (`C:\Users\<name>\...`, `C:/Users/<name>/...` без учёта регистра), значения `USERPROFILE`, `HOME`, `BASE_DIR`, `FORGE_ROOT_DIR`, `USERNAME`, учётные данные в URL (`user:pass@`), а также известные форматы токенов и API-ключей (`ghp_...`, `github_pat_...`, `hf_...`, `sk-...`, query/header/key-value секреты).
   - `collect_environment_summary()`: собирает срез окружения (версия приложения, ОС, Python, GPU/VRAM через `pynvml`/реестр, RAM через `psutil`, статус целостности `Integrity` с выявлением `VERSION_DESYNC` при расхождении версий `config.py` и манифеста, недостающие зависимости через `EnvironmentDoctor.check_missing(verbose=False)` и версии ключевых пакетов); каждый блок изолирован `try/except` с fallback `"N/A"`.
   - `build_bug_report_payload()`: формирует очищенный `BugReportPayload` (окружение, источник, суть ошибки, traceback и хвост свежих логов из `_CURRENT_SESSION_LOGS` / `logs/neonroute.log` / `logs/crash.log`) с усечением по `max_body_chars`.
   - `send_bug_report()`: выполняет явный `requests.post` на эндпоинт (по умолчанию `DEFAULT_BUG_REPORT_ENDPOINT = "https://neonroute-bug-reporter.neonroute-logs-2026.workers.dev"`, с приоритетом `NEONROUTE_BUG_REPORT_URL` и `bug_report_endpoint_url` в `config.json`), перехватывает сетевые и HTTP-ошибки и возвращает нормализованный `BugReportResult`.

3. **Фоновый воркер и диалог предпросмотра (`ui/workers/bug_report_worker.py`, `ui/dialogs/bug_report_dialog.py`)**:
   - `BugReportSendWorker(QThread)` с `parent=None` выполняет `send_bug_report()` в фоне и излучает `finished_with_result(object)` / `error_occurred(str)`.
   - `BugReportDialog(FramelessDialog)` с `FluentTitleBar` и адаптивной палитрой отображает уведомление о приватности, редактируемые поля `title` и `body` для полного предпросмотра перед отправкой, блокирует элементы на время запроса и очищает ссылку на воркер через `deleteLater()`. Зарегистрирован в `ui/dialogs/__init__.py` (`_LAZY_EXPORTS`).

4. **Точки интеграции и модальная безопасность**:
   - `DialogControllerMixin.open_bug_report_dialog()` (`ui/controllers/dialog_controller.py`): предотвращает дублирование открытого окна и исключает вложенную модальность (если открыта другая модалка, закрывает её и планирует открытие через `QTimer.singleShot(0, ...)`).
   - Точки входа: меню «Справка» -> «Сообщить об ошибке...» (`ui/builders/menu_builder.py`), вкладка «Справка» в настройках (`SettingsDialog._build_help_page` в `ui/dialogs/settings_dialog.py`), консоль логов (`LogConsoleDialog._open_bug_report` в `ui/log_console.py`) и кнопка «Сообщить об ошибке...» в `global_exception_handler()` (`main.py`) с дедупликацией повторных падений по сигнатуре и cooldown.

---

## 11. Оптимизация запуска и адаптивный фоновый прогрев

Для исключения конкуренции за CPU, шину памяти и VRAM во время холодного старта `llama-server` или SD WebUI Forge без задержки показа `MainWindow` используется неблокирующая схема планирования прогрева:

1. **Адаптивные лимиты и расчёт задержки (`utils/concurrency.py`)**:
   - `get_io_workers()`, `get_embed_threads()`, `get_anyio_thread_limit()` ограничивают фоновые пулы I/O, FastEmbed/ONNX и `mobile_server` в зависимости от `os.cpu_count()`.
   - `is_backend_starting_or_scheduled()` безопасно проверяет переходные состояния `ServerState` (`STARTING`, `SWITCHING_MODEL`, `RESTORING`), запуск Forge (`_forge_launching`, `GPUOwner.DIFFUSION`) и запланированный холодный старт локальной LLM (`llm_was_running is False` при наличии настроенной модели).
   - `get_ready_free_vram_mb()` читает свободную VRAM **исключительно из уже готовой телеметрии** (`SystemMonitor._last_emitted_stats` либо прямой вызов NVML при `nvml_initialized is True`) без запуска `nvidia-smi`, `_poll_hardware()` или `time.sleep()`.
   - `get_background_warmup_delay()` объединяет эти сигналы с надёжным фоллбэком при неинициализированных объектах или отсутствии телеметрии (`6.0–8.0 с` при активном/запланированном старте бэкенда, `4.0–6.0 с` при свободной VRAM `< 1200 МБ`).

2. **Интеграция и идемпотентность (`ui/main_window.py`, `services/memory_db.py`, `services/model_router.py`)**:
   - `MainWindow._start_background_services()` передаёт вычисленную задержку в `warmup_memory_engine(delay=...)` (под `PYTEST_CURRENT_TEST` сохраняется быстрый таймер `0.2 с`). Барьер показа окна (`_release_startup_barrier()` / `startup_ready`) не блокируется ожиданием `memory_warmup`.
   - `warmup_memory_engine()` в `services/memory_db.py` перед инициализацией проверяет `_is_memory_engine_warmed()`: если пользователь отправил запрос раньше окончания таймера и `FastEmbed`/`LanceDB` уже инициализировались лениво под `_EMBED_INIT_LOCK`, повторная работа пропускается, а колбэк `on_finished()` в `finally` штатно переводит `memory_warmup` в `ServiceReadiness.READY`.
   - `ModelRouter.update_embeddings_async(delay=None)` при `delay is None` использует `get_background_warmup_delay()` (с подавлением отложенного таймера под `PYTEST_CURRENT_TEST`).

3. **Разгрузка GUI-потока при переключении диалогов и загрузке модели (`services/mode_coordinator.py`, `ui/controllers/session_controller.py`, `services/process_manager.py`)**:
   - `ModeCoordinator.transition_to()` пропускает дублирующий синхронный `save_session()` при вложенном вызове из `_switch_to_session` (флаг `_teardown_skip_save`, без изменения сигнатуры `_teardown_current_mode()`), не перезаписывает `current_session["chat_history"]` пустым списком после `chat_history.clear()`, не планирует `gc.collect()` при переходе в тот же режим и пропускает его во время `STARTING`, `RESTORING`, `SWITCHING_MODEL`.
   - `SessionControllerMixin` переиспользует один снимок `ConfigManager.load_config()` (`cfg=`) по цепочке `_on_session_switch_loaded()` → `on_active_chat_changed()` → `_sync_chat_model_selector_ui()` → `_build_chat_model_view_state()`, кэширует результат `ServerConfigResolver.discover_gguf_models()` на 5 с (отключено под `PYTEST_CURRENT_TEST`) и коалесит быстрые переключения моделей через `_model_switch_generation` и единственный активный `ModelSwitchWorker` (`_model_switch_in_flight`).
   - `ProcessManager.load_lms_model_async()` выполняет проверки готовности `is_model_loaded()` / `is_lms_model_loaded()` внутри фонового `_run_lms_load()`, а не в GUI-потоке, и не запускает `lms ps`, если локальный движок/сервер отсутствует.
