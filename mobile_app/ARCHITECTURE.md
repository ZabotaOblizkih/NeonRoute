# NeonRoute Mobile (Android APK) — Architecture Guide

> **Scope:** Данный документ описывает архитектуру Android-клиента `mobile_app/` (`com.neonroute.mobile`). Серверная часть и десктопное приложение описаны в корневом [ARCHITECTURE.md](../ARCHITECTURE.md).

---

## 0. Системные инварианты и ограничения тонкого клиента

1. **Гибридная архитектура (Thin-Client + Автономный облачный контур):**
   - При подключённом ПК (`AUTO_HYBRID` с доступным сервером или `SERVER_ONLY`) APK остаётся строгим тонким клиентом поверх `mobile_server/` (REST + SSE + `/media/*`) и **не** дублирует тяжёлые серверные подсистемы: RAG/LanceDB, векторный матчинг `ArtDirector`, локальный `ADetailer`, `RPGContentParser` и управление очередями/VRAM.
   - При недоступности ПК (`AUTO_HYBRID` в оффлайне) или выборе `DIRECT_CLOUD` разрешён автономный облачный контур (`CloudDirectClient`): прямой SSE-стриминг OpenAI-compatible LLM с подстановкой кэшированной с ПК выжимки памяти (`memorySummary`), прямая генерация изображений через Cloudflare Workers AI (`@cf/leonardo/*`, `@cf/black-forest-labs/flux-2-*`, `flux-1-schnell`) и сохранение диалогов в локальный кэш (`LocalSessionCache`) с последующим двусторонним слиянием через `POST /api/sessions/{session_id}/sync`.
2. **Безопасность, авторизация и изоляция `401`:**
   - Авторизация на сервере ПК выполняется через `Authorization: Bearer <token>` и `?token=<encoded>` для медиа-URL (`resolveMediaUrl`).
   - Все секреты (`authToken`, `cloudApiKeysByPreset`, `cloudImageApiKeysByPreset`, `cloudflareAccountId`) шифруются в `EncryptedSharedPreferences` (`AES256_SIV` / `AES256_GCM`, `neonroute_secure_prefs`) с автоматической миграцией из legacy `neonroute_connection`.
   - Получение `HTTP 401` от `mobile_server` изолировано от облачного контура: оно сбрасывает только ПК-токен и **не** удаляет `LocalSessionCache` и облачные ключи (если настроен Cloud API, клиент продолжает работать автономно). Ошибки `401/403` от `CloudDirectClient` не сбрасывают привязку к ПК.
3. **Устойчивость к обрывам сети и переключению интерфейсов:**
   - При обрыве SSE-потока чата клиент **не** пытается повторно отправлять запрос; финальные события (`chat_completed`, `chat_failed`, `art_started`, `art_completed`, `art_failed`, `scene_background_updated`, `rpg_parsed`) дочитываются через фоновый поток событий сессии `/api/sessions/{id}/events` (`Last-Event-ID`) или синхронизацию деталей сессии.
   - В режиме подключения `ConnectionMode.AUTO` сетевые сбои/таймауты инициируют проверку и переключение между `localUrl` (LAN) и `vpnUrl` (Tailscale) через `resolveAndVerifyActiveUrl()`.
4. **Изоляция сборки и периметра целостности:**
   - Каталог `mobile_app/` полностью изолирован от Python-окружения и тестов `pytest`; сборочные артефакты Gradle (`.gradle/`, `build/`, `*.apk`) исключены из Git через `.gitignore`.

---

## 1. Технологический стек (`mobile_app/app/build.gradle.kts`)

- **Язык и платформа:** Kotlin, Android `compileSdk = 35`, `targetSdk = 35`, `minSdk = 26`, JVM 17.
- **UI:** Jetpack Compose (`compose-bom:2024.10.01`), Material 3, `material-icons-extended`, Navigation Compose (`2.8.4`), Lifecycle ViewModel/Runtime Compose (`2.8.7`).
- **Сеть, безопасность и сериализация:** OkHttp (`4.12.0`), OkHttp SSE (`okhttp-sse:4.12.0`), `kotlinx-serialization-json` (`1.7.3`), Kotlin Coroutines Android (`1.9.0`), `androidx.security:security-crypto:1.1.0-alpha06` (`EncryptedSharedPreferences`).
- **Изображения и медиа:** Coil 3 (`coil-compose:3.0.4`, `coil-network-okhttp:3.0.4`), Media3 ExoPlayer (`media3-exoplayer:1.4.1`), `AudioRecord` (16 кГц PCM WAV для голосового ввода).
- **QR-сканирование:** CameraX (`1.4.0`: `camera-core`, `camera-camera2`, `camera-lifecycle`, `camera-view`) + ML Kit Barcode Scanning (`17.3.0`).
- **Markdown:** `com.mikepenz:multiplatform-markdown-renderer-m3:0.27.0` (таблицы GFM, заголовки, списки, ссылки).

