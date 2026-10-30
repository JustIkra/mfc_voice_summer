# MFC Voice Summer

Внутренняя система контроля качества звонков очереди Grandstream UCM `6500 / Call_center`.

Система получает новые записи, распознаёт речь, разделяет участников, оценивает эмоции и формирует отчёт. Итоговые отчёты и расшифровки хранятся в SQLite, записи — в архиве Ogg/Opus. Dashboard предоставляет поиск, фильтры, PDF и прослушивание записи внутри отчёта.

## Требования

- Python 3.12+ и uv для разработки.
- Docker Compose 2.20+ и настроенный NVIDIA Container Toolkit для модельных сервисов.
- Доступ к Grandstream из защищённого контура.
- Проектный `.env`, серверный TLS-сертификат, ключ и доверенный внутренний CA.

## Минимальный запуск production

На действующем сервере используйте существующий `.env` с правами 0600, проверенный кэш моделей и закреплённые идентификаторы образов. Не копируйте секреты в другой checkout. Каталог `.certs` в проекте должен ссылаться на уже подготовленные сертификаты; ключ остаётся на сервере.

```sh
docker compose config --quiet
docker compose up -d --no-build --pull never
curl --cacert .certs/mfcRootCA.crt --fail --silent --show-error \
  https://call-analytics.mfcl.mfclnr.ru/health
```

Dashboard: https://call-analytics.mfcl.mfclnr.ru/. Единственный опубликованный веб-порт production — HTTPS 443.

Для новой локальной установки заполните `.env` по [.env.example](.env.example). Для HTTP в локальной разработке используйте отдельную [команду запуска](docs/runtime.md#local-development).

## Как это работает

```text
Grandstream → sync → архив + RabbitMQ → worker → ASR / diarization / emotion / Qwen
                                              → SQLite → dashboard / PDF / audio
```

Модельные API работают постоянно. Worker обрабатывает очередь последовательно. Промежуточные файлы очищаются после завершения обработки. Доступ к production проходит через защищённый контур; привилегированные Docker-команды выполняются через `pamsu`.

Настройка HTTPS, точечное обновление proxy, синхронизация, архив, восстановление и проверки описаны в [документации](docs/index.md).
