# MFC Voice Summer

**Аналитика и контроль качества звонков контактного центра.** Система забирает
записи Grandstream UCM, распознаёт речь, разделяет участников и формирует отчёт:
о чём говорили, решён ли вопрос и каков эмоциональный окрас диалога.
Сотрудник работает с журналом звонков, расшифровкой, аудио и PDF через веб-интерфейс.

Текущая модель отчётов — **Inkling 2 Mini, профиль J**, контракт — **Schema v2**.
Исходники содержат согласованное обновление аналитики, истории отчётов и
авторизации. Публикация кода в `main` не выполняет deployment или миграцию production.

[Быстрый старт](#быстрый-старт) · [Docker Compose](#промышленный-запуск) ·
[Конфигурация](#переменные-окружения) · [Документация](#документация) ·
[История изменений](CHANGELOG.md)

## Возможности

| Область | Что доступно |
| --- | --- |
| Аналитика | Расшифровка, роли клиента/оператора, краткое содержание, основания оценок и таймкоды `MM:SS` |
| Результат обращения | `yes`, `no`, `partial`, `unknown`; помощь по одному из нескольких вопросов учитывается как частичный результат |
| Эмоциональный окрас | `positive`, `neutral`, `negative`, `unknown`; акустические метки SER показываются отдельно по участникам |
| Проверка модели | Тег и фильтр «Требует проверки» при минимальной уверенности ниже 0.60; справочник «Критерии оценки модели» |
| История | «Текущий / Старый», JSON и PDF выбранной версии, сохранение исторических оценок schema v1 |
| Доступ | Роли `admin`/`user`, управление сотрудниками, профиль и самостоятельная смена пароля |
| Очередь | Свежие звонки обрабатываются раньше старых при синхронизации, восстановлении и переобработке |
| Интерфейс | Desktop/Mobile, диапазон дат, поиск, фильтры, пагинация, SSE и аудиоплеер с сохранением позиции при смене версии отчёта |

Оценки модели помогают находить звонки для ручной проверки. Они не являются
доказательством психологического состояния или удовлетворённости услугой.

## Архитектура

```mermaid
flowchart TD
    UCM[Grandstream UCM] --> Sync[Grandstream Sync]
    Sync --> Archive[Архив Ogg / Opus]
    Sync --> Queue[RabbitMQ / Priority Queue]
    Queue --> Worker[Worker: новые звонки первыми]
    Worker --> Voice[Voice Model API]
    Voice --> ASR[ASR: Faster Whisper]
    Voice --> Pyannote[Pyannote: Diarization / Overlap]
    Voice --> SER[Acoustic SER: HuBERT / DUSHA]
    ASR --> Dialogue[Синхронизированный диалог]
    Pyannote --> Dialogue
    SER --> Dialogue
    Dialogue --> Inkling[Inkling J: Report v2]
    Inkling --> DB[(SQLite: отчёты и история)]
    DB --> Web[Web API / PDF]
    Archive --> Web
    Web --> UI[Web UI: Desktop / Mobile]
    UI --> Proxy[HTTPS reverse proxy]
    Proxy --> Auth[Auth API]
    Auth --> AuthDB[(auth.sqlite3)]
    Web --> Auth
```

`asr-api`, `diarization-api`, `emotion-api` и `inkling-api` — долгоживущие HTTP-сервисы.
Worker не запускает модели на каждый звонок. Он объединяет ASR, разметку голосов,
реальные перекрытия и SER, затем отправляет контекст в Inkling J через строгую JSON Schema.
Web читает отчёты независимо от RabbitMQ и GPU. `auth-api` хранит пользователей
и сессии в отдельной БД. В промышленной конфигурации наружу опубликован только HTTPS 443.

Порядок pending-звонков: `started_at DESC, call_id DESC`; `call_started_at`
сохраняет исходную дату звонка. Выполняющееся задание не прерывается. Строгий выбор
из SQLite работает и с прежней FIFO-очередью RabbitMQ. AMQP priority включается
только для новой очереди: существующую нельзя переобъявлять с другими аргументами.

### Оценки и история

Schema v2 заменяет `client_satisfaction` и шкалу 1–5 на эмоциональный окрас.
Категории SER `neutral`, `positive`, `angry`, `sad`, `other` передаются отдельно
в `client_emotions` и `operator_emotions`. Например, акустический `angry` сам по
себе не доказывает негативное взаимодействие. `needs_review` вычисляется как
`min(emotional_confidence, resolution_confidence) < 0.60`.

Миграция сохраняет исходный JSON в истории и резервную копию БД; первая
переобработка также сохраняет замещаемый отчёт. «Старый» показывает исходные
оценки без перевода в новые категории. Запросы JSON и PDF поддерживают
`version=current|legacy`. Если прежние PDF-байты сохранились, сервер отдаёт их;
иначе строит исторический PDF из исходного JSON. Переанализ истории автоматически
не запускается.

#### Частичное решение вопроса

- `partial` / «Частично»: оказана реальная, но неполная помощь. Если заявитель
  обращается с несколькими вопросами или запросами и получает ответ или консультацию
  хотя бы по одному из них, при этом не все цели обращения достигнуты, ставится
  «Частично» (partial), а не «Нет» (no). Например, записаться не удалось из-за
  отсутствия талонов, но оператор ответил на вопрос про живую очередь, перечень
  документов или возможность оформления услуги в конкретном отделении.
- `unknown` / «Не определено»: исход нельзя установить по доступному диалогу.

## Авторизация и профиль

Публичной регистрации нет. Bootstrap создаёт администратора на пустой auth-БД.
Администратор управляет сотрудниками: создаёт учётную запись, меняет Имя/Фамилию,
выдаёт новый временный пароль, блокирует или удаляет пользователя. Сотрудник
редактирует свой профиль и меняет пароль с проверкой текущего.

Временный пароль требует смены при входе. После **60 дней** без смены постоянного
пароля показывается **неблокирующее напоминание**. Политика пароля: минимум
15 символов, хотя бы один спецсимвол, без пробелов и управляющих символов;
новый пароль должен отличаться от текущего. Сессии защищены HttpOnly/SameSite
cookie и CSRF, в HTTPS используется Secure.

## Быстрый старт

Нужны Python 3.12+, [uv](https://docs.astral.sh/uv/) и Node.js с поддержкой `node --test`.
Для проверки интерфейса модели, GPU и Docker не обязательны.

```sh
git clone https://github.com/JustIkra/mfc_voice_summer.git
cd mfc_voice_summer
uv sync --locked --extra dev
```

### Синтетические данные без production

Для воспроизводимой проверки `dev_web` используются `httpx.MockTransport`
и синтетические фикстуры; браузерная логика проверяется отдельными Node-тестами:

```sh
uv run --no-sync pytest -q tests/call_analytics/test_dev_web.py \
  tests/call_analytics/test_dev_auth.py tests/call_analytics/test_web.py
node --test tests/web/*.test.mjs
```

Фикстуры находятся в `tests/call_analytics/test_web.py`,
`tests/web/dashboard_fixture.mjs` и `tests/fixtures/`. Они не обращаются к
production и не требуют реальных учётных данных. `dev_web` не имеет CLI-флага
с демо-данными: синтетический транспорт передаётся в `create_dev_app(transport=...)`.
Для интерактивного просмотра синтетического набора:

```sh
uv run --no-sync python -m tests.fixtures.dev_web_preview
```

Откройте `http://127.0.0.1:3000/`. Этот preview отключает авторизацию только
в локальной тестовой сборке; проверки профиля и доступа выполняются тестами выше.

### Интерфейс с read-only прокси к production

В приватном env-файле задайте `VOICE_DEV_UPSTREAM_ORIGIN` (реальный HTTPS origin)
и один bootstrap-секрет: `VOICE_AUTH_ADMIN_PASSWORD_HASH` либо
`VOICE_AUTH_ADMIN_INITIAL_PASSWORD`. Установите права `0600` и передайте доверенный CA:

```sh
uv run --env-file /absolute/private/dev.env python -m call_analytics.dev_web \
  --ca-file /absolute/path/to/root-ca.crt --port 3000
```

Откройте `http://127.0.0.1:3000/`. Static-файлы читаются прямо из checkout;
достаточно обновить страницу. Пользователи, профиль и сессии хранятся локально
в отдельной `auth.sqlite3`. Локальные cookies и Authorization не передаются upstream.
Прокси допускает только разрешённые GET/HEAD, сохраняет Range/SSE и запрещает
удалённые мутации. Он не мигрирует upstream и не подменяет старые отчёты/PDF.
После включения upstream-auth потребуется настроенный доступ к удалённому API:
локальная сессия не является production-сессией.

## Промышленный запуск

Канонический файл — **`compose.yaml`**. Нужны Docker Compose 2.20+, NVIDIA
Container Toolkit, доступ к UCM, TLS-сертификаты/CA, готовые образы и веса моделей.
Это offline-конфигурация: автоматического скачивания образов или весов нет.
`docker-compose.voice.yml` — отдельная конфигурация локальной разработки.

1. Создайте `.env` по [.env.example](.env.example), а `.env.auth` — по
   [.env.auth.example](.env.auth.example); установите обоим права `0600`.
2. Заполните приватные адреса, TLS-пути, учётные данные UCM, image pins и revision
   модели. Bootstrap-пароль/хэш храните только в `.env.auth`.
3. Подготовьте `.data`, `.staging`, каталог аудиоархива и `model-cache`.
   Задайте `VOICE_INKLING_WEIGHTS` для проверенного GGUF и `VOICE_INKLING_RUNTIME_DIR` для CUDA-сборки llama.cpp b12631.
4. На существующей установке сохраните RabbitMQ hostname и внешний volume,
   данные, прежние образы и резервную копию БД. На новой — заранее подготовьте
   постоянный volume с именем из `VOICE_RABBITMQ_DATA_VOLUME`.
5. Подготовьте согласованные новые образы web/auth/worker и diarization API,
   затем проверьте конфигурацию и запустите сервисы:

```sh
docker compose config --quiet
docker compose up -d --no-build --pull never
```

Проверьте `/health` через настроенный HTTPS origin и доверенный CA, затем вход,
журнал, JSON/PDF обеих версий, audio Range и SSE. Для Schema v2 сначала проверьте
миграцию на копии production-БД. Старый код не совместим с новой схемой:
откат требует пары «старая БД + старые образы». Команды выше — инструкция,
а не выполненное развёртывание.

## Переменные окружения

Полный шаблон: [.env.example](.env.example). В таблице — основные группы.
Вместо production-адресов в репозитории используются безопасные примеры.

| Переменные | Назначение |
| --- | --- |
| `VOICE_DB_PATH`, `VOICE_ARCHIVE_DIR`, `VOICE_STAGING_DIR` | SQLite отчётов, архив аудио и временный workspace |
| `VOICE_GRANDSTREAM_URL`, `VOICE_GRANDSTREAM_USER`, `VOICE_GRANDSTREAM_PASSWORD`, `VOICE_GRANDSTREAM_CA_FILE` | Подключение к UCM и доверенный CA |
| `VOICE_GRANDSTREAM_QUEUE`, `VOICE_SYNC_*` | Очередь UCM, расписание и лимиты синхронизации; время — Europe/Moscow |
| `VOICE_RABBITMQ_URL`, `VOICE_RABBITMQ_QUEUE`, `VOICE_RABBITMQ_PRIORITY_ENABLED` | Брокер, имя очереди, опциональный AMQP priority |
| `VOICE_RABBITMQ_HOSTNAME`, `VOICE_RABBITMQ_DATA_VOLUME` | Стабильная идентичность и существующее хранилище брокера |
| `VOICE_ASR_URL`, `VOICE_DIARIZATION_URL`, `VOICE_EMOTION_URL` | Внутренние HTTP API речевых моделей |
| `VOICE_INKLING_BASE_URL`, `VOICE_INKLING_MODEL` | API Inkling для моно и стерео, имя модели `inkling` |
| `VOICE_INKLING_WEIGHTS`, `VOICE_INKLING_RUNTIME_DIR` | GGUF и каталог проверенного llama.cpp с библиотеками CUDA |
| `VOICE_INKLING_REPORT_MAX_TOKENS` | Бюджет ответа 16384 и контекст 81920 токена в Compose |
| `VOICE_*_IMAGE`, `VOICE_APP_BASE_IMAGE`, `VOICE_SOURCE_REVISION` | Проверенные образы и revision исходников для offline-сборки |
| `VOICE_AUTH_ENV_FILE`, `VOICE_AUTH_DB_PATH`, `VOICE_AUTH_URL`, `VOICE_AUTH_REQUIRED` | Изолированный файл секретов, auth-БД и верификация доступа |
| `VOICE_AUTH_ADMIN_PASSWORD_HASH` / `VOICE_AUTH_ADMIN_INITIAL_PASSWORD` | Альтернативные bootstrap-секреты; только в auth-only env-файле |
| `VOICE_AUTH_ADMIN_FORCE_CHANGE`, `VOICE_AUTH_SESSION_HOURS` | Первая смена bootstrap-пароля и срок сессии (по умолчанию 12 часов) |
| `VOICE_AUTH_PUBLIC_ORIGIN`, `VOICE_AUTH_COOKIE_SECURE` | Внешний HTTPS origin и Secure-cookie; Compose принудительно включает Secure |
| `VOICE_TLS_CERT_FILE`, `VOICE_TLS_KEY_FILE` | Приватные пути сертификата и TLS-ключа для reverse proxy |
| `VOICE_DEV_UPSTREAM_ORIGIN`, `VOICE_DEV_CA_FILE` | Настраиваемый upstream и CA для локального read-only прокси |
| `VOICE_BACKFILL_*`, `VOICE_WORKER_*` | Дозаполнение архива, таймауты, watchdog и восстановление worker |
| `HF_TOKEN`, `MODEL_DEVICE`, `*_NVIDIA_VISIBLE_DEVICES` | Доступ к моделям и распределение GPU |

Не коммитьте `.env`, `.env.auth`, ключи, сертификаты, записи или БД. Значения с `$`
в dotenv заключайте в одинарные кавычки. Общий `.env` получают несколько сервисов,
поэтому auth bootstrap-секреты передаются только контейнеру `auth-api`.

## Структура репозитория

```text
src/
  domain/                         Модели звонка, диалога, job и отчёта
  call_analytics/
    service/                      Pipeline, sync, worker, dashboard, backfill и порты
    infra/adapters/               UCM, RabbitMQ, модели, SQLite, архив и PDF
    web.py / dev_web.py            Web API и локальный read-only прокси
    web_static/                   Интерфейс без отдельного frontend build
    *_app.py                      Точки запуска worker, sync и backfill
  auth/                           Пользователи, пароли, сессии и Auth API
docker/                           Dockerfiles и nginx
tests/                            Python, Node, синтетические фикстуры и benchmark
compose.yaml                      Каноническая промышленная конфигурация
CHANGELOG.md                      История значимых изменений
```

`ApplicationFactory` лениво собирает отдельные web/worker/sync/backfill-контуры;
`auth.bootstrap` собирает auth независимо. Web не требует подключения к RabbitMQ
или моделям. Данные и локальные рабочие заметки исключены из Git.

## Проверки

После `uv sync --locked --extra dev`:

```sh
uv run --no-sync ruff check .
uv run --no-sync pytest -q
node --test tests/web/*.test.mjs
uv run --no-sync mypy src
git diff --check
```

Mypy проверяет production-пакеты `src`; исторические pytest-функции не обязаны
иметь полную аннотацию типов. Тесты проверяют контракты, миграции, очередь,
авторизацию и поведение UI на синтетических данных. Проверка реального inference
и смысловой точности Qwen выполняется отдельно; live replay нового правила
многоцелевого `partial` пока не выполнен.

## Временная проверка звонков

Профиль Compose `regression-review` включается отдельно. В окружении Compose
задайте `VOICE_REGRESSION_AUDIO_DIR` и `VOICE_REGRESSION_REPORT_DIR` с абсолютными
путями к каталогам исходных WAV и JSON-отчётов. Укажите срок доступа в
`VOICE_REGRESSION_EXPIRES_AT` (Unix-время в секундах) и число доступных кейсов
в `VOICE_REGRESSION_CASE_LIMIT` (от 1 до 250, по умолчанию 1).

При работающих Nginx и auth-api запустите
`docker compose --profile regression-review up -d --no-deps regression-review`.
Администратору доступны, например, `/dev/regression/case-001/audio` и
`/dev/regression/case-001/report` для файлов `case-001.wav` и `case-001.json`.
По истечении срока маршрут отвечает HTTP 404. Для досрочного закрытия доступа
выполните `docker compose --profile regression-review stop regression-review`.

## Доставка на ranghigs и документация

Для выкладки используйте настроенный Git remote `mfc` через Git Smart HTTP.
Сначала зафиксируйте изменения в Git, затем передайте согласованную ревизию
и проверьте SHA на сервере перед сборкой образа.

Markdown-документацию в подкаталогах ведите локально. В коммиты, серверный
checkout и контекст сборки включайте только корневые файлы документации
проекта, например `README.md` и [CHANGELOG.md](CHANGELOG.md).

Проект сопровождается в приватном репозитории [JustIkra/mfc_voice_summer](https://github.com/JustIkra/mfc_voice_summer).
Задачи и изменения обсуждаются через его issues и review. Не размещайте в них
записи звонков, персональные данные или секреты.

## Лицензия

Проприетарное программное обеспечение. Все права защищены. Использование,
копирование, изменение и распространение требуют отдельного письменного
разрешения правообладателя. Полные условия и исключения для сторонних
компонентов: [LICENSE](LICENSE).