---

## 2. Топология модулей (`mobile_app/`)

```text
mobile_app/
├── ARCHITECTURE.md                                # Этот документ
├── hotfix.md                                      # Патчлог изменений APK
├── build.gradle.kts / settings.gradle.kts         # Корневая конфигурация Gradle
└── app/
    ├── build.gradle.kts                           # Зависимости и SDK Android-модуля
    └── src/main/
        ├── AndroidManifest.xml                    # Права (INTERNET, CAMERA, RECORD_AUDIO), adjustResize, FileProvider
        ├── res/
        │   ├── mipmap-anydpi-v26/                 # Адаптивная иконка лаунчера (ic_launcher, ic_launcher_round)
        │   ├── mipmap-{mdpi..xxxhdpi}/            # Растровые иконки лаунчера и foreground-слои
        │   ├── values/{colors,strings,themes}.xml # Цвета, строки и тёмная тема окна
        │   └── xml/file_paths.xml                 # Пути FileProvider для cacheDir (image share)
        └── java/com/neonroute/mobile/
            ├── NeonRouteApplication.kt            # Application + SingletonImageLoader.Factory (единый процессный ImageLoader/DiskCache/ConnectionStore)
            ├── MainActivity.kt                    # Edge-to-edge хост, навигация вкладок, полноэкранный просмотрщик изображений, IME insets
            ├── AppViewModel.kt                    # Единое реактивное состояние MainUiState и оркестрация API/SSE/поллинга
            ├── data/
            │   ├── CharacterCardParser.kt         # Импорт карточек персонажей (.json chara_card_v2 / .png tEXt/iTXt/zTXt chara + встроенный аватар)
            │   ├── CloudConfigHelpers.kt          # Портированные SSOT-хелперы (sanitizeApiKeyInput, extractCloudflareAccountId, пресеты, геометрия)
            │   ├── CloudDirectClient.kt           # Прямой облачный LLM SSE и Cloudflare Workers AI Image клиент
            │   ├── ConnectionStore.kt             # EncryptedSharedPreferences (AES256-GCM), ConnectionMode, RoutingMode, CloudSettingsConfig
            │   ├── LocalSessionCache.kt           # Персистентный JSON-кэш сессий, очереди удалений (deletedSessionIds), pendingSync и memorySummary
            │   ├── Models.kt                      # @Serializable DTO (REST/SSE + /api/system/cloud-sync + /api/sessions/{id}/sync)
            │   ├── NeonRouteApi.kt                # HTTP/SSE клиент ПК-шлюза, authInterceptor, cloud-sync и session sync
            │   ├── ImageActions.kt                # Скачивание в MediaStore Pictures/NeonRoute и шаринг через FileProvider
            │   └── VoiceAudioManager.kt           # Запись 16kHz PCM -> WAV для STT и воспроизведение TTS через ExoPlayer
            └── ui/
                ├── theme/Theme.kt                 # Палитра NeonPalette (графитово-синие поверхности и неоновые акценты)
                ├── components/
                │   ├── ChatInputBar.kt            # Поле ввода, кнопка выбора арт-модели, микрофон, кнопка «Стоп»
                │   ├── MessageBubble.kt           # Рендер баблов, GFM Markdown, RP-элементы, кнопка «Арт сцены», меню действий
                │   ├── SyncConflictDialog.kt      # Диалог разрешения конфликтов синхронизации («Было на ПК» / «С телефона»)
                │   └── ThoughtSpoiler.kt          # Раскрывающийся спойлер рассуждений <think>
                └── screens/
                    ├── QrConnectScreen.kt         # Камера CameraX + ML Kit для сопряжения по QR
                    ├── HomeScreen.kt              # Главная вкладка со списком чатов и удалением по долгому тапу
                    ├── GalleryScreen.kt           # Галерея сгенерированных изображений
                    ├── ChatScreen.kt              # Чат, фон сцены, прогресс-бар арта, правая шторка арт-моделей, автопрокрутка IME
                    ├── CharactersScreen.kt        # Каталог карточек персонажей и импорт .json/.png карточек через системный проводник
                    ├── GallerySystemScreen.kt     # Вкладка «Система»: режим чата, статус синхронизации, телеметрия VRAM и переходы
                    ├── SystemSections.kt          # Переиспользуемые секции настроек (Cloud LLM, Cloudflare Image, ПК, Art Models)
                    └── SettingsScreens.kt         # Корневое меню шестерёнки, профиль/РП-персона, редактор персонажей, память и «О проекте»
```

