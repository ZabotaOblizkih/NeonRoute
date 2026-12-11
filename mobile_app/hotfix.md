# История изменений NeonRoute Mobile (Android APK)

## Начальная реализация и доработки Android-клиента (`mobile_app/`)

> **Ключевое обновление:** создан нативный Android-клиент на Kotlin + Jetpack Compose (`com.neonroute.mobile`) в архитектуре тонкого клиента поверх `mobile_server/` с QR-сопряжением, потоковым чатом и событиями сессии, поддержкой режимов РП и Ассистента, голосом, GFM Markdown, действиями с изображениями и тремя режимами сетевого подключения.

### Что реализовано и исправлено

#### Каркас приложения, тема и QR-подключение
- **Структура проекта и стек (`mobile_app/app/build.gradle.kts`, `Theme.kt`, `QrConnectScreen.kt`):** настроен Gradle-проект (Compose Material 3, OkHttp + SSE, `kotlinx-serialization-json`, Coil 3, CameraX + ML Kit Barcode Scanning, Media3 ExoPlayer), тёмная палитра `NeonPalette` и сканирование QR-кода (`http(s)://<host>:<port>?token=...`) с проверкой `/api/system/status` и автоматическим возвратом на сканер при `401`.
- **Иконка приложения (`AndroidManifest.xml`, `res/mipmap-*`, `res/mipmap-anydpi-v26/`):** подготовлены адаптивные и растровые ресурсы иконки лаунчера из `NeonrouteAPK.png` с корректным вписыванием в safe zone.

#### Чат, РП-элементы, Markdown и режимы генерации арта
- **Устойчивый SSE-чат, отмена и прогресс арта (`NeonRouteApi.kt`, `AppViewModel.kt`, `ChatScreen.kt`, `MessageBubble.kt`):**
  - Подключены `/api/chat/stream`, `/api/chat/regenerate`, кнопка «Стоп» (`POST /api/chat/abort`) и фоновый слушатель `/api/sessions/{id}/events` (`Last-Event-ID`).
  - Исправлен досрочный `close()` в `openChatSse` на событии `done`, чтобы клиент успевал получать `art_started` и `art_error` в режиме Ассистента; добавлен поллинг `GET /api/art/progress` (~700 мс) с отображением `LinearProgressIndicator`, шагов, процентов и `stageName`.
  - В баблах ассистента в режиме РП добавлена кнопка «Арт сцены» с привязкой к `messageId` и обновлением `imageUrl` по `art_completed`; в шапке РП-чата поддержана генерация и отображение фона сцены (`sceneBackgroundUrl`, событие `scene_background_updated`) с тёмным scrim-слоем.
- **GFM Markdown и структурированные РП-элементы (`build.gradle.kts`, `MessageBubble.kt`, `Models.kt`):** подключена библиотека `multiplatform-markdown-renderer-m3` для рендера Markdown-таблиц и разметки; добавлена отрисовка серверных структур РП-ответов (`clean_content`, `choices`, `stats`, `meters`, `inline_blocks`) без дублирования парсера на клиенте.
- **Выбор модели генерации изображений в Ассистенте (`ChatInputBar.kt`, `ChatScreen.kt`, `AppViewModel.kt`, `NeonRouteApi.kt`):** правая выдвижная шторка `ModalNavigationDrawer` переключена на серверный контракт `GET /api/art/models` + `POST /api/art/active-model` («Арт-директор (Авто)» и модели Forge), а кнопка вызова (`Icons.Rounded.Memory`) перенесена из верхней шапки в `ChatInputBar` рядом с полем ввода.

#### Голос, изображения, клавиатура и режимы подключения
- **Голосовой ввод/вывод и обработка ошибок (`VoiceAudioManager.kt`, `NeonRouteApi.kt`, `ChatInputBar.kt`):** реализованы запись WAV 16 кГц для `POST /api/voice/transcribe` и воспроизведение TTS через `ExoPlayer`; добавлен парсинг JSON-поля `"detail"` при HTTP-ошибках `4xx`/`5xx` и проверка доступности ASR через `GET /api/voice/status`.
- **Скачивание и «Поделиться» для изображений (`ImageActions.kt`, `MainActivity.kt`, `MessageBubble.kt`, `GallerySystemScreen.kt`, `file_paths.xml`):** в полноэкранный просмотрщик изображений и меню долгого нажатия добавлены «Скачать» (через `MediaStore` в `Pictures/NeonRoute`) и «Поделиться» (через `cacheDir`, `FileProvider` и `Intent.ACTION_SEND`).
- **Корректная работа клавиатуры (`MainActivity.kt`, `ChatScreen.kt`):** настроены `adjustResize`, `consumeWindowInsets`, `imePadding()`, скрытие `NavigationBar` при открытой клавиатуре (`WindowInsets.isImeVisible`) и автопрокрутка `LazyColumn` к последнему сообщению.
- **Три режима подключения (`ConnectionStore.kt`, `NeonRouteApi.kt`, `AppViewModel.kt`, `GallerySystemScreen.kt`):** добавлены режимы **Авто** (`AUTO`), **Локальный** (`MANUAL_LOCAL`) и **VPN** (`MANUAL_VPN`) с хранением `localUrl`/`vpnUrl`, быстрой проверкой `/api/system/health` (`resolveAndVerifyActiveUrl`), переключением на живой адрес в `AUTO` при сетевых ошибках/обрывах (с синхронизацией сессии вместо повторной отправки) и UI выбора/редактирования адресов на вкладке «Система».