---

## 3. Ключевые архитектурные подсистемы

### 3.1. Подключение, режимы сети и автовосстановление (`ConnectionStore.kt`, `NeonRouteApi.kt`)
- **Режимы подключения (`ConnectionMode`):**
  - `AUTO`: хранит `localUrl` и `vpnUrl`. При старте и сетевых ошибках `resolveAndVerifyActiveUrl()` опрашивает `/api/system/health` через `probeUrl(timeoutMs = 1800L)` сначала по `localUrl`, затем при неудаче по `vpnUrl`, обновляя `activeBaseUrl` в `ConnectionStore`.
  - `MANUAL_LOCAL`: принудительно использует `localUrl`.
  - `MANUAL_VPN`: принудительно использует `vpnUrl`.
- **QR-сопряжение (`ConnectionStore.parseQrUri`):** разбирает URI вида `http(s)://<host>:<port>?token=...` (опционально с `alt` / `vpn_url` для автозаполнения `vpnUrl`) и проверяет доступность через `checkSystemStatusWithConfig()`.
- **Обработка ошибок HTTP:** `extractErrorMessage()` извлекает поле `"detail"` из JSON-ответов `4xx`/`5xx`, формируя `ApiHttpException` или `UnauthorizedException` (при `401`).

### 3.2. Потоковый чат, события сессии и РП/Ассистент (`AppViewModel.kt`, `ChatScreen.kt`, `MessageBubble.kt`)
- **Двухканальный SSE:**
  - `openChatSse()` (`POST /api/chat/stream` / `POST /api/chat/regenerate`) принимает токены (`token`), рассуждения (`thought`), `rpg_parsed`, `art_started`, `art_error`, `done` и `error`. Поток **не** закрывается принудительно на `done`, чтобы дочитать последующие `art_started`/`art_error` (закрытие выполняется сервером или при `error`).
  - `openSessionEventsSse()` (`GET /api/sessions/{id}/events`) слушает асинхронные события сессии (`chat_completed`, `chat_failed`, `chat_aborted`, `art_completed`, `art_failed`, `scene_background_updated`, `rpg_parsed`) с поддержкой `Last-Event-ID`.
- **Разделение режимов в чате:**
  - **РП (`isRoleplay`):** фон сцены (`sceneBackgroundUrl`) за `LazyColumn` с тёмным scrim-слоем, кнопка «Фон сцены» в шапке, кнопка «Арт сцены» на баблах ассистента (`messageId` привязка), рендер структурированных РП-элементов (`choices`, `stats`, `meters`, `inline_blocks`) без локальных regex.
  - **Ассистент (`!isRoleplay`):** в нижней панели ввода (`ChatInputBar`) доступна кнопка выбора модели генерации изображений (`Icons.Rounded.Memory`), открывающая правую выдвижную шторку `ModalNavigationDrawer` поверх `GET /api/art/models` и `POST /api/art/active-model`.
- **Прогресс генерации арта:** при получении `art_started` `AppViewModel` запускает периодический опрос `GET /api/art/progress` (~700 мс), обновляя `artProgress` (`progress`, `step`, `totalSteps`, `etaRelative`, `stageName`) и отображая детерминированный индикатор в `ChatScreen`.

### 3.3. Медиа, голос и клавиатура (`MainActivity.kt`, `ImageActions.kt`, `VoiceAudioManager.kt`)
- **Просмотр, сохранение и шаринг изображений:** в `MainActivity.kt` полноэкранный просмотрщик и контекстные действия в `MessageBubble.kt` / `GallerySystemScreen.kt` используют единый helper `ImageActions`: `downloadToGallery()` пишет изображение в `MediaStore.Images.Media` (`Pictures/NeonRoute`), `shareImage()` сохраняет временный файл в `cacheDir` и открывает `Intent.ACTION_SEND` через `FileProvider`.
- **Голосовой ввод и озвучка:** `VoiceAudioManager` записывает моно PCM 16 кГц и упаковывает в WAV для `POST /api/voice/transcribe`, а ответы `/media/audio/{cache_key}` проигрываются через `ExoPlayer`. При загрузке чата и ошибке `503` статус ASR обновляется через `GET /api/voice/status`.
- **Клавиатура (`IME`):** `AndroidManifest.xml` задаёт `windowSoftInputMode="adjustResize"`; `MainActivity` использует `enableEdgeToEdge()`, `consumeWindowInsets(innerPadding)`, `imePadding()` и скрывает нижнюю `NavigationBar` при `WindowInsets.isImeVisible`, а `ChatScreen` автоматически прокручивает `LazyColumn` к последнему сообщению при появлении клавиатуры.
